# MOD-05 `lake-sketch`: mergeable cardinality and quantile sketches

`lake-sketch` provides a HyperLogLog sketch for distinct counts and a KLL sketch for quantiles, both small, mergeable and serialisable into manifests.

Tier 3. It depends on no other module and vendors XXH3. Callers hash the canonical bytes from the [Common contract](COMMON-CONTRACT.md) logical-type table, so sketches survive type widening. Sketches travel in MOD-01 frames of payload type HLL or KLL.

## HyperLogLog

### Algorithm

- `precision` p is an integer from 10 to 16. The sketch has `m = 2^p` registers of 6 bits, all initially 0.
- For each input, `h = XXH3_64(bytes, seed = 0x524F444D454E4100)`.
- `idx = h >> (64 - p)` and `w = (h << p) mod 2^64`.
- `rho` is the count of leading zero bits of `w` plus 1, or `65 - p` when `w` is 0.
- `register[idx] = max(register[idx], rho)`. No register exceeds `65 - p`.

### Estimator

The estimate is Ertl's improved raw estimator, computed exactly as below in IEEE double arithmetic. It needs no bias tables and covers small and large cardinalities.

```python
def estimate(reg, p):
    m, q = 1 << p, 64 - p
    C = [0] * (q + 2)                 # C[k] = number of registers equal to k
    for r in reg: C[r] += 1
    z = m * tau(1.0 - C[q + 1] / m)
    for k in range(q, 0, -1):
        z = 0.5 * (z + C[k])
    z = z + m * sigma(C[0] / m)
    return (m * m) / (1.3862943611198906 * z)      # 2 * ln 2

def sigma(x):
    if x == 1.0: return float("inf")
    y, z = 1.0, x
    while True:
        x = x * x; z_prev = z
        z = z + x * y; y = y + y
        if z_prev == z: return z

def tau(x):
    if x == 0.0 or x == 1.0: return 0.0
    y, z = 1.0, 1.0 - x
    while True:
        x = sqrt(x); z_prev = z
        y = 0.5 * y
        z = z - (1.0 - x) * (1.0 - x) * y
        if z_prev == z: return z / 3.0
```

An empty sketch estimates 0.0.

### Wire layout

Total size is `8 + 3 * 2^(p-2)` bytes: 776 bytes at p = 10 and 49,160 bytes at p = 16.

| Offset | Size | Field | Rule |
| --- | --- | --- | --- |
| 0 | 4 B | `magic` | ASCII `LKHL` (uint32 `0x4C484B4C`) |
| 4 | 1 B | `version` | `0x01` |
| 5 | 1 B | `precision` | 10 to 16 |
| 6 | 2 B | `reserved` | zero |
| 8 | `3 * 2^(p-2)` B | `registers` | `m` values of 6 bits, LSB-first, register 0 first |

## KLL

### Algorithm

The algorithm is fixed step by step so that the C code and the reference model produce identical bytes.

