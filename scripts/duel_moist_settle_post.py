#!/usr/bin/env python
"""对打压测脚本 duel_moist_settle_post —— 双会话抢「扣湿交割互斥」。

用法：
    PYTHONPATH=backend python scripts/duel_moist_settle_post.py

行为：造一张已锁扣湿，令两个独立会话并发回写同一扣湿的交割吨，
断言恰一方 200、另一方 409，正式吨册只增一行，败方留争用痕。
退出码 0 表示守门通过；1 表示红（双成或零争用痕）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402
from app import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from locks import SETTLE_MUTEX_KEY  # noqa: E402


def _login(c: TestClient, username: str, password: str) -> dict:
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="duel_moist_"))
    dbmod.DB_PATH = tmp / "duel.db"
    dbmod.init_db()
    c = TestClient(app)
    h1 = _login(c, "assayer", "assay123")
    h2 = _login(c, "admin", "admin123")
    mc = c.post("/api/moisture", headers=h1, json={"code": "MC-DUEL", "lot_id": 3, "cut_pct": 7.0}).json()
    assert c.post(f"/api/moisture/{mc['id']}/lock", headers=h1).status_code == 200

    results: list[tuple[str, int]] = []
    guard = threading.Lock()
    barrier = threading.Barrier(2)

    def runner(tag: str, headers: dict) -> None:
        sess = TestClient(app)
        barrier.wait()
        r = sess.post(
            "/api/settle/post",
            headers=headers,
            json={"code": f"ST-DUEL-{tag}", "lot_id": 3, "grade_cert_id": 2, "moisture_cut_id": mc["id"]},
        )
        with guard:
            results.append((tag, r.status_code))
        sess.close()

    threads = [
        threading.Thread(target=runner, args=("A", h1)),
        threading.Thread(target=runner, args=("B", h2)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    posted = [
        r
        for r in c.get("/api/settle", headers=h1).json()
        if r["status"] == "posted" and r["moisture_cut_id"] == mc["id"]
    ]
    events = c.get("/api/locks", headers=h1).json()
    contends = [e for e in events if e["resource_key"] == SETTLE_MUTEX_KEY and e["action"] == "contend"]
    codes = sorted(s for _, s in results)

    print(f"results={results} posted_rows={len(posted)} contend_traces={len(contends)}")
    ok = codes == [200, 409] and len(posted) == 1 and len(contends) >= 1
    if ok:
        print("PASS 扣湿交割互斥：单成单败，败方留痕，正式吨册零多加")
        return 0
    print("FAIL 双成或零争用痕（红）")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
