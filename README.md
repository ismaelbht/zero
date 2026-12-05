# [zerø]

If the market breaks, how much do your positions lose, and can you still get out on Solana? zerø answers with live CoinGecko data and a native C core, and lets you change every assumption behind the answer.

*A terminal tool on purpose: no dashboard, just the numbers.*

**Demo video:** https://youtu.be/YN0xMzKVDpA

![zerø scenario](dev/screenshots/scenario.gif)

## For judges: three minutes

```bash
git clone https://github.com/ismaelbht/zero.git && cd zero
python3 0.py --scenario     # a sample portfolio in a market break; type changes, see the loss move
python3 0.py --verify       # zerø checks its own numbers against CoinGecko, live
python3 test.py             # 12 offline tests of the C core
```

All three run without an API key. In the scenario, try `sol=-10 lev=20`, then `longs=60`, then `drain=50`.

**Why it exists.** Other tools help you exit a position or audit what an exit cost. zerø comes before both: it puts a dollar figure on what a market break does to your positions, from the leverage piled up in each asset's perp market and from the liquidity left on Solana, and shows which part of that figure is data and which part is an assumption.

## The scenario

```bash
python3 0.py --scenario                                # sample portfolio
python3 0.py --portfolio sol=10000,jup=5000,bonk=2000  # your positions (USD)
python3 0.py --wallet <SOLANA_ADDRESS>                 # a real Solana wallet (needs a key)
python3 0.py --scenario data/scenarios/<file>.json     # replay a saved scenario on today's data
```

Every variable can be changed at the prompt, any combination, recomputed at once:

| Type | Changes |
|---|---|
| `sol=-8` · `all=-5` | The price move, per asset or for all (%). A bridged token follows its underlying (`btc=` moves cbBTC) |
| `lev=20` | Average leverage in the perp markets |
| `longs=50` | Share of open interest that is leveraged longs. **An assumption** (default 35%): try others |
| `drain=30` | Share of Solana DEX liquidity that disappears in the break |
| `jup=$5000` · `jup=$0` | Add, change or remove a position |
| `r` · `q` | Reload data · quit |

On quit, zerø asks whether to save the scenario to `data/scenarios/`: the variables, the CoinGecko inputs it used (with their age) and the result. Replaying it shows the saved loss next to today's.

Without the prompt: `--set "sol=-8 lev=20 longs=50 drain=30" --once`, or `--json`.

| Column | Meaning |
|---|---|
| `MOVE` | The price move you set |
| `CASCADE` | The move after the liquidations it sets off in the asset's own perp market (`*`: no live perp, move only) |
| `EXIT` | How far the price falls if you sell the whole position into its Solana pools, after `drain` |
| `LOSS` · `AFTER` | The position's loss and what is left, in USD |
| `VOL` | Volatility quintile in the coin's own history, and how often a 7-day crash followed it there |

Under the table: a **warning** when an asset's volatility is in its top fifth (the one early signal the history supports, see [What we tested](#what-we-tested)), the **age** of every input, and what is **assumed**. Stablecoins are recognised by CoinGecko's "Stablecoins" category; native SOL and wSOL are merged.

## The market view

`python3 0.py` shows perps and Solana liquidity per asset: spot (live over the CoinGecko WebSocket with a key), perp price and its age, Solana DEX volume, USD to push the token 2% down on Solana, basis, funding annualised with the venue's own interval (1 h or 8 h), cascade after the shock, and a 0–100 risk index (a heuristic: basis 25 + funding 25 + cascade 50). `--once`, `--json`, `--coins`, `--shock`, `--lev` as expected.

## Quick Start

Requires `python3` and `gcc` (or `clang`). No other dependencies.

```bash
git clone https://github.com/ismaelbht/zero.git
cd zero
python3 0.py --scenario
```

Without a key, `[zerø]` runs on the free public API. It allows ~10–30 calls a minute, so the first run is the slowest: zerø waits whenever CoinGecko asks it to and says so. Symbols, mints and volatility are cached, so later runs are quicker.

**With a CoinGecko Pro/Analyst key**, paste it into `dev/conf.py`:

```python
API_KEY = "your_coingecko_pro_api_key"
```

Never commit a real key (`.env.example` shows the alternative of a `.env` file, which is git-ignored). For the live WebSocket market view: `pip install websockets`.

## How CoinGecko API is Used

CoinGecko API is the only data source of `[zerø]`. Every endpoint feeds a number on screen or a check of one.

| Endpoint | Used for |
|---|---|
| `/derivatives?coin_ids=…&contract_type=perpetual&order=open_interest_desc` | Each asset's perps: index, basis, funding, open interest, 24h volume |
| `/onchain/networks/solana/tokens/{mint}/pools` | Solana DEX liquidity and volume |
| `/onchain/wallets/{address}/balances` | A Solana wallet's holdings (`--wallet`) |
| `/coins/{id}/market_chart` | 30-day volatility for the cascade; full daily history for the warning and the backtest |
| `/coins/{id}` | Symbols, Solana mints, the Stablecoins category |
| `/simple/price` · WebSocket `CGSimplePrice` | Position prices · live spot |
| `/coins/{id}/tickers` | Checked by `--verify` |

With `API_KEY` empty, zerø uses the free public API and backs off when rate-limited; with a key, the Pro API and the WebSocket.

## How Solana is Used

