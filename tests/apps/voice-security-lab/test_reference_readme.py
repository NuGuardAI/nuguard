"""Check documented shell setup without downloading model artifacts."""

import re
import subprocess
from pathlib import Path


def _reference():
    text = Path(__file__).with_name("README.md").read_text()
    part = text.split("## Optional local model experiment", 1)[1].split("## Provenance", 1)[0]
    return part, re.findall(r"```bash\n(.*?)```", part, re.S)


def test_reference_blocks_parse():
    _, blocks = _reference()
    assert len(blocks) == 4
    for block in blocks:
        subprocess.run(["bash", "-n"], input=block, text=True, check=True)


def test_reference_checksum_and_port():
    section, _ = _reference()
    assert "printf '%s  %s" in section
    assert "sha256sum -c -" in section
    assert "--port 9931 -c 2048" in section
    assert " -p 9931 " not in section
    assert chr(92) * 2 + "\n" not in section
