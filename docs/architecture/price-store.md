# Price store: month parts behind one manifest

**State:** PARTIALLY IMPLEMENTED. The code is on branch `perf/price-store-20261211`.
It is not merged and the branch commits are checkpoints that are not reviewed.
The state becomes VERIFIED CURRENT after review, merge and rollout (section 14).
Every statement describes the code of the branch at the time of writing. Decision record:
[ADR-0010](decisions/ADR-0010-month-partitioned-price-store.md).

Invariants: `execution_allowed=false`, no zero-fill, no derived prices, no
look-ahead, point-in-time evidence, provenance, one canonical path per
calculation.

## 1. Purpose and scope

The daily price store holds one row per instrument and session. This record
defines its layout, its commit and read protocols, and what callers must do.
It covers `src/etf_cockpit/data/duckdb_store.py` (layout, read path, migration,
writer lock), `src/etf_cockpit/data/import_pipeline.py` (commit, rollback,
stamps) and the price refresh in `src/etf_cockpit/application/data_service.py`.

The store replaces one Parquet file that two paths held
(`data/clean/prices.parquet` and `data/validated/prices/prices_daily.parquet`).
That file was read whole by the refresh and by about ten later nightly stages.
The nightly job failed with `MemoryError` on four nights (see the ADR).

## 2. Layout

The month store of a price path `P` is the directory `P` without its suffix. For
the default path `data/validated/prices/prices_daily.parquet` it is:

```text
data/validated/prices/prices_daily/
  manifest.json            committed generation (the commit point)
  manifest.previous.json   the generation before, for rollback
  2026-11.7.parquet        one part per month: <YYYY-MM>.<generation>.parquet
  2026-12.8.parquet
  writer.guard             sidecar file of the writer lock (never deleted)
  .migration/              spill files while a migration runs
```

`session_opens.parquet` stays in `data/validated/prices/`, outside the dataset
directory. Paths are built by `price_manifest_path`.

Each part holds all rows of one calendar month of `date`, for all instruments,
sorted by instrument and date, written in row groups of `PRICE_ROW_GROUP_ROWS`
(10,000) rows (`write_price_part`). Because a part is sorted by instrument, the
statistics of each row group let a read with an instrument filter skip the row
groups of other instruments. `date` is stored as a timestamp without a zone. A
part holds all columns of the frame, including the stamp columns.

The store has one schema, which the manifest records (section 3). It is the union
of the part schemas, with numeric promotion (int64 and double give double);
`date` is `timestamp[ns]` without a zone and `ingested_at`, `known_at` and
`available_at` are `timestamp[ns, tz=UTC]` (`price_store_schema`). An older part
can physically lack a column that a newer part has. Every read casts each part to
the manifest schema, so a missing column reads as nulls and each column has the
store's type, whichever parts the read touches. A stamp column that holds only
nulls in a part can be stored there as `timestamp[ns]` without a zone; readers
get the manifest type.

Parts are immutable. A part is never changed in place. A commit writes a new
file name, or keeps the old entry when the new bytes equal the old bytes.

## 3. Manifest

`manifest.json` is JSON with these keys (`price_manifest_payload`):

| Key | Content |
|---|---|
| `generation` | Integer. 1 after migration; each commit that changes a part and each rollback adds 1. |
| `digest` | sha256 over the lines `"<month> <sha256 of the part>\n"` in month order. |
| `rows` | Sum of the rows of all parts. |
| `months` | Object `YYYY-MM` -> `{file, rows, sha256}`, sorted by month. |
| `schema` | Always present: the store schema as a list of `[name, Arrow type]` pairs. An empty store keeps its columns here. |

`price_manifest_payload` raises `ValueError` if the schema has a column type that
the pairs cannot record. `stored_price_columns` and every read take the column
names and types from `schema` and open no part for it.

The digest identifies content, not time. A commit that changes no part keeps the
digest and the generation, and writes no manifest (section 4). A rollback to an
older content gives that content's digest again. The
digest is the store identity for the run registry (`dataset:prices` in
`core/versioning.py`), the `checksum` of the commit and the rollback records,
and the binding of a staged batch (section 11).

## 4. Commit protocol

`commit_price_import(result, replace_ids=None)` has two modes.

- **Whole-store mode** (`replace_ids=None`): `result.data` is the complete new
  store. A month that the rows lack is removed. Callers: `import_local_file`,
  the price import in `data/import_export.py`, `scripts/run_yfinance_analysis.py`
  and a forced sample reset in `initialise_store`. They replace the store with
  the rows they pass, as before.
- **Delta mode** (`replace_ids` is a collection of instrument ids): the incoming
  rows upsert by (instrument, session). The stored rows of the instruments in
  `replace_ids` are replaced by their incoming rows. Every other stored row
  stays. An empty collection is a pure upsert. Callers: the price refresh
  (`replace_ids` = the instruments it replaces), `universe_fetch.promote_staging`
  (empty collection: a pure upsert) and `scripts/acquire_sp500.py`
  `step_commit_prices` (`replace_ids` = the bound members, so each member's
  stored history is replaced and every other stored row stays).

Steps, in order:

1. Refuse the result if it did not load data. Raise `ValueError` if any row has
   no valid date (`require_price_dates`). Nothing is written yet.
2. Take the writer lock (section 9).
3. Migrate the single file at `clean_path` if the month store does not exist yet
   (`migrate_price_store_locked`, section 8).
4. Read the current manifest. The candidate generation is its generation plus 1,
   or 1.
