# MOD-04 `lake-codec`: columnar micro-codecs

`lake-codec` compresses arrays of 32-bit and 64-bit integers and bit-packed booleans into self-describing blocks, and decodes them under a caller-set size ceiling.

Tier 2. It depends on no other module. Blocks travel inside MOD-01 frames of payload type CODEC. Varints, ZigZag and bit order are defined in the [Common contract](COMMON-CONTRACT.md), section 3.

## Block layout

A block is a 12-byte header followed by `encoded_bytes` of body. Blocks can be concatenated.

| Offset | Size | Field | Rule |
| --- | --- | --- | --- |
| 0 | 1 B | `codec_id` | `0x01` DELTA_OF_DELTA, `0x02` FOR_BITPACK, `0x03` RLE_BITPACK |
| 1 | 1 B | `element_width` | 1 (bit), 4 or 8 bytes |
| 2 | 2 B | `reserved` | zero |
| 4 | 4 B | `value_count` | uint32 number of values |
| 8 | 4 B | `encoded_bytes` | uint32 body length |

| Codec | Valid `element_width` | Typical use |
| --- | --- | --- |
| DELTA_OF_DELTA | 4, 8 | Timestamps, sequence numbers, sorted IDs |
| FOR_BITPACK | 4, 8 | Integers in a narrow range, offsets |
| RLE_BITPACK | 1, 4, 8 | Validity bitmaps, booleans, dictionary IDs |

### Value model

- Width 4 and 8: values are little-endian integers. Let `W = 8 * element_width`. All arithmetic is modulo 2^W, so signed and unsigned inputs use the same decoder and every bit pattern round-trips.
- Width 1: values are bits in a bit-packed bitmap of `ceil(value_count / 8)` bytes, pad bits zero.

### DELTA_OF_DELTA body

The body is `value_count` ZigZag varints and nothing else.

1. Item 0 is `v[0]`.
2. Item 1 is `v[1] - v[0]`.
3. Item `i >= 2` is `(v[i] - v[i-1]) - (v[i-1] - v[i-2])`.

Each item is computed modulo 2^W, reinterpreted as a signed W-bit integer, ZigZag-mapped and written as a varint. The arithmetic is done on unsigned C types, so no signed overflow occurs.

### FOR_BITPACK body

Values are split into blocks of 128; the last block holds the remaining 1 to 128 values. Each block is:

1. `reference`: `element_width` bytes.
2. `b`: one byte, the bit width, 0 to W.
3. `ceil(nb * b / 8)` bytes holding `nb` offsets `(v - reference) mod 2^W`, each `b` bits, LSB-first, pad bits zero.

The encoder sets `reference` to the block minimum, signed for `int32` and `int64` and unsigned for `uint32` and `uint64`, and sets `b` to the bit length of the largest offset.

### RLE_BITPACK body

Byte 0 is the bit width `bw`: exactly 1 for width 1, otherwise 0 to W. Runs follow until `value_count` values are produced. Each run starts with a varint header `h`.

- **Repeated run** (`h` even): `count = h >> 1`, at least 1. One value follows in `ceil(bw / 8)` bytes and is below 2^bw.
- **Literal run** (`h` odd): `groups = h >> 1`, at least 1. Then `groups * bw` bytes hold `groups * 8` values of `bw` bits each, LSB-first.
- Only the final run may hold more values than remain, by at most 7, and those pad values are zero.

The encoder sets `bw` to the bit length of the largest value, which is 0 for an empty or all-zero input, and segments deterministically. At position `i`, let `r` be the length of the run of equal values starting at `i`. If `r >= 8` it emits a repeated run of `r`. Otherwise it emits one literal run, taking groups of 8 values until the data ends or the run starting at the next group boundary is at least 8 long.

## Python API

```python
encode(values, dtype: str, codec_id: int, *, value_count: int | None = None) -> bytes
# dtype: "int32", "int64", "uint32", "uint64", "bool"; value_count is required for "bool"
decode(buf, max_values: int) -> Decoded
# Decoded = (values: bytearray, value_count: int, element_width: int, consumed: int)
decode_into(buf, out, max_values: int) -> tuple[int, int, int]   # value_count, element_width, consumed
peek(buf) -> tuple[int, int, int, int]   # codec_id, element_width, value_count, encoded_bytes
```

## Requirements

- **REQ-CDC-001:** The module shall encode and decode DELTA_OF_DELTA bodies as defined above, using unsigned wrapping arithmetic of width W.
- **REQ-CDC-002:** The module shall encode and decode FOR_BITPACK bodies as defined above, including the short final block.
- **REQ-CDC-003:** The module shall encode and decode RLE_BITPACK bodies as defined above. The run and literal layouts follow the Parquet RLE and bit-packing hybrid, with the bit width stored in body byte 0.
- **REQ-CDC-004:** WHEN `decode(buf, max_values)` is called, the module shall verify, in order and before allocating output: `len(buf) >= 12`; `codec_id` is known; `element_width` is valid for the codec; `reserved` is zero; `value_count <= max_values`; `len(buf) >= 12 + encoded_bytes`; and the output size computes without overflow.
- **REQ-CDC-005:** IF a body contains any of the following, THEN the module shall raise `ValueError`: a varint longer than 10 bytes, overflowing 64 bits or overlong; a bit width above W, or other than 1 for width 1; a DELTA_OF_DELTA item not representable in W bits; a run or literal header with a zero count; a repeated run longer than the values that remain; a literal run with more groups than the remaining values need; a non-zero pad bit or pad value; a repeated value of 2^bw or more; fewer or more values than `value_count`; or bytes left unread at offset `12 + encoded_bytes`.
- **REQ-CDC-006:** The encoder shall be deterministic: the reference, bit-width and segmentation rules above fix the output bytes for a given input, `dtype` and codec.
- **REQ-CDC-007:** `decode(encode(x))` shall return `x` for every input, including values that wrap in W bits.
- **REQ-CDC-008:** The decoder shall return `consumed = 12 + encoded_bytes` and ignore bytes after it.
- **REQ-CDC-009:** No unpacking path shall read beyond offset `12 + encoded_bytes` or beyond the buffer, including the final partial word of a bit-packed run.
- **REQ-CDC-010:** IF an encoder input holds more than 2^32 - 1 values, or its body would exceed 2^32 - 1 bytes, THEN the module shall raise `OverflowError`. IF `dtype` and `codec_id` are not a valid pair THEN it shall raise `ValueError`.
- **REQ-CDC-011:** WHEN `decode_into` is given an output buffer smaller than the decoded size, the module shall raise `ValueError` and write nothing.

## Golden vectors

| Input | Block (hex) |
| --- | --- |
| DELTA_OF_DELTA, int64 `[1000, 1010, 1020, 1030, 1041]` | `010800000500000006000000d00f14000002` |
| FOR_BITPACK, int64 `[-3, 5, -3, 0]` | `02080000040000000b000000fdffffffffffffff048030` |
| FOR_BITPACK, uint32 `[7, 7, 7]` | `0204000003000000050000000700000000` |
| RLE_BITPACK, bool: ten 1s, then 0, 1, 1 | `030100000d000000050000000114010306` |
| RLE_BITPACK, uint32: nine 3s, then 1, 2, 3 | `030400000c00000006000000021203033900` |

Reading the first vector: 1000 ZigZags to 2000, varint `d0 0f`; the first delta 10 becomes `14`; the next two second-order deltas are 0; the last is 1, written `02`.
