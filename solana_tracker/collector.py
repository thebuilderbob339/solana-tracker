"""One 30-minute cycle: discover -> fetch stats -> label old snapshots -> snapshot -> socials."""
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from . import features, socials
from .db import loads

log = logging.getLogger(__name__)
SOL = "solana"


def discover(client, cfg) -> dict[str, dict]:
    """Return {token_address: meta} for Solana tokens surfaced by DexScreener's feeds."""
    found: dict[str, dict] = {}

    def add(addr, key, extra=None):
        if not addr:
            return
        m = found.setdefault(addr, {})
        m[key] = 1
        if extra:
            for k in ("description", "header", "links"):
                if extra.get(k) and not m.get(k):
                    m[k] = extra[k]

    for key, fn in (("src_profile", client.latest_profiles), ("src_boost", client.latest_boosts),
                    ("src_top_boost", client.top_boosts), ("src_takeover", client.community_takeovers)):
        try:
            for it in fn():
                if (it.get("chainId") or "").lower() == SOL:
                    add(it.get("tokenAddress"), key, it)
        except Exception as e:  # a broken feed should never kill the cycle
            log.warning("feed %s failed: %s", key, e)
    for q in cfg.search_terms:
        try:
            for p in client.search(q):
                if (p.get("chainId") or "").lower() == SOL:
                    add((p.get("baseToken") or {}).get("address"), "src_search")
        except Exception as e:
            log.warning("search %r failed: %s", q, e)
    return found


def _pick_tracked(con, discovered, cfg, now_ms):
    since = now_ms - int(cfg.track_hours * 3600_000)
    pending = [r[0] for r in con.execute(
        "SELECT DISTINCT token FROM snapshots WHERE label_status='pending'")]
    recent = [r[0] for r in con.execute(
        "SELECT address FROM tokens WHERE first_seen >= ? ORDER BY last_seen DESC", (since,))]
    ordered = list(dict.fromkeys(pending + list(discovered) + recent))
    return ordered[: cfg.max_tracked]


def _best_pairs(pairs):
    """Group pairs by base token; keep the deepest-liquidity pair per token."""
    best, counts = {}, {}
    for p in pairs:
        if (p.get("chainId") or "").lower() != SOL:
            continue
        a = (p.get("baseToken") or {}).get("address")
        if not a:
            continue
        counts[a] = counts.get(a, 0) + 1
        liq = ((p.get("liquidity") or {}).get("usd")) or 0
        if a not in best or liq > (((best[a].get("liquidity") or {}).get("usd")) or 0):
            best[a] = p
    return best, counts


def label_pending(con, best, cfg, now_ms):
    """Give a return to every snapshot taken ~horizon minutes ago."""
    lo = now_ms - (cfg.horizon_min + cfg.horizon_tolerance_min) * 60000
    hi = now_ms - (cfg.horizon_min - cfg.horizon_tolerance_min) * 60000
    labeled = missing = 0
    rows = con.execute(
        "SELECT id, token, ts, price_usd FROM snapshots WHERE label_status='pending' AND ts <= ?",
        (hi,)).fetchall()
    for r in rows:
        if r["ts"] < lo:  # we missed the window (e.g. machine was asleep)
            con.execute("UPDATE snapshots SET label_status='missing' WHERE id=?", (r["id"],))
            missing += 1
            continue
        p = best.get(r["token"])
        raw = features.raw_fields(p) if p else None
        if not raw or not raw["price_usd"] or not r["price_usd"]:
            continue  # no price right now; retry next cycle, else it ages into 'missing'
        ret = raw["price_usd"] / r["price_usd"] - 1
        if raw["liq_usd"] is not None and raw["liq_usd"] < 100:
            ret = -1.0  # pulled liquidity / rug
        con.execute(
            "UPDATE snapshots SET label_status='labeled', label_ts=?, label_price=?, label_liq=?, ret=? "
            "WHERE id=?", (now_ms, raw["price_usd"], raw["liq_usd"], ret, r["id"]))
        labeled += 1
    return labeled, missing


def grade_due_ms(con, cfg):
    """When the newest ungraded batch reaches the horizon, or None if nothing is waiting."""
    ts = con.execute("SELECT MAX(ts) FROM snapshots WHERE label_status='pending'").fetchone()[0]
    return None if ts is None else ts + cfg.horizon_min * 60000


def grade(con, client, cfg, now_ms: int | None = None) -> dict:
    """Look up prices for ungraded coins only and grade them; collects nothing new."""
    now_ms = now_ms or int(time.time() * 1000)
    tokens = [r[0] for r in con.execute(
        "SELECT DISTINCT token FROM snapshots WHERE label_status='pending'")]
    best, _ = _best_pairs(client.tokens(tokens))
    labeled, missing = label_pending(con, best, cfg, now_ms)
    # Count the grades on the newest run, which is the one that collected the batch.
    con.execute("UPDATE runs SET labeled=labeled+?, missing=missing+? WHERE ts=(SELECT MAX(ts) FROM runs)",
                (labeled, missing))
    con.commit()
    return {"ts": now_ms, "checked": len(tokens), "labeled": labeled, "missing": missing}


