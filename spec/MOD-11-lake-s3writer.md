# MOD-11 `lake-s3writer`: multipart part emitter and object footer

`lake-s3writer` turns a stream of frames into S3 multipart parts held in memory, appends a footer that locates every frame, and parses that footer for readers.

Tier 1. It links to no other module. It validates the MOD-01 frame header layout and vendors CRC-32C and XXH3; the MOD-01 specification is included beside this file as `MOD-01-lake-frame.md`. Stream kinds and payload types come from the [Common contract](COMMON-CONTRACT.md), section 4.

## Object layout

An object is all frames back to back from offset 0, then the directory, then the trailer. The footer is the directory plus the trailer.

| Region | Offset | Size |
| --- | --- | --- |
| Frames | 0 | `directory_offset` bytes |
| Directory | `directory_offset` | `32 * frame_count` bytes |
| Trailer | `directory_offset + 32 * frame_count` | 64 bytes |

### Directory entry (32 bytes)

Entries are in append order, which is ascending `frame_offset`.

| Offset | Size | Field | Rule |
| --- | --- | --- | --- |
| 0 | 8 B | `frame_offset` | uint64 offset of the frame's first byte |
| 8 | 4 B | `frame_length` | uint32 header plus payload, at least 24 |
| 12 | 4 B | `field_id` | uint32 column ID; 0 for frames that belong to no column |
| 16 | 4 B | `row_group` | uint32 row-group ordinal |
| 20 | 4 B | `row_count` | uint32 rows the frame covers |
| 24 | 1 B | `payload_type` | copied from the frame header |
| 25 | 1 B | `stream_kind` | Common contract registry |
| 26 | 6 B | `reserved` | zero |

### Trailer (64 bytes, the last bytes of the object)

| Offset | Size | Field | Rule |
| --- | --- | --- | --- |
| 0 | 4 B | `trailer_magic` | ASCII `LKFT` (uint32 `0x54464B4C`) |
| 4 | 2 B | `version` | uint16 `0x0001` |
| 6 | 2 B | `reserved` | zero |
| 8 | 4 B | `frame_count` | uint32 |
| 12 | 4 B | `directory_bytes` | uint32, equal to `32 * frame_count` |
| 16 | 8 B | `directory_offset` | uint64, equal to the total length of all frames |
| 24 | 4 B | `directory_crc32c` | CRC-32C of the directory bytes |
| 28 | 4 B | `reserved` | zero |
| 32 | 16 B | `object_xxh3_128` | XXH3-128, seed 0, of object bytes `[0, directory_offset)`, canonical order |
| 48 | 4 B | `footer_total_len` | uint32, equal to `directory_bytes + 64` |
| 52 | 4 B | `reserved` | zero |
| 56 | 4 B | `trailer_crc32c` | CRC-32C of trailer bytes `[0, 56)` |
| 60 | 4 B | `end_magic` | ASCII `LKEN` (uint32 `0x4E454B4C`) |

The object size is always `directory_offset + directory_bytes + 64`.

### Reading the footer

One suffix request, `bytes=-65536`, returns the trailer and the whole directory when the object has at most 2,046 frames. For larger directories the reader fetches `[directory_offset, directory_offset + directory_bytes)` with a second request. S3 returns the whole object when it is shorter than the suffix.

## Writer lifecycle

| State | Entered by | Allowed calls |
| --- | --- | --- |
| OPEN | construction | `append_frame`, `poll_part`, `finish`, `abort` |
| CLOSED | `finish()` | `poll_part` until it returns `None`, `abort` |
| ABORTED | `abort()` | none |

## Python API

```python
class MultipartFramingWriter:
    def __init__(self, part_size_bytes: int = 16777216, *, max_pending_bytes: int | None = None)
    def append_frame(self, frame_buf, field_id: int, row_count: int, *, row_group: int = 0,
                     stream_kind: int = 0, verify_payload: bool = False) -> None
    def poll_part(self) -> ReadyPart | None
    def finish(self) -> ObjectSummary
    def abort(self) -> None
    pending_bytes: int
    state: str

# ReadyPart     = (part_number, payload: memoryview, size_bytes, xxh3_64, crc32c, is_final)
# ObjectSummary = (object_size, part_count, frame_count, directory_offset, object_xxh3_128)

parse_trailer(tail_buf, object_size: int | None = None) -> TrailerInfo
# TrailerInfo   = (frame_count, directory_offset, directory_bytes, directory_crc32c,
#                  object_xxh3_128, object_size, directory_in_tail: bool)
parse_directory(directory_buf, trailer_info) -> tuple[DirectoryEntry, ...]
# DirectoryEntry = (frame_offset, frame_length, field_id, row_group, row_count, payload_type, stream_kind)
```

## Requirements

