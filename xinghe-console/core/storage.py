"""持久化台账：runs / queue / steps / memory / alerts。

图状态由 LangGraph checkpointer 存；这里存可检索元信息、durable queue、逐 step 账本，
以及记忆与告警。v0.6 起所有写操作都在同一个锁内，避免大屏读和 worker 写互相打架。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .paths import ensure_dir
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    pack_id     TEXT NOT NULL,
    prompt      TEXT,
    status      TEXT NOT NULL,
    step        TEXT,
    error       TEXT,
    out_dir     TEXT,
    options     TEXT,
    summary     TEXT,
    created_at  REAL,
    updated_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_runs_tenant ON runs(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);

CREATE TABLE IF NOT EXISTS queue (
    run_id      TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    priority    INTEGER DEFAULT 0,
    resume      INTEGER DEFAULT 0,
    created_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_queue_order ON queue(priority DESC, created_at);

CREATE TABLE IF NOT EXISTS steps (
    run_id      TEXT NOT NULL,
    step        TEXT NOT NULL,
    input_hash  TEXT,
    status      TEXT NOT NULL,
    delta_json  TEXT,
    state_json  TEXT,
    cost        REAL,
    error       TEXT,
    attempts    INTEGER DEFAULT 0,
    created_at  REAL,
    updated_at  REAL,
    PRIMARY KEY(run_id, step)
);
CREATE INDEX IF NOT EXISTS idx_steps_run ON steps(run_id, created_at);

CREATE TABLE IF NOT EXISTS memory (
    scope       TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT,
    confidence  REAL DEFAULT 1.0,
    updated_at  REAL,
    PRIMARY KEY(scope, key)
);

CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT,
    level       TEXT,
    message     TEXT,
    created_at  REAL
);

-- v0.8 多租户：每人自己的算力配置（key 单独加密落库，前端不回显）
CREATE TABLE IF NOT EXISTS tenant_config (
    tenant_id   TEXT NOT NULL,
    name        TEXT NOT NULL,
    payload     TEXT NOT NULL,
    updated_at  REAL,
    PRIMARY KEY(tenant_id, name)
);

-- 众测可观测：前端异常自动上报
CREATE TABLE IF NOT EXISTS client_errors (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id   TEXT,
    run_id      TEXT,
    level       TEXT,
    message     TEXT,
    stack       TEXT,
    url         TEXT,
    ua          TEXT,
    created_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_client_errors_time ON client_errors(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_client_errors_tenant ON client_errors(tenant_id, created_at DESC);
"""


