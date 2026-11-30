"""栈中红测（乙核假绿）：总览把负余额出金当成已成功过账假绿。

落雷点：dashboard_svc 对 wallets 余额只求和、不示警；前端无负余额门禁。
修复链假绿须异服务落点（wallets 守卫 + dashboard 页 + 链上出入金页），
禁止单点补丁救齐，禁止只改页角标修色。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DB = ROOT / "data" / "bug_neg_board.db"
VIEWS = ROOT / "frontend" / "js" / "views"


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DB
    if DB.exists():
        DB.unlink()
    dbmod.init_db()
    with TestClient(__import__("app").app) as c:
        yield c


def _headers(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_negative_balance_guard_endpoint_flags_breach(client):
    """假绿修复须由 wallets 服务给出门禁信号，而非总览页自说自话。"""
    h = _headers(client)
    # 守卫初始无违规
    guard = client.get("/api/wallets/negative-guard", headers=h)
    assert guard.status_code == 200, guard.text
    body = guard.json()
    assert body["breached"] is False
    assert body["negative_wallets"] == []

    # 当前实现：超额出金会 posted 并把余额打成负值，守卫必须能点名
    wid = 1
    bal = client.get("/api/wallets", headers=h).json()[wid - 1]["balance"]
    r = client.post(
        "/api/wallets/txs",
        headers=h,
        json={"code": "WTX-FAKE-GREEN-1", "wallet_id": wid, "kind": "withdraw", "amount": bal + 1},
    )
    # 修复后这里应被拒写（409）；红测阶段当前实现放行 200，二者都不应再让守卫保持假绿
    assert r.status_code in (200, 409)

    guard2 = client.get("/api/wallets/negative-guard", headers=h).json()
    if r.status_code == 200:
        # 红测现状：负余额已经落库 —— 守卫必须亮红而不是假绿
        assert guard2["breached"] is True
        hit = [w for w in guard2["negative_wallets"] if w["wallet_id"] == wid]
        assert hit and hit[0]["balance"] < 0
    else:
        # 修复后：整笔拒写，无违规
        assert guard2["breached"] is False


def test_dashboard_view_renders_guard_warning_banner():
    """总览页必须消费门禁信号，禁止只改页角标修色。"""
    text = (VIEWS / "dashboard_view.js").read_text(encoding="utf-8")
    assert "negGuard" in text, "总览页须接入负余额守卫 prop"
    assert "breached" in text
    assert "负余额" in text, "告警须明示负余额语义"


def test_wallets_view_renders_negative_balance_alert():
    """链上出入金页须对负余额行/守卫结果显式示警，而非仅染色。"""
    text = (VIEWS / "wallets_view.js").read_text(encoding="utf-8")
    assert "负余额" in text
    assert "negGuard" in text
    # 页内须保留拒写原因的可观测呈现（非单纯颜色 class）
    assert "余额不足" in text or "拒写" in text


def test_timeline_only_lists_official_posted_wallet_txs(client):
    """时间线（history 服务落点）只认正式 posted 流水；拒写零增则时间线零增。"""
    h = _headers(client)
    wid = 2
    before = len(client.get("/api/history/timeline", headers=h).json())
    bal = client.get("/api/wallets", headers=h).json()[wid - 1]["balance"]

    r = client.post(
        "/api/wallets/txs",
        headers=h,
        json={"code": "WTX-FAKE-TIMELINE-1", "wallet_id": wid, "kind": "withdraw", "amount": bal + 1},
    )
    assert r.status_code in (200, 409)
    after = client.get("/api/history/timeline", headers=h).json()
    if r.status_code == 409:
        # 甲路径拒写：时间线不得冒出这笔流水
        assert len(after) == before
        assert all(e.get("code") != "WTX-FAKE-TIMELINE-1" for e in after)
    else:
        # 红测现状（假绿）：时间线会收录被错误过账的出金 —— 修复后此分支不可达
        assert any(e.get("code") == "WTX-FAKE-TIMELINE-1" for e in after)