5. Set `actions_evidenced` to False on every incoming row unless the provider is
   `yfinance` or `universe_fetch` (only a download that asked for actions is
   action evidence; `universe_fetch` promotes only staged rows whose actions its
   provider chain required, see `_validated_stage`).
6. Build the new months (`_commit_months`, below).
7. Decide whether the commit changes the store. It does if there was no manifest
   or the new months differ from the stored months (a month added, removed, or
   with a new entry).
   - If it changes the store, build the new manifest with the candidate
     generation. Its schema is the union (`price_store_schema`) of the stored
     schema, the schema of the stamped frame and the schemas of the parts this
     commit wrote.
   - If it changes no part (a no-change commit, for example an upsert of the same
     bars), keep the current manifest, digest and generation. No manifest is
     written.
8. Write the raw audit copy: a copy of the source file if the metadata names an
   existing file, else `result.data` as received, in `data/raw/prices/`. In delta
   mode this is the fetched batch, not the store. Every commit writes it, also a
   no-change commit.
9. Write the metadata record in `data/snapshots/prices/`.
   - Changing commit: one atomic group (`atomic_write_group`) with the metadata
     JSON, the previous manifest (the old manifest bytes) and the new manifest.
     All three or none become visible. This is the commit point. Then delete
     every `*.parquet` in the dataset directory that neither manifest lists
     (`_remove_unreferenced_parts`). A file that cannot be deleted (open on
     Windows) stays until the next commit.
   - No-change commit: only the metadata record is written. Both manifests stay
     as they are, nothing is deleted, and the rollback target stays.
10. Return `PriceImportCommit`. `clean_path` is the manifest, `previous_snapshot_path`
    the previous manifest (None if there is none), `checksum` the store digest,
    `rows` the total rows.

`_commit_months` works as follows. Only the incoming rows plus one stored month
and one stamped month are in memory.

1. Group the incoming rows by month.
2. Find the touched months. Whole-store mode: all months of the rows and all
   stored months. Delta mode: the months of the rows, plus every stored month in
   which an instrument of `replace_ids` has rows (a filtered read of the
   instrument column of each stored part).
3. Months before the first touched month keep their manifest entry.
4. Visit the other months in order. For a touched month:
   - Delta mode: the new rows of the month are the stored rows, minus the rows
     of the instruments in `replace_ids`, minus the rows with a key (instrument,
     session) that the delta holds, plus the delta rows of the month.
   - Whole-store mode: the new rows are the incoming rows of the month. A month
     without incoming rows is dropped.
   - Stamp the new rows against the stored month (the rule of
     `stamp_price_availability`). In delta mode only the rows of the affected
     instruments are stamped: those in `replace_ids`, those with delta rows in
     the month, and those whose carried last bar changed. The rows of all other
     instruments keep their stored stamps. This includes a stored duplicate key
     (instrument, session) of such an instrument: each of its rows keeps its own
     stamps (before commit 47642b16 the earlier row was restamped to the commit
     time).
   - Write the part (`write_price_part`: sorted by instrument and date, in row
     groups of `PRICE_ROW_GROUP_ROWS` rows). If the sha256 of the new bytes
     equals the stored entry, keep the old entry and write nothing. The bytes
     are those of `DataFrame.to_parquet`, converted in one thread. A pool of
     `_PART_WRITERS` (4) threads serialises, hashes, writes and checks the
     parts while the loop goes on to the next month. Up to 4 parts are in
     flight; when 4 are, the loop holds the next stamped month and waits for
     the oldest part. A part's bytes depend on its month alone, so the parts
     and the manifest do not depend on thread timing. A failed write stops the
     commit before the manifest group. The commit returns (raises) only after
     every part in flight has ended, under the writer lock. Parts already
     submitted (up to 3 more) may still be written; they are unreferenced
     until the next successful commit removes them. The check before the
     rename decodes every column of the written file with pyarrow. Writer
     memory (reviewer's estimate, not measured): about 120 MiB per writer for
     a month of 90,000 rows, about 480 MiB for 4.
   - A month that has no rows left is dropped from the manifest.
5. An untouched month after the first touched one (delta mode) is read for its
   instrument, date and `adjusted_close` columns only, to carry the last bar per
   instrument. See section 5.

## 5. Stamps across month boundaries

The C1 rule of [ADR-0009](decisions/ADR-0009-forward-paper-path.md) is unchanged,
and `stamp_price_availability` is its one implementation for both commit modes.
The function has two optional arguments, `stored_before` and `incoming_before`: the
last bar per instrument before the rows (id, date, `adjusted_close`), so that the
rows of one month get the session returns of the whole store.

- A new bar gets `ingested_at = known_at = retrieved_at` and `available_at =`
  the earlier of its session close (23:59:59 UTC) and `retrieved_at`.
- A revised bar gets `retrieved_at` for all three. A bar is revised when a value
  column changes (`open`, `high`, `low`, `close`, `volume`, `currency`,
  `is_adjusted`, `dividends`, `stock_splits`, `capital_gains`), or when its
  one-session `adjusted_close` return changes. A uniform change of the
  `adjusted_close` level, which keeps every return, is not a revision.
- An unchanged bar keeps its stored stamps. A stored `ingested_at` without
  `known_at` gives `known_at = ingested_at`. An incoming `actions_evidenced`
  True heals a stored False.

The one-session return of the first bar of a month needs the last bar of the
month before. `_commit_months` visits months in order and carries the last bar
per instrument (session and `adjusted_close`) of the old and of the new store
(`stored_before` and `incoming_before`). Rules:

- Before the first touched month the two stores are equal. A bar that is needed
  from there is read back month by month, newest first, only for the
  instruments that are stamped and miss it (`_bars_before`).
- For an untouched month in delta mode, the carried bars of its instruments are
  compared (`_changed_bars`). If they are equal, the month keeps its entry. If a
  carried bar differs (the delta changed the last bar of an earlier month), the
  instruments with a different bar are restamped in that month, because the
  return of their first session may have changed.

Adjusted values are stored as fetched. When a dividend or split makes the
provider rewrite the history of one instrument, the refresh replaces that
instrument (`replace_ids`). Its rows in every month that holds them are
rewritten with the new adjusted levels. Stamps of bars whose return is
unchanged stay. Earlier adjusted levels are not kept, except in the previous
generation until the next commit.

## 6. Read path

`load_prices(path=None, *, config=None, columns=None, etf_ids=None, start=None, end=None)`.

1. Read the manifest (`read_price_manifest`, which waits for a running atomic
   group). If there is no month store, read the single file `path` as before.
   If neither exists and `path` is the default, `initialise_store` can create
   sample data when the configuration allows synthetic data; otherwise the
   result is an empty frame with `attrs["status"] == "unavailable"`.
2. Choose the parts: the months from `start` to `end` inclusive. If no month is
   in range, or `etf_ids` is an empty list, no part is read: the result is an
   empty frame with the store's columns from the manifest schema (or the
   requested `columns`). `etf_ids=None` means all instruments.
