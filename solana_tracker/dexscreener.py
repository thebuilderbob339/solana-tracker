"""Thin, rate-limited client for the public DexScreener API (no key needed).

Docs: https://docs.dexscreener.com/api/reference
Limits: profile/boost endpoints 60 req/min, pair/token/search endpoints 300 req/min.
"""
import logging
import threading
import time

import requests

log = logging.getLogger(__name__)
BASE = "https://api.dexscreener.com"
CHAIN = "solana"


class _Bucket:
    def __init__(self, per_minute: int):
        self.gap = 60.0 / per_minute
        self.next_ok = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            if now < self.next_ok:
                time.sleep(self.next_ok - now)
            self.next_ok = max(now, self.next_ok) + self.gap


class DexScreener:
    def __init__(self, session: requests.Session | None = None, base: str = BASE):
        self.s = session or requests.Session()
        self.s.headers.setdefault("User-Agent", "solana-signal-tracker/0.1")
        self.base = base
        self.slow = _Bucket(55)    # stay a bit under 60/min
        self.fast = _Bucket(280)   # stay a bit under 300/min

    def _get(self, path: str, bucket: _Bucket, params=None):
        for attempt in range(4):
            bucket.wait()
            try:
                r = self.s.get(self.base + path, params=params, timeout=20)
            except requests.RequestException as e:
                log.warning("GET %s failed: %s", path, e)
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(2 ** attempt * 2)
                continue
            if r.status_code != 200:
                log.warning("GET %s -> HTTP %s", path, r.status_code)
                return None
            try:
                return r.json()
            except ValueError:
                return None
        return None

    @staticmethod
    def _as_list(data):
        if data is None:
            return []
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for k in ("pairs", "data", "items"):
                if isinstance(data.get(k), list):
                    return data[k]
            return [data]
        return []

    # Discovery feeds -------------------------------------------------------
    def latest_profiles(self):
        return self._as_list(self._get("/token-profiles/latest/v1", self.slow))

    def latest_boosts(self):
        return self._as_list(self._get("/token-boosts/latest/v1", self.slow))

    def top_boosts(self):
        return self._as_list(self._get("/token-boosts/top/v1", self.slow))

    def community_takeovers(self):
        return self._as_list(self._get("/community-takeovers/latest/v1", self.slow))

    def search(self, q: str):
        return self._as_list(self._get("/latest/dex/search", self.fast, params={"q": q}))

    # Pair data ------------------------------------------------------------
    def tokens(self, addresses: list[str]):
        """All pairs for up to 30 Solana token addresses."""
        out = []
        for i in range(0, len(addresses), 30):
            chunk = addresses[i:i + 30]
            out.extend(self._as_list(self._get(f"/tokens/v1/{CHAIN}/{','.join(chunk)}", self.fast)))
        return out