- **Parameters.** `k` is an integer from 64 to 512. `seed` is a uint64.
- **Levels.** Level `h` holds items of weight `2^h`. Level 0 keeps arrival order. Levels 1 and above are sorted ascending by totalOrder. A new sketch has one empty level.
- **Capacity.** For depth `d` from 0 to 20, `cap(d) = max(8, floor((floor(k * 2^(d+1) / 3^d) + 1) / 2))`; beyond depth 20 it is 8. In a sketch of `H` levels, level `h` has depth `H - 1 - h`. `Capacity(H)` is the sum of all level capacities.
- **Random bit.** XorShift64 on state `s`: `s ^= s << 13; s ^= s >> 7; s ^= s << 17`, modulo 2^64; the bit is `s >> 63`. The initial state is `seed`, or `0x9E3779B97F4A7C15` when `seed` is 0.
- **Insert(x).** If the retained item count is at least `Capacity(H)`, compact once. Then append `x` to level 0.
- **Compact once.** Take the lowest level `h` whose size is at least its capacity. If `h` is the top level, add an empty level above it. If `h` is 0, sort level 0 by totalOrder. If the level's size is odd, its smallest item stays in the level. Draw one random bit `b`. Of the other items, in order, those at positions `b, b + 2, b + 4, ...` are merged into level `h + 1`; the rest are discarded.
- **Update(x).** A NaN only increments `nan_count`. Any other value increments `n`, updates `min` and `max` by totalOrder, and is inserted.
- **Merge(other).** Insert each item of `other`'s level 0 in stored order. For each `h >= 1`, merge `other`'s level `h` into this sketch's level `h`, adding levels as needed. Add `n` and `nan_count`, and combine `min` and `max`. Then compact once repeatedly while the retained count exceeds `Capacity(H)`. Only this sketch's random state advances; `other` is unchanged.
- **Rank(x).** The sum over levels of `2^h` times the number of items in level `h` that are at most `x` by totalOrder, divided by `n`.
- **Quantile(q).** For `q = 0` the result is `min`; for `q = 1` it is `max`. Otherwise sort retained items by totalOrder and return the first whose cumulative weight reaches `max(1, ceil(q * n))`.

The weights always sum to `n`.

### Wire layout

| Offset | Size | Field | Rule |
| --- | --- | --- | --- |
| 0 | 4 B | `magic` | ASCII `LKKL` (uint32 `0x4C4B4B4C`) |
| 4 | 1 B | `version` | `0x01` |
| 5 | 1 B | `num_levels` | H, 1 to 64 |
| 6 | 2 B | `k` | uint16, 64 to 512 |
| 8 | 8 B | `n` | uint64 count of non-NaN updates |
| 16 | 8 B | `nan_count` | uint64 |
| 24 | 8 B | `rng_state` | uint64, never zero |
| 32 | 8 B | `min_value` | float64 bits; zero when `n` is 0 |
| 40 | 8 B | `max_value` | float64 bits; zero when `n` is 0 |
| 48 | `4 * H` B | `level_sizes` | uint32 per level, level 0 first |
| `48 + 4 * H` | 8 B per item | `items` | float64, level 0 first, in stored order |

## Python API

```python
class HLLSketch(precision: int):
    def update(self, buf) -> None                       # one value
    def update_fixed(self, buf, width: int) -> None     # len(buf) / width values
    def update_var(self, offsets, data, *, offset_width: int = 4) -> None
    def estimate(self) -> float
    def merge(self, other: "HLLSketch") -> None
    def serialize(self) -> bytes
    @classmethod
    def deserialize(cls, buf) -> "HLLSketch"

class KLLSketch(k: int = 200, seed: int = 1):
    def update(self, x: float) -> None
    def update_many(self, buf) -> None                  # float64 array
    def merge(self, other: "KLLSketch") -> None
    def rank(self, x: float) -> float
    def quantile(self, q: float) -> float
    n: int; nan_count: int; min: float; max: float
    def serialize(self) -> bytes
    @classmethod
    def deserialize(cls, buf) -> "KLLSketch"
```

## Requirements

