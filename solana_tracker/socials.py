"""Look at a coin's linked pages: website health, Telegram size, X/Twitter link shape.

X/Twitter follower counts need a paid X API, so for X we only record what the
link itself tells us (handle vs. community vs. a single post).
"""
import re
import time
from urllib.parse import urlparse

import requests

UA = {"User-Agent": "Mozilla/5.0 (compatible; solana-signal-tracker/0.1)"}
_TG_COUNT = re.compile(r"([\d][\d\s,\.]*)\s*(members|subscribers)", re.I)
_TG_ONLINE = re.compile(r"([\d][\d\s,\.]*)\s*online", re.I)


def _num(s: str) -> int | None:
    digits = re.sub(r"[^\d]", "", s)
    return int(digits) if digits else None


def normalize_links(info: dict | None, profile: dict | None = None) -> dict:
    """Collect website + social URLs from a pair's `info` block and/or a token profile."""
    websites, socials = [], []
    for src in (info or {}, ):
        for w in src.get("websites") or []:
            if w.get("url"):
                websites.append(w["url"])
        for s in src.get("socials") or []:
            kind = (s.get("type") or s.get("platform") or "").lower()
            url = s.get("url") or s.get("handle") or ""
            if url:
                socials.append((kind, url))
    for l in (profile or {}).get("links") or []:
        kind = (l.get("type") or l.get("label") or "").lower()
        url = l.get("url") or ""
        if not url:
            continue
        if kind in ("website", "") or "website" in kind:
            websites.append(url)
        else:
            socials.append((kind, url))
    websites = list(dict.fromkeys(websites))
    socials = list(dict.fromkeys(socials))
    return {"websites": websites, "socials": socials}


def _kind(kind: str, url: str) -> str:
    host = urlparse(url if "://" in url else "https://" + url).netloc.lower()
    if kind in ("twitter", "x") or host.endswith(("twitter.com", "x.com")):
        return "twitter"
    if kind == "telegram" or host.endswith(("t.me", "telegram.me")):
        return "telegram"
    if kind == "discord" or "discord" in host:
        return "discord"
    if kind == "tiktok" or "tiktok" in host:
        return "tiktok"
    return kind or "other"


def telegram_stats(url: str, http: requests.Session, timeout=10) -> dict:
    path = urlparse(url if "://" in url else "https://" + url).path.strip("/")
    name = path.split("/")[0] if path else ""
    if not name or name.startswith("+") or name == "joinchat":
        return {"tg_private_invite": 1}
    try:
        r = http.get(f"https://t.me/{name}", headers=UA, timeout=timeout)
        html = r.text if r.status_code == 200 else ""
    except requests.RequestException:
        return {"tg_ok": 0}
    out = {"tg_ok": int(bool(html)), "tg_private_invite": 0}
    m = _TG_COUNT.search(html)
    if m:
        out["tg_members"] = _num(m.group(1))
    m = _TG_ONLINE.search(html)
    if m:
        out["tg_online"] = _num(m.group(1))
    return out


def website_stats(url: str, http: requests.Session, timeout=10) -> dict:
    t0 = time.monotonic()
    try:
        r = http.get(url, headers=UA, timeout=timeout, allow_redirects=True)
    except requests.RequestException:
        return {"web_ok": 0}
    ms = (time.monotonic() - t0) * 1000
    text = r.text[:400_000] if r.ok else ""
    low = text.lower()
    host = urlparse(r.url).netloc.lower()
    return {
        "web_ok": int(r.ok),
        "web_ms": round(ms),
        "web_bytes": len(text),
        "web_has_roadmap": int("roadmap" in low),
        "web_has_tokenomics": int("tokenomics" in low),
        "web_has_whitepaper": int("whitepaper" in low or "litepaper" in low),
        # free-builder / link-in-bio hosts suggest low effort
        "web_free_host": int(any(h in host for h in (
            "linktr.ee", "carrd.co", "vercel.app", "netlify.app", "github.io",
            "wixsite.com", "webflow.io", "pages.dev", "framer.website", "pump.fun"))),
    }


def analyze(links: dict, http: requests.Session) -> dict:
    """Return a flat dict of social features for one coin."""
    kinds = [(_kind(k, u), u) for k, u in links.get("socials", [])]
    out = {
        "n_websites": len(links.get("websites", [])),
        "n_socials": len(kinds),
        "has_twitter": int(any(k == "twitter" for k, _ in kinds)),
        "has_telegram": int(any(k == "telegram" for k, _ in kinds)),
        "has_discord": int(any(k == "discord" for k, _ in kinds)),
        "has_tiktok": int(any(k == "tiktok" for k, _ in kinds)),
    }
    tw = next((u for k, u in kinds if k == "twitter"), None)
    if tw:
        p = urlparse(tw if "://" in tw else "https://" + tw).path.lower()
        out["tw_is_community"] = int("/communities/" in p or "/i/communities" in p)
        out["tw_is_post"] = int("/status/" in p)
        out["tw_is_search"] = int(p.startswith("/search") or p.startswith("/hashtag"))
    tg = next((u for k, u in kinds if k == "telegram"), None)
    if tg:
        out.update(telegram_stats(tg, http))
    if links.get("websites"):
        out.update(website_stats(links["websites"][0], http))
    return out
