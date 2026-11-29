"""扣湿系数。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list, record_change

router = APIRouter(prefix="/api/moisture", tags=["moisture"])


class MoistureBody(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    lot_id: int
    cut_pct: float
    note: str = ""


@router.get("")
def list_moisture(user=Depends(current_user), lot_id: int | None = Query(None)):
    with connect() as conn:
        q = (
            "SELECT m.*, l.code lot_code FROM moisture_cuts m "
            "JOIN ore_lots l ON l.id=m.lot_id WHERE 1=1"
        )
        args: list = []
        if lot_id:
            q += " AND m.lot_id=?"
            args.append(lot_id)
        q += " ORDER BY m.id DESC"
        return rows_to_list(conn.execute(q, args).fetchall())


@router.post("")
def create_moisture_draft(body: MoistureBody, user=Depends(require_roles("assayer", "admin"))):
    with connect() as conn:
        lot = conn.execute("SELECT * FROM ore_lots WHERE id=?", (body.lot_id,)).fetchone()
        if not lot:
            raise HTTPException(404, "矿批不存在")
        if conn.execute("SELECT id FROM moisture_cuts WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "扣湿单号重复")
        cur = conn.execute(
            "INSERT INTO moisture_cuts(code,lot_id,status,cut_pct,note) VALUES(?,?,?,?,?)",
            (body.code, body.lot_id, "draft", body.cut_pct, body.note),
        )
        mid = cur.lastrowid
        audit(conn, user["username"], "moisture.draft", body.code, f"{body.cut_pct}%")
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (mid,)).fetchone())


@router.post("/{cut_id}/lock")
def lock_moisture(cut_id: int, user=Depends(require_roles("assayer", "admin"))):
    """draft→locked。锁定与吨册须双写联检并对账影子：同事务内原子升正本扣湿
    的影子交割吨草案，返回 promoted_shadows 与 official_delta。"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone()
        if not row:
            raise HTTPException(404, "扣湿单不存在")
        if row["status"] != "draft":
            raise HTTPException(409, "仅草稿可锁定")
        now = time.time()
        polluted_before = conn.execute(
            "SELECT COUNT(*) c FROM settle_tonnes st JOIN moisture_cuts mc ON mc.id=st.moisture_cut_id "
            "WHERE st.status='posted' AND mc.status!='locked'"
        ).fetchone()["c"]
        conn.execute(
            "UPDATE moisture_cuts SET status='locked', locked_at=?, locked_by=? WHERE id=?",
            (now, user["username"], cut_id),
        )
        record_change(conn, "moisture_cuts", cut_id, "status", "draft", "locked", user["username"])
        audit(conn, user["username"], "moisture.lock", row["code"], "扣湿锁定")

        shadows = conn.execute(
            "SELECT * FROM settle_tonnes WHERE moisture_cut_id=? AND status='draft' ORDER BY id",
            (cut_id,),
        ).fetchall()
        promoted: list[dict] = []
        for sh in shadows:
            conn.execute(
                "UPDATE settle_tonnes SET status='posted', posted_at=?, posted_by=? WHERE id=?",
                (now, user["username"], sh["id"]),
            )
            record_change(
                conn, "settle_tonnes", sh["id"], "status", "draft", "posted", user["username"]
            )
            audit(
                conn,
                user["username"],
                "settle.promote",
                sh["code"],
                f"扣湿 {row['code']} 锁定后原子升正",
            )
            promoted.append({"id": sh["id"], "code": sh["code"], "settle_id": sh["id"]})
            conn.execute("UPDATE ore_lots SET status='settling' WHERE id=?", (sh["lot_id"],))

        # 双写联检：影子对账或本次锁定新增污染则整笔回滚
        residue = conn.execute(
            "SELECT COUNT(*) c FROM settle_tonnes WHERE moisture_cut_id=? AND status='draft'",
            (cut_id,),
        ).fetchone()["c"]
        polluted_after = conn.execute(
            "SELECT COUNT(*) c FROM settle_tonnes st JOIN moisture_cuts mc ON mc.id=st.moisture_cut_id "
            "WHERE st.status='posted' AND mc.status!='locked'"
        ).fetchone()["c"]
        if residue or polluted_after > polluted_before:
            conn.rollback()
            raise HTTPException(500, "扣湿锁定与吨册双写联检失败")
        conn.commit()
        out = row_to_dict(conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone())
        out["promoted_shadows"] = [p["id"] for p in promoted]
        out["official_delta"] = len(promoted)
        return out