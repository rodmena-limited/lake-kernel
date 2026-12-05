# Lake Kernel v1.0: open decisions

Ten design choices in the version 1.0 specifications were made by the specification author and have not been confirmed by the project owner. Each one is OPEN until the owner confirms it or picks the alternative.

## Why these exist

The draft specification was audited before hand-over and 33 defects were found ([AUDIT.md](AUDIT.md)). Most had one correct fix. In ten places the draft was silent, contradicted itself or produced wrong results, and more than one reasonable answer existed. A specification cannot leave a blank, so one answer was written in and the choice recorded here.

Until a decision is closed:

- Teams build to the specification as written.
- Teams do not freeze golden fixtures that depend on it.

## Summary

| ID | Question | Written into the specification | Alternative | Affects | Rework if changed later | Status |
| --- | --- | --- | --- | --- | --- | --- |
| D1 | When the newest version of a record is deleted, do its older versions stay hidden? | Yes. The newest version decides; if it is deleted, nothing is returned for that key | Remove deleted rows first, so writers must delete every older version themselves | `lake-kmerge`, write path | High | OPEN |
| D2 | How does the merger look up deleted rows when modules may not link each other? | It reads the bitmap bytes with its own read-only parser | Let `lake-kmerge` link the `lake-roaring` C library | `lake-kmerge`, `lake-roaring`, REQ-SYS-012 | Low | OPEN |
| D3 | How large can decimals be, and are nested columns allowed? | Decimals up to 18 digits; flat schemas only | 128-bit decimals (38 digits) and nested types | `lake-zonemap`, `lake-codec`, `lake-schema`, Common contract | Medium to high | OPEN |
| D4 | Which column types exist, and can a column be dropped? | Twelve types, including UINT32, UINT64, DATE and TIMESTAMP_MICROS; UINT32 can widen to UINT64; columns can be dropped | A smaller type set; no drop | `lake-schema`, `lake-zonemap`, Common contract | Medium | OPEN |
| D5 | How does the compaction planner score and group files? | Benefit is deleted bytes plus a fixed overhead per file merged away; files are packed by live bytes; grouping stays inside one level | Another scoring formula; packing by raw size; groups across levels | `lake-compact` | Low | OPEN |
| D6 | What happens when the rewrite budget runs out? | The task that crosses the budget is still included, then the plan ends | A strict cap that is never exceeded | `lake-compact` | Low | OPEN |
| D7 | What is the byte layout of the string dictionary? | A new layout defined in the MOD-06 specification | Adopt an existing layout such as the Rust `fst` crate's | `lake-fst` | High, for that module | OPEN |
| D8 | What does the footer of an S3 object look like? | A 64-byte trailer, and 32-byte directory entries that record `row_group` and `stream_kind` | The draft's 44-byte trailer with a leaner entry | `lake-s3writer`, every reader | High | OPEN |
| D9 | What happens when two threads use the same object at once? | The second call waits on a per-object lock | Raise `RuntimeError` on concurrent use | Every stateful module | Low | OPEN |
| D10 | Can a zone map on a text column give an exact answer for equality? | No. Only the first 16 bytes are kept, so EQ never returns ALL_MATCH and NEQ never returns SKIP | Store value lengths in the two reserved bytes, so short strings get exact answers | `lake-zonemap` | Low to medium | OPEN |

Suggested order for settling them: D1, D8 and D7 first, because they cost the most to change once code exists. Then D3 and D4, because they change the Common contract for several teams. The other five are local to one module or cheap to switch.

## D1: delete of the newest version (KEEP_LAST)

- **Draft:** deleted rows were discarded before the merge picked the newest version of each key (audit finding C4).
- **Problem:** deleting the newest version of a record brought an older version of the same record back into query results.
- **Written in:** in KEEP_LAST mode the newest version is chosen from all rows, deleted or not. If the winner is deleted, nothing is emitted for that key. See MOD-07, Semantics.
- **Alternative:** keep the draft rule. Every writer that deletes a record must then find and delete every older version of it in every file.
- **Trade-off:** the written rule makes one delete enough, which matters for erasure requests. The alternative keeps the merge simpler but moves the burden, and the risk of resurrected rows, to every writer.

## D2: how the merger reads delete bitmaps

- **Draft:** modules may not link each other, yet the merger must test rows against delete bitmaps (audit finding B1).
- **Written in:** `lake-kmerge` parses 64-bit Portable Roaring bytes itself and answers membership from the serialised bytes. See REQ-KMG-005 and MOD-03 REQ-ROR-005.
- **Alternative:** allow `lake-kmerge` to link the public C API of `lake-roaring`, as an exception to REQ-SYS-012.
- **Trade-off:** the written rule keeps every module independent, at the price of a second, read-only parser that must validate the same way as `lake-roaring`. The alternative removes that duplicate code but ties two teams' builds and releases together.

