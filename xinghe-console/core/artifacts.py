"""资产库：内容寻址 + 血缘。

产物仍留在 runs/<run_id>/ 下便于查看，同时把字节写入 data/artifacts/<aa>/<hash>.<ext>，
每次登记追加一行 index.jsonl，记录 run_id / step / kind / prompt / seed / 父产物哈希。
下次同样提示词+种子可以直接命中，不再重复烧卡。
"""
from __future__ import annotations

import hashlib
from .paths import ensure_dir
import json
import shutil
from pathlib import Path
from typing import Any


class ArtifactStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        ensure_dir(self.root)
        self.index = self.root / "index.jsonl"

    def _hash_file(self, path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def register(
        self,
        path: Path | str,
        *,
        run_id: str,
        step: str,
        kind: str,
        name: str = "",
        meta: dict[str, Any] | None = None,
        parents: list[str] | None = None,
    ) -> dict[str, Any]:
        p = Path(path)
        if not p.exists():
            return {}
        digest = self._hash_file(p)
        ext = p.suffix or ""
        target = self.root / digest[:2] / f"{digest}{ext}"
        ensure_dir(target.parent)
        if not target.exists():
            try:
                target.hardlink_to(p)
            except OSError:
                shutil.copyfile(p, target)
        entry = {
            "sha256": digest,
            "store_path": str(target),
            "run_id": run_id,
            "step": step,
            "kind": kind,
            "name": name or p.name,
            "meta": meta or {},
            "parents": parents or [],
            "size": p.stat().st_size,
        }
        with open(self.index, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return {"sha256": digest, "store_path": str(target), "parents": parents or []}

    def by_hash(self, digest: str) -> dict | None:
        if not self.index.exists():
            return None
        for line in self.index.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except Exception:
                continue
            if item.get("sha256") == digest:
                return item
        return None

    def stats(self) -> dict:
        if not self.index.exists():
            return {"count": 0, "bytes": 0}
        rows = []
        for line in self.index.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
        return {
            "count": len(rows),
            "bytes": sum(int(r.get("size") or 0) for r in rows),
            "by_kind": {k: sum(1 for r in rows if r.get("kind") == k)
                        for k in sorted({str(r.get("kind")) for r in rows})},
        }
