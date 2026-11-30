"""链上出入金纸面台账。"""
from __future__ import annotations

import sqlite3
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict
from locks import acquire_withdraw_lock, release_withdraw_lock
from models import WALLET_KINDS, WALLET_TX_KINDS
from policies import assert_writable_role
from sleeves_svc import apply_equity_delta

router = APIRouter(prefix="/api/wallets", tags=["wallets"])


class WalletBody(BaseModel):
    code: str
    title: str
    kind: str = "hot"
    chain: str = "ethereum"
    address: str
    balance: float = 0
    status: str = "active"
    note: str = ""


class TxBody(BaseModel):
    code: str
    wallet_id: int
    kind: str
    amount: float
    tx_hash: str = ""
    sleeve_id: int | None = None
    note: str = ""


def _reject_withdraw_audit(conn, username: str, body: TxBody, wallet, reason: str) -> None:
    """拒写审计（必有）：点名出金单编码、钱包与余额快照。

    独立提交，确保即便业务事务回滚，审计仍可交班点名。
    """
    snapshot = dict(wallet) if wallet is not None else {}
    detail = (
        f"reject_withdraw code={body.code} wallet_id={body.wallet_id} "
        f"amount={body.amount} balance_snapshot={snapshot.get('balance')} reason={reason}"
    )
    audit(conn, username, "wallet_tx_reject", "wallet_tx", "", detail)
    conn.commit()


@router.get("")
def list_wallets(user=Depends(current_user)):
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM wallets ORDER BY id").fetchall()]


@router.get("/negative-guard")
def negative_guard(user=Depends(current_user)):
    """负余额门禁（异服务落点，供总览/出入金页消费，禁止假绿）。"""
    with connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id AS wallet_id, code, title, balance FROM wallets WHERE balance < 0 ORDER BY id"
            ).fetchall()
        ]
        return {"breached": bool(rows), "negative_wallets": rows}


