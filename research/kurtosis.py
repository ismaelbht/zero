"""Does fat-tailedness warn before a crash? A test on CoinGecko price history.

Every day t, from the 30 daily returns known at t: excess kurtosis and volatility. Then the worst
point over the next 7 days. An "event" is a 7-day drawdown in the worst 10% of the history.
The question: are events more frequent when kurtosis is high? Volatility is the benchmark.
No look-ahead: the signal uses returns up to t, the outcome starts after t.
Chance band: the same test on the same returns shuffled in time (fat tails kept, any timing
structure destroyed). A signal is real only if its top-minus-bottom quintile gap leaves that band:
"warns" above it, "inverse" below it (high values come before fewer crashes), "chance" inside.

Run from the repo:  python3 research/kurtosis.py   (a key gives the full history; keyless, about a year)
"""
import importlib.util, math, os, random, sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("zero", os.path.join(HERE, "0.py"))
zero = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zero)

W, H = 30, 7


def kurtosis(r):
    n = len(r)
    m = sum(r) / n
    s2 = sum((x - m) ** 2 for x in r) / n
    s4 = sum((x - m) ** 4 for x in r) / n
    return s4 / (s2 * s2) - 3


def stdev(r):
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1))


def quintile_rates(rows, key, thr):
    s = sorted(rows, key=lambda x: x[key])
    q = len(s) // 5
    return [sum(x["dd"] <= thr for x in s[i * q:(i + 1) * q]) / q for i in range(5)]


def rows_from(px):
    r = [math.log(b / a) for a, b in zip(px, px[1:])]
    rows = []
    for t in range(W, len(px) - H):
        win = r[t - W:t]
        dd = min(math.log(px[t + j] / px[t]) for j in range(1, H + 1))
        rows.append({"k": kurtosis(win), "v": stdev(win), "dd": min(dd, 0.0)})
    thr = sorted(x["dd"] for x in rows)[len(rows) // 10]
    return thr, quintile_rates(rows, "k", thr), quintile_rates(rows, "v", thr)


def study(cid, shuffles=200):
    base, _ = zero.api_bases()
    days = "max" if zero.conf.API_KEY else "365"
    data = zero.http_get(f"{base}/coins/{cid}/market_chart?vs_currency=usd&days={days}&interval=daily")
    px = [p for _, p in data["prices"] if p and p > 0]
    thr, kq, vq = rows_from(px)
    rets = [math.log(b / a) for a, b in zip(px, px[1:])]
    rnd, kg, vg = random.Random(7), [], []
    for _ in range(shuffles):
        rnd.shuffle(rets)
        sim = [px[0]]
        for x in rets:
            sim.append(sim[-1] * math.exp(x))
        _, k, v = rows_from(sim)
        kg.append(k[4] - k[0])
        vg.append(v[4] - v[0])
    pct = lambda g: (sorted(g)[int(len(g) * 0.025)], sorted(g)[int(len(g) * 0.975)])
    return len(px), thr, kq, vq, (pct(kg), pct(vg))


def verdict(gap, band):
    if gap > band[1]:
        return "warns"
    if gap < band[0]:
        return "inverse"
    return "chance"


if __name__ == "__main__":
    head = f"{'COIN':<10} {'DAYS':>5} {'CRASH':>7}  {'SIGNAL':<10} " + " ".join(f"{q:>6}" for q in ("Q1", "Q2", "Q3", "Q4", "Q5")) \
        + f"  {'GAP':>6}  {'CHANCE BAND':>13}  VERDICT"
    print("\n7-day crash rate by quintile of the signal, Q1 low → Q5 high (base rate 10%)\n")
    print(head)
    print("─" * len(head))
    for cid in sys.argv[1:] or ["bitcoin", "ethereum", "solana"]:
        n, thr, kq, vq, bands = study(cid)
        for i, (name, q, band) in enumerate((("kurtosis", kq, bands[0]), ("volatility", vq, bands[1]))):
            b = f"{100 * band[0]:+.1f} to {100 * band[1]:+.1f}"
            gap = q[4] - q[0]
            left = f"{cid:<10} {n:>5} {100 * (math.exp(thr) - 1):>6.1f}%" if i == 0 else f"{'':<10} {'':>5} {'':>7}"
            print(f"{left}  {name:<10} " + " ".join(f"{100 * x:>5.1f}%" for x in q)
                  + f"  {100 * gap:>+6.1f}  {b:>13}  {verdict(gap, band)}")
    print("\nCRASH: the 7-day drawdown that marks the worst 10% of the history. GAP: Q5 minus Q1, in points.")
    print("CHANCE BAND: 95% of gaps over 200 shuffles of the same returns in time. Data provided by CoinGecko.\n")
