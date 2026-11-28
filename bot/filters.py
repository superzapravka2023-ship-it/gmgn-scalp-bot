from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from bot.config import Settings


@dataclass
class Candidate:
    address: str
    symbol: str
    name: str
    liquidity_usd: float
    holder_count: int
    event_ts: int
    market_cap: float
    buys_1m: int
    sells_1m: int
    smart_degen_count: int
    renowned_count: int
    launchpad: str


@dataclass
class Verdict:
    ok: bool
    score: int
    hard: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    dev_status: str = ""
    liquidity_usd: float = 0


def num(value: Any, default: float = 0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def as_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y"}:
        return True
    if text in {"0", "false", "no", "n"}:
        return False
    return None


def _first(data: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    return None


def _unix(value: Any) -> int:
    stamp = int(num(value))
    if stamp > 10_000_000_000:
        stamp //= 1000
    return stamp


def parse_candidate(row: dict[str, Any], now: float) -> Candidate | None:
    address = str(row.get("address") or row.get("token_address") or row.get("mint") or "")
    if not address:
        return None
    open_ts = _unix(row.get("open_timestamp") or row.get("complete_timestamp") or 0)
    created_ts = _unix(row.get("created_timestamp") or 0)
    event_ts = open_ts or created_ts
    if event_ts <= 0 or now - event_ts > 6 * 60 * 60:
        return None
    price = row.get("price") if isinstance(row.get("price"), dict) else {}
    return Candidate(
        address=address,
        symbol=str(row.get("symbol") or "?")[:32],
        name=str(row.get("name") or "")[:64],
        liquidity_usd=num(_first(row, "liquidity", "usd_liquidity")),
        holder_count=int(num(row.get("holder_count"))),
        event_ts=event_ts,
        market_cap=num(_first(row, "usd_market_cap", "market_cap")),
        buys_1m=int(num(price.get("buys_1m") if isinstance(price, dict) else row.get("buys_1m"))),
        sells_1m=int(num(price.get("sells_1m") if isinstance(price, dict) else row.get("sells_1m"))),
        smart_degen_count=int(num(row.get("smart_degen_count"))),
        renowned_count=int(num(row.get("renowned_count"))),
        launchpad=str(row.get("launchpad_platform") or row.get("launchpad") or ""),
    )


def _security_view(security: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    dev = info.get("dev") if isinstance(info.get("dev"), dict) else {}
    stat = info.get("stat") if isinstance(info.get("stat"), dict) else {}
    merged = dict(security)
    for source in (dev, stat, info):
        for key, value in source.items():
            if key not in merged or merged[key] in (None, ""):
                merged[key] = value
    return merged


def evaluate(
    candidate: Candidate,
    security: dict[str, Any],
    info: dict[str, Any],
    rug: dict[str, Any] | None,
    settings: Settings,
    now: float,
) -> Verdict:
    view = _security_view(security, info)
    hard: list[str] = []
    notes: list[str] = []
    age = now - candidate.event_ts
    if age < settings.min_age_sec:
        hard.append(f"слишком рано: {int(age)}с < {settings.min_age_sec}с")
    if age > settings.max_age_sec:
        hard.append(f"окно прошло: {int(age)}с > {settings.max_age_sec}с")

    liquidity = candidate.liquidity_usd or num(view.get("liquidity"))
    if liquidity < settings.min_liquidity_usd:
        hard.append(f"ликвидность ${liquidity:.0f} < ${settings.min_liquidity_usd:.0f}")

    mint_ok = as_bool(view.get("renounced_mint"))
    freeze_ok = as_bool(view.get("renounced_freeze_account"))
    if mint_ok is not True:
        hard.append("mint authority не отозвана")
    if freeze_ok is not True:
        hard.append("freeze authority не отозвана")

    honeypot = str(view.get("is_honeypot") or "").lower()
    if honeypot == "yes":
        hard.append("honeypot")
    buy_tax = num(view.get("buy_tax"))
    sell_tax = num(view.get("sell_tax"))
    if buy_tax > 0.01 or sell_tax > 0.01:
        hard.append(f"налог buy {buy_tax:.1%} / sell {sell_tax:.1%}")

    burn = str(view.get("burn_status") or view.get("burnt") or "").lower()
    if "burn" not in burn:
        hard.append("LP не сожжена")

    rug_ratio = num(view.get("rug_ratio"), -1)
    if rug_ratio > 0.3:
        hard.append(f"rug_ratio {rug_ratio:.2f}")
    top10 = num(_first(view, "top_10_holder_rate", "top10_holder_rate"), -1)
    if top10 > 0.30:
        hard.append(f"top10 {top10:.0%}")
    dev_rate = max(num(view.get("dev_team_hold_rate")), num(view.get("creator_balance_rate")))
    if dev_rate > 0.05:
        hard.append(f"доля дева {dev_rate:.0%}")
    bundler = num(_first(view, "bundler_trader_amount_rate", "bundler_rate"), -1)
    if bundler > 0.30:
        hard.append(f"bundler {bundler:.0%}")
    insider = max(num(view.get("suspected_insider_hold_rate")), num(view.get("insider_ratio")))
    if insider > 0.25:
        hard.append(f"insider {insider:.0%}")
    sniper = num(_first(view, "top70_sniper_hold_rate", "sniper_hold_rate"), -1)
    if sniper > 0.30:
        hard.append(f"sniper hold {sniper:.0%}")
    if view.get("is_wash_trading") is True:
        hard.append("wash trading")

    dev_status = str(view.get("creator_token_status") or "").lower()
    if dev_status in {"creator_close", "sell", "sold", "creator_sold"}:
        hard.append("дев уже вышел")

    if rug is None:
        hard.append("RugCheck недоступен")
    else:
        hard.extend(_rug_hard(rug))

    score = 0
    if not hard:
        buys = candidate.buys_1m or int(num((info.get("price") or {}).get("buys_1m") if isinstance(info.get("price"), dict) else 0))
        sells = candidate.sells_1m or int(num((info.get("price") or {}).get("sells_1m") if isinstance(info.get("price"), dict) else 0))
        holders = candidate.holder_count or int(num(view.get("holder_count")))
        if buys > sells and buys >= 8:
            score += 20
            notes.append(f"покупки {buys} > продажи {sells}")
        elif buys > sells:
            score += 8
        if holders >= 25:
            score += 15
            notes.append(f"холдеры {holders}")
        elif holders >= 15:
            score += 8
            notes.append(f"холдеры {holders}")
        smart = candidate.smart_degen_count or int(num(view.get("smart_degen_count")))
        kol = candidate.renowned_count or int(num(view.get("renowned_count")))
        if smart >= 1:
            score += 15
            notes.append(f"smart money {smart}")
        if kol >= 1:
            score += 10
            notes.append(f"KOL {kol}")
        if 0 <= bundler < 0.10:
            score += 10
        if 0 <= top10 <= 0.20:
            score += 10
        if 0 <= dev_rate <= 0.02:
            score += 10
        if 0 <= sniper <= 0.15:
            score += 10
        link = info.get("link") if isinstance(info.get("link"), dict) else {}
        if link.get("twitter_username") or link.get("telegram") or link.get("website"):
            score += 5
            notes.append("есть соцсети")
        price_obj = info.get("price") if isinstance(info.get("price"), dict) else {}
        # GMGN не всегда отдаёт процент. Если цена уже далеко от цены минуту назад — мы опоздали.
        p_now = num(price_obj.get("price"))
        p_1m = num(price_obj.get("price_1m"))
        if p_now > 0 and p_1m > 0:
            jump = (p_now / p_1m) - 1
            if jump >= 0.80:
                score -= 30
                notes.append(f"уже +{jump:.0%} за минуту, поздний вход")
            elif 0.08 <= jump <= 0.45:
                score += 10
                notes.append(f"импульс +{jump:.0%} за минуту")
        if score < 0:
            score = 0
        if score < settings.min_score:
            hard.append(f"скор {score} < {settings.min_score}")

    return Verdict(
        ok=not hard,
        score=score,
        hard=hard,
        notes=notes,
        dev_status=dev_status,
        liquidity_usd=liquidity,
    )


_RUG_NAME_FLAGS = (
    "honeypot",
    "blacklist",
    "permanent delegate",
    "transfer hook",
    "transfer fee",
    "freeze authority",
    "mint authority",
    "non-transferable",
)


def _rug_hard(rug: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    if rug.get("rugged") is True:
        reasons.append("RugCheck: rugged")
    token = rug.get("token") if isinstance(rug.get("token"), dict) else {}
    if token.get("mintAuthority") or rug.get("mintAuthority"):
        reasons.append("RugCheck: mint authority жива")
    if token.get("freezeAuthority") or rug.get("freezeAuthority"):
        reasons.append("RugCheck: freeze authority жива")
    fee = rug.get("transferFee") if isinstance(rug.get("transferFee"), dict) else {}
    if num(fee.get("pct")) > 0:
        reasons.append("RugCheck: transfer fee")
    extensions = rug.get("token_extensions")
    if isinstance(extensions, dict):
        for key in ("permanentDelegate", "transferHook", "transferFeeConfig", "nonTransferable", "defaultAccountState"):
            value = extensions.get(key)
            if value not in (None, {}, [], "", 0, False):
                reasons.append(f"RugCheck: Token-2022 {key}")
    for risk in rug.get("risks") or []:
        if not isinstance(risk, dict):
            continue
        name = str(risk.get("name") or "")
        level = str(risk.get("level") or "").lower()
        name_l = name.lower()
        if any(word in name_l for word in ("revoked", "disabled", "renounced")):
            continue
        if level in {"danger", "error", "critical"}:
            reasons.append(f"RugCheck danger: {name}")
            continue
        if any(flag in name_l for flag in _RUG_NAME_FLAGS):
            reasons.append(f"RugCheck: {name}")
    return reasons
