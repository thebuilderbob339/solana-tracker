"""Record who holds each big-pool coin, from RugCheck's public API (no key needed).

RugCheck only shows holders as they are now, so this has to be saved as each batch is
collected. It is record-only: nothing here feeds the model or the picks. A RugCheck
problem must never cost a cycle, so every failure is logged and skipped.
"""
import json
import logging
import time

import requests

log = logging.getLogger(__name__)
URL = "https://api.rugcheck.xyz/v1/tokens/{}/report"
GIVE_UP_AFTER = 3  # failures in a row before assuming RugCheck is down


def _fetch(http, token):
    for attempt in range(2):
        r = http.get(URL.format(token), timeout=10)
        if r.status_code != 429:
            break
        if attempt == 0:
            time.sleep(10)  # over the rate limit
    if r.status_code != 200:
        raise requests.RequestException(f"HTTP {r.status_code}")
    return r.json()


def summarize(report: dict, pair_address: str | None) -> dict:
    """The parts of a RugCheck report worth keeping. Shares are % of supply (0-100)."""
    known = report.get("knownAccounts") or {}
    pools = {m.get("pubkey") for m in report.get("markets") or []} | {pair_address}
    holders = []
    for h in report.get("topHolders") or []:
        owner = h.get("owner")
        kind = "AMM" if owner in pools else (known.get(owner) or {}).get("type")
        holders.append([owner, round(h.get("pct") or 0, 4), kind, int(bool(h.get("insider")))])
    # Pools and lockers aren't people who can sell, so they don't count as big holders.
    wallets = [h[1] for h in holders if h[2] not in ("AMM", "LOCKER")]
    supply = (report.get("token") or {}).get("supply")
    balance = report.get("creatorBalance")
    return {
        "creator": report.get("creator"),
        "creator_pct": 100 * balance / supply if supply and balance is not None else None,
        "n_holders": report.get("totalHolders"),
        "n_insiders": report.get("graphInsidersDetected"),
        "top10_pct": sum(sorted(wallets, reverse=True)[:10]) if wallets else None,
        "risk_score": report.get("score_normalised"),
        "holders_json": json.dumps(holders, separators=(",", ":")),
    }


def record(con, cfg, ts: int, http=None) -> dict:
    """Save a holder check for every big-pool coin in the batch collected at `ts`."""
    stats = {"wanted": 0, "saved": 0, "failed": 0}
    try:
        http = http or requests.Session()
        rows = con.execute(
            "SELECT token, pair_address FROM snapshots WHERE ts=? AND liq_usd>=? ORDER BY liq_usd DESC",
            (ts, cfg.pick_min_liquidity_usd)).fetchall()
        stats["wanted"] = len(rows)
        deadline = time.monotonic() + cfg.holder_check_max_sec
        in_a_row = 0
        for row in rows:
            if in_a_row >= GIVE_UP_AFTER or time.monotonic() > deadline:
                log.warning("RugCheck is down or slow; skipping the remaining holder checks")
                break
            try:
                s = summarize(_fetch(http, row["token"]), row["pair_address"])
            except Exception as e:
                log.warning("holder check %s failed: %s", row["token"], e)
                stats["failed"] += 1
                in_a_row += 1
                continue
            in_a_row = 0
            con.execute(
                "INSERT OR REPLACE INTO holder_checks(token, ts, checked_at, creator, creator_pct, "
                "n_holders, n_insiders, top10_pct, risk_score, holders_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (row["token"], ts, int(time.time() * 1000), s["creator"], s["creator_pct"], s["n_holders"],
                 s["n_insiders"], s["top10_pct"], s["risk_score"], s["holders_json"]))
            con.commit()
            stats["saved"] += 1
            time.sleep(cfg.holder_check_gap_sec)
    except Exception:
        log.exception("holder checks stopped early; the cycle carries on")
        con.rollback()
    return stats
