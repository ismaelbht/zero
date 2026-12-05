#include <math.h>
#include <stdlib.h>
#include <time.h>

typedef struct {
    double basis;
    double funding;
    double drop;
    double liq;
    double score;
} Risk;

/* Liquidation cascade, solved exactly.
 * A drop of d% reaches a fraction d*k of leveraged longs (k = lev/100), assumed 35% of open interest.
 * Selling Q moves price by the square-root impact law: sigma% * sqrt(Q / vol).
 * Fixed point d = shock + a*sqrt(d), a = sigma*sqrt(0.35*oi*k/vol). With u = sqrt(d):
 * u^2 - a*u - shock = 0  ->  u = (a + sqrt(a^2 + 4*shock)) / 2.  If d*k >= 1 every long is hit. */
static inline double cascade(double oi, double vol, double sigma, double k, double shock, double *outliq) {
    double a = sigma * sqrt(0.35 * oi * k / vol);
    double u = 0.5 * (a + sqrt(a * a + 4.0 * shock));
    double drop = u * u;
    if (drop * k >= 1.0) drop = shock + sigma * sqrt(0.35 * oi / vol);
    *outliq = 0.35 * oi * fmin(drop * k, 1.0);
    return fmin(drop, 95.0);
}

/* index, perp: same ticker, same instant · rate: funding per interval (fraction) · hours: interval
 * oi, vol: USD (perp open interest, perp 24 h volume) · sigma: daily volatility % · lev: x · shock: % */
__attribute__((noinline))
void eval(double index, double perp, double rate, double hours, double oi, double vol,
          double sigma, double lev, double shock, Risk *out) {
    if (index <= 0.0 || vol <= 0.0 || hours <= 0.0 || sigma <= 0.0) {
        *out = (Risk){0};
        return;
    }

    double basis   = ((perp - index) / index) * 10000.0;
    double funding = rate * 100.0 * (8760.0 / hours);
    double liq     = 0.0;
    double drop    = cascade(oi, vol, sigma, lev * 0.01, shock, &liq);

    double s1 = fmin(fabs(basis) * 0.5, 25.0);
    double s2 = fmin(fabs(funding) * 0.25, 25.0);
    double s3 = fmin(drop * 2.5, 50.0);

    *out = (Risk){basis, funding, drop, liq, fmin(s1 + s2 + s3, 100.0)};
}

static int cmp(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

/* Median ns per eval over 9 runs. Every input changes on every call, so nothing is folded away. */
double bench(int n) {
    Risk r;
    volatile double sink = 0.0;
    double t[9];

    for (int run = 0; run < 9; run++) {
        struct timespec a, b;
        clock_gettime(CLOCK_MONOTONIC, &a);
        for (int i = 0; i < n; i++) {
            double d = (i & 1023) * 1e-3;
            eval(180.0, 180.0 + d, 1e-4 + d * 1e-5, (i & 1) ? 1.0 : 8.0, 8.5e8 + d * 1e7,
                 1.5e9 + d * 1e7, 4.5 + d, 8.0 + (i & 7), 3.0 + (i & 7) * 0.1, &r);
            sink += r.score;
        }
        clock_gettime(CLOCK_MONOTONIC, &b);
        t[run] = ((b.tv_sec - a.tv_sec) * 1e9 + (b.tv_nsec - a.tv_nsec)) / n;
    }

    (void)sink;
    qsort(t, 9, sizeof *t, cmp);
    return t[4];
}
