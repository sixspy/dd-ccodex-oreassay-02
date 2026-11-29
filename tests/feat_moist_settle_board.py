"""乙路径红测：交割吨总览联检（未锁扣湿不得显示为已过账齐套假绿）。

交付乙槽专文：交割扣湿与吨册落账须同窗联检。本文件只核扣湿锁定戳与吨列，
不复读化验交割独白，禁借港驳与铁精复检话术。正确性口径：扣湿交割正确性口径。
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
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "feat_moist_settle_board.db")
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _auth(client, username="assayer", password="assay123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _code(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _board(client, h) -> dict[int, dict]:
    r = client.get("/api/settle/board", headers=h)
    assert r.status_code == 200, r.text
    return {row["lot_id"]: row for row in r.json()["rows"]}


def _legacy_post_unlocked(lot_id: int, cert_id: int, cut_id: int, dry: float) -> None:
    """绕过服务，直接造一条“未锁扣湿却已过账”的历史脏行。"""
    with dbmod.connect() as conn:
        conn.execute(
            "INSERT INTO settle_tonnes(code,lot_id,grade_cert_id,moisture_cut_id,dry_tonnes,"
            "payable_cu_t,status,posted_at,posted_by,note) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                _code("ST-LEGACY"),
                lot_id,
                cert_id,
                cut_id,
                dry,
                0.0,
                "posted",
                time.time(),
                "legacy",
                "历史脏行",
            ),
        )
        conn.commit()


def test_unlocked_moisture_tonnes_not_green(client):
    """MC-FE-01 打成未锁后，即使吨册仍有已过账行，总览也不得判齐套假绿。"""
    with dbmod.connect() as conn:
        conn.execute(
            "UPDATE moisture_cuts SET status='draft', locked_at=NULL, locked_by='' "
            "WHERE code='MC-FE-01'"
        )
        conn.commit()
    h = _auth(client)
    board = _board(client, h)
    row = board[3]
    assert row["moisture_locked"] is False
    assert row["green"] is False
    assert row["false_green"] is True, "未锁扣湿却有吨列须亮假绿告警"
    assert "未锁" in row["blocked_reason"]

    d = client.get("/api/dashboard", headers=h).json()
    assert d["settle_board"]["false_green_lots"] >= 1
    assert 3 not in d["settle_board"]["green_lot_ids"]
    assert d["settle_board"]["unlocked_with_tonnes"] >= 1


def test_locked_moisture_lot_is_green_and_triple_signed(client):
    """扣湿已锁 + 吨册已过账：三联签齐备才算齐套绿。"""
    h = _auth(client)
    board = _board(client, h)
    row = board[3]
    assert row["moisture_locked"] is True
    assert row["posted_count"] >= 1
    assert row["green"] is True
    assert row["false_green"] is False

    lock = row["moisture_lock"]
    assert lock["code"] == "MC-FE-01"
    assert lock["locked_by"] and lock["locked_at"]
    assert row["settle_post"]["posted_by"] and row["settle_post"]["posted_at"]
    assert row["settle_post"]["rows"] >= 1
    assert row["audit_links"], "三联签须含审计留痕"
    assert row["triple_signed"] is True

    d = client.get("/api/dashboard", headers=h).json()
    assert 3 in d["settle_board"]["green_lot_ids"]


def test_shadow_draft_not_counted_as_posted(client):
    """影子交割吨草案不得进入已过账计数，也不得让总览变绿。"""
    h = _auth(client)
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": _code("MC-BOARD"), "lot_id": 2, "cut_pct": 5.5},
    ).json()
    before = client.get("/api/dashboard", headers=h).json()["settle_board"]
    shadow = client.post(
        "/api/settle/shadow",
        headers=h,
        json={
            "code": _code("ST-BOARD"),
            "lot_id": 2,
            "grade_cert_id": 1,
            "moisture_cut_id": mc["id"],
        },
    ).json()
    board = _board(client, h)
    row = board[2]
    assert row["draft_count"] >= 1
    assert row["green"] is False
    assert row["false_green"] is False
    assert row["moisture_locked"] is False

    after = client.get("/api/dashboard", headers=h).json()["settle_board"]
    assert after["posted_total"] == before["posted_total"], "草案不得计为已过账"
    assert after["shadow_draft_total"] == before["shadow_draft_total"] + 1


def test_board_is_read_only_derived(client):
    """司磅员禁止只改交割吨页角标：板面字段须全部由库派生，不可被改写。"""
    h = _auth(client)
    r = client.post(
        "/api/settle/board",
        headers=h,
        json={"lot_id": 3, "green": True},
    )
    assert r.status_code in (404, 405), "板面不得接受写入"
    row = _board(client, h)[3]
    assert row["green"] is True
    assert "computed_at" in row
