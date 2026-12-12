"""下载模型（eda_agent/sim/fetch_models.py）：哈希不对不写文件，写出来的文件前后都加上说明。不联网。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from eda_agent.sim.fetch_models import DOWNLOADS, Download, assemble
from eda_agent.sim.spice_lib import parse_library

RAW = b"* test\r\n.SUBCKT LM393 1 2 3 4 5\r\nR1 1 2 1k\r\n.ENDS\r\n\x1a"


def item(raw: bytes = RAW) -> Download:
    lm393 = DOWNLOADS[0]
    return Download(
        name="x.lib",
        url="https://example.invalid/x",
        sha256=hashlib.sha256(raw).hexdigest(),
        header=lm393.header,
        footer=lm393.footer,
    )


def test_a_wrong_hash_is_refused() -> None:
    with pytest.raises(ValueError, match="SHA-256"):
        assemble(item(), RAW + b" ")


def test_the_text_is_kept_and_the_dual_wrapper_is_appended() -> None:
    text = assemble(item(), RAW)
    assert "\r" not in text and "\x1a" not in text
    assert text.startswith("* LM393 voltage comparator")
    assert "R1 1 2 1k\n.ENDS\n*\n* [eda_agent]" in text
    entries = parse_library(text)
    assert entries["lm393"].ports == ("1", "2", "3", "4", "5")
    assert entries["lm393_dual"].ports[-1] == "VCC"


def test_the_lm393_download_is_pinned_to_a_commit_and_a_hash() -> None:
    lm393 = DOWNLOADS[0]
    assert lm393.name == "lm393.lib"
    assert "/b4d5ec95502d7fd4714e8a1b6d88427f43a8ef9e/" in lm393.url
    assert len(lm393.sha256) == 64


def test_the_model_is_not_in_git(tmp_path: Path) -> None:
    from eda_agent.config import REPO_ROOT

    ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "models/lm393.lib" in ignore
