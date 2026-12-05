import struct, math, random, xxhash
from zonemap_ref import build, K, INT64, FLOAT64, BYTES16
from sketch_ref import HLL, KLL, cap_at_depth

def entry_bytes(field_id, e):
    flags = (e["HAS_NULLS"] << 0) | (e["ALL_NULLS"] << 1) | (e["HAS_NAN"] << 2) | (e["ALL_NAN"] << 3) | (e["MIN_TRUNC"] << 4) | (e["MAX_TRUNC"] << 5)
    def slot(v):
        if v is None: return bytes(16)
        if e["ptype"] == BYTES16: return v
        if e["ptype"] == FLOAT64: return struct.pack("<d", v) + bytes(8)
        return struct.pack("<q", v) + bytes(8)
    b = struct.pack("<IBBHII", field_id, e["ptype"], flags, 0, e["row_count"], e["null_count"]) + slot(e["min"]) + slot(e["max"])
    assert len(b) == 48
    return b

print("ZM int64 field 7 [5,-3,null,9]:", entry_bytes(7, build(INT64, [5, -3, None, 9])).hex())
print("ZM float64 field 2 [0.0,-0.0,nan,1.5]:", entry_bytes(2, build(FLOAT64, [0.0, -0.0, math.nan, 1.5])).hex())
print("ZM bytes field 3 [b'apple', b'zebra-crossing-stripes']:", entry_bytes(3, build(BYTES16, [b"apple", b"zebra-crossing-stripes"])).hex())
print("ZM all-null field 4 x3:", entry_bytes(4, build(INT64, [None, None, None])).hex())

h = HLL(10); h.update(b"a")
s = h.serialize()
print("HLL p=10 {b'a'}: len", len(s), "xxh3_64 of bytes", hex(xxhash.xxh3_64_intdigest(s)), "estimate", repr(h.estimate()))
h = HLL(12)
for i in range(1000): h.update(struct.pack("<q", i))
s = h.serialize()
print("HLL p=12 int64 0..999: len", len(s), "xxh3_64", hex(xxhash.xxh3_64_intdigest(s)), "estimate", repr(h.estimate()))

k = KLL(200, 1)
for i in range(1000): k.update(float(i))
s = k.serialize()
print("KLL k=200 seed=1 0.0..999.0: levels", [len(l) for l in k.levels], "len", len(s), "xxh3_64", hex(xxhash.xxh3_64_intdigest(s)),
      "q0.5", k.quantile(0.5), "rank(499.0)", k.rank(499.0), "compactions", k.compactions, "rng", hex(k.rng))
k2 = KLL(64, 0)
for i in range(100): k2.update(float(i))
print("KLL k=64 seed=0 0..99: levels", [len(l) for l in k2.levels], "hex", k2.serialize()[:56].hex(), "... len", len(k2.serialize()))
print("caps k=64:", [cap_at_depth(64, d) for d in range(8)], " caps k=512:", [cap_at_depth(512, d) for d in range(14)])

# HLL hump check at p=10
for mult in (1, 2, 3, 5, 10, 50):
    n = 1024 * mult
    rng = random.Random(mult)
    errs = []
    for t in range(600):
        hh = HLL(10)
        for _ in range(n): hh.update_hash(rng.getrandbits(64))
        errs.append(hh.estimate() / n - 1)
    rse = 1.04 / 32
    rmse = math.sqrt(sum(e * e for e in errs) / len(errs))
    print(f"p=10 n={mult}m: rmse/sigma={rmse / rse:.3f} within3sigma={sum(abs(e) <= 3 * rse for e in errs) / len(errs):.3%} mean_bias={sum(errs)/len(errs):+.4f}")
