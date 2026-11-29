"""争用红测：双会话抢「扣湿交割互斥」不得无锁双成。

并发争用占位键固定为「扣湿交割互斥」。败方只登记争用痕（lock_events
action='contend'），禁写正式占成。本文件独立测源，不与他测共享库。
"""
from __future__ import annotations

import threading
import uuid

import pytest
from fastapi.testclient import TestClient

import db as dbmod
from app import app
from locks import SETTLE_MUTEX_KEY

PAYLOAD_LOT = 3
PAYLOAD_CERT = 2


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "feat_moist_settle_race.db")
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client, username="assayer", password="assay123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _code(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _posted(client) -> list[dict]:
    return [r for r in client.get("/api/settle", headers=_auth(client)).json() if r["status"] == "posted"]


def _lock_cut(client, lot_id: int, cut_pct: float = 7.0) -> dict:
    h = _auth(client)
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": _code("MC-RACE"), "lot_id": lot_id, "cut_pct": cut_pct},
    ).json()
    assert client.post(f"/api/moisture/{mc['id']}/lock", headers=h).status_code == 200
    return mc


def test_settle_mutex_rejects_second_holder(client):
    """互斥键被占用时，第二会话回写交割吨须整笔拒写并落争用痕。"""
    h1 = _auth(client, "assayer", "assay123")
    h2 = _auth(client, "admin", "admin123")
    assert client.post(
        "/api/locks/acquire",
        headers=h1,
        json={"resource_key": SETTLE_MUTEX_KEY, "reason": "手工占位"},
    ).status_code == 200

    mc = _lock_cut(client, PAYLOAD_LOT)
    before = len(_posted(client))
    r = client.post(
        "/api/settle/post",
        headers=h2,
        json={
            "code": _code("ST-LOSE"),
            "lot_id": PAYLOAD_LOT,
            "grade_cert_id": PAYLOAD_CERT,
            "moisture_cut_id": mc["id"],
        },
    )
    assert r.status_code == 409, r.text
    assert SETTLE_MUTEX_KEY in str(r.json().get("detail"))
    assert len(_posted(client)) == before, "败方不得写正式占成"

    events = client.get("/api/locks", headers=h2).json()
    contends = [e for e in events if e["resource_key"] == SETTLE_MUTEX_KEY and e["action"] == "contend"]
    assert contends, "败方须登记争用痕"


def test_duel_two_sessions_only_one_wins(client):
    """双会话并发抢「扣湿交割互斥」：恰一方成功，另一方零正式改。"""
    h1 = _auth(client, "assayer", "assay123")
    h2 = _auth(client, "admin", "admin123")
    mc = _lock_cut(client, PAYLOAD_LOT)
    barrier = threading.Barrier(2)
    results: list[tuple[str, int]] = []
    lockf = threading.Lock()

    def _run(tag: str, headers: dict) -> None:
        c = TestClient(app)
        barrier.wait()
        r = c.post(
            "/api/settle/post",
            headers=headers,
            json={
                "code": _code(f"ST-{tag}"),
                "lot_id": PAYLOAD_LOT,
                "grade_cert_id": PAYLOAD_CERT,
                "moisture_cut_id": mc["id"],
            },
        )
        with lockf:
            results.append((tag, r.status_code))
        c.close()

    before = len(_posted(client))
    threads = [
        threading.Thread(target=_run, args=("A", h1)),
        threading.Thread(target=_run, args=("B", h2)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(results) == 2
    codes = sorted(s for _, s in results)
    assert codes == [200, 409], results
    assert len(_posted(client)) == before + 1, "双成即红：正式吨册只可增一行"

    events = client.get("/api/locks", headers=h1).json()
    contends = [e for e in events if e["resource_key"] == SETTLE_MUTEX_KEY and e["action"] == "contend"]
    assert len(contends) >= 1, "败方须落争用痕"


def test_release_allows_next_holder(client):
    """占位键释放后，下一会话可正常回写，正式行恰 +1。"""
    h1 = _auth(client, "assayer", "assay123")
    h2 = _auth(client, "admin", "admin123")
    assert client.post(
        "/api/locks/acquire", headers=h1, json={"resource_key": SETTLE_MUTEX_KEY}
    ).status_code == 200
    assert client.post(
        "/api/locks/release", headers=h1, json={"resource_key": SETTLE_MUTEX_KEY}
    ).status_code == 200
    mc = _lock_cut(client, PAYLOAD_LOT)
    before = len(_posted(client))
    r = client.post(
        "/api/settle/post",
        headers=h2,
        json={
            "code": _code("ST-AFTER"),
            "lot_id": PAYLOAD_LOT,
            "grade_cert_id": PAYLOAD_CERT,
            "moisture_cut_id": mc["id"],
        },
    )
    assert r.status_code == 200, r.text
    assert len(_posted(client)) == before + 1
