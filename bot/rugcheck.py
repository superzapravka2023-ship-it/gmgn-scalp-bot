from __future__ import annotations

from typing import Any

import httpx


class RugcheckClient:
    def __init__(self, timeout: float = 12) -> None:
        self._http = httpx.AsyncClient(timeout=timeout, headers={"User-Agent": "gmgn-scalp-bot/1.0"})

    async def aclose(self) -> None:
        await self._http.aclose()

    async def report(self, mint: str) -> dict[str, Any]:
        url = f"https://api.rugcheck.xyz/v1/tokens/{mint}/report"
        response = await self._http.get(url)
        if response.status_code != 200:
            raise RuntimeError(f"RugCheck HTTP {response.status_code}")
        data = response.json()
        if not isinstance(data, dict):
            raise RuntimeError("RugCheck вернул не объект")
        return data
