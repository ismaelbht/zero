#include <math.h>
#include <time.h>

typedef struct {
    double basis;
    double funding;
    double drop;
    double liq;
    double score;
} Risk;

static inline double cascade(double oi, double inv_d, double k, double shock, double *outliq) {
    double drop = shock;
    double liq = 0.0;
    double rem = oi;

    for (int i = 0; i < 5; i++) {
        double hit = rem * fmin(drop * k, 1.0) * 0.35;
        if (hit < 1000.0) break;
        liq += hit;
        rem -= hit;

        double r1 = sqrt(hit * inv_d);
        double r2 = sqrt(r1);
        double r3 = sqrt(r2);
        drop = fmin(drop + 2.0 * r1 * r2 * r3, 95.0);
        if (drop >= 95.0) break;
    }

    *outliq = liq;
    return drop;
}

__attribute__((noinline))
void eval(double spot, double perp, double rate, double oi, double depth, double lev, double shock, Risk *out) {
    if (spot <= 0.0 || depth <= 0.0) {
        *out = (Risk){0};
        return;
    }

    double basis   = ((perp - spot) / spot) * 10000.0;
    double funding = rate * 876000.0;
    double liq     = 0.0;
    double drop    = cascade(oi, 1.0 / depth, lev * 0.01, shock, &liq);

    double s1 = fmin(fabs(basis) * 0.5, 25.0);
    double s2 = fmin(fabs(funding) * 0.25, 25.0);
    double s3 = fmin(drop * 2.5, 50.0);

    *out = (Risk){basis, funding, drop, liq, fmin(s1 + s2 + s3, 100.0)};
}

double bench(int n) {
    struct timespec a, b;
    Risk r;
    double sink = 0.0, best = 1e18;

    for (int i = 0; i < 10000; i++) {
        eval(180.0 + (i & 255) * 0.01, 180.45, 0.00012, 85e6, 4.2e6, 8.5, 3.0, &r);
        sink += r.score;
    }

    for (int run = 0; run < 5; run++) {
        clock_gettime(CLOCK_MONOTONIC, &a);
        for (int i = 0; i < n; i++) {
            double d = (i & 255) * 0.01;
            eval(180.0 + d, 180.45, 0.00012, 85e6 + d * 1e5, 4.2e6 + d * 1e4, 8.5, 3.0 + (i & 7) * 0.1, &r);
            sink += r.score + r.liq * 1e-9;
        }
        clock_gettime(CLOCK_MONOTONIC, &b);
        double us = (b.tv_sec - a.tv_sec) * 1e6 + (b.tv_nsec - a.tv_nsec) / 1e3;
        if (us < best) best = us;
    }

    volatile double keep = sink;
    (void)keep;
    return best;
}
