#!/usr/bin/env python3
"""Harbor Crypto Trend: a low-volatility spot trend bot for predicted.gg.

Built for make.fun's predicted-crypto-week-02 bounty. The score is
annualized MPPM(gamma=10) over daily splits, which punishes variance
hard, so this bot is deliberately boring:

- Spot only, long or flat. No leverage, no shorts, no perps, so no
  liquidation tail.
- Three liquid coins (BTC, ETH, SOL). Each gets a trend signal from
  hourly closes: a weighted blend of 6h / 24h / 72h log returns.
- A coin is held only while its signal is clearly positive; target
  weight scales with signal strength, capped at 6% of equity per coin
  and 15% total exposure. The other 85%+ sits in cash, which is what
  keeps daily volatility tiny.
- Entries are tranched: the first cycle places half the target, later
  cycles top up. Rebalances smaller than a deadband are skipped so
  fees and churn stay near zero.
- One cycle every 15 minutes. Every order is tagged
  client_order_id="mf1.<commit8>.<n>".

Prices come from Kraken's public OHLC endpoint (small window), with a
Yahoo Finance chart fallback. predicted.gg itself serves no quotes.
Account, positions and orders go through the predicted.gg API with
CT_API_KEY from the environment. Standard library only.
"""

import argparse
import json
import math
import os
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# This machine reaches the internet through an egress proxy; urllib
# only honours it when a ProxyHandler opener is installed.
urllib.request.install_opener(
    urllib.request.build_opener(urllib.request.ProxyHandler()))

API_BASE = os.environ.get("PREDICTED_API_URL",
                          os.environ.get("CT_API_URL",
                                         "https://api.predicted.gg")).rstrip("/")
COINS = ["BTC", "ETH", "SOL"]
MAX_TOTAL_WEIGHT = 0.15
MAX_COIN_WEIGHT = 0.06
SIGNAL_FLOOR = 0.002          # min blended log-return to hold a coin
FULL_SIGNAL = 0.03            # signal at which a coin reaches its cap
DEADBAND_USD = 150.0          # ignore rebalances smaller than this
POLL_SECONDS = 900
STATE_PATH = os.path.expanduser("~/.makefun/crypto-bot-state.json")


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def curl_fallback(url, api_key=None, payload=None):
    """Last-resort transport: the egress proxy sometimes truncates
    urllib reads mid-body; curl survives those responses."""
    cmd = ["curl", "-s", "-m", "25", "-H", "Accept: application/json"]
    if api_key:
        cmd += ["-H", f"Authorization: Bearer {api_key}"]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json",
                "-d", json.dumps(payload)]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, timeout=30)
    return json.loads(out.stdout.decode())


def http_json(url, api_key=None, payload=None, timeout=20):
    headers = {"Accept": "application/json",
               "User-Agent": "harbor-crypto-trend/1.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except Exception as exc:
            last = exc
            if isinstance(exc, urllib.error.HTTPError):
                if exc.code == 429:
                    time.sleep(30 * (attempt + 1))
                    continue
                if exc.code < 500:
                    raise
            time.sleep(2 * (attempt + 1))
    try:
        return curl_fallback(url, api_key, payload)
    except Exception:
        raise last


# ------------------------------------------------------------------ prices
def kraken_hourly(base):
    """Hourly closes (oldest first) for e.g. BTC from Kraken public OHLC.
    The since window keeps the response small enough for the proxy."""
    since = int(time.time()) - 4 * 86400
    url = (f"https://api.kraken.com/0/public/OHLC?pair={base}USD"
           f"&interval=60&assetVersion=1&since={since}")
    doc = http_json(url)
    result = doc.get("result") or {}
    for key, val in result.items():
        if key != "last" and isinstance(val, list) and val:
            return [float(c[4]) for c in val if float(c[4]) > 0]
    raise RuntimeError(f"Kraken OHLC empty for {base}: {doc.get('error')}")


def yahoo_hourly(base):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/"
           f"{base}-USD?interval=1h&range=5d")
    doc = http_json(url)
    closes = doc["chart"]["result"][0]["indicators"]["quote"][0]["close"]
    return [float(c) for c in closes if c]


def hourly_closes(base):
    try:
        return kraken_hourly(base)
    except Exception as exc:
        log(f"{base}: Kraken failed ({exc}); trying Yahoo")
        return yahoo_hourly(base)


def trend_signal(closes):
    """Weighted multi-horizon log return; positive means uptrend."""
    if len(closes) < 25:
        return 0.0
    last = closes[-1]
    total, weight = 0.0, 0.0
    for hours, w in ((6, 1.0), (24, 2.0), (72, 3.0)):
        if len(closes) > hours:
            total += w * math.log(last / closes[-1 - hours])
            weight += w
    return total / weight if weight else 0.0


