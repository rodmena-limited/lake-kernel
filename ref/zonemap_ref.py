"""Reference model + soundness brute-force for the corrected lake-zonemap rules."""
import math, random, struct

SKIP, MAYBE, ALL = 0, 1, 2
INT64, UINT64, FLOAT64, BYTES16, BOOL = 1, 2, 3, 4, 5
OPS = ["EQ", "NEQ", "LT", "LTE", "GT", "GTE", "IS_NULL", "IS_NOT_NULL", "IN_SET", "IS_NAN", "IS_NOT_NAN"]


def K(b):
    return b[:16].ljust(16, b"\0")


def total_key(x):
    """IEEE-754 totalOrder as an unsigned 64-bit sort key."""
    u = struct.unpack("<Q", struct.pack("<d", x))[0]
    return (u ^ 0xFFFFFFFFFFFFFFFF) if (u >> 63) else (u | (1 << 63))


def build(ptype, rows):
    n = len(rows)
    nulls = sum(1 for r in rows if r is None)
    vals = [r for r in rows if r is not None]
    nan = 0
    if ptype == FLOAT64:
        nan = sum(1 for v in vals if v != v)
        vals = [v for v in vals if v == v]
    e = dict(ptype=ptype, row_count=n, null_count=nulls,
             HAS_NULLS=nulls > 0, ALL_NULLS=(n > 0 and nulls == n),
             HAS_NAN=nan > 0, ALL_NAN=(nan > 0 and nulls + nan == n),
             MIN_TRUNC=False, MAX_TRUNC=False, has_bounds=bool(vals), min=None, max=None)
    if vals:
        if ptype == FLOAT64:
            e["min"] = min(vals, key=total_key)
            e["max"] = max(vals, key=total_key)
        elif ptype == BYTES16:
            mn, mx = min(vals), max(vals)
            e["min"], e["max"] = K(mn), K(mx)
            e["MIN_TRUNC"], e["MAX_TRUNC"] = len(mn) > 16, len(mx) > 16
            # K is monotone, so K(min) == min(K(v)) and K(max) == max(K(v))
            assert e["min"] == min(K(v) for v in vals) and e["max"] == max(K(v) for v in vals)
        else:
            e["min"], e["max"] = min(vals), max(vals)
    return e


def evaluate(e, op, lit=None):
    n, nulls = e["row_count"], e["null_count"]
    if n == 0:
        return SKIP
    clean = nulls == 0 and not e["HAS_NAN"]
    if op == "IS_NULL":
        return SKIP if nulls == 0 else (ALL if nulls == n else MAYBE)
    if op == "IS_NOT_NULL":
        return SKIP if nulls == n else (ALL if nulls == 0 else MAYBE)
    if op == "IS_NAN":
        assert e["ptype"] == FLOAT64
        if not e["HAS_NAN"]:
            return SKIP
        return ALL if (e["ALL_NAN"] and nulls == 0) else MAYBE
    if op == "IS_NOT_NAN":
        assert e["ptype"] == FLOAT64
        if not e["has_bounds"]:
            return SKIP
        return ALL if clean else MAYBE
    if op == "IN_SET":
        members = [c for c in lit if c is not None and c == c]
        if not members or not e["has_bounds"]:
            return SKIP
        if e["ptype"] == BYTES16:
            ks = [K(c) for c in members]
            if all(k < e["min"] or k > e["max"] for k in ks):
                return SKIP
            return MAYBE
        if all(c < e["min"] or c > e["max"] for c in members):
            return SKIP
        if e["min"] == e["max"] and any(c == e["min"] for c in members) and clean:
            return ALL
        return MAYBE
    # comparison ops with a single literal
    if lit is None:
        return SKIP
    if e["ptype"] == FLOAT64 and lit != lit:  # NaN literal
        if op != "NEQ":
            return SKIP
        if nulls == n:
            return SKIP
        return ALL if nulls == 0 else MAYBE
    if not e["has_bounds"]:
        if op != "NEQ":
            return SKIP
        if e["ALL_NULLS"]:
            return SKIP
        return ALL if nulls == 0 else MAYBE  # ALL_NAN: NaN != c is true
    mn, mx = e["min"], e["max"]
    if e["ptype"] == BYTES16:
        k = K(lit)
        if op == "EQ":
            return SKIP if (k < mn or k > mx) else MAYBE
        if op == "NEQ":
            return ALL if ((k < mn or k > mx) and nulls == 0) else MAYBE
        if op in ("LT", "LTE"):
            if k < mn:
                return SKIP
            return ALL if (mx < k and nulls == 0) else MAYBE
        if op in ("GT", "GTE"):
            if mx < k:
                return SKIP
            return ALL if (mn > k and nulls == 0) else MAYBE
    c = lit
    if op == "EQ":
        if c < mn or c > mx:
            return SKIP
        return ALL if (mn == mx == c and clean) else MAYBE
    if op == "NEQ":
        if mn == mx == c and not e["HAS_NAN"]:
            return SKIP
        return ALL if ((c < mn or c > mx) and nulls == 0) else MAYBE
    if op == "LT":
        if mn >= c:
            return SKIP
        return ALL if (mx < c and clean) else MAYBE
    if op == "LTE":
        if mn > c:
            return SKIP
        return ALL if (mx <= c and clean) else MAYBE
    if op == "GT":
        if mx <= c:
            return SKIP
        return ALL if (mn > c and clean) else MAYBE
    if op == "GTE":
        if mx < c:
            return SKIP
        return ALL if (mn >= c and clean) else MAYBE
    raise AssertionError(op)


