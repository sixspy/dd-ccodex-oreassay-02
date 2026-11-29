"""交割吨位回写 — 甲/乙双路径。

甲路径（正式回写）：扣湿单未锁定 → 整笔拒写，正式吨册零增，并留拒写审计
（扣湿号 + 吨位列对照）。乙路径（影子草案）：未锁意图只落 draft 影子交割吨，
正式吨区零改；扣湿锁定后在锁定事务内原子升正。两路径语义不得混用。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list, record_change
from policies import (
    SETTLE_COLUMNS,
    acquire_settle_mutex,
    count_official_tonnes,
)
from locks import SETTLE_MUTEX_KEY, record_contention, release

router = APIRouter(prefix="/api/settle", tags=["settle"])


class SettleBody(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    lot_id: int
    grade_cert_id: int
    moisture_cut_id: int
    note: str = ""


def _list_settle_rows(conn, status: str | None = None, include_shadow_drafts: bool = False):
    q = (
        "SELECT st.*, l.code lot_code, mc.code moisture_code, mc.status moisture_status "
        "FROM settle_tonnes st "
        "JOIN ore_lots l ON l.id=st.lot_id "
        "JOIN moisture_cuts mc ON mc.id=st.moisture_cut_id WHERE 1=1"
    )
    args: list = []
    if not include_shadow_drafts:
        q += " AND NOT (st.status='draft')"
    if status:
        q += " AND st.status=?"
        args.append(status)
    q += " ORDER BY st.id DESC"
    return rows_to_list(conn.execute(q, args).fetchall())


@router.get("")
def list_settle(user=Depends(current_user)):
    with connect() as conn:
        return _list_settle_rows(conn)


def _insert_settle(conn, body: SettleBody, lot, cert, mc, status: str, actor: str) -> tuple[int, float]:
    dry = lot["gross_tonnes"] * (1 - mc["cut_pct"] / 100.0)
    payable_cu = dry * (cert["cu_grade"] / 100.0)
    cur = conn.execute(
        "INSERT INTO settle_tonnes(code,lot_id,grade_cert_id,moisture_cut_id,dry_tonnes,payable_cu_t,"
        "status,origin,posted_at,posted_by,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            body.code,
            body.lot_id,
            body.grade_cert_id,
            body.moisture_cut_id,
            dry,
            payable_cu,
            status,
            "shadow" if status == "draft" else "direct",
            time.time(),
            actor,
            body.note,
        ),
    )
    return cur.lastrowid, dry


@router.post("/post")
def post_settle_tonnes(body: SettleBody, user=Depends(require_roles("assayer", "admin"))):
    """甲路径：指定扣湿单未锁 → 整笔拒写，正式吨册零增。"""
    with connect() as conn:
        lot = conn.execute("SELECT * FROM ore_lots WHERE id=?", (body.lot_id,)).fetchone()
        if not lot:
            raise HTTPException(404, "矿批不存在")
        mc = conn.execute(
            "SELECT * FROM moisture_cuts WHERE id=?", (body.moisture_cut_id,)
        ).fetchone()
        if not mc or mc["lot_id"] != body.lot_id:
            raise HTTPException(404, "扣湿单与矿批不匹配")
        cert = conn.execute(
            "SELECT * FROM grade_certs WHERE id=?", (body.grade_cert_id,)
        ).fetchone()
        if not cert or cert["cert_kind"] != "official" or cert["status"] != "active":
            raise HTTPException(409, "须有有效正式品位证方可交割")
        if conn.execute("SELECT id FROM settle_tonnes WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "交割单号重复")
        if mc["status"] != "locked":
            audit(
                conn,
                user["username"],
                "settle.reject",
                body.code,
                f"扣湿 {mc['code']} 未锁；吨列 {SETTLE_COLUMNS[0]}/{SETTLE_COLUMNS[1]} 零增",
            )
            conn.commit()
            raise HTTPException(
                409,
                f"扣湿单 {mc['code']} 未锁定，禁止回写交割吨；"
                f"吨位列 {SETTLE_COLUMNS[0]}/{SETTLE_COLUMNS[1]} 保持零增",
            )
        acquire_settle_mutex(conn, user["username"])
        dup = conn.execute(
            "SELECT code FROM settle_tonnes WHERE moisture_cut_id=? AND status='posted' "
            "ORDER BY id DESC LIMIT 1",
            (body.moisture_cut_id,),
        ).fetchone()
        if dup:
            record_contention(
                conn,
                SETTLE_MUTEX_KEY,
                user["username"],
                f"扣湿 {mc['code']} 已在 {dup['code']} 过账，重复回写争用",
            )
            release(conn, SETTLE_MUTEX_KEY, user["username"])
            conn.commit()
            raise HTTPException(
                409,
                f"扣湿 {mc['code']} 已回写交割吨（{dup['code']}），禁重复过账",
            )
        try:
            before = count_official_tonnes(conn)
            sid, dry = _insert_settle(conn, body, lot, cert, mc, "posted", user["username"])
            conn.execute("UPDATE ore_lots SET status='settling' WHERE id=?", (body.lot_id,))
            record_change(conn, "settle_tonnes", sid, "status", "", "posted", user["username"])
            audit(conn, user["username"], "settle.post", body.code, f"干吨 {dry:.2f}")
            after = count_official_tonnes(conn)
            if after != before + 1:
                raise HTTPException(500, "正式吨册写入失败")
        except BaseException:
            conn.rollback()
            conn.execute("BEGIN IMMEDIATE")
            release(conn, SETTLE_MUTEX_KEY, user["username"])
            conn.commit()
            raise
        release(conn, SETTLE_MUTEX_KEY, user["username"])
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM settle_tonnes WHERE id=?", (sid,)).fetchone())


@router.get("/shadow")
def list_shadow(user=Depends(current_user)):
    with connect() as conn:
        rows = _list_settle_rows(conn, include_shadow_drafts=True)
        out = []
        for r in rows:
            if r.get("origin") != "shadow":
                continue
            r = dict(r)
            if r["status"] == "posted":
                r["status"] = "promoted"
                r["settle_id"] = r["id"]
            out.append(r)
        return out


@router.post("/shadow")
def draft_shadow_settle(body: SettleBody, user=Depends(require_roles("assayer", "admin"))):
    """乙路径：未锁意图只落影子交割吨草案，正式吨区零改。"""
    with connect() as conn:
        lot = conn.execute("SELECT * FROM ore_lots WHERE id=?", (body.lot_id,)).fetchone()
        if not lot:
            raise HTTPException(404, "矿批不存在")
        mc = conn.execute(
            "SELECT * FROM moisture_cuts WHERE id=?", (body.moisture_cut_id,)
        ).fetchone()
        if not mc or mc["lot_id"] != body.lot_id:
            raise HTTPException(404, "扣湿单与矿批不匹配")
        if conn.execute("SELECT id FROM settle_tonnes WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "交割单号重复")
        cert = conn.execute(
            "SELECT * FROM grade_certs WHERE id=?", (body.grade_cert_id,)
        ).fetchone()
        if not cert or cert["cert_kind"] != "official" or cert["status"] != "active":
            raise HTTPException(409, "须有有效正式品位证方可交割")
        before = count_official_tonnes(conn)
        sid, _dry = _insert_settle(conn, body, lot, cert, mc, "draft", user["username"])
        after = count_official_tonnes(conn)
        if after != before:
            conn.rollback()
            raise HTTPException(500, "影子草案污染正式吨册")
        record_change(conn, "settle_tonnes", sid, "status", "", "draft", user["username"])
        audit(conn, user["username"], "settle.shadow", body.code, f"影子草案 扣湿 {mc['code']}")
        conn.commit()
        row = row_to_dict(conn.execute("SELECT * FROM settle_tonnes WHERE id=?", (sid,)).fetchone())
        row["official_delta"] = 0
        return row


@router.post("/shadow/{shadow_id}/promote")
def promote_shadow(shadow_id: int, user=Depends(require_roles("assayer", "admin"))):
    """乙路径：仅当影子所引扣湿已 locked 才允许原子升正，禁第三路部分过账。"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM settle_tonnes WHERE id=?", (shadow_id,)).fetchone()
        if not row:
            raise HTTPException(404, "影子交割吨不存在")
        if row["status"] != "draft":
            raise HTTPException(409, "仅影子草案可升正")
        mc = conn.execute(
            "SELECT * FROM moisture_cuts WHERE id=?", (row["moisture_cut_id"],)
        ).fetchone()
        if not mc or mc["status"] != "locked":
            code = mc["code"] if mc else "未知"
            audit(
                conn,
                user["username"],
                "settle.reject",
                row["code"],
                f"扣湿 {code} 未锁；吨列 {SETTLE_COLUMNS[0]}/{SETTLE_COLUMNS[1]} 零增",
            )
            conn.commit()
            raise HTTPException(409, f"扣湿单 {code} 未锁定，禁止升正交割吨")
        acquire_settle_mutex(conn, user["username"])
        dup = conn.execute(
            "SELECT code FROM settle_tonnes WHERE moisture_cut_id=? AND status IN ('draft','posted') "
            "ORDER BY id DESC LIMIT 1",
            (row["moisture_cut_id"],),
        ).fetchone()
        if dup and dup["code"] != row["code"]:
            record_contention(
                conn,
                SETTLE_MUTEX_KEY,
                user["username"],
                f"扣湿 {mc['code']} 已有 {dup['code']}，升正争用",
            )
            release(conn, SETTLE_MUTEX_KEY, user["username"])
            conn.commit()
            raise HTTPException(
                409,
                f"扣湿 {mc['code']} 已有交割吨 {dup['code']}，禁第三路部分过账",
            )
        try:
            before = count_official_tonnes(conn)
            conn.execute(
                "UPDATE settle_tonnes SET status='posted', posted_at=?, posted_by=? WHERE id=?",
                (time.time(), user["username"], shadow_id),
            )
            record_change(conn, "settle_tonnes", shadow_id, "status", "draft", "posted", user["username"])
            audit(conn, user["username"], "settle.promote", row["code"], f"扣湿 {mc['code']} 已锁升正")
            after = count_official_tonnes(conn)
            if after != before + 1:
                raise HTTPException(500, "升正失败")
        except BaseException:
            conn.rollback()
            conn.execute("BEGIN IMMEDIATE")
            release(conn, SETTLE_MUTEX_KEY, user["username"])
            conn.commit()
            raise
        release(conn, SETTLE_MUTEX_KEY, user["username"])
        conn.commit()
        return row_to_dict(
            conn.execute("SELECT * FROM settle_tonnes WHERE id=?", (shadow_id,)).fetchone()
        )
