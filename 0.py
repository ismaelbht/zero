import argparse
import asyncio
import ctypes
import json
import math
import random
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from dev import conf


def here(p):
    return os.path.join(HERE, p)


def load_key():
    """Key from dev/conf.py; if empty, from CG_API_KEY in the environment or in a .env file."""
    if conf.API_KEY:
        return
    try:
        with open(here(".env")) as f:
            for line in f:
                k, _, v = line.partition("=")
                if k.strip() == "CG_API_KEY" and v.strip():
                    os.environ.setdefault("CG_API_KEY", v.strip().strip("\"'"))
    except OSError:
        pass
    conf.API_KEY = os.getenv("CG_API_KEY", "")


load_key()


def note(msg):
    """Progress on stderr, so it never mixes with --json output."""
    sys.stderr.write(f"[zerø] {msg}\n")
    sys.stderr.flush()


# --- 1. C Core Loader ---

class Risk(ctypes.Structure):
    _fields_ = [
        ("basis",   ctypes.c_double),
        ("funding", ctypes.c_double),
        ("drop",    ctypes.c_double),
        ("liq",     ctypes.c_double),
        ("score",   ctypes.c_double),
    ]


def load_core():
    ext = "dylib" if sys.platform == "darwin" else "so"
    src = here("0.c")
    bin_path = here(f"dev/0.{ext}")

    if not os.path.exists(bin_path) or os.path.getmtime(src) > os.path.getmtime(bin_path):
        flag = "-dynamiclib" if sys.platform == "darwin" else "-shared"
        subprocess.run(
            ["gcc", "-O3", "-march=native", "-fPIC", flag, "-o", bin_path, src, "-lm"],
            check=True,
        )

    lib = ctypes.CDLL(bin_path)
    lib.eval.argtypes = [ctypes.c_double] * 10 + [ctypes.POINTER(Risk)]
    lib.dex_depth.argtypes = lib.dex_impact.argtypes = [ctypes.c_double, ctypes.c_double]
    lib.dex_depth.restype = lib.dex_impact.restype = ctypes.c_double
    lib.bench.argtypes = [ctypes.c_int]
    lib.bench.restype = ctypes.c_double
    lib.ns = lib.bench(200_000)  # median ns/op, measured once: the core does not change while running
    return lib


# --- 2. CoinGecko REST Client & Dynamic Contract Resolution ---

def api_bases():
    if conf.API_KEY:
        return conf.CG_PRO_REST, f"{conf.CG_PRO_REST}/onchain"
    return conf.CG_PUB_REST, conf.GT_PUB_REST


def http_get(url):
    headers = {"User-Agent": "zero/1.0", "Accept": "application/json"}
    if conf.API_KEY and url.startswith(conf.CG_PRO_REST):
        headers["x-cg-pro-api-key"] = conf.API_KEY
    req = urllib.request.Request(url, headers=headers)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 3:
                raise
            # rate limited: wait as CoinGecko asks (Retry-After), else back off 5, 10, 20 s
            wait = min(int(e.headers.get("Retry-After") or 0) or 5 * 2 ** attempt, 60)
            note(f"CoinGecko rate limit{'' if conf.API_KEY else ' (keyless API)'}: retrying in {wait} s")
            time.sleep(wait)


def volatility(cid):
    """Daily volatility %, from the last 30 daily closes on CoinGecko (same fetch as the history)."""
    px = daily_prices(cid)[-31:]
    r = [math.log(b / a) for a, b in zip(px, px[1:])]
    if len(r) < 10:
        return 0.0
    m = sum(r) / len(r)
    return 100.0 * math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1))


def resolve_meta(coin_ids):
    cache = here(conf.META_CACHE)
    meta = json.load(open(cache)) if os.path.exists(cache) else {}
    base, _ = api_bases()
    changed = False

    for cid in coin_ids:
        if cid not in meta or "stable" not in meta[cid]:
            data = http_get(conf.ENDPOINTS["meta"].format(base=base, id=cid))
            meta[cid] = {
                "sym": (data.get("symbol") or cid[:4]).upper(),
                "mint": (data.get("platforms") or {}).get("solana") or "",
                "stable": "Stablecoins" in (data.get("categories") or []),  # CoinGecko's own category
            }
            changed = True
        if cid == "solana" and not meta[cid]["mint"]:
            meta[cid]["mint"] = conf.WSOL
            changed = True
        if not meta[cid]["stable"] and time.time() - meta[cid].get("sigma_ts", 0) > 86400:
            meta[cid]["sigma"], meta[cid]["sigma_ts"] = volatility(cid), int(time.time())
            changed = True

    if changed:
        with open(cache, "w") as f:
            json.dump(meta, f)

    return {cid: meta[cid] for cid in coin_ids}


_depth = {}


def solana_liquidity(cid, mint):
    """A token's liquidity on Solana DEXes, from CoinGecko's onchain pools (top 20 by 24h volume):
    the token's side of their reserves (half of each pool) and their 24h volume. Pools whose reserve
    barely trades (24h volume under MIN_TURNOVER of reserve) are dropped: inflated "reserves" such as
    MONERO/SOL report billions with almost no trading. Cached DEPTH_TTL seconds."""
    hit = _depth.get(cid)
    if hit and time.time() - hit[0] < conf.DEPTH_TTL:
        return hit[1]
    _, onchain = api_bases()
    try:
        pools = http_get(conf.ENDPOINTS["pools"].format(onchain=onchain, mint=mint)).get("data", [])
        side = vol = 0.0
        for p in pools:
            a = p.get("attributes", {})
            r, v = num(a.get("reserve_in_usd")), num((a.get("volume_usd") or {}).get("h24"))
            if r > 0 and v >= conf.MIN_TURNOVER * r:
                side += r / 2
                vol += v
        out = (side, vol) if side else (None, None)
    except Exception:
        out = hit[1] if hit else (None, None)
    _depth[cid] = (time.time(), out)
    return out


