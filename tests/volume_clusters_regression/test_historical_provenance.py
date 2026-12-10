"""No expectations, timeframes, symbols, clocks or source IDs may drift in replay.

The accepted slices and manifest must follow from the inert fixture alone, so the
ordinary check runs without Git; these controls prove a lost input, a tampered source
text or a modified adapted slice cannot pass it.
"""
import hashlib
import json
from pathlib import Path

import pytest

from .historical import (FIXTURE, RECIPES, accepted_manifest, digest, load_inputs,
                         rebuild, select, verify)


def test_historical_slice_bytes_and_import_adaptations():
    verify()


def test_historical_inputs_are_pinned_test_only_texts():
    sources = load_inputs()
    manifest = accepted_manifest()
    assert len(sources) == len(manifest) == len(RECIPES)
    for entry in manifest:
        raw = sources[(entry['source_commit'], entry['original_path'])]
        assert digest(raw) == entry['original_sha256']
        assert entry['original_blob'] == hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest()


def test_missing_historical_input_is_rejected():
    sources = load_inputs()
    victim = (RECIPES[-1][1], RECIPES[-1][2])
    del sources[victim]
    with pytest.raises(AssertionError, match='missing historical input'):
        rebuild(sources, accepted_manifest())


def test_fixture_missing_or_extra_source_is_rejected(tmp_path):
    data = json.loads(Path(FIXTURE).read_text())
    truncated = dict(data, sources=data['sources'][:-1])
    path = tmp_path / 'historical-inputs.json'
    path.write_text(json.dumps(truncated))
    with pytest.raises(AssertionError, match='do not match the accepted recipe set'):
        load_inputs(path)
    duplicated = dict(data, sources=[*data['sources'], data['sources'][0]])
    path.write_text(json.dumps(duplicated))
    with pytest.raises(AssertionError, match='duplicate historical input entry'):
        load_inputs(path)


def test_tampered_historical_source_bytes_are_rejected():
    sources = load_inputs()
    victim = (RECIPES[0][1], RECIPES[0][2])
    sources[victim] = sources[victim].replace(b'def', b'dfx', 1)
    with pytest.raises(AssertionError, match='historical source bytes differ'):
        rebuild(sources, accepted_manifest())


def test_tampered_adapted_slice_is_rejected():
    manifest = accepted_manifest()
    victim = manifest[0]['destination']

    def read_slice(dest):
        data = _slice_bytes(dest)
        return data + b'# tampered\n' if dest == victim else data

    with pytest.raises(AssertionError, match='Historical slice drift'):
        rebuild(load_inputs(), manifest, read_slice=read_slice)


def test_import_adaptations_produce_accepted_slice_bytes():
    sources = load_inputs()
    for dest, sha, path, names, prefix, replacements in RECIPES:
        text = sources[(sha, path)].decode()
        adapted = prefix + (select(text, names) if names is not None else text)
        for old, new in replacements.items():
            assert old in adapted
            adapted = adapted.replace(old, new)
        assert adapted.encode() == _slice_bytes(dest), dest
        assert '\nfrom support.' not in adapted, dest


def _slice_bytes(dest):
    from .historical import BASE
    return (BASE / dest).read_bytes()
