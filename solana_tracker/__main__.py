"""Usage:
  python -m solana_tracker run            # loop forever, one cycle every 30 min
  python -m solana_tracker once           # a single cycle (for cron / GitHub Actions)
  python -m solana_tracker grade          # wait until the last batch is 30 min old, then grade it
  python -m solana_tracker train          # (re)train now and print what it learned
  python -m solana_tracker report         # data collected, model quality, current top picks
"""
import argparse
import json
import logging
import time

from . import collector, db, holders, model
from .config import Config
from .dexscreener import DexScreener

log = logging.getLogger("solana_tracker")


def _cfg(a) -> Config:
    c = Config()
    for k in ("db_path", "model_path", "interval_min", "horizon_min", "horizon_tolerance_min",
              "min_train_samples", "pick_min_liquidity_usd"):
        v = getattr(a, k, None)
        if v is not None:
            setattr(c, k, v)
    return c


def _pct(x):
    return "n/a" if x is None else f"{x:+.1%}"


def _print_metrics(m):
    if not m:
        print("No model yet (needs more labeled samples).")
        return
    if m.get("goal") != model.GOAL:
        print("The saved model is from the old +20% goal. Run `python -m solana_tracker train` to update it.")
        return
    print(f"Goal: profit on a pretend trade after fees and price impact. Picks only from pools "
          f">= ${m['eligible_min_liq']:,.0f}.")
    print(f"Samples: {m['n_samples']}, of which {m['n_eligible']} were in big-enough pools. "
          f"Their average trade: {_pct(m['eligible_mean_net'])}, "
          f"profitable {m['eligible_share_profitable'] or 0:.0%} of the time.")
    if "test_cycles" in m:
        print(f"Held-out test (newest 25%, {m['test_cycles']} cycles):")
        if "test_rank_corr" in m:
            print(f"  How well it ranks big-pool coins: {m['test_rank_corr']:+.2f} (0 = no skill, 1 = perfect)")
        print(f"  Its picks: {m['test_picks']} trades averaging {_pct(m['test_picks_mean_net'])} "
              f"vs {_pct(m['test_eligible_mean_net'])} for every big-pool coin")
        print("Strongest signals:")
        for name, imp in m.get("top_signals", []):
            d = m.get("signal_direction", {}).get(name, "")
            print(f"  {name:22s} {imp:+.5f}  profitable trades tend {d}")


def _print_paper(pt):
    if not pt:
        print("\nPretend-money test: no graded picks from the new model yet.")
        return
    print(f"\nPretend-money test ({pt['cycles']} cycles since the new model started; old-goal picks not counted):")
    print(f"  Assumes ${pt['stake']:.0f} into each pick, bought when picked and sold 30 min later,")
    print(f"  paying a {pt['fee']:.0%} swap fee each way plus price impact. Only pools >= ${pt['min_liq']:,.0f}.")
    print(f"  Up to {pt['top_n']} picks a cycle, only when it expects a profit. It sat out {pt['sat_out']} cycles.")
    for label, b in (("Its picks", pt["picks"]), ("Every big-pool coin (comparison)", pt["all"])):
        if not b:
            print(f"  {label}: no trades yet")
            continue
        print(f"  {label}: {b['trades']} trades in {b['coins']} coins, ${b['spent']:,.0f} spent")
        print(f"    Profit/loss: ${b['pnl']:+,.2f} ({b['pnl_pct']:+.1%}); "
              f"{b['win_trades']} of {b['trades']} trades made money")
        print(f"    Without the single best trade (${b['best_trade']:+,.2f}): ${b['pnl_without_best']:+,.2f}")
        print(f"    Fees and price impact cost about {-b['avg_cost_pct']:.1%} per round trip")
        if b["missing"]:
            print(f"    {b['missing']} trades had no price 30 min later (possible rug). "
                  f"If those lost everything: ${b['pnl_if_missing_rugged']:+,.2f}")