def fetch_market_state(coin_ids, prices=None, mints=None):
    base, onchain = api_bases()
    meta = resolve_meta(coin_ids)
    by_sym = {m["sym"]: cid for cid, m in meta.items()}

    spot_data = ({c: {"usd": p} for c, p in prices.items()} if prices is not None
                 else http_get(conf.ENDPOINTS["price"].format(base=base, ids=",".join(coin_ids))))
    # Only our coins' perpetuals, largest open interest first (the endpoint pages 100 rows by default).
    # A bridged or wrapped token (WETH, cbBTC on Solana) has no perp of its own: it uses its underlying's.
    under = {c: conf.UNDERLYING.get(c, c) for c in coin_ids}
    wanted = set(under.values())
    derivs = http_get(conf.ENDPOINTS["derivs"].format(base=base, ids=",".join(sorted(wanted))))

    # Per coin: the live perpetual with the largest open interest. A market that has not traded
    # in the last hour, or has no volume, is skipped: a paused venue keeps publishing frozen numbers.
    # The row's `price` is not taken at the same moment as its `index`; CoinGecko's own `basis`
    # field is (index - last) / last in %, so the perp's last price is index / (1 + basis/100).
    now = time.time()
    perps = {}
    for d in derivs:
        idx = d.get("coin_id") if d.get("coin_id") in wanted else under.get(by_sym.get((d.get("index_id") or "").upper()))
        if not idx or d.get("contract_type") != "perpetual" or num(d.get("index")) <= 0 or d.get("basis") is None:
            continue
        if num(d.get("volume_24h")) <= 0 or now - num(d.get("last_traded_at")) > conf.MAX_AGE:
            continue
        rank = num(d.get("open_interest"))
        if idx not in perps or rank > perps[idx][0]:
            perps[idx] = (rank, d)

    state = {}
    for cid, info in meta.items():
        sym, mint = info["sym"], (mints or {}).get(cid) or info["mint"]
        p = None if info.get("stable") else perps.get(under[cid], (None, None))[1]

        reserve, dexvol = solana_liquidity(cid, mint) if mint else (None, None)

        mkt = (p or {}).get("market") or ""
        state[cid] = {
            "mkt": f"{sym}-PERP",
            "venue": mkt.split()[0][:8] if p else "—",
            "spot": num(spot_data.get(cid, {}).get("usd")) or None,
            "perp": num(p.get("index")) / (1 + num(p.get("basis")) / 100) if p else None,
            "index": num(p.get("index")) if p else 0.0,
            "rate": num(p.get("funding_rate")) / 100.0 if p else 0.0,
            "hours": 1.0 if any(h in mkt.lower() for h in conf.HOURLY) else 8.0,
            "oi": num(p.get("open_interest")) if p else 0.0,
            "vol": num(p.get("volume_24h")) if p else 0.0,
            "sigma": info.get("sigma", 0.0),
            "stable": info.get("stable", False),
            "reserve": reserve,
            "dexvol": dexvol,
            "age": now - num(p.get("last_traded_at")) if p else None,
        }

    return state


# --- 3. Evaluation, Logging & Terminal UI ---

def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def sig(v, n=6):
    """Round to n significant digits: keeps BONK at 0.00000177 instead of 0.0."""
    return float(f"{v:.{n}g}")


def fmt_price(v):
    """Two decimals from $1 up; below that, three significant digits (0.190, 0.00000177)."""
    if v >= 1:
        return f"{v:,.2f}"
    return f"{v:.{max(2, 2 - math.floor(math.log10(v)))}f}" if v > 0 else "0"


def money(v):
    """Whole dollars for wallet values: $1,482 rather than $1K."""
    return f"${v:,.0f}"


def fmt_usd(val):
    if val is None:
        return "—"
    if val < 1e3:
        return f"${val:.0f}"
    if val >= 1e9:
        return f"${val / 1e9:.1f}B"
    if val >= 1e6:
        return f"${val / 1e6:.1f}M"
    return f"${val / 1e3:.0f}K"