3. Read the parts as one Arrow dataset with the manifest schema. The filter is
   `etf_ids` on the instrument column (`etf_id`, else `instrument_id`), `start`
   and `end` on `date`. The read keeps only the row groups whose statistics can
   match the filter (`ParquetFileFragment.subset`) and scans them without a row
   filter. The rows are then chosen with the same filter on the instrument and
   date columns alone. A row filter inside the scan left the scanned buffers where
   the sorted table could not reuse them: an all-column read of the 4,260 enabled
   ids took 7.4 GB, against 4.4 GB without the filter (21.7 M rows, 2026-12-11).
   With `columns`, read only those, plus the instrument and date columns that give
   the order. No part footer is opened to find the schema; the row-group choice
   reads the footers of the parts in range.
4. Every part is cast to the manifest schema. Missing columns give nulls. Sort by
   instrument and date, one column at a time, and convert one block per column
   (`split_blocks`, `self_destruct`), all with the system memory pool. `columns`
   returns exactly `frame[columns]` in that order.
5. For the default path, drop rows whose `source` is synthetic, unless the
   configuration allows them (the `source` column is read for this gate and
   dropped again from the result). The gate runs only on a non-empty frame.
   An existing store with no matching row returns an empty frame with the
   requested columns. The result is `unavailable` only when no store exists (and
   no sample can be created) or when the synthetic gate removes every row.
6. Convert `date` to Python `date` objects, one object per distinct session: equal
   dates share one object.

The result equals the full read, filtered. One call uses one manifest. If a
newer commit has removed a listed part, the read starts again once with the
current manifest. A second failure raises `FileNotFoundError`.

Other readers that do not load rows:

- `price_store_exists(path)`: True for a month store or a single file; creates
  nothing. Callers use it instead of `Path.is_file()` or `load_prices` of the
  default path, which can create sample data. Used by `universe_fetch`
  (`_read_prices`), `scripts/acquire_sp500.py`, `valuation_views`,
  `financial_institution_views`, `stock_fundamentals`, `replay_membership`
  (`ListingHistory.from_root`), `paper_bot_challengers.known_prices`,
  `initialise_store`, `daily_paper._build_as_of`, `FeatureService.compute_features`,
  `PriceBook.from_root` and `paper_bots_readiness.load_benchmark_inputs` (a
  missing store is unavailable there; the default-path read would have created a
  sample store), and the
  scripts `build_pit_cost_table.py`, `ecb_cash_rates.py`, `import_vwce_anchor.py`,
  `run_pipeline_cli.py` and `score_coverage_report.py`.
- `price_store_digest(path)`: the manifest digest, or None.
- `stored_price_columns(path)`: the column names of the `schema` in the manifest
  (an empty store too), else those of the single file. It opens no part and reads
  no rows. It raises `FileNotFoundError(path)` when nothing is stored. Used by
  the readiness inputs (`paper_bots_readiness`), `ListingHistory.from_root`,
  `rank_validation_service`, `paper_bot_challengers.known_prices`,
  `daily_paper._build_as_of` and `FeatureService.compute_features`, to ask for
  only the columns a store has before reading them.
- `price_store_index(path, as_of=None)`: one row per (instrument, currency
  label) with `first` and `last` session and `rows`, and with `as_of` also
  `last_as_of`. It streams one record batch at a time and never holds a part;
  it keeps the facts of up to 64 batches (`_INDEX_BATCHES`) and then combines
  them with the facts so far, so it holds about one row per instrument plus 64
  batches.
  The price refresh uses it for the history start, the latest session, the
  stored instrument ids, mixed-currency and short-history checks, staleness and
  the FX start dates. `_carry_forward_failed_instruments` uses it for the stored
  ids when its caller passes none.

