# [zerø]

Real-time liquidation cascade & perpetuals risk engine for crypto and Solana tokens, powered by a native C core and **CoinGecko API**.

*A terminal tool on purpose: no dashboard, just the numbers.*

**Demo video:** https://youtu.be/YN0xMzKVDpA

![zerø live](dev/screenshots/pro.gif)

## Architecture

```text
[zerø]
├── 0.c            # Native C risk & liquidation cascade core (compiled on first run)
├── 0.py           # CoinGecko REST & WebSocket, terminal UI & JSONL logger
├── .env.example   # CG_API_KEY template (copy to .env, never committed)
├── dev/
│   └── conf.py    # API key, tracked assets, defaults & endpoints
└── data/
    └── coins/     # Per-asset time-series logs (SOL.jsonl, BTC.jsonl, ...), created on run
```

## Quick Start

Requires `python3` and `gcc` (or `clang`).

```bash
git clone https://github.com/ismaelbht/zero.git
cd zero

# Runs right away on the free public API (REST, no dependencies)
python3 0.py
```

Without a key, the first run is the slowest: the keyless API allows ~10-30 calls a minute, so `[zerø]` waits whenever CoinGecko asks it to and says so. Symbols, mints and volatility are cached, so later runs are quicker.

### Enable Real-Time WebSocket (CoinGecko Analyst / Pro)

1. Install `websockets`:

```bash
pip install websockets
```

2. Add your CoinGecko Pro/Analyst key, either way:

```bash
cp .env.example .env    # then set CG_API_KEY=your_key in .env
```

or paste it into `dev/conf.py`:

```python
API_KEY = "your_coingecko_pro_api_key"
```

Never commit a real key: `.env` is in `.gitignore`.

3. Run `python3 0.py` and `[zerø]` switches to `pro · ws-live` on its own.

### CLI Options

```bash
# Stress-test a 6% spot shock at 12x leverage
python3 0.py --shock 6.0 --lev 12.0

# Track any CoinGecko asset (symbol & Solana mint resolved automatically)
python3 0.py --coins solana,bitcoin,ethereum,jupiter-exchange-solana,bonk

# One snapshot, or one JSON snapshot for bots / pipelines
python3 0.py --once
python3 0.py --json

# Don't write data/coins/*.jsonl
python3 0.py --no-log
```

## Columns

| Column | Meaning |
|---|---|
| `SPOT` | Spot price, live in `ws-live` (prices under $1 with 3 significant digits) |
| `PERP 10m` | Perp price, with how old CoinGecko's derivatives data is |
| `SOL VOL` | 24h volume on Solana DEXes |
| `SOL -2%` | USD it takes to push the price down 2% on Solana DEXes |
| `BASIS` | Perp vs its own index, in bp |
| `FUND/YR` | Funding annualised with the venue's interval |
| `CASCADE` | Total drop after the shock plus the liquidations it triggers |
| `RISK` | 0–100 score |

## How CoinGecko API is Used

CoinGecko API is the only data source of `[zerø]`:

* **Real-Time WebSocket (`wss://stream.coingecko.com/v1`):** Subscribes to `CGSimplePrice` (`C1`) with the Analyst/Pro key and updates spot on every incoming tick (`pro · ws-live`).
* **Derivatives (`/derivatives?coin_ids=…&contract_type=perpetual&order=open_interest_desc`):** Each asset's perpetuals, largest open interest first: index, basis, funding rate, open interest and 24h volume. Refreshed every 30 s.
* **Spot (`/simple/price`):** Spot prices when running without the WebSocket.
* **Volatility (`/coins/{id}/market_chart`):** 30 days of daily closes give each asset's daily volatility, refreshed once a day.
* **Asset Resolution (`/coins/{id}`):** Ticker symbols and Solana mints (`platforms.solana`), with no hardcoded mints.
* **Solana DEX Depth (`/coins/{id}/tickers?depth=true`):** Measured cost to move each Solana pool 2% down, plus its volume.
* **Keyless or Pro:** With `API_KEY` empty, `[zerø]` runs on the free public API (REST, every 30 s), backing off and retrying if CoinGecko rate-limits it. With a key it uses the Pro API and the WebSocket.

## Risk Model

A drop of d% reaches d · lev / 100 of leveraged longs, assumed to be 35% of open interest. Selling Q moves price by the square-root impact law, σ · √(Q / 24h perp volume), with σ each asset's daily volatility over the last 30 days.

The cascade is solved exactly in `0.c` (a quadratic in √d), without loops or a round limit. `RISK` (0–100) = basis (max 25) + funding (max 25) + cascade (max 50).

Each asset uses its live perpetual with the largest open interest. A perp that has not traded in the last hour, or has no volume, is treated as paused and skipped, so a halted venue never feeds frozen numbers into the risk. An asset with no live perpetual shows `no live perpetual`.

`BASIS` is CoinGecko's own basis for that ticker (perp vs its index). Funding is annualised with the venue's interval: 1 h (e.g. Hyperliquid) or 8 h. CoinGecko's derivatives data trails the venues by several minutes, so the header shows its age (`perps 10m old`) and the `PERP` column says how old its price is.

The `core ns/op` in the header is measured once at startup: the median of 9 runs with inputs that change on every call.

## How Solana is Used

* **Solana DEX Depth (`SOL -2%`, `SOL VOL`):** For each asset with a Solana mint (native SOL as wrapped SOL), the USD it takes to push its price down 2% on Solana, measured by CoinGecko pool by pool and summed across every Solana pool where the token is traded, plus its 24h volume there. Stale or anomalous tickers are skipped.

* **Solana Tokens Without a Perp:** JUP, BONK and other Solana tokens still show their Solana depth and volume, so you can size a position before you trade it.

* **Per-Asset Time-Series Logging:** Streams flat `.jsonl` risk records into `data/coins/<COIN>.jsonl` for downstream quantitative backtesting.

## Built During the Hackathon

`[zerø]` was started on 4 Dec 2026, inside the hackathon window, and everything in this repo was built from then on: the C risk core, the CoinGecko REST and WebSocket integration, the Solana DEX depth, keyless and Pro modes, and the terminal UI.

## Screenshots

**Solana tokens:** depth and volume on Solana DEXes, next to each token's perp risk.

![zerø solana](dev/screenshots/solana.png)

**Stress test:** a 10% shock at 20x leverage.

![zerø stress](dev/screenshots/stress.png)

**Keyless:** the same view on the free public API.

![zerø public](dev/screenshots/public.png)

---

*Data provided by [CoinGecko](https://www.coingecko.com).*