def _refresh_socials(con, best, cfg, now_ms, http):
    stale = now_ms - int(cfg.social_refresh_hours * 3600_000)
    todo = []
    for a, p in best.items():
        if ((p.get("liquidity") or {}).get("usd") or 0) < cfg.min_liquidity_usd:
            continue
        row = con.execute("SELECT social_checked_at, meta_json FROM tokens WHERE address=?", (a,)).fetchone()
        if row and row["social_checked_at"] and row["social_checked_at"] > stale:
            continue
        meta = loads(row["meta_json"], {}) if row else {}
        links = socials.normalize_links(p.get("info"), {"links": meta.get("links")})
        todo.append((a, links))
    todo = todo[: cfg.max_social_checks_per_cycle]

    def work(item):
        a, links = item
        try:
            return a, links, socials.analyze(links, http)
        except Exception as e:
            log.debug("socials %s failed: %s", a, e)
            return a, links, {}

    with ThreadPoolExecutor(max_workers=8) as ex:
        for a, links, res in ex.map(work, todo):
            con.execute("UPDATE tokens SET links_json=?, social_json=?, social_checked_at=? WHERE address=?",
                        (json.dumps(links), json.dumps(res), now_ms, a))
    return len(todo)


def run_cycle(con, client, cfg, now_ms: int | None = None, http=None, scorer=None) -> dict:
    now_ms = now_ms or int(time.time() * 1000)
    http = http or requests.Session()

    discovered = discover(client, cfg)
    for a, meta in discovered.items():
        row = con.execute("SELECT meta_json FROM tokens WHERE address=?", (a,)).fetchone()
        if row:
            merged = {**loads(row["meta_json"], {}), **meta}
            con.execute("UPDATE tokens SET meta_json=?, last_seen=? WHERE address=?",
                        (json.dumps(merged), now_ms, a))
        else:
            con.execute("INSERT INTO tokens(address, first_seen, last_seen, meta_json) VALUES (?,?,?,?)",
                        (a, now_ms, now_ms, json.dumps(meta)))

    tracked = _pick_tracked(con, discovered, cfg, now_ms)
    best, counts = _best_pairs(client.tokens(tracked))
    for a, p in best.items():
        bt = p.get("baseToken") or {}
        con.execute("UPDATE tokens SET symbol=?, name=?, last_seen=? WHERE address=?",
                    (bt.get("symbol"), bt.get("name"), now_ms, a))

    labeled, missing = label_pending(con, best, cfg, now_ms)
    social_checks = _refresh_socials(con, best, cfg, now_ms, http)

    snaps = []
    for a, p in best.items():
        raw = features.raw_fields(p)
        if not raw["price_usd"] or not cfg.min_liquidity_usd <= (raw["liq_usd"] or 0) <= cfg.max_liquidity_usd:
            continue
        created = p.get("pairCreatedAt") or 0
        if a in cfg.exclude_tokens or now_ms - created > cfg.max_pair_age_days * 86400_000:
            continue
        trow = con.execute("SELECT meta_json, social_json FROM tokens WHERE address=?", (a,)).fetchone()
        prev = con.execute(
            "SELECT ts, price_usd, liq_usd, vol_h1, txns_h1, "
            "(SELECT COUNT(*) FROM snapshots s2 WHERE s2.token=s.token) AS n "
            "FROM snapshots s WHERE token=? ORDER BY ts DESC LIMIT 1", (a,)).fetchone()
        prev = dict(prev) if prev and now_ms - prev["ts"] <= 3 * cfg.interval_min * 60000 else None
        f = features.build(p, now_ms, n_pairs=counts.get(a, 1), meta=loads(trow["meta_json"], {}),
                           prev=prev, social=loads(trow["social_json"], {}))
        snaps.append((a, now_ms, p.get("pairAddress"), raw["price_usd"], raw["liq_usd"], raw["vol_h1"],
                      raw["txns_h1"], raw["mcap"], json.dumps(f), f))

    scores = scorer([s[-1] for s in snaps]) if (scorer and snaps) else [None] * len(snaps)
    goal = getattr(scorer, "goal", None) if scorer else None
    con.executemany(
        "INSERT INTO snapshots(token, ts, pair_address, price_usd, liq_usd, vol_h1, txns_h1, mcap, "
        "features_json, score, model_goal) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [s[:-1] + (sc, goal if sc is not None else None) for s, sc in zip(snaps, scores)])

    stats = {"ts": now_ms, "discovered": len(discovered), "tracked": len(tracked),
             "snapshots": len(snaps), "labeled": labeled, "missing": missing,
             "social_checks": social_checks}
    con.execute("INSERT OR REPLACE INTO runs(ts, discovered, tracked, snapshots, labeled, missing, "
                "social_checks, trained) VALUES (?,?,?,?,?,?,?,0)",
                (now_ms, len(discovered), len(tracked), len(snaps), labeled, missing, social_checks))
    con.commit()
    return stats
