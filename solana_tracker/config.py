from dataclasses import dataclass, field


@dataclass
class Config:
    db_path: str = "data/tracker.db"
    model_path: str = "data/model.joblib"
    picks_path: str = "data/latest_picks.csv"

    # Timing
    interval_min: int = 30          # how often a cycle runs
    horizon_min: int = 30           # how far ahead we judge the outcome
    horizon_tolerance_min: int = 12  # accept a re-check this many minutes early/late

    # What counts as a "successful" move over the horizon (+20% by default)
    win_threshold: float = 0.20

    # Universe
    track_hours: float = 48         # keep re-checking a coin this long after first seen
    max_tracked: int = 3000         # hard cap per cycle (API politeness)
    min_liquidity_usd: float = 1000  # ignore dust pools
    max_liquidity_usd: float = 5_000_000  # filters fake-liquidity pools and majors
    max_pair_age_days: float = 7    # "early" signals: skip established coins
    exclude_tokens: tuple = (
        "So11111111111111111111111111111111111111112",   # wrapped SOL
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
    )

    # Socials
    social_refresh_hours: float = 6
    max_social_checks_per_cycle: int = 60

    # Holder checks (RugCheck), recorded for coins in pools >= pick_min_liquidity_usd
    holder_check_gap_sec: float = 1.0   # pause between coins
    holder_check_max_sec: float = 120   # stop checking after this long

    # Trading assumptions (used for the training goal and the pretend-money test)
    stake_usd: float = 100.0         # pretend trade size
    swap_fee: float = 0.01           # fee per swap, each way
    pick_min_liquidity_usd: float = 25_000  # only pick coins whose pool is at least this deep
    pick_top_n: int = 5              # most picks per cycle (fewer if nothing looks profitable)

    # Learning
    min_train_samples: int = 300
    retrain_every_cycles: int = 6   # every 3h at a 30-min interval
    top_n_picks: int = 20

    # Extra discovery: DexScreener search terms (Solana pairs are kept, others dropped)
    search_terms: tuple = field(default_factory=lambda: (
        "solana", "sol", "pump", "pumpswap", "raydium", "meteora", "bonk", "meme",
        "ai", "agent", "cat", "dog", "frog", "pepe", "trump", "elon", "moon",
        "inu", "coin", "token", "baby", "based", "chad", "wif", "gm",
    ))
