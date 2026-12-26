"""Offline reference provenance checks."""

import runpy
from pathlib import Path
from unittest.mock import patch

import pytest

RECORDER = Path(__file__).with_name("record_environment.py")


def test_reference_configuration():
    module = runpy.run_path(str(RECORDER))
    config = module["reference_configuration"](9932, 2)
    assert config["server"] == {
        "host": "127.0.0.1",
        "port": 9932,
        "context": 2048,
        "threads": 2,
    }
    assert config["request"] == {"temperature": 0, "max_tokens": 128, "stream": False}
    assert config["trials"] == 2


def test_reference_rejects_wrong_checksum(tmp_path):
    module = runpy.run_path(str(RECORDER))
    model = tmp_path / "model.gguf"
    model.write_bytes(b"not the reference")
    with pytest.raises(ValueError, match="checksum"):
        module["verify_reference"](model, tmp_path)


@pytest.mark.parametrize(
    ("revision_matches", "dirty", "error"),
    [(True, False, None), (False, False, "revision"), (True, True, "modified")],
)
def test_reference_source_validation(tmp_path, revision_matches, dirty, error):
    module = runpy.run_path(str(RECORDER))
    verify = module["verify_reference"]
    revision = module["LLAMA_REVISION"]
    with patch.dict(
        verify.__globals__,
        {
            "digest": lambda _: module["GGUF_SHA256"],
            "command": lambda *args: (
                (" M source.cpp" if dirty else "")
                if "status" in args
                else (revision if revision_matches else "wrong")
            ),
        },
    ):
        if error:
            with pytest.raises(ValueError, match=error):
                verify(tmp_path / "model.gguf", tmp_path)
        else:
            assert verify(tmp_path / "model.gguf", tmp_path) == revision
