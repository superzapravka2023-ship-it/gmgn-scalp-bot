from __future__ import annotations

import base64
from urllib.parse import quote
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key


def encode_uri_component(value: str) -> str:
    return quote(value, safe="-_.!~*'()")


def build_auth_query(now: float | None = None, client_id: str | None = None) -> dict[str, str]:
    import time

    timestamp = str(int(now if now is not None else time.time()))
    return {"timestamp": timestamp, "client_id": client_id or str(uuid4())}


def sorted_query(params: dict[str, str | int | float]) -> str:
    parts: list[str] = []
    for key in sorted(params):
        parts.append(f"{encode_uri_component(str(key))}={encode_uri_component(str(params[key]))}")
    return "&".join(parts)


def build_message(sub_path: str, params: dict[str, str | int | float], body: str, timestamp: str) -> str:
    return f"{sub_path}:{sorted_query(params)}:{body}:{timestamp}"


def sign_message(message: str, pem: str) -> str:
    key = load_pem_private_key(normalize_pem(pem).encode(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("GMGN_PRIVATE_KEY должен быть Ed25519 PEM, не ключ Solana и не RSA")
    signature = key.sign(message.encode("utf-8"))
    return base64.b64encode(signature).decode("ascii")


def normalize_pem(pem: str) -> str:
    text = pem.strip().strip('"').strip("'")
    if "\\n" in text:
        text = text.replace("\\n", "\n")
    if "BEGIN" not in text:
        raise ValueError("GMGN_PRIVATE_KEY не похож на PEM")
    return text + ("" if text.endswith("\n") else "\n")
