
# [zerø]

Real-time liquidation cascade & perpetuals risk engine for Solana, powered by a native C core (~15 ns/op) and **CoinGecko API**.

![zerø live](dev/screenshots/live.png)

## Architecture

```text
[zerø]
├── 0.c            # Native C risk & liquidation cascade core (hot-compiled on first run)
├── 0.py           # Real-time WebSocket stream, REST fallback, terminal UI & JSONL logger
├── dev/
│   └── conf.py    # Centralized config, API key, endpoints & tracked assets
└── data/
    └── coins/     # Auto-generated flat per-asset time-series logs (SOL.jsonl, BTC.jsonl, ...)

```

## Quick Start

Requires `python3` and `gcc` (or `clang`).

```bash
git clone [https://github.com/ismaelbht/zero.git](https://github.com/ismaelbht/zero.git)
cd zero

# Run immediately on the free public API (REST fallback, zero dependencies)
python3 0.py

```

### Enable Real-Time WebSocket (CoinGecko Analyst / Pro)

1. Install `websockets`:
```bash
pip install websockets

```


2. Paste your CoinGecko Pro/Analyst key into `dev/conf.py`:
```python
API_KEY = "your_coingecko_pro_api_key"

```


3. Run `python3 0.py` — `[zerø]` automatically switches to `pro · ws-live`.

### CLI Options

```bash
# Stress-test a 6% spot shock at 12x leverage
python3 0.py --shock 6.0 --lev 12.0

# Track any CoinGecko asset dynamically (symbol & Solana mint resolved automatically)
python3 0.py --coins solana,bitcoin,ethereum,jupiter-exchange-solana

# Single JSON snapshot for bots / pipelines
python3 0.py --json --once

```

## How CoinGecko API is Used

CoinGecko API is the sole data backbone of `[zerø]`:

* **Real-Time WebSocket (`wss://stream.coingecko.com/v1`):** Subscribes to `CGSimplePrice` (`C1`) using the Analyst/Pro API key and updates spot on every incoming tick (`pro · ws-live`). Risk is re-evaluated in C on each tick; its perp inputs refresh every 30 s, when CoinGecko refreshes `/derivatives`.

* **Derivatives & Spot REST (`/derivatives`, `/simple/price`):** For each asset, one perpetual (a Solana venue such as Drift when it lists the asset, otherwise the largest open interest). Its price, index, funding rate, open interest and 24h volume all come from that one row, so the basis compares two numbers taken at the same instant, and funding is annualized with the venue's own interval (1 h or 8 h).

* **Volatility (`/coins/{id}/market_chart`):** 30 days of daily closes give each asset's daily volatility, refreshed once a day.

* **Dynamic Asset Resolution (`/coins/{id}`):** Automatically resolves ticker symbols and Solana token contract addresses (`platforms.solana`) with zero hardcoded mints.

* **Graceful Fallback:** If `API_KEY` is left empty in `dev/conf.py`, `[zerø]` falls back to the public REST API (`public · rest`) out of the box.

## Risk Model

A drop of d% reaches d · lev / 100 of leveraged longs, assumed to be 35% of open interest. Selling Q moves price by the square-root impact law, σ · √(Q / 24h perp volume). The cascade is solved exactly in `0.c` (a quadratic in √d): no loops, no round limit. `RISK` (0–100) = basis (max 25) + funding (max 25) + cascade (max 50). An asset with no perpetual on CoinGecko shows `no perpetual` instead of a risk score.

The `core ns/op` in the header is measured once at startup: the median of 9 runs with inputs that change on every call, compiled without `-ffast-math`.

## How Solana is Used

* **On-Chain Solana Liquidity (`/onchain/networks/solana/tokens/{mint}/pools`):** For each asset with a Solana mint (native SOL as wrapped SOL), its share of the reserves of its top 10 Solana DEX pools (`SOL DEX` column). Assets without a Solana mint show `—`.

* **Solana Perp Venues:** When Drift or Jupiter list an asset on CoinGecko, `[zerø]` evaluates the risk on that Solana venue first.

* **Per-Asset Time-Series Logging:** Streams flat `.jsonl` risk records into `data/coins/<COIN>.jsonl` for downstream quantitative backtesting.

---

*Data provided by **CoinGecko API** (Spot, Derivatives & Solana On-Chain Pools).*
