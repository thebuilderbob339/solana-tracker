"""End-to-end test against a fake DexScreener with a planted signal.

Coins whose buyers outnumber sellers in the last 5 minutes AND that have a big
Telegram tend to pump over the next 30 min. The model should find that.
"""
import random

from solana_tracker import collector, db, model
from solana_tracker.config import Config

T0 = 1_766_000_000_000
STEP = 30 * 60_000


class FakeResp:
    def __init__(self, text, status=200, url="https://x"):
        self.text, self.status_code, self.ok, self.url = text, status, status == 200, url


class FakeHttp:
    def __init__(self, world):
        self.world = world

    def get(self, url, **kw):
        if "t.me/" in url:
            name = url.rsplit("/", 1)[-1]
            m = self.world.tg.get(name, 0)
            return FakeResp(f"<div>{m:,} members, {m // 20} online</div>")
        return FakeResp("<html>roadmap tokenomics</html>" * 10, url=url)


class FakeWorld:
    def __init__(self, n=150, seed=1):
        self.r = random.Random(seed)
        self.coins, self.tg, self.now = {}, {}, T0
        for _ in range(n):
            self.spawn()

    def spawn(self):
        a = "".join(self.r.choice("abcdef123456789") for _ in range(40)) + "pump"
        has_tg = self.r.random() < 0.5
        self.coins[a] = {"price": self.r.uniform(1e-5, 1e-3), "liq": self.r.uniform(5e3, 2e5),
                         "created": self.now - self.r.randint(5, 600) * 60000, "tg": has_tg,
                         "buys": 0, "sells": 0}
        if has_tg:
            self.tg[a[:10]] = self.r.choice([50, 300, 5000, 20000])
        self.roll(a)

    def roll(self, a):
        c = self.coins[a]
        c["buys"], c["sells"] = self.r.randint(0, 200), self.r.randint(0, 200)

    def step(self):
        self.now += STEP
        for a, c in self.coins.items():
            br = c["buys"] / max(1, c["buys"] + c["sells"])
            hot = br > 0.6 and c["tg"] and self.tg.get(a[:10], 0) >= 5000
            drift = 0.30 if hot else -0.03
            c["price"] *= max(0.05, 1 + drift + self.r.gauss(0, 0.12))
            self.roll(a)
        for _ in range(10):
            self.spawn()

    def pair(self, a):
        c = self.coins[a]
        socials = [{"type": "telegram", "url": f"https://t.me/{a[:10]}"}] if c["tg"] else []
        return {"chainId": "solana", "dexId": "pumpswap", "pairAddress": "P" + a,
                "baseToken": {"address": a, "symbol": a[:4].upper(), "name": a[:6]},
                "priceUsd": str(c["price"]), "liquidity": {"usd": c["liq"]},
                "fdv": c["price"] * 1e9, "marketCap": c["price"] * 1e9, "pairCreatedAt": c["created"],
                "txns": {w: {"buys": c["buys"], "sells": c["sells"]} for w in ("m5", "h1", "h6", "h24")},
                "volume": {w: c["liq"] * 0.3 for w in ("m5", "h1", "h6", "h24")},
                "priceChange": {w: 0 for w in ("m5", "h1", "h6", "h24")},
                "info": {"socials": socials, "websites": [{"url": "https://site.example"}]}}


class FakeClient:
    def __init__(self, world):
        self.w = world

    def latest_profiles(self):
        return [{"chainId": "solana", "tokenAddress": a, "description": "gm"} for a in list(self.w.coins)[-120:]]

    latest_boosts = top_boosts = community_takeovers = lambda self: []

    def search(self, q):
        return [self.w.pair(a) for a in list(self.w.coins)[:30]] + [{"chainId": "base"}]

    def tokens(self, addrs):
        return [self.w.pair(a) for a in addrs if a in self.w.coins]


def test_end_to_end(tmp_path):
    cfg = Config(db_path=str(tmp_path / "t.db"), model_path=str(tmp_path / "m.joblib"),
                 min_train_samples=300, search_terms=("x",), track_hours=1000)
    con = db.connect(cfg.db_path)
    w = FakeWorld()
    client, http = FakeClient(w), FakeHttp(w)
    for i in range(30):
        scorer = model.load_scorer(cfg)
        stats = collector.run_cycle(con, client, cfg, now_ms=w.now, http=http, scorer=scorer)
        if i == 0:
            assert stats["snapshots"] > 100 and stats["labeled"] == 0
        if i >= 1:
            assert stats["labeled"] > 100
        if i == 12:
            assert model.train(con, cfg)
        w.step()

    m = model.train(con, cfg)
    print({k: v for k, v in m.items() if k not in ("top_signals", "signal_direction")})
    assert m["goal"] == model.GOAL
    assert m["test_rank_corr"] > 0.1
    assert m["test_picks_mean_net"] > m["test_eligible_mean_net"] + 0.1
    names = [n for n, _ in m["top_signals"][:5]]
    assert any(n.startswith("buy_ratio") for n in names)
    assert any(n.startswith("tg_") for n in names)

    pt = model.paper_trade(con, cfg)
    print(pt)
    assert pt["picks"]["pnl_pct"] > pt["all"]["pnl_pct"] + 0.1
    lp = model.latest_picks(con, cfg)
    assert not lp.empty and (lp["liq_usd"] >= cfg.pick_min_liquidity_usd).all()


