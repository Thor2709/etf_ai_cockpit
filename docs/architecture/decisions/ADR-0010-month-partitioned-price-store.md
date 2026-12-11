# ADR-0010 — Month-partitioned price store behind one manifest

**Status:** proposed

**Date:** 2026-12-11

## Context

The daily price store was one Parquet file, written twice by every commit:
`data/clean/prices.parquet` and `data/validated/prices/prices_daily.parquet`.
It holds 21.7 M rows for 4,266 instruments and is expected to grow to 140-240 M
rows (owner estimate).

The nightly job failed with `MemoryError` on 2026-12-01, 2026-12-04, 2026-12-07
and 2026-12-09. The refresh and about ten later stages each loaded the whole
store into pandas. One copy takes about 3 GB. The host has about 4 GB free. The
refresh also built merged copies and wrote the whole frame twice. Fewer copies
would not fix this: the store grows by a factor of 6 to 11, and a single load
already uses most of the free memory.

These rules apply to any new layout ([AGENTS.md](../../../AGENTS.md),
[ADR-0003](ADR-0003-point-in-time-evidence.md),
[ADR-0009](ADR-0009-forward-paper-path.md) contract C1):

- Per-bar stamps (`ingested_at`, `known_at`, `available_at`,
  `actions_evidenced`) and the revision rule stay as they are.
- Adjusted values stay as the provider sent them. No derived or zero-filled data.
- Point-in-time reads, provenance (raw audit copy, store identity in the run
  registry `dataset:prices`) and rollback to the previous generation stay.

Owner decisions of 2026-12-11:

1. Keep the provider's adjusted prices as fetched. A dividend or a split
   rewrites the full history of that instrument in the months it touches. There
   is no factor table.
2. Store monthly files behind one manifest.
3. Validation runs on the fetched instruments at each refresh, plus one full
   scan at migration. The scan is a one-time rollout step run per data root
   after the migration, not code in the migration (which checks dates only).
4. No commit writes the two legacy files any more.

## Decision

Store prices as a dataset directory next to the old path,
`data/validated/prices/prices_daily/`:

- One immutable part per calendar month, `<YYYY-MM>.<generation>.parquet`, with
  the rows of all instruments sorted by instrument and date.
- `manifest.json` lists the generation, the store digest, the total rows, the
  store schema (the one schema that every read casts to) and, for each month,
  its file, rows and sha256. The manifest write is the commit point.
  `manifest.previous.json` holds the manifest of the generation before, for
  rollback. A commit that changes no part writes no manifest and keeps the
  generation and the rollback point.
- Parts are sorted by instrument and written in row groups of 10,000 rows, so a
  read with an instrument filter skips the row groups of other instruments.
- `commit_price_import` has two modes. Whole-store mode (`replace_ids=None`):
  `result.data` is the complete new store. Delta mode (`replace_ids` given): the
  incoming rows upsert by (instrument, session), the stored rows of the
  instruments in `replace_ids` are replaced, and every other stored row stays.
  Only a month whose bytes change gets a new part.
- `load_prices` reads only the parts the manifest lists and pushes `columns`,
  `etf_ids`, `start` and `end` into the Parquet read. Readers pass the filters
  they need. A read with no matching row returns an empty frame with the
  requested columns.
- A cross-process writer lock covers commit, rollback and migration.
- `DataService.refresh_yfinance_data` commits a delta. It validates the fetched
  instruments, not the whole store.

The design record is [price-store.md](../price-store.md).

## Consequences

- Peak memory of the refresh follows the fetched rows and one month, not the
  store. Peak memory on the real store is not measured yet.
- A refresh that only adds new bars writes the parts of the months that hold
  them, normally the current month. A month whose rows come out byte-equal keeps
  its old part. A revised bar can also change the stamp of the next session, in
  a later month.
- A dividend or split rewrites every month in which that instrument has rows.
  Each such month is written whole, for all instruments in it. The size of this
  write amplification on the real store is not measured yet.
- The store digest comes from the manifest. It replaces the hash of the file
  bytes in the run registry and in the staged-batch binding. The digest
  identifies content: a rollback to a generation gives that generation's digest
  again.
- Rollback is a swap of two manifests. No data is copied. It reaches one
  generation back; a second rollback swaps forward again.
- Every commit stops writing the two legacy files. They stay on disk until the
  rollout removes them. Until then they are stale copies as of the migration,
  and a reader that opens them directly reads old data.
- Rollout needs a one-time migration of each data root and an update of the
  checkout that the scheduled tasks run.
- Known limits: a reader that makes more than one read can see two generations
  when a commit happens during its run (the paper price book reads its known
  instruments in one call and loads on first use only as the fallback);
  `load_prices` returns
  Python date objects, which take about 5 times the memory of the old
  dictionary-encoded read for each row; some readers still load the whole store
  (see [price-store.md](../price-store.md), section 14). The rollout steps,
  including the one full validation scan, are in section 15.

## Alternatives

- **One file with streamed writes.** The writer would need less memory. But every
  commit still rewrites all rows to change a few, the time per commit grows with
  the store, and a reader that needs one instrument or one month still has to
  filter a file that is laid out for neither. Rejected: it moves the memory
  problem from the writer to time and does not narrow the readers. Not measured.
- **Adjusted-price factor table with append-only bars.** Bars would be stored
  once and never rewritten. The adjusted price would be computed at read time
  from raw bars and a table of corporate actions. Rejected by owner decision 1:
  the adjusted price would become a value that the provider did not send, and
  it would need a second calculation path in every reader that uses
  `adjusted_close`. This conflicts with "adjusted values as fetched" and "one
  canonical path per financial calculation".
- **Month parts with a manifest (chosen).** It bounds the rows a commit touches
  to the months that change, lets readers skip months and instruments, keeps
  adjusted values as fetched and gives a single commit point and an exact
  rollback.

## Evidence and links

[Price store design record](../price-store.md),
[ADR-0004](ADR-0004-hybrid-local-persistence.md),
[ADR-0009](ADR-0009-forward-paper-path.md).
Code: `src/etf_cockpit/data/duckdb_store.py`,
`src/etf_cockpit/data/import_pipeline.py`,
`src/etf_cockpit/application/data_service.py`,
`src/etf_cockpit/core/versioning.py`.
Tests: `tests/test_price_store_partitions.py`,
`tests/test_price_store_readers.py`, `tests/test_price_store_atomic.py`,
`tests/application/test_incremental_price_refresh.py`.
