# Lake Kernel v1.0: integration test plan

This plan describes the cross-module tests that the kernel owner builds in this repository. The scenarios and pass conditions come from the [Common contract](COMMON-CONTRACT.md), section 7, which is binding. The steps below are guidance on how to exercise them.

No integration test exists yet.

## Why these tests are needed

Each module passes its own tests alone. That does not show that bytes written by one module are accepted by another, or that a whole path gives the right rows. The six scenarios cover the write, read, prune, delete, evolve and compact paths end to end.

## Harness

- **Language:** Python tests that import the extension modules exactly as their repositories build them. Nothing is linked together in C.
- **Storage:** an in-memory object store. The modules perform no I/O, so the harness plays S3 with three operations: join uploaded parts in part-number order, answer `Range: bytes=a-b`, and answer the suffix form `bytes=-n`.
- **Oracle:** each scenario is checked against a pure-Python model built from the files in [`ref/`](../ref/).
- **Inputs:** randomised with fixed seeds. Include empty chunks, single rows, all-null chunks, NaN, -0.0, infinities and the extreme integer values.
- **Platforms:** x86_64 and aarch64, on the default and the free-threaded CPython build.

## When each scenario can start

| Scenario | Modules that must be finished |
| --- | --- |
| I-3 Prune | `lake-zonemap` |
| I-1 Write | `lake-codec`, `lake-frame`, `lake-s3writer` |
| I-2 Read | I-1, plus `lake-s3coalesce` |
| I-4 Delete | `lake-roaring`, `lake-kmerge` |
| I-5 Evolve | `lake-schema`, `lake-zonemap`, `lake-sketch`, the Bloom filter |
| I-6 Compact | `lake-compact`, `lake-kmerge`, `lake-s3writer` |

## I-1 Write

Modules: `lake-codec`, `lake-frame`, `lake-s3writer`.

1. Generate column chunks of int32, int64, uint32, uint64 and bool values, with and without nulls.
2. Encode each chunk with `lake_codec.encode`, using each of the three codecs.
3. Wrap each block in a frame of payload type CODEC with `lake_frame.encode_frame`. Wrap float columns and string heaps in RAW frames.
4. Feed the frames to `MultipartFramingWriter.append_frame` with their `field_id`, `row_count`, `row_group` and `stream_kind`. Collect parts with `poll_part`, call `finish`, and collect the remaining parts.
5. Join the parts in part-number order in the object store.

Pass condition: the object parses with `parse_trailer` and `parse_directory`; every frame verifies with `decode_frame`; every non-final part is exactly `part_size_bytes` long.

Also check: the object size and `object_xxh3_128` in the summary match the stored bytes, and `lake_frame.xxh3_128` over the frame region gives the same digest.

## I-2 Read

Modules: `lake-s3writer`, `lake-s3coalesce`, `lake-frame`, `lake-codec`.

1. Request the last 65,536 bytes of an object written in I-1 and call `parse_trailer`. When `directory_in_tail` is false, fetch the directory range with a second request. Call `parse_directory`.
2. Choose a random subset of columns and row groups. Turn the chosen directory entries into spans and call `coalesce_ranges`.
3. Fetch each coalesced range from the object store and call `split_response` with the body and its `Content-Range`.
4. Decode each slice with `decode_frame`, then `lake_codec.decode`.

Pass condition: the decoded values equal the values written in I-1.

Also check: a truncated body, a body for the wrong range and a whole-object reply are all rejected rather than sliced.

## I-3 Prune

Module: `lake-zonemap`.

1. Build zone-map entries from the same chunks as I-1, plus float and byte-string chunks, with `build_entry` and `build_entry_bytes`.
2. Generate random predicates over every operator and literal type, including `None`, NaN and -0.0 literals.
3. Evaluate each predicate against each entry, and against tables of entries with `prune_batch`.
4. Evaluate the same predicate row by row in Python.

Pass condition: no unit reported SKIP holds a matching row, and no unit reported ALL_MATCH holds a non-matching row.

## I-4 Delete

Modules: `lake-roaring`, `lake-kmerge`.

1. Build random 64-bit delete sets per `file_id` and serialise them with `Roaring64.serialize`.
2. Load the same bytes in CRoaring and compare the members.
3. Build sorted input streams for each of the four key types. Run `KWayMerger` with the delete bitmaps in DEDUP_NONE and in KEEP_LAST mode, with varied batch boundaries.
4. Compute the expected output in Python from the rules in MOD-07, Semantics.

Pass condition: the output equals the model, and the same bitmap bytes load in CRoaring.

Also check: the six acceptance cases in MOD-07, and that corrupted bitmap bytes make the `KWayMerger` constructor raise `ValueError`.

## I-5 Evolve

Modules: `lake-schema`, `lake-zonemap`, `lake-sketch`, the Bloom filter.

1. Under schema version 1, with an INT32 column, write objects and build their zone-map entries, HLL sketches and Bloom filters. Statistics and hashes use the widened forms in the Common contract, section 4.
2. Create schema version 2: widen the column to INT64 and add a nullable column. Check it with `validate_evolution`.
3. Call `build_projection` with the new schema as reader and the old schema as file. Expect a widening cast for the old column and a null fill for the new one.
4. Write new objects under version 2, including values outside the INT32 range. Merge old and new sketches.
5. Query old and new objects with INT64 literals.

Pass condition: old zone maps, Bloom filters and sketches still answer correctly. No old Bloom filter gives a false negative for a value it holds, and a value present before and after the change is counted once.

## I-6 Compact

Modules: `lake-compact`, `lake-kmerge`, `lake-s3writer`.

1. Write a partition of many small objects, some with deleted rows, using the I-1 path.
2. Describe them to `plan_compaction` under a policy with a rewrite budget.
3. For each task, read the member objects with the I-2 path, merge them with `KWayMerger` and their delete bitmaps, and write the result with the I-1 path.

Pass condition: the output rows equal the live rows of the inputs, in key order.

Also check: the plan is identical when the input descriptors are shuffled.

## Shared fixtures

Vectors that more than one module must reproduce live in this repository, so there is one source for them:

- The CRC-32C and XXH3 vectors in the Common contract, section 3.
- The frame golden vectors in MOD-01, which `lake-s3writer` must accept.
- The 64-bit Roaring golden vectors in MOD-03, which `lake-kmerge` must parse.
- The object golden vector in MOD-11.

## Gaps to be aware of

- **`lake-fst` is in no scenario.** Its own four gates are its acceptance. If dictionary encoding joins the write path, a scenario is added by amending the Common contract.
- **`lake-kmerge` and `lake-schema` have no reference model.** The models for I-4, I-5 and I-6 have to be written from their specifications.
- **The manifest format is not specified.** The scenarios keep zone maps, filters and sketches in test-local structures. Where they are stored in a real table belongs to `datashard` and the integrator.
- **Performance is not tested here.** The scenarios check correctness only.
