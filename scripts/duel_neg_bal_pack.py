#!/usr/bin/env python3
"""打压包 duel_neg_bal_pack —— 出金负余额互斥（basispad-bugfix-12）。

独立可运行（不依赖 pytest）：反复两路并发抢同一钱包出金，恒验三条铁律：
  1. 超额拒写：每轮恰好一路 200、一路 409，无双成；
  2. 余额永不为负：正式余额 >= 0，posted 流水合计不超初始余额；
  3. 败方禁成功：拒写流水零增、互斥锁不泄漏、拒写审计可点名。

用法：python scripts/duel_neg_bal_pack.py [轮数，默认 20]
退出码 0 为通过，非 0 为打出违规。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB = ROOT / "data" / "duel_neg_bal_pack.db"
if DB.exists():
    DB.unlink()
dbmod.DB_PATH = DB
dbmod.init_db()

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402

client = TestClient(app)


def _headers(username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


H = _headers()
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 20
violations: list[str] = []


def _fresh_wallet(idx: int, balance: float) -> int:
    r = client.post(
        "/api/wallets",
        headers=H,
        json={
            "code": f"W-DUEL-{idx}",
            "title": f"duel-{idx}",
            "kind": "hot",
            "chain": "ethereum",
            "address": f"0xduel{idx:04d}",
            "balance": balance,
            "status": "active",
        },
    )
    r.raise_for_status()
    return r.json()["id"]


def _duel(wid: int, idx: int, amount: float) -> list[int]:
    barrier = threading.Barrier(2)
    statuses: list[int] = []

    def one(side: str) -> None:
        hh = _headers()
        barrier.wait()
        r = client.post(
            "/api/wallets/txs",
            headers=hh,
            json={
                "code": f"WTX-DUEL-{idx}-{side}",
                "wallet_id": wid,
                "kind": "withdraw",
                "amount": amount,
            },
        )
        statuses.append(r.status_code)

    ts = [threading.Thread(target=one, args=(s,)) for s in ("A", "B")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return statuses


def main() -> int:
    for idx in range(ROUNDS):
        balance = 1000.0
        wid = _fresh_wallet(idx, balance)
        statuses = _duel(wid, idx, balance)

        if sorted(statuses) != [200, 409]:
            violations.append(f"round {idx}: 非一胜一败，实际 {sorted(statuses)}")
            continue

        wallet = next(w for w in client.get("/api/wallets", headers=H).json() if w["id"] == wid)
        if wallet["balance"] < 0:
            violations.append(f"round {idx}: 余额为负 {wallet['balance']}")
        if wallet["balance"] != 0.0:
            violations.append(f"round {idx}: 正式余额应为 0，实际 {wallet['balance']}")

        txs = client.get(f"/api/wallets/txs?wallet_id={wid}", headers=H).json()
        posted = [t for t in txs if t["status"] == "posted"]
        if len(posted) != 1:
            violations.append(f"round {idx}: posted 流水应为 1 笔，实际 {len(posted)}")
        if sum(t["amount"] for t in posted) > balance:
            violations.append(f"round {idx}: posted 合计超过初始余额")

        locks = [
            row
            for row in client.get("/api/locks", headers=H).json()
            if row["resource"] == f"wallet_withdraw:{wid}"
        ]
        if locks:
            violations.append(f"round {idx}: 互斥锁泄漏 {locks}")

    negatives = [w for w in client.get("/api/wallets", headers=H).json() if w["balance"] < 0]
    if negatives:
        violations.append(f"全局负余额钱包: {negatives}")

    rejects = client.get("/api/audit?action=wallet_tx_reject", headers=H).json()
    if len(rejects) < ROUNDS:
        violations.append(f"拒写审计 {len(rejects)} 条，少于轮数 {ROUNDS}")

    print(f"duel_neg_bal_pack: {ROUNDS} 轮并发打压完成")
    if violations:
        print("FAIL 违规：")
        for v in violations:
            print(" -", v)
        return 1
    print("PASS 超额拒写 / 余额永不为负 / 败方禁成功 三条铁律全部成立")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
