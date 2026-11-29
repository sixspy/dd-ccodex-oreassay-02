"""甲路径红测：扣湿未锁定禁止回写交割吨（正式吨册零增）。

本文件独占「扣湿未锁回写」写口红测：先造「MC-FE-01 unlocked 直接 post
settle tonnes」的复现链，失败测盯甲侧整笔拒写；另附乙路径影子草案升正的
零增断言。正确性口径：扣湿交割正确性口径。甲、乙两侧语义不得混用。
"""
from __future__ import annotations

import time
import uuid

import pytest
from fastapi.testclient import TestClient

import db as dbmod
from app import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "feat_moist_settle_write.db")
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client, username="assayer", password="assay123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _code(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _official_posted(client) -> list[dict]:
    rows = client.get("/api/settle", headers=_auth(client)).json()
    return [r for r in rows if r["status"] == "posted"]


def _unlock_mc_fe_01() -> None:
    """复现链第一步：把 MC-FE-01 打成未锁，但同矿批另锁一张扣湿单。"""
    with dbmod.connect() as conn:
        conn.execute(
            "UPDATE moisture_cuts SET status='draft', locked_at=NULL, locked_by='' "
            "WHERE code='MC-FE-01'"
        )
        conn.commit()


def _lock_aux_cut(client, lot_id: int) -> dict:
    h = _auth(client)
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": _code("MC-AUX"), "lot_id": lot_id, "cut_pct": 8.0},
    ).json()
    r = client.post(f"/api/moisture/{mc['id']}/lock", headers=h)
    assert r.status_code == 200, r.text
    return mc


def test_unlocked_mc_fe_01_cannot_write_official_settle(client):
    """甲：MC-FE-01 未锁，即使同批另一张扣湿单已锁，也不得增正式交割吨。"""
    _unlock_mc_fe_01()
    _lock_aux_cut(client, lot_id=3)  # 让旧口径的“同批有锁”假门通过
    before = len(_official_posted(client))

    r = client.post(
        "/api/settle/post",
        headers=_auth(client),
        json={
            "code": _code("ST-BAD"),
            "lot_id": 3,
            "grade_cert_id": 2,
            "moisture_cut_id": 1,  # MC-FE-01，未锁
        },
    )
    assert r.status_code == 409, r.text
    detail = str(r.json().get("detail"))
    assert "MC-FE-01" in detail, detail
    assert "dry_tonnes" in detail and "payable_cu_t" in detail, detail

    after = len(_official_posted(client))
    assert after == before, "未锁扣湿不得使正式交割吨行增长"

    logs = client.get(
        "/api/audit", headers=_auth(client), params={"action": "settle.reject"}
    ).json()
    assert any(
        "MC-FE-01" in x["detail"] and "dry_tonnes" in x["detail"] for x in logs
    ), "拒写须写扣湿号与吨位列对照"


def test_locked_moisture_still_posts(client):
    """甲：扣湿已锁时正常回写，正式行恰好 +1。"""
    h = _auth(client)
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": _code("MC-OK"), "lot_id": 3, "cut_pct": 7.5},
    ).json()
    assert client.post(f"/api/moisture/{mc['id']}/lock", headers=h).status_code == 200
    before = len(_official_posted(client))
    r = client.post(
        "/api/settle/post",
        headers=h,
        json={
            "code": _code("ST-OK"),
            "lot_id": 3,
            "grade_cert_id": 2,
            "moisture_cut_id": mc["id"],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "posted"
    assert len(_official_posted(client)) == before + 1


def test_shadow_intent_keeps_official_zero_then_atomic_promote(client):
    """乙：未锁意图只落影子交割吨草案；锁定后原子升正，正式行恰 +1。"""
    h = _auth(client)
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": _code("MC-SH"), "lot_id": 1, "cut_pct": 7.8},
    ).json()
    before = len(_official_posted(client))

    r = client.post(
        "/api/settle/shadow",
        headers=h,
        json={
            "code": _code("ST-SH"),
            "lot_id": 1,
            "grade_cert_id": 1,
            "moisture_cut_id": mc["id"],
        },
    )
    assert r.status_code == 200, r.text
    shadow = r.json()
    assert shadow["status"] == "draft"
    assert shadow.get("official_delta") == 0
    assert len(_official_posted(client)) == before, "影子草案不得增正式吨"

    listed = client.get("/api/settle/shadow", headers=h).json()
    assert any(s["id"] == shadow["id"] and s["status"] == "draft" for s in listed)

    lock = client.post(f"/api/moisture/{mc['id']}/lock", headers=h)
    assert lock.status_code == 200, lock.text
    assert shadow["id"] in lock.json().get("promoted_shadows", [])
    assert lock.json().get("official_delta") == 1

    after_rows = _official_posted(client)
    assert len(after_rows) == before + 1
    assert any(r["moisture_cut_id"] == mc["id"] for r in after_rows)

    shadows = {s["id"]: s for s in client.get("/api/settle/shadow", headers=h).json()}
    assert shadows[shadow["id"]]["status"] == "promoted"
    assert shadows[shadow["id"]]["settle_id"] is not None


def test_shadow_promote_requires_lock(client):
    """乙：扣湿未锁时不得把影子草案升正（无第三路部分过账）。"""
    h = _auth(client)
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": _code("MC-SH2"), "lot_id": 1, "cut_pct": 6.0},
    ).json()
    shadow = client.post(
        "/api/settle/shadow",
        headers=h,
        json={
            "code": _code("ST-SH2"),
            "lot_id": 1,
            "grade_cert_id": 1,
            "moisture_cut_id": mc["id"],
        },
    ).json()
    before = len(_official_posted(client))
    r = client.post(f"/api/settle/shadow/{shadow['id']}/promote", headers=h)
    assert r.status_code == 409, r.text
    assert len(_official_posted(client)) == before


