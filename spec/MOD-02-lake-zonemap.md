# MOD-02 `lake-zonemap`: zone maps and manifest pruning

`lake-zonemap` stores the min, max and null statistics of one column of one unit in 48 bytes, and decides from those bytes whether the unit can contain a match.

Tier 1. A unit is one S3 object or one row group. The module depends on no other module; it uses the logical-type mapping and predicate semantics of the [Common contract](COMMON-CONTRACT.md).

## Entry layout (48 bytes)

| Offset | Size | Field | Rule |
| --- | --- | --- | --- |
| 0 | 4 B | `field_id` | uint32 column ID |
| 4 | 1 B | `physical_type` | 1 INT64, 2 UINT64, 3 FLOAT64, 4 BYTES16, 5 BOOL |
| 5 | 1 B | `flags` | bit 0 HAS_NULLS, bit 1 ALL_NULLS, bit 2 HAS_NAN, bit 3 ALL_NAN, bit 4 MIN_TRUNCATED, bit 5 MAX_TRUNCATED, bits 6 to 7 zero |
| 6 | 2 B | `reserved` | zero |
| 8 | 4 B | `row_count` | uint32 rows in the unit |
| 12 | 4 B | `null_count` | uint32 null rows |
| 16 | 16 B | `min_value` | 8-byte scalar in `[16, 24)` with `[24, 32)` zero, or a 16-byte prefix |
| 32 | 16 B | `max_value` | 8-byte scalar in `[32, 40)` with `[40, 48)` zero, or a 16-byte prefix |

### Field rules

- An **ordinary value** is a value that is neither null nor NaN. A unit is **bounded** when it holds at least one ordinary value.
- HAS_NULLS is set exactly when `null_count > 0`. ALL_NULLS is set exactly when `row_count > 0` and `null_count == row_count`.
- HAS_NAN is set exactly when at least one non-null value is NaN. ALL_NAN is set exactly when HAS_NAN is set and no ordinary value exists. Both are zero for non-float types.
- An unbounded unit stores sixteen zero bytes in `min_value` and `max_value`; evaluators never read them.
- Scalars: INT64 is two's complement, UINT64 is unsigned, FLOAT64 is the IEEE bit pattern, BOOL is 0 or 1 as a uint64.
- FLOAT64 bounds are the least and greatest ordinary values under totalOrder. Infinities are ordinary values. -0.0 sorts below +0.0.
- BYTES16: let `K(x)` be the first 16 bytes of `x`, right-padded with `0x00`. `min_value` is `K` of the smallest value and `max_value` is `K` of the largest. MIN_TRUNCATED or MAX_TRUNCATED is set when that source value was longer than 16 bytes. Both flags are zero for other types.

## Results and operators

| Result | Code | Meaning |
| --- | --- | --- |
| PRUNE_SKIP | 0 | No row of the unit can satisfy the predicate |
| PRUNE_MAYBE | 1 | The unit must be read |
| PRUNE_ALL_MATCH | 2 | Every row of the unit satisfies the predicate |

Operators: EQ 1, NEQ 2, LT 3, LTE 4, GT 5, GTE 6, IS_NULL 7, IS_NOT_NULL 8, IN_SET 9, IS_NAN 10, IS_NOT_NAN 11.

## Decision tables

Notation: `n` is `row_count`, `z` is `null_count`, `c` is the literal, and **clean** means `z == 0` and HAS_NAN clear. Any row not covered by a SKIP or ALL_MATCH condition is MAYBE. A unit with `n == 0` is SKIP for every operator.

### Table A: operators without a literal

| Operator | SKIP when | ALL_MATCH when |
| --- | --- | --- |
| IS_NULL | `z == 0` | `z == n` |
| IS_NOT_NULL | `z == n` | `z == 0` |
| IS_NAN | HAS_NAN clear | ALL_NAN and `z == 0` |
| IS_NOT_NAN | unit not bounded | clean |

### Table B: INT64, UINT64, FLOAT64 and BOOL on a bounded unit

