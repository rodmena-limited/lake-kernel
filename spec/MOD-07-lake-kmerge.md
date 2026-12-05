# MOD-07 `lake-kmerge`: streaming K-way merge with delete filtering

`lake-kmerge` merges up to 4,096 sorted row streams into one sorted stream, dropping deleted rows and superseded versions as it goes.

Tier 3. It links to no other module. It reads delete sets in the MOD-03 64-bit serialised layout through its own read-only probe; the MOD-03 specification is included beside this file as `MOD-03-lake-roaring.md`. Byte order, totalOrder and bit order come from the [Common contract](COMMON-CONTRACT.md).

## Row batches

Streams yield batches and the merger yields batches of the same shape: a tuple of eight items. All arrays are little-endian buffers.

| Index | Item | Content |
| --- | --- | --- |
| 0 | `row_count` | int `n`, 0 to 2^31 - 1 |
| 1 | `keys` | fixed-width keys: `n * 8` bytes; byte keys: the key bytes concatenated |
| 2 | `key_offsets` | byte keys: `n + 1` uint32 values, first 0, non-decreasing, last equal to `len(keys)`; fixed-width keys: `None` |
| 3 | `commit_seq` | `n` uint64 commit sequence numbers |
| 4 | `file_id` | `n` uint32 file IDs |
| 5 | `row_ordinal` | `n` uint64 row ordinals within the file |
| 6 | `payloads` | row payload bytes concatenated, or `None` |
| 7 | `payload_offsets` | `n + 1` uint32 values shaped like `key_offsets`, or `None` |

| Key type | Code | Order |
| --- | --- | --- |
| KEY_BYTES | 1 | lexicographic bytes |
| KEY_INT64 | 2 | signed |
| KEY_UINT64 | 3 | unsigned |
| KEY_FLOAT64 | 4 | totalOrder |

Composite keys use KEY_BYTES with an order-preserving encoding chosen by the caller.

## Semantics

- The **version** of a row is the tuple `(commit_seq, file_id, row_ordinal)`.
- A row is **deleted** when `delete_bitmaps` has an entry for its `file_id` and that bitmap contains its `row_ordinal`.
- **DEDUP_NONE (0):** every row that is not deleted is emitted.
- **KEEP_LAST (1):** for each distinct key, the row with the highest version is selected from all rows, deleted or not. It is emitted unless it is deleted; if it is deleted, nothing is emitted for that key.
- **Output order:** ascending key. Rows with equal keys are emitted in ascending version order, then by stream index.

In KEEP_LAST the newest version decides, so a delete of the newest version removes the key. Filtering deleted rows before choosing the winner would let an older version of a deleted key reappear.

## Python API

```python
class KWayMerger:
    def __init__(self, streams, key_type: int, delete_bitmaps=None, dedup_mode: int = 0, *,
                 max_batch_rows: int = 65536, max_delete_cardinality: int = 2**40)
    def __iter__(self) -> "KWayMerger"
    def __next__(self) -> tuple          # one output batch; StopIteration at the end
    def close(self) -> None
# streams: sequence of K iterators of batches
# delete_bitmaps: mapping of file_id -> buffer holding a 64-bit Portable Roaring bitmap
```

## Requirements

- **REQ-KMG-001:** `KWayMerger` shall accept `1 <= K <= 4096` streams, each yielding batches whose rows are in non-decreasing key order across the whole stream. IF `K` is out of range, or `key_type` or `dedup_mode` is unknown, THEN the constructor shall raise `ValueError`.
- **REQ-KMG-002:** WHERE `dedup_mode` is DEDUP_NONE, the merger shall discard deleted rows inside C before comparing keys, and shall emit every other row.
- **REQ-KMG-003:** WHERE `dedup_mode` is KEEP_LAST, WHEN several rows share a key, the merger shall select the row with the highest version among all of them, emit it if it is not deleted, and emit no row for that key if it is deleted.
- **REQ-KMG-004:** IF a stream yields a row whose key is less than the previous row from the same stream, deleted rows included, THEN the merger shall raise `ValueError` (`ERR_UNSORTED_INPUT_STREAM`) and close.
- **REQ-KMG-005:** The merger shall accept delete sets only as 64-bit Portable Roaring bytes. It shall validate each one once in the constructor against MOD-03 REQ-ROR-005, using `max_delete_cardinality` as the ceiling, and shall answer membership from the serialised bytes without linking `lake-roaring`. IF a bitmap is invalid THEN the constructor shall raise `ValueError`.
- **REQ-KMG-006:** IF a batch is not an 8-tuple, has array lengths inconsistent with `row_count`, has offsets that decrease or point outside their data, or disagrees with earlier batches on whether payloads are present, THEN the merger shall raise `ValueError` (`ERR_KMG_BAD_BATCH`) and close. Batches with `row_count` 0 shall be skipped.
- **REQ-KMG-007:** The merger shall hold at most one input batch per stream, one output batch and one KEEP_LAST candidate row at any time. Each output batch shall hold at most `max_batch_rows` rows and less than 2^32 bytes of keys and of payloads.
- **REQ-KMG-008:** The merger shall call `next()` on input iterators with the thread state attached, and shall run the merge loop between refills with the thread state released. Input batches shall stay pinned until fully consumed.
- **REQ-KMG-009:** Output batches shall be self-contained copies that alias no input buffer.
- **REQ-KMG-010:** The output shall be ordered as defined under Semantics and shall be identical for identical inputs, whatever the batch boundaries of the inputs.
- **REQ-KMG-011:** IF an input iterator raises, THEN the merger shall propagate that exception unchanged and close. After closing, `__next__` shall raise `RuntimeError` (`ERR_KMG_CLOSED`); a call into the merger from one of its own input iterators shall raise `RuntimeError` (`ERR_KMG_REENTRANT`) rather than deadlock; after normal exhaustion it shall keep raising `StopIteration`.

## Acceptance cases

| Case | Input | Expected output |
| --- | --- | --- |
| Plain merge | stream A keys 1, 3; stream B keys 2, 3; DEDUP_NONE | 1, 2, 3 (A), 3 (B) when A's version is lower |
| Newest wins | key 7 at commit 1 in file 1 and commit 2 in file 2; KEEP_LAST | the commit 2 row only |
| Delete of the newest | as above, with file 2's row deleted; KEEP_LAST | no row for key 7 |
| Delete of an older version | as above, with file 1's row deleted instead; KEEP_LAST | the commit 2 row |
| Same data, DEDUP_NONE | key 7 in both files, file 2's row deleted | the commit 1 row |
| Unsorted stream | a stream yielding keys 5 then 4 | `ValueError` with `ERR_UNSORTED_INPUT_STREAM` |

## Notes for implementers

- Memory is proportional to `K` times the input batch size, not to the data volume.
- A loser tree or binary heap over stream heads meets REQ-KMG-007. The comparator is key, then version, then stream index.
- Streams should order equal keys by version. The merger does not require it; it only guarantees key order and the stated tie-break between stream heads.