* **Solana DEX liquidity.** For each token with a Solana mint (native SOL as wrapped SOL): its top 20 Solana pools by 24h volume, from CoinGecko's onchain data. Pools whose reserve barely trades (24h volume under 1% of reserve) are dropped: some report billions in "reserves" with almost no trading.
* **Exit cost on Solana.** `EXIT` and the market view's `SOL -2%` come from those reserves with constant-product math in `0.c`. That is exact for classic constant-product AMMs. For concentrated liquidity (Orca Whirlpools, Raydium CLMM, Meteora DLMM) it is an approximation: usually shallower than the real book near the price, but reserves also count liquidity parked out of range, so it is not guaranteed to be conservative. `drain` lets you stress it.
* **Solana wallets.** `--wallet` reads any Solana address's holdings from CoinGecko and puts every position through the scenario.
* **History.** `--record` keeps a rolling 30-day record of perps and Solana liquidity, which CoinGecko does not keep, to backtest the cascade later.

## Risk Model

A move of −d% reaches d · lev / 100 of leveraged longs, a share `longs` of open interest. Their forced selling moves the price by the square-root impact law, σ · √(Q / 24h perp volume), with σ the asset's 30-day daily volatility. The cascade is solved exactly in `0.c` (a quadratic in √d), with no loops and no round limit; `--verify` and `test.py` check it against brute-force iteration.

Each asset uses its live perp with the largest open interest. A perp that has not traded in the last hour, or has no volume, is treated as paused and skipped: no invented risk.

**What is data and what is assumed.** Data, all from CoinGecko: prices, index, basis, funding, open interest, perp volume, volatility, Solana pool reserves and volume. Assumed: the share of open interest that is leveraged longs (CoinGecko has no long/short split, so it is a variable you set), the square-root law, and constant-product depth on concentrated pools.

**Known limits.** Only downside cascades of longs are modelled: without long/short data, a short squeeze would need an invented short share. Perp data trails the venues by several minutes, shown on screen. The cascade cannot be backtested with CoinGecko data, which has no history of liquidations or open interest; `--record` starts building one.

## What we tested

**`--verify`** finds four traps in CoinGecko's raw data, live, and shows how zerø avoids each:

1. **Basis.** In `/derivatives`, `price` and `index` are not taken at the same moment: (price − index) / index is off from CoinGecko's own `basis` by a median ~12 bp across 250 perps. zerø uses the `basis` field.
2. **Age.** Derivatives data trails the venues by ~8 minutes. zerø shows the age and never calls it real time.
3. **Inflated pools.** SOL's top pools by liquidity report ~$5.8B of SOL-side reserves; ten of them (MONERO/SOL and others) barely trade. Filtered by turnover: ~$16M.
4. **The 2% rule.** On Solana DEX tickers, CoinGecko's `cost_to_move_down_usd` is exactly 2.00% of the pool's reserve, a linear rule. Constant-product math gives 0.51%, four times less. zerø uses constant-product.

**`--backtest`** checks what CoinGecko history can check, and says what it cannot:

| | Days | 30-day σ error | Long-run σ error | 30-day σ better by | Crashes after low σ (Q1) | after high σ (Q5) | Verdict |
|---|---|---|---|---|---|---|---|
| BTC | 4,971 | 1.40% | 1.98% | 29% | 5.8% | 15.0% | warns |
| ETH | 4,139 | 1.87% | 3.39% | 45% | 4.3% | 18.8% | warns |
| SOL | 2,432 | 2.01% | 3.33% | 40% | 4.8% | 17.3% | warns |

The 30-day volatility in the cascade predicts next week's volatility 29–45% better than the coin's long-run average, and high volatility comes before 7-day crashes three to four times as often as low volatility, well outside the chance band (200 shuffles of the same returns). The cascade itself cannot be backtested: CoinGecko keeps no history of liquidations or open interest.

**Does fat-tailedness warn before a crash? No.** `research/kurtosis.py` tests it on CoinGecko's full daily history: every day, the kurtosis and the volatility of the last 30 returns, then the worst drop over the next 7 days. A crash is a 7-day drop in the worst 10% of the history; the chance band comes from the same returns shuffled in time.

| | Kurtosis, Q1 → Q5 | Verdict | Volatility, Q1 → Q5 | Verdict |
|---|---|---|---|---|
| BTC (4,971 days) | 12.0% → 7.9% | chance | 5.8% → 15.0% | warns |
| ETH (4,139 days) | 12.6% → 7.4% | chance | 4.3% → 18.8% | warns |
| SOL (2,432 days) | 9.2% → 14.2% | chance | 4.8% → 17.3% | warns |

Kurtosis spikes after a jump, once the jump is already in the window, so it arrives late. Volatility clusters, so a wild month tends to be followed by another. That is why the scenario warns on volatility and not on kurtosis.

```bash
python3 0.py --backtest            # full history with a key; the last year without one
python3 research/kurtosis.py
python3 test.py                    # cascade vs brute force, funding intervals, DEX math, formatting
```

## Architecture

```text
[zerø]
├── 0.c              # C core: cascade, risk index, Solana DEX math (compiled on first run)
├── 0.py             # CoinGecko REST & WebSocket, scenario, market view, verify, backtest, record
├── test.py          # offline tests
├── research/
│   └── kurtosis.py  # the early-warning study
├── .env.example     # optional key template
└── dev/
    └── conf.py      # API key, defaults, aliases, endpoints
```

## Built During the Hackathon

`[zerø]` was started on 4 Dec 2026, inside the hackathon window, and everything in this repo was built from then on.

## Screenshots

**Verify:** zerø checking its own numbers against CoinGecko.

![zerø verify](dev/screenshots/verify.png)

**Backtest:** what CoinGecko history can and cannot confirm.

![zerø backtest](dev/screenshots/backtest.png)

**Market view:** perps and Solana liquidity, keyless.

![zerø market](dev/screenshots/market.png)

---

*Data provided by [CoinGecko](https://www.coingecko.com).*