| Operator | SKIP when | ALL_MATCH when |
| --- | --- | --- |
| EQ | `c < min` or `c > max` | `min == max == c` and clean |
| NEQ | `min == max == c` and HAS_NAN clear | (`c < min` or `c > max`) and `z == 0` |
| LT | `min >= c` | `max < c` and clean |
| LTE | `min > c` | `max <= c` and clean |
| GT | `max <= c` | `min > c` and clean |
| GTE | `max < c` | `min >= c` and clean |
| IN_SET | every member is below `min` or above `max` | `min == max`, a member equals it, and clean |

Float comparisons in Table B are IEEE comparisons, so -0.0 equals +0.0. Integer literals outside the column's range compare as mathematical integers.

### Table C: BYTES16 on a bounded unit, with `k = K(c)`

| Operator | SKIP when | ALL_MATCH when |
| --- | --- | --- |
| EQ | `k < min_value` or `k > max_value` | never |
| NEQ | never | (`k < min_value` or `k > max_value`) and `z == 0` |
| LT, LTE | `k < min_value` | `max_value < k` and `z == 0` |
| GT, GTE | `max_value < k` | `min_value > k` and `z == 0` |
| IN_SET | every `K(member)` is below `min_value` or above `max_value` | never |

All Table C comparisons are between 16-byte strings. A tie between `k` and a bound always gives MAYBE.

### Table D: special cases

| Case | Result |
| --- | --- |
| Literal is `None`, any comparison | SKIP |
| IN_SET with no members after dropping `None` and NaN members | SKIP |
| Literal is NaN, operator NEQ | SKIP if `z == n`; ALL_MATCH if `z == 0`; else MAYBE |
| Literal is NaN, any other comparison | SKIP |
| Unit not bounded, operator NEQ | SKIP if ALL_NULLS; ALL_MATCH if `z == 0`; else MAYBE |
| Unit not bounded, any other comparison or IN_SET | SKIP |

## Batch pruning

- **Table layout.** `table_buf` holds `U * C` entries, unit by unit. Each unit has the same `C` entries in strictly ascending `field_id` order, and all `C` entries of a unit carry the same `row_count`.
- **Missing columns.** A column added after a unit was written is represented by a synthesised ALL_NULLS entry. A leaf whose `field_id` is not in the layout evaluates to MAYBE.
- **Predicate.** Nested tuples: `("leaf", field_id, op, literal)`, `("and", p1, ..., pn)`, `("or", p1, ..., pn)`, `("not", p)`. At most 64 levels deep and 4096 nodes.
- **Combination.** AND is SKIP if any child is SKIP, ALL_MATCH if all children are, else MAYBE. OR is ALL_MATCH if any child is, SKIP if all children are, else MAYBE. NOT maps ALL_MATCH to SKIP and everything else to MAYBE. A unit with `row_count == 0` is SKIP whatever the predicate.
- **Output.** `prune_batch` returns `ceil(U / 8)` bytes; bit `u`, LSB-first, is set when unit `u` is not SKIP; pad bits are zero. `prune_batch_states` returns `U` bytes holding 0, 1 or 2.

Planners get tighter results by pushing NOT down to the leaves before calling.

## Python API

```python
build_entry(field_id, physical_type, values, *, value_width=8, validity=None, row_count=None) -> bytes
build_entry_bytes(field_id, offsets, data, *, offset_width=4, validity=None) -> bytes
merge_entries(a, b) -> bytes
decode_entry(entry_buf) -> ZoneMapEntry
evaluate(entry_buf, op: int, literal=None) -> int
prune_batch(table_buf, columns_per_unit: int, predicate) -> bytes
prune_batch_states(table_buf, columns_per_unit: int, predicate) -> bytes
```

- `values` holds `n` little-endian values of `value_width` 4 or 8. Width 4 means int32, uint32 or float32 according to `physical_type`, widened as in the Common contract. For BOOL, `values` is a bit-packed bitmap and `row_count` is required.
- `offsets` holds `n + 1` non-decreasing integers of `offset_width` 4 or 8 that index `data`.
- `validity` is a bit-packed bitmap, or `None` when no row is null.

## Requirements

