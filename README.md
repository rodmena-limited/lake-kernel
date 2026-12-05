# lake-kernel

**Lake Kernel: the hub repository.** It holds the master copy of every specification, the design decisions that are still open, the reference models, and the cross-module integration tests.

Status: specification version 1.0 (5 December 2026). The specifications and reference models are here. The integration tests are not written yet; building them is this repository's job.

## What the lake kernel is

The lake kernel lets a Python program use a bucket of files in S3 as a set of database tables. Rows can be appended, changed and deleted, and a query downloads only the data it needs. It is 13 modules: two exist (`datashard` and the Bloom filter) and eleven are being built, each in its own repository. [spec/PROJECT.md](spec/PROJECT.md) explains what it is for and how the modules fit together.

## Why this repository exists

The eleven module teams build independently, and no module imports or links another. They still have to agree on three things, and none of those belongs to a single module team:

- **The shared rules.** Every module obeys the Common contract. Someone has to hold the master copy and issue changes to every team at once.
- **The open decisions.** Ten design choices in the specifications await the owner's confirmation.
- **The joins.** Modules meet at byte layouts. Only tests that run several modules together show that the write, read and maintenance paths work end to end.

This repository is the home for all three, and the kernel owner (the integrator) works here.

## What is here

| Path | Content | Status |
| --- | --- | --- |
| [spec/PROJECT.md](spec/PROJECT.md) | What the kernel is for, what people use it for, how the modules fit | Final for version 1.0 |
| [spec/COMMON-CONTRACT.md](spec/COMMON-CONTRACT.md) | Master copy of the rules every module obeys: system requirements, shared definitions, registries, CI gates, integration scenarios | Binding, version 1.0 |
| [spec/DECISIONS.md](spec/DECISIONS.md) | The ten open design decisions, each with the choice written into the specification and its alternative | **Open: needs the owner** |
| [spec/AUDIT.md](spec/AUDIT.md) | The 33 defects found in the draft specification and how each was resolved | Record |
| [spec/INTEGRATION.md](spec/INTEGRATION.md) | Test plan for the six cross-module scenarios | Plan; tests not written |
| `spec/MOD-01-lake-frame.md` to `spec/MOD-11-lake-s3writer.md` | Master copy of each module specification | Binding, version 1.0 |
| [ref/](ref/) | Pure-Python reference models used to check the specifications | Working; see [ref/README.md](ref/README.md) |

## The module repositories

Each repository below carries its own module specification, a copy of the Common contract and the project description, so its team can work without this one.

The order is by importance to a working system. The effort figures are rough estimates made from the size and difficulty of each specification, for one engineer experienced in C and CPython extensions, including tests and fuzzing. No code exists yet, so read them as relative sizes.

| # | Module | Repository | Why it ranks here | Effort (person-weeks) |
| --- | --- | --- | --- | --- |
| 1 | MOD-01 | [lake-frame](https://github.com/rodmena-limited/lake-frame) | Every stored byte sits inside a frame, and the writer depends on its header | about 2 |
| 2 | MOD-11 | [lake-s3writer](https://github.com/rodmena-limited/lake-s3writer) | Produces the S3 objects and the footer that readers use to find anything | about 3 |
| 3 | MOD-02 | [lake-zonemap](https://github.com/rodmena-limited/lake-zonemap) | Main source of skipped reads; a bug here silently drops rows from results | 3 to 4 |
| 4 | MOD-04 | [lake-codec](https://github.com/rodmena-limited/lake-codec) | Compresses integer and boolean columns, which sets storage cost | 3 to 4 |
| 5 | MOD-10 | [lake-s3coalesce](https://github.com/rodmena-limited/lake-s3coalesce) | Cuts the request count on every read | 1 to 1.5 |
| 6 | MOD-03 | [lake-roaring](https://github.com/rodmena-limited/lake-roaring) | Deletes; `lake-kmerge` reads its bytes | 2 to 3 on CRoaring, 6 to 8 from scratch |
| 7 | MOD-08 | [lake-schema](https://github.com/rodmena-limited/lake-schema) | Needed before the first schema change | 1 to 1.5 |
| 8 | MOD-07 | [lake-kmerge](https://github.com/rodmena-limited/lake-kmerge) | Upserts, deletes and compaction run through it; the hardest module | 5 to 6 |
| 9 | MOD-09 | [lake-compact](https://github.com/rodmena-limited/lake-compact) | Stops performance decaying over time | about 1 |
| 10 | MOD-05 | [lake-sketch](https://github.com/rodmena-limited/lake-sketch) | Planner statistics; nothing else waits on it | about 3 |
| 11 | MOD-06 | [lake-fst](https://github.com/rodmena-limited/lake-fst) | String dictionaries; an optimisation | about 4 |

The existing table layer is [DataShard](https://github.com/rodmena-limited/DataShard). The integration work in this repository is not included in the figures above.

## Where the modules depend on each other

The modules are independent to build and to test alone. They are coupled only at these points, and a change at any of them goes through this repository:

| Shared point | Defined in | Who must match it |
| --- | --- | --- |
| System requirements, checksums, varints, bit order, orderings | Common contract, sections 2 and 3 | Every module |
| Payload types, stream kinds, logical types, canonical hash bytes, predicate semantics | Common contract, section 4 | Every module that reads or writes them, the Bloom filter and `datashard` |
| Frame header layout | MOD-01 | `lake-frame` writes it; `lake-s3writer` validates it |
| 64-bit Portable Roaring layout and its validation list | MOD-03 | `lake-roaring` writes it; `lake-kmerge` parses it |
| Object footer: directory and trailer | MOD-11 | `lake-s3writer` writes and parses it; every reader depends on it |

## Open decisions

Ten design choices were written into the specifications without the owner's confirmation. Teams build to the specification as written and must not freeze fixtures that depend on an open decision. [spec/DECISIONS.md](spec/DECISIONS.md) has the full list; these three cost the most to change later and should be settled first:

- **D1** (`lake-kmerge`): deleting the newest version of a record hides its older versions.
- **D7** (`lake-fst`): the byte layout of the string dictionary is new, not an existing one.
- **D8** (`lake-s3writer`): the object footer has a 64-byte trailer and 32-byte directory entries.

## How a specification changes

1. Anyone who finds a gap or contradiction opens an issue here, with the requirement ID in the title (for example `REQ-FRM-005`).
2. The kernel owner decides. A change to a shared point is announced to every affected team before any module adopts it.
3. The master file under `spec/` is updated and its version number raised.
4. The whole file replaces the copy in each affected module repository. Module teams never patch their copies locally.

## Work to do in this repository

- Name the kernel owner.
- Close the ten open decisions.
- Build the integration tests described in [spec/INTEGRATION.md](spec/INTEGRATION.md). The first scenario needs only `lake-zonemap`; the others become runnable as modules are finished.
- Keep the shared golden vectors that more than one module must reproduce.
- Choose a licence for the twelve repositories.

## Suggested layout

This layout is a suggestion, not a requirement.

```
spec/           master specifications (this is the source of truth)
ref/            pure-Python reference models
integration/    one test file per scenario, I-1 to I-6
fixtures/       golden vectors shared by more than one module
```
