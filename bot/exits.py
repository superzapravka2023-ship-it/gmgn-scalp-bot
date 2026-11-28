from __future__ import annotations

from dataclasses import dataclass

from bot.config import Settings


@dataclass
class PositionView:
    entry_price: float
    remaining: float
    high_price: float
    opened_at: float
    tp1_done: bool = False
    tp2_done: bool = False


@dataclass
class Sell:
    original_fraction: float
    reason: str


def plan_exits(pos: PositionView, price: float, now: float, settings: Settings) -> list[Sell]:
    if pos.remaining <= 0.001 or price <= 0 or pos.entry_price <= 0:
        return []
    change = (price / pos.entry_price) - 1
    actions: list[Sell] = []
    remaining = pos.remaining

    def reached(pct: float) -> bool:
        return price >= pos.entry_price * (1 + pct / 100) * (1 - 1e-9)

    def breached_stop() -> bool:
        return price <= pos.entry_price * (1 - settings.sl_pct / 100) * (1 + 1e-9)

    def take(fraction: float, reason: str) -> None:
        nonlocal remaining
        portion = min(fraction, remaining)
        if portion <= 0.001:
            return
        actions.append(Sell(portion, reason))
        remaining -= portion

    if breached_stop():
        take(remaining, "stop")
        return actions

    green = change >= -1e-9
    if (now - pos.opened_at) >= settings.timeout_sec and not green and not pos.tp1_done:
        take(remaining, "timeout")
        return actions

    if reached(settings.tp3_pct):
        if not pos.tp1_done:
            take(settings.tp1_sell, "tp1")
        if not pos.tp2_done:
            take(settings.tp2_sell, "tp2")
        take(remaining, "tp3")
        return actions

    if reached(settings.tp2_pct) and not pos.tp2_done:
        if not pos.tp1_done:
            take(settings.tp1_sell, "tp1")
        take(settings.tp2_sell, "tp2")

    if reached(settings.tp1_pct) and not pos.tp1_done:
        take(settings.tp1_sell, "tp1")

    high = max(pos.high_price, price)
    trail_armed = pos.tp1_done or any(item.reason == "tp1" for item in actions)
    if trail_armed and remaining > 0.001 and high > 0:
        if price <= high * (1 - settings.trail_pct / 100):
            take(remaining, "trail")
    return actions


def paper_pnl(size_sol: float, entry: float, exit_price: float, fraction: float) -> float:
    if entry <= 0 or fraction <= 0:
        return 0
    cost = size_sol * fraction * 1.01
    proceeds = size_sol * fraction * (exit_price / entry) * 0.99
    return proceeds - cost