- **REQ-S3W-001:** The constructor shall enforce `5242880 <= part_size_bytes <= 5368709120` (5 MiB to 5 GiB) and raise `ValueError` otherwise.
- **REQ-S3W-002:** WHEN `append_frame` is called in state OPEN, the writer shall check that `frame_buf` is one complete frame: at least 24 bytes, valid magic, version, reserved flags and header CRC, a non-zero `payload_type`, and a total length of exactly `24 + payload_length`. WHERE `verify_payload` is true it shall also check the payload CRC. It shall then record a directory entry, feed the frame to the running XXH3-128, and copy the frame into its part buffers.
- **REQ-S3W-003:** IF a check in REQ-S3W-002 fails, or `field_id`, `row_group` or `row_count` is outside `[0, 2^32 - 1]`, or `stream_kind` is outside `[0, 255]`, THEN `append_frame` shall raise `ValueError` and leave the writer unchanged.
- **REQ-S3W-004:** IF appending a frame would make `ceil((frame bytes so far + len(frame_buf) + 32 * (frame_count + 1) + 64) / part_size_bytes)` exceed 10,000, THEN the writer shall raise `OverflowError` (`ERR_S3_MAX_PARTS_EXCEEDED`) and leave the writer unchanged. The footer is counted, so `finish()` can always complete within 10,000 parts.
- **REQ-S3W-005:** IF appending a frame would raise `frame_count` above 134,217,725 THEN the writer shall raise `OverflowError` (`ERR_S3W_MAX_FRAMES`). This keeps `footer_total_len` within a uint32.
- **REQ-S3W-006:** WHILE at least `part_size_bytes` are pending, each `poll_part()` call shall return the next `ReadyPart` with `size_bytes == part_size_bytes`. In state OPEN with fewer bytes pending it shall return `None`.
- **REQ-S3W-007:** WHEN `finish()` is called in state OPEN, the writer shall append the directory and the trailer to the pending bytes, enter state CLOSED, and return the `ObjectSummary`.
- **REQ-S3W-008:** WHILE in state CLOSED, `poll_part()` shall return full parts while at least `part_size_bytes` are pending, then one last part holding the remaining bytes if any, then `None`. The last part returned shall have `is_final` true and every other part false.
- **REQ-S3W-009:** Part numbers shall start at 1 and increase by 1 with no gaps, up to at most 10,000. Every non-final part shall be exactly `part_size_bytes`. Every object shall have at least one part; an object with no frames is one 64-byte part. Concatenating all payloads in part-number order shall give the object.
- **REQ-S3W-010:** Each `ReadyPart` shall carry the XXH3-64 (seed 0) and CRC-32C of its payload.
- **REQ-S3W-011:** A `ReadyPart` payload shall be read-only. The writer shall not modify, reuse or free memory exposed through a `ReadyPart` while any view of it is alive, so parts can be uploaded concurrently and out of order.
- **REQ-S3W-012:** WHERE `max_pending_bytes` is set, IF at least `part_size_bytes` are already pending and the frame would raise `pending_bytes` above `max_pending_bytes`, THEN `append_frame` shall raise `BufferError` (`ERR_S3W_BACKPRESSURE`) and leave the writer unchanged. The caller polls parts and retries.
- **REQ-S3W-013:** IF `append_frame` or `finish` is called in state CLOSED, or any method other than `abort` in state ABORTED, THEN the writer shall raise `RuntimeError`. `abort()` shall drop all pending bytes; parts already returned stay valid.
- **REQ-S3W-014:** WHEN `parse_trailer(tail_buf, object_size)` is called with the last bytes of an object, it shall read the final 64 bytes and check, in order: `len(tail_buf) >= 64`; `end_magic`; `trailer_magic`; `version` and reserved fields; `trailer_crc32c`; `directory_bytes == 32 * frame_count`; `footer_total_len == directory_bytes + 64`; and, when `object_size` is given, `object_size == directory_offset + directory_bytes + 64`. It shall return the `TrailerInfo`, with `directory_in_tail` true when `len(tail_buf) >= footer_total_len`.
- **REQ-S3W-015:** WHEN `parse_directory(directory_buf, trailer_info)` is called, it shall check that the buffer length equals `directory_bytes`; that its CRC-32C equals `directory_crc32c`; that the first `frame_offset` is 0; that each later `frame_offset` equals the previous offset plus the previous `frame_length`; that the last frame ends at `directory_offset`; and that every entry has `frame_length >= 24`, a non-zero `payload_type` and zero reserved bytes. It shall return the entries in order.
- **REQ-S3W-016:** IF any check in REQ-S3W-014 or REQ-S3W-015 fails THEN the function shall raise `ValueError` naming the failed check and return nothing.

## Limits

| Quantity | Limit | Source |
| --- | --- | --- |
| Part size | 5 MiB to 5 GiB; the last part may be smaller | S3 multipart rules |
| Parts per object | 10,000 | S3 multipart rules |
| Object size at the default 16 MiB part size | about 156 GiB | 10,000 parts |
| Object size at 5 GiB parts | 50,000 GiB (48.8 TiB) | S3 maximum object size |
| Frames per object | 134,217,725 | `footer_total_len` is a uint32 |

The S3 figures are from the [Amazon S3 multipart upload limits](https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html).

## Golden vector

An object with no frames is exactly this 64-byte trailer:

`4c4b46540100000000000000000000000000000000000000000000000000000099aa06d3014798d86001c324468d497f4000000000000000cfe91aa54c4b454e`

Acceptance for the writer, checked against the reference model on randomised frame sequences and part sizes: parts join into an object that passes `parse_trailer` and `parse_directory`; every directory entry points at the exact bytes of its frame; and `object_xxh3_128` equals the digest of the frame region.

## Guidance for the S3 client

This part is outside the module and not normative.

- An object whose only part is final and smaller than 5 MiB can be sent with a single `PutObject` instead of a multipart upload.
- The per-part `crc32c` can be sent as the part's `x-amz-checksum-crc32c` header, base64 of the 4-byte big-endian value, so S3 verifies each part on arrival.
- Store `object_size` and `object_xxh3_128` in the manifest. Readers pass `object_size` to `parse_trailer`, which rejects a truncated or replaced object.
