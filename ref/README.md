# Lake Kernel v1.0 reference models

Pure-Python models used to check the rules in the version 1.0 specifications before they were written down. They are executable versions of the wire layouts and decision rules, plus the randomised checks and the golden vectors quoted in the specifications.

They are a starting point for each team's CI gate 2 reference model and for the integration scenarios, not a finished product: they favour clarity over speed and do not cover every API in every module.

## Requirements

Python 3.13 or later, and for the checks:

```sh
pip install crc32c xxhash pyroaring
```

## Files

| File | Modules | What it models | What running it checks |
| --- | --- | --- | --- |
| `codec_ref.py` | MOD-01, MOD-04 | Frame encode and decode with the ten ordered checks; varint, ZigZag, bit packing; DELTA_OF_DELTA, FOR_BITPACK, RLE_BITPACK | Every truncation and single-bit flip of a frame is rejected; 4,000 codec round trips; prints the golden vectors |
| `zonemap_ref.py` | MOD-02 | Entry building and decision tables A to D | About 340,000 random units and predicates with no false SKIP and no false ALL_MATCH; reproduces the draft's BYTES16 false negative |
| `roaring_ref.py` | MOD-03 | Canonical Portable Roaring serialiser and strict parser, 32-bit and 64-bit | Byte-identical to CRoaring `run_optimize` output for 32-bit; mutually readable with CRoaring for 64-bit |
| `sketch_ref.py` | MOD-05 | HLL with Ertl's improved estimator; the pinned KLL algorithm; both wire layouts | Empirical HLL and KLL error against the acceptance thresholds (takes about four minutes) |
| `fst_ref.py` | MOD-06 | Canonical builder and in-place reader for the version 1 layout | 1,500 random key sets; corrupted buffers always end in `ValueError` |
| `s3_ref.py` | MOD-09, MOD-10, MOD-11 | Writer parts, directory and trailer; `parse_trailer` and `parse_directory`; range coalescing and splitting; the six-step compaction planner | 6,000 simulated objects; 20,000 coalescing plans; 5,000 planner inputs under shuffling |
| `vectors.py` | MOD-02, MOD-05 | Zone-map entry bytes and sketch golden values | Prints the golden vectors for those specifications |

MOD-07 (`lake-kmerge`) and MOD-08 (`lake-schema`) have no model here. Their acceptance cases are listed in their specifications.

## Running

```sh
python3 codec_ref.py
python3 zonemap_ref.py
python3 roaring_ref.py
python3 fst_ref.py
python3 s3_ref.py
python3 vectors.py
python3 sketch_ref.py      # slow
```

Each script exits with an assertion error if a rule is violated.

## Caveats

- `s3_ref.py` lets tests shrink the minimum part size and the part ceiling so the limits are reachable. The real limits are 5 MiB and 10,000.
- `fst_ref.py` builds the whole trie in memory and recurses. The C builder should work incrementally as the MOD-06 specification describes. Both must produce identical bytes.
- Where a model and a specification disagree, the specification is binding. Report the difference as an issue in this repository.
