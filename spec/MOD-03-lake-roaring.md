# MOD-03 `lake-roaring`: compressed row-ordinal bitmaps

`lake-roaring` holds sets of 32-bit or 64-bit row ordinals as Roaring bitmaps and serialises them in the cross-language Portable Roaring format.

Tier 2. It depends on no other module. MOD-07 reads the 64-bit serialised form directly. The reference for the format is the [RoaringFormatSpec](https://github.com/RoaringBitmap/RoaringFormatSpec); the summary below is normative where it is more specific. The [Common contract](COMMON-CONTRACT.md) applies in full.

## Data model

- **Roaring32** covers `[0, 2^32 - 1]`. Values are grouped by their high 16 bits (the key) into containers that hold the low 16 bits.
- **Array container:** up to 4096 sorted uint16 values.
- **Bitmap container:** 8192 bytes, one bit per value, LSB-first; used above 4096 values.
- **Run container:** sorted, non-overlapping runs, each stored as a uint16 `start` and a uint16 `length - 1`. The pair `(11, 4)` means values 11 to 15.
- **Roaring64** covers `[0, 2^64 - 1]` as a sorted map from the high 32 bits to a non-empty Roaring32 of the low 32 bits.

## Wire layout

### 32-bit bitmap

1. **Cookie.** With no run container: uint32 `12346`, then uint32 container count `n`. With at least one run container: one uint32 equal to `12347 + ((n - 1) << 16)`, then `ceil(n / 8)` bytes of run flags, bit `i` LSB-first set when container `i` is a run container.
2. **Descriptive header.** `n` pairs of uint16 key and uint16 `cardinality - 1`, keys strictly ascending.
3. **Offset header.** `n` uint32 byte offsets, one per container, measured from the first byte of the bitmap. Present when the cookie is `12346`, or when it is `12347` and `n >= 4`.
4. **Containers** in key order. Array: `cardinality` ascending uint16 values. Bitmap: 8192 bytes. Run: uint16 run count, then that many `(start, length - 1)` pairs.

A container without a run flag is an array when its cardinality is at most 4096 and a bitmap otherwise. The empty bitmap is cookie `12346` with `n = 0`.

### 64-bit bitmap

A uint64 bucket count of at most 2^32 - 1, then for each bucket in ascending key order a uint32 high key followed by a 32-bit bitmap. The empty bitmap is eight zero bytes.

### Canonical serialisation

`serialize()` writes each container in its smallest form, so output is byte-identical across implementations:

- Runs are maximal: adjacent runs are merged.
- A container is written as a run container when `2 + 4 * runs` is strictly less than its non-run size, which is `2 * cardinality` up to 4096 values and 8192 above.
- Otherwise it is written as an array or bitmap by cardinality.
- Cookie `12347` is used only when at least one run container is written.

This rule gives the same bytes as CRoaring's `run_optimize` followed by its portable serialiser for bitmaps built value by value. A reference model matched CRoaring in 400 of 400 random sets.

## Python API

```python
class Roaring32:                      # Roaring64 has the same surface
    @classmethod
    def from_sorted(cls, buf) -> Self          # ascending uint32 (Roaring64: uint64) array
    def add(self, x: int) -> None
    def remove(self, x: int) -> None
    def add_range(self, start: int, stop: int) -> None      # [start, stop)
    def add_many(self, buf) -> None                         # any order
    def __contains__(self, x: int) -> bool
    def cardinality(self) -> int
    def min(self) -> int
    def max(self) -> int
    def __or__, __and__, __sub__, __xor__                   # and the in-place forms
    def to_array(self, max_values: int) -> bytearray        # ascending, little-endian
    def serialize(self) -> bytes
    def serialized_size(self) -> int
    @classmethod
    def deserialize(cls, buf, max_cardinality: int) -> Self

filter_ordinals(bitmap, sorted_ordinals_buf) -> bytearray
```

## Requirements

- **REQ-ROR-001:** The module shall implement array, bitmap and run containers as defined in the data model, with run pairs stored as `(start, length - 1)`.
- **REQ-ROR-002:** The module shall provide `Roaring32` over `[0, 2^32 - 1]` and `Roaring64` over `[0, 2^64 - 1]`. IF a value is outside the domain THEN mutators shall raise `OverflowError` and `__contains__` shall return `False`.
- **REQ-ROR-003:** `serialize()` shall emit the canonical serialisation above. `deserialize()` shall accept every valid Portable Roaring bitmap, including non-canonical container choices made by other implementations.
- **REQ-ROR-004:** WHEN `filter_ordinals(bitmap, sorted_ordinals_buf)` is called with a non-decreasing uint64 array, the module shall return the input ordinals that are absent from the bitmap, in input order with duplicates kept, in one linear pass. For a `Roaring32`, ordinals above 2^32 - 1 are absent. IF the buffer length is not a multiple of 8 or the ordinals decrease THEN it shall raise `ValueError`.
- **REQ-ROR-005:** IF `deserialize` meets any of the following, THEN it shall raise `ValueError` before returning an object: an unknown cookie; a container count above 65,536; a truncated buffer; keys that are not strictly ascending; an offset header entry that differs from the container's actual position; array values that are not strictly ascending; a bitmap container whose population count differs from its declared cardinality; a run container with zero runs, with overlapping or unsorted runs, with a run that extends past 65,535, or whose total length differs from its declared cardinality; a 64-bit bucket count above 2^32 - 1, bucket keys that are not strictly ascending, or an empty bucket; bytes left over after the last container; or a total cardinality above `max_cardinality`.
- **REQ-ROR-006:** The module shall provide union, intersection, difference and symmetric difference, each as a new object and in place. Results shall depend only on the sets, never on container representation.
- **REQ-ROR-007:** `cardinality()`, `min()`, `max()` and `__contains__` shall be exact. `min()` and `max()` on an empty bitmap shall raise `ValueError`.
- **REQ-ROR-008:** IF `to_array(max_values)` is called on a bitmap whose cardinality exceeds `max_values` THEN the module shall raise `OverflowError` before allocating.
- **REQ-ROR-009:** Bitmaps written by this module shall load in CRoaring, and bitmaps written by CRoaring's portable serialiser shall load in this module. CI gate 2 checks both directions.
- **REQ-ROR-010:** `from_sorted` shall raise `ValueError` if its input decreases; equal neighbours are stored once.

## Golden vectors

| Set | Serialised (hex) |
| --- | --- |
| Roaring32, empty | `3a30000000000000` |
| Roaring32 `{1, 2, 3, 1000}` | `3a300000010000000000030010000000010002000300e803` |
| Roaring32 `{10, 11, 12}` | `3a3000000100000000000200100000000a000b000c00` |
| Roaring32, 0 to 99,999 | `3b300100030000ffff01009f8601000000ffff010000009f86` |
| Roaring64, empty | `0000000000000000` |
| Roaring64 `{5, 2^32 + 7}` | `0200000000000000000000003a3000000100000000000000100000000500010000003a3000000100000000000000100000000700` |

The `{10, 11, 12}` vector is the tie case: an array and a run both take 6 bytes, so the array is kept.

## Implementation note

Vendoring CRoaring is an acceptable way to meet these requirements. One difference needs handling: CRoaring keeps an existing run container on a size tie, for example after `add_range`, whereas the canonical form requires an array or bitmap there.
