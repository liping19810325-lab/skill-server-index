"""目录创建助手：先判断存在再 mkdir，避开某些沙箱对 exist_ok 的兼容问题。"""
from __future__ import annotations

from pathlib import Path


def ensure_dir(path: Path | str) -> Path:
    p = Path(path)
    if not p.exists():
        p.mkdir(parents=True, exist_ok=True)
    return p
