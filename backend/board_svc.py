"""交割扣湿与吨册同窗联检板 —— 旁路假绿专用服务。

本服务只从库派生只读板面，不接受任何写入：司磅员不得只改交割吨页角标。
判定口径：扣湿锁定态 + 交割吨过账列 + 审计留痕，三者齐备才算三联签齐套绿。
未锁扣湿却存在已过账吨列 → false_green 告警（假绿），不得计作齐套。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect, rows_to_list

router = APIRouter(prefix="/api/settle", tags=["settle-board"])


def lot_board(conn, lid: int) -> dict:
    """单矿批板面：扣湿锁定戳、吨册列、审计三联签与假绿判定。"""
    now = time.time()
    lot = conn.execute("SELECT * FROM ore_lots WHERE id=?", (lid,)).fetchone()
    lock = conn.execute(
        "SELECT * FROM moisture_cuts WHERE lot_id=? AND status='locked' ORDER BY id DESC LIMIT 1",
        (lid,),
    ).fetchone()
    any_cut = conn.execute(
        "SELECT * FROM moisture_cuts WHERE lot_id=? ORDER BY id DESC LIMIT 1", (lid,)
    ).fetchone()
    posted = conn.execute(
        "SELECT st.*, mc.status moisture_status FROM settle_tonnes st "
        "JOIN moisture_cuts mc ON mc.id=st.moisture_cut_id "
        "WHERE st.lot_id=? AND st.status='posted' ORDER BY st.id DESC",
        (lid,),
    ).fetchall()
    drafts = conn.execute(
        "SELECT COUNT(*) c FROM settle_tonnes WHERE lot_id=? AND status='draft'", (lid,)
    ).fetchone()["c"]
    unlocked_posted = [r for r in posted if r["moisture_status"] != "locked"]
    codes = [c["code"] for c in conn.execute(
        "SELECT code FROM moisture_cuts WHERE lot_id=?", (lid,)
    ).fetchall()]
    codes += [p["code"] for p in posted]
    audit_links = []
    if codes:
        marks = ",".join("?" for _ in codes)
        audit_links = rows_to_list(
            conn.execute(
                f"SELECT code,actor,action,target,created_at FROM audit_logs "
                f"WHERE target IN ({marks}) ORDER BY id DESC LIMIT 20",
                codes,
            ).fetchall()
        )
    false_green = bool(unlocked_posted)
    green = bool(lock) and bool(posted) and not false_green
    lock_row = lock or any_cut
    triple_signed = bool(
        green
        and lock_row
        and lock_row["locked_by"]
        and lock_row["locked_at"]
        and posted[0]["posted_by"]
        and posted[0]["posted_at"]
        and audit_links
    )
    reasons = []
    if false_green:
        reasons.append("未锁扣湿却有已过账吨列（假绿）")
    if not lock:
        reasons.append("扣湿未锁定")
    if not posted:
        reasons.append("吨册未回写")
    return {
        "lot_id": lid,
        "lot_code": lot["code"] if lot else None,
        "moisture_locked": bool(lock),
        "moisture_lock": {
            "code": lock_row["code"] if lock_row else None,
            "status": lock_row["status"] if lock_row else None,
            "locked_by": lock_row["locked_by"] if lock_row else "",
            "locked_at": lock_row["locked_at"] if lock_row else None,
        },
        "settle_post": {
            "rows": len(posted),
            "posted_by": posted[0]["posted_by"] if posted else "",
            "posted_at": posted[0]["posted_at"] if posted else None,
        },
        "posted_count": len(posted),
        "draft_count": drafts,
        "unlocked_posted_count": len(unlocked_posted),
        "audit_links": audit_links,
        "triple_signed": triple_signed,
        "green": green,
        "false_green": false_green,
        "blocked_reason": "" if green else "；".join(reasons),
        "computed_at": now,
    }


def board_rows(conn) -> list[dict]:
    return [lot_board(conn, r["id"]) for r in conn.execute("SELECT id FROM ore_lots")]


@router.get("/board")
def settle_board(user=Depends(current_user)):
    """交割扣湿与吨册同窗联检（只读派生）。"""
    with connect() as conn:
        rows = board_rows(conn)
        return {
            "rows": rows,
            "computed_at": time.time(),
            "false_green_lots": sum(1 for r in rows if r["false_green"]),
            "green_lot_ids": [r["lot_id"] for r in rows if r["green"]],
            "unlocked_with_tonnes": sum(1 for r in rows if r["unlocked_posted_count"]),
            "triple_signed_lots": [r["lot_id"] for r in rows if r["triple_signed"]],
        }
