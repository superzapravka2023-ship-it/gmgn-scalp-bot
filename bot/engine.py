from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from bot.config import SOL_MINT, Settings
from bot.exits import PositionView, paper_pnl, plan_exits
from bot.filters import evaluate, num, parse_candidate
from bot.gmgn import SOL_MINT as GMGN_SOL
from bot.gmgn import GmgnClient, GmgnRateLimit
from bot.rugcheck import RugcheckClient
from bot.store import Store

log = logging.getLogger("scalp")
Notify = Callable[[str], Awaitable[None]]


def utc_day(now: float | None = None) -> str:
    return datetime.fromtimestamp(now or time.time(), tz=timezone.utc).strftime("%Y-%m-%d")


def token_price(info: dict[str, Any]) -> float:
    price = info.get("price")
    if isinstance(price, dict):
        return num(price.get("price"))
    return num(price)


class Engine:
    def __init__(self, settings: Settings, store: Store, gmgn: GmgnClient, rug: RugcheckClient) -> None:
        self.settings = settings
        self.store = store
        self.gmgn = gmgn
        self.rug = rug
        self.notify: Notify | None = None
        self.last_error = ""
        self._rejects: Counter[str] = Counter()
        self._tasks: list[asyncio.Task[None]] = []
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()
        self._sec_at: dict[int, float] = {}
        self._fail_until: dict[str, float] = {}
        self._pause_until = 0.0
        self._pause_said = False
        self._live_config_warned = False

    def live_ready(self) -> str:
        if not self.settings.gmgn_api_key:
            return "нет GMGN_API_KEY"
        if not self.settings.gmgn_private_key:
            return "нет GMGN_PRIVATE_KEY"
        if not self.settings.wallet_address:
            return "нет WALLET_ADDRESS"
        return ""

    async def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._scan_loop(), name="scan"),
            asyncio.create_task(self._exit_loop(), name="exits"),
            asyncio.create_task(self._digest_loop(), name="digest"),
        ]

    async def stop(self) -> None:
        self._stop.set()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def say(self, text: str) -> None:
        log.info(text.replace("\n", " | "))
        if self.notify:
            try:
                await self.notify(text)
            except Exception:
                log.exception("telegram notify failed")

    async def gate(self) -> str:
        stats = await self.store.day_stats(utc_day())
        realized = float(stats.get("realized_sol") or 0)
        baseline = float(stats.get("ignore_before") or 0)
        streak = int(stats.get("loss_streak") or 0)
        if realized - baseline <= -self.settings.daily_loss_sol:
            return f"дневной стоп {realized - baseline:.3f} SOL"
        if streak >= self.settings.max_loss_streak:
            return f"серия лоссов {streak}"
        return ""

    async def _scan_loop(self) -> None:
        while not self._stop.is_set():
            wait = self.settings.scan_interval_sec
            now = time.time()
            if self._pause_until > now:
                wait = min(30.0, self._pause_until - now)
            else:
                if self._pause_until:
                    self._pause_until = 0.0
                    self._pause_said = False
                try:
                    await self.scan_once()
                except GmgnRateLimit as exc:
                    self._pause_until = time.time() + 360
                    self.last_error = str(exc)[:300]
                    log.warning("rate limit, pause 6 min: %s", exc)
                    if not self._pause_said:
                        self._pause_said = True
                        await self.say("GMGN ограничил запросы. Пауза 6 минут, потом продолжу сам.")
                except Exception as exc:
                    self.last_error = str(exc)[:300]
                    log.exception("scan failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=max(1.0, wait))
            except asyncio.TimeoutError:
                pass

    async def scan_once(self) -> None:
        if not self.settings.running:
            return
        if not self.settings.gmgn_api_key:
            self.last_error = "нет GMGN_API_KEY"
            return
        reason = await self.gate()
        if reason:
            return
        if self.settings.mode == "live":
            problem = self.live_ready()
            if problem:
                self.last_error = problem
                if not self._live_config_warned:
                    self._live_config_warned = True
                    await self.say(f"Live не запущен: {problem}. Сканер стоит.")
                return
        rows = await self.gmgn.trenches_completed(limit=15, min_liquidity=self.settings.min_liquidity_usd)
        now = time.time()
        deep = 0
        for row in rows:
            if deep >= 1:
                break
            candidate = parse_candidate(row, now)
            if candidate is None:
                continue
            if await self.store.seen(candidate.address):
                continue
            age = now - candidate.event_ts
            if age < self.settings.min_age_sec:
                continue
            if age > self.settings.max_age_sec:
                await self.store.mark_seen(candidate.address, now)
                continue
            if self._fail_until.get(candidate.address, 0) > now:
                continue
            deep += 1
            try:
                security, info, rug = await self._research(candidate.address)
            except GmgnRateLimit:
                raise
            except Exception as exc:
                self._fail_until[candidate.address] = now + 30
                self._rejects[f"проверка не удалась: {exc}"] += 1
                continue
            await self.store.mark_seen(candidate.address, now)
            verdict = evaluate(candidate, security, info, rug, self.settings, now)
            if not verdict.ok:
                for item in verdict.hard:
                    self._rejects[item.split(":")[0][:80]] += 1
                if self.settings.verbose:
                    await self.say(self._card("мимо", candidate.symbol, candidate.address, ", ".join(verdict.hard)))
                continue
            await self._enter(candidate.address, candidate.symbol, info, verdict)

    async def _research(self, mint: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        security = await self.gmgn.token_security(mint)
        await asyncio.sleep(0.8)
        info = await self.gmgn.token_info(mint)
        await asyncio.sleep(0.8)
        rug = await self.rug.report(mint)
        return security, info, rug

    async def _enter(self, mint: str, symbol: str, info: dict[str, Any], verdict: Any) -> None:
        async with self._lock:
            if not self.settings.running or await self.gate():
                return
            if await self.store.open_count() >= self.settings.max_positions:
                self._rejects["лимит позиций"] += 1
                return
            price = token_price(info)
            if price <= 0:
                self._rejects["нет цены"] += 1
                return
            mode = self.settings.mode
            if mode == "live":
                lamports = int(self.settings.size_sol * 1_000_000_000)
                stop = [
                    {
                        "order_type": "loss_stop",
                        "side": "sell",
                        "price_scale": str(int(self.settings.sl_pct)),
                        "sell_ratio": "100",
                    }
                ]
                try:
                    await self.gmgn.swap(
                        from_address=self.settings.wallet_address,
                        input_token=GMGN_SOL,
                        output_token=mint,
                        amount_lamports=lamports,
                        slippage=self.settings.slippage,
                        priority_fee=f"{self.settings.priority_fee_sol}",
                        tip_fee=f"{self.settings.tip_fee_sol}",
                        condition_orders=stop,
                    )
                except Exception as exc:
                    self.last_error = str(exc)[:300]
                    await self.say(self._card("покупка не прошла", symbol, mint, str(exc)[:240]))
                    return
            now = time.time()
            await self.store.insert_position(
                {
                    "mint": mint,
                    "symbol": symbol,
                    "mode": mode,
                    "status": "open",
                    "entry_price": price,
                    "size_sol": self.settings.size_sol,
                    "remaining": 1.0,
                    "high_price": price,
                    "opened_at": now,
                    "realized_sol": 0,
                    "tp1_done": 0,
                    "tp2_done": 0,
                    "entry_liquidity": verdict.liquidity_usd,
                    "dev_status": verdict.dev_status,
                }
            )
            label = "PAPER вход" if mode == "paper" else "LIVE вход"
            await self.say(
                self._card(
                    label,
                    symbol,
                    mint,
                    f"{self.settings.size_sol} SOL · скор {verdict.score} · {', '.join(verdict.notes) or 'фильтры пройдены'}",
                )
            )

    async def _exit_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.exits_once()
            except Exception as exc:
                self.last_error = str(exc)[:300]
                log.exception("exit loop failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=4)
            except asyncio.TimeoutError:
                pass

    async def exits_once(self) -> None:
        if not self.settings.gmgn_api_key:
            return
        now = time.time()
        for pos in await self.store.open_positions():
            try:
                info = await self.gmgn.token_info(pos["mint"])
            except Exception as exc:
                self.last_error = f"цена {pos['symbol']}: {exc}"[:300]
                continue
            price = token_price(info)
            if price <= 0:
                continue
            high = max(float(pos["high_price"] or 0), price)
            emergency = await self._emergency(pos, info, now)
            if emergency:
                await self._sell_fraction(pos, price, float(pos["remaining"]), emergency, high)
                continue
            view = PositionView(
                entry_price=float(pos["entry_price"]),
                remaining=float(pos["remaining"]),
                high_price=high,
                opened_at=float(pos["opened_at"]),
                tp1_done=bool(pos["tp1_done"]),
                tp2_done=bool(pos["tp2_done"]),
            )
            sells = plan_exits(view, price, now, self.settings)
            if not sells:
                if high != float(pos["high_price"] or 0):
                    await self.store.update_position(pos["id"], high_price=high)
                continue
            for sell in sells:
                pos = await self._reload(pos["id"])
                if pos["status"] != "open":
                    break
                await self._sell_fraction(pos, price, sell.original_fraction, sell.reason, high)

    async def _reload(self, position_id: int) -> dict[str, Any]:
        for pos in await self.store.open_positions():
            if pos["id"] == position_id:
                return pos
        return {"id": position_id, "status": "closed", "remaining": 0}

    async def _emergency(self, pos: dict[str, Any], info: dict[str, Any], now: float) -> str:
        last = self._sec_at.get(int(pos["id"]), 0)
        if now - last < 15:
            return ""
        self._sec_at[int(pos["id"])] = now
        try:
            security = await self.gmgn.token_security(pos["mint"])
        except Exception:
            return ""
        if security.get("renounced_mint") is False:
            return "авария: mint"
        if security.get("renounced_freeze_account") is False:
            return "авария: freeze"
        if str(security.get("is_honeypot") or "").lower() == "yes":
            return "авария: honeypot"
        dev = str(security.get("creator_token_status") or "").lower()
        was = str(pos.get("dev_status") or "")
        if dev in {"creator_close", "sell", "sold"} and was not in {"creator_close", "sell", "sold"}:
            return "авария: дев продал"
        liquidity = num(info.get("liquidity"))
        entry_liq = float(pos.get("entry_liquidity") or 0)
        if entry_liq > 0 and liquidity > 0 and liquidity < entry_liq * 0.6:
            return "авария: ликвидность −40%"
        return ""

    async def _sell_fraction(
        self,
        pos: dict[str, Any],
        price: float,
        original_fraction: float,
        reason: str,
        high: float,
    ) -> None:
        remaining = float(pos["remaining"])
        portion = min(original_fraction, remaining)
        if portion <= 0.001:
            return
        if pos["mode"] == "live":
            pct = portion / remaining * 100
            try:
                await self.gmgn.swap(
                    from_address=self.settings.wallet_address,
                    input_token=pos["mint"],
                    output_token=SOL_MINT,
                    percent=pct,
                    slippage=min(99, int(self.settings.slippage) + 15),
                    priority_fee=str(self.settings.priority_fee_sol),
                    tip_fee=str(self.settings.tip_fee_sol),
                )
            except Exception as exc:
                self.last_error = str(exc)[:300]
                await self.say(self._card("продажа не прошла", pos["symbol"], pos["mint"], f"{reason}: {exc}"[:240]))
                return
        pnl = paper_pnl(float(pos["size_sol"]), float(pos["entry_price"]), price, portion)
        new_remaining = max(0.0, remaining - portion)
        realized = float(pos["realized_sol"] or 0) + pnl
        closed = new_remaining <= 0.001
        fields: dict[str, Any] = {
            "remaining": 0 if closed else new_remaining,
            "realized_sol": realized,
            "high_price": high,
            "tp1_done": 1 if reason == "tp1" or pos["tp1_done"] else 0,
            "tp2_done": 1 if reason == "tp2" or pos["tp2_done"] else 0,
        }
        if closed:
            fields["status"] = "closed"
            fields["closed_at"] = time.time()
            fields["exit_reason"] = reason
        await self.store.update_position(int(pos["id"]), **fields)
        await self._book(pnl, realized if closed else None)
        change = (price / float(pos["entry_price"]) - 1) * 100
        prefix = "PAPER" if pos["mode"] == "paper" else "LIVE"
        await self.say(
            self._card(
                f"{prefix} {reason}",
                pos["symbol"],
                pos["mint"],
                f"{portion:.0%} позиции · {change:+.1f}% · оценка {pnl:+.4f} SOL",
            )
        )

    async def _book(self, chunk: float, trade_total: float | None) -> None:
        day = utc_day()
        stats = await self.store.day_stats(day)
        stats["realized_sol"] = float(stats.get("realized_sol") or 0) + chunk
        stats["ignore_before"] = float(stats.get("ignore_before") or 0)
        stats["loss_streak"] = int(stats.get("loss_streak") or 0)
        stats["trades"] = int(stats.get("trades") or 0)
        if trade_total is not None:
            stats["trades"] += 1
            if trade_total < 0:
                stats["loss_streak"] += 1
            else:
                stats["loss_streak"] = 0
        await self.store.save_day(day, stats)
        reason = await self.gate()
        if reason and self.settings.running:
            self.settings.running = False
            await self.store.save_settings(self.settings)
            await self.say(f"Сканер остановлен: {reason}. Новый день UTC снимет стоп, либо /resume CONFIRM.")

    async def flatten_all(self, reason: str) -> int:
        closed = 0
        for pos in await self.store.open_positions():
            info: dict[str, Any] = {}
            try:
                info = await self.gmgn.token_info(pos["mint"])
            except Exception:
                info = {}
            price = token_price(info) or float(pos["entry_price"])
            await self._sell_fraction(pos, price, float(pos["remaining"]), reason, max(float(pos["high_price"] or 0), price))
            closed += 1
        return closed

    async def resume(self) -> None:
        day = utc_day()
        stats = await self.store.day_stats(day)
        stats["ignore_before"] = float(stats.get("realized_sol") or 0)
        stats["loss_streak"] = 0
        await self.store.save_day(day, stats)
        self.settings.running = True
        await self.store.save_settings(self.settings)

    async def _digest_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass
            if self._stop.is_set() or not self._rejects:
                continue
            top = self._rejects.most_common(6)
            self._rejects.clear()
            lines = "\n".join(f"• {_esc(name)}: {count}" for name, count in top)
            await self.say(f"За минуту мимо:\n{lines}")

    @staticmethod
    def _card(title: str, symbol: str, mint: str, body: str) -> str:
        safe_symbol = _esc(symbol)
        safe_body = _esc(body)
        return (
            f"<b>{_esc(title)}</b> ${safe_symbol}\n"
            f"{safe_body}\n"
            f"<a href=\"https://gmgn.ai/sol/token/{mint}\">{mint[:6]}…{mint[-4:]}</a>"
        )


def _esc(text: Any) -> str:
    return str(text).replace("&", "&").replace("<", "<").replace(">", ">")
