# [zerø]

Real-time liquidation cascade & perpetuals risk engine for Solana, powered by a native C core (~28–45 ns/op) and **CoinGecko API**.

![zerø live](screenshots/live.png)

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
git clone [https://github.com/](https://github.com/)<YOUR_USER>/zero.git
cd -zero-Real-time-Solana-Perpetuals-Risk-Engine-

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

* **Real-Time WebSocket (`wss://stream.coingecko.com/v1`):** Subscribes to `CGSimplePrice` (`C1`) using the Analyst/Pro API key, recalculating liquidation cascades in C on every incoming tick (`pro · ws-live`).
* **Derivatives & Spot REST (`/derivatives`, `/simple/price`):** Fetches live perpetuals mark prices, funding rates, open interest, and 24h volume to compute annualized funding and spot-perp basis.
* **Dynamic Asset Resolution (`/coins/{id}`):** Automatically resolves ticker symbols and Solana token contract addresses (`platforms.solana`) with zero hardcoded mints.
* **Graceful Fallback:** If `API_KEY` is left empty in `dev/conf.py`, `[zerø]` falls back to the public REST API (`public · rest`) out of the box.

## How Solana is Used

* **On-Chain Solana Liquidity (`/onchain/networks/solana/...`):** Queries live Solana DEX pool reserves (`reserve_in_usd`) for each tracked asset via CoinGecko's on-chain Solana endpoints.
* **Cascade Depth Modeling:** Combines live Solana DEX TVL with open interest and leverage inside `0.c` to simulate multi-round liquidation cascades and price impact under configurable spot shocks.
* **Per-Asset Time-Series Logging:** Streams flat `.jsonl` risk records into `data/coins/<COIN>.jsonl` for downstream quantitative backtesting.

---

*Data provided by **CoinGecko API** (Spot, Derivatives & Solana On-Chain Pools).*