def row_matches(ptype, v, op, lit):
    if op == "IS_NULL":
        return v is None
    if op == "IS_NOT_NULL":
        return v is not None
    if v is None:
        return False
    if op == "IS_NAN":
        return v != v
    if op == "IS_NOT_NAN":
        return v == v
    if op == "IN_SET":
        return any(c is not None and v == c for c in lit)
    if lit is None:
        return False
    return {"EQ": v == lit, "NEQ": v != lit, "LT": v < lit, "LTE": v <= lit,
            "GT": v > lit, "GTE": v >= lit}[op]


def rnd_value(ptype, rng):
    if ptype in (INT64, UINT64):
        return rng.choice([0, 1, 2, 3, 5, 7])
    if ptype == BOOL:
        return rng.choice([False, True])
    if ptype == FLOAT64:
        return rng.choice([-math.inf, -1.5, -0.0, 0.0, 1.5, 2.5, math.inf, math.nan, -math.nan])
    alphabet = [b"a", b"b", b"\0", b"\xff"]
    base = rng.choice([b"", b"a" * 15, b"a" * 16, b"ab", b"a" * 14])
    return base + b"".join(rng.choice(alphabet) for _ in range(rng.randint(0, 3)))


def run(trials=400_000, seed=7):
    rng = random.Random(seed)
    counts = {SKIP: 0, MAYBE: 0, ALL: 0}
    for _ in range(trials):
        ptype = rng.choice([INT64, UINT64, FLOAT64, BYTES16, BOOL])
        rows = [None if rng.random() < 0.2 else rnd_value(ptype, rng) for _ in range(rng.randint(0, 5))]
        op = rng.choice(OPS)
        if op in ("IS_NAN", "IS_NOT_NAN") and ptype != FLOAT64:
            continue
        lit = None
        if op == "IN_SET":
            lit = [rnd_value(ptype, rng) for _ in range(rng.randint(0, 3))]
        elif op not in ("IS_NULL", "IS_NOT_NULL", "IS_NAN", "IS_NOT_NAN"):
            lit = None if rng.random() < 0.05 else rnd_value(ptype, rng)
        e = build(ptype, rows)
        res = evaluate(e, op, lit)
        m = [row_matches(ptype, v, op, lit) for v in rows]
        counts[res] += 1
        if res == SKIP:
            assert not any(m), ("FALSE NEGATIVE", ptype, rows, op, lit, e)
        if res == ALL:
            assert rows and all(m), ("FALSE ALL_MATCH", ptype, rows, op, lit, e)
    return counts


def draft_rule_counterexample():
    """The draft's REQ-ZM-004 (tie => MAYBE only when MAX_TRUNCATED) is unsound with zero padding."""
    rows = [b"ab\x00"]          # max is 3 bytes, NOT truncated; prefix = 'ab' + 14 NULs
    e = build(BYTES16, rows)
    lit = b"ab"                 # K(lit) == max_value, MAX_TRUNCATED clear
    assert not e["MAX_TRUNC"] and K(lit) == e["max"]
    # draft: GT with prefix tie and no truncation => PRUNE_SKIP. But b'ab\0' > b'ab':
    return row_matches(BYTES16, rows[0], "GT", lit)


if __name__ == "__main__":
    print("soundness ok, result mix:", run())
    print("draft REQ-ZM-004 false negative reproduced:", draft_rule_counterexample())
    # zero-sign case: unit holds only +0.0, predicate x = -0.0 must not be skipped
    e = build(FLOAT64, [0.0])
    print("EQ -0.0 on unit {+0.0}:", evaluate(e, "EQ", -0.0), "(1/2 = not skipped)")
    # totalOrder key sanity
    xs = [-math.inf, -1.0, -0.0, 0.0, 1.0, math.inf]
    assert sorted(xs, key=total_key) == xs
    assert total_key(-math.nan) < total_key(-math.inf) and total_key(math.nan) > total_key(math.inf)
    print("totalOrder key ok")
