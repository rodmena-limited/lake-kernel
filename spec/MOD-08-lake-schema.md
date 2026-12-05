# MOD-08 `lake-schema`: field-ID schema evolution validator

`lake-schema` decides whether a schema change is safe for every object already written, and builds the plan for reading an old object under a newer schema.

Tier 2. It depends on no other module. Columns are identified by an immutable integer `field_id`, never by name or position. Logical type codes come from the [Common contract](COMMON-CONTRACT.md), section 4.

## Descriptors

Schemas cross the module boundary as plain tuples. Storing them is the catalog's job.

```python
Column = (field_id: int, name: str, logical_type: int, nullable: bool, precision: int, scale: int)
Schema = (last_assigned_field_id: int, columns: Sequence[Column])
```

- `last_assigned_field_id` is the highest `field_id` ever used by the table, including dropped columns. It only grows.
- `precision` and `scale` are 0 for every type except DECIMAL.
- Version 1 schemas are flat. Column order carries no meaning.

## Permitted changes

| Change | Condition |
| --- | --- |
| Add a column | `field_id` is greater than the old `last_assigned_field_id`, and the column is nullable |
| Drop a column | none; the `field_id` is retired and can never return |
| Rename a column | `field_id` unchanged; the new name is unique in the new schema |
| Reorder columns | none |
| Widen a type | INT32 to INT64, UINT32 to UINT64, FLOAT32 to FLOAT64, or DECIMAL(p1, s) to DECIMAL(p2, s) with `p2 >= p1` |
| Relax nullability | `nullable` goes from false to true |

One column may be renamed, widened and relaxed in the same step. Every other change to a surviving column is rejected.

## Projection

`build_projection` returns one entry per reader column, in reader order.

| Action | Code | Entry | When |
| --- | --- | --- | --- |
| READ_CAST | 1 | `(field_id, 1, file_column_index, cast_op)` | the column exists in the file |
| FILL_NULL | 2 | `(field_id, 2, None, None)` | the column is absent from the file |

| `cast_op` | Code | Effect |
| --- | --- | --- |
| CAST_NONE | 0 | values are used as stored |
| CAST_INT32_TO_INT64 | 1 | sign-extend |
| CAST_UINT32_TO_UINT64 | 2 | zero-extend |
| CAST_FLOAT32_TO_FLOAT64 | 3 | exact widening |
| CAST_DECIMAL_WIDEN | 4 | stored unscaled integer is unchanged; only the declared precision grows |

`file_column_index` is the position of the column in the file schema's `columns`.

## Python API

```python
validate_schema(schema) -> None
validate_evolution(old_schema, new_schema) -> None
build_projection(reader_schema, file_schema) -> tuple[tuple, ...]
```

## Requirements

- **REQ-SCH-001:** A schema is valid when every `field_id` is in `[1, 2^32 - 1]` and unique; every name is a non-empty string of at most 255 UTF-8 bytes and unique by exact comparison; every `logical_type` is a code from the Common contract; `last_assigned_field_id` is at least every `field_id`; DECIMAL columns have `1 <= precision <= 18` and `0 <= scale <= precision`; other columns have precision and scale 0; and there are at most 65,535 columns. IF `validate_schema` is given a schema that breaks any of these THEN it shall raise `ValueError` listing every violation.
- **REQ-SCH-002:** WHEN `validate_evolution(old_schema, new_schema)` is called, the module shall accept the transition only if both schemas are valid, `new.last_assigned_field_id >= old.last_assigned_field_id`, and every difference is one of the permitted changes above.
- **REQ-SCH-003:** IF the transition is not acceptable THEN the module shall raise `ValueError` whose `.violations` attribute lists every `(field_id, code)` pair, sorted, using these codes: `ERR_SCH_ID_REUSED` for a new column whose `field_id` is not above the old `last_assigned_field_id`; `ERR_SCH_ADDED_NOT_NULLABLE`; `ERR_SCH_TYPE_CHANGE` for any type, precision or scale change that is not a permitted widening; `ERR_SCH_NULLABILITY_TIGHTENED`; `ERR_SCH_HIGH_WATER_MARK`, reported with `field_id` 0, when `last_assigned_field_id` decreases; and `ERR_SCH_INVALID_SCHEMA` for a schema that fails REQ-SCH-001.
- **REQ-SCH-004:** WHEN `build_projection(reader_schema, file_schema)` is called, the module shall return the entries defined under Projection, choosing `cast_op` from the file type and the reader type. File columns absent from the reader schema are ignored.
- **REQ-SCH-005:** IF, for any reader column, the file type cannot reach the reader type by identity or a permitted widening, the file column is nullable and the reader column is not, or the column is absent from the file and the reader column is not nullable, THEN `build_projection` shall raise `ValueError` listing every such `field_id`.
- **REQ-SCH-006:** All three functions shall be pure and deterministic and shall not modify their arguments. IF an argument is not shaped as a descriptor THEN they shall raise `TypeError`.

## Acceptance cases

| Old schema | New schema | Result |
| --- | --- | --- |
| last 2: `(1, a, INT32, not null)`, `(2, b, STRING, null)` | last 3: column 1 as INT64 named `a2`; column 2 unchanged; `(3, c, FLOAT64, null)` | accepted |
| same | last 2: column 1 only | accepted; `field_id` 2 is retired |
| last 3 after dropping 2 | last 3: a new column with `field_id` 2 | `ERR_SCH_ID_REUSED` for 2 |
| last 2 | last 3: `(3, c, INT64, not null)` | `ERR_SCH_ADDED_NOT_NULLABLE` for 3 |
| column 1 INT64 | column 1 INT32 | `ERR_SCH_TYPE_CHANGE` for 1 |
| column 5 DECIMAL(10, 2) | column 5 DECIMAL(12, 3) | `ERR_SCH_TYPE_CHANGE` for 5 |
| column 2 nullable | column 2 not nullable | `ERR_SCH_NULLABILITY_TIGHTENED` for 2 |

Projection example: reader `(1, a2, INT64)`, `(3, c, FLOAT64, null)` over a file with `(2, b, STRING)`, `(1, a, INT32)` gives `(1, 1, 1, 1)` and `(3, 2, None, None)`.

## Why old data stays readable

Because a retired `field_id` never returns, a chain of accepted steps lets any later schema read any earlier object. Statistics and filters survive widening because the Common contract stores zone-map bounds and hash inputs in the widened form.
