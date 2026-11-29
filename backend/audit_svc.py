"""审计日志只读。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from auth import current_user
from db import connect, rows_to_list

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit(
    user=Depends(current_user),
    action: str | None = Query(None),
    target: str | None = Query(None),
    limit: int = Query(200, le=500),
):
    with connect() as conn:
        q = "SELECT * FROM audit_logs WHERE 1=1"
        args: list = []
        if action:
            q += " AND action LIKE ?"
            args.append(f"%{action}%")
        if target:
            q += " AND target LIKE ?"
            args.append(f"%{target}%")
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return rows_to_list(conn.execute(q, args).fetchall())


@router.get("/settle-rejections")
def settle_rejections(user=Depends(current_user), limit: int = Query(200, le=500)):
    """拒写对照：逐条给出扣湿号与吨位列，供当班复核。"""
    with connect() as conn:
        rows = rows_to_list(
            conn.execute(
                "SELECT * FROM audit_logs WHERE action='settle.reject' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        )
        return {
            "count": len(rows),
            "columns": ["dry_tonnes", "payable_cu_t"],
            "rows": rows,
        }