"""写路径资源锁。"""
from __future__ import annotations

import sqlite3
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])


class LockBody(BaseModel):
    resource: str
    reason: str = ""
    ttl_sec: int = 120


def acquire_lock(conn, resource: str, holder: str, reason: str = "", ttl_sec: int = 120) -> None:
    now = time.time()
    conn.execute("DELETE FROM write_locks WHERE expires_at < ?", (now,))
    row = conn.execute("SELECT * FROM write_locks WHERE resource=?", (resource,)).fetchone()
    if row and row["holder"] != holder and row["expires_at"] > now:
        raise HTTPException(409, f"资源锁定中: {resource} by {row['holder']}")
    conn.execute("DELETE FROM write_locks WHERE resource=?", (resource,))
    conn.execute(
        "INSERT INTO write_locks(resource,holder,reason,expires_at) VALUES(?,?,?,?)",
        (resource, holder, reason, now + ttl_sec),
    )


def release_lock(conn, resource: str, holder: str) -> None:
    conn.execute("DELETE FROM write_locks WHERE resource=? AND holder=?", (resource, holder))


def withdraw_lock_resource(wallet_id: int) -> str:
    """出金负余额互斥资源名：每钱包一把锁。"""
    return f"wallet_withdraw:{wallet_id}"


def acquire_withdraw_lock(conn, wallet_id: int, holder: str, ttl_sec: int = 60) -> None:
    """出金负余额互斥（争用段）：依赖 write_locks.resource 唯一约束做真互斥。

    并发第二路在此原子撞锁，IntegrityError/锁库一律折成 409，败方禁成功。
    与可重入的 acquire_lock 不同，本锁不允许同 holder 覆盖，杜绝两路双成。
    """
    now = time.time()
    conn.execute("DELETE FROM write_locks WHERE expires_at < ?", (now,))
    try:
        conn.execute(
            "INSERT INTO write_locks(resource,holder,reason,expires_at) VALUES(?,?,?,?)",
            (withdraw_lock_resource(wallet_id), holder, "withdraw_negative_balance_mutex", now + ttl_sec),
        )
    except (sqlite3.IntegrityError, sqlite3.OperationalError) as exc:
        raise HTTPException(409, "出金负余额互斥：另一笔出金占用中，本笔拒写") from exc


def release_withdraw_lock(conn, wallet_id: int, holder: str) -> None:
    conn.execute(
        "DELETE FROM write_locks WHERE resource=? AND holder=?",
        (withdraw_lock_resource(wallet_id), holder),
    )


@router.get("")
def list_locks(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute("SELECT * FROM write_locks ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


@router.post("/acquire")
def api_acquire(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        acquire_lock(conn, body.resource, user["username"], body.reason, body.ttl_sec)
        conn.commit()
    return {"ok": True, "resource": body.resource, "holder": user["username"]}


@router.post("/release")
def api_release(body: LockBody, user=Depends(current_user)):
    with connect() as conn:
        release_lock(conn, body.resource, user["username"])
        conn.commit()
    return {"ok": True}
