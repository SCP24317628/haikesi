"""Fixed local vision parameters. No remote configuration or data sources."""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    recheck_seconds: float = 5.0
    pending_seconds: float = .9
    low_match_reads: int = 3
    group_confirm: bool = True
    idle_ocr_guard: bool = True


def feature(name: str) -> bool:
    """Algorithm branches fixed at build time; never remotely controlled."""
    return name in {
        "count_switch", "four_choice", "layout_memory", "size_memory",
        "title_priority", "full_scan_narrow", "same_name_once", "row_geometry",
        "strip_probe", "shard_skip", "bang_strict",
    }


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
