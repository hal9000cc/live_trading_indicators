"""Process-local network guard, installed before importing application modules.

This is a test policy, not an OS sandbox. See docs/testing/test-environment.md
for subprocess/native-code boundaries and the external acceptance requirement.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import socket
import sys
import threading


class NetworkAccessError(RuntimeError):
    """Unexpected network use in an offline phase of pytest."""


@dataclass
class _Permission:
    owner: int
    active: bool = True


class NetworkGuard:
    def __init__(self):
        self._installed = False
        self._permission = ContextVar("lti_test_network_permission", default=None)
        self._originals = {}

    def _check(self, operation):
        permission = self._permission.get()
        if self._installed and not (
            permission is not None
            and permission.active
            and permission.owner == threading.get_ident()
        ):
            raise NetworkAccessError(
                f"Network blocked during {operation}; only a network-marked test "
                "with --run-network may use the network in setup/call/teardown"
            )

    def _audit(self, event, args):
        if event in {
            "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr",
            "socket.getnameinfo", "socket.connect", "socket.bind",
            "socket.sendto", "socket.sendmsg",
        }:
            self._check(event)

    def install(self):
        if self._installed:
            return
        self._installed = True
        # Audit events also catch connect/resolver references cached before us.
        # Python has no removeaudithook: restore() makes this hook dormant.
        sys.addaudithook(self._audit)
        # send/sendall have no audit event; cover connected Python sockets too.
        for name in ("send", "sendall"):
            original = getattr(socket.socket, name)
            self._originals[name] = original

            def guarded(sock, *args, _original=original, _name=name, **kwargs):
                self._check(f"socket.{_name}")
                return _original(sock, *args, **kwargs)

            setattr(socket.socket, name, guarded)

    @contextmanager
    def test_scope(self, enabled):
        permission = _Permission(threading.get_ident()) if enabled else None
        token = self._permission.set(permission)
        try:
            yield
        finally:
            if permission is not None:
                permission.active = False
            self._permission.reset(token)

    def restore(self):
        self._installed = False
        for name, original in self._originals.items():
            setattr(socket.socket, name, original)
        self._originals.clear()