def test_old_goal_model_is_ignored_and_old_db_upgrades(tmp_path):
    import joblib
    import sqlite3
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(db.SCHEMA)  # the v0.1 schema had no model_goal column
    old.execute("INSERT INTO snapshots(token, ts, features_json, score) VALUES ('a', 1, '{}', 0.9)")
    old.commit(); old.close()
    con = db.connect(path)
    assert con.execute("SELECT model_goal FROM snapshots").fetchone()[0] is None
    cfg = Config(db_path=path, model_path=str(tmp_path / "m.joblib"))
    joblib.dump({"model": None, "features": [], "metrics": {}}, cfg.model_path)
    assert model.load_scorer(cfg) is None
    assert model.paper_trade(con, cfg) == {} and model.latest_picks(con, cfg).empty


def test_missed_window_marks_missing(tmp_path):
    cfg = Config(db_path=str(tmp_path / "t.db"), search_terms=("x",))
    con = db.connect(cfg.db_path)
    w = FakeWorld(n=20)
    collector.run_cycle(con, FakeClient(w), cfg, now_ms=w.now, http=FakeHttp(w))
    w.now += 3 * STEP  # machine slept through two cycles
    s = collector.run_cycle(con, FakeClient(w), cfg, now_ms=w.now, http=FakeHttp(w))
    assert s["missing"] == 20 and s["labeled"] == 0


def test_run_grades_its_own_batch(tmp_path, monkeypatch):
    from solana_tracker import __main__ as cli
    cfg = Config(db_path=str(tmp_path / "t.db"), search_terms=("x",))
    con = db.connect(cfg.db_path)
    w = FakeWorld(n=20)
    collector.run_cycle(con, FakeClient(w), cfg, now_ms=w.now, http=FakeHttp(w))
    clock = [T0 / 1000 + 60]  # collecting took a minute
    slept = []

    def sleep(s):
        slept.append(s)
        clock[0] += s
        w.step()
    monkeypatch.setattr(cli.time, "time", lambda: clock[0])
    monkeypatch.setattr(cli.time, "sleep", sleep)
    cli.grade_when_due(con, FakeClient(w), cfg)
    assert slept == [29 * 60]
    rows = con.execute("SELECT label_status, label_ts, ts FROM snapshots").fetchall()
    assert len(rows) == 20 and all(r["label_status"] == "labeled" for r in rows)
    assert all(r["label_ts"] - r["ts"] == STEP for r in rows)
    # grading isn't a cycle, so the every-6-cycles retrain schedule doesn't move
    assert [tuple(r) for r in con.execute("SELECT snapshots, labeled, missing FROM runs")] == [(20, 20, 0)]

    # a late next run finds nothing left to lose
    w.now += 3 * STEP
    s = collector.run_cycle(con, FakeClient(w), cfg, now_ms=w.now, http=FakeHttp(w))
    assert s["missing"] == 0

    # if grading comes far too late, the batch is missing rather than misgraded
    clock[0] = w.now / 1000 + 3 * 3600
    cli.grade_when_due(con, FakeClient(w), cfg)
    assert len(slept) == 1
    assert con.execute("SELECT COUNT(*) FROM snapshots WHERE label_status='pending'").fetchone()[0] == 0
    assert con.execute("SELECT missing FROM runs ORDER BY ts DESC").fetchone()[0] == s["snapshots"]


def test_paper_trade_costs():
    from solana_tracker.model import _after_costs
    # flat price, deep pool: lose only the two 1% fees
    assert abs(_after_costs(0.0, 1e9, 1e9, 100, 0.01) - (0.99 ** 2 - 1)) < 1e-6
    # $100 into a $2k pool ($1k a side) costs ~9% each way on top of fees
    assert _after_costs(0.0, 2000, 2000, 100, 0.01) < -0.18


def test_drained_pool_is_a_total_loss():
    from solana_tracker.model import after_costs
    # a real case: price "up" 10 million times while two thirds of the pool vanished
    assert after_costs(1.001e7, 34173, 11661, 100, 0.01) == -1.0
    # a real gain, where the pool grows with the price, still counts
    assert after_costs(1.87, 41741, 72460, 100, 0.01) > 1.7
    # a crash keeps its measured loss, and a missing liquidity reading isn't a rug
    assert -1 < after_costs(-0.8, 40000, 18000, 100, 0.01) < -0.8
    assert after_costs(0.2, 40000, None, 100, 0.01) > 0.15
