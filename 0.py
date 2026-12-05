import argparse
import asyncio
import ctypes
import json
import math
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
    lib.eval.argtypes = [ctypes.c_double] * 9 + [ctypes.POINTER(Risk)]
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
    """Daily volatility %, from the last 30 daily closes on CoinGecko."""
    base, _ = api_bases()
    px = [p for _, p in http_get(conf.ENDPOINTS["chart"].format(base=base, id=cid)).get("prices", []) if p]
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
        if cid not in meta:
            data = http_get(conf.ENDPOINTS["meta"].format(base=base, id=cid))
            meta[cid] = {
                "sym": (data.get("symbol") or cid[:4]).upper(),
                "mint": (data.get("platforms") or {}).get("solana") or "",
            }
            changed = True
        if cid == "solana" and not meta[cid]["mint"]:
            meta[cid]["mint"] = conf.WSOL
            changed = True
        if time.time() - meta[cid].get("sigma_ts", 0) > 86400:
            meta[cid]["sigma"], meta[cid]["sigma_ts"] = volatility(cid), int(time.time())
            changed = True

    if changed:
        with open(cache, "w") as f:
            json.dump(meta, f)

    return {cid: meta[cid] for cid in coin_ids}


_depth = {}


def solana_depth(cid, mint):
    """Measured Solana DEX depth for a token, from CoinGecko tickers: the USD it takes to move the
    price down 2%, summed over every Solana pool where the token is the base (pools arbitrage to
    one price), plus their 24h volume. Stale or anomalous tickers are skipped. Cached 5 minutes."""
    hit = _depth.get(cid)
    if hit and time.time() - hit[0] < conf.DEPTH_TTL:
        return hit[1]
    base, _ = api_bases()
    down = vol = 0.0
    try:
        pages = conf.DEPTH_PAGES if conf.API_KEY else 1  # keyless API: ~5-15 calls/min, keep it light
        for page in range(1, pages + 1):
            tk = http_get(conf.ENDPOINTS["tickers"].format(
                base=base, id=conf.TICKERS_ID.get(cid, cid), page=page)).get("tickers", [])
            for t in tk:
                if (t.get("base") or "").upper() != mint.upper() or t.get("is_stale") or t.get("is_anomaly"):
                    continue
                down += num(t.get("cost_to_move_down_usd"))
                vol += num((t.get("converted_volume") or {}).get("usd"))
            if len(tk) < 100:
                break
        out = (down, vol) if vol else (None, None)
    except Exception:
        out = hit[1] if hit else (None, None)
    _depth[cid] = (time.time(), out)
    return out


def fetch_market_state(coin_ids):
    base, onchain = api_bases()
    meta = resolve_meta(coin_ids)
    by_sym = {m["sym"]: cid for cid, m in meta.items()}

    spot_data = http_get(conf.ENDPOINTS["price"].format(base=base, ids=",".join(coin_ids)))
    # Only our coins' perpetuals, largest open interest first (the endpoint pages 100 rows by default)
    derivs = http_get(conf.ENDPOINTS["derivs"].format(base=base, ids=",".join(coin_ids)))

    # Per coin: the live perpetual with the largest open interest. A market that has not traded
    # in the last hour, or has no volume, is skipped: a paused venue keeps publishing frozen numbers.
    # The row's `price` is not taken at the same moment as its `index`; CoinGecko's own `basis`
    # field is (index - last) / last in %, so the perp's last price is index / (1 + basis/100).
    now = time.time()
    perps = {}
    for d in derivs:
        idx = d.get("coin_id") if d.get("coin_id") in meta else by_sym.get((d.get("index_id") or "").upper())
        if not idx or d.get("contract_type") != "perpetual" or num(d.get("index")) <= 0 or d.get("basis") is None:
            continue
        if num(d.get("volume_24h")) <= 0 or now - num(d.get("last_traded_at")) > conf.MAX_AGE:
            continue
        rank = num(d.get("open_interest"))
        if idx not in perps or rank > perps[idx][0]:
            perps[idx] = (rank, d)

    state = {}
    for cid, info in meta.items():
        sym, mint = info["sym"], info["mint"]
        p = perps.get(cid, (None, None))[1]

        depth, dexvol = solana_depth(cid, mint) if mint else (None, None)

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
            "depth": depth,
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
                     m["sigma"], lev, shock, ctypes.byref(r))
        else:
            r = None  # no live perpetual on CoinGecko: no risk shown rather than an invented one
        rows[m["mkt"]] = {
            "venue": m["venue"],
            "spot": sig(m["spot"]) if m["spot"] else None,
            "perp": sig(m["perp"]) if m["perp"] is not None else None,
            "sol_dex_vol": round(m["dexvol"]) if m["dexvol"] else None,          # 24h volume on Solana DEXes
            "sol_depth_2pct": round(m["depth"]) if m["depth"] is not None else None,  # USD to move it down 2% there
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

    foot = "Data provided by CoinGecko · coingecko.com (spot, derivatives, Solana DEX tickers)"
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


# --- 5. Entrypoint ---

def main():
    p = argparse.ArgumentParser(prog="0")
    p.add_argument("-c", "--coins", default=",".join(conf.COINS))
    p.add_argument("-s", "--shock", type=float, default=conf.DEFAULT_SHOCK)
    p.add_argument("-l", "--lev", type=float, default=conf.DEFAULT_LEV)
    p.add_argument("-j", "--json", action="store_true")
    p.add_argument("--once", action="store_true")
    p.add_argument("--no-log", action="store_true")
    args = p.parse_args()

    coin_ids = [c.strip() for c in args.coins.split(",") if c.strip()]
    log_dir = None if args.no_log else conf.LOG_DIR
    live = not (args.once or args.json)
    inplace = live and sys.stdout.isatty()
    lib = load_core()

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
