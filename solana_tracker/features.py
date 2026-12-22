"""Turn a DexScreener pair (+ socials + previous snapshot) into numeric features."""
import math

WINDOWS = ("m5", "h1", "h6", "h24")
KNOWN_DEXES = ("raydium", "pumpswap", "meteora", "orca", "pumpfun", "launchlab")

SOCIAL_FEATURES = [
    "n_websites", "n_socials", "has_twitter", "has_telegram", "has_discord", "has_tiktok",
    "tw_is_community", "tw_is_post", "tw_is_search",
    "tg_ok", "tg_private_invite", "tg_members", "tg_online",
    "web_ok", "web_ms", "web_bytes", "web_has_roadmap", "web_has_tokenomics",
    "web_has_whitepaper", "web_free_host",
]

MARKET_FEATURES = (
    ["log_liq", "log_fdv", "log_mcap", "age_min", "log_age", "boosts_active",
     "has_profile", "has_header", "desc_len", "n_pairs", "mcap_to_liq", "pump_suffix"]
    + [f"pc_{w}" for w in WINDOWS]
    + [f"log_vol_{w}" for w in WINDOWS]
    + [f"buys_{w}" for w in WINDOWS]
    + [f"sells_{w}" for w in WINDOWS]
    + [f"buy_ratio_{w}" for w in WINDOWS]
    + [f"vol_to_liq_{w}" for w in ("m5", "h1", "h24")]
    + ["vol_m5_share_h1", "txn_m5_share_h1", "avg_trade_h1"]
    + [f"dex_{d}" for d in KNOWN_DEXES]
    + ["src_profile", "src_boost", "src_top_boost", "src_takeover", "src_search"]
)

DELTA_FEATURES = ["d_price_prev", "d_liq_prev", "d_vol_h1_prev", "d_txns_h1_prev",
                  "mins_since_prev", "n_prev_snapshots"]

# Still recorded in each snapshot, but kept out of the model because it describes
# the tracker's own timing, not the coin.
NOT_FOR_MODEL = {"mins_since_prev"}

FEATURES = [f for f in MARKET_FEATURES + DELTA_FEATURES + SOCIAL_FEATURES if f not in NOT_FOR_MODEL]


def _f(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _log(x):
    v = _f(x)
    return math.log10(v + 1) if v is not None and v >= 0 else None


def _ratio(a, b):
    a, b = _f(a), _f(b)
    return a / b if a is not None and b not in (None, 0) else None


def build(pair: dict, now_ms: int, *, n_pairs: int = 1, meta: dict | None = None,
          prev: dict | None = None, social: dict | None = None) -> dict:
    meta = meta or {}
    txns = pair.get("txns") or {}
    vol = pair.get("volume") or {}
    pc = pair.get("priceChange") or {}
    liq = _f((pair.get("liquidity") or {}).get("usd"))
    created = _f(pair.get("pairCreatedAt"))
    age_min = (now_ms - created) / 60000 if created else None
    info = pair.get("info") or {}
    dex = (pair.get("dexId") or "").lower()
    addr = (pair.get("baseToken") or {}).get("address", "")

    f = {
        "log_liq": _log(liq),
        "log_fdv": _log(pair.get("fdv")),
        "log_mcap": _log(pair.get("marketCap")),
        "age_min": age_min,
        "log_age": _log(age_min) if age_min is not None else None,
        "boosts_active": _f((pair.get("boosts") or {}).get("active")) or 0,
        "has_profile": int(bool(meta.get("src_profile") or info.get("imageUrl"))),
        "has_header": int(bool(info.get("header") or meta.get("header"))),
        "desc_len": len(meta.get("description") or ""),
        "n_pairs": n_pairs,
        "mcap_to_liq": _ratio(pair.get("marketCap") or pair.get("fdv"), liq),
        "pump_suffix": int(addr.endswith("pump")),
    }
    for w in WINDOWS:
        t = txns.get(w) or {}
        b, s = _f(t.get("buys")) or 0, _f(t.get("sells")) or 0
        f[f"pc_{w}"] = _f(pc.get(w))
        f[f"log_vol_{w}"] = _log(vol.get(w))
        f[f"buys_{w}"] = b
        f[f"sells_{w}"] = s
        f[f"buy_ratio_{w}"] = b / (b + s) if b + s else None
    for w in ("m5", "h1", "h24"):
        f[f"vol_to_liq_{w}"] = _ratio(vol.get(w), liq)
    f["vol_m5_share_h1"] = _ratio(vol.get("m5"), vol.get("h1"))
    t5 = (f["buys_m5"] or 0) + (f["sells_m5"] or 0)
    t1 = (f["buys_h1"] or 0) + (f["sells_h1"] or 0)
    f["txn_m5_share_h1"] = t5 / t1 if t1 else None
    f["avg_trade_h1"] = _ratio(vol.get("h1"), t1)
    for d in KNOWN_DEXES:
        f[f"dex_{d}"] = int(dex == d)
    for k in ("src_profile", "src_boost", "src_top_boost", "src_takeover", "src_search"):
        f[k] = int(bool(meta.get(k)))

    price = _f(pair.get("priceUsd"))
    if prev:
        f["d_price_prev"] = _ratio(price, prev.get("price_usd"))
        f["d_price_prev"] = f["d_price_prev"] - 1 if f["d_price_prev"] is not None else None
        f["d_liq_prev"] = _ratio(liq, prev.get("liq_usd"))
        f["d_vol_h1_prev"] = _ratio(vol.get("h1"), prev.get("vol_h1"))
        f["d_txns_h1_prev"] = _ratio(t1, prev.get("txns_h1"))
        f["mins_since_prev"] = (now_ms - prev["ts"]) / 60000
        f["n_prev_snapshots"] = prev.get("n", 1)
    else:
        for k in DELTA_FEATURES:
            f[k] = None
        f["n_prev_snapshots"] = 0

    for k in SOCIAL_FEATURES:
        f[k] = (social or {}).get(k)
    return f


def raw_fields(pair: dict) -> dict:
    """The few raw numbers we keep alongside features, for labeling and deltas."""
    t1 = (pair.get("txns") or {}).get("h1") or {}
    return {
        "price_usd": _f(pair.get("priceUsd")),
        "liq_usd": _f((pair.get("liquidity") or {}).get("usd")),
        "vol_h1": _f((pair.get("volume") or {}).get("h1")),
        "txns_h1": (_f(t1.get("buys")) or 0) + (_f(t1.get("sells")) or 0),
        "mcap": _f(pair.get("marketCap") or pair.get("fdv")),
    }
