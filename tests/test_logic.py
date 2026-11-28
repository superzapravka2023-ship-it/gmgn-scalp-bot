import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from bot.config import Settings
from bot.exits import PositionView, paper_pnl, plan_exits
from bot.filters import Candidate, evaluate, parse_candidate
from bot.gmgn import _token_rows
from bot.signing import build_message, sign_message


def _pem() -> str:
    key = Ed25519PrivateKey.generate()
    return key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()


def test_signature_message_and_verify() -> None:
    pem = _pem()
    params = {"chain": "sol", "client_id": "abc", "timestamp": "1730000000"}
    message = build_message("/v1/trenches", params, '{"version":"v2"}', "1730000000")
    assert message == "/v1/trenches:chain=sol&client_id=abc&timestamp=1730000000:{\"version\":\"v2\"}:1730000000"
    signature = sign_message(message, pem.replace("\n", "\\n"))
    assert signature


def test_trenches_rows_unwrap() -> None:
    rows = _token_rows({"completed": [{"address": "mint1"}, {"address": "mint2"}]})
    assert [row["address"] for row in rows] == ["mint1", "mint2"]


def _candidate(now: float) -> Candidate:
    parsed = parse_candidate(
        {
            "address": "Mint111111111111111111111111111111111111111",
            "symbol": "PEPE",
            "open_timestamp": now - 60,
            "liquidity": 5000,
            "holder_count": 30,
            "smart_degen_count": 1,
            "buys_1m": 20,
            "sells_1m": 4,
        },
        now,
    )
    assert parsed is not None
    return parsed


def _clean_security() -> dict:
    return {
        "renounced_mint": True,
        "renounced_freeze_account": True,
        "buy_tax": 0,
        "sell_tax": 0,
        "burn_status": "burn",
        "rug_ratio": 0.05,
        "top_10_holder_rate": 0.18,
        "dev_team_hold_rate": 0.01,
        "creator_balance_rate": 0.01,
        "bundler_trader_amount_rate": 0.05,
        "suspected_insider_hold_rate": 0.02,
        "top70_sniper_hold_rate": 0.1,
        "creator_token_status": "creator_hold",
        "is_wash_trading": False,
    }


def _clean_rug() -> dict:
    return {
        "rugged": False,
        "mintAuthority": None,
        "freezeAuthority": None,
        "token": {"mintAuthority": None, "freezeAuthority": None},
        "transferFee": {"pct": 0},
        "risks": [{"name": "Mutable metadata", "level": "warn"}],
    }


def test_clean_token_passes() -> None:
    now = time.time()
    verdict = evaluate(_candidate(now), _clean_security(), {"price": {"price": "0.001", "price_1m": "0.0008"}, "link": {"telegram": "t"}}, _clean_rug(), Settings(), now)
    assert verdict.ok, verdict.hard
    assert verdict.score >= 60


def test_live_mint_is_rejected() -> None:
    now = time.time()
    security = _clean_security()
    security["renounced_mint"] = False
    verdict = evaluate(_candidate(now), security, {}, _clean_rug(), Settings(), now)
    assert not verdict.ok
    assert any("mint" in item for item in verdict.hard)


def test_rugcheck_freeze_is_rejected() -> None:
    now = time.time()
    rug = _clean_rug()
    rug["freezeAuthority"] = "SomeWallet"
    verdict = evaluate(_candidate(now), _clean_security(), {}, rug, Settings(), now)
    assert any("freeze" in item for item in verdict.hard)


def test_old_migration_is_ignored() -> None:
    now = time.time()
    assert parse_candidate({"address": "x" * 32, "created_timestamp": now - 86400}, now) is None


def test_exit_ladder_and_stop() -> None:
    settings = Settings()
    pos = PositionView(entry_price=1, remaining=1, high_price=1, opened_at=0, tp1_done=False, tp2_done=False)
    assert [item.reason for item in plan_exits(pos, 1.2, 10, settings)] == ["tp1"]
    pos.tp1_done = True
    pos.remaining = 0.5
    pos.high_price = 1.4
    assert [item.reason for item in plan_exits(pos, 1.35, 20, settings)] == ["tp2"]
    pos.tp2_done = True
    pos.remaining = 0.2
    pos.high_price = 1.4
    assert [item.reason for item in plan_exits(pos, 1.22, 30, settings)] == ["trail"]
    fresh = PositionView(entry_price=1, remaining=1, high_price=1, opened_at=0)
    assert plan_exits(fresh, 0.84, 10, settings)[0].reason == "stop"
    assert plan_exits(fresh, 0.99, 120, settings)[0].reason == "timeout"
    assert plan_exits(fresh, 1.6, 10, settings)[-1].reason == "tp3"


def test_paper_fee_drag() -> None:
    flat = paper_pnl(1, 1, 1, 1)
    assert flat < 0
    win = paper_pnl(1, 1, 1.2, 0.5)
    assert win > 0
