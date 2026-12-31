"""Learn which snapshot stats precede a profitable 30-min trade, and score live coins.

Goal (v2): predict the return of a pretend trade *after* swap fees and price impact,
so a coin that pumps 20% in a tiny pool (where costs eat it) or that often crashes
is ranked down, and big losers count against a pattern.
"""
import json
import logging
import time

import joblib
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.inspection import permutation_importance

from .features import FEATURES

log = logging.getLogger(__name__)
GOAL = "net_after_costs_v2"
DRAINED = 0.5  # pool share left below which a price "gain" means the liquidity was pulled
CLIP = (-1.0, 1.0)  # cap single-trade outcomes at +100% so one moonshot can't dominate training


def after_costs(ret, liq_in, liq_out, stake, fee):
    """Return on `stake` dollars after swap fees and price impact on both trades.

    Price impact uses the constant-product formula: a pool with $L liquidity has
    about $L/2 on each side, so a $X trade gets (L/2) / (L/2 + X) of the fair price.

    In such a pool a rising price also raises the liquidity. If the price "rose" while
    most of the liquidity vanished, the pool was drained (a rug) and the price left
    behind is meaningless, so the trade counts as a total loss.
    """
    if ret > 0 and liq_in and liq_out is not None and liq_out < DRAINED * liq_in:
        return -1.0
    def impact(liq):
        half = (liq or 0) / 2
        return half / (half + stake) if half > 0 else 0.0
    value = stake * (1 - fee) * impact(liq_in) * (1 + ret)
    value = value * (1 - fee) * impact(liq_out if liq_out is not None else liq_in)
    return value / stake - 1


_after_costs = after_costs  # backwards-compatible name


def _net(df, cfg):
    return np.array([after_costs(r, a, b, cfg.stake_usd, cfg.swap_fee)
                     for r, a, b in zip(df["ret"], df["liq_usd"], df["label_liq"])])


def load_labeled(con) -> pd.DataFrame:
    rows = con.execute(
        "SELECT s.id, s.token, s.ts, s.ret, s.liq_usd, s.label_liq, s.features_json, t.symbol "
        "FROM snapshots s LEFT JOIN tokens t ON t.address=s.token "
        "WHERE s.label_status='labeled' ORDER BY s.ts").fetchall()
    if not rows:
        return pd.DataFrame()
    feats = pd.DataFrame([json.loads(r["features_json"]) for r in rows]).reindex(columns=FEATURES)
    meta = pd.DataFrame([{k: r[k] for k in ("id", "token", "ts", "ret", "liq_usd", "label_liq", "symbol")}
                         for r in rows])
    return pd.concat([meta, feats.astype(float)], axis=1)


def _model():
    return HistGradientBoostingRegressor(
        max_iter=300, learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=40,
        l2_regularization=1.0, random_state=0)


def _per_cycle_picks(df, pred, cfg):
    """Mimic live use: each cycle, the top N eligible coins the model expects to profit."""
    d = df.assign(pred=pred)
    d = d[(d["liq_usd"] >= cfg.pick_min_liquidity_usd) & (d["pred"] > 0)]
    d = d.sort_values(["ts", "pred"], ascending=[True, False])
    return d.groupby("ts").head(cfg.pick_top_n)


def train(con, cfg) -> dict | None:
    df = load_labeled(con)
    if len(df) < cfg.min_train_samples:
        log.info("only %d labeled samples (< %d); not training yet", len(df), cfg.min_train_samples)
        return None
    df["net"] = _net(df, cfg)
    y = np.clip(df["net"].to_numpy(), *CLIP)
    X = df[FEATURES].to_numpy(dtype=float)
    elig = (df["liq_usd"] >= cfg.pick_min_liquidity_usd).to_numpy()

    metrics = {"goal": GOAL, "n_samples": int(len(df)), "n_eligible": int(elig.sum()),
               "eligible_min_liq": cfg.pick_min_liquidity_usd,
               "eligible_mean_net": float(df.loc[elig, "net"].mean()) if elig.any() else None,
               "eligible_share_profitable": float((df.loc[elig, "net"] > 0).mean()) if elig.any() else None}

    # Walk-forward check: train on the oldest 75% of time, test on the newest 25%.
    cut_ts = df["ts"].quantile(0.75)
    tr, te = (df["ts"] <= cut_ts).to_numpy(), (df["ts"] > cut_ts).to_numpy()
    metrics["n_test"] = int(te.sum())
    metrics["n_test_eligible"] = int((te & elig).sum())
    if te.sum() >= 30 and tr.sum() >= 100:
        m = _model().fit(X[tr], y[tr])
        p = m.predict(X[te])
        test = df[te].reset_index(drop=True)
        e = (test["liq_usd"] >= cfg.pick_min_liquidity_usd).to_numpy()
        if e.sum() >= 10:
            metrics["test_rank_corr"] = float(spearmanr(p[e], test["net"][e]).statistic)
        picks = _per_cycle_picks(test, p, cfg)
        metrics["test_cycles"] = int(test["ts"].nunique())
        metrics["test_picks"] = int(len(picks))
        metrics["test_picks_mean_net"] = float(picks["net"].mean()) if len(picks) else None
        metrics["test_eligible_mean_net"] = float(test["net"][e].mean()) if e.any() else None
        pi = permutation_importance(m, X[te], y[te], scoring="neg_mean_absolute_error",
                                    n_repeats=5, random_state=0)
        order = np.argsort(-pi.importances_mean)[:15]
        metrics["top_signals"] = [(FEATURES[i], round(float(pi.importances_mean[i]), 5)) for i in order]
        good = df[df["net"] > 0]
        metrics["signal_direction"] = {
            FEATURES[i]: ("higher" if good[FEATURES[i]].median() > df[FEATURES[i]].median() else "lower")
            for i in order if pd.notna(good[FEATURES[i]].median()) and pd.notna(df[FEATURES[i]].median())}

    final = _model().fit(X, y)
    joblib.dump({"model": final, "features": FEATURES, "metrics": metrics, "goal": GOAL,
                 "trained_at": int(time.time() * 1000)}, cfg.model_path)
    return metrics


