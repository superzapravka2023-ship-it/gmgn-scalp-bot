from __future__ import annotations

from aiogram import Bot, Dispatcher, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from bot.config import Settings
from bot.engine import Engine, utc_day
from bot.filters import evaluate, parse_candidate

router = Router()
ALIASES = {
    "size": "size_sol",
    "score": "min_score",
    "sl": "sl_pct",
    "timeout": "timeout_sec",
    "trail": "trail_pct",
    "min_liq": "min_liquidity_usd",
    "min_age": "min_age_sec",
    "max_age": "max_age_sec",
    "positions": "max_positions",
    "daily_loss": "daily_loss_sol",
    "streak": "max_loss_streak",
    "slippage": "slippage",
    "priority_fee": "priority_fee_sol",
    "tip_fee": "tip_fee_sol",
}
INT_FIELDS = {
    "max_positions",
    "max_loss_streak",
    "timeout_sec",
    "min_score",
    "slippage",
    "min_age_sec",
    "max_age_sec",
}


def build_dispatcher(engine: Engine) -> Dispatcher:
    dispatcher = Dispatcher()
    dispatcher["engine"] = engine
    dispatcher.include_router(router)
    return dispatcher


def _allowed(message: Message, settings: Settings) -> bool:
    user = message.from_user
    return bool(user and user.id in settings.allowed_user_ids)


async def _deny(message: Message) -> None:
    await message.answer("Эта команда только для владельца бота.")


