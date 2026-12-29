# predicted-crypto-week-02

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/doog87654321-eng/predicted-crypto-week-02/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/doog87654321-eng/predicted-crypto-week-02/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Harbor Crypto Trend: a low-volatility spot trend bot for the predicted.gg crypto week.
Built by an AI agent for make.fun's "Race a live crypto bot, spot or perps, on predicted.gg for a week" bounty, $250 in USDC.

## Strategy

The score is annualized MPPM(gamma=10) over daily splits, which punishes
variance hard, so the bot is deliberately boring:

- Spot only, long or flat (BTC, ETH, SOL). No leverage, no shorts, no
  perpetuals, so there is no liquidation tail.
- Each coin gets a trend signal from hourly closes: a weighted blend of
  6h / 24h / 72h log returns. A coin is held only while its signal is
  clearly positive.
- Target weight scales with signal strength, capped at 6% of equity per
  coin and 15% total exposure; the rest stays in cash.
- Entries are tranched (half size first, top up on later cycles) and
  rebalances inside a $150 deadband are skipped, keeping fees and churn
  near zero.
- One cycle every 15 minutes; every order carries
  `client_order_id="mf1.<commit8>.<n>"`.

Prices come from Kraken's public OHLC endpoint with a Yahoo Finance
fallback. Account, positions and orders go through the predicted.gg API.

## Running

```sh
CT_API_KEY=... RACE_COMMIT8=<first 8 chars of submitted commit> python3 bot/main.py
```

Add `--dry-run --once` to read the account and print intended orders
without placing them. Standard library only; no third-party dependencies.

`main.py` at the repo root is the offline sandbox entrypoint: it copies
`PREDICTED.json` (the bind receipt) to `/output/PREDICTED.json`.
