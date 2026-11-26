"""Block Python network endpoints in child processes, allowing local kernel IPC."""
import ipaddress
import os
import socket
import sys


def guard(event, args):
    local_tcp = os.environ.get("TASK056_KERNEL_TRANSPORT") == "tcp"
    if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr",
                 "socket.getnameinfo"}:
        endpoint = args[0]
    elif event in {"socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"}:
        endpoint = args[-1]
        if args[0].family == socket.AF_UNIX or endpoint is None:
            return
    else:
        return
    host = endpoint[0] if isinstance(endpoint, tuple) else endpoint
    if local_tcp:
        if host == "localhost":
            return
        try:
            if ipaddress.ip_address(host).is_loopback:
                return
        except ValueError:
            pass
    raise RuntimeError(f"Showcase network blocked: {event} {endpoint!r}")


sys.addaudithook(guard)


def trace_public_calls(destination):
    """Observe the actual LTI calls and kernel identity without replacing any code."""
    import json
    import threading

    pid = os.getpid()

    def record(frame, event, result):
        filename = frame.f_code.co_filename
        fn = frame.f_code.co_name
        if event == "return" and fn == "plot" and filename.endswith(
                ("/live_trading_indicators/indicator_data.py", "/live_trading_indicators/range_bars.py")
        ) and result is not None:
            obj = frame.f_locals["self"]
            name = "RangeBars" if type(obj).__name__ == "RangeBarsData" else obj.data.get("name", "OHLCV")
            item = {"kind": "plot", "name": name, "pid": pid, "axes": len(result.axes),
                    "rows": len(obj), "file": filename}
        elif event == "call" and frame.f_code.co_qualname == "RangeBarsSeries.get_indicator_out" and filename.endswith(
                "/live_trading_indicators/range_bars.py"):
            item = {"kind": "range_call", "name": frame.f_locals["indicator_name"], "pid": pid}
        elif event == "call" and fn == "shutdown_request" and filename.endswith(
                "/ipykernel/kernelbase.py"):
            pyplot = sys.modules.get("matplotlib.pyplot")
            item = {"kind": "shutdown", "pid": pid, "figures": pyplot.get_fignums() if pyplot else [],
                    "session": frame.f_locals["self"].session.session}
        else:
            return
        with open(os.path.join(destination, f"{pid}.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(item) + "\n")

    threading.setprofile(record)
    sys.setprofile(record)


if destination := os.environ.get("TASK056_PUBLIC_TRACE"):
    trace_public_calls(destination)
