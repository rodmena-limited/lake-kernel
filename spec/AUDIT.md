# Lake Kernel v1.0: audit of the draft specification

The draft specification could not be handed out as written. The audit found 33 defects, 11 of which would cause wrong query results or unusable objects. All are resolved in the version 1.0 specifications. Ten of the resolutions are design choices that need the owner's confirmation; they are listed in [DECISIONS.md](DECISIONS.md).

This file is a record. The binding text is in the Common contract and the module specifications.

## Defects that cause wrong results or unusable objects

| # | Module | Defect in the draft | Consequence | Resolution |
| --- | --- | --- | --- | --- |
| C1 | MOD-02 | 16-byte prefixes are zero-padded, and REQ-ZM-004 returns MAYBE on a prefix tie only when MAX_TRUNCATED is set | A unit whose maximum is `ab` plus a NUL byte is skipped for `> "ab"`: rows silently missing | All comparisons use padded prefixes; a tie never prunes |
| C2 | MOD-02 | Float bounds are compared by totalOrder | `x = -0.0` skips a unit that holds +0.0 | totalOrder only for tracking bounds; evaluation uses IEEE comparison |
| C3 | MOD-02 | No rule ties ALL_MATCH to nulls and NaN; only two special cases are specified | ALL_MATCH claimed for units with null or NaN rows | Complete decision tables A to D |
| C4 | MOD-07 | Deleted rows are discarded before KEEP_LAST picks a winner | Deleting the newest version of a key brings an older version back | In KEEP_LAST the newest version decides; a deleted winner emits nothing |
| C5 | MOD-07 | KEEP_LAST orders by `commit_sequence`, which stream rows do not carry | Cannot be implemented as written | `commit_seq` is a per-row column of the batch |
| C6 | MOD-11 | The 10,000-part check ignores the footer | `finish()` can need part 10,001 after all data parts are uploaded | The check reserves the directory and trailer |
| C7 | MOD-11 | `finish()` flushes all remaining bytes as one final part | The final part can exceed `part_size`, and 5 GiB at the maximum | Full parts first, then the remainder |
| C8 | MOD-11 | `footer_total_len` is `40 + index_bytes` but the trailer is 44 bytes; the directory has no checksum; the digest's coverage is ambiguous | Readers compute a wrong footer start and cannot verify the directory from a tail read | 64-byte trailer with directory CRC and exact digest range |
| C9 | MOD-11 | `append_frame(frame_buf)` must record `field_id` and `row_count`, which the frame header does not contain | Cannot be implemented as written | Both are explicit arguments |
| C10 | MOD-08, MOD-05, Bloom | Nothing fixes the bytes that are hashed for a value | After INT32 widens to INT64, old Bloom filters give false negatives and old sketches double-count | Canonical hash bytes in the Common contract |
| C11 | MOD-11 | `ReadyPart` exposes a view into a ring buffer | A part can be overwritten while it is still uploading | Memory behind a part is never reused while a view is alive |

## Defects that block the build or integration

| # | Module | Defect in the draft | Resolution |
| --- | --- | --- | --- |
| B1 | SYS, MOD-07 | Modules may not link each other, yet the merger must query delete bitmaps | The merger reads 64-bit Portable Roaring bytes with its own probe |
| B2 | MOD-01 | `payload_type` is caller-defined across eleven teams; COMPRESSED has no meaning | Shared registry; COMPRESSED rule tied to `raw_length` |
| B3 | MOD-01 | `decode_frame` returns no type, flags or `raw_length`; no length check before parsing; `payload_type` 0 and the size ceiling are missing from the check order | Ten ordered checks; `Frame` result tuple |
| B4 | MOD-11 | No footer reader exists and the directory entry layout is undefined | `parse_trailer`, `parse_directory`, 32-byte entry |
| B5 | MOD-05 | Sketches are stored in manifests but have no wire layout | HLL and KLL layouts |
| B6 | MOD-06 | The transducer has no wire layout, so fixtures cannot be frozen | Version 1 layout with a canonical construction |
| B7 | MOD-08 | Reuse of a retired ID cannot be detected from two schemas; dropping a column is implied but not permitted; `logical_type` is never enumerated | `last_assigned_field_id`; drop permitted; type table |
| B8 | MOD-02 | IS_NAN is used but not an operator; `predicate_ast`, the table layout and the bitmask bit order are undefined | Operators 10 and 11; batch-pruning section |
| B9 | MOD-04 | RLE has no bit width; the FOR tail block, the second-order delta encoding and the bool representation are undefined; encoder choices are not fixed | Full body layouts and deterministic encoder rules |
| B10 | MOD-09 | `deleted_bytes` and `fragmentation_penalty` are undefined; `level`, `min_key` and `max_key` are unused; an oversized tombstoned object cannot satisfy the size limit | Definitions section; six-step procedure |
| B11 | MOD-03 | Run pairs must store length minus 1; no canonical form exists for byte-exact output; set algebra is promised but not required | Wire summary; canonical rule; REQ-ROR-006 |
| B12 | MOD-07 | `key_comparator` and the batch shape are unspecified | Four key types; 8-item batch |

