"""业务写路径策略 — 封样、品位证、扣湿、交割、发运。

正确性口径·扣湿交割正确性口径：回写交割吨的扣湿单必须是**指定那张**扣湿单
且 status='locked'；同矿批另有已锁扣湿不得替代，避免“拿别张锁单冒充”。
"""
from __future__ import annotations

import sqlite3

from fastapi import HTTPException

from locks import SETTLE_MUTEX_KEY, try_acquire

SETTLE_COLUMNS = ("dry_tonnes", "payable_cu_t")


def require_lot_open(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM ore_lots WHERE id=?", (lot_id,)).fetchone()
    if not row:
        raise HTTPException(404, "矿批不存在")
    if row["status"] not in ("open", "assaying", "settling"):
        raise HTTPException(409, f"矿批状态为 {row['status']}，不可继续取样封样")
    return row


def require_sample_sealed(conn: sqlite3.Connection, sample_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sample_seals WHERE id=?", (sample_id,)).fetchone()
    if not row:
        raise HTTPException(404, "矿样不存在")
    if row["status"] != "sealed":
        raise HTTPException(409, "须先封样冻结方可出具正式品位证")
    return row


def count_official_certs(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(*) c FROM grade_certs WHERE cert_kind='official' AND status='active'"
    ).fetchone()["c"]


def count_official_tonnes(conn: sqlite3.Connection) -> int:
    """正式吨册行数（已过账，且扣湿确为已锁）。"""
    return conn.execute(
        "SELECT COUNT(*) c FROM settle_tonnes st "
        "JOIN moisture_cuts mc ON mc.id=st.moisture_cut_id "
        "WHERE st.status='posted' AND mc.status='locked'"
    ).fetchone()["c"]


def require_moisture_cut_locked(conn: sqlite3.Connection, cut_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone()
    if not row:
        raise HTTPException(404, "扣湿单不存在")
    if row["status"] != "locked":
        raise HTTPException(
            409,
            f"扣湿单 {row['code']} 未锁定，禁止回写交割吨；"
            f"吨位列 {SETTLE_COLUMNS[0]}/{SETTLE_COLUMNS[1]} 保持零增",
        )
    return row


def require_moisture_locked(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM moisture_cuts WHERE lot_id=? AND status='locked' ORDER BY id DESC LIMIT 1",
        (lot_id,),
    ).fetchone()
    if not row:
        raise HTTPException(409, "须先锁定扣湿系数方可回写交割吨位")
    return row


def require_official_grade(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT gc.* FROM grade_certs gc
        JOIN sample_seals ss ON ss.id = gc.sample_id
        WHERE ss.lot_id=? AND gc.cert_kind='official' AND gc.status='active'
        ORDER BY gc.id DESC LIMIT 1
        """,
        (lot_id,),
    ).fetchone()
    if not row:
        raise HTTPException(409, "须有有效正式品位证方可交割")
    return row


def require_settle_posted(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM settle_tonnes WHERE lot_id=? AND status='posted' ORDER BY id DESC LIMIT 1",
        (lot_id,),
    ).fetchone()
    if not row:
        raise HTTPException(409, "须先回写交割吨位方可发运放行")
    return row


def guard_write_path(
    conn: sqlite3.Connection,
    resource_key: str,
    holder: str,
    *,
    mandatory: bool = True,
) -> None:
    """争用关键写路径时尝试持有化验台锁。"""
    if not try_acquire(conn, resource_key, holder, "写路径守卫"):
        if mandatory:
            raise HTTPException(409, f"写路径资源被占用：{resource_key}")


def acquire_settle_mutex(conn: sqlite3.Connection, holder: str) -> None:
    """扣湿交割互斥：取得占位键或拒写，败方只留争用痕。"""
    if not try_acquire(conn, SETTLE_MUTEX_KEY, holder, "交割吨回写互斥"):
        raise HTTPException(409, f"交割回写互斥占用中：{SETTLE_MUTEX_KEY}")
