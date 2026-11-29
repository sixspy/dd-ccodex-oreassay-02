"""扣湿班交班说明册 — 只记争用键与拒因，司磅长签字后不再改口。

交班只写争用键与拒因，不收治理侧措辞；签字封存后任何补写一律拒收，
禁第三路部分过账式的“先签后补”。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list

router = APIRouter(prefix="/api/shift-notes", tags=["shift-notes"])

FORBIDDEN_TERMS = ("治理", "港驳", "铁精复检", "量化交易", "退样")


class ShiftNoteBody(BaseModel):
    lot_id: int
    contention_key: str = ""
    reject_reason: str = ""


def _check_terms(*fields: str) -> None:
    for text in fields:
        for term in FORBIDDEN_TERMS:
            if term in (text or ""):
                raise HTTPException(409, f"交班说明不得夹带“{term}”话术")


@router.get("")
def list_notes(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(
            conn.execute(
                "SELECT n.*, l.code lot_code FROM shift_notes n "
                "JOIN ore_lots l ON l.id=n.lot_id ORDER BY n.id DESC"
            ).fetchall()
        )


@router.post("")
def create_note(body: ShiftNoteBody, user=Depends(require_roles("assayer", "admin"))):
    _check_terms(body.contention_key, body.reject_reason)
    with connect() as conn:
        lot = conn.execute("SELECT id FROM ore_lots WHERE id=?", (body.lot_id,)).fetchone()
        if not lot:
            raise HTTPException(404, "矿批不存在")
        cur = conn.execute(
            "INSERT INTO shift_notes(lot_id,contention_key,reject_reason,actor,created_at) "
            "VALUES(?,?,?,?,?)",
            (body.lot_id, body.contention_key, body.reject_reason, user["username"], time.time()),
        )
        audit(conn, user["username"], "shift.note", str(body.lot_id), body.reject_reason or "交班")
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM shift_notes WHERE id=?", (cur.lastrowid,)).fetchone())


@router.post("/{note_id}/sign")
def sign_note(note_id: int, user=Depends(require_roles("admin"))):
    """司磅长签字后口径不再改口。"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM shift_notes WHERE id=?", (note_id,)).fetchone()
        if not row:
            raise HTTPException(404, "交班说明不存在")
        if row["sealed"]:
            raise HTTPException(409, "已签字封存，口径不再改口")
        conn.execute(
            "UPDATE shift_notes SET sealed=1, signed_by=?, signed_at=? WHERE id=?",
            (user["username"], time.time(), note_id),
        )
        audit(conn, user["username"], "shift.sign", str(note_id), "司磅长签字封存")
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM shift_notes WHERE id=?", (note_id,)).fetchone())


@router.post("/{note_id}/amend")
def amend_note(note_id: int, body: ShiftNoteBody, user=Depends(require_roles("assayer", "admin"))):
    """未签字可改；签字后拒改口。"""
    _check_terms(body.contention_key, body.reject_reason)
    with connect() as conn:
        row = conn.execute("SELECT * FROM shift_notes WHERE id=?", (note_id,)).fetchone()
        if not row:
            raise HTTPException(404, "交班说明不存在")
        if row["sealed"]:
            raise HTTPException(409, "司磅长已签字，口径不再改口")
        conn.execute(
            "UPDATE shift_notes SET contention_key=?, reject_reason=? WHERE id=?",
            (body.contention_key, body.reject_reason, note_id),
        )
        audit(conn, user["username"], "shift.amend", str(note_id), body.reject_reason or "改口")
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM shift_notes WHERE id=?", (note_id,)).fetchone())
