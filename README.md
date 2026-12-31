# Solana early-signal tracker

Every 30 minutes this program:

1. **Finds Solana coins** on DexScreener (new token profiles, boosted coins, community takeovers, plus ~25 search terms) and keeps re-checking each one for 48 hours. It focuses on young coins (pools under 7 days old, $1k to $5M liquidity), so SOL, stablecoins and fake-liquidity pools are skipped.
2. **Records ~80 stats per coin**: liquidity, market cap/FDV, age, volume and buy/sell counts over 5m/1h/6h/24h, buy ratio, price change, volume-to-liquidity, which DEX, boosts, and how each number changed since the last check.
3. **Checks the linked socials**: whether the website loads (and has a roadmap/tokenomics/whitepaper, or sits on a free host like linktr.ee or vercel), Telegram member and online counts, and what kind of X link it is (profile, community, or a single post).
   For coins in $25k+ pools it also saves who holds them, from [RugCheck](https://rugcheck.xyz): the creator and their share, the number of holders, the 20 biggest, and wallets linked to insiders. This is only recorded (table `holder_checks`) and doesn't affect the model or the picks. If RugCheck is down, the cycle carries on without it.
4. **Grades the last round**: 30 minutes later it looks up each coin's price again and records the return. Pulled liquidity counts as -100%.
5. **Learns what makes money after costs**: once there are 300+ graded snapshots, and every 6 cycles after that (3 hours at one cycle per 30 minutes), it trains a model to predict the return of a pretend $100 trade *after* a 1% swap fee each way and price impact from the pool's size. It tests itself on the newest 25% of data it didn't train on and prints which stats mattered.
6. **Picks only from bigger pools** ($25k+ liquidity by default, change with `--min-pool`): up to 5 coins a cycle, and none when nothing looks profitable. They're written to `data/latest_picks.csv`.
7. **Pretend-money test** (`report`): what buying every pick and selling 30 minutes later would have made or lost after costs, next to buying every big-pool coin. A coin whose price "rose" while more than half its pool vanished counts as a total loss (the pool was drained).

## Run it on your computer

```bash
pip install -r requirements.txt
python -m solana_tracker run        # leave this running; one cycle every 30 min
python -m solana_tracker report     # any time: data collected, model quality, current picks
python -m solana_tracker train      # force a retrain and see the strongest signals
```

Data goes in `data/tracker.db` (SQLite). The computer has to stay awake; cycles it sleeps through are simply skipped.

## Or run it in the cloud with GitHub Actions

Put this folder in a GitHub repo. `.github/workflows/tracker.yml` does the work on GitHub's computers, so your PC can be off. Each run collects a batch of coins, waits 30 minutes, then grades that same batch, so it takes a bit over 30 minutes. Runs are scheduled for :07 and :37, but GitHub often starts them late or skips some; that means fewer batches, not ungraded ones.

- **Public repo:** Actions minutes are free and unlimited. Anyone who finds the repo can see the code and the collected data.
- **Private repo:** the free plan includes 2,000 minutes a month. Each run lasts over 30 minutes because of the wait, so running around the clock would use far more than that. Keep the repo public.

The database is kept on a separate `data` branch that gets replaced on each save, so the repo doesn't grow by a full copy every time. The database is stored there compressed (`tracker.db.xz`), because GitHub refuses files over 100 MB. Each run saves twice: after collecting and after grading. To see the latest picks, open the `data` branch on GitHub and click `data/latest_picks.csv`.

## Options

| Flag | Default | Meaning |
|---|---|---|
| `--interval` | 30 | minutes between cycles |
| `--horizon` | 30 | minutes ahead to judge the outcome |
| `--min-pool` | 25000 | smallest pool (USD liquidity) it will pick from |
| `--min-samples` | 300 | graded snapshots needed before the first training |
| `--db`, `--model` | `data/…` | file locations |

More knobs (search terms, tracking window, minimum liquidity) are in `solana_tracker/config.py`.

## How to read the results

- **Pretend-money test** in `report` is the number to trust most. It only counts picks made *before* the outcome was known, by the current model.
- **"Without the single best trade"** shows whether one lucky moonshot is carrying the result.
- **Ranking skill** on held-out data: 0 means no skill. Anything steadily above 0.1 on real meme-coin data is worth watching.

## Limits to know

- **Not literally every Solana coin.** DexScreener has no "list all pairs" endpoint, so discovery relies on its feeds and search. It finds about 300 coins per cycle, of which roughly 50 to 200 are young enough to track; the tracked set grows as coins accumulate over 48 hours.
- **X/Twitter followers aren't readable** without a paid X API key, so X is judged only by the kind of link. Telegram counts come from the public t.me preview page.
- **30-minute returns are noisy.** Expect a few days of data (several thousand graded snapshots) before results mean much. The model learns patterns in past data; it can't see insider wallets, bundling, or a dev about to dump.
- Not financial advice. Treat picks as a research watchlist.

## Tests

`python -m pytest -q` runs a full simulation against a fake DexScreener with a hidden pattern planted in it. The model has to find that pattern (it does: AUC ≈ 0.84, top picks hit ~75% vs ~9% overall).