def test_duplicate_post_on_same_cut_is_rejected(client):
    """甲：同一扣湿重复回写须拒，正式吨册只留一行，争用痕留档。"""
    h = _auth(client)
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": _code("MC-DUP"), "lot_id": 3, "cut_pct": 7.0},
    ).json()
    assert client.post(f"/api/moisture/{mc['id']}/lock", headers=h).status_code == 200
    payload = {
        "code": _code("ST-DUP"),
        "lot_id": 3,
        "grade_cert_id": 2,
        "moisture_cut_id": mc["id"],
    }
    assert client.post("/api/settle/post", headers=h, json=payload).status_code == 200
    before = len(_official_posted(client))
    payload["code"] = _code("ST-DUP2")
    r = client.post("/api/settle/post", headers=h, json=payload)
    assert r.status_code == 409, r.text
    assert "禁重复过账" in str(r.json().get("detail"))
    assert len(_official_posted(client)) == before

    events = client.get("/api/locks", headers=h).json()
    assert any(
        e["resource_key"] == "扣湿交割互斥" and e["action"] == "contend" for e in events
    ), "重复回写须留争用痕"


def test_unmatched_cut_lot_is_not_silently_accepted(client):
    """甲：扣湿单与矿批不匹配须拒，不得拿别批锁定单冒充。"""
    h = _auth(client)
    r = client.post(
        "/api/settle/post",
        headers=h,
        json={
            "code": _code("ST-MIS"),
            "lot_id": 1,
            "grade_cert_id": 1,
            "moisture_cut_id": 1,  # MC-FE-01 属 lot 3
        },
    )
    assert r.status_code == 404, r.text


def test_settle_readiness_blocks_unlocked_lot(client):
    """矿批页面：未锁扣湿时前置联检须判不可交割。"""
    h = _auth(client)
    ready = client.get("/api/lots/1/settle-readiness", headers=h).json()
    assert ready["moisture_locked"] is False
    assert ready["settle_ready"] is False
    assert "扣湿未锁定" in ready["blocked_reason"]
    assert ready["rule"] == "扣湿未锁定禁止回写交割吨"


def test_shift_note_sealed_no_amend(client):
    """扣湿班交班：只写争用键与拒因，夹治理话术拒收，签字后禁改口。"""
    h = _auth(client)
    bad = client.post(
        "/api/shift-notes",
        headers=h,
        json={"lot_id": 3, "contention_key": "扣湿交割互斥", "reject_reason": "治理侧意见"},
    )
    assert bad.status_code == 409, bad.text
    note = client.post(
        "/api/shift-notes",
        headers=h,
        json={"lot_id": 3, "contention_key": "扣湿交割互斥", "reject_reason": "MC-FE-01 未锁"},
    ).json()
    admin = _auth(client, "admin", "admin123")
    assert client.post(f"/api/shift-notes/{note['id']}/sign", headers=admin).status_code == 200
    amended = client.post(
        f"/api/shift-notes/{note['id']}/amend",
        headers=h,
        json={"lot_id": 3, "contention_key": "扣湿交割互斥", "reject_reason": "改口"},
    )
    assert amended.status_code == 409, amended.text
