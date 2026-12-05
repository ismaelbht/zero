import argparse
import asyncio
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request

sys.dont_write_bytecode = True
from dev import conf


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
    src = os.path.abspath("0.c")
    bin_path = os.path.abspath(f"dev/0.{ext}")

    if not os.path.exists(bin_path) or os.path.getmtime(src) > os.path.getmtime(bin_path):
        flag = "-dynamiclib" if sys.platform == "darwin" else "-shared"
        subprocess.run(
            ["gcc", "-O3", "-march=native", "-ffast-math", "-fPIC", flag, "-o", bin_path, src, "-lm"],
            check=True,
        )

    lib = ctypes.CDLL(bin_path)
    lib.eval.argtypes = [ctypes.c_double] * 7 + [ctypes.POINTER(Risk)]
    lib.bench.argtypes = [ctypes.c_int]
    lib.bench.restype = ctypes.c_double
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
    with urllib.request.urlopen(req, timeout=8) as resp:
        return json.loads(resp.read().decode())


def resolve_meta(coin_ids):
    meta = json.load(open(conf.META_CACHE)) if os.path.exists(conf.META_CACHE) else {}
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

    if changed:
        with open(conf.META_CACHE, "w") as f:
            json.dump(meta, f)

    return {cid: meta[cid] for cid in coin_ids}


def fetch_market_state(coin_ids):
    base, onchain = api_bases()
    meta = resolve_meta(coin_ids)
    syms = {m["sym"] for m in meta.values()}

    spot_data = http_get(conf.ENDPOINTS["price"].format(base=base, ids=",".join(coin_ids)))
    derivs = http_get(conf.ENDPOINTS["derivs"].format(base=base))

    perps = {}
    for d in derivs:
        idx = (d.get("index_id") or "").upper()
        if idx not in syms:
            continue
        mkt = (d.get("market") or "").lower()
        is_solana_dex = "drift" in mkt or "jupiter" in mkt
        if is_solana_dex or (idx not in perps and float(d.get("open_interest") or 0) > 0):
            perps[idx] = d

    state = {}
    for cid, info in meta.items():
        sym, mint = info["sym"], info["mint"]
        spot = float(spot_data.get(cid, {}).get("usd", 0.0))
        vol24 = float(spot_data.get(cid, {}).get("usd_24h_vol", 1e8))
        p = perps.get(sym, {})

        try:
            url = (
                conf.ENDPOINTS["pools"].format(onchain=onchain, mint=mint)
                if mint
                else conf.ENDPOINTS["search"].format(onchain=onchain, query=sym)
            )
            pools = http_get(url).get("data", [])
            tvl = sum(float(x.get("attributes", {}).get("reserve_in_usd") or 0.0) for x in pools[:10])
        except Exception:
            tvl = 0.0

        state[cid] = {
            "mkt": f"{sym}-PERP",
            "venue": (p.get("market") or "spot").split()[0][:8],
            "spot": spot,
            "perp": float(p.get("price") or spot),
            "rate": float(p.get("funding_rate") or 0.0) / 100.0,
            "oi": float(p.get("open_interest") or vol24 * 0.05),
            "depth": max(tvl * 0.15, vol24 * 0.004, 500_000.0),
            "tvl": tvl,
        }

    return state


# --- 3. Evaluation, Logging & Terminal UI ---

def fmt_usd(val):
    if val >= 1e9:
        return f"${val / 1e9:.1f}B"
    if val >= 1e6:
        return f"${val / 1e6:.1f}M"
    return f"${val / 1e3:.0f}K"


