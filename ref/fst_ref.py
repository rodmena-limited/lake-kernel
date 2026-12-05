"""Reference model for the lake-fst v1 wire layout: canonical builder, zero-copy reader, checks."""
import random, struct
from codec_ref import uvarint, read_uvarint

HDR = 32
U64 = (1 << 64) - 1


def nbytes(x):
    return (x.bit_length() + 7) // 8


def build(pairs, max_key_length=65535):
    """pairs: strictly ascending (key bytes, value uint64). Returns canonical FST bytes."""
    prev = None
    trie = {"final": None, "kids": {}}
    longest = 0
    for k, v in pairs:
        if prev is not None and k <= prev:
            raise ValueError("ERR_FST_KEY_ORDER")
        if not 0 <= v <= U64:
            raise OverflowError("ERR_FST_VALUE_RANGE")
        if len(k) > max_key_length:
            raise ValueError("ERR_FST_KEY_TOO_LONG")
        prev, longest = k, max(longest, len(k))
        n = trie
        for b in k:
            n = n["kids"].setdefault(b, {"final": None, "kids": {}})
        n["final"] = v

    def minval(n):  # iterative-safe enough for the reference
        m = n["final"]
        for c in n["kids"].values():
            cm = minval(c)
            m = cm if m is None else min(m, cm)
        n["min"] = m
        return m
    if pairs:
        minval(trie)
    out = bytearray(struct.pack("<4sBBHQQII", b"LFST", 1, 0, 0, len(pairs), 0, longest, 0))
    registry = {}

    def emit(n, emitted):
        """emitted = sum of outputs already produced on the path to n."""
        trans = []
        for label in sorted(n["kids"]):
            c = n["kids"][label]
            trans.append((label, c["min"] - emitted, emit(c, c["min"])))
        fin = None if n["final"] is None else n["final"] - emitted
        sig = (fin, tuple(trans))
        if sig in registry:
            return registry[sig]
        off = len(out)
        deltas = [off - t[2] for t in trans]
        ow = max([nbytes(t[1]) for t in trans] + ([nbytes(fin)] if fin is not None else []) + [0])
        tw = max([nbytes(d) for d in deltas] + [1]) if trans else 1
        ctrl = (1 if fin is not None else 0) | ((tw - 1 if trans else 0) << 1) | (ow << 4)
        out.append(ctrl)
        out.extend(uvarint(len(trans)))
        if fin is not None:
            out.extend(fin.to_bytes(ow, "little"))
        out.extend(bytes(t[0] for t in trans))
        for t in trans:
            out.extend(t[1].to_bytes(ow, "little"))
        for d in deltas:
            out.extend(d.to_bytes(tw, "little"))
        registry[sig] = off
        return off
    root = emit(trie, 0)
    struct.pack_into("<Q", out, 16, root)
    return bytes(out), len(registry)


