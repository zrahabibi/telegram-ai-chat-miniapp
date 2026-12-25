from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qsl


class AuthValidationError(Exception):
    """Raised when Telegram initData or session token validation fails."""


@dataclass(frozen=True)
class TelegramUserData:
    telegram_id: int
    username: Optional[str]
    first_name: Optional[str]
    auth_date: int


def _is_valid_int_timestamp(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate_telegram_init_data(
    init_data: str,
    bot_token: str,
    max_age_seconds: int = 600,
    now_ts: Optional[int] = None,
) -> TelegramUserData:
    """
    Validate Telegram Mini App initData according to Telegram's official specification:
    https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
    """
    if not init_data or not init_data.strip():
        raise AuthValidationError("Missing Telegram initData.")
    if not bot_token or not bot_token.strip():
        raise AuthValidationError("Server Telegram bot token is not configured.")
    if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, int) or max_age_seconds <= 0:
        raise AuthValidationError("Invalid authentication max age policy.")

    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    if not pairs:
        raise AuthValidationError("Malformed Telegram initData.")

    data_map: dict[str, str] = {}
    for key, value in pairs:
        data_map[key] = value

    received_hash = data_map.pop("hash", None)
    if not received_hash:
        raise AuthValidationError("Missing authentication hash.")

    # Verify auth_date validity and freshness (reject zero, negative, future, and expired)
    auth_date_raw = data_map.get("auth_date")
    if not auth_date_raw:
        raise AuthValidationError("Missing auth_date.")
    try:
        auth_date = int(auth_date_raw)
    except ValueError as exc:
        raise AuthValidationError("Invalid auth_date.") from exc

    if auth_date <= 0:
        raise AuthValidationError("Invalid auth_date.")

    current_ts = int(time.time()) if now_ts is None else int(now_ts)
    if auth_date > current_ts + 60:
        raise AuthValidationError("Authentication timestamp is in the future.")
    if (current_ts - auth_date) > max_age_seconds:
        raise AuthValidationError("Telegram authentication data has expired.")

    # Construct data_check_string sorted alphabetically by key
    data_check_string = "\n".join(
        f"{key}={data_map[key]}" for key in sorted(data_map.keys())
    )

    secret_key = hmac.new(
        key=b"WebAppData",
        msg=bot_token.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()

    expected_hash = hmac.new(
        key=secret_key,
        msg=data_check_string.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()

    # Compare as bytes so non-ASCII input (e.g. Persian text or emojis) never raises TypeError
    if not hmac.compare_digest(
        expected_hash.encode("ascii"),
        received_hash.lower().encode("utf-8"),
    ):
        raise AuthValidationError("Invalid Telegram initData signature.")

    user_raw = data_map.get("user")
    if not user_raw:
        raise AuthValidationError("Missing user payload in Telegram initData.")

    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise AuthValidationError("Invalid user JSON in Telegram initData.") from exc

    if not isinstance(user_obj, dict) or "id" not in user_obj:
        raise AuthValidationError("Missing Telegram user ID.")

    try:
        telegram_id = int(user_obj["id"])
    except (TypeError, ValueError) as exc:
        raise AuthValidationError("Invalid Telegram user ID.") from exc

    if telegram_id <= 0:
        raise AuthValidationError("Invalid Telegram user ID.")

    username = user_obj.get("username")
    first_name = user_obj.get("first_name")

    return TelegramUserData(
        telegram_id=telegram_id,
        username=str(username)[:255] if username is not None else None,
        first_name=str(first_name)[:255] if first_name is not None else None,
        auth_date=auth_date,
    )


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_access_token(
    user_id: int,
    telegram_id: int,
    secret_key: str,
    expires_minutes: int = 180,
    now_ts: Optional[int] = None,
) -> str:
    """Create a compact HS256 JWT for authenticated API sessions."""
    if isinstance(expires_minutes, bool) or not isinstance(expires_minutes, int) or expires_minutes <= 0:
        raise ValueError("expires_minutes must be a positive integer.")

    issued_at = int(time.time()) if now_ts is None else int(now_ts)
    if issued_at <= 0:
        raise ValueError("issued_at timestamp must be positive.")
    expires_at = issued_at + (expires_minutes * 60)

    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": str(user_id),
        "tg_id": telegram_id,
        "iat": issued_at,
        "exp": expires_at,
    }

    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

    signature = hmac.new(
        key=secret_key.encode("utf-8"),
        msg=signing_input,
        digestmod=hashlib.sha256,
    ).digest()
    signature_b64 = _b64url_encode(signature)
    return f"{header_b64}.{payload_b64}.{signature_b64}"


def decode_access_token(
    token: str,
    secret_key: str,
    now_ts: Optional[int] = None,
) -> dict:
    """Verify and decode an HS256 JWT."""
    if not token:
        raise AuthValidationError("Missing access token.")

    parts = token.split(".")
    if len(parts) != 3:
        raise AuthValidationError("Malformed access token.")

    header_b64, payload_b64, signature_b64 = parts
    try:
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    except UnicodeEncodeError as exc:
        raise AuthValidationError("Malformed access token.") from exc

    expected_sig = hmac.new(
        key=secret_key.encode("utf-8"),
        msg=signing_input,
        digestmod=hashlib.sha256,
    ).digest()
    expected_sig_b64 = _b64url_encode(expected_sig)

    # Compare as bytes so non-ASCII input (e.g. Persian text or emojis) never raises TypeError
    if not hmac.compare_digest(
        expected_sig_b64.encode("ascii"),
        signature_b64.encode("utf-8"),
    ):
        raise AuthValidationError("Invalid access token signature.")

    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise AuthValidationError("Corrupted access token payload.") from exc

    if header.get("alg") != "HS256":
        raise AuthValidationError("Unsupported token algorithm.")

    current_ts = int(time.time()) if now_ts is None else int(now_ts)
    exp = payload.get("exp")
    if not _is_valid_int_timestamp(exp) or current_ts >= exp:
        raise AuthValidationError("Session has expired. Please reopen the app.")

    iat = payload.get("iat")
    if iat is not None:
        if not _is_valid_int_timestamp(iat) or iat > current_ts + 60 or iat >= exp:
            raise AuthValidationError("Invalid session timestamp.")

    if "sub" not in payload or "tg_id" not in payload:
        raise AuthValidationError("Incomplete token claims.")

    return payload
