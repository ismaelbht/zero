"""zerø tests: the C core and the formatting. Offline, no API key, standard library only.
Run: python3 test.py"""
import ctypes, importlib.util, math, os, random, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("zero", os.path.join(HERE, "0.py"))
zero = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zero)
lib = zero.load_core()


def risk(index, perp, rate, hours, oi, vol, sigma, lev, shock, longs=0.35):
    r = zero.Risk()
    lib.eval(index, perp, rate, hours, oi, vol, sigma, lev, shock, longs, ctypes.byref(r))
    return r


class Core(unittest.TestCase):
    def test_cascade_matches_brute_force(self):
        rnd = random.Random(1)
        for _ in range(5000):
            oi, vol = 10 ** rnd.uniform(4, 11), 10 ** rnd.uniform(4, 11)
            sig, lev, shock = rnd.uniform(0.5, 15), rnd.uniform(1, 100), rnd.uniform(0.1, 30)
            longs = rnd.uniform(0.05, 0.9)
            r = risk(100, 100, 0, 8, oi, vol, sig, lev, shock, longs)
            self.assertAlmostEqual(r.drop, zero.cascade_iter(oi, vol, sig, lev, shock, longs), places=6)

    def test_cascade_is_at_least_the_shock(self):
        r = risk(100, 100, 0, 8, 1e9, 1e10, 3, 10, 3)
        self.assertGreaterEqual(r.drop, 3)

    def test_more_longs_deeper_cascade(self):
        shallow = risk(100, 100, 0, 8, 1e9, 2e9, 3, 10, 3, 0.2).drop
        deep = risk(100, 100, 0, 8, 1e9, 2e9, 3, 10, 3, 0.6).drop
        self.assertGreater(deep, shallow)

    def test_no_open_interest_no_cascade(self):
        self.assertAlmostEqual(risk(100, 100, 0, 8, 0, 1e9, 3, 10, 3).drop, 3)

    def test_basis_in_bp(self):
        self.assertAlmostEqual(risk(100, 100.5, 0, 8, 1e9, 1e10, 3, 8, 3).basis, 50)

    def test_funding_uses_the_venue_interval(self):
        # 0.01% per 8 h = 10.95%/yr; the same 0.01% paid every hour = 87.6%/yr
        self.assertAlmostEqual(risk(100, 100, 0.0001, 8, 1e9, 1e10, 3, 8, 3).funding, 10.95, places=6)
        self.assertAlmostEqual(risk(100, 100, 0.0001, 1, 1e9, 1e10, 3, 8, 3).funding, 87.6, places=6)

    def test_bad_inputs_give_zeros(self):
        self.assertEqual(risk(0, 100, 0, 8, 1e9, 1e10, 3, 8, 3).score, 0)
        self.assertEqual(risk(100, 100, 0, 8, 1e9, 0, 3, 8, 3).score, 0)

    def test_score_bounded(self):
        r = risk(100, 150, 0.01, 1, 1e12, 1e6, 20, 100, 30)
        self.assertLessEqual(r.score, 100)
        self.assertLessEqual(r.drop, 95)


class Dex(unittest.TestCase):
    def test_depth_and_impact_are_inverse(self):
        for side in (1e3, 1e6, 3e9):
            for pct in (0.5, 2, 10):
                self.assertAlmostEqual(lib.dex_impact(side, lib.dex_depth(side, pct)), pct, places=9)

    def test_constant_product(self):
        # selling as much as the pool holds on that side halves the amount it pays: price falls 75%
        self.assertAlmostEqual(lib.dex_impact(1e6, 1e6), 75)

    def test_small_trade_is_linear(self):
        self.assertAlmostEqual(lib.dex_impact(1e9, 1e3) / lib.dex_impact(1e9, 2e3), 0.5, places=5)


class Format(unittest.TestCase):
    def test_small_prices_keep_their_digits(self):
        self.assertEqual(zero.fmt_price(0.00000177), "0.00000177")
        self.assertEqual(zero.fmt_price(0.190113), "0.190")
        self.assertEqual(zero.fmt_price(45150.44), "45,150.44")
        self.assertEqual(zero.sig(0.00000177), 1.77e-06)


if __name__ == "__main__":
    unittest.main(verbosity=1)
