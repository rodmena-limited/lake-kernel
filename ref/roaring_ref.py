"""Reference canonical Portable Roaring serialiser/parser, cross-checked against CRoaring (pyroaring)."""
import random, struct
from pyroaring import BitMap, BitMap64

NO_RUN, WITH_RUN, NO_OFFSET_THRESHOLD = 12346, 12347, 4


def runs_of(lows):
    runs, start, prev = [], lows[0], lows[0]
    for v in lows[1:]:
        if v != prev + 1:
            runs.append((start, prev - start))
            start = v
        prev = v
    runs.append((start, prev - start))
    return runs


def serialize32(values):
    """values: iterable of ints in [0, 2**32). Canonical form."""
    chunks = {}
    for v in sorted(set(values)):
        chunks.setdefault(v >> 16, []).append(v & 0xFFFF)
    keys = sorted(chunks)
    conts = []
    for k in keys:
        lows = chunks[k]
        card, runs = len(lows), runs_of(lows)
        non_run = 2 * card if card <= 4096 else 8192
        run_sz = 2 + 4 * len(runs)
        if run_sz < non_run:
            body = struct.pack("<H", len(runs)) + b"".join(struct.pack("<HH", s, l) for s, l in runs)
            conts.append((k, card, True, body))
        elif card <= 4096:
            conts.append((k, card, False, struct.pack(f"<{card}H", *lows)))
        else:
            bits = bytearray(8192)
            for x in lows:
                bits[x >> 3] |= 1 << (x & 7)
            conts.append((k, card, False, bytes(bits)))
    n = len(conts)
    any_run = any(c[2] for c in conts)
    out = bytearray()
    if any_run:
        out += struct.pack("<I", WITH_RUN | ((n - 1) << 16))
        rb = bytearray((n + 7) // 8)
        for i, c in enumerate(conts):
            if c[2]:
                rb[i // 8] |= 1 << (i % 8)
        out += rb
    else:
        out += struct.pack("<II", NO_RUN, n)
    for k, card, _, _ in conts:
        out += struct.pack("<HH", k, card - 1)
    if not any_run or n >= NO_OFFSET_THRESHOLD:
        off = len(out) + 4 * n
        for c in conts:
            out += struct.pack("<I", off)
            off += len(c[3])
    for c in conts:
        out += c[3]
    return bytes(out)


def parse32(buf, pos=0, max_cardinality=1 << 40):
    """Strict parser. Returns (sorted values, bytes consumed)."""
    def need(n):
        if pos + n > len(buf):
            raise ValueError("ERR_ROARING_TRUNCATED")
    start = pos
    need(4)
    cookie = struct.unpack_from("<I", buf, pos)[0]
    pos += 4
    if cookie & 0xFFFF == WITH_RUN:
        n = (cookie >> 16) + 1
        need((n + 7) // 8)
        rb = buf[pos:pos + (n + 7) // 8]
        pos += (n + 7) // 8
        has_off = n >= NO_OFFSET_THRESHOLD
    elif cookie == NO_RUN:
        need(4)
        n = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if n > 65536:
            raise ValueError("ERR_ROARING_CONTAINER_COUNT")
        rb, has_off = bytes((n + 7) // 8), True
    else:
        raise ValueError("ERR_ROARING_BAD_COOKIE")
    need(4 * n)
    desc = [struct.unpack_from("<HH", buf, pos + 4 * i) for i in range(n)]
    pos += 4 * n
    if any(desc[i][0] >= desc[i + 1][0] for i in range(n - 1)):
        raise ValueError("ERR_ROARING_KEY_ORDER")
    if sum(c + 1 for _, c in desc) > max_cardinality:
        raise ValueError("ERR_ROARING_CARDINALITY_LIMIT")
    offs = None
    if has_off:
        need(4 * n)
        offs = struct.unpack_from(f"<{n}I", buf, pos)
        pos += 4 * n
    out = []
    for i, (key, cm1) in enumerate(desc):
        card = cm1 + 1
        if offs is not None and offs[i] != pos - start:
            raise ValueError("ERR_ROARING_OFFSET")
        if rb[i // 8] >> (i % 8) & 1:
            need(2)
            nr = struct.unpack_from("<H", buf, pos)[0]
            pos += 2
            need(4 * nr)
            total, prev_end = 0, -1
            if nr == 0:
                raise ValueError("ERR_ROARING_RUN")
            for j in range(nr):
                s, l = struct.unpack_from("<HH", buf, pos + 4 * j)
                if s <= prev_end or s + l > 0xFFFF:
                    raise ValueError("ERR_ROARING_RUN")
                prev_end = s + l
                total += l + 1
                out.extend((key << 16) | x for x in range(s, s + l + 1))
            pos += 4 * nr
            if total != card:
                raise ValueError("ERR_ROARING_CARDINALITY")
        elif card <= 4096:
            need(2 * card)
            lows = struct.unpack_from(f"<{card}H", buf, pos)
            pos += 2 * card
            if any(lows[j] >= lows[j + 1] for j in range(card - 1)):
                raise ValueError("ERR_ROARING_ARRAY_ORDER")
            out.extend((key << 16) | x for x in lows)
        else:
            need(8192)
            bits = buf[pos:pos + 8192]
            pos += 8192
            lows = [x for x in range(65536) if bits[x >> 3] >> (x & 7) & 1]
            if len(lows) != card:
                raise ValueError("ERR_ROARING_CARDINALITY")
            out.extend((key << 16) | x for x in lows)
    return out, pos - start


def serialize64(values):
    buckets = {}
    for v in sorted(set(values)):
        buckets.setdefault(v >> 32, []).append(v & 0xFFFFFFFF)
    out = bytearray(struct.pack("<Q", len(buckets)))
    for hi in sorted(buckets):
        out += struct.pack("<I", hi) + serialize32(buckets[hi])
    return bytes(out)


def parse64(buf):
    if len(buf) < 8:
        raise ValueError("ERR_ROARING_TRUNCATED")
    nb = struct.unpack_from("<Q", buf, 0)[0]
    if nb > 0xFFFFFFFF:
        raise ValueError("ERR_ROARING_BUCKET_COUNT")
    pos, out, prev = 8, [], -1
    for _ in range(nb):
        if pos + 4 > len(buf):
            raise ValueError("ERR_ROARING_TRUNCATED")
        hi = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if hi <= prev:
            raise ValueError("ERR_ROARING_KEY_ORDER")
        prev = hi
        lows, used = parse32(buf, pos)
        if not lows:
            raise ValueError("ERR_ROARING_EMPTY_BUCKET")
        pos += used
        out.extend((hi << 32) | x for x in lows)
    if pos != len(buf):
        raise ValueError("ERR_ROARING_TRAILING_BYTES")
    return out


def rnd_set(rng, top):
    s = set()
    for _ in range(rng.randint(0, 6)):
        base = rng.randrange(top)
        kind = rng.choice(["sparse", "dense", "range", "single", "tie"])
        if kind == "sparse":
            s.update((base + rng.randrange(1 << 18)) % top for _ in range(rng.randint(1, 3000)))
        elif kind == "dense":
            s.update((base + rng.randrange(70000)) % top for _ in range(rng.randint(4000, 40000)))
        elif kind == "range":
            s.update(range(base, min(top, base + rng.randint(1, 200000))))
        elif kind == "tie":
            s.update([base, base + 1, base + 2][: rng.randint(1, 3)])
        else:
            s.add(base)
    return s


if __name__ == "__main__":
    rng = random.Random(11)
    same = diff = 0
    for _ in range(400):
        s = rnd_set(rng, 1 << 32)
        ours = serialize32(s)
        bm = BitMap(sorted(s))
        bm.run_optimize()
        theirs = bm.serialize()
        assert sorted(BitMap.deserialize(ours)) == sorted(s), "CRoaring cannot read canonical form"
        vals, used = parse32(theirs)
        assert vals == sorted(s) and used == len(theirs), "reference cannot read CRoaring output"
        assert parse32(ours)[0] == sorted(s)
        same += ours == theirs
        diff += ours != theirs
    print(f"roaring32: mutually readable in 400/400 cases; byte-identical to CRoaring run_optimize output in {same}, differing in {diff}")
    for _ in range(100):
        s = rnd_set(rng, 1 << 34) | {(rng.randrange(1 << 20) << 32) | rng.randrange(1 << 32) for _ in range(rng.randint(0, 5))}
        ours = serialize64(s)
        assert sorted(BitMap64.deserialize(ours)) == sorted(s)
        bm = BitMap64(sorted(s))
        bm.run_optimize()
        assert parse64(bm.serialize()) == sorted(s)
        assert parse64(ours) == sorted(s)
    print("roaring64 portable: mutually readable with CRoaring in 100/100 cases")
    print("empty32:", serialize32([]).hex(), "| CRoaring:", BitMap().serialize().hex())
    print("empty64:", serialize64([]).hex(), "| CRoaring:", BitMap64().serialize().hex())
    print("{1,2,3,1000}:", serialize32([1, 2, 3, 1000]).hex())
    print("range(0,100000):", serialize32(range(100000)).hex())
    print("64-bit {5, 2**32+7}:", serialize64([5, (1 << 32) + 7]).hex())
    # tie case: 3 consecutive values => array 6 bytes, run 6 bytes => canonical keeps array
    t = serialize32([10, 11, 12])
    print("tie {10,11,12}:", t.hex(), "(cookie 12346 = array kept)")