class Storage:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        ensure_dir(self.db_path.parent)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- runs ----------
    def create(self, *, run_id: str, tenant_id: str, pack_id: str, prompt: str,
               out_dir: str, options: dict) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO runs(run_id,tenant_id,pack_id,prompt,status,step,out_dir,options,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (run_id, tenant_id, pack_id, prompt, "queued", "", out_dir,
                 json.dumps(options, ensure_ascii=False), now, now),
            )
            self._conn.commit()

    def update(self, run_id: str, **fields: Any) -> None:
        allowed = {"status", "step", "error", "summary", "options"}
        cols, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                continue
            cols.append(f"{k}=?")
            if k in ("summary", "options") and not isinstance(v, str):
                v = json.dumps(v, ensure_ascii=False)
            vals.append(v)
        if not cols:
            return
        cols.append("updated_at=?")
        vals.extend([time.time(), run_id])
        with self._lock:
            self._conn.execute(f"UPDATE runs SET {', '.join(cols)} WHERE run_id=?", vals)
            self._conn.commit()

    def get(self, run_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, *, tenant_id: str | None = None, pack_id: str | None = None,
             limit: int = 50) -> list[dict]:
        sql, args = "SELECT * FROM runs WHERE 1=1", []
        if tenant_id:
            sql += " AND tenant_id=?"
            args.append(tenant_id)
        if pack_id:
            sql += " AND pack_id=?"
            args.append(pack_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        d = dict(row)
        for k in ("options", "summary"):
            if d.get(k):
                try:
                    d[k] = json.loads(d[k])
                except Exception:
                    pass
        return d

    # ---------- durable queue ----------
    def enqueue(self, run_id: str, tenant_id: str, *, priority: int = 0, resume: bool = False) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO queue(run_id,tenant_id,priority,resume,created_at) VALUES(?,?,?,?,?)",
                (run_id, tenant_id, int(priority), 1 if resume else 0, time.time()),
            )
            self._conn.commit()

    def cancel_queue(self, run_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM queue WHERE run_id=?", (run_id,))
            self._conn.commit()

    def claim_next(self, *, global_limit: int, tenant_limit_fn) -> dict | None:
        """取一个可派发的任务；并发上限在这里真正生效。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT q.* FROM queue q ORDER BY q.priority DESC, q.created_at ASC"
            ).fetchall()
            active = self._conn.execute(
                "SELECT tenant_id, COUNT(*) n FROM runs WHERE status='running' GROUP BY tenant_id"
            ).fetchall()
            counts = {r["tenant_id"]: r["n"] for r in active}
            total = sum(counts.values())
            if total >= global_limit:
                return None
            for row in rows:
                tid = row["tenant_id"]
                if counts.get(tid, 0) >= tenant_limit_fn(tid):
                    continue
                self._conn.execute("DELETE FROM queue WHERE run_id=?", (row["run_id"],))
                self._conn.execute(
                    "UPDATE runs SET status='running', updated_at=? WHERE run_id=?",
                    (time.time(), row["run_id"]),
                )
                self._conn.commit()
                return dict(row)
            return None

    def queue_size(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM queue").fetchone()[0])

    def tenant_queue_size(self, tenant_id: str) -> int:
        with self._lock:
            return int(self._conn.execute(
                "SELECT COUNT(*) FROM queue WHERE tenant_id=?", (tenant_id,)
            ).fetchone()[0])

    def tenant_active(self, tenant_id: str) -> int:
        with self._lock:
            return int(self._conn.execute(
                "SELECT COUNT(*) FROM runs WHERE tenant_id=? AND status IN ('queued','running')",
                (tenant_id,),
            ).fetchone()[0])

    def queued_runs(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT run_id,tenant_id,resume FROM queue").fetchall()
        return [dict(r) for r in rows]

    # ---------- step ledger ----------
    def step_begin(self, run_id: str, step: str, input_hash: str) -> dict | None:
        """返回已成功且输入相同的记录 = 可跳过（幂等）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM steps WHERE run_id=? AND step=? AND status='success' AND input_hash=?",
                (run_id, step, input_hash),
            ).fetchone()
        return dict(row) if row else None

    def step_upsert(self, run_id: str, step: str, *, input_hash: str = "", status: str = "running",
                    delta: dict | None = None, state: dict | None = None, cost: float = 0.0,
                    error: str = "") -> None:
        with self._lock:
            old = self._conn.execute(
                "SELECT attempts,created_at FROM steps WHERE run_id=? AND step=?", (run_id, step)
            ).fetchone()
            attempts = int(old["attempts"] or 0) + 1 if old else 1
            created = old["created_at"] if old else time.time()
            self._conn.execute(
                "INSERT OR REPLACE INTO steps(run_id,step,input_hash,status,delta_json,state_json,cost,error,"
                "attempts,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, step, input_hash, status,
                 json.dumps(delta or {}, ensure_ascii=False, default=str),
                 json.dumps(state or {}, ensure_ascii=False, default=str),
                 cost, error, attempts, created, time.time()),
            )
            self._conn.commit()

    def steps(self, run_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM steps WHERE run_id=? ORDER BY created_at", (run_id,)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in ("delta_json", "state_json"):
                try:
                    d[k] = json.loads(d.get(k) or "{}")
                except Exception:
                    d[k] = {}
            out.append(d)
        return out

    def step_state(self, run_id: str, step: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT state_json FROM steps WHERE run_id=? AND step=? AND status='success'",
                (run_id, step),
            ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["state_json"] or "{}")
        except Exception:
            return None

    # ---------- memory / alerts ----------
    def memory_put(self, scope: str, key: str, value: str, confidence: float = 1.0) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO memory(scope,key,value,confidence,updated_at) VALUES(?,?,?,?,?)",
                (scope, key, value, confidence, time.time()),
            )
            self._conn.commit()

    def memory_list(self, scope: str = "", prefix: str = "", limit: int = 20) -> list[dict]:
        sql, args = "SELECT * FROM memory WHERE 1=1", []
        if scope:
            sql += " AND scope=?"
            args.append(scope)
        if prefix:
            sql += " AND key LIKE ?"
            args.append(prefix + "%")
        sql += " ORDER BY updated_at DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def memory_delete(self, scope: str, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM memory WHERE scope=? AND key=?", (scope, key))
            self._conn.commit()

    def alert(self, run_id: str, level: str, message: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO alerts(run_id,level,message,created_at) VALUES(?,?,?,?)",
                (run_id, level, str(message)[:500], time.time()),
            )
            self._conn.commit()

    def alerts(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM alerts ORDER BY created_at DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- tenant config（v0.8） ----------
    def tenant_config_get(self, tenant_id: str, name: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM tenant_config WHERE tenant_id=? AND name=?",
                (tenant_id, name),
            ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["payload"])
        except Exception:
            return None

    def tenant_config_set(self, tenant_id: str, name: str, payload: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO tenant_config(tenant_id,name,payload,updated_at) VALUES(?,?,?,?)",
                (tenant_id, name, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    def tenant_config_delete(self, tenant_id: str, name: str | None = None) -> None:
        with self._lock:
            if name:
                self._conn.execute(
                    "DELETE FROM tenant_config WHERE tenant_id=? AND name=?", (tenant_id, name)
                )
            else:
                self._conn.execute("DELETE FROM tenant_config WHERE tenant_id=?", (tenant_id,))
            self._conn.commit()

    # ---------- client errors（v0.8） ----------
    def client_error(self, *, tenant_id: str, run_id: str = "", level: str = "error",
                     message: str = "", stack: str = "", url: str = "", ua: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO client_errors(tenant_id,run_id,level,message,stack,url,ua,created_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (tenant_id, run_id, level, str(message)[:1000], str(stack)[:4000],
                 str(url)[:500], str(ua)[:300], time.time()),
            )
            self._conn.commit()

    def client_errors(self, *, tenant_id: str | None = None, limit: int = 100) -> list[dict]:
        sql, args = "SELECT * FROM client_errors WHERE 1=1", []
        if tenant_id:
            sql += " AND tenant_id=?"
            args.append(tenant_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    # ---------- 用量统计（v0.8） ----------
    def usage(self, *, tenant_id: str | None = None, limit: int = 100) -> list[dict]:
        sql = ("SELECT tenant_id, COUNT(*) runs, SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) done, "
               "SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) failed, "
               "MIN(created_at) first_at, MAX(created_at) last_at FROM runs")
        args: list[Any] = []
        if tenant_id:
            sql += " WHERE tenant_id=?"
            args.append(tenant_id)
        sql += " GROUP BY tenant_id ORDER BY last_at DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]
