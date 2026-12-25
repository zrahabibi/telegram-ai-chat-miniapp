from __future__ import annotations

import ssl
from collections.abc import Generator
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

# Standard CA bundle locations on Linux (Render uses Debian/Ubuntu) and macOS.
# TiDB Cloud Starter certificates chain to ISRG Root X1, which is trusted by these system bundles.
SYSTEM_CA_BUNDLE_PATHS: tuple[str, ...] = (
    "/etc/ssl/certs/ca-certificates.crt",  # Debian / Ubuntu / Render Linux
    "/etc/pki/tls/certs/ca-bundle.crt",    # RHEL / CentOS / Amazon Linux
    "/etc/ssl/cert.pem",                   # Alpine / macOS
)

_SSL_QUERY_PARAM_KEYS: frozenset[str] = frozenset(
    {
        "ssl",
        "ssl_ca",
        "ssl_capath",
        "ssl_cert",
        "ssl_key",
        "ssl_mode",
        "ssl_disabled",
        "ssl_verify_cert",
        "ssl_verify_identity",
    }
)


def resolve_tidb_ca_path(explicit_ca_path: Optional[str] = None) -> Optional[str]:
    """
    Resolve the CA bundle path for TiDB Cloud TLS verification:
    1. Use explicit TIDB_SSL_CA (e.g. /etc/secrets/isrgrootx1.pem on Render Secret Files) if set.
    2. Otherwise use the standard Linux/OS system CA bundle (e.g. /etc/ssl/certs/ca-certificates.crt).
    3. Otherwise fall back to certifi if installed, or None (OS default trust store).
    """
    cleaned = (explicit_ca_path or "").strip()
    if cleaned:
        ca_file = Path(cleaned)
        if not ca_file.is_file():
            raise FileNotFoundError(
                f"Configured TiDB CA certificate file was not found at '{cleaned}'. "
                "Provide a valid PEM path in TIDB_SSL_CA (for example, /etc/secrets/isrgrootx1.pem "
                "via Render Secret Files) or leave TIDB_SSL_CA empty to use the system CA bundle."
            )
        return str(ca_file)

    for candidate in SYSTEM_CA_BUNDLE_PATHS:
        if Path(candidate).is_file():
            return candidate

    try:
        import certifi  # type: ignore[import-not-found]

        certifi_path = certifi.where()
        if certifi_path and Path(certifi_path).is_file():
            return certifi_path
    except ImportError:
        pass

    return None


def build_tidb_ssl_context(ssl_ca: Optional[str] = None) -> ssl.SSLContext:
    """
    Build a strict TLS 1.2+ SSLContext for TiDB Cloud that verifies both the
    server certificate chain and server hostname (VERIFY_IDENTITY).
    """
    ca_path = resolve_tidb_ca_path(ssl_ca)
    ctx = ssl.create_default_context(
        purpose=ssl.Purpose.SERVER_AUTH,
        cafile=ca_path,
    )
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def prepare_database_url(
    database_url: str,
    is_tidb: bool = False,
) -> tuple[str, Optional[str]]:
    """
    Normalize a database URL for SQLAlchemy + PyMySQL.
    For TiDB connections:
    - Normalizes 'mysql://' -> 'mysql+pymysql://' if the driver prefix was omitted.
    - Ensures 'charset=utf8mb4' is present.
    - Strips raw 'ssl_*' query parameters (returning any 'ssl_ca' separately) so TLS
      is enforced cleanly through ssl.SSLContext without PyMySQL argument conflicts.
    Local MySQL and SQLite URLs are returned unchanged.
    """
    url = (database_url or "").strip()
    if not is_tidb:
        return url, None

    if url.startswith("mysql://"):
        url = "mysql+pymysql://" + url[len("mysql://") :]

    parts = urlsplit(url)
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)

    extracted_ssl_ca: Optional[str] = None
    filtered_pairs: list[tuple[str, str]] = []
    has_charset = False

    for key, value in query_pairs:
        lower_key = key.lower()
        if lower_key == "ssl_ca" and value.strip():
            extracted_ssl_ca = value.strip()
            continue
        if lower_key in _SSL_QUERY_PARAM_KEYS:
            continue
        if lower_key == "charset":
            has_charset = True
        filtered_pairs.append((key, value))

    if not has_charset:
        filtered_pairs.append(("charset", "utf8mb4"))

    normalized_url = urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(filtered_pairs),
            parts.fragment,
        )
    )
    return normalized_url, extracted_ssl_ca


def build_engine_options(
    database_url: str,
    is_tidb: bool = False,
    ssl_ca: Optional[str] = None,
    use_null_pool: bool = False,
    read_timeout: int = 15,
    write_timeout: int = 15,
) -> tuple[str, dict[str, Any]]:
    """Compute the normalized database URL and SQLAlchemy create_engine keyword arguments."""
    normalized_url, url_ssl_ca = prepare_database_url(database_url, is_tidb=is_tidb)
    connect_args: dict[str, Any] = {}
    engine_kwargs: dict[str, Any] = {}

    if normalized_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        engine_kwargs["pool_pre_ping"] = True
    elif is_tidb:
        effective_ca = (ssl_ca or "").strip() or url_ssl_ca
        connect_args["ssl"] = build_tidb_ssl_context(effective_ca)
        connect_args["connect_timeout"] = 10
        connect_args["read_timeout"] = max(1, int(read_timeout))
        connect_args["write_timeout"] = max(1, int(write_timeout))
        if use_null_pool:
            engine_kwargs["poolclass"] = NullPool
        else:
            engine_kwargs["pool_pre_ping"] = True
            engine_kwargs["pool_recycle"] = 300
            engine_kwargs["pool_size"] = 5
            engine_kwargs["max_overflow"] = 10
            engine_kwargs["pool_timeout"] = 30
    else:
        # Local MySQL defaults preserved unchanged
        if use_null_pool:
            engine_kwargs["poolclass"] = NullPool
        else:
            engine_kwargs["pool_pre_ping"] = True
            engine_kwargs["pool_recycle"] = 1800

    engine_kwargs["connect_args"] = connect_args
    return normalized_url, engine_kwargs


def create_db_engine(
    database_url: str,
    is_tidb: bool = False,
    ssl_ca: Optional[str] = None,
    use_null_pool: bool = False,
    read_timeout: int = 15,
    write_timeout: int = 15,
):
    normalized_url, engine_kwargs = build_engine_options(
        database_url=database_url,
        is_tidb=is_tidb,
        ssl_ca=ssl_ca,
        use_null_pool=use_null_pool,
        read_timeout=read_timeout,
        write_timeout=write_timeout,
    )
    return create_engine(normalized_url, **engine_kwargs)


settings = get_settings()
engine = create_db_engine(
    database_url=settings.active_database_url,
    is_tidb=settings.is_tidb_enabled,
    ssl_ca=settings.TIDB_SSL_CA,
    read_timeout=settings.DB_READ_TIMEOUT_SECONDS,
    write_timeout=settings.DB_WRITE_TIMEOUT_SECONDS,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
