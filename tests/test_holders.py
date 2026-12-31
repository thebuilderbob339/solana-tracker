import json

import pytest
import requests

from solana_tracker import __main__ as cli
from solana_tracker import db, holders
from solana_tracker.config import Config
from solana_tracker.features import FEATURES

REPORT = {
    "creator": "Dev", "creatorBalance": 50, "token": {"supply": 1000}, "totalHolders": 321,
    "graphInsidersDetected": 7, "score_normalised": 12, "markets": [{"pubkey": "Pool2"}],
    "knownAccounts": {"Lock": {"type": "LOCKER"}, "Dev": {"type": "CREATOR"}},
    "topHolders": [{"owner": "Pool", "pct": 40}, {"owner": "Pool2", "pct": 9}, {"owner": "Lock", "pct": 8},
                   {"owner": "Dev", "pct": 5}, {"owner": "W", "pct": 3, "insider": True}],
}


class Http:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def get(self, url, **kw):
        self.calls.append(url)
        r = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if isinstance(r, Exception):
            raise r
        resp = requests.Response()
        resp.status_code, body = r
        resp._content = (body if isinstance(body, str) else json.dumps(body)).encode()
        return resp


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(holders.time, "sleep", lambda s: None)
    cfg = Config(db_path=str(tmp_path / "t.db"), model_path=str(tmp_path / "m.joblib"))
    con = db.connect(cfg.db_path)
    for i, liq in enumerate([90_000, 80_000, 70_000, 60_000, 30_000, 24_000]):
        con.execute("INSERT INTO snapshots(token, ts, pair_address, liq_usd, features_json) "
                    "VALUES (?, 5, 'Pool', ?, '{}')", (f"c{i}", liq))
    con.commit()
    return con, cfg


def n_saved(con):
    return con.execute("SELECT COUNT(*) FROM holder_checks").fetchone()[0]


def test_records_big_pool_coins_only(setup):
    con, cfg = setup
    assert holders.record(con, cfg, 5, Http((200, REPORT))) == {"wanted": 5, "saved": 5, "failed": 0}
    r = con.execute("SELECT * FROM holder_checks WHERE token='c0' AND ts=5").fetchone()
    assert (r["creator"], r["creator_pct"], r["n_holders"], r["n_insiders"]) == ("Dev", 5, 321, 7)
    assert r["top10_pct"] == 8  # Dev + W; pools and the locker don't count
    assert json.loads(r["holders_json"])[-1] == ["W", 3, None, 1]


@pytest.mark.parametrize("reply", [requests.ConnectionError("down"), (500, ""), (429, ""),
                                   (200, "<html>"), (200, []), (200, {"topHolders": ["odd"]})])
def test_outage_or_junk_gives_up_quietly(setup, reply):
    con, cfg = setup
    assert holders.record(con, cfg, 5, Http(reply)) == {"wanted": 5, "saved": 0, "failed": 3}
    assert n_saved(con) == 0


def test_one_failure_does_not_stop_the_rest(setup):
    con, cfg = setup
    assert holders.record(con, cfg, 5, Http((404, ""), (200, REPORT)))["saved"] == 4


def test_time_limit(setup):
    con, cfg = setup
    cfg.holder_check_max_sec = -1
    http = Http((200, REPORT))
    assert holders.record(con, cfg, 5, http)["saved"] == 0 and not http.calls


def test_database_error_does_not_raise(setup):
    con, cfg = setup
    con.execute("DROP TABLE holder_checks")
    assert holders.record(con, cfg, 5, Http((200, REPORT)))["saved"] == 0


def test_cycle_survives_outage(setup, monkeypatch):
    con, cfg = setup
    monkeypatch.setattr(cli.collector, "run_cycle", lambda *a, **k: {"ts": 5})
    http = Http(requests.ConnectionError("down"))
    monkeypatch.setattr(holders.requests, "Session", lambda: http)
    cli.cycle(con, None, cfg, 1)
    assert len(http.calls) == 3


def test_kept_out_of_the_model():
    cols = {"creator", "creator_pct", "n_holders", "n_insiders", "top10_pct", "risk_score"}
    assert not cols & set(FEATURES)