## Defects in safety and acceptance criteria

| # | Module | Defect in the draft | Resolution |
| --- | --- | --- | --- |
| S1 | SYS | Pinning a buffer does not stop another thread writing into it | REQ-SYS-007 single-fetch decoding |
| S2 | SYS | Requirements assume a GIL; free-threaded CPython has been a supported build since 3.14; concurrent calls on one object are unaddressed | REQ-SYS-009 per-object lock; gate 4 on both builds |
| S3 | SYS | Bit-exact results on x86_64 and aarch64 need fused multiply-add disabled | REQ-SYS-010 |
| S4 | MOD-04 | Fast bit-unpackers read past the buffer; zero-length runs are not rejected | REQ-CDC-005, REQ-CDC-009 |
| S5 | MOD-10 | `next_offset - current_end` underflows on overlapping spans; a 200 reply with the whole object can pass a length check | REQ-S3C-004, REQ-S3C-007 |
| S6 | MOD-11 | Pending bytes grow without limit if the caller does not poll | REQ-S3W-012 |
| T1 | MOD-05 | KLL bound `1.33 / k` is wrong: 1.33% is the bound at k = 200 | `2.296 / k^0.9723`; a correct sketch measured 0.92% at k = 200, above the draft's 0.665% |
| T2 | MOD-05 | `1.04 / sqrt(m)` is HLL's standard error, used as a hard bound | Statistical acceptance on fixed seeds |
| T3 | MOD-05 | XorShift64 with seed 0 is stuck at zero; the shift triple and the compaction steps are not fixed | Seed substitution; algorithm fixed step by step |
| T4 | MOD-02 | The totalOrder chain places all finite values below -0.0 | Corrected in the Common contract |

## Verification performed

Each corrected rule was exercised in a Python reference model before it was written down. The models are in [`ref/`](../ref/). No C code was built, and performance claims are untested.

| Area | Check | Result |
| --- | --- | --- |
| Zone-map tables | About 340,000 random units and predicates across all five types | No false SKIP and no false ALL_MATCH; draft defect C1 reproduced |
| Frame | Every truncation and single-bit flip of a frame | All rejected |
| Codecs | 4,000 random round trips per codec, including wrap-around values | All exact |
| Roaring | Canonical serialiser against CRoaring 32-bit and 64-bit | 32-bit: byte-identical in 400 of 400. 64-bit: mutually readable in 100 of 100 |
| Transducer | 1,500 random key sets; 30,000 corrupted buffers | Lookups and scans exact; corruption always ends in `ValueError` |
| Writer | 6,000 simulated objects, 3,333 of them hitting the part ceiling | All finish within the ceiling and parse back |
| Coalescer | 20,000 random plans | Every span recovered; 188,845 naive requests became 48,831 |
| Planner | 5,000 random inputs, each shuffled | Identical plans |
| KLL | 300 trials at k = 64, 200, 512, with merges | Worst error under `2.296 / k^0.9723` in every trial |
| HLL | 600 trials at six cardinalities, p = 10 | RMS error 0.78 to 1.00 times `1.04 / sqrt(m)` |

MOD-07 (`lake-kmerge`) and MOD-08 (`lake-schema`) have no reference model; their rules were checked by reading only.

External facts were checked against their sources: [S3 multipart limits](https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html), the [50 TB object size](https://aws.amazon.com/about-aws/whats-new/2025/12/amazon-s3-maximum-object-size-50-tb), the [Roaring format specification](https://github.com/RoaringBitmap/RoaringFormatSpec), [PEP 779](https://peps.python.org/pep-0779/) and the [DataSketches KLL accuracy table](https://datasketches.apache.org/docs/KLL/KLLAccuracyAndSize.html).

## Scope gaps left open

- **No general-purpose compression.** Float columns and string heaps are stored raw. A compressor such as zstd would be a new payload type in the application range.
- **No reverse dictionary lookup.** MOD-06 maps strings to IDs only.
- **No nested types and no 128-bit decimals** (decision D3).
- **The manifest and table format are not specified here.** How frames, zone-map tables, filters and sketches are named in the catalog belongs to `datashard` and the integrator.