def vol_scale(closes):
    """Shrink exposure when realized hourly volatility is elevated.

    MPPM(gamma=10) charges (gamma/2)*sigma^2, so the same trend is
    worth less size in a jumpy tape. Baseline hourly sigma for majors
    is roughly 0.4%; at 1.2% the scale bottoms out at 1/3.
    """
    if len(closes) < 25:
        return 1.0
    rets = [math.log(closes[i] / closes[i - 1])
            for i in range(len(closes) - 24, len(closes))]
    mean = sum(rets) / len(rets)
    sigma = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
    if sigma <= 0.004:
        return 1.0
    return max(1.0 / 3.0, 0.004 / sigma)


# ------------------------------------------------------------------- state
def load_state():
    try:
        with open(STATE_PATH) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"counter": 0, "entered": {}}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w") as fh:
        json.dump(state, fh)


# --------------------------------------------------------------------- bot
class Bot:
    def __init__(self, api_key, commit8, dry_run):
        self.key = api_key
        self.commit8 = commit8
        self.dry = dry_run
        self.state = load_state()

    def account(self):
        doc = http_json(f"{API_BASE}/v1/account", self.key)
        acct = doc.get("account", doc)
        return float(acct.get("equity") or acct.get("cash") or 0)

    def positions(self):
        doc = http_json(f"{API_BASE}/v1/positions", self.key)
        rows = (doc.get("items") or doc.get("positions")
                or (doc if isinstance(doc, list) else []))
        out = {}
        for row in rows:
            qty = float(row.get("qty") or row.get("quantity") or 0)
            if qty:
                out[row["symbol"]] = qty
        return out

    def place(self, symbol, side, qty):
        self.state["counter"] += 1
        n = self.state["counter"]
        order = {
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "qty": f"{qty:.6f}",
            "time_in_force": "gtc",
            "client_order_id": f"mf1.{self.commit8}.{n}",
        }
        log(f"ORDER {side} {qty:.6f} {symbol} id={order['client_order_id']}"
            f"{' (dry-run)' if self.dry else ''}")
        save_state(self.state)
        if self.dry:
            return {"status": "dry_run"}
        return http_json(f"{API_BASE}/v1/orders", self.key, payload=order)

    def cycle(self):
        equity = self.account()
        held = self.positions()
        log(f"equity=${equity:,.2f} positions={held}")

        targets = {}
        for coin in COINS:
            try:
                closes = hourly_closes(coin)
            except Exception as exc:
                log(f"{coin}: price fetch failed ({exc}); holding")
                continue
            signal = trend_signal(closes)
            price = closes[-1]
            if signal <= SIGNAL_FLOOR:
                weight = 0.0
            else:
                weight = (MAX_COIN_WEIGHT * min(1.0, signal / FULL_SIGNAL)
                          * vol_scale(closes))
            targets[coin] = (weight, price, signal)
            log(f"{coin}: price=${price:,.2f} signal={signal:+.4f} "
                f"vol_scale={vol_scale(closes):.2f} "
                f"target_weight={weight:.3f}")

        total = sum(w for w, _, _ in targets.values())
        if total > MAX_TOTAL_WEIGHT:
            scale = MAX_TOTAL_WEIGHT / total
            targets = {c: (w * scale, p, s) for c, (w, p, s) in targets.items()}

        for coin, (weight, price, _signal) in targets.items():
            symbol = f"{coin}-USD"
            current_usd = held.get(symbol, 0.0) * price
            target_usd = weight * equity
            # Tranche entries: a fresh position starts at half size and
            # tops up on later cycles while the signal holds.
            if current_usd == 0 and target_usd > 0:
                target_usd *= 0.5
            delta = target_usd - current_usd
            if abs(delta) < DEADBAND_USD:
                log(f"{symbol}: current=${current_usd:,.0f} "
                    f"target=${target_usd:,.0f} delta=${delta:,.0f} (skip)")
                continue
            side = "buy" if delta > 0 else "sell"
            qty = abs(delta) / price
            if side == "sell":
                qty = min(qty, held.get(symbol, 0.0))
            if qty <= 0:
                continue
            result = self.place(symbol, side, qty)
            log(f"  -> {json.dumps(result)[:160]}")

    def run(self, once=False):
        log(f"harbor-crypto-trend starting base={API_BASE} dry={self.dry} "
            f"commit8={self.commit8} coins={','.join(COINS)}")
        while True:
            try:
                self.cycle()
            except Exception as exc:
                log(f"cycle error: {type(exc).__name__}: {exc}")
            if once:
                break
            time.sleep(POLL_SECONDS)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    api_key = os.environ.get("CT_API_KEY")
    if not api_key:
        raise SystemExit("CT_API_KEY is required")
    commit8 = os.environ.get("RACE_COMMIT8", "00000000")
    Bot(api_key, commit8, args.dry_run).run(once=args.once)


if __name__ == "__main__":
    main()
