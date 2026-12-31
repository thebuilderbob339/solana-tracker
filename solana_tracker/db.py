import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    address TEXT PRIMARY KEY,
    symbol TEXT, name TEXT,
    first_seen INTEGER, last_seen INTEGER,
    meta_json TEXT DEFAULT '{}',
    links_json TEXT DEFAULT '{}',
    social_json TEXT, social_checked_at INTEGER
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT NOT NULL,
    ts INTEGER NOT NULL,            -- unix ms
    pair_address TEXT,
    price_usd REAL, liq_usd REAL, vol_h1 REAL, txns_h1 REAL, mcap REAL,
    features_json TEXT NOT NULL,
    label_status TEXT DEFAULT 'pending',   -- pending | labeled | missing
    label_ts INTEGER, label_price REAL, label_liq REAL, ret REAL,
    score REAL                       -- model probability at snapshot time, if a model existed
);
CREATE INDEX IF NOT EXISTS ix_snap_token_ts ON snapshots(token, ts);
CREATE INDEX IF NOT EXISTS ix_snap_status ON snapshots(label_status, ts);
-- Who held each big-pool coin when it was snapshotted (same token and ts). Record-only.
CREATE TABLE IF NOT EXISTS holder_checks (
    token TEXT NOT NULL, ts INTEGER NOT NULL,
    checked_at INTEGER,              -- unix ms; a little after ts
    creator TEXT, creator_pct REAL,  -- creator's share of supply, 0-100
    n_holders INTEGER, n_insiders INTEGER,
    top10_pct REAL,                  -- 10 biggest wallets' share, without pools and lockers
    risk_score REAL,
    holders_json TEXT,               -- top holders as [wallet, share, type, is_insider]
    PRIMARY KEY (token, ts)
);
CREATE TABLE IF NOT EXISTS runs (
    ts INTEGER PRIMARY KEY, discovered INTEGER, tracked INTEGER, snapshots INTEGER,
    labeled INTEGER, missing INTEGER, social_checks INTEGER, trained INTEGER, note TEXT
);
"""


def connect(path: str) -> sqlite3.Connection:
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(snapshots)")}
    if "model_goal" not in cols:  # added in v0.2; older databases get it here
        con.execute("ALTER TABLE snapshots ADD COLUMN model_goal TEXT")
        con.commit()
    return con


def loads(s, default=None):
    if not s:
        return default
    try:
        return json.loads(s)
    except ValueError:
        return default