Readiness reads the validated price path (`data/validated/prices/prices_daily.parquet`,
`PRICES_RELATIVE_PATH` in `paper_bots_readiness.py`), not `data/clean/prices.parquet`,
and only the price columns its checks use. `PriceBook.from_root` loads the
benchmark when it is built. A caller that knows its instruments calls
`PriceBook.preload(instruments)`, which reads them all in one `load_prices` call:
the paper-bot execution run (`_run`, with the decision targets and the
instruments of each ledger's fills) and the track report
(`build_track_report`). Loading one instrument the first time a bar, a last bar
or its action bars are asked for is the fallback. If the rows of a preload have
a duplicate (instrument, session), `preload` sets `book.error` and indexes none
of those instruments. The execution run then returns `unavailable` with that
reason ("Price history has duplicate instrument sessions.") before it writes a
plan, intent, fill or miss record, and the track report returns that reason, as
with the whole-store book. The fallback raises `ValueError` ("<id>: Price
history has duplicate instrument sessions.") at each use of such an instrument,
as at commit d03fcc08. The historical replay preloads every instrument of its
score history and checks `book.error` before it writes any replay state. A
duplicate in an instrument that the run does not price
is not read, so it no longer makes the run unavailable; the whole-store book
(before this branch) failed the whole run for it.
`PriceBook.from_root(..., eager=True)` reads all instruments, as
`first_price_dates` needs.

The nightly readers of session S (`run_daily_paper`) read less than the whole store:

- `daily_paper._build_as_of` reads only `etf_id` and `date` of the enabled ids.
  The other required columns count by name in its schema check (the stored
  columns, plus those of candidate rows), so the result is the date of the full
  read.
- `_validate_readiness` calls `paper_bots_readiness.load_session_inputs(root, S)`,
  not `load_inputs`. It reads the month ranges newest first, about 2 M rows at a
  time (`_SESSION_CHUNK_ROWS`). Per instrument it keeps every row dated S - 14
  days or later (the schedule of S and the observed-trading window), and the
  rows of its latest session, of its latest visible session on or before S and
  of its latest visible quoted session. Every check of a one-day report reads
  only these rows, so `evaluate_readiness(inputs, S, S, ...)` gives the report of
  the whole history. `load_inputs` stays the reader for other intervals.
- The paper-bot gate (`paper_bot_readiness_failure(root, S, S)`, called by
  `run_paper_bots` and `scripts/run_pipeline_cli.py`) also reads
  `load_session_inputs(root, S)` when its interval is one session and the
  prices are not reconstructed, and gives the same failure text. The replay
  gate (an interval, reconstructed prices), the MCP readiness view and
  `scripts/data_readiness.py` read `load_inputs`.
- `record_feature_observations` reads the feature columns from the start of the
  declared calculation window (`resolution.declaration.start_date`), because
  `compute_features` clips to that window before any feature or EUR conversion.
  Without a declared window, or when the window holds no row, it reads all rows
  as before.
- `known_prices` tests each distinct `known_at` value and date once
  (`pd.factorize`), with the same admission as the per-row parse, and returns the
  read frame itself when every row is admitted.

## 7. Rollback

`rollback_latest_price_import` swaps the manifests under the writer lock. The
new manifest has the months of `manifest.previous.json` and the generation of
the current manifest plus 1. The old current manifest becomes
`manifest.previous.json`. Both are written in one atomic group with a rollback
record (`*_prices_rollback.json`) that names the restored and the replaced
generation. No data is copied, and restored bars keep their own stamps. A
rollback is not a new observation of them. A second rollback swaps back.

Parts of the previous generation stay on disk, because
`_remove_unreferenced_parts` keeps the parts of both manifests. The next commit
that changes a part makes the current manifest the previous one and deletes the
parts that only the older previous manifest listed. A commit that changes no part
does neither: the rollback target stays. A rollback after a no-change commit
therefore reverts the last commit that changed a part (with the single file,
that rollback changed nothing). Rollback reaches one generation back. The restored manifest keeps the schema of the previous manifest.
It raises `FileNotFoundError` when there is no previous manifest.
`DataService.rollback_latest_price_import` then loads the restored store and
validates it in memory.

Backup archives contain the price parts and manifests. The destination creates
its own writer guards, locks and transaction journals. Restore checks the
original checksums of these files in older archives before excluding them from
the restore.

## 8. Migration

`migrate_price_store(source, path)` converts the single file into generation 1.
The refresh calls it first, and every commit calls it under the lock. It returns
False when the month store exists or the source file does not. The source is
`data/clean/prices.parquet`; both legacy files held the same frame.

1. Check every row group for rows without a valid date. Raise `ValueError`
   before anything is written.
2. Stream the source one row group at a time into one spill file per month in
   `.migration/` (a spill left by a crash is removed first).
3. For each month: read its spill file, set `known_at = ingested_at` where
   `known_at` is empty and `ingested_at` is set, and write the part with
   generation 1. Every other stamp stays as stored. A row without stamps stays
   unstamped. A stamp column stored as text by an older writer is parsed to UTC
   first, as the next whole-store commit parsed it (unparseable text becomes
   empty), so every part has the store's stamp type.
4. Write the manifest last, with the store schema: the union of the source schema
   and the schemas of the written parts (`price_store_schema`). Remove the spill.

The migration does not delete or change the source file. By design it checks
dates only: it does not run `validate_prices`. The one full validation scan of
owner decision 3 is a rollout step (section 15), not product code.

## 9. Writer lock

`price_store_writer(path)` holds an exclusive OS lock on
`<dataset>/writer.guard` (`persistent_file_guard`). Commit, rollback and
migration take it. A second writer waits up to 900 s (`PRICE_WRITER_WAIT_SECONDS`)
and then raises `TimeoutError` before it writes anything. Readers take no lock.
The refresh also holds an in-process lock (`_PRICE_REFRESH_LOCK`) around its
merge and commit.

## 10. Price refresh and validation scope

`DataService.refresh_yfinance_data` never loads the whole store.

1. Migrate once. Read the digest and the store index (`price_store_index` with
   `as_of` set to today). The history start, the latest session and the stored
   instrument ids come from the index.
2. Fetch the window (incremental: from the latest stored session minus
   `INCREMENTAL_OVERLAP_DAYS`) or the full span. Reuse a staged batch if one
   matches (section 11).
3. Under the in-process lock: if the digest changed since the index was read,
   take the new digest first and read the index again. The digest is always read
   before the index it goes with, so a later commit can only make the binding
   older, never newer than the index.
4. Incremental merge (`_merge_incremental_price_result`): one filtered read of
   the stored rows of the fetched instruments from the first fetched session on.
   An instrument whose stored rows agree on the shared sessions is upserted. An
   instrument with no overlap, an adjusted-price mismatch or more than one
   currency label in its stored history (from the index) is fetched in full and
   put in `replace_ids`. A full fetch that starts after the oldest stored
   session is rejected for that instrument, so stored history is not cut.
5. A non-incremental refresh puts every fetched instrument in `replace_ids`.
6. Quarantine instruments with an invalid `adjusted_close` (the whole instrument
   leaves the delta and keeps its stored rows) and rows with invalid OHLC.
7. Validate (`_checked_rows`, then `validate_prices`): the fetched rows, plus for
   each instrument that is upserted into a stored series the stored rows that
   stay from the first fetched session on. Other stored rows were validated when
   they were committed. `insufficient_history` does not block the commit; the
   snapshot applies it per instrument.
8. Staleness: an instrument with no new bar and a stale latest session keeps its
   stored rows and leaves the delta (`stale_kept`). Its age comes from the index.
   A new instrument with only stale bars is not committed.
9. Commit the delta: `commit_price_import(result, replace_ids=sorted(replace_ids))`.
10. FX start dates use the index and the delta (`_price_starts`), not the store.

What validation does not cover: an instrument that the run did not fetch is not
checked again, except for its age. This holds only if every stored row passed the
checks when it was committed. Rows that existed before the migration, and the
rows of two writers that do not run `validate_prices` for the commit
(`scripts/acquire_sp500.py` quarantines OHLC only; `universe_fetch.promote_staging`
validates each staged file before it promotes), were not all checked this way.
The one full scan of the rollout (section 15) establishes the invariant for the
rows that are stored at that time.

Two behaviours of the refresh follow from the delta commit:

- A full (non-incremental) refresh puts each fetched instrument in `replace_ids`.
  It replaces the fetched series and leaves stored instruments that were not
  fetched in the store. It no longer deletes them. (Before, an ok full result
  replaced the whole store with the fetched rows.)
- If every fetched instrument is new (not in the store) and has only stale bars,
  they are all left out. In a non-incremental run (an incremental run on an empty
  store falls back to a full fetch and counts here) no row remains, and the refresh
  blocks with `ALL: No price rows remain to commit.` It commits nothing, stages no
  batch and leaves `last_operation_succeeded` False. In an incremental run an
  empty delta changes nothing: the run ends ok without new data. The message
  lists the left-out instruments and reports a partial refresh, the commit is a
  no-change commit (section 4, step 7) and the generation stays.
  `tests/application/test_new_stale_instrument_left_out.py` covers both.

## 11. Failure and crash behaviour

| Event | Result |
|---|---|
| Crash before the manifest group is written | The old manifest stays valid. New parts and the raw copy remain unreferenced. The next commit reuses the generation number, overwrites a part of the same name and deletes unreferenced parts. |
| Crash inside the atomic group | The group is published as one unit by `atomic_write_group` (`core/atomic_io.py`): all three files or none. |
| Crash during migration | No manifest exists. The next call rebuilds from the source file. |
| Crash after the migration manifest is written, before the spill is removed | `.migration/` stays. The next `migrate_price_store` call or the next commit removes it (it returns False, as the manifest exists). |
| Second writer | Waits up to 900 s, then `TimeoutError`. No write. |
| Row without a date | `ValueError` before any write. |
| Validation blocks the refresh | No commit. The delta, its `replace_ids` and the store digest are staged in `data/staging/prices_<date>.parquet`. The batch is bound to the digest that the refresh read before the index its validation used. The next refresh for the same date, span and mode reuses it without fetching, only if the store digest still matches. |
| Reader holds a manifest across two commits | A listed part is gone. One retry with the current manifest, then `FileNotFoundError`. |
| Part not deleted (open file, Windows) | Stays until the next commit. |

## 12. Preserved semantics

- Stamps and the revision rule: `stamp_price_availability`, section 5. Rollback
  does not restamp.
- Adjusted values as fetched. No factor table and no derived column.
- Point-in-time reads: `known_at` and `available_at` are columns of the parts.
  Readers filter on them as before (`known_prices`,
  `reconstructed_price_availability` for replay).
- Provenance: the raw audit copy of each commit, the metadata record per
  commit (generation, `replace_ids`, paths), and the store digest in the run
  registry `dataset:prices`.
- Rollback to the previous generation.
- No zero-fill: a missing column reads as null, a missing instrument reads as
  absent.

## 13. What callers must do

- Read through `load_prices`. Pass the narrowest `columns`, `etf_ids`, `start`
  and `end` that give the same result. Pass `path` for a root other than the
  default.
- Pass `etf_ids=None`, not an empty list, when "no instrument filter" is meant.
  An empty list reads nothing.
- Do not open `data/clean/prices.parquet` or `prices_daily.parquet` directly. After
  migration they are stale. Use `price_store_exists`, `price_store_digest`,
  `stored_price_columns` and `price_store_index`.
- Use `price_store_digest` as the identity of the store, not a file hash or a
  file time.
- Write only through `commit_price_import`. Pass `replace_ids` to change a subset
  of instruments. Whole-store mode replaces everything.
- Do not hold rows from two separate reads and treat them as one generation.

## 14. Limits and open items

- A reader that makes more than one read can see two generations if a commit
  happens during its run. `PriceBook.preload` reads a known set of instruments in
  one call, which narrows this. The fallback (`PriceBook.from_root` without
  `eager=True`, loading an instrument on first use) still reads one instrument
  at a time.
- `load_prices` returns Python `date` objects, one object per distinct session
  (commit 1d5d73de, 2026-12-11): the date column costs one pointer per row.
- Peak working set and time on a copy of the real store (21.7 M rows, 21 columns,
  4,122 instruments), each step as its own process, 2026-12-11:
  - Store (commit ef9426fc): migration 955 MB, 214 s; read of VWCE 375 MB,
    1.1 s; read of 30 instruments 529 MB, 3.9 s; store index 159 MB, 15 s;
    commit of one new session 176 MB, 0.65 s; commit that rewrites 655 months
    613 MB, 118 s; rollback 110 MB, 0.35 s.
  - Nightly readers (commit 1d5d73de): whole read of 9 columns 2,529 MB, 15 s;
    of all columns 4,208 MB, 25 s; `_build_as_of` 1,839 MB, 12 s; readiness of
    one session (`load_session_inputs` and the report) 1,589 MB, 52 s; feature
    vintage read 567 MB, 5 s; price book 299 MB, 3 s; `known_prices` for the
    challengers 8,214 MB, 66 s. The score run (`backfill_score_history`) and the
    snapshot build went above 9,000 MB and were stopped.
  - A read of all columns with the 4,260 enabled ids as a row filter in the
    scan: 7.4 GB, against 4.4 GB without it (commit 1d5d73de). The read path of
    section 6 no longer filters rows in the scan.
  - Nightly readers after commit 2e22384f plus the fixes of the final review
    (2026-12-11; tree peak, abort limit in brackets where it was lower than
    9,000 MB because other jobs held memory): whole read of all columns
    4,326 MB, 42 s; readiness of one session 1,569 MB, 74 s; paper-bot gate of
    one session (`paper_bot_readiness_failure`, now `load_session_inputs`)
    1,655 MB, 68 s, against above 7,376 MB for the same gate with
    `load_inputs`; feature vintage read 471 MB, 4 s; read of the enabled ids
    with the configuration 5,227 MB, 42 s; `known_prices` for the challengers
    5,630 MB, 24 s. The score run reads the store twice (one generation): a few
    columns and every integer and bool column of every enabled id, then every
    column of the ids its sessions can keep, cast to the first read's dtypes
    (Arrow gives int64 and bool only when the rows read hold no null, else
    float64 and object), so the run sees the dtypes and values of one whole read;
    a dtype that still differs stops the run. Forward run of 2026-12-08: 6,244 MB, 268 s (before: above its limit of
    6,798 MB, after 48 s). With the shared session dates, compact digest codes
    and the vectorised score cutoff it stopped at 6,233 MB in the score stage,
    when the machine fell below 2 GB free. A second read in batches of 100 ids
    was measured (105.5 s, 4,857 MB against 17.3 s, 4,223 MB for one read) and
    not adopted. Its stage-by-stage replay went above 6,551 MB. The snapshot
    build stopped above 6,846 MB in the price validation, after a read that
    peaked at 5,174 MB and held 4,408 MB (2026-12-11).
- A dividend or split writes every month in which the instrument has rows, each
  month whole. Real refresh of 2026-12-11 (197 instruments with a full history
  again, 780 months rewritten): `commit_price_import` 124 s, store index 15 s.
  On a synthetic store of 6.3 M rows in 360 months (800 instruments, 30 years),
  2026-12-11, with the same part bytes and manifests before and after: a delta
  that replaces the full history of 40 instruments 47-58 s before, 25-30 s
  after the part writer pool; the store index 5.4-8.5 s before, 3.1-4.7 s
  after. Time on the machine varied by about 20 % between runs. Store index on
  a store of 4,122 instruments x 780 months (one session each), equal frames:
  9.8 s before, 5.2 s with all batch facts kept to the end (traced peak
  522 MiB), 3.9 s with the 64-batch combine (traced peak 50 MiB; Python and
  NumPy allocations only, tracemalloc). The real store is not measured with
  this code.
- The legacy files stay on disk until the rollout removes them. They are stale
  copies as of the migration.
- Rollout needs a one-time migration of each data root and an update of the
  checkout that the scheduled tasks run.
- Rollback reaches one generation back. `DataService.rollback_latest_price_import`
  and the MCP rollback preview load the restored or previous store whole.
- Readers that still load the whole store: `SignalService.generate_signals`,
  `ForecastService.run_forecasts`, `scripts/run_forecasts.py`,
  `DataService.validate_prices` and `dry_run_update` without a frame.
- A universe promotion writes FX first and then commits prices, in two separate
  steps. A failure of the price commit leaves the FX rows written and the prices
  unchanged. A rerun with `--resume --promote` commits the prices (section 16).
- The full validation scan of the rollout is a manual step. No script for it is
  in the repository (section 15).
- The effect of many part files on `data/backup_restore.py` is not checked.

## 15. Rollout

Each data root goes through these steps in order. The scan is a one-time step
and is not product code.

1. Migrate each data root once. `migrate_price_store(<root>/data/clean/prices.parquet,
   <root>/data/validated/prices/prices_daily.parquet)` does it, and so does the
   first price refresh or commit of the new code (both call it under the writer
   lock). It takes minutes on the full store. From here on the old code still
   writes the legacy files, not the month store.
2. Run the one full validation scan of the migrated store (owner decision 3).
   Load the store in chunks of instruments through `load_prices(etf_ids=...)` and
   run `validate_prices` on each chunk. Record the result. This establishes the
   invariant of section 10 for the stored rows.
3. Update the checkout that the scheduled tasks run to the merged code. The
   nightly jobs run that checkout, so a merge is not live until it is updated.
4. Run the nightly job once and check that it succeeds.
5. Remove the legacy files `data/clean/prices.parquet` and
   `data/validated/prices/prices_daily.parquet`. Until then they are stale copies
   as of the migration, and a reader that opens them directly reads old data.

## 16. Universe promotion and S&P 500 commit

Both writers commit through `commit_price_import` in delta mode. Neither writes
a legacy file.

**`universe_fetch.promote_staging`** (`src/etf_cockpit/application/universe_fetch.py`):

- Staged price rows are validated (`_validated_stage`) and promoted as one
  `commit_price_import` call with `replace_ids=()`: the staged rows upsert by
  (instrument, session) and every other stored row stays. The provider name
  `universe_fetch` counts as an action download (section 4, step 5).
- The resume read of the stored rows (`_read_prices`) is a filtered
  `load_prices` of the items and the window.
- Order: first one `atomic_write_group` writes the FX raw copy, the previous FX
  snapshot, the FX metadata and the FX file, under a precondition (the universe
  revision and the bytes of the FX file, read at the start). A changed FX file or
  universe stops the promotion before anything is public. If there is no FX
  group (an empty group checks nothing), the precondition is checked explicitly.
  Then the price commit runs.
- There is no transaction across the two steps. If the FX group fails, nothing is
  written and the prices are not committed. If the price commit fails after the
  FX group, the FX rows stay written and the prices are unchanged. The staged
  files stay, so a rerun with `--resume --promote` commits the prices; the FX
  rows upsert again to the same values. Nothing is rolled back or compensated.
  A committed price promotion can be rolled back with
  `rollback_latest_price_import`.
- A price promotion that changes no part is a no-change commit (section 4,
  step 7): it keeps the generation and writes only a raw copy and a metadata
  record.
- Provenance of the price promotion: the commit writes its own raw copy
  (`data/raw/prices/`), its metadata record
  (`data/snapshots/prices/<timestamp>_<digest12>_prices_metadata.json`) and the
  previous manifest. The run's provenance (`raw_checksum`, `universe_revision`,
  `execution_allowed`, the sources, the requested window and the availability
  note) is a JSON string in the `notes` field of the `metadata` object of that
  record.

**`scripts/acquire_sp500.py` `step_commit_prices`:** it commits the prices of the
bound members only. It reads the stored ids of the members with a filtered
`load_prices` (when a store exists), reports the ones it replaces, and commits
with `replace_ids` = the bound members. Each member's stored history is
replaced by its new rows and every other stored row stays. It no longer reads
`data/clean/prices.parquet` or commits a merged whole store.

## 17. Fetch side of the refresh

The provider that fetches the prices is `src/etf_cockpit/data/yfinance_provider.py`.
This describes the code of the branch.

- **Quote sweep before history.** `fetch_prices` first asks Yahoo for quotes
  (`_fetch_quotes`) in batches of 500 symbols. A symbol with no quote record, or
  with a record without `regularMarketPrice`, counts as unknown. An unknown
  symbol gets no history call and is reported as `unknown to Yahoo quote`. A
  batch that fails, or that has no matching record, decides nothing: all its
  symbols still get their history call. A quote also gives the time zone (stored
  in the yfinance cache where it has none) and the currency for the check of
  minor units (pence), so those need no extra request.
- **`always_fetch`.** `YFinanceProvider.always_fetch` is a set of instrument ids
  that always get their history call, whatever the quote says. It is empty by
  default. `DataService.refresh_yfinance_data` sets it from the store index to
  the instruments with a stored bar in the last 10 days before the end date.
- **Thin tier (`skip_history`).** With `data.thin_tier_refresh: true` in
  `configs/settings.yaml` (default `false`; threshold `data.thin_threshold_eur`,
  default 100000) the incremental refresh gives a thin instrument its history
  call once per 4 business days: when its slot session (a stable hash of its id,
  modulo 4, against the business-day ordinal of the business day before the end
  date, the newest session the call can return) is not stored yet, also on the
  run after (a failed call is sent again). It also gets the call when its newest
  stored bar is 4 or more sessions behind, or when the next night's paper
  decision would find that bar more than `sizing_price_max_age_days` calendar
  days old (`configs/paper_bots_execution_v1.yaml`). When every due call
  succeeds, the newest bar is at most 3 business days old at the session the
  nightly score evaluates and at most that many calendar days old at the paper
  decision, so neither `stale_data_warning`, the score's freshness penalty nor
  the sizing-price rule trips; a failed call can trip them for one night. Thin means a median
  traded value (close x volume in EUR at the same-session rate) below the
  threshold over the last 60 stored sessions, with at least 20 valued sessions.
  Never thin: no volume data, no EUR rate, the ids of `configs/universe.yaml`,
  the readiness calendar instrument, paper bot and paper account positions and
  targets, and a history with two currency labels. A thin instrument not due
  today stays in the quote sweep, gets no history call and is no failure; its
  stored rows stay, and its next call reads the usual 14-day window, so its bars
  arrive up to 4 sessions late with `known_at` set when they are retrieved.
- **One pacer.** Every Yahoo HTTP call of the session goes through one process
  pacer (`YahooPacer`, `_PACER`) at 8 calls per second for all threads. On an
  HTTP 429 (or a crumb answer that says "Too Many Requests") all calls pause
  for 70 s and the request is sent again. Each block lowers the rate by 1 call
  per second (floor 1). After 4 blocks no call is sent: the pacer raises
  `YahooRateLimited`, and an empty answer from `yf.download` is then raised as a
  failure, not read as "no rows". The rate and the block count return to the
  start values 600 s after the last block. The pacer replaces the old limit of
  600 calls per 60 s.
- **Retry of empty answers.** `yf.download` hides a refused or failed request
  behind an empty frame. `fetch_prices` sends the symbols with an empty answer
  again after a 60 s cool-down (at most 2 passes; a pass that recovers nothing
  ends it). On the paced session this happens only when the pacer counted a
  fault during the fetch: a transport error, any HTTP status of 400 or more
  except 404 (429, 401/403 of a bad crumb or cookie, 5xx), or a chart answer
  with HTTP 200 whose body is not JSON (an outage page). In a run without a
  fault an empty answer is final (`no rows returned`): HTTP 200 with a valid
  empty chart answer, or HTTP 404 (Yahoo's answer for a symbol without data).
  Without a paced session every empty answer is retried.
- **Full-universe acquisition.** `scripts/fetch_full_universe.py`
  (`application/universe_fetch.py`) uses the same quote sweep once in the parent
  process when Yahoo is the only price provider. An unknown symbol gets the
  status `unknown_to_yahoo` and no history call; `--only-missing` does not select
  it. As with `always_fetch`, an unknown instrument with a stored bar in the last
  10 days of the window still gets its history call, with per-symbol lookups.
  Each live symbol gets one history call, with time zone and currency from its
  quote. When no quote batch answers (no crumb, HTTP 401/403, network), the run
  stops before any worker starts: nothing is fetched or promoted, all
  instruments stay `missing`, and the report has `quote_sweep: failed` with the
  reason (`rate_limited` when the cause is the 4th block). The symbols of one
  failed batch among answered ones still get their history call, with
  per-symbol lookups. The pacing is `SharedHostLimiter`, because its file lock
  holds over all worker processes: all Yahoo hosts share one bucket at
  `--yahoo-rate` (default 8 calls per second) with the block rules of the pacer
  above, but without the 600 s reset. A corrupt state file starts with one 70 s
  pause. After 4 blocks the remaining instruments are `missing` with a
  `rate_limited` reason. Continue a stopped run with `--only-missing`: it
  fetches only the `missing` rows and keeps the staged files. `--resume` keeps a
  staged file only if it has every weekday of the window (holidays included),
  so after a stop it fetches nearly everything again. `--rate-per-host` is for
  the other hosts.

A failed or unknown symbol is not a zero-filled row. It gets no rows in the
delta.

## 18. Tests

- `tests/test_price_store_partitions.py`: commit modes and stamps, one-month
  delta, filtered reads, migration and its stamps, rollback, crash before the
  manifest, restamp across an untouched month, rows without a date, second
  writer, parts with different columns and one schema for every read, a
  date-bounded read with the dtypes of the full read, a commit that changes no
  part, an empty read with the store columns, row-group skipping for one
  instrument, empty store, raw copy, month store over a legacy file, interrupted
  migration and a spill left after the manifest.
- `tests/test_price_readers_month_store.py`, `tests/test_price_readers_narrow.py`
  and `tests/test_price_readers_dataset_20261211.py`: the narrowed readers
  (`PriceBook` with preload, readiness inputs, known prices, features, backfill,
  snapshot, forecast, rank validation).
- `tests/test_paper_bots_execution.py`: a nightly run reads its instruments in
  one store read.
- `tests/test_price_store_readers.py`: registry digest, health row, data
  fingerprint, rollback preview, and the single-instrument and script readers.
- `tests/test_price_store_atomic.py`: a failed write leaves the previous file.
- `tests/application/test_incremental_price_refresh.py`,
  `tests/test_partial_price_refresh.py`, `tests/test_price_refresh_quarantine.py`:
  the refresh path.
- `tests/test_price_stamps.py`: the C1 rule, including rollback keeping stamps.
- `tests/application/test_new_stale_instrument_left_out.py`: new stale
  instruments, including the block when nothing remains.
- `tests/test_fetch_full_universe.py`: the universe promotion.
- `tests/test_yfinance_provider.py`: the quote sweep, `always_fetch` and the pacer.
