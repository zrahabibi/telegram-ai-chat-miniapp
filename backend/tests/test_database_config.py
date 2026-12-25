from __future__ import annotations

import ssl

import pytest
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.database.session import (
    build_engine_options,
    prepare_database_url,
    resolve_tidb_ca_path,
)


def test_settings_uses_local_database_url_when_tidb_is_empty():
    s = Settings(
        _env_file=None,
        DATABASE_URL="mysql+pymysql://tgchat:localpass@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4",
        TIDB_DATABASE_URL="",
    )
    assert s.is_tidb_enabled is False
    assert s.active_database_url == (
        "mysql+pymysql://tgchat:localpass@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4"
    )

    s_spaces = Settings(
        _env_file=None,
        DATABASE_URL="mysql+pymysql://tgchat:localpass@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4",
        TIDB_DATABASE_URL="   ",
    )
    assert s_spaces.is_tidb_enabled is False
    assert s_spaces.active_database_url == s.DATABASE_URL


def test_settings_prefers_tidb_database_url_when_set():
    tidb_url = (
        "mysql+pymysql://prefix.root:secret@gateway01.eu-central-1.prod.aws.tidbcloud.com:4000/"
        "telegram_ai_chat?charset=utf8mb4"
    )
    s = Settings(
        _env_file=None,
        DATABASE_URL="mysql+pymysql://tgchat:localpass@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4",
        TIDB_DATABASE_URL=f"  {tidb_url}  ",
    )
    assert s.is_tidb_enabled is True
    assert s.active_database_url == tidb_url


def test_local_mysql_engine_options_remain_unchanged():
    local_url = "mysql+pymysql://tgchat:pass@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4"
    url, kwargs = build_engine_options(local_url, is_tidb=False)

    assert url == local_url
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_recycle"] == 1800
    assert kwargs["connect_args"] == {}
    assert "ssl" not in kwargs["connect_args"]


def test_tidb_engine_options_enable_strict_tls_and_pool_tuning():
    raw_url = (
        "mysql://prefix.root:p%40ss@gateway01.eu-central-1.prod.aws.tidbcloud.com:4000/"
        "telegram_ai_chat?ssl_verify_cert=true&ssl_verify_identity=true"
    )
    url, kwargs = build_engine_options(raw_url, is_tidb=True, ssl_ca="")

    assert url.startswith("mysql+pymysql://")
    assert "charset=utf8mb4" in url
    assert "ssl_verify_cert" not in url
    assert "ssl_verify_identity" not in url

    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_recycle"] == 300
    assert kwargs["pool_size"] == 5
    assert kwargs["max_overflow"] == 10
    assert kwargs["pool_timeout"] == 30

    ssl_ctx = kwargs["connect_args"]["ssl"]
    assert isinstance(ssl_ctx, ssl.SSLContext)
    assert ssl_ctx.verify_mode == ssl.CERT_REQUIRED
    assert ssl_ctx.check_hostname is True
    assert ssl_ctx.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_tidb_alembic_null_pool_preserves_strict_tls():
    tidb_url = (
        "mysql+pymysql://prefix.root:secret@gateway01.eu-central-1.prod.aws.tidbcloud.com:4000/"
        "telegram_ai_chat?charset=utf8mb4"
    )
    _, kwargs = build_engine_options(tidb_url, is_tidb=True, use_null_pool=True)

    assert kwargs["poolclass"] is NullPool
    assert "pool_recycle" not in kwargs
    ssl_ctx = kwargs["connect_args"]["ssl"]
    assert isinstance(ssl_ctx, ssl.SSLContext)
    assert ssl_ctx.verify_mode == ssl.CERT_REQUIRED
    assert ssl_ctx.check_hostname is True


def test_explicit_missing_tidb_ca_raises_file_not_found(tmp_path):
    missing_ca = tmp_path / "does-not-exist.pem"
    with pytest.raises(FileNotFoundError, match="TIDB_SSL_CA"):
        resolve_tidb_ca_path(str(missing_ca))


def test_prepare_database_url_extracts_ssl_ca_query_param(tmp_path):
    ca_file = tmp_path / "custom-ca.pem"
    ca_file.write_text("dummy", encoding="utf-8")
    raw = f"mysql+pymysql://u:p@host:4000/telegram_ai_chat?ssl_ca={ca_file}"
    normalized, extracted_ca = prepare_database_url(raw, is_tidb=True)
    assert "ssl_ca" not in normalized
    assert "charset=utf8mb4" in normalized
    assert extracted_ca == str(ca_file)
