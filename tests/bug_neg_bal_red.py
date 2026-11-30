"""栈前红测（甲路径）：超额出金后余额为负 —— 负余额出金埋雷案 basispad-bugfix-12。

起笔复现：withdraw 大于余额仍 posted，wallets.balance 落库为负。
口径（负余额修复正确性口径 · 甲路径）：超额则整笔拒写，流水正式零增；
禁止影子区第三路，禁止只改页角标修色。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB = ROOT / "data" / "bug_neg_red.db"


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB
    if DB.exists():
        DB.unlink()
    dbmod.init_db()
    with TestClient(__import__("app").app) as c:
        yield c


def _headers(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _wallets(client, h):
    return {w["id"]: w for w in client.get("/api/wallets", headers=h).json()}


def _tx_count(client, h, wallet_id):
    return len(client.get(f"/api/wallets/txs?wallet_id={wallet_id}", headers=h).json())


def test_overdraft_withdraw_whole_request_rejected_zero_official_growth(client):
    """失败测甲核：超额仍写入正式出金且余额为负。"""
    h = _headers(client)
    wallets = _wallets(client, h)
    wid = 1
    balance_before = wallets[wid]["balance"]
    txs_before = _tx_count(client, h, wid)

    r = client.post(
        "/api/wallets/txs",
        headers=h,
        json={
            "code": "WTX-RED-OVERDRAFT-1",
            "wallet_id": wid,
            "kind": "withdraw",
            "amount": balance_before + 1,
            "tx_hash": "paper-red-overdraft-1",
        },
    )
    assert r.status_code == 409, r.text

    wallets_after = _wallets(client, h)
    # 余额不得为负且正式余额零改
    assert wallets_after[wid]["balance"] == balance_before
    assert all(w["balance"] >= 0 for w in wallets_after.values())
    # 流水正式零增：拒写不得落任何 wallet_txs 行
    assert _tx_count(client, h, wid) == txs_before
    codes = {t["code"] for t in client.get("/api/wallets/txs", headers=h).json()}
    assert "WTX-RED-OVERDRAFT-1" not in codes


def test_zero_and_negative_amount_withdraw_rejected(client):
    h = _headers(client)
    wid = 2
    balance_before = _wallets(client, h)[wid]["balance"]
    txs_before = _tx_count(client, h, wid)

    for idx, amount in enumerate((0, -5)):
        r = client.post(
            "/api/wallets/txs",
            headers=h,
            json={
                "code": f"WTX-RED-BADAMT-{idx}",
                "wallet_id": wid,
                "kind": "withdraw",
                "amount": amount,
            },
        )
        assert r.status_code == 409, (amount, r.text)

    assert _wallets(client, h)[wid]["balance"] == balance_before
    assert _tx_count(client, h, wid) == txs_before


def test_exact_balance_withdraw_ok_then_overdraft_rejected(client):
    """边界：全额出金允许（余额到 0），其后任何出金必须拒写。"""
    h = _headers(client)
    wid = 3
    bal = _wallets(client, h)[wid]["balance"]

    ok = client.post(
        "/api/wallets/txs",
        headers=h,
        json={"code": "WTX-RED-EXACT-1", "wallet_id": wid, "kind": "withdraw", "amount": bal},
    )
    assert ok.status_code == 200, ok.text
    assert _wallets(client, h)[wid]["balance"] == 0

    again = client.post(
        "/api/wallets/txs",
        headers=h,
        json={"code": "WTX-RED-EXACT-2", "wallet_id": wid, "kind": "withdraw", "amount": 1},
    )
    assert again.status_code == 409, again.text
    assert _wallets(client, h)[wid]["balance"] == 0
    assert all(w["balance"] >= 0 for w in _wallets(client, h).values())


def test_rejection_audited_with_order_and_balance_snapshot(client):
    """拒写后审计必有：点名出金单编码与余额快照。"""
    h = _headers(client)
    wid = 1
    bal = _wallets(client, h)[wid]["balance"]

    r = client.post(
        "/api/wallets/txs",
        headers=h,
        json={"code": "WTX-RED-AUDIT-1", "wallet_id": wid, "kind": "withdraw", "amount": bal + 100},
    )
    assert r.status_code == 409

    rows = client.get("/api/audit?action=wallet_tx_reject", headers=h).json()
    assert rows, "拒写必须留审计"
    assert all(row["action"] == "wallet_tx_reject" for row in rows)
    mine = [row for row in rows if "WTX-RED-AUDIT-1" in row["detail"]]
    assert mine, "审计须点名出金单"
    detail = mine[0]["detail"]
    assert str(wid) in detail and str(bal) in detail, "审计须含钱包与余额快照"


def test_sleeve_equity_unchanged_when_overdraft_rejected(client):
    """关联策略簿的超额出金拒写后，base_equity 正式零改、不得为负。"""
    h = _headers(client)
    wid = 1
    sleeve_before = client.get("/api/sleeves/1", headers=h).json()["base_equity"]
    bal = _wallets(client, h)[wid]["balance"]

    r = client.post(
        "/api/wallets/txs",
        headers=h,
        json={
            "code": "WTX-RED-SLEEVE-1",
            "wallet_id": wid,
            "kind": "withdraw",
            "amount": bal + 1,
            "sleeve_id": 1,
        },
    )
    assert r.status_code == 409
    assert client.get("/api/sleeves/1", headers=h).json()["base_equity"] == sleeve_before