class Reader:
    def __init__(self, buf, max_key_length=65535):
        self.buf = buf
        if len(buf) < HDR + 2:
            raise ValueError("ERR_FST_TRUNCATED")
        magic, ver, flags, rsv, self.key_count, self.root, self.maxlen, rsv2 = struct.unpack_from("<4sBBHQQII", buf, 0)
        if magic != b"LFST" or ver != 1 or flags or rsv or rsv2:
            raise ValueError("ERR_FST_BAD_HEADER")
        if not HDR <= self.root < len(buf) or self.maxlen > max_key_length:
            raise ValueError("ERR_FST_BAD_HEADER")
        _, end = self._node(self.root)
        if end != len(buf):
            raise ValueError("ERR_FST_TRAILING_BYTES")

    def _node(self, off):
        buf = self.buf
        if not HDR <= off < len(buf):
            raise ValueError("ERR_FST_OFFSET")
        ctrl = buf[off]
        final, tw, ow = ctrl & 1, ((ctrl >> 1) & 7) + 1, ctrl >> 4
        if ow > 8:
            raise ValueError("ERR_FST_NODE")
        nt, p = read_uvarint(buf, off + 1, len(buf))
        if nt > 256 or (nt == 0 and (ctrl >> 1) & 7):
            raise ValueError("ERR_FST_NODE")
        size = (p - off) + (ow if final else 0) + nt * (1 + ow + tw)
        if off + size > len(buf):
            raise ValueError("ERR_FST_OFFSET")
        fo = int.from_bytes(buf[p:p + ow], "little") if final else None
        p += ow if final else 0
        return (final, fo, nt, p, ow, tw, off), off + size

    def _trans(self, node, i):
        final, fo, nt, p, ow, tw, off = node
        label = self.buf[p + i]
        o = int.from_bytes(self.buf[p + nt + i * ow:p + nt + (i + 1) * ow], "little")
        q = p + nt + nt * ow + i * tw
        d = int.from_bytes(self.buf[q:q + tw], "little")
        if d == 0 or off - d < HDR:
            raise ValueError("ERR_FST_OFFSET")
        return label, o, off - d

    def get(self, key):
        node, _ = self._node(self.root)
        acc = 0
        for b in key:
            final, fo, nt, p, ow, tw, off = node
            lo, hi, hit = 0, nt - 1, -1
            while lo <= hi:
                mid = (lo + hi) // 2
                lab = self.buf[p + mid]
                if lab == b:
                    hit = mid
                    break
                if lab < b:
                    lo = mid + 1
                else:
                    hi = mid - 1
            if hit < 0:
                return None
            _, o, child = self._trans(node, hit)
            acc += o
            node, _ = self._node(child)
        if not node[0]:
            return None
        acc += node[1]
        if acc > U64:
            raise ValueError("ERR_FST_OUTPUT_OVERFLOW")
        return acc

    def range_prefix(self, prefix):
        node, _ = self._node(self.root)
        acc = 0
        for b in prefix:
            nt, p = node[2], node[3]
            idx = [i for i in range(nt) if self.buf[p + i] == b]
            if not idx:
                return
            _, o, child = self._trans(node, idx[0])
            acc += o
            node, _ = self._node(child)
        produced = [0]

        def walk(node, key, acc):
            if len(key) > self.maxlen:
                raise ValueError("ERR_FST_DEPTH")
            if node[0]:
                produced[0] += 1
                if produced[0] > self.key_count:
                    raise ValueError("ERR_FST_KEY_COUNT")
                yield bytes(key), acc + node[1]
            prev = -1
            for i in range(node[2]):
                label, o, child = self._trans(node, i)
                if label <= prev:
                    raise ValueError("ERR_FST_LABEL_ORDER")
                prev = label
                c, _ = self._node(child)
                yield from walk(c, key + bytes([label]), acc + o)
        yield from walk(node, bytearray(prefix), acc)


if __name__ == "__main__":
    rng = random.Random(3)
    for trial in range(1500):
        alpha = rng.choice([b"ab", b"abc\x00\xff", bytes(range(256))])
        keys = set()
        for _ in range(rng.randint(0, 60)):
            keys.add(bytes(rng.choice(alpha) for _ in range(rng.randint(0, 6))))
        keys = sorted(keys)
        mode = rng.choice(["rank", "rand", "big", "zero"])
        vals = {k: (i if mode == "rank" else rng.randrange(1000) if mode == "rand"
                    else rng.randrange(U64 + 1) if mode == "big" else 0) for i, k in enumerate(keys)}
        buf, nodes = build([(k, vals[k]) for k in keys])
        r = Reader(buf)
        for k in keys:
            assert r.get(k) == vals[k]
        for _ in range(30):
            q = bytes(rng.choice(alpha) for _ in range(rng.randint(0, 7)))
            assert r.get(q) == vals.get(q)
        pre = bytes(rng.choice(alpha) for _ in range(rng.randint(0, 2)))
        assert list(r.range_prefix(pre)) == [(k, vals[k]) for k in keys if k.startswith(pre)]
        # corruption must never escape as anything but ValueError
        for _ in range(20):
            g = bytearray(buf)
            g[rng.randrange(len(g))] ^= 1 << rng.randrange(8)
            try:
                rr = Reader(bytes(g))
                for k in keys[:5]:
                    rr.get(k)
                for i, _ in enumerate(rr.range_prefix(b"")):
                    if i > 200:
                        break
            except ValueError:
                pass
    print("fst round trips + corruption containment ok")
    # ordering violations
    for bad in ([(b"b", 1), (b"a", 2)], [(b"a", 1), (b"a", 2)]):
        try:
            build(bad)
            raise SystemExit("order violation accepted")
        except ValueError:
            pass
    months = [(b"feb", 28), (b"jan", 31), (b"mar", 31)]
    buf, nodes = build(months)
    print("fst{feb:28,jan:31,mar:31}:", len(buf), "bytes,", nodes, "nodes:", buf.hex())
    print("empty fst:", build([])[0].hex())
    # suffix sharing: 26*26 keys ending in the same 6-byte suffix
    ks = sorted(bytes([a, b]) + b"suffix" for a in range(97, 123) for b in range(97, 123))
    buf, nodes = build([(k, 0) for k in ks])
    print("676 keys x 8 bytes, zero outputs:", len(buf), "bytes,", nodes, "nodes")
    ks = [b"%08d" % i for i in range(20000)]
    buf, nodes = build([(k, i) for i, k in enumerate(ks)])
    print("20000 sequential 8-digit keys -> ordinals:", len(buf), "bytes,", nodes, "nodes,", round(len(buf) / 20000, 2), "B/key")
