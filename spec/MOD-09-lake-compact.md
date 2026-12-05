# MOD-09 `lake-compact`: deterministic compaction planner

`lake-compact` turns a list of object descriptors into an ordered, budget-limited list of compaction tasks. It never reads or writes data.

Tier 3. It depends on no other module. The caller invokes it once per table partition and executes the tasks with MOD-07 and MOD-11. The [Common contract](COMMON-CONTRACT.md) applies in full.

## Descriptors

```python
ObjectDescriptor = (object_key: str, size_bytes: int, row_count: int, deleted_rows: int,
                    min_key: bytes, max_key: bytes, level: int)
CompactionPolicy = (target_size_bytes: int, min_group_size: int, max_group_size: int,
                    delete_ratio_threshold: float, max_total_rewrite_bytes: int,
                    per_object_overhead_bytes: int)
CompactionTask   = (kind: int, level: int, object_keys: tuple[str, ...], input_bytes: int,
                    live_bytes: int, reclaimable_bytes: int, min_key: bytes, max_key: bytes)
```

Task kinds: MERGE is 1 and TOMBSTONE_REWRITE is 2.

## Definitions

For an object `o` and the policy:

- `deleted_bytes(o)` is `floor(size_bytes * deleted_rows / row_count)`, or 0 when `row_count` is 0, computed with a 128-bit intermediate.
- `live_bytes(o)` is `size_bytes - deleted_bytes(o)`: the expected size of the object once its deleted rows are gone.
- `o` is **small** when `2 * size_bytes < target_size_bytes`.
- `o` is **tombstoned** when `float64(deleted_rows) / float64(max(row_count, 1)) >= delete_ratio_threshold`.
- `o` is **eligible** when it is small or tombstoned.
- For a task, `input_bytes` is the sum of `size_bytes`, `live_bytes` is the sum of `live_bytes(o)`, and `reclaimable_bytes` is the sum of `deleted_bytes(o)` plus `(object count - 1) * per_object_overhead_bytes`.

`per_object_overhead_bytes` prices the read cost of one extra object in bytes, so that merging many small files competes fairly with removing dead rows. 4 MiB is a reasonable starting value.

## Planning procedure

1. **Filter.** Keep the eligible objects.
2. **Split by level.** Objects of different `level` are never grouped. Steps 3 and 4 run per level, lowest level first.
3. **Pack.** Sort the level's objects by `live_bytes` descending, then `object_key` ascending. Take them in that order. Place each in the first bin, in creation order, where the bin's `live_bytes` plus the object's is at most `target_size_bytes` and the bin holds fewer than `max_group_size` objects. If no bin fits, open a new bin with the object.
4. **Form tasks.** A bin with at least `min_group_size` objects becomes one MERGE task. In any other bin, each tombstoned object becomes its own TOMBSTONE_REWRITE task and the remaining objects are left alone.
5. **Order.** Sort all tasks by `reclaimable_bytes` descending, then by their first `object_key` ascending. Keys inside a task are in ascending order.
6. **Budget.** Walk the ordered tasks. A task is emitted when the `input_bytes` of the tasks emitted before it total less than `max_total_rewrite_bytes`. The first task that fails this test ends the plan.

Object keys compare as UTF-8 byte strings. A task's `min_key` and `max_key` are the lowest and highest of its members' keys; they are reported for the caller and play no part in grouping.

## Python API

```python
plan_compaction(objects, policy) -> tuple[CompactionTask, ...]
classify(obj, policy) -> tuple[bool, bool]      # (small, tombstoned)
```

## Requirements

- **REQ-CMP-001:** `plan_compaction(objects, policy)` shall accept the descriptors above. IF two objects share an `object_key`; a size or count is negative; `size_bytes` exceeds 2^63 - 1; `row_count` exceeds 2^53; `deleted_rows` exceeds `row_count`; `level` is outside 0 to 255; `min_key` is greater than `max_key`; `target_size_bytes` or `max_total_rewrite_bytes` is not positive; the group sizes do not satisfy `2 <= min_group_size <= max_group_size`; `delete_ratio_threshold` is not a finite number in `(0, 1]`; or `per_object_overhead_bytes` is negative, THEN the module shall raise `ValueError` and return no plan.
- **REQ-CMP-002:** The module shall treat an object as eligible exactly when it is small or tombstoned as defined above.
- **REQ-CMP-003:** The module shall group eligible objects by the Split and Pack steps: first-fit decreasing on `live_bytes`, per level, with the capacity and count limits stated there.
- **REQ-CMP-004:** The module shall form tasks by the Form tasks step. A MERGE task shall hold between `min_group_size` and `max_group_size` objects with `live_bytes` at most `target_size_bytes`. A TOMBSTONE_REWRITE task shall hold exactly one tombstoned object.
- **REQ-CMP-005:** The module shall order tasks by the Order step and truncate the plan by the Budget step. Emitted `input_bytes` can exceed `max_total_rewrite_bytes` by less than one task.
- **REQ-CMP-006:** Each object shall appear in at most one task.
- **REQ-CMP-007:** The plan shall depend only on the set of objects and the policy, not on the order of `objects`. All arithmetic shall be integer arithmetic except the single ratio comparison in the tombstoned test, which shall be one IEEE double division followed by one comparison.
- **REQ-CMP-008:** IF any sum of sizes overflows 2^63 - 1 THEN the module shall raise `OverflowError`.

## Acceptance cases

Policy for all cases: target 512 MiB, group size 2 to 10, threshold 0.3, budget 10 GiB, overhead 4 MiB.

| Objects (one level) | Plan |
| --- | --- |
| three of 100 MiB, no deletes | one MERGE of all three; `input_bytes` 300 MiB; `reclaimable_bytes` 8 MiB |
| one of 100 MiB, no deletes | empty: a lone small object is below `min_group_size` |
| one of 2 GiB with half its rows deleted | one TOMBSTONE_REWRITE; `live_bytes` 1 GiB; `reclaimable_bytes` 1 GiB |
| one of 600 MiB, no deletes | empty: not eligible |
| two of 200 MiB on level 0 and two of 200 MiB on level 1 | two MERGE tasks, one per level |
| four of 200 MiB, no deletes | two MERGE tasks of two objects each: a third object would exceed the target |

A shuffle test is part of gate 2: any permutation of `objects` shall give an identical plan.

## Notes

- First-fit decreasing is a heuristic, not an optimal packing. It is chosen because it is fast and its result is fully determined.
- Packing by `live_bytes` sizes each output near the target after dead rows are dropped. Packing by raw size would produce undersized outputs that become eligible again.