def render(lib, state, mode, shock, lev, as_json, inplace, log_dir, only_cid=None):
    ns = lib.ns
    ts = int(time.time())
    rows = {}

    for m in state.values():
        r = Risk()
        if m["perp"] is not None and m["vol"] > 0 and m["sigma"] > 0:
            lib.eval(m["index"], m["perp"], m["rate"], m["hours"], m["oi"], m["vol"],
                     m["sigma"], lev, shock, conf.LONG_SHARE, ctypes.byref(r))
        else:
            r = None  # no live perpetual on CoinGecko: no risk shown rather than an invented one
        rows[m["mkt"]] = {
            "venue": m["venue"],
            "spot": sig(m["spot"]) if m["spot"] else None,
            "perp": sig(m["perp"]) if m["perp"] is not None else None,
            "sol_dex_vol": round(m["dexvol"]) if m["dexvol"] else None,          # 24h volume on Solana DEXes
            "sol_depth_2pct": round(lib.dex_depth(m["reserve"], 2.0)) if m["reserve"] else None,  # USD to push it 2% down there
            "data_age_s": round(m["age"]) if m["age"] is not None else None,
        }
        if r is None:
            continue
        rows[m["mkt"]].update({
            "basis_bps": round(r.basis, 2),
            "funding_yr": round(r.funding, 2),
            "drop_pct": round(r.drop, 2),
            "liq_m": round(r.liq / 1e6, 2),
            "score": round(r.score, 1),
        })

    if log_dir:
        os.makedirs(here(log_dir), exist_ok=True)
        targets = [only_cid] if only_cid else state.keys()
        for cid in targets:
            mkt = state[cid]["mkt"]
            coin = mkt.split("-")[0]
            rec = {"ts": ts, "mode": mode, "shock": shock, "lev": lev, **rows[mkt]}
            with open(here(os.path.join(log_dir, f"{coin}.jsonl")), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")

    if as_json:
        payload = {
            "ts": ts, "mode": mode, "shock": shock, "lev": lev,
            "ns_op": round(ns, 1), "data": "CoinGecko API", "markets": rows,
        }
        print(json.dumps(payload), flush=True)
        return

    tty = sys.stdout.isatty()
    dim = "\033[2m" if tty else ""
    rst = "\033[0m" if tty else ""
    clr = "\033[K" if inplace and tty else ""
    utc = time.strftime("%H:%M:%S UTC", time.gmtime(ts))
    ages = [m["age"] for m in state.values() if m["age"] is not None]
    lag = f" · perps {max(ages) / 60:.0f}m old" if ages else ""  # CoinGecko's derivatives trail the venues by minutes

    perp_hdr = f"PERP {max(ages) / 60:.0f}m" if ages else "PERP"  # its age, so it is never read as live
    hdr = f"{'MKT':<9}  {'VENUE':<8}  {'SPOT':>10}  {perp_hdr:>10}  {'SOL VOL':>8}  {'SOL -2%':>8}  {'BASIS':>9}  {'FUND/YR':>8}  {'CASCADE':>8}  {'RISK':>5}"
    lines = [
        clr,
        f"[zerø] {mode} · {utc}{lag} · shock {shock:.1f}% · lev {lev:.1f}x · core {ns:.0f} ns/op{clr}",
        clr,
        f"{dim}{hdr}{rst}{clr}",
        f"{dim}{'─' * len(hdr)}{rst}{clr}",
    ]

    for sym, m in rows.items():
        spot = fmt_price(m["spot"]) if m["spot"] else "—"
        left = f"{sym:<9}  {m['venue']:<8}  {spot:>10}  "
        if "score" not in m:
            left = f"{sym.split('-')[0]:<9}" + left[9:]  # no perpetual: just the token
            lines.append(left + f"{'—':>10}  {fmt_usd(m['sol_dex_vol']):>8}  {fmt_usd(m['sol_depth_2pct']):>8}  {dim}no live perpetual on CoinGecko{rst}{clr}")
            continue
        sc = m["score"]
        col = ("\033[31m" if sc >= 70 else "\033[33m" if sc >= 40 else "\033[32m") if tty else ""
        lines.append(
            left + f"{fmt_price(m['perp']):>10}  "
            f"{fmt_usd(m['sol_dex_vol']):>8}  {fmt_usd(m['sol_depth_2pct']):>8}  {m['basis_bps']:>7.1f}bp  "
            f"{m['funding_yr']:>7.1f}%  {-m['drop_pct']:>7.2f}%  {col}{sc:>5.1f}{rst}{clr}"
        )

    foot = "Data provided by CoinGecko · coingecko.com (spot, derivatives, Solana DEX pools)"
    if log_dir:
        foot += f" · log: {log_dir}/*.jsonl"
    lines += [clr, f"{dim}{foot}{rst}{clr}", clr]

    prefix = "\033[H" if inplace and tty else ""
    suffix = "" if inplace and tty else "\n"
    sys.stdout.write(prefix + "\n".join(lines) + suffix)
    sys.stdout.flush()


# --- 4. Real-Time WebSocket & REST Fallback Loops ---

async def run_ws(lib, coin_ids, shock, lev, as_json, inplace, log_dir):
    import websockets

    while True:
        try:
            state = await asyncio.to_thread(fetch_market_state, coin_ids)
            break
        except Exception as e:  # network or rate limit: say so and retry
            sys.stdout.write(("\033[H" if inplace else "") + f"[zerø] CoinGecko unavailable ({e}). Retrying in 30 s.\033[K\n")
            sys.stdout.flush()
            await asyncio.sleep(30)
    render(lib, state, "pro · ws-live", shock, lev, as_json, inplace, log_dir)
    last_rest = time.time()

    url = f"{conf.CG_PRO_WS}?x_cg_pro_api_key={conf.API_KEY}"
    channel = json.dumps({"channel": "CGSimplePrice"})

    while True:  # reconnect after any drop (CoinGecko restarts sockets on deploys)
        try:
            async with websockets.connect(url, open_timeout=10) as ws:
                await ws.send(json.dumps({"command": "subscribe", "identifier": channel}))

                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") == "confirm_subscription":  # tokens only after the channel is confirmed
                        await ws.send(json.dumps({
                            "command": "message",
                            "identifier": channel,
                            "data": json.dumps({"coin_id": coin_ids, "vs_currencies": ["usd"], "action": "set_tokens"}),
                        }))
                        continue
                    tick = msg  # prices arrive at the top level: {"c": "C1", "i": coin_id, "p": price, ...}
                    if isinstance(tick, dict) and tick.get("c") == "C1" and tick.get("i") in state and tick.get("p"):
                        cid = tick["i"]
                        state[cid]["spot"] = float(tick["p"])
                        if time.time() - last_rest >= 30:
                            state = await asyncio.to_thread(fetch_market_state, coin_ids)
                            last_rest = time.time()
                        render(lib, state, "pro · ws-live", shock, lev, as_json, inplace, log_dir, only_cid=cid)
        except (OSError, asyncio.TimeoutError, websockets.ConnectionClosed, websockets.InvalidStatus):
            await asyncio.sleep(2)


def run_rest(lib, coin_ids, shock, lev, as_json, inplace, log_dir, once):
    wait = 5 if conf.API_KEY else 30
    mode = "pro · rest" if conf.API_KEY else "public · rest"
    note("loading CoinGecko data" + ("" if conf.API_KEY else
         " (keyless API, ~10-30 calls/min: the first run is the slowest, later runs use the cache)"))

    while True:
        try:
            state = fetch_market_state(coin_ids)
        except Exception as e:  # network or rate limit: say so, never crash with a traceback
            msg = f"[zerø] CoinGecko unavailable ({e}). " + ("Retrying in 30 s." if not once else "")
            if once:
                sys.exit(msg + ("" if conf.API_KEY else "Keyless API limit hit: wait a minute or set API_KEY in dev/conf.py."))
            sys.stdout.write(("\033[H" if inplace else "") + msg + "\033[K\n")
            sys.stdout.flush()
            time.sleep(30)
            continue
        render(lib, state, mode, shock, lev, as_json, inplace, log_dir)
        if once:
            break
        time.sleep(wait)


# --- 4b. Scenario: what a market break does to your positions, with every variable yours to change ---

def wallet_holdings(address):
    """A Solana wallet's holdings from CoinGecko, merged by coin (native SOL + wSOL = SOL)."""
    base, _ = api_bases()
    d = http_get(conf.ENDPOINTS["wallet"].format(base=base, address=address))["data"]["attributes"]
    rows = {}
    for b in d.get("balances", []):
        cid = b.get("coingecko_coin_id")
        if b.get("token_type") == "native" or cid == "wrapped-solana":
            cid = "solana"
        key = cid or b.get("address")
        r = rows.setdefault(key, {"cid": cid, "sym": (b.get("symbol") or "?").upper()[:8], "value": 0.0,
                                  "mint": conf.WSOL if cid == "solana" else b.get("address")})
        r["value"] += num(b.get("value_usd"))
    return sorted(rows.values(), key=lambda r: -r["value"])[:conf.WALLET_MAX]


def coin_id(key):
    """sol -> solana, jup -> jupiter-exchange-solana, or a CoinGecko ID as typed."""
    key = key.strip().lower()
    return conf.ALIASES.get(key, key)


def parse_positions(spec):
    want = {}
    for part in spec.replace(" ", ",").split(","):
        k, _, usd = part.partition("=")
        if k.strip():
            want[coin_id(k)] = want.get(coin_id(k), 0.0) + num(usd.replace("$", "").replace("_", ""))
    return want


def price_positions(want):
    """USD positions, checked against CoinGecko IDs and given a symbol and a Solana mint."""
    base, _ = api_bases()
    prices = http_get(conf.ENDPOINTS["price"].format(base=base, ids=",".join(want)))
    bad = [c for c in want if not num(prices.get(c, {}).get("usd"))]
    if bad:
        raise ValueError(f"not a CoinGecko coin ID: {', '.join(bad)} (use the 'API ID' on the coin's CoinGecko page)")
    meta = resolve_meta(list(want))
    return [{"cid": c, "sym": meta[c]["sym"][:8], "value": usd, "mint": meta[c]["mint"]} for c, usd in want.items()]


# Volatility regime: the one early warning the data supports (research/kurtosis.py, --backtest)

def crash_rows(px, window=30, horizon=7):
    """Each day: the volatility and kurtosis of the last `window` returns, and the worst drop over the
    next `horizon` days. Signals use data up to the day; outcomes start after it."""
    r = [math.log(b / a) for a, b in zip(px, px[1:])]
    rows = []
    for t in range(window, len(px) - horizon):
        w = r[t - window:t]
        m = sum(w) / window
        s2 = sum((x - m) ** 2 for x in w) / window
        kurt = (sum((x - m) ** 4 for x in w) / window) / (s2 * s2) - 3 if s2 else 0.0
        dd = min(math.log(px[t + j] / px[t]) for j in range(1, horizon + 1))
        rows.append({"v": math.sqrt(s2 * window / (window - 1)), "k": kurt, "dd": min(dd, 0.0)})
    return rows


_px = {}


def daily_prices(cid):
    """Daily closes: the full history with a key, the last year without. One fetch per coin per run."""
    if cid not in _px:
        base, _ = api_bases()
        days = "max" if conf.API_KEY else "365"
        data = http_get(f"{base}/coins/{cid}/market_chart?vs_currency=usd&days={days}&interval=daily")
        _px[cid] = [p for _, p in data.get("prices", []) if p and p > 0]
    return _px[cid]


def vol_regime(cid):
    """Where today's 30-day volatility sits in the coin's own history (quintile 1-5), and how often a
    7-day crash (worst 10% of the history) followed in that quintile. Cached one day."""
    cache = here(conf.VOL_CACHE)
    try:
        with open(cache) as f:
            allv = json.load(f)
    except (OSError, ValueError):
        allv = {}
    hit = allv.get(cid)
    if hit and time.time() - hit["ts"] < 86400 and hit.get("days_mode") == ("max" if conf.API_KEY else "365"):
        return hit
    px = daily_prices(cid)
    rows = crash_rows(px)
    if len(rows) < 200:
        return None
    thr = sorted(x["dd"] for x in rows)[len(rows) // 10]
    vs = sorted(x["v"] for x in rows)
    cuts = [vs[len(vs) * i // 5] for i in (1, 2, 3, 4)]
    quint = lambda v: 1 + sum(v >= c for c in cuts)
    rate = {q: 0.0 for q in range(1, 6)}
    for q in rate:
        g = [x for x in rows if quint(x["v"]) == q]
        rate[q] = sum(x["dd"] <= thr for x in g) / len(g) if g else 0.0
    last = [math.log(b / a) for a, b in zip(px[-31:], px[-30:])]
    m = sum(last) / len(last)
    now_v = math.sqrt(sum((x - m) ** 2 for x in last) / (len(last) - 1))
    q = quint(now_v)
    out = {"ts": time.time(), "days_mode": "max" if conf.API_KEY else "365", "days": len(px), "q": q,
           "rate": rate[q], "crash_pct": 100 * (math.exp(thr) - 1)}
    allv[cid] = out
    with open(cache, "w") as f:
        json.dump(allv, f)
    return out


class Scenario:
    """Positions plus the variables of a market break: a shock per asset (or for all), leverage, the
    share of open interest that is leveraged longs, and how much Solana liquidity drains away."""

    def __init__(self, positions, shock_all, lev):
        self.positions = positions                       # [{"cid", "sym", "value", "mint"}]
        self.shocks = {"all": -abs(shock_all)}           # % moves; negative is a drop
        self.lev, self.longs, self.drain = lev, 100 * conf.LONG_SHARE, 0.0
        self.data, self.vol, self.fetched = {}, {}, 0.0
        self.changed = set()
        self.last = ""                                   # the last edit typed, shown above the table

    def variables(self):
        return {"shocks": dict(self.shocks), "lev": self.lev, "longs_pct": self.longs, "drain_pct": self.drain}

    def load(self):
        listed = [p for p in self.positions if p["cid"]]
        if listed:
            self.data = fetch_market_state([p["cid"] for p in listed], prices={},
                                           mints={p["cid"]: p["mint"] for p in listed})
            for p in listed:
                if not self.data[p["cid"]]["stable"]:
                    try:
                        self.vol[p["cid"]] = vol_regime(p["cid"])
                    except Exception:
                        self.vol[p["cid"]] = None
        self.fetched = time.time()

    def apply(self, text):
        """Edits like: sol=-8 all=-5 lev=20 longs=50 drain=30 jup=$5000 (a $ amount sets a position).
        All or nothing: one bad edit and none of the line is applied."""
        shocks, knobs, new = {}, {}, {}
        for tok in text.replace(",", " ").split():
            k, eq, v = tok.partition("=")
            k = k.lower()
            if not eq or not v:
                raise ValueError(f"'{tok}': write key=value, e.g. sol=-8, lev=20, jup=$5000")
            if v.startswith("$"):
                new[coin_id(k)] = num(v[1:].replace(",", "").replace("_", ""))
            elif k in ("lev", "longs", "drain"):
                x = num(v.rstrip("%x"))
                lo, hi = {"lev": (1, 200), "longs": (0, 100), "drain": (0, 99)}[k]
                if not lo <= x <= hi:
                    raise ValueError(f"{k}={v} is out of range ({lo} to {hi})")
                knobs[k] = x
            else:
                shocks["all" if k in ("all", "shock") else coin_id(k)] = num(v.rstrip("%"))
        add = {c: usd for c, usd in new.items() if usd > 0}
        priced = price_positions(add) if add else []      # raises before anything changes
        self.changed = set(shocks) | set(knobs) | set(new)
        self.last = " ".join(text.replace(",", " ").split())
        self.shocks.update(shocks)
        for k, x in knobs.items():
            setattr(self, k, x)
        if new:
            self.positions = [p for p in self.positions if p["cid"] not in new] + priced
            self.positions.sort(key=lambda p: -p["value"])
            self.load()

    def move_for(self, cid):
        for key in (cid, conf.UNDERLYING.get(cid)):
            if key in self.shocks:
                return self.shocks[key]
        return self.shocks["all"]

    def compute(self, lib):
        rows, ages, total, after_total = [], [], 0.0, 0.0
        for p in self.positions:
            v = p["value"]
            total += v
            m = self.data.get(p["cid"]) if p["cid"] else None
            row = {"token": p["sym"], "coin_id": p["cid"], "value": round(v, 2), "move_pct": None, "cascade_pct": None,
                   "exit_pct": None, "loss_usd": None, "after_usd": None, "source": None, "vol": None}
            if m is None:
                row["source"] = "not on CoinGecko"
                rows.append(row)
                after_total += v
                continue
            vr = self.vol.get(p["cid"])
            row["vol"] = {k: vr[k] for k in ("q", "rate", "crash_pct", "days")} if vr else None
            if m["stable"]:
                row.update(source="stablecoin", move_pct=0.0, cascade_pct=0.0, loss_usd=0.0, after_usd=round(v, 2))
                rows.append(row)
                after_total += v
                continue
            move = self.move_for(p["cid"])
            side = m["reserve"] * (1 - self.drain / 100) if m["reserve"] else None
            exit_ = lib.dex_impact(side, v) if side else None
            if move < 0 and m["perp"] is not None and m["vol"] > 0 and m["sigma"] > 0:
                r = Risk()
                lib.eval(m["index"], m["perp"], m["rate"], m["hours"], m["oi"], m["vol"], m["sigma"],
                         self.lev, -move, self.longs / 100, ctypes.byref(r))
                price = 1 - r.drop / 100
                row.update(cascade_pct=-r.drop, source="cascade")
                ages.append(m["age"])
            else:
                price = 1 + move / 100
                row.update(cascade_pct=move, source="shock only" if move < 0 else "rise: no long cascade")
            after = v * max(price, 0.0) * (1 - (exit_ or 0.0) / 100)
            row.update(move_pct=move, exit_pct=exit_, after_usd=round(after, 2), loss_usd=round(after - v, 2))
            after_total += after
            rows.append(row)
        return rows, {"value_usd": round(total, 2), "after_usd": round(after_total, 2),
                      "loss_usd": round(after_total - total, 2),
                      "loss_pct": round(100 * (after_total - total) / total, 2) if total else 0.0,
                      "perps_age_s": round(max(ages)) if ages else None}

    def render(self, lib, tty, saved=None):
        rows, tot = self.compute(lib)
        dim, bold, rst = ("\033[2m", "\033[1m", "\033[0m") if tty else ("", "", "")
        hi = lambda key, txt: f"{bold}{txt}{rst}" if key in self.changed else txt
        shocks = "  ".join(hi(k, f"{'all' if k == 'all' else self.sym(k)} {v:+g}%") for k, v in self.shocks.items())
        age = f" · perps {tot['perps_age_s'] / 60:.0f}m old" if tot["perps_age_s"] is not None else ""
        cols = (f"{'TOKEN':<8}  {'VALUE':>10}  {'MOVE':>7}  {'CASCADE':>8}  {'EXIT':>6}  {'LOSS':>10}  "
                f"{'AFTER':>10}  {'VOL':>10}")
        out = ["", f"{bold}[zerø]{rst} scenario · {money(tot['value_usd'])} · {len(rows)} positions{age} · core {lib.ns:.0f} ns/op",
               "",
               f"  shock  {shocks}",
               f"  lev {hi('lev', f'{self.lev:g}x')}   longs {hi('longs', f'{self.longs:g}% of OI')} {dim}(assumed){rst}"
               f"   drain {hi('drain', f'{self.drain:g}% of Solana liquidity')}",
               (f"  {dim}changed{rst} {bold}{self.last}{rst}\n" if self.last and self.changed else ""),
               f"{dim}{cols}{rst}", f"{dim}{'─' * len(cols)}{rst}"]
        warn, noperp = [], []
        for r in rows:
            left = f"{r['token']:<8}  {money(r['value']):>10}  "
            if r["source"] in ("not on CoinGecko", "stablecoin"):
                out.append(left + f"{'—':>7}  {'—':>8}  {'—':>6}  {(money(0) if r['loss_usd'] == 0 else '—'):>10}  "
                                  f"{money(r['value']):>10}  {dim}{r['source']:>10}{rst}")
                continue
            vol = r["vol"]
            vtxt = f"Q{vol['q']} {100 * vol['rate']:.0f}%" if vol else "—"
            if vol and vol["q"] == 5:
                warn.append(f"{r['token']}: volatility in its top fifth of {vol['days']} days; "
                            f"{100 * vol['rate']:.0f}% of such weeks saw a 7-day drop past {vol['crash_pct']:.1f}% (base 10%)")
            star = "*" if r["source"] == "shock only" else " "
            if r["source"] == "shock only":
                noperp.append(r["token"])
            ex = f"{r['exit_pct']:.2f}%" if r["exit_pct"] is not None else "—"
            col = "\033[31m" if tty and vol and vol["q"] == 5 else ""
            cas = f"{r['cascade_pct']:+.2f}%"
            out.append(left + f"{r['move_pct']:>+6.1f}%  {cas:>8}{star} {ex:>6}  "
                              f"{'-' + money(-r['loss_usd']) if r['loss_usd'] < 0 else '+' + money(r['loss_usd']):>10}  "
                              f"{money(r['after_usd']):>10}  {col}{vtxt:>10}{rst}")
        loss = tot["loss_usd"]
        out += [f"{dim}{'─' * len(cols)}{rst}",
                f"{'TOTAL':<8}  {money(tot['value_usd']):>10}  {'':>7}  {'':>8}  {'':>6}  "
                f"{bold}{('-' + money(-loss)) if loss < 0 else ('+' + money(loss)):>10}{rst}  {money(tot['after_usd']):>10}  "
                f"{tot['loss_pct']:>+9.1f}%", ""]
        if saved:
            then = saved["result"]["totals"]["loss_usd"]
            out.append(f"  saved {saved['saved_at'][:16]} UTC: {money(then) if then >= 0 else '-' + money(-then)}"
                       f" · now: {money(loss) if loss >= 0 else '-' + money(-loss)} (same variables, today's data)")
        out += [f"  {bold}warning{rst}  {w}" for w in warn]
        pools = [t for t, _ in _depth.values()]
        out += [f"{dim}  data     perps {tot['perps_age_s'] / 60:.0f} min old (CoinGecko lag) · " if tot["perps_age_s"] is not None
                else f"{dim}  data     ",
                ]
        out[-1] += (f"Solana pools {(time.time() - min(pools)) / 60:.0f} min old · " if pools else "") + \
            f"loaded {time.strftime('%H:%M:%S', time.gmtime(self.fetched))} UTC{rst}"
        out.append(f"{dim}  assumed  longs share of OI · square-root impact law · constant-product exit (approximate on "
                   f"concentrated pools){rst}")
        if noperp:
            out.append(f"{dim}  * no live perp, shock only: {', '.join(noperp)}{rst}")
        out.append(f"{dim}  Data provided by CoinGecko · coingecko.com{rst}")
        return "\n".join(out), rows, tot

    def sym(self, cid):
        for p in self.positions:
            if p["cid"] == cid:
                return p["sym"].lower()
        rev = {v: k for k, v in conf.ALIASES.items()}
        return rev.get(cid, cid)

    def save(self, rows, tot, name):
        folder = here(conf.SCENARIO_DIR)
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H-%M-%S", time.gmtime())
        slug = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in (name or "scenario"))[:40]
        path = os.path.join(folder, f"{stamp}_{slug}.json")
        inputs = {c: {k: m.get(k) for k in ("venue", "index", "perp", "rate", "hours", "oi", "vol", "sigma", "reserve",
                                                "stable", "age")} for c, m in self.data.items()}
        with open(path, "w") as f:
            json.dump({"name": name or slug, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
                       "variables": self.variables(),
                       "positions": [{"coin_id": p["cid"], "symbol": p["sym"], "usd": p["value"]} for p in self.positions],
                       "inputs": inputs, "result": {"rows": rows, "totals": tot},
                       "data": "CoinGecko API"}, f, indent=2, default=str)
        return path


def run_scenario(lib, a):
    saved = None
    try:
        if a.scenario:                                     # replay a saved file with today's data
            with open(a.scenario) as f:
                saved = json.load(f)
            positions = price_positions({p["coin_id"]: p["usd"] for p in saved["positions"] if p["coin_id"]})
        elif a.wallet:
            if not conf.API_KEY:
                sys.exit("[zerø] --wallet reads CoinGecko's wallet balances, a Pro/Analyst endpoint: set API_KEY in "
                         "dev/conf.py. Without a key, use --portfolio.")
            note(f"reading wallet {a.wallet[:4]}…{a.wallet[-4:]} from CoinGecko")
            positions = wallet_holdings(a.wallet.strip())
        else:
            positions = price_positions(parse_positions(a.portfolio or conf.DEMO_PORTFOLIO))
    except ValueError as e:
        sys.exit(f"[zerø] {e}")
    if not a.portfolio and not a.wallet and not a.scenario:
        note(f"no positions given: using a sample portfolio ({conf.DEMO_PORTFOLIO}); set yours with --portfolio")
    sc = Scenario(positions, a.shock, a.lev)
    if saved:
        v = saved["variables"]
        sc.shocks, sc.lev, sc.longs, sc.drain = dict(v["shocks"]), v["lev"], v["longs_pct"], v["drain_pct"]
    note("loading CoinGecko data")
    sc.load()
    if a.set:
        try:
            sc.apply(a.set)
        except ValueError as e:
            sys.exit(f"[zerø] {e}")
    tty = sys.stdout.isatty() and sys.stdin.isatty()
    text, rows, tot = sc.render(lib, tty and not a.json, saved)
    if a.json:
        print(json.dumps({"ts": int(time.time()), "variables": sc.variables(), "rows": rows, "totals": tot,
                          "data": "CoinGecko API"}, default=str))
        return
    clear = "\033[2J\033[H" if tty and not a.once else ""
    print(clear + text)
    if a.once or not tty:
        return
    dirty = True
    while True:
        try:
            cmd = input("\nchange › sol=-8 all=-5 lev=20 longs=50 drain=30 jup=$5000 · r refresh · q quit\n› ").strip()
        except EOFError:
            cmd = "q"
        if cmd in ("q", "quit", "exit"):
            break
        try:
            if cmd == "r":
                _depth.clear()
                sc.changed, sc.last = set(), ""
                sc.load()
            elif cmd:
                sc.apply(cmd)
            text, rows, tot = sc.render(lib, True, saved)
            dirty = True
            print(clear + text)  # redraw in place: the table changes, the screen does not scroll
        except ValueError as e:
            print(f"  {e}")
        except Exception as e:  # network trouble while adding a coin or refreshing
            print(f"  CoinGecko unavailable ({e}); nothing changed")
    if dirty:
        try:
            yes = input("\nsave this scenario to data/scenarios/? [y/N] ").strip().lower()
        except EOFError:
            yes = ""
        if yes in ("y", "yes", "s", "si", "sí"):
            name = input("name (Enter for none): ").strip()
            print(f"saved: {os.path.relpath(sc.save(rows, tot, name), HERE)} · replay: python3 0.py --scenario <that file>")


# --- 4c. Verify: zerø checks its own numbers against CoinGecko, live ---

def cascade_iter(oi, vol, sigma, lev, shock, longs=None, rounds=10_000):
    """The cascade by brute force: liquidate, move the price, repeat until it stops moving."""
    k, d, longs = lev / 100, shock, conf.LONG_SHARE if longs is None else longs
    for _ in range(rounds):
        nxt = shock + sigma * math.sqrt(longs * oi * min(d * k, 1.0) / vol)
        if abs(nxt - d) < 1e-12:
            break
        d = nxt
    return min(d, 95.0)


def run_verify(lib, coin_ids, shock, lev):
    ok, bad = "\033[32m✓\033[0m", "\033[31m✗\033[0m"
    if not sys.stdout.isatty():
        ok, bad = "OK", "FAIL"
    base, onchain = api_bases()
    out = ["", "[zerø] verify · every check below runs live against CoinGecko", ""]

    # 1. Perps: the basis, and how old the data is
    derivs = http_get(conf.ENDPOINTS["derivs"].format(base=base, ids=",".join(coin_ids)))
    now, gaps, ages, stale = time.time(), [], [], 0
    for d in derivs:
        if d.get("contract_type") != "perpetual" or num(d.get("index")) <= 0 or d.get("basis") is None:
            continue
        if num(d.get("volume_24h")) <= 0 or now - num(d.get("last_traded_at")) > conf.MAX_AGE:
            stale += 1
            continue
        ages.append(now - num(d.get("last_traded_at")))
        naive = (num(d.get("price")) - num(d.get("index"))) / num(d.get("index")) * 1e4
        gaps.append(abs(naive - (-num(d.get("basis")) * 100)))
    gaps.sort(); ages.sort()
    if gaps:
        out.append(f" {ok} basis: (price - index) / index differs from CoinGecko's own basis by a median "
                   f"{gaps[len(gaps) // 2]:.1f} bp over {len(gaps)} perps; zerø uses the basis field")
        out.append(f" {ok} age: CoinGecko's derivatives trail the venues by a median {ages[len(ages) // 2] / 60:.0f} min; "
                   f"zerø shows it in the header and never calls it real time")
    out.append(f" {ok} paused: {stale} perp rows with no trade for {conf.MAX_AGE // 60} min or no volume, all skipped")

    # 2. Solana liquidity: inflated reserves, and CoinGecko's linear 2% rule
    sol = conf.WSOL
    pools = http_get(conf.ENDPOINTS["pools"].format(onchain=onchain, mint=sol).replace(
        "sort=h24_volume_usd_desc", "sort=h24_volume_usd_liquidity_desc")).get("data", [])
    raw = sum(num(p["attributes"].get("reserve_in_usd")) for p in pools) / 2
    fake = [p["attributes"] for p in pools if num(p["attributes"].get("reserve_in_usd")) > 0 and
            num((p["attributes"].get("volume_usd") or {}).get("h24")) < conf.MIN_TURNOVER * num(p["attributes"].get("reserve_in_usd"))]
    side, _ = solana_liquidity("solana", sol)
    if side:
        out.append(f" {ok} inflated pools: SOL's top pools by liquidity report {fmt_usd(raw)} of SOL-side reserves; "
                   f"{len(fake)} of them barely trade (e.g. {(fake[0].get('name', '?') if fake else '—')}). "
                   f"Filtered by turnover: {fmt_usd(side)}")
    try:
        tk = http_get(conf.ENDPOINTS["tickers"].format(base=base, id="jupiter-exchange-solana")).get("tickers", [])
        jp = http_get(conf.ENDPOINTS["pools"].format(onchain=onchain, mint=conf.JUP_MINT)).get("data", [])
        res = [num(p["attributes"].get("reserve_in_usd")) for p in jp]
        ratios = []
        for t in tk:
            c = num(t.get("cost_to_move_down_usd"))
            if (t.get("base") or "").upper() == conf.JUP_MINT.upper() and c > 0 and res:
                best = min(res, key=lambda r: abs(c / (0.02 * r) - 1) if r else 1e9)
                if best and abs(c / (0.02 * best) - 1) < 0.01:
                    ratios.append(c / best)
        if ratios:
            out.append(f" {ok} depth rule: on {len(ratios)} JUP pools, CoinGecko's cost_to_move_down_usd is "
                       f"{100 * sorted(ratios)[len(ratios) // 2]:.2f}% of the pool's reserve, a linear rule. Constant-product "
                       f"math gives {100 * (1 / math.sqrt(0.98) - 1) / 2:.2f}%: zerø uses that (exact for classic AMMs, approximate for concentrated pools)")
    except Exception as e:
        out.append(f" · depth rule: skipped ({type(e).__name__})")

    # 3. The C core: closed form against brute force, and its speed
    import random
    rnd, worst = random.Random(7), 0.0
    for _ in range(2000):
        oi, vol = 10 ** rnd.uniform(5, 10), 10 ** rnd.uniform(5, 10)
        sig, lv, sh = rnd.uniform(1, 10), rnd.uniform(1, 50), rnd.uniform(0.5, 20)
        r = Risk()
        lib.eval(100.0, 100.0, 0.0, 8.0, oi, vol, sig, lv, sh, conf.LONG_SHARE, ctypes.byref(r))
        worst = max(worst, abs(r.drop - cascade_iter(oi, vol, sig, lv, sh)))
    out.append(f" {ok if worst < 1e-6 else bad} core: the closed-form cascade matches brute-force iteration on 2,000 "
               f"random markets (largest gap {worst:.1e} %), at {lib.ns:.0f} ns per evaluation")
    out += ["", "Data provided by CoinGecko · coingecko.com", ""]
    import textwrap
    wrapped = []
    for line in out:   # keep each check readable: wrap at 100 columns, continuation lines indented
        if line.startswith(" ") and len(line) > 100:
            mark, _, rest = line[1:].partition(" ")      # the mark may carry colour codes
            body = textwrap.wrap(rest, 96)
            wrapped += [f" {mark} {body[0]}"] + [f"   {b}" for b in body[1:]]
        else:
            wrapped.append(line)
    print("\n".join(wrapped))



# --- 4d. Record: a rolling history of CoinGecko snapshots, for backtests later ---

def run_record(coin_ids, every):
    """CoinGecko keeps no history of open interest or funding, so zerø keeps its own: every `every`
    seconds, every live perp of these coins (market, OI, funding, basis, index, volume, last trade),
    spot, and Solana pool liquidity, one JSON line each, gzipped per UTC day in data/history/.
    Days older than HISTORY_DAYS are deleted."""
    import gzip
    folder = here(conf.HISTORY_DIR)
    os.makedirs(folder, exist_ok=True)
    base, _ = api_bases()
    meta = resolve_meta(coin_ids)
    note(f"recording {', '.join(coin_ids)} every {every} s into {conf.HISTORY_DIR}/ (Ctrl+C to stop)")
    while True:
        t0 = time.time()
        try:
            spot = http_get(conf.ENDPOINTS["price"].format(base=base, ids=",".join(coin_ids)))
            derivs = http_get(conf.ENDPOINTS["derivs"].format(base=base, ids=",".join(coin_ids)))
            perps = [{k: d.get(k) for k in ("coin_id", "market", "symbol", "price", "index", "basis", "funding_rate",
                                            "open_interest", "volume_24h", "last_traded_at")}
                     for d in derivs if d.get("contract_type") == "perpetual"]
            dex = {}
            for cid, m in meta.items():
                if m.get("mint"):
                    side, vol = solana_liquidity(cid, m["mint"])
                    dex[cid] = {"side_usd": side, "vol24_usd": vol}
            rec = {"ts": int(t0), "spot": {c: num(spot.get(c, {}).get("usd")) for c in coin_ids}, "perps": perps, "dex": dex}
            day = time.strftime("%Y-%m-%d", time.gmtime(t0))
            with gzip.open(os.path.join(folder, f"{day}.jsonl.gz"), "at") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
            for name in os.listdir(folder):  # rolling window
                if name.endswith(".jsonl.gz") and name[:10] < time.strftime("%Y-%m-%d", time.gmtime(t0 - conf.HISTORY_DAYS * 86400)):
                    os.remove(os.path.join(folder, name))
            note(f"{time.strftime('%H:%M:%S', time.gmtime(t0))} UTC · {len(perps)} perps · saved")
        except Exception as e:
            note(f"skipped a snapshot ({e})")
        time.sleep(max(1.0, every - (time.time() - t0)))



# --- 4e. Backtest: what can be checked against CoinGecko history, and what cannot ---

def run_backtest(coin_ids, shuffles=200):
    """Two checks on CoinGecko's daily history, no look-ahead:
    1. Volatility forecast: does the 30-day volatility zerø uses beat the coin's long-run average at
       predicting the next 7 days' volatility?
    2. Crash warning: are 7-day crashes (worst 10% of the history) more frequent when volatility is in
       its top fifth? Chance band: the same returns shuffled in time.
    The cascade itself cannot be backtested here: CoinGecko keeps no history of liquidations or open
    interest. --record is building that history."""
    days = "full history" if conf.API_KEY else "last 365 days (keyless)"
    head = (f"{'COIN':<10} {'DAYS':>5}  {'σ ERROR':>8} {'NAIVE':>7} {'BETTER':>7}  "
            f"{'CRASH':>7} {'Q1':>6} {'Q5':>6} {'GAP':>6} {'CHANCE BAND':>13}  VERDICT")
    print(f"\n[zerø] backtest · CoinGecko daily prices, {days}\n")
    print(head)
    print("─" * len(head))
    for cid in coin_ids:
        try:
            px = daily_prices(cid)
        except Exception as e:
            print(f"{cid:<10} skipped ({e})")
            continue
        r = [math.log(b / a) for a, b in zip(px, px[1:])]
        sd = lambda x: math.sqrt(sum((y - sum(x) / len(x)) ** 2 for y in x) / (len(x) - 1))
        err = naive = 0.0
        n, s1, s2 = 0, sum(r[:30]), sum(y * y for y in r[:30])
        for t in range(30, len(r) - 7):
            real = sd(r[t:t + 7])
            past = math.sqrt(max(s2 - s1 * s1 / t, 0.0) / (t - 1))    # long-run volatility up to t
            err += abs(sd(r[t - 30:t]) - real)
            naive += abs(past - real)
            n += 1
            s1, s2 = s1 + r[t], s2 + r[t] * r[t]
        rows = crash_rows(px)
        thr = sorted(x["dd"] for x in rows)[len(rows) // 10]

        def q_rates(rs):
            s = sorted(rs, key=lambda x: x["v"])
            q = len(s) // 5
            return [sum(x["dd"] <= thr for x in s[i * q:(i + 1) * q]) / q for i in (0, 4)]

        lo, hi = q_rates(rows)
        rnd, gaps, rets = random.Random(7), [], r[:]
        for _ in range(shuffles):
            rnd.shuffle(rets)
            sim = [px[0]]
            for x in rets:
                sim.append(sim[-1] * math.exp(x))
            srows = crash_rows(sim)
            sthr = sorted(x["dd"] for x in srows)[len(srows) // 10]
            s = sorted(srows, key=lambda x: x["v"])
            q = len(s) // 5
            gaps.append(sum(x["dd"] <= sthr for x in s[4 * q:]) / len(s[4 * q:]) - sum(x["dd"] <= sthr for x in s[:q]) / q)
        gaps.sort()
        band = (gaps[int(len(gaps) * 0.025)], gaps[int(len(gaps) * 0.975)])
        gap = hi - lo
        verdict = "warns" if gap > band[1] else "inverse" if gap < band[0] else "chance"
        print(f"{cid:<10} {len(px):>5}  {100 * err / n:>7.2f}% {100 * naive / n:>6.2f}% {100 * (1 - err / naive):>6.0f}%  "
              f"{100 * (math.exp(thr) - 1):>6.1f}% {100 * lo:>5.1f}% {100 * hi:>5.1f}% {100 * gap:>+6.1f} "
              f"{100 * band[0]:>+6.1f} to {100 * band[1]:>+4.1f}  {verdict}")
    print("\nσ ERROR: mean gap between the 30-day volatility and the next 7 days' (daily %). NAIVE: the same with the"
          "\ncoin's long-run volatility. CRASH: the 7-day drop that marks the worst 10% of the history; Q1, Q5: how"
          "\noften it followed the lowest and highest fifth of volatility.")
    print("\nNot testable with CoinGecko data: the cascade (no history of liquidations or open interest).")
    print("`--record` saves that history from now on. Data provided by CoinGecko.\n")


# --- 5. Entrypoint ---

def main():
    p = argparse.ArgumentParser(prog="0", description="[zerø] liquidation-cascade risk for crypto perps and Solana "
                                "positions, from the CoinGecko API. Data provided by CoinGecko.")
    p.add_argument("-c", "--coins", default=",".join(conf.COINS), help="CoinGecko IDs for the market view")
    p.add_argument("-s", "--shock", type=float, default=conf.DEFAULT_SHOCK, help="initial drop %%, for all assets (default 3)")
    p.add_argument("-l", "--lev", type=float, default=conf.DEFAULT_LEV, help="average leverage x (default 8)")
    p.add_argument("-j", "--json", action="store_true", help="one JSON snapshot")
    p.add_argument("--once", action="store_true", help="one snapshot, then exit")
    p.add_argument("--no-log", action="store_true", help="do not write data/coins/*.jsonl")
    p.add_argument("--scenario", nargs="?", const="", metavar="FILE",
                   help="what a market break does to your positions; FILE replays a saved scenario")
    p.add_argument("-p", "--portfolio", metavar="COIN=USD,…", help="positions, e.g. sol=10000,jup=5000 (opens the scenario)")
    p.add_argument("-w", "--wallet", metavar="ADDRESS", help="a Solana wallet's holdings (opens the scenario; needs a key)")
    p.add_argument("--set", metavar="'k=v …'", help="scenario variables, e.g. 'sol=-8 lev=20 longs=50 drain=30'")
    p.add_argument("--verify", action="store_true", help="check zerø's numbers against CoinGecko, live")
    p.add_argument("--backtest", action="store_true", help="test the volatility inputs on CoinGecko history")
    p.add_argument("--record", nargs="?", const=60, type=int, metavar="SECONDS",
                   help="save CoinGecko snapshots to data/history/ every SECONDS (default 60)")
    args = p.parse_args()

    coin_ids = [c.strip() for c in args.coins.split(",") if c.strip()]
    log_dir = None if args.no_log else conf.LOG_DIR
    live = not (args.once or args.json)
    inplace = live and sys.stdout.isatty()
    lib = load_core()
    if args.verify:
        run_verify(lib, coin_ids, args.shock, args.lev)
        return
    if args.backtest:
        run_backtest(coin_ids)
        return
    if args.record:
        try:
            run_record(coin_ids, max(args.record, 30))  # /derivatives refreshes every 30 s: faster only repeats it
        except KeyboardInterrupt:
            pass
        return
    if args.scenario is not None or args.wallet or args.portfolio:
        try:
            run_scenario(lib, args)
        except KeyboardInterrupt:
            print()
        return

    try:
        if inplace:
            sys.stdout.write("\033[?25l\033[2J\033[H")
            sys.stdout.flush()

        if live and conf.API_KEY:
            try:
                asyncio.run(run_ws(lib, coin_ids, args.shock, args.lev, args.json, inplace, log_dir))
                return
            except ImportError:
                pass  # websockets not installed -> fall back cleanly to REST

        run_rest(lib, coin_ids, args.shock, args.lev, args.json, inplace, log_dir, args.once or args.json)
    except KeyboardInterrupt:
        pass
    finally:
        if inplace:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