def load_scorer(cfg):
    try:
        bundle = joblib.load(cfg.model_path)
    except (FileNotFoundError, EOFError):
        return None
    if bundle.get("goal") != GOAL:
        log.info("saved model was trained for an older goal; ignoring it until the next training")
        return None
    m, cols = bundle["model"], bundle["features"]

    def score(feature_dicts):
        X = pd.DataFrame(feature_dicts).reindex(columns=cols).astype(float).to_numpy()
        return [float(v) for v in m.predict(X)]
    score.metrics = bundle.get("metrics", {})
    score.goal = GOAL
    return score


def latest_picks(con, cfg, limit=None) -> pd.DataFrame:
    ts = con.execute("SELECT MAX(ts) FROM snapshots WHERE model_goal=?", (GOAL,)).fetchone()[0]
    if ts is None:
        return pd.DataFrame()
    rows = con.execute(
        "SELECT t.symbol, t.name, s.token, s.score AS expected_net, s.price_usd, s.liq_usd, s.mcap, "
        "s.vol_h1, s.ts FROM snapshots s JOIN tokens t ON t.address=s.token "
        "WHERE s.ts=? AND s.model_goal=? AND s.liq_usd>=? AND s.score>0 ORDER BY s.score DESC LIMIT ?",
        (ts, GOAL, cfg.pick_min_liquidity_usd, limit or cfg.pick_top_n)).fetchall()
    df = pd.DataFrame([dict(r) for r in rows])
    if not df.empty:
        df["dexscreener"] = "https://dexscreener.com/solana/" + df["token"]
    return df


def paper_trade(con, cfg) -> dict:
    """Pretend we bought each live pick of the current-goal model and sold at the 30-min grade.

    Compared with buying every eligible coin (pool >= the pick cutoff) in the same cycles.
    """
    rows = con.execute(
        "SELECT ts, token, score, ret, liq_usd, label_liq, label_status FROM snapshots "
        "WHERE model_goal=? AND label_status IN ('labeled','missing') AND liq_usd>=?",
        (GOAL, cfg.pick_min_liquidity_usd)).fetchall()
    if not rows:
        return {}
    df = pd.DataFrame([dict(r) for r in rows])
    # A cycle where nothing was graded means the tracker was off, not that coins died.
    ok = df.groupby("ts")["label_status"].apply(lambda s: (s == "labeled").any())
    df = df[df["ts"].isin(ok[ok].index)]
    if df.empty:
        return {}
    picks = df[df["score"] > 0].sort_values(["ts", "score"], ascending=[True, False]).groupby("ts").head(
        cfg.pick_top_n)

    def book(sub):
        graded = sub[sub["label_status"] == "labeled"]
        if graded.empty:
            return None
        net = np.array([after_costs(r.ret, r.liq_usd, r.label_liq, cfg.stake_usd, cfg.swap_fee)
                        for r in graded.itertuples()])
        n_missing = int((sub["label_status"] == "missing").sum())
        pnl, best = float(net.sum() * cfg.stake_usd), float(net.max() * cfg.stake_usd)
        return {
            "trades": int(len(net)), "coins": int(sub["token"].nunique()),
            "spent": float(len(net) * cfg.stake_usd), "pnl": pnl,
            "pnl_pct": pnl / (len(net) * cfg.stake_usd),
            "pnl_without_best": pnl - best, "best_trade": best,
            "win_trades": int((net > 0).sum()),
            "avg_cost_pct": float(np.mean([after_costs(0.0, r.liq_usd, r.label_liq, cfg.stake_usd,
                                                       cfg.swap_fee) for r in graded.itertuples()])),
            "missing": n_missing, "pnl_if_missing_rugged": pnl - n_missing * cfg.stake_usd,
        }

    cycles = int(df["ts"].nunique())
    return {"cycles": cycles, "sat_out": cycles - int(picks["ts"].nunique()),
            "top_n": cfg.pick_top_n, "stake": cfg.stake_usd, "fee": cfg.swap_fee,
            "min_liq": cfg.pick_min_liquidity_usd, "picks": book(picks), "all": book(df)}