- **REQ-ZM-001:** WHEN building a FLOAT64 entry, the module shall take `min_value` and `max_value` over ordinary values by totalOrder, exclude NaN from the bounds, and set HAS_NAN and ALL_NAN as defined in the field rules.
- **REQ-ZM-002:** WHEN building a BYTES16 entry, the module shall store `K` of the lexicographically smallest and largest values and set MIN_TRUNCATED and MAX_TRUNCATED as defined in the field rules.
- **REQ-ZM-003:** WHEN `evaluate(entry_buf, op, literal)` is called, the module shall return the state given by Tables A to D for that entry, operator and literal.
- **REQ-ZM-004:** WHEN evaluating a BYTES16 entry, the module shall compare `K(literal)` with the stored prefixes and shall return PRUNE_MAYBE whenever `K(literal)` equals the bound that decides the result, whatever the truncation flags say.
- **REQ-ZM-005:** The module shall return PRUNE_ALL_MATCH for a comparison or IN_SET only when the unit holds no null and no NaN, except NEQ, where NaN rows match and only nulls prevent it.
- **REQ-ZM-006:** WHEN `prune_batch` or `prune_batch_states` is called, the module shall compile the predicate once, evaluate all units in a single C loop, and return the output defined under Batch pruning.
- **REQ-ZM-007 (soundness):** For every unit and predicate, PRUNE_SKIP shall imply that no row satisfies the predicate, and PRUNE_ALL_MATCH shall imply that every row does, under the Common contract predicate semantics.
- **REQ-ZM-008:** IF an entry has a `physical_type` outside 1 to 5, non-zero reserved bits or bytes, `null_count > row_count`, flags inconsistent with the counts, NaN flags on a non-float type, truncation flags on a non-BYTES16 type, a scalar with non-zero high bytes, a BOOL bound other than 0 or 1, non-zero bounds on an unbounded unit, or `min_value > max_value`, THEN the module shall raise `ValueError`.
- **REQ-ZM-009:** WHEN `merge_entries(a, b)` is called on two entries with the same `field_id` and `physical_type`, the module shall return the entry of the combined unit: summed counts, the lower minimum and higher maximum with their truncation flags, HAS_NAN as the OR of both, and ALL_NAN set when HAS_NAN is set and neither input is bounded. IF the IDs or types differ THEN it shall raise `ValueError`; IF a summed count exceeds 2^32 - 1 THEN it shall raise `OverflowError`.
- **REQ-ZM-010:** The module shall accept `int` literals for INT64 and UINT64, `float` for FLOAT64, `bool` for BOOL and buffers for BYTES16. IF a literal has another type, or IS_NAN or IS_NOT_NAN is applied to a non-float entry, THEN it shall raise `TypeError`.
- **REQ-ZM-011:** IF a builder input has a length inconsistent with its width or `row_count`, a validity bitmap shorter than `ceil(n / 8)` bytes, more than 2^32 - 1 rows, or offsets that decrease or point beyond `data`, THEN the module shall raise `ValueError`.
- **REQ-ZM-012:** IF `table_buf` is not `U * C * 48` bytes, a unit's `field_id` sequence differs from the first unit's or is not strictly ascending, or the predicate exceeds its depth or node limit or is malformed, THEN the module shall raise `ValueError`.

## Golden vectors

| Input | Entry (hex) |
| --- | --- |
| INT64, field 7, rows `[5, -3, null, 9]` | `07000000010100000400000001000000fdffffffffffffff000000000000000009000000000000000000000000000000` |
| FLOAT64, field 2, rows `[0.0, -0.0, NaN, 1.5]` | `0200000003040000040000000000000000000000000000800000000000000000000000000000f83f0000000000000000` |
| BYTES16, field 3, rows `["apple", "zebra-crossing-stripes"]` | `030000000420000002000000000000006170706c6500000000000000000000007a656272612d63726f7373696e672d73` |
| INT64, field 4, three null rows | `040000000103000003000000030000000000000000000000000000000000000000000000000000000000000000000000` |

Two behaviours every implementation must reproduce:

- A unit whose only value is the 3-byte string `61 62 00` has `max_value` equal to `K("ab")`. `GT "ab"` shall return PRUNE_MAYBE, because the stored value is greater than `"ab"`.
- A unit whose only value is `+0.0` shall not return PRUNE_SKIP for `EQ -0.0`.