def cycle(con, client, cfg, n):
    scorer = model.load_scorer(cfg)
    stats = collector.run_cycle(con, client, cfg, scorer=scorer)
    log.info("cycle: %s", stats)
    log.info("holder checks: %s", holders.record(con, cfg, stats["ts"]))
    if n % cfg.retrain_every_cycles == 0:
        m = model.train(con, cfg)
        if m:
            con.execute("UPDATE runs SET trained=1, note=? WHERE ts=?", (json.dumps(m), stats["ts"]))
            con.commit()
            log.info("retrained: picks in test averaged %s", m.get("test_picks_mean_net"))
    picks = model.latest_picks(con, cfg)
    if not picks.empty:
        picks.to_csv(cfg.picks_path, index=False)
        log.info("top picks:\n%s", picks[["symbol", "expected_net", "liq_usd", "mcap"]].to_string(index=False))
    elif model.load_scorer(cfg):
        log.info("no picks this cycle: nothing in a big-enough pool looks profitable after costs")


def grade_when_due(con, client, cfg):
    due = collector.grade_due_ms(con, cfg)
    if due is None:
        log.info("nothing to grade")
        return
    wait = due / 1000 - time.time()
    if wait > 0:
        log.info("waiting %.1f min to grade the last batch", wait / 60)
        time.sleep(wait)
    stats = collector.grade(con, client, cfg)
    log.info("graded: %s", stats)
    if stats["checked"] and not stats["labeled"]:
        log.warning("no coins could be graded; DexScreener may be down or the batch is too old")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="solana_tracker")
    ap.add_argument("cmd", choices=["run", "once", "grade", "train", "report"])
    ap.add_argument("--db", dest="db_path")
    ap.add_argument("--model", dest="model_path")
    ap.add_argument("--interval", dest="interval_min", type=int)
    ap.add_argument("--horizon", dest="horizon_min", type=int)
    ap.add_argument("--tolerance", dest="horizon_tolerance_min", type=int,
                    help="minutes a re-check may be early/late and still count (default 12)")
    ap.add_argument("--min-pool", dest="pick_min_liquidity_usd", type=float,
                    help="only pick coins whose pool has at least this much liquidity in USD (default 25000)")
    ap.add_argument("--min-samples", dest="min_train_samples", type=int)
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.v else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = _cfg(a)
    con = db.connect(cfg.db_path)
    client = DexScreener()

    if a.cmd == "once":
        n = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0] + 1
        cycle(con, client, cfg, n)
    elif a.cmd == "grade":
        grade_when_due(con, client, cfg)
    elif a.cmd == "run":
        n = 0
        while True:
            n += 1
            start = time.time()
            try:
                cycle(con, client, cfg, n)
            except Exception:
                log.exception("cycle failed; will retry next interval")
            time.sleep(max(5, cfg.interval_min * 60 - (time.time() - start)))
    elif a.cmd == "train":
        _print_metrics(model.train(con, cfg))
    elif a.cmd == "report":
        r = con.execute("SELECT COUNT(*) n, SUM(label_status='labeled') l, "
                        "SUM(label_status='pending') p FROM snapshots").fetchone()
        runs = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        toks = con.execute("SELECT COUNT(*) FROM tokens").fetchone()[0]
        print(f"Cycles: {runs}  coins seen: {toks}  snapshots: {r['n']}  labeled: {r['l'] or 0}  "
              f"pending: {r['p'] or 0}")
        s = model.load_scorer(cfg)
        _print_metrics(s.metrics if s else None)
        _print_paper(model.paper_trade(con, cfg))
        p = model.latest_picks(con, cfg)
        if not p.empty:
            print("\nCurrent picks (expected_net = predicted return after costs):")
            print(p[["symbol", "expected_net", "liq_usd", "mcap", "dexscreener"]].to_string(index=False))


if __name__ == "__main__":
    main()
