"""v0.6 能力测试：在 mock 模式下覆盖配置优先级、step 账本、质量门禁、单格重做、规划与 API。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.config import Config
from core.engine import Engine
from core.verifier import QualityGateError, verify_step

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def engine(tmp_path):
    cfg = Config.load(ROOT / "config" / "base.yaml")
    cfg.app.mock = True
    cfg.app.data_dir = str(tmp_path / "data")
    eng = Engine(cfg, worker=False)
    return eng


def test_options_precedence(engine):
    eng = engine
    rid = eng.submit(pack_id="manju", user_prompt="青瓷复仇短剧",
                     options={"max_shots": 2, "human_review": True})
    meta = eng.storage.get(rid)
    opts = meta["options"]
    assert opts["max_shots"] == 2                 # 单次覆盖
    assert opts["image_width"] == 1024            # 包级默认生效
    assert opts["human_review"] is True
    assert opts["review_steps"] == ["script"]     # 全局开关 → 默认审核工位


def test_step_ledger_idempotency(engine):
    eng = engine
    state_a = {"title": "A", "shots": [{"id": 1}], "options": {}}
    state_b = {"title": "B", "shots": [{"id": 1}], "options": {}}
    eng.storage.step_upsert("r1", "script", input_hash="abc", status="success",
                            delta={"title": "A"}, state=state_a)
    assert eng.storage.step_begin("r1", "script", "abc") is not None
    assert eng.storage.step_begin("r1", "script", "def") is None
    state = eng.storage.step_state("r1", "script")
    assert state["title"] == "A"


def test_quality_gate_blocks_bad_outputs():
    bad_publish = {"quality": {"degraded": ["图片生成缺 2 张"]}}
    with pytest.raises(QualityGateError):
        verify_step("manju", "publish", bad_publish, None, {})
    bad_render = {"shots": [{"id": 1}, {"id": 2}], "images": []}
    with pytest.raises(QualityGateError):
        verify_step("manju", "render", bad_render, None, {})
    ok = verify_step("manju", "render", {"shots": [{"id": 1}], "images": [{"path": "x"}]}, None, {})
    assert ok["ok"] is True


def test_run_writes_step_ledger_and_artifacts(engine):
    eng = engine
    rid = eng.submit(pack_id="manju", user_prompt="青瓷复仇短剧", options={"max_shots": 2})
    res = asyncio.run(eng.run(rid))
    assert res["status"] == "done"
    steps = eng.storage.steps(rid)
    names = [s["step"] for s in steps]
    assert "script" in names and "render" in names and "publish" in names
    assert all(s["status"] == "success" for s in steps)
    data = asyncio.run(eng.read_state(rid))
    assert data["state"]["artifacts"]
    hashes = [a.get("sha256") for a in data["state"]["artifacts"] if a.get("sha256")]
    assert len(hashes) >= 3
    assert eng.artifacts.stats()["count"] >= 3


def test_single_station_redo(engine):
    eng = engine

    async def scenario():
        rid = eng.submit(pack_id="manju", user_prompt="青瓷复仇短剧", options={"max_shots": 2})
        assert (await eng.run(rid))["status"] == "done"
        redone = eng.redo(rid, "render")
        assert redone["status"] == "queued" and redone["resumed_from_step"] is True
        rid2 = redone["run_id"]
        opts = eng.storage.get(rid2)["options"]
        assert opts["redo_from"] == "render" and opts.get("_seed")
        res = await eng.run(rid2)
        assert res["status"] == "done"
        steps2 = [s["step"] for s in eng.storage.steps(rid2)]
        assert "script" not in steps2
        assert "render" in steps2 and "publish" in steps2

    asyncio.run(scenario())


def test_planner_mock(engine):
    plan = asyncio.run(engine.plan("青瓷复仇短剧，冷青色国风"))
    assert plan["pack_id"] == "manju"
    assert plan["steps"] and plan["mode"] == "mock"
    plan2 = asyncio.run(engine.plan("新中式风衣设计", options={"human_review": True}))
    assert plan2["pack_id"] == "apparel"
    assert plan2["review_steps"]


def test_api_surface_and_auth(engine, monkeypatch):
    import api.server as srv

    client = TestClient(srv.app)
    with client:
        assert client.get("/health").status_code == 200
        assert "version" in client.get("/health").json()
        assert client.get("/packs").json()["packs"]
        plan = client.post("/plan", json={"prompt": "青瓷复仇短剧"}).json()
        assert plan["pack_id"] == "manju"
        assert "markdown" in client.get("/report").json()
        assert "count" in client.get("/artifacts/stats").json()

        srv.config.security.auth_token = "test-token"
        assert client.get("/runs").status_code == 401
        assert client.get("/runs", headers={"Authorization": "Bearer test-token"}).status_code == 200
        assert client.get("/dashboard").status_code == 200
        assert "test-token" in client.get("/dashboard").text
        srv.config.security.auth_token = ""
