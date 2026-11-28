from __future__ import annotations

import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _float(name: str, default: float) -> float:
    raw = _env(name)
    return float(raw) if raw else default


def _int(name: str, default: int) -> int:
    raw = _env(name)
    return int(raw) if raw else default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def load_dotenv(path: str = ".env") -> None:
    file = Path(path)
    if not file.exists():
        return
    for line in file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass
class Settings:
    telegram_token: str = ""
    allowed_user_ids: tuple[int, ...] = ()
    gmgn_api_key: str = ""
    gmgn_host: str = "https://openapi.gmgn.ai"
    gmgn_private_key: str = ""
    wallet_address: str = ""
    mode: str = "paper"
    running: bool = True
    verbose: bool = False
    data_dir: str = "./data"
    size_sol: float = 0.1
    max_positions: int = 3
    daily_loss_sol: float = 1.5
    max_loss_streak: int = 8
    tp1_pct: float = 20
    tp1_sell: float = 0.50
    tp2_pct: float = 35
    tp2_sell: float = 0.30
    tp3_pct: float = 50
    sl_pct: float = 15
    timeout_sec: int = 90
    trail_pct: float = 12
    min_score: int = 60
    slippage: int = 40
    priority_fee_sol: float = 0.006
    tip_fee_sol: float = 0.001
    min_age_sec: int = 20
    max_age_sec: int = 180
    min_liquidity_usd: float = 1200
    scan_interval_sec: float = 5
    port: int = 0

    @classmethod
    def from_env(cls) -> "Settings":
        ids = []
        for part in _env("ALLOWED_USER_IDS").split(","):
            part = part.strip()
            if part:
                ids.append(int(part))
        pem = _env("GMGN_PRIVATE_KEY")
        if "\\n" in pem:
            pem = pem.replace("\\n", "\n")
        port_raw = _env("PORT")
        return cls(
            telegram_token=_env("TELEGRAM_BOT_TOKEN"),
            allowed_user_ids=tuple(ids),
            gmgn_api_key=_env("GMGN_API_KEY"),
            gmgn_host=_env("GMGN_HOST", "https://openapi.gmgn.ai").rstrip("/"),
            gmgn_private_key=pem,
            wallet_address=_env("WALLET_ADDRESS"),
            mode=_env("MODE", "paper").lower() or "paper",
            running=_bool("SCAN_ON_START", True),
            data_dir=_env("DATA_DIR", "./data") or "./data",
            size_sol=_float("SIZE_SOL", 0.1),
            max_positions=_int("MAX_POSITIONS", 3),
            daily_loss_sol=_float("DAILY_LOSS_SOL", 1.5),
            max_loss_streak=_int("MAX_LOSS_STREAK", 8),
            tp1_pct=_float("TP1_PCT", 20),
            tp1_sell=_float("TP1_SELL", 0.50),
            tp2_pct=_float("TP2_PCT", 35),
            tp2_sell=_float("TP2_SELL", 0.30),
            tp3_pct=_float("TP3_PCT", 50),
            sl_pct=_float("SL_PCT", 15),
            timeout_sec=_int("TIMEOUT_SEC", 90),
            trail_pct=_float("TRAIL_PCT", 12),
            min_score=_int("MIN_SCORE", 60),
            slippage=_int("SLIPPAGE", 40),
            priority_fee_sol=_float("PRIORITY_FEE_SOL", 0.006),
            tip_fee_sol=_float("TIP_FEE_SOL", 0.001),
            min_age_sec=_int("MIN_AGE_SEC", 20),
            max_age_sec=_int("MAX_AGE_SEC", 180),
            min_liquidity_usd=_float("MIN_LIQUIDITY_USD", 1200),
            scan_interval_sec=_float("SCAN_INTERVAL_SEC", 5),
            port=int(port_raw) if port_raw else 0,
        )

    def public_dict(self) -> dict:
        data = asdict(self)
        data.pop("telegram_token", None)
        data.pop("gmgn_api_key", None)
        data.pop("gmgn_private_key", None)
        data["gmgn_key_set"] = bool(self.gmgn_api_key)
        data["gmgn_sign_key_set"] = bool(self.gmgn_private_key)
        data["wallet_set"] = bool(self.wallet_address)
        return data

    def tunable_fields(self) -> set[str]:
        hidden = {
            "telegram_token",
            "allowed_user_ids",
            "gmgn_api_key",
            "gmgn_host",
            "gmgn_private_key",
            "wallet_address",
            "data_dir",
            "port",
            "mode",
            "running",
            "verbose",
        }
        return {item.name for item in fields(self)} - hidden


SOL_MINT = "So11111111111111111111111111111111111111112"
BUY_FEE = 0.01
SELL_FEE = 0.01