- **REQ-SKT-001:** `HLLSketch` shall implement the HyperLogLog algorithm, estimator and wire layout defined above. Batch updates shall give the same registers as the equivalent single updates.
- **REQ-SKT-002:** `KLLSketch` shall implement the KLL algorithm and wire layout defined above, including the capacity function, compaction order and random-bit sequence.
- **REQ-SKT-003:** `HLLSketch.merge` shall take the register-wise maximum. The result shall be bit-identical for every merge order and grouping, and merging a sketch with itself shall change nothing.
- **REQ-SKT-004:** `KLLSketch.merge` shall be deterministic for a given sequence of operations and seeds. Different merge orders may give different bytes; each result shall meet REQ-SKT-008.
- **REQ-SKT-005:** IF `merge` is called on two `HLLSketch` objects with different `precision`, or two `KLLSketch` objects with different `k`, THEN the module shall raise `ValueError` and change neither sketch.
- **REQ-SKT-006:** `deserialize(serialize(s))` shall behave identically to `s` for every later operation, and re-serialising it shall give the same bytes.
- **REQ-SKT-007:** IF a serialised HLL has the wrong length for its precision, a bad magic, version, precision or reserved field, or a register above `65 - p`, THEN `deserialize` shall raise `ValueError`. IF a serialised KLL has a bad magic or version, `k` or `num_levels` out of range, a zero `rng_state`, a length that differs from its level sizes, weights that do not sum to `n`, more retained items than `Capacity(H)`, an unsorted level above 0, a NaN item, an item outside `[min, max]`, or `n = 0` with any item, more than one level or non-zero bounds, THEN `deserialize` shall raise `ValueError`.
- **REQ-SKT-008 (accuracy):** The module shall pass these fixed-seed statistical tests. HLL: over at least 1,000 trials for each tested precision and cardinality, the root-mean-square relative error is at most `1.15 * 1.04 / sqrt(m)` and at least 98.5% of trials fall within `3 * 1.04 / sqrt(m)`. KLL: over at least 100 trials per tested `k` with 200,000 items, including 8-way merges in forward, reverse and shuffled order, the largest rank error over 199 evenly spaced ranks is at most `2.296 / k^0.9723` in at least 99% of trials.
- **REQ-SKT-009:** `estimate()`, `rank()` and `quantile()` shall return the same float64 as the reference model on every supported platform.
- **REQ-SKT-010:** IF `rank` or `quantile` is called when `n` is 0, or `q` is outside `[0, 1]` or NaN, THEN the module shall raise `ValueError`.
- **REQ-SKT-011:** IF `precision` is outside 10 to 16, `k` is outside 64 to 512, or `seed` is outside `[0, 2^64 - 1]`, THEN the constructor shall raise `ValueError` or `OverflowError`.

## Accuracy reference

`1.04 / sqrt(m)` is the standard error of HyperLogLog, not a ceiling: about one correct estimate in three falls outside it. The KLL figure is the 99% single-sided rank error published for [Apache DataSketches KLL](https://datasketches.apache.org/docs/KLL/KLLAccuracyAndSize.html); it gives 1.33% at k = 200.

| Sketch | Setting | Acceptance threshold | Measured on the reference model |
| --- | --- | --- | --- |
| HLL | p = 10 | RMS error at most 3.74% | 2.5% to 3.3% across cardinalities from m to 50 m |
| KLL | k = 64 | 4.03% | worst 2.87% |
| KLL | k = 200 | 1.33% | worst 0.92% |
| KLL | k = 512 | 0.53% | worst 0.41% |

## Golden vectors

| Case | Expected |
| --- | --- |
| HLL p = 10 after `update(b"a")` | register 943 equals 2, all others 0; `estimate()` is `1.0004823868977832`; 776 bytes with XXH3-64 `0x8245F29E167070FE` |
| HLL p = 12 after the 8-byte little-endian integers 0 to 999 | `estimate()` is `1005.8602042222234`; 3,080 bytes with XXH3-64 `0x38A0B02F373DCCE0` |
| KLL capacities by depth, k = 200 | 200, 133, 89, 59, 40, 26, 18, 12, 8, 8 |
| KLL capacities by depth, k = 64 | 64, 43, 28, 19, 13, 8 |
| KLL k = 200, seed 1, after 0.0 to 999.0 in order | level sizes 98, 1, 225; 6 compactions; `rng_state` `0xF6B05302E5531801`; `quantile(0.5)` is 501.0; `rank(499.0)` is 0.498; 2,652 bytes with XXH3-64 `0x78E0E1E56919E473` |
| KLL k = 64, seed 0, after 0.0 to 99.0 in order | level sizes 36, 32; the first 56 bytes are `4c4b4b4c0102400064000000000000000000000000000000ad4df30bae771bdc00000000000000000000000000c058402400000020000000` |