@router.message(Command("start"))
async def start(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    await message.answer(
        "Скальпер миграций GMGN.\n"
        "По умолчанию PAPER: те же фильтры, без транзакций.\n\n"
        "/status — режим и лимиты\n"
        "/start_bot /stop_bot — сканер\n"
        "/mode paper | /mode live CONFIRM\n"
        "/positions /pnl /filters\n"
        "/set tp 20 35 50\n"
        "/set sl 15 | /set timeout 90 | /set size 0.1\n"
        "/check <mint> — разбор без покупки\n"
        "/verbose — каждый отказ, не только сводка\n"
        "/kill — продать всё и остановить\n"
        "/resume CONFIRM — снять дневной стоп\n\n"
        "Live берёт комиссию GMGN 1% на сторону. "
        "Ключ Solana боту не нужен."
    )


@router.message(Command("status"))
async def status(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    settings = engine.settings
    stats = await engine.store.day_stats(utc_day())
    gate = await engine.gate()
    text = (
        f"Режим: {settings.mode.upper()} · сканер {'идёт' if settings.running else 'стоит'}\n"
        f"Позиций: {await engine.store.open_count()}/{settings.max_positions}\n"
        f"Размер: {settings.size_sol} SOL · slippage {settings.slippage}%\n"
        f"TP {settings.tp1_pct:g}/{settings.tp2_pct:g}/{settings.tp3_pct:g}% · "
        f"SL −{settings.sl_pct:g}% · таймаут {settings.timeout_sec}с · трейл −{settings.trail_pct:g}%\n"
        f"Сегодня: {float(stats.get('realized_sol') or 0):+.4f} SOL · "
        f"сделок {int(stats.get('trades') or 0)} · лоссы подряд {int(stats.get('loss_streak') or 0)}\n"
        f"Стоп: {gate or 'нет'}\n"
        f"Ключ API: {'да' if settings.gmgn_api_key else 'нет'} · "
        f"подпись: {'да' if settings.gmgn_private_key else 'нет'} · "
        f"кошелёк: {'да' if settings.wallet_address else 'нет'}\n"
        f"Ошибка: {engine.last_error or '—'}"
    )
    await message.answer(text)


@router.message(Command("start_bot"))
async def start_bot(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    gate = await engine.gate()
    if gate:
        await message.answer(f"Не включаю: {gate}. /resume CONFIRM если это осознанно.")
        return
    if engine.settings.mode == "live" and engine.live_ready():
        await message.answer(f"Live не настроен: {engine.live_ready()}")
        return
    engine.settings.running = True
    await engine.store.save_settings(engine.settings)
    await message.answer(f"Сканер включён ({engine.settings.mode}).")


@router.message(Command("stop_bot"))
async def stop_bot(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    engine.settings.running = False
    await engine.store.save_settings(engine.settings)
    await message.answer("Новые входы остановлены. Открытые позиции ещё ведутся.")


@router.message(Command("mode"))
async def mode(message: Message, command: CommandObject, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    arg = (command.args or "").strip().lower()
    if arg == "paper":
        engine.settings.mode = "paper"
        await engine.store.save_settings(engine.settings)
        await message.answer("Режим PAPER. Транзакций не будет.")
        return
    if arg == "live confirm":
        problem = engine.live_ready()
        if problem:
            await message.answer(f"Live не включаю: {problem}")
            return
        engine.settings.mode = "live"
        await engine.store.save_settings(engine.settings)
        await message.answer(
            "Режим LIVE. Покупки пойдут через GMGN, комиссия 1% на сторону. "
            f"Размер {engine.settings.size_sol} SOL. Стоп на бирже GMGN тоже стоит на −{engine.settings.sl_pct:g}%."
        )
        return
    await message.answer("Использование: /mode paper или /mode live CONFIRM")


@router.message(Command("verbose"))
async def verbose(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    engine.settings.verbose = not engine.settings.verbose
    await engine.store.save_settings(engine.settings)
    await message.answer("Подробные отказы: " + ("вкл" if engine.settings.verbose else "выкл"))


@router.message(Command("filters"))
async def filters(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    s = engine.settings
    await message.answer(
        "Жёстко, до покупки: mint и freeze отозваны, LP burned, налог ≤ 1%, "
        "rug ≤ 0.30, top10 ≤ 30%, дев ≤ 5%, bundler ≤ 30%, insider ≤ 25%, "
        "sniper hold ≤ 30%, дев не вышел, RugCheck без danger / Token-2022 ловушек.\n"
        f"Окно {s.min_age_sec}–{s.max_age_sec}с после миграции, "
        f"ликвидность ≥ ${s.min_liquidity_usd:.0f}, скор ≥ {s.min_score}.\n"
        "Менять числа: /set min_liq 1500, /set score 70, /set max_age 120."
    )


@router.message(Command("set"))
async def set_value(message: Message, command: CommandObject, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    parts = (command.args or "").split()
    if len(parts) == 4 and parts[0] == "tp":
        engine.settings.tp1_pct = float(parts[1])
        engine.settings.tp2_pct = float(parts[2])
        engine.settings.tp3_pct = float(parts[3])
        await engine.store.save_settings(engine.settings)
        await message.answer(f"Тейки: +{parts[1]}% / +{parts[2]}% / +{parts[3]}%")
        return
    if len(parts) != 2:
        await message.answer("Пример: /set sl 15 или /set tp 20 35 50")
        return
    key = ALIASES.get(parts[0], parts[0])
    if key not in engine.settings.tunable_fields():
        await message.answer(f"Нельзя менять {parts[0]}")
        return
    try:
        value: float | int = int(parts[1]) if key in INT_FIELDS else float(parts[1])
    except ValueError:
        await message.answer("Нужно число")
        return
    if isinstance(value, (int, float)) and value < 0:
        await message.answer("Отрицательные значения не принимаю")
        return
    setattr(engine.settings, key, value)
    await engine.store.save_settings(engine.settings)
    await message.answer(f"{key} = {value}")


@router.message(Command("positions"))
async def positions(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    rows = await engine.store.open_positions()
    if not rows:
        await message.answer("Открытых позиций нет.")
        return
    lines = []
    for row in rows:
        lines.append(
            f"{row['mode']} ${row['symbol']} осталось {float(row['remaining']):.0%} "
            f"вход {float(row['entry_price']):.8g} PnL {float(row['realized_sol'] or 0):+.4f} SOL\n"
            f"{row['mint']}"
        )
    await message.answer("\n\n".join(lines))


@router.message(Command("pnl"))
async def pnl(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    stats = await engine.store.day_stats(utc_day())
    lines = [
        f"Сегодня UTC: {float(stats.get('realized_sol') or 0):+.4f} SOL, сделок {int(stats.get('trades') or 0)}"
    ]
    for row in await engine.store.recent_closed(8):
        lines.append(
            f"{row['mode']} ${row['symbol']} {row['exit_reason'] or '—'} {float(row['realized_sol'] or 0):+.4f} SOL"
        )
    await message.answer("\n".join(lines))


@router.message(Command("check"))
async def check(message: Message, command: CommandObject, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    mint = (command.args or "").strip()
    if len(mint) < 32:
        await message.answer("Дай mint: /check <address>")
        return
    import time

    try:
        security, info, rug = await engine._research(mint)
    except Exception as exc:
        await message.answer(f"Проверка не удалась: {exc}")
        return
    candidate = parse_candidate({"address": mint, "symbol": info.get("symbol") or "?", "open_timestamp": time.time() - 60, "liquidity": info.get("liquidity")}, time.time())
    if candidate is None:
        await message.answer("Не разобрал токен")
        return
    verdict = evaluate(candidate, security, info, rug, engine.settings, time.time())
    head = "проход" if verdict.ok else "мимо"
    detail = ", ".join(verdict.notes) if verdict.ok else ", ".join(verdict.hard)
    await message.answer(f"{head}, скор {verdict.score}\n{detail[:900]}")


@router.message(Command("kill"))
async def kill(message: Message, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    engine.settings.running = False
    await engine.store.save_settings(engine.settings)
    count = await engine.flatten_all("kill")
    await message.answer(f"Сканер остановлен, закрываю позиций: {count}.")


@router.message(Command("resume"))
async def resume(message: Message, command: CommandObject, engine: Engine) -> None:
    if not _allowed(message, engine.settings):
        await _deny(message)
        return
    if (command.args or "").strip().lower() != "confirm":
        await message.answer("Дневной стоп снимается только так: /resume CONFIRM")
        return
    await engine.resume()
    await message.answer("Дневной лимит сброшен, сканер включён. Старые сделки в /pnl на месте.")
