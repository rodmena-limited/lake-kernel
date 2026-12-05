"""Reference models for lake-sketch (HLL with Ertl's improved estimator; pinned KLL) + empirical error."""
import math, random, struct, bisect
import xxhash

SEED = 0x524F444D454E4100
M64 = (1 << 64) - 1


def total_key(x):
    u = struct.unpack("<Q", struct.pack("<d", x))[0]
    return (u ^ M64) if (u >> 63) else (u | (1 << 63))


# ---------------- HLL ----------------
class HLL:
    def __init__(self, p):
        assert 10 <= p <= 16
        self.p, self.m, self.q = p, 1 << p, 64 - p
        self.reg = bytearray(self.m)

    def update_hash(self, h):
        idx = h >> self.q
        w = (h << self.p) & M64
        rho = (64 - w.bit_length() + 1) if w else self.q + 1
        if rho > self.reg[idx]:
            self.reg[idx] = rho

    def update(self, data):
        self.update_hash(xxhash.xxh3_64_intdigest(data, seed=SEED))

    def merge(self, o):
        if o.p != self.p:
            raise ValueError("ERR_SKETCH_PRECISION_MISMATCH")
        self.reg = bytearray(max(a, b) for a, b in zip(self.reg, o.reg))

    def estimate(self):
        m, q = self.m, self.q
        C = [0] * (q + 2)
        for r in self.reg:
            C[r] += 1
        z = m * tau(1.0 - C[q + 1] / m)
        for k in range(q, 0, -1):
            z = 0.5 * (z + C[k])
        z += m * sigma(C[0] / m)
        return (m * m) / (2.0 * math.log(2.0) * z)

    def serialize(self):
        acc = 0
        for i, r in enumerate(self.reg):
            acc |= r << (6 * i)
        return struct.pack("<4sBBH", b"LKHL", 1, self.p, 0) + acc.to_bytes(self.m * 6 // 8, "little")


def sigma(x):
    if x == 1.0:
        return math.inf
    y, z = 1.0, x
    while True:
        x *= x
        zp = z
        z += x * y
        y += y
        if zp == z:
            return z


def tau(x):
    if x == 0.0 or x == 1.0:
        return 0.0
    y, z = 1.0, 1.0 - x
    while True:
        x = math.sqrt(x)
        zp = z
        y *= 0.5
        z -= (1.0 - x) ** 2 * y
        if zp == z:
            return z / 3.0


# ---------------- KLL ----------------
def cap_at_depth(k, depth):
    if depth > 20:
        return 8
    return max(8, ((k << (depth + 1)) // (3 ** depth) + 1) >> 1)


class KLL:
    def __init__(self, k=200, seed=1):
        assert 64 <= k <= 512
        self.k = k
        self.rng = seed & M64 or 0x9E3779B97F4A7C15
        self.levels = [[]]
        self.n = self.nan = 0
        self.mn = self.mx = None
        self.compactions = 0

    def _bit(self):
        s = self.rng
        s ^= (s << 13) & M64
        s ^= s >> 7
        s ^= (s << 17) & M64
        self.rng = s
        return s >> 63

    def _items(self):
        return sum(len(l) for l in self.levels)

    def _capacity(self):
        H = len(self.levels)
        return sum(cap_at_depth(self.k, H - 1 - h) for h in range(H))

    def _compress_one(self):
        H = len(self.levels)
        h = next(i for i in range(H) if len(self.levels[i]) >= cap_at_depth(self.k, H - 1 - i))
        if h == H - 1:
            self.levels.append([])
        items = self.levels[h]
        if h == 0:
            items.sort(key=total_key)
        keep, rest = (items[:1], items[1:]) if len(items) & 1 else ([], items)
        promoted = rest[self._bit()::2]
        self.levels[h] = keep
        up = self.levels[h + 1]
        self.levels[h + 1] = sorted(up + promoted, key=total_key)  # == merge of two sorted runs
        self.compactions += 1

    def _insert(self, x):
        if self._items() >= self._capacity():
            self._compress_one()
        self.levels[0].append(x)

    def update(self, x):
        if x != x:
            self.nan += 1
            return
        self.n += 1
        if self.mn is None or total_key(x) < total_key(self.mn):
            self.mn = x
        if self.mx is None or total_key(x) > total_key(self.mx):
            self.mx = x
        self._insert(x)

    def merge(self, o):
        if o.k != self.k:
            raise ValueError("ERR_SKETCH_K_MISMATCH")
        for x in o.levels[0]:
            self._insert(x)
        for h in range(1, len(o.levels)):
            while len(self.levels) <= h:
                self.levels.append([])
            self.levels[h] = sorted(self.levels[h] + o.levels[h], key=total_key)
        self.n += o.n
        self.nan += o.nan
        for v in (o.mn, o.mx):
            if v is not None:
                if self.mn is None or total_key(v) < total_key(self.mn):
                    self.mn = v
                if self.mx is None or total_key(v) > total_key(self.mx):
                    self.mx = v
        while self._items() > self._capacity():
            self._compress_one()

    def check(self):
        assert sum(len(l) << h for h, l in enumerate(self.levels)) == self.n
        assert self._items() <= self._capacity()
        for l in self.levels[1:]:
            assert all(total_key(a) <= total_key(b) for a, b in zip(l, l[1:]))

    def rank(self, x):
        """Inclusive normalised rank: weight of retained items <= x (totalOrder) / n."""
        kx = total_key(x)
        w = sum(sum(1 for v in l if total_key(v) <= kx) << h for h, l in enumerate(self.levels))
        return w / self.n

    def quantile(self, q):
        if self.n == 0:
            raise ValueError("ERR_SKETCH_EMPTY")
        if q <= 0.0:
            return self.mn
        if q >= 1.0:
            return self.mx
        view = sorted(((total_key(v), v, 1 << h) for h, l in enumerate(self.levels) for v in l))
        target, acc = max(1, math.ceil(q * self.n)), 0
        for _, v, w in view:
            acc += w
            if acc >= target:
                return v
        return self.mx

    def serialize(self):
        H = len(self.levels)
        out = struct.pack("<4sBBHQQQ", b"LKKL", 1, H, self.k, self.n, self.nan, self.rng)
        out += struct.pack("<dd", self.mn or 0.0, self.mx or 0.0) if self.n else bytes(16)
        out += struct.pack(f"<{H}I", *(len(l) for l in self.levels))
        for l in self.levels:
            out += struct.pack(f"<{len(l)}d", *l)
        return out


def kll_bound(k):
    return 2.296 / k ** 0.9723


def kll_trial(k, n, seed, parts=1, order=None):
    rng = random.Random(seed)
    data = [rng.random() for _ in range(n)]
    if rng.random() < 0.5:
        data.sort()  # adversarial-ish: sorted streams
    if parts == 1:
        s = KLL(k, seed)
        for x in data:
            s.update(x)
    else:
        chunk = n // parts
        sk = []
        for i in range(parts):
            t = KLL(k, seed * 1000 + i + 1)
            for x in data[i * chunk:(i + 1) * chunk if i < parts - 1 else n]:
                t.update(x)
            sk.append(t)
        idx = list(range(parts))
        if order == "shuffle":
            rng.shuffle(idx)
        elif order == "reverse":
            idx.reverse()
        s = sk[idx[0]]
        for i in idx[1:]:
            s.merge(sk[i])
    s.check()
    srt = sorted(data)
    worst = 0.0
    for j in range(1, 200):
        x = srt[min(n - 1, j * n // 200)]
        true = bisect.bisect_right(srt, x) / n
        worst = max(worst, abs(s.rank(x) - true))
    return worst, s


if __name__ == "__main__":
    # ---- HLL ----
    print("alpha_inf:", 1 / (2 * math.log(2)))
    for p in (10, 14):
        m = 1 << p
        rse = 1.04 / math.sqrt(m)
        for true in (100, 5000, 200000):
            errs = []
            rng = random.Random(p * 1000 + true)
            for t in range(120):
                h = HLL(p)
                for _ in range(true):
                    h.update_hash(rng.getrandbits(64))
                errs.append(h.estimate() / true - 1)
            rmse = math.sqrt(sum(e * e for e in errs) / len(errs))
            over1 = sum(abs(e) > rse for e in errs) / len(errs)
            over3 = sum(abs(e) > 3 * rse for e in errs) / len(errs)
            print(f"HLL p={p} n={true}: rmse={rmse:.4f} vs 1.04/sqrt(m)={rse:.4f}; >1sigma in {over1:.0%}, >3sigma in {over3:.0%} of trials")
    a, b, c = HLL(12), HLL(12), HLL(12)
    for i in range(30000):
        (a, b, c)[i % 3].update(struct.pack("<q", i))
    x = HLL(12); x.merge(a); x.merge(b); x.merge(c)
    y = HLL(12); y.merge(c); y.merge(a); y.merge(b)
    assert x.serialize() == y.serialize()
    print("HLL merge is bit-exact order-independent; est", round(x.estimate()), "true 30000; serialized", len(x.serialize()), "bytes")
    e = HLL(10)
    print("HLL empty estimate:", e.estimate(), " one item:", (e.update(b"a"), e.estimate())[1])
    print("HLL p=10 after update(b'a') nonzero register:", [(i, r) for i, r in enumerate(e.reg) if r])

    # ---- KLL ----
    for k in (64, 200, 512):
        b = kll_bound(k)
        res = [kll_trial(k, 200_000, s)[0] for s in range(1, 41)]
        res_m = [kll_trial(k, 200_000, s, parts=8, order=o)[0] for s in range(1, 21) for o in ("fwd", "reverse", "shuffle")]
        print(f"KLL k={k}: bound={b:.4%} draft '1.33/k'={1.33 / k:.4%} | single: max={max(res):.4%} | "
              f"merged x8: max={max(res_m):.4%}, exceed bound: {sum(r > b for r in res + res_m)}/{len(res + res_m)}")
    w, s = kll_trial(200, 200_000, 5)
    print("KLL k=200 n=200000: levels", [len(l) for l in s.levels], "retained", s._items(), "serialized", len(s.serialize()), "bytes")
    print("caps k=200 by depth:", [cap_at_depth(200, d) for d in range(12)])
    s0 = KLL(200, 0)
    print("seed 0 substituted state:", hex(s0.rng))