## D3: decimal width and nested types

- **Draft:** left open; no audit defect.
- **Written in:** DECIMAL precision is at most 18, stored as a 64-bit unscaled integer. Schemas are flat.
- **Alternative:** 128-bit decimals and nested types (structs, lists, maps).
- **Trade-off:** 18 digits fits the existing 64-bit codecs and zone maps with no new types. The alternative needs a new physical type in `lake-codec` and `lake-zonemap`, new rules in `lake-schema`, and a larger zone-map entry or a second entry kind.

## D4: logical types and dropping columns

- **Draft:** `logical_type` was never enumerated, and dropping a column was implied but not permitted (audit finding B7).
- **Written in:** the twelve logical types in the Common contract, section 4. UINT32 can widen to UINT64. A column can be dropped; its `field_id` is retired and never reused, which `last_assigned_field_id` enforces.
- **Alternative:** a smaller type set, for example without unsigned integers, or no drop.
- **Trade-off:** each extra type is a row in the Common contract that several modules must honour. Forbidding drop is simpler but leaves dead columns in every schema for good.

## D5: compaction scoring and grouping

- **Draft:** `deleted_bytes` and `fragmentation_penalty` were undefined, and `level`, `min_key` and `max_key` were unused (audit finding B10).
- **Written in:** `reclaimable_bytes` is the sum of deleted bytes plus `(object count - 1) * per_object_overhead_bytes`. Objects are packed by live bytes. Objects of different levels are never grouped. See MOD-09, Definitions and Planning procedure.
- **Alternative:** another penalty formula, packing by raw size, or groups that span levels.
- **Trade-off:** the written rules are simple and deterministic. They do not use key ranges, so the planner does not try to reduce key overlap between objects.

## D6: the task that crosses the rewrite budget

- **Draft:** left open; no audit defect.
- **Written in:** a task is emitted when the tasks before it total less than `max_total_rewrite_bytes`, so the task that crosses the budget is still emitted. See MOD-09, step 6.
- **Alternative:** a strict cap.
- **Trade-off:** with a strict cap, a single task larger than the budget would never run. With the written rule, one plan can exceed the budget by at most one task.

## D7: transducer wire layout

- **Draft:** the transducer had no wire layout, so fixtures could not be frozen (audit finding B6).
- **Written in:** the version 1 layout in MOD-06: a 32-byte header and nodes written children first, with a canonical construction so that two builders produce identical bytes.
- **Alternative:** adopt an existing layout, such as the one used by the Rust `fst` crate.
- **Trade-off:** the written layout is specified byte by byte in our own document and has a reference model. No existing tool reads it. An existing layout would be readable by existing tools, but the specification would then depend on another project's format.

## D8: object footer layout

- **Draft:** `footer_total_len` was `40 + index_bytes` while the trailer was 44 bytes, the directory had no checksum, and the directory entry layout was undefined (audit findings C8 and B4).
- **Written in:** a 64-byte trailer with a directory CRC and an exact digest range, and 32-byte directory entries that record `row_group` and `stream_kind`. See MOD-11, Object layout.
- **Alternative:** keep a 44-byte trailer, with the length error fixed, and a leaner entry.
- **Trade-off:** the written layout lets a reader verify the directory from one tail read and pick frames by row group and stream without another lookup. It costs 20 more bytes per object and a few more bytes per frame. Every reader depends on this layout, so it is the most expensive one to change after objects exist.

## D9: concurrent calls on one object

- **Draft:** concurrent calls on one object were not addressed, and the requirements assumed a GIL (audit finding S2).
- **Written in:** every stateful object holds a per-object lock for the whole of each method, so a second caller waits. See REQ-SYS-009.
- **Alternative:** raise `RuntimeError` when an object is used from two threads at once.
- **Trade-off:** waiting is what users of a thread-safe object expect, and it is safe on free-threaded builds. Raising exposes misuse sooner but turns a harmless overlap into a failure.

## D10: exact answers from text zone maps

- **Draft:** prefixes were zero-padded and a tie on the prefix could prune, which skipped units that held matching rows (audit finding C1).
- **Written in:** all BYTES16 comparisons use the padded 16-byte prefix and a tie never prunes. As a result EQ never returns ALL_MATCH and NEQ never returns SKIP. See MOD-02, Table C.
- **Alternative:** store the lengths of the minimum and maximum values in the two reserved bytes of the entry, so that values of 16 bytes or fewer can be compared exactly.
- **Trade-off:** the written rule is sound and simple. The alternative prunes better on short text columns such as status or country codes, with a more complex decision table.

## Closing a decision

The owner states "confirmed" or picks the alternative. The status in the summary table is then changed to CLOSED with the date. If the alternative is chosen, the affected master specification is revised, its version raised, and the new file issued to every affected module repository.
