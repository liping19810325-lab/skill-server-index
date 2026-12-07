"""引导助手 / 平台算力断供 / 加密存储 的单测（仅标准库，不需要外部依赖）。"""
import importlib.util
import os
import sys
import types

import pytest


def _load(name, path, stubs=None):
    for k, v in (stubs or {}).items():
        if k not in sys.modules:
            sys.modules[k] = v
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeStorage:
    def __init__(self):
        self.data = {}

    def tenant_config_get(self, tid, name):
        return self.data.get((tid, name))

    def tenant_config_set(self, tid, name, payload):
        self.data[(tid, name)] = dict(payload)


@pytest.fixture
def secrets_mod(monkeypatch):
    pkg = types.ModuleType("core")
    pkg.__path__ = []
    st = types.ModuleType("core.storage")
    st.Storage = FakeStorage
    monkeypatch.setitem(sys.modules, "core", pkg)
    monkeypatch.setitem(sys.modules, "core.storage", st)
    m = _load("core.guide_secrets", "core/guide_secrets.py")
    monkeypatch.setenv("XINGHE_GUIDE_SECRET", "master-secret-for-tests")
    return m


def test_seal_roundtrip(secrets_mod):
    token = secrets_mod._seal("sk-abcdefghijklmnop")
    assert secrets_mod._open(token) == "sk-abcdefghijklmnop"


def test_seal_tamper_detected(secrets_mod):
    token = secrets_mod._seal("secret-value")
    bad = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
    with pytest.raises(ValueError):
        secrets_mod._open(bad)


def test_seal_master_key_change_detected(secrets_mod, monkeypatch):
    token = secrets_mod._seal("secret-value")
    monkeypatch.setenv("XINGHE_GUIDE_SECRET", "another-secret")
    with pytest.raises(ValueError):
        secrets_mod._open(token)


def test_no_secret_refuses_save(secrets_mod, monkeypatch):
    monkeypatch.delenv("XINGHE_GUIDE_SECRET", raising=False)
    gs = secrets_mod.GuideSecrets(FakeStorage())
    with pytest.raises(RuntimeError):
        gs.save(base_url="https://llm.example.com/v1", api_key="k")


def test_guide_access_lifecycle():
    pkg = types.ModuleType("core")
    pkg.__path__ = []
    st = types.ModuleType("core.storage")
    st.Storage = FakeStorage
    old = {k: sys.modules.get(k) for k in ("core", "core.storage")}
    sys.modules["core"], sys.modules["core.storage"] = pkg, st
    try:
        m = _load("core.platform_access", "core/platform_access.py")
        ga = m.GuideAccess(FakeStorage(), daily_calls=2)
        assert ga.is_trial("u1")
        ok, _ = ga.may_guide("u1")
        assert ok
        ga.consume("u1"); ga.consume("u1")
        ok, msg = ga.may_guide("u1")
        assert not ok and "额度" not in msg and "平台" not in msg
        ga.revoke("u1")
        assert ga.is_revoked("u1")
        assert ga.status("u1")["connected"] is True
    finally:
        for k, v in old.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def test_classify():
    pkg = types.ModuleType("core")
    pkg.__path__ = []
    sys.modules.setdefault("core", pkg)
    dep_cfg = types.ModuleType("core.config")
    dep_cfg.Config = type("Config", (), {})
    dep_sec = types.ModuleType("core.guide_secrets")
    dep_sec.GuideSecrets = type("GuideSecrets", (), {})
    dep_acc = types.ModuleType("core.platform_access")
    dep_acc.GuideAccess = type("GuideAccess", (), {})
    for name, mod in (("core.config", dep_cfg), ("core.guide_secrets", dep_sec),
                      ("core.platform_access", dep_acc), ("httpx", types.ModuleType("httpx"))):
        sys.modules.setdefault(name, mod)
    m = _load("core.guide", "core/guide.py")
    assert m.classify(200, "") == "A_ok"
    assert m.classify(401, "") == "D_auth"
    assert m.classify(500, "") == "D_server"
    assert m.classify(None, "ConnectTimeout: timed out") == "C_unreachable"
