from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from aiogram import Bot

from bot.config import Settings, load_dotenv
from bot.engine import Engine
from bot.gmgn import GmgnClient
from bot.rugcheck import RugcheckClient
from bot.store import Store
from bot.telegram_app import build_dispatcher

log = logging.getLogger("scalp")


async def _health(port: int) -> None:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(1024)
        body = b'{"ok":true}'
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\nConnection: close\r\n\r\n"
            + body
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "0.0.0.0", port)
    await server.serve_forever()


async def _run() -> None:
    load_dotenv()
    settings = Settings.from_env()
    if not settings.telegram_token:
        raise SystemExit("Задай TELEGRAM_BOT_TOKEN")
    if not settings.allowed_user_ids:
        raise SystemExit("Задай ALLOWED_USER_IDS — иначе бот никого не слушает")
    if settings.mode not in {"paper", "live"}:
        raise SystemExit("MODE должен быть paper или live")

    store = Store(Path(settings.data_dir) / "scalp.db")
    await store.open()
    had_saved = await _has_settings(store)
    env_mode = settings.mode
    settings = await store.load_settings(settings)
    if not had_saved and env_mode == "live":
        settings.mode = "paper"
        log.warning("MODE=live в окружении проигнорирован до /mode live CONFIRM")

    gmgn = GmgnClient(settings.gmgn_api_key, settings.gmgn_host, settings.gmgn_private_key)
    rug = RugcheckClient()
    engine = Engine(settings, store, gmgn, rug)
    bot = Bot(settings.telegram_token)

    async def notify(text: str) -> None:
        for user_id in settings.allowed_user_ids:
            await bot.send_message(user_id, text, parse_mode="HTML", disable_web_page_preview=True)

    engine.notify = notify
    dispatcher = build_dispatcher(engine)
    health = asyncio.create_task(_health(settings.port)) if settings.port else None
    await engine.start()
    if not had_saved and env_mode == "live":
        await notify("MODE=live в переменных не включаю сам. Сначала paper, потом /mode live CONFIRM.")
    log.info("bot up mode=%s running=%s", settings.mode, settings.running)
    try:
        await dispatcher.start_polling(bot)
    finally:
        await engine.stop()
        if health:
            health.cancel()
        await bot.session.close()
        await gmgn.aclose()
        await rug.aclose()
        await store.close()


async def _has_settings(store: Store) -> bool:
    cursor = await store.db.execute("SELECT 1 FROM kv WHERE key = 'settings'")
    return await cursor.fetchone() is not None


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(_run())
