"""晨报：一页看清昨晚跑了多少、哪里降级、哪些还在等你。"""
from __future__ import annotations

from datetime import datetime


def build_report(store, date: str = "") -> dict:
    date = date or datetime.now().strftime("%Y-%m-%d")
    rows = store.list(limit=500)
    today = [r for r in rows if datetime.fromtimestamp(r.get("created_at") or 0).strftime("%Y-%m-%d") == date]
    counts: dict[str, int] = {}
    for r in today:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    waiting = [r for r in today if r["status"] == "waiting_human"]
    failed = [r for r in today if r["status"] == "failed"]
    degraded = []
    for r in today:
        summary = r.get("summary") or {}
        q = summary.get("quality") or {}
        if q.get("degraded"):
            degraded.append({"run_id": r["run_id"], "degraded": q["degraded"]})
    alerts = [a for a in store.alerts(200)
              if datetime.fromtimestamp(a.get("created_at") or 0).strftime("%Y-%m-%d") == date]

    lines = [
        f"# 星核晨报 · {date}", "",
        "## 总览", "",
        "| 状态 | 数量 |", "|---|---|",
    ]
    for k in ("done", "failed", "waiting_human", "cancelled", "running", "queued"):
        lines.append(f"| {k} | {counts.get(k, 0)} |")
    lines += ["", "## 需要你决策", ""]
    if waiting:
        for r in waiting:
            lines.append(f"- 待审：{r['run_id']} · {r.get('pack_id')} · {r.get('step')}")
    else:
        lines.append("- 无待审任务")
    if failed:
        lines += ["", "## 失败", ""]
        for r in failed:
            lines.append(f"- {r['run_id']}：{str(r.get('error') or '')[:160]}")
    if degraded:
        lines += ["", "## 质量降级", ""]
        for d in degraded:
            lines.append(f"- {d['run_id']}：{'；'.join(str(x) for x in d['degraded'][:3])}")
    if alerts:
        lines += ["", "## 告警", ""]
        for a in alerts[:30]:
            lines.append(f"- [{a['level']}] {a.get('message', '')}")
    return {
        "date": date, "counts": counts, "waiting": waiting, "failed": failed,
        "degraded": degraded, "alerts": alerts[:50], "markdown": "\n".join(lines),
    }
