"""化验台资源争用锁 — lock_events 表。

并发争用占位键：`扣湿交割互斥`。取得者方可回写正式交割吨；败方只登记
争用痕（lock_events.action='contend'），禁写正式占成。
"""
from __future__ import annotations

import os
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list

router = APIRouter(prefix="/api/locks", tags=["locks"])

SETTLE_MUTEX_KEY = "扣湿交割互斥"
STALE_SECONDS = 300.0


class LockBody(BaseModel):
    resource_key: str
    reason: str = ""


def _last_release_id(conn, resource_key: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) m FROM lock_events "
        "WHERE resource_key=? AND action IN ('release', 'steal')",
        (resource_key,),
    ).fetchone()
    return int(row["m"])


def _holder_row(conn, resource_key: str):
    return conn.execute(
        """
        SELECT * FROM lock_events
        WHERE resource_key=? AND action='acquire' AND id > ?
        ORDER BY id DESC LIMIT 1
        """,
        (resource_key, _last_release_id(conn, resource_key)),
    ).fetchone()


def _holder(conn, resource_key: str) -> str | None:
    row = _holder_row(conn, resource_key)
    return row["holder"] if row else None


def _event_code(prefix: str) -> str:
    return f"{prefix}-{int(time.time() * 1000) % 10_000_000:07d}-{os.urandom(2).hex()}"


def _record_contention(conn, resource_key: str, holder: str, reason: str) -> None:
    conn.execute(
        "INSERT INTO lock_events(code,resource_key,holder,action,reason,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (
            _event_code("LKC"),
            resource_key,
            holder,
            "contend",
            reason or f"{resource_key} 争用",
            time.time(),
        ),
    )


def record_contention(conn, resource_key: str, holder: str, reason: str) -> None:
    """登记争用痕（不得写正式占成）。"""
    _record_contention(conn, resource_key, holder, reason)


def _try_acquire_locked(conn, resource_key: str, holder: str, reason: str) -> bool:
    row = _holder_row(conn, resource_key)
    now = time.time()
    if row and row["holder"] != holder and now - float(row["created_at"]) > STALE_SECONDS:
        conn.execute(
            "INSERT INTO lock_events(code,resource_key,holder,action,reason,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (
                _event_code("LKS"),
                resource_key,
                row["holder"],
                "steal",
                "持有超时自动让位",
                now,
            ),
        )
        row = None
    if row:
        if row["holder"] == holder:
            return True
        _record_contention(conn, resource_key, holder, reason)
        return False
    conn.execute(
        "INSERT INTO lock_events(code,resource_key,holder,action,reason,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (_event_code("LK"), resource_key, holder, "acquire", reason, now),
    )
    return True


def try_acquire(conn, resource_key: str, holder: str, reason: str = "") -> bool:
    """原子尝试持有。返回 False 时已登记争用痕，调用方不得写正式占成。"""
    if conn.in_transaction:
        return _try_acquire_locked(conn, resource_key, holder, reason)
    conn.execute("BEGIN IMMEDIATE")
    try:
        ok = _try_acquire_locked(conn, resource_key, holder, reason)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return ok


def release(conn, resource_key: str, holder: str | None = None) -> None:
    cur = _holder(conn, resource_key)
    if not cur:
        return
    if holder and cur != holder:
        raise HTTPException(409, "仅持有者方可释放")
    conn.execute(
        "INSERT INTO lock_events(code,resource_key,holder,action,reason,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (_event_code("LKR"), resource_key, holder or cur, "release", "", time.time()),
    )


@router.get("")
def list_lock_events(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(
            conn.execute("SELECT * FROM lock_events ORDER BY id DESC LIMIT 200").fetchall()
        )


@router.get("/active")
def list_active(user=Depends(current_user)):
    with connect() as conn:
        keys = conn.execute(
            "SELECT DISTINCT resource_key FROM lock_events"
        ).fetchall()
        out = []
        for k in keys:
            row = _holder_row(conn, k["resource_key"])
            if row:
                out.append({"resource_key": k["resource_key"], "holder": row["holder"]})
        return out


@router.post("/acquire")
def acquire_lock(body: LockBody, user=Depends(require_roles("assayer", "admin"))):
    with connect() as conn:
        ok = try_acquire(conn, body.resource_key, user["username"], body.reason)
        if not ok:
            row = _holder_row(conn, body.resource_key)
            audit(
                conn,
                user["username"],
                "lock.contend",
                body.resource_key,
                f"争用失败，持有者 {row['holder'] if row else '未知'}",
            )
            conn.commit()
            raise HTTPException(409, f"化验台占用中：{row['holder'] if row else '未知'}")
        audit(conn, user["username"], "lock.acquire", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True, "resource_key": body.resource_key}


@router.post("/release")
def release_lock(body: LockBody, user=Depends(require_roles("assayer", "admin"))):
    with connect() as conn:
        release(conn, body.resource_key, user["username"])
        audit(conn, user["username"], "lock.release", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True}
