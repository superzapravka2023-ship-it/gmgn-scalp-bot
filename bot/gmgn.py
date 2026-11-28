from __future__ import annotations

import json
from typing import Any

import httpx

from bot.signing import build_auth_query, build_message, sign_message, sorted_query

SOL_MINT = "So11111111111111111111111111111111111111112"


class GmgnError(RuntimeError):
    pass


class GmgnRateLimit(GmgnError):
    pass


class GmgnClient:
    def __init__(self, api_key: str, host: str, private_key_pem: str = "", timeout: float = 15) -> None:
        self.api_key = api_key
        self.host = host.rstrip("/")
        self.private_key_pem = private_key_pem
        self._http = httpx.AsyncClient(timeout=timeout, headers={"User-Agent": "gmgn-scalp-bot/1.0"})

    async def aclose(self) -> None:
        await self._http.aclose()

    async def trenches_completed(self, limit: int = 40, min_liquidity: float = 1200) -> list[dict[str, Any]]:
        body = {
            "version": "v2",
            "completed": {
                "filters": ["offchain", "onchain"],
                "launchpad_platform_v2": True,
                "limit": limit,
                "min_liquidity": min_liquidity,
                "max_rug_ratio": 0.3,
                "max_bundler_rate": 0.3,
                "max_insider_ratio": 0.3,
                "max_top_holder_rate": 0.3,
                "max_creator_balance_rate": 0.05,
                "max_top70_sniper_hold_rate": 0.3,
            },
        }
        data = await self._request("POST", "/v1/trenches", {"chain": "sol"}, body, signed=False)
        return _token_rows(data)

    async def token_info(self, address: str) -> dict[str, Any]:
        data = await self._request("GET", "/v1/token/info", {"chain": "sol", "address": address}, None, signed=False)
        return data if isinstance(data, dict) else {}

    async def token_security(self, address: str) -> dict[str, Any]:
        data = await self._request("GET", "/v1/token/security", {"chain": "sol", "address": address}, None, signed=False)
        return data if isinstance(data, dict) else {}

    async def swap(
        self,
        *,
        from_address: str,
        input_token: str,
        output_token: str,
        amount_lamports: int | None = None,
        percent: float | None = None,
        slippage: int,
        priority_fee: str,
        tip_fee: str,
        condition_orders: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        if not self.private_key_pem:
            raise GmgnError("для сделки нужен GMGN_PRIVATE_KEY")
        params: dict[str, Any] = {
            "chain": "sol",
            "from_address": from_address,
            "input_token": input_token,
            "output_token": output_token,
            "input_amount": str(amount_lamports if amount_lamports is not None else 0),
            "slippage": slippage,
            "is_anti_mev": True,
            "priority_fee": priority_fee,
            "tip_fee": tip_fee,
        }
        if percent is not None:
            params["input_amount_bps"] = str(int(round(percent * 100)))
        if condition_orders:
            params["condition_orders"] = condition_orders
            params["sell_ratio_type"] = "buy_amount"
        data = await self._request("POST", "/v1/trade/swap", {}, params, signed=True)
        return data if isinstance(data, dict) else {"raw": data}

    async def _request(
        self,
        method: str,
        path: str,
        query: dict[str, Any],
        body: Any,
        *,
        signed: bool,
    ) -> Any:
        if not self.api_key:
            raise GmgnError("не задан GMGN_API_KEY")
        auth = build_auth_query()
        params: dict[str, str] = {**{k: str(v) for k, v in query.items()}, **auth}
        body_text = "" if body is None else json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        headers = {
            "X-APIKEY": self.api_key,
            "Content-Type": "application/json",
        }
        if signed:
            message = build_message(path, params, body_text, auth["timestamp"])
            headers["X-Signature"] = sign_message(message, self.private_key_pem)
        url = f"{self.host}{path}?{sorted_query(params)}"
        response = await self._http.request(method, url, headers=headers, content=body_text if body is not None else None)
        text = response.text
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GmgnError(f"{method} {path} не JSON, HTTP {response.status_code}") from exc
        code = payload.get("code")
        message = str(payload.get("message") or payload.get("error") or text[:300])
        limited = response.status_code == 429 or "rate limit" in message.lower() or "banned" in message.lower()
        if limited:
            raise GmgnRateLimit(f"{method} {path}: {message}")
        if code not in (0, "0"):
            raise GmgnError(f"{method} {path}: {message}")
        return payload.get("data")


def _token_rows(data: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if not isinstance(data, dict):
        return rows
    for key in ("completed", "list", "tokens", "data"):
        value = data.get(key)
        if isinstance(value, list):
            rows.extend(row for row in value if isinstance(row, dict))
        elif isinstance(value, dict):
            nested = value.get("list") or value.get("tokens") or value.get("data")
            if isinstance(nested, list):
                rows.extend(row for row in nested if isinstance(row, dict))
    if rows:
        return rows
    for value in data.values():
        if isinstance(value, list) and value and isinstance(value[0], dict) and "address" in value[0]:
            rows.extend(value)
    return rows
