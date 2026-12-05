# MOD-01 `lake-frame`: framing and integrity checksums

`lake-frame` wraps one encoded payload in a 24-byte self-verifying header and provides the CRC-32C and XXH3 digests used across the kernel.

Tier 1. It depends on no other module. MOD-11 validates this header layout, and every reader decodes it. The [Common contract](COMMON-CONTRACT.md) applies in full.

## Frame layout

A frame is the 24-byte header followed immediately by the payload.

| Offset | Size | Field | Rule |
| --- | --- | --- | --- |
| 0 | 4 B | `magic` | ASCII `LKF1` (uint32 `0x31464B4C`) |
| 4 | 1 B | `version` | `0x01` |
| 5 | 1 B | `payload_type` | `0x01` to `0xFF` from the Common contract registry; `0x00` is invalid |
| 6 | 2 B | `flags` | uint16; bit 0 is COMPRESSED; bits 1 to 15 are zero |
| 8 | 4 B | `raw_length` | uint32; size in bytes of the decoded payload |
| 12 | 4 B | `payload_length` | uint32; stored payload size, at most 4,294,967,271 |
| 16 | 4 B | `payload_crc32c` | CRC-32C of frame bytes `[24, 24 + payload_length)` |
| 20 | 4 B | `header_crc32c` | CRC-32C of header bytes `[0, 20)` |

- `MAX_FRAME_BYTES` is 2^32 - 1 and `MAX_PAYLOAD_BYTES` is 2^32 - 25, so a whole frame length fits a uint32.
- COMPRESSED clear means the stored bytes are the logical bytes, and `raw_length` equals `payload_length`.
- COMPRESSED set means the decoder named by `payload_type` must decode the payload. `raw_length` is then the exact decoded size and the receiver's allocation ceiling.

## Python API

```python
crc32c(buf, crc: int = 0) -> int
xxh3_64(buf, seed: int = 0) -> int
xxh3_128(buf, seed: int = 0) -> bytes          # 16 bytes, canonical order

class XXH3_64(seed: int = 0):   update(buf); intdigest() -> int; reset()
class XXH3_128(seed: int = 0):  update(buf); digest() -> bytes; reset()

encode_frame(payload, payload_type: int, raw_length: int, flags: int = 0) -> bytes
frame_header(payload, payload_type: int, raw_length: int, flags: int = 0) -> bytes   # 24 bytes
peek_header(buf) -> tuple[int, int, int, int]   # payload_type, flags, raw_length, payload_length
decode_frame(buf, max_payload_bytes: int) -> Frame
# Frame = (payload_type, flags, raw_length, payload: memoryview, consumed: int)
```

## Requirements

- **REQ-FRM-001:** The module shall compute CRC-32C as defined in the Common contract, using SSE4.2 on x86_64 and the ARMv8 CRC extension on aarch64 when the running CPU reports them, with a slice-by-8 software fallback. CPU features shall be detected at run time. All paths shall return identical values, and `crc32c(b, crc32c(a))` shall equal `crc32c(a + b)`.
- **REQ-FRM-002:** The module shall expose one-shot and streaming XXH3-64 and XXH3-128 that match xxHash 0.8.0 or later for every input and seed. A streaming digest shall equal the one-shot digest of the concatenated updates. IF `seed` is outside `[0, 2^64 - 1]` THEN the module shall raise `OverflowError`.
- **REQ-FRM-003:** WHEN `encode_frame` is called, the module shall return one buffer holding the header followed by `payload`, with both CRC fields valid. WHEN `frame_header` is called, it shall return only the 24 header bytes for the same arguments, so a caller can avoid copying a large payload.
- **REQ-FRM-004:** IF `payload_type` is outside `[1, 255]`, `flags` has any bit other than bit 0 set, `raw_length` exceeds 2^32 - 1, `len(payload)` exceeds `MAX_PAYLOAD_BYTES`, or COMPRESSED is clear and `raw_length != len(payload)`, THEN the encoder shall raise `ValueError` or `OverflowError` and produce no output.
- **REQ-FRM-005:** WHEN `decode_frame(buf, max_payload_bytes)` is called, the module shall apply these checks in exactly this order and stop at the first failure:
    1. `len(buf) >= 24`, else `ERR_FRAME_TRUNCATED_HEADER`
    2. `magic`, else `ERR_FRAME_BAD_MAGIC`
    3. `version`, else `ERR_FRAME_BAD_VERSION`
    4. reserved flag bits are zero, else `ERR_FRAME_RESERVED_FLAGS`
    5. `header_crc32c`, else `ERR_FRAME_HEADER_CRC`
    6. `payload_type != 0`, else `ERR_FRAME_BAD_PAYLOAD_TYPE`
    7. `payload_length <= MAX_PAYLOAD_BYTES`, and `raw_length == payload_length` when COMPRESSED is clear, else `ERR_FRAME_LENGTH`
    8. `payload_length <= max_payload_bytes`, else `ERR_FRAME_PAYLOAD_TOO_LARGE`
    9. `len(buf) >= 24 + payload_length`, else `ERR_FRAME_TRUNCATED_PAYLOAD`
    10. `payload_crc32c`, else `ERR_FRAME_PAYLOAD_CRC`
- **REQ-FRM-006:** IF any check in REQ-FRM-005 fails THEN the module shall raise `ValueError` carrying that status and return no partial result.
- **REQ-FRM-007:** WHEN all checks pass, `decode_frame` shall return the header fields, a read-only zero-copy `memoryview` of the payload that keeps `buf` alive, and `consumed = 24 + payload_length`. Bytes after `consumed` shall be ignored, so frames can be concatenated.
- **REQ-FRM-008:** `peek_header` shall apply checks 1 to 7 only and return the header fields, so a reader can size its next range request.
- **REQ-FRM-009:** The decoder shall allocate no memory proportional to `payload_length`.

## Status codes

All decode statuses map to `ValueError`: `ERR_FRAME_TRUNCATED_HEADER`, `ERR_FRAME_BAD_MAGIC`, `ERR_FRAME_BAD_VERSION`, `ERR_FRAME_RESERVED_FLAGS`, `ERR_FRAME_HEADER_CRC`, `ERR_FRAME_BAD_PAYLOAD_TYPE`, `ERR_FRAME_LENGTH`, `ERR_FRAME_PAYLOAD_TOO_LARGE`, `ERR_FRAME_TRUNCATED_PAYLOAD`, `ERR_FRAME_PAYLOAD_CRC`. Encoder statuses: `ERR_FRAME_BAD_ARGUMENT` (`ValueError`) and `ERR_FRAME_TOO_LARGE` (`OverflowError`).

## Golden vectors

| Call | Output (hex) |
| --- | --- |
| `encode_frame(b"hello", 0x01, 5)` | `4c4b46310101000005000000050000004cbb719a7ea66bcd68656c6c6f` |
| `encode_frame(b"", 0x01, 0)` | `4c4b463101010000000000000000000000000000824733ea` |

Acceptance for the first vector: every truncation and every single-bit flip of its 29 bytes shall raise `ValueError`. The checksum vectors are in the Common contract, section 3.