@router.post("")
def create_wallet(body: WalletBody, user=Depends(require_roles("admin"))):
    if body.kind not in WALLET_KINDS:
        raise HTTPException(400, "kind 非法")
    with connect() as conn:
        if conn.execute("SELECT 1 FROM wallets WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "code 已存在")
        cur = conn.execute(
            "INSERT INTO wallets(code,title,kind,chain,address,balance,status,note) VALUES(?,?,?,?,?,?,?,?)",
            (body.code, body.title, body.kind, body.chain, body.address, body.balance, body.status, body.note),
        )
        wid = cur.lastrowid
        audit(conn, user["username"], "create", "wallet", wid, body.code)
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM wallets WHERE id=?", (wid,)).fetchone())


@router.get("/txs")
def list_txs(wallet_id: int | None = None, user=Depends(current_user)):
    sql = "SELECT * FROM wallet_txs WHERE 1=1"
    args: list = []
    if wallet_id:
        sql += " AND wallet_id=?"
        args.append(wallet_id)
    sql += " ORDER BY id DESC"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


@router.post("/txs")
def create_tx(body: TxBody, user=Depends(require_roles("admin", "trader"))):
    assert_writable_role(user["role"])
    if body.kind not in WALLET_TX_KINDS:
        raise HTTPException(400, "kind 非法")
    with connect() as conn:
        wallet = conn.execute("SELECT * FROM wallets WHERE id=?", (body.wallet_id,)).fetchone()
        if not wallet:
            raise HTTPException(404, "钱包不存在")
        if wallet["status"] != "active":
            raise HTTPException(409, "钱包不可用")
        if conn.execute("SELECT 1 FROM wallet_txs WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "code 已存在")

        if body.kind == "deposit":
            bal = wallet["balance"] + body.amount
            cur = conn.execute(
                "INSERT INTO wallet_txs(code,wallet_id,kind,amount,tx_hash,status,sleeve_id,created_at,note)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (body.code, body.wallet_id, body.kind, body.amount, body.tx_hash,
                 "posted", body.sleeve_id, time.time(), body.note),
            )
            tid = cur.lastrowid
            conn.execute("UPDATE wallets SET balance=? WHERE id=?", (bal, body.wallet_id))
            if body.sleeve_id:
                apply_equity_delta(conn, body.sleeve_id, body.amount)
            audit(conn, user["username"], "wallet_tx", "wallet_tx", tid, body.code)
            conn.commit()
            return row_to_dict(conn.execute("SELECT * FROM wallet_txs WHERE id=?", (tid,)).fetchone())

        if body.kind == "withdraw":
            # BUGFIX-12 修复（甲路径）：超额则整笔拒写，流水正式零增，余额永不为负。
            # 争用段：出金负余额互斥，败方在锁上即被拒，禁成功。
            holder = f"{user['username']}:{body.code}"
            try:
                acquire_withdraw_lock(conn, body.wallet_id, holder)
            except HTTPException:
                _reject_withdraw_audit(conn, user["username"], body, wallet, "mutex_lost")
                raise

            try:
                # 锁内重读余额门禁联查（防锁外陈旧读）
                locked_wallet = conn.execute(
                    "SELECT * FROM wallets WHERE id=?", (body.wallet_id,)
                ).fetchone()
                current_balance = locked_wallet["balance"]
                if body.amount <= 0:
                    _reject_withdraw_audit(conn, user["username"], body, locked_wallet, "amount_non_positive")
                    raise HTTPException(409, "出金金额必须为正")
                if body.amount > current_balance:
                    # 取舍段：余额门禁 —— 整笔拒写，正式流水零增、正式余额零改。
                    _reject_withdraw_audit(conn, user["username"], body, locked_wallet, "insufficient_balance")
                    raise HTTPException(409, "余额不足，超额出金整笔拒写")

                # 双保险：条件 UPDATE 绝不允许打出负余额落库（即便门禁被绕过）。
                cur_upd = conn.execute(
                    "UPDATE wallets SET balance = balance - ? WHERE id=? AND balance >= ?",
                    (body.amount, body.wallet_id, body.amount),
                )
                if cur_upd.rowcount != 1:
                    _reject_withdraw_audit(conn, user["username"], body, locked_wallet, "balance_guard_update")
                    raise HTTPException(409, "余额门禁联查失败，出金整笔拒写")
                if body.sleeve_id:
                    # 策略簿权益同口径门禁：不允许打成负权益。
                    apply_equity_delta(conn, body.sleeve_id, -body.amount)
                cur = conn.execute(
                    "INSERT INTO wallet_txs(code,wallet_id,kind,amount,tx_hash,status,sleeve_id,created_at,note)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (body.code, body.wallet_id, body.kind, body.amount, body.tx_hash,
                     "posted", body.sleeve_id, time.time(), body.note),
                )
                tid = cur.lastrowid
                audit(conn, user["username"], "wallet_tx", "wallet_tx", tid, body.code)
                conn.commit()
                return row_to_dict(
                    conn.execute("SELECT * FROM wallet_txs WHERE id=?", (tid,)).fetchone()
                )
            except HTTPException:
                conn.rollback()
                raise
            except sqlite3.Error as exc:
                conn.rollback()
                _reject_withdraw_audit(conn, user["username"], body, wallet, f"db_error:{type(exc).__name__}")
                raise HTTPException(409, "出金互斥争用失败，本笔拒写") from exc
            finally:
                release_withdraw_lock(conn, body.wallet_id, holder)
                conn.commit()

        # internal_transfer 等其余类型维持纸面台账直记（不在本修口径内）
        bal = wallet["balance"]
        cur = conn.execute(
            "INSERT INTO wallet_txs(code,wallet_id,kind,amount,tx_hash,status,sleeve_id,created_at,note)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (body.code, body.wallet_id, body.kind, body.amount, body.tx_hash,
             "posted", body.sleeve_id, time.time(), body.note),
        )
        tid = cur.lastrowid
        audit(conn, user["username"], "wallet_tx", "wallet_tx", tid, body.code)
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM wallet_txs WHERE id=?", (tid,)).fetchone())
