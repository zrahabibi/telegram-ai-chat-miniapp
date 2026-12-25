from __future__ import annotations

import ipaddress
import math
import threading
import time
from collections import defaultdict, deque
from typing import Callable, Optional, Sequence

# Default internal/private proxy CIDRs used by reverse proxies such as Render's edge network
_DEFAULT_TRUSTED_PROXY_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # RFC 6598 CGNAT (commonly used by Render/cloud proxies)
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _parse_ip(raw: str) -> Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    # Strip optional IPv6 brackets or IPv4:port suffix safely
    if cleaned.startswith("[") and "]" in cleaned:
        cleaned = cleaned[1 : cleaned.index("]")]
    elif cleaned.count(":") == 1 and "." in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def _is_trusted_proxy_ip(
    peer_ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    trusted_cidrs: Sequence[str] = (),
) -> bool:
    if trusted_cidrs:
        for cidr in trusted_cidrs:
            try:
                if peer_ip in ipaddress.ip_network(cidr, strict=False):
                    return True
            except ValueError:
                continue
        return False
    return any(peer_ip in net for net in _DEFAULT_TRUSTED_PROXY_NETWORKS)


def extract_client_ip(
    peer_host: Optional[str],
    x_forwarded_for: Optional[str],
    trust_proxy_headers: bool = False,
    trusted_proxy_hops: int = 1,
    trusted_proxy_cidrs: Sequence[str] = (),
) -> str:
    """
    Safely resolve the client IP address for rate limiting:
    - Never trusts X-Forwarded-For unless trust_proxy_headers=True AND the direct
      connecting peer is verified to be a trusted proxy IP.
    - Reads from the RIGHT side of X-Forwarded-For using trusted_proxy_hops so a
      client cannot spoof an arbitrary IP on the left to bypass rate limits.
    - Validates the extracted address with ipaddress.ip_address; falls back to peer_host.
    """
    direct_host = (peer_host or "").strip() or "unknown"
    if not trust_proxy_headers or not x_forwarded_for:
        parsed_direct = _parse_ip(direct_host)
        return str(parsed_direct) if parsed_direct is not None else direct_host

    peer_ip = _parse_ip(direct_host)
    if peer_ip is None or not _is_trusted_proxy_ip(peer_ip, trusted_proxy_cidrs):
        # Direct peer is not a trusted reverse proxy -> ignore X-Forwarded-For completely
        return str(peer_ip) if peer_ip is not None else direct_host

    raw_parts = [part.strip() for part in x_forwarded_for.split(",") if part.strip()]
    hops = max(1, int(trusted_proxy_hops))
    if len(raw_parts) < hops:
        return str(peer_ip)

    candidate_raw = raw_parts[-hops]
    candidate_ip = _parse_ip(candidate_raw)
    if candidate_ip is None:
        return str(peer_ip)

    return str(candidate_ip)


class SlidingWindowRateLimiter:
    """
    Lightweight in-memory per-key sliding window rate limiter with bounded memory.
    Note: In-memory state resets on server restart and is scoped per worker process.
    """

    def __init__(
        self,
        max_requests: int = 30,
        window_seconds: int = 60,
        time_fn: Callable[[], float] = time.monotonic,
        max_keys: int = 10000,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._time_fn = time_fn
        self._max_keys = max(100, int(max_keys))
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._ops = 0

    def _evict_expired_keys_locked(self, cutoff: float, target_size: int) -> None:
        stale_keys = [
            key
            for key, bucket in self._hits.items()
            if not bucket or bucket[-1] <= cutoff
        ]
        for key in stale_keys:
            del self._hits[key]

        # Hard cap safeguard against IP-spray memory exhaustion
        if len(self._hits) > target_size:
            overflow = len(self._hits) - target_size
            oldest_keys = sorted(
                self._hits.keys(),
                key=lambda k: self._hits[k][-1] if self._hits[k] else 0.0,
            )[:overflow]
            for key in oldest_keys:
                del self._hits[key]

    def check(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        if self.max_requests <= 0:
            return True, 0
        now = self._time_fn()
        cutoff = now - self.window_seconds
        with self._lock:
            self._ops += 1
            is_new_key = key not in self._hits
            if self._ops >= 256:
                self._evict_expired_keys_locked(cutoff, self._max_keys)
                self._ops = 0
            if is_new_key and len(self._hits) >= self._max_keys:
                self._evict_expired_keys_locked(cutoff, self._max_keys - 1)

            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                wait = max(1, math.ceil((bucket[0] + self.window_seconds) - now))
                return False, wait
            bucket.append(now)
            return True, 0

    def allow(self, key: str) -> bool:
        allowed, _ = self.check(key)
        return allowed

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
            self._ops = 0