def render(lib, state, mode, shock, lev, as_json, inplace, log_dir, only_cid=None):
    ns = (lib.bench(100_000) / 100_000) * 1000.0
    ts = int(time.time())
    rows = {}

    for m in state.values():
        r = Risk()
        lib.eval(m["spot"], m["perp"], m["rate"], m["oi"], m["depth"], lev, shock, ctypes.byref(r))
        rows[m["mkt"]] = {
            "venue": m["venue"],
            "spot": round(m["spot"], 2),
            "perp": round(m["perp"], 2),
            "sol_dex_tvl": round(m["tvl"]),
            "basis_bps": round(r.basis, 2),
            "funding_yr": round(r.funding, 2),
            "drop_pct": round(r.drop, 2),
            "liq_m": round(r.liq / 1e6, 2),
            "score": round(r.score, 1),
        }

    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
        targets = [only_cid] if only_cid else state.keys()
        for cid in targets:
            mkt = state[cid]["mkt"]
            coin = mkt.split("-")[0]
            rec = {"ts": ts, "mode": mode, "shock": shock, "lev": lev, **rows[mkt]}
            with open(os.path.join(log_dir, f"{coin}.jsonl"), "a", encoding="utf-8") as f:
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

    hdr = f"{'MKT':<9}  {'VENUE':<8}  {'SPOT':>10}  {'PERP':>10}  {'SOL DEX':>8}  {'BASIS':>9}  {'FUND/YR':>8}  {'CASCADE':>8}  {'RISK':>5}"
    lines = [
        clr,
        f"[zerø] {mode} · {utc} · shock {shock:.1f}% · lev {lev:.1f}x · core {ns:.0f} ns/op{clr}",
        clr,
        f"{dim}{hdr}{rst}{clr}",
        f"{dim}{'─' * len(hdr)}{rst}{clr}",
    ]

    for sym, m in rows.items():
        sc = m["score"]
        col = ("\033[31m" if sc >= 70 else "\033[33m" if sc >= 40 else "\033[32m") if tty else ""
        lines.append(
            f"{sym:<9}  {m['venue']:<8}  {m['spot']:>10,.2f}  {m['perp']:>10,.2f}  "
            f"{fmt_usd(m['sol_dex_tvl']):>8}  {m['basis_bps']:>7.1f}bp  "
            f"{m['funding_yr']:>7.1f}%  {-m['drop_pct']:>7.2f}%  {col}{sc:>5.1f}{rst}{clr}"
        )

    foot = "data: CoinGecko API (spot, derivatives, solana on-chain pools)"
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
        foot += f" · log: {log_dir}/*.jsonl"
    lines += [clr, f"{dim}{foot}{rst}{clr}", clr]

    prefix = "\033[H" if inplace and tty else ""
    suffix = "" if inplace and tty else "\n"
    sys.stdout.write(prefix + "\n".join(lines) + suffix)
    sys.stdout.flush()


# --- 4. Real-Time WebSocket & REST Fallback Loops ---

async def run_ws(lib, coin_ids, shock, lev, as_json, inplace, log_dir):
    import websockets

    state = fetch_market_state(coin_ids)
    render(lib, state, "pro · ws-live", shock, lev, as_json, inplace, log_dir)
    last_rest = time.time()

    url = f"{conf.CG_PRO_WS}?x_cg_pro_api_key={conf.API_KEY}"
    channel = json.dumps({"channel": "CGSimplePrice"})

    async with websockets.connect(url) as ws:
        await ws.send(json.dumps({"command": "subscribe", "identifier": channel}))
        await ws.send(json.dumps({
            "command": "message",
            "identifier": channel,
            "data": json.dumps({"coin_id": coin_ids, "action": "set_tokens"}),
        }))

        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("c") == "C1" and msg.get("i") in state and msg.get("p"):
                cid = msg["i"]
                state[cid]["spot"] = float(msg["p"])
                if time.time() - last_rest >= 30:
                    state = await asyncio.to_thread(fetch_market_state, coin_ids)
                    last_rest = time.time()
                render(lib, state, "pro · ws-live", shock, lev, as_json, inplace, log_dir, only_cid=cid)


def run_rest(lib, coin_ids, shock, lev, as_json, inplace, log_dir, once):
    wait = 5 if conf.API_KEY else 30
    mode = "pro · rest" if conf.API_KEY else "public · rest"

    while True:
        state = fetch_market_state(coin_ids)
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
