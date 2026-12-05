# MOD-06 `lake-fst`: immutable finite state transducer

`lake-fst` compiles a sorted list of byte-string keys with uint64 values into one immutable buffer, then answers exact lookups and prefix scans directly on that buffer.

Tier 3. It depends on no other module. Its buffers travel in MOD-01 frames of payload type FST. Typical use is a string dictionary: key to dictionary ID. Varints and byte order are defined in the [Common contract](COMMON-CONTRACT.md), section 3.

## Wire layout

The buffer is a 32-byte header followed by nodes. Children are always written before their parents, so every transition points to a lower offset and the root is the last node.

### Header (32 bytes)

| Offset | Size | Field | Rule |
| --- | --- | --- | --- |
| 0 | 4 B | `magic` | ASCII `LFST` (uint32 `0x5453464C`) |
| 4 | 1 B | `version` | `0x01` |
| 5 | 1 B | `flags` | zero |
| 6 | 2 B | `reserved` | zero |
| 8 | 8 B | `key_count` | uint64 number of keys |
| 16 | 8 B | `root_offset` | uint64 offset of the root node, at least 32 |
| 24 | 4 B | `max_key_length` | uint32 length in bytes of the longest key |
| 28 | 4 B | `reserved` | zero |

### Node at offset `o`

| Field | Size | Rule |
| --- | --- | --- |
| `ctrl` | 1 B | bit 0 FINAL; bits 1 to 3 hold `tw - 1`, zero when the node has no transition; bits 4 to 7 hold `ow`, 0 to 8 |
| `ntrans` | varint | number of transitions, 0 to 256 |
| `final_output` | `ow` B | present only when FINAL is set |
| `labels` | `ntrans` B | one byte per transition, strictly ascending |
| `outputs` | `ntrans * ow` B | one unsigned integer of `ow` bytes per transition |
| `deltas` | `ntrans * tw` B | one unsigned integer of `tw` bytes per transition; the child is at `o - delta` |

The value of a key is the sum of the transition outputs on its path plus the `final_output` of the node where it ends. A key is present only if that node is FINAL.

### Canonical construction

These rules fix the bytes for a given key set, so every builder produces the same buffer.

1. **Outputs move towards the root.** Let `E` be the sum already emitted on the path to a node: 0 at the root, and the smallest value among the keys below it for any other node. A transition's output is the smallest value among keys below that transition, minus `E`. A FINAL node's `final_output` is its key's value minus `E`.
2. **Equivalent nodes are stored once.** Two nodes are equivalent when they agree on FINAL, `final_output` and the full list of label, output and child.
3. **Order.** Nodes are written in post-order over the key trie, children in ascending label order. A node equivalent to one already written reuses it. The root is written last and the buffer ends with it.
4. **Widths.** `ow` is the fewest bytes that hold the node's largest output, 0 when all are zero. `tw` is the fewest bytes that hold its largest delta.

A builder fed sorted keys can do this incrementally: when a key arrives, it finalises the nodes of the previous key below their common prefix.

## Python API

```python
class FSTBuilder(max_key_length: int = 65535):
    def add(self, key, value: int) -> None
    def finish(self) -> bytes

class FSTReader(buf, max_key_length: int = 65535):
    def get(self, key) -> int | None
    def __contains__(self, key) -> bool
    def __len__(self) -> int                           # key_count
    def range_prefix(self, prefix) -> Iterator[tuple[bytes, int]]
    def validate(self) -> None
```

## Requirements

- **REQ-FST-001:** `FSTBuilder` shall accept keys in strictly ascending lexicographic byte order and `finish()` shall return the canonical buffer defined above. The empty key is allowed.
- **REQ-FST-002:** IF a key passed to `add` is less than or equal to the previous key THEN the builder shall raise `ValueError` at once and stay usable with its state unchanged.
- **REQ-FST-003:** IF `value` is outside `[0, 2^64 - 1]` THEN `add` shall raise `OverflowError`. IF `len(key)` exceeds `max_key_length` THEN it shall raise `ValueError`. IF `add` or `finish` is called after `finish` THEN it shall raise `RuntimeError`.
- **REQ-FST-004:** `FSTReader` shall traverse the caller's buffer in place. `get` shall allocate no heap memory. A `range_prefix` iterator shall allocate once, a stack bounded by `max_key_length`.
- **REQ-FST-005:** `get(key)` shall run in time proportional to `len(key)`, using binary search over each node's labels, and return the key's value or `None`. `range_prefix(prefix)` shall yield every key that starts with `prefix`, with its value, in ascending lexicographic order.
- **REQ-FST-006:** IF the header has a wrong magic or version, non-zero flags or reserved fields, a `root_offset` outside `[32, len(buf))`, a `max_key_length` above the reader's limit, or a root node that does not end exactly at `len(buf)`, THEN the constructor shall raise `ValueError`.
- **REQ-FST-007:** IF traversal meets a node that extends beyond the buffer, an `ow` above 8, an `ntrans` above 256, a non-zero `tw` field on a node without transitions, a delta of zero, a child offset below 32, labels that are not strictly ascending, an output sum above 2^64 - 1, a depth above `max_key_length`, or more yielded entries than `key_count`, THEN the reader shall stop and raise `ValueError`.
- **REQ-FST-008:** Every transition shall point to a strictly lower offset. Traversal therefore terminates on any input, including corrupt buffers.
- **REQ-FST-009:** `validate()` shall visit every node reachable from the root once, apply all checks of REQ-FST-007, and confirm that the number of keys equals `key_count` and the longest key equals `max_key_length`.
- **REQ-FST-010:** The reader shall keep its buffer pinned for its lifetime, and each iterator shall keep its reader alive.

## Golden vectors

| Keys | Buffer (hex) |
| --- | --- |
| none | `4c465354010000000000000000000000200000000000000000000000000000000000` |
| `feb` = 28, `jan` = 31, `mar` = 31 | `4c4653540100000003000000000000003a0000000000000003000000000000000100000162020001650400016e0a0001610400017212000161041003666a6d1c1f1f140c04` |

The second buffer is 69 bytes and holds 8 nodes; the final node of all three keys is shared. The first node after the header is `01 00`: FINAL, no transitions, output 0.

## Scope note

The module maps keys to values only. Turning a dictionary ID back into its string needs a separate offsets-and-heap layout or a full scan; that reverse lookup is outside version 1.
