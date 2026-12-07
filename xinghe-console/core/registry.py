"""行业包注册表。

只认目录约定：
    packs/<pack_id>/pack.yaml   -> 元信息
    packs/<pack_id>/state.py    -> <StateCls>
    packs/<pack_id>/graph.py    -> def build(ctx) -> StateGraph

底座代码里不出现任何行业名字，靠扫描目录自动发现。
新增一个行业 = 加一个文件夹，不用动引擎。
"""
from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml


@dataclass
class PackSpec:
    id: str
    name: str
    version: str
    description: str
    dir: Path
    manifest: dict
    state_cls: Any
    build: Callable
    requires: list[str] = field(default_factory=list)
    options: dict = field(default_factory=dict)
    stations: list[dict] = field(default_factory=list)
    # 这个包配了哪些外部工作台（选中它时大屏才出现对应按钮）：[{key,label,url,desc}]
    apps: list[dict] = field(default_factory=list)
    is_default: bool = False
    # 软删除：隐藏后前端不再展示、不能下单，但仍留在磁盘上，随时可恢复
    hidden: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "requires": self.requires,
            "options": self.options,
            "stations": self.stations,
            "apps": self.apps,
            "is_default": self.is_default,
            "hidden": self.hidden,
            "builtin": self.id in _BUILTIN_PACK_IDS,
        }


# 内置包：只能隐藏/恢复，不允许物理删除
_BUILTIN_PACK_IDS = {"manju", "manju_auto", "apparel"}


class Registry:
    def __init__(self, packs_root: Path, project_root: Path | None = None):
        self.packs_root = Path(packs_root)
        self.project_root = Path(project_root) if project_root else self.packs_root.parent
        self._packs: dict[str, PackSpec] = {}
        # 隐藏清单落 data/，与部署卷一起持久化；重启/重建都不丢
        self.hidden_path = self.project_root / "data" / "pack_hidden.json"

    def _load_hidden(self) -> set[str]:
        try:
            import json
            raw = json.loads(self.hidden_path.read_text(encoding="utf-8"))
            return {str(x) for x in raw} if isinstance(raw, list) else set()
        except Exception:
            return set()

    def save_hidden(self, hidden_ids: set[str]) -> None:
        import json
        self.hidden_path.parent.mkdir(parents=True, exist_ok=True)
        self.hidden_path.write_text(
            json.dumps(sorted(hidden_ids), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._hidden = set(hidden_ids)

    def load_all(self, *, reload: bool = False) -> dict[str, PackSpec]:
        if self._packs and not reload:
            return self._packs
        self._packs.clear()
        hidden = self._load_hidden()
        if str(self.project_root) not in sys.path:
            sys.path.insert(0, str(self.project_root))
        for d in sorted(self.packs_root.iterdir()) if self.packs_root.exists() else []:
            manifest_path = d / "pack.yaml"
            if not d.is_dir() or not manifest_path.exists():
                continue
            spec = self._load_one(d, manifest_path)
            spec.hidden = spec.id in hidden
            self._packs[spec.id] = spec
        return self._packs

    def _load_one(self, d: Path, manifest_path: Path) -> PackSpec:
        m = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        pack_id = m.get("id") or d.name
        entry = m.get("entry", "graph:build")
        state_ref = m.get("state", "state:State")
        mod_name, _, fn_name = entry.partition(":")
        state_mod, _, state_cls = state_ref.partition(":")

        graph_module = importlib.import_module(f"packs.{d.name}.{mod_name}")
        graph_module = importlib.reload(graph_module) if mod_name in sys.modules else graph_module
        state_module = importlib.import_module(f"packs.{d.name}.{state_mod}")

        return PackSpec(
            id=pack_id,
            name=m.get("name", pack_id),
            version=str(m.get("version", "0.0.0")),
            description=m.get("description", ""),
            dir=d,
            manifest=m,
            state_cls=getattr(state_module, state_cls),
            build=getattr(graph_module, fn_name),
            requires=list(m.get("requires") or []),
            options=dict(m.get("options") or {}),
            stations=list(m.get("stations") or []),
            apps=list(m.get("apps") or []),
            is_default=bool(m.get("is_default") or False),
        )

    def get(self, pack_id: str) -> PackSpec:
        packs = self.load_all()
        if pack_id not in packs:
            raise KeyError(f"未安装行业包：{pack_id}，已安装：{list(packs)}")
        return packs[pack_id]

    def list(self) -> list[dict]:
        return [p.to_dict() for p in self.load_all().values()]
