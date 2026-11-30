"""栈后红测（争用）：两路并发抢「出金负余额互斥」双成。

修口并发：出金负余额互斥，败方禁成功。
争用与取舍分两段 —— 争用（锁服务互斥）与取舍（余额门禁）各有落点，
禁止两路双成，禁止第三路（影子区），禁止只改页角标修色。
"""
from __future__ import annotations

import threading
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB = ROOT / "data" / "bug_neg_race.db"


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB
    if DB.exists():
        DB.unlink()
    dbmod.init_db()
    # 不用 with：TestClient 退出时触发 lifespan 清理；模块内全程共用
    c = TestClient(__import__("app").app)
    yield c


def _headers(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _fresh_wallet(client, h, code, balance):
    r = client.post(
        "/api/wallets",
        headers=h,
        json={
            "code": code,
            "title": code,
            "kind": "hot",
            "chain": "ethereum",
            "address": f"0xrace-{code.lower()}",
            "balance": balance,
            "status": "active",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _duel_once(client, h, wid, round_idx):
    """两路同额并发出金，单笔金额 = 全余额；最多只可能一路成功。"""
    barrier = threading.Barrier(2)
    results: list[dict] = []

    def one(side: str):
        local_headers = _headers(client)
        payload = {
            "code": f"WTX-RACE-{round_idx}-{side}",
            "wallet_id": wid,
            "kind": "withdraw",
            "amount": 1000.0,
        }
        barrier.wait()
        r = client.post("/api/wallets/txs", headers=local_headers, json=payload)
        results.append({"side": side, "status": r.status_code, "body": r.text})

    t1 = threading.Thread(target=one, args=("A",))
    t2 = threading.Thread(target=one, args=("B",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    return results


def test_concurrent_overdraft_duel_exactly_one_winner(client):
    """失败测核：两路并发抢「出金负余额互斥」双成。"""
    h = _headers(client)
    for idx in range(5):
        wid = _fresh_wallet(client, h, f"W-RACE-{idx}", 1000.0)
        results = _duel_once(client, h, wid, idx)

        statuses = sorted(r["status"] for r in results)
        # 一胜一败：200 + 409，绝无双成（败方或撞互斥锁、或撞余额门禁，均须 409）
        assert statuses == [200, 409], (idx, results)

        wallet = next(w for w in client.get("/api/wallets", headers=h).json() if w["id"] == wid)
        assert wallet["balance"] == 0.0, (idx, wallet)
        assert wallet["balance"] >= 0

        posted = [
            t
            for t in client.get(f"/api/wallets/txs?wallet_id={wid}", headers=h).json()
            if t["status"] == "posted"
        ]
        assert len(posted) == 1, (idx, posted)
        assert sum(t["amount"] for t in posted) <= 1000.0


def test_race_losers_never_leave_lock_or_negative_balance(client):
    """败方禁成功：互斥锁不泄漏，任何钱包余额永不为负。"""
    h = _headers(client)
    for idx in range(3):
        wid = _fresh_wallet(client, h, f"W-RACE-LOCK-{idx}", 600.0)
        # 两笔各 600，合 1200 > 余额 600
        barrier = threading.Barrier(2)
        results = []

        def one(side):
            hh = _headers(client)
            barrier.wait()
            r = client.post(
                "/api/wallets/txs",
                headers=hh,
                json={
                    "code": f"WTX-RACE-LOCK-{idx}-{side}",
                    "wallet_id": wid,
                    "kind": "withdraw",
                    "amount": 600.0,
                },
            )
            results.append(r.status_code)

        threads = [threading.Thread(target=one, args=(s,)) for s in ("A", "B")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert sorted(results) == [200, 409], (idx, results)
        locks = client.get("/api/locks", headers=h).json()
        assert all(f"wallet_withdraw:{wid}" != row["resource"] for row in locks), "互斥锁必须释放"

    assert all(w["balance"] >= 0 for w in client.get("/api/wallets", headers=h).json())


def test_audit_records_every_race_rejection(client):
    """每个败方都须有拒写审计（出金单 + 余额快照），交班可点名。"""
    h = _headers(client)
    wid = _fresh_wallet(client, h, "W-RACE-AUDIT", 300.0)
    barrier = threading.Barrier(2)
    results = []

    def one(side):
        hh = _headers(client)
        barrier.wait()
        r = client.post(
            "/api/wallets/txs",
            headers=hh,
            json={
                "code": f"WTX-RACE-AUDIT-{side}",
                "wallet_id": wid,
                "kind": "withdraw",
                "amount": 300.0,
            },
        )
        results.append((side, r.status_code))

    threads = [threading.Thread(target=one, args=(s,)) for s in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    loser_codes = [code for code, st in results if st == 409]
    assert len(loser_codes) == 1, results
    audit_rows = client.get("/api/audit?action=wallet_tx_reject", headers=h).json()
    assert any(loser_codes[0] in row["detail"] for row in audit_rows)
