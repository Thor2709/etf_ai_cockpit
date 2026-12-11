# Price store: month parts behind one manifest

**State:** PARTIALLY IMPLEMENTED. The code is on branch `perf/price-store-20261211`.
It is not merged and the branch commits are checkpoints that are not reviewed.
The state becomes VERIFIED CURRENT after review, merge and rollout. A sentence
that ends with "(in progress on the branch)" describes code that was not in the
working tree when this record was written. Decision record:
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
sorted by instrument and date (`write_price_part`). `date` is stored as a
timestamp without a zone. A part holds all columns of the frame, including the
stamp columns. Parts can have different columns (an older month can lack a
newer column). A reader gets nulls for a column that a part lacks.

Parts are immutable. A part is never changed in place. A commit writes a new
file name, or keeps the old entry when the new bytes equal the old bytes.

## 3. Manifest

`manifest.json` is JSON with these keys (`price_manifest_payload`):

| Key | Content |
|---|---|
| `generation` | Integer. 1 after migration; each commit and each rollback adds 1. |
| `digest` | sha256 over the lines `"<month> <sha256 of the part>\n"` in month order. |
| `rows` | Sum of the rows of all parts. |
| `months` | Object `YYYY-MM` -> `{file, rows, sha256}`, sorted by month. |
| `columns` | Only in the manifest of an empty store: the column names. |

The digest identifies content, not time. A commit that changes no part keeps the
digest. A rollback to an older content gives that content's digest again. The
digest is the store identity for the run registry (`dataset:prices` in
`core/versioning.py`), the `checksum` of the commit and the rollback records,
and the binding of a staged batch (section 11).

## 4. Commit protocol

`commit_price_import(result, replace_ids=None)` has two modes.

- **Whole-store mode** (`replace_ids=None`): `result.data` is the complete new
  store. A month that the rows lack is removed. Callers: `import_local_file`,
  the price import in `data/import_export.py`, `scripts/run_yfinance_analysis.py`,
  `scripts/acquire_sp500.py` and a forced sample reset in `initialise_store`.
  They replace the store with the rows they pass, as before.
- **Delta mode** (`replace_ids` is a collection of instrument ids): the incoming
  rows upsert by (instrument, session). The stored rows of the instruments in
  `replace_ids` are replaced by their incoming rows. Every other stored row
  stays. An empty collection is a pure upsert. The price refresh uses this mode.

Steps, in order:

1. Refuse the result if it did not load data. Raise `ValueError` if any row has
   no valid date (`require_price_dates`). Nothing is written yet.
2. Take the writer lock (section 9).
3. Migrate the single file at `clean_path` if the month store does not exist yet
   (`migrate_price_store_locked`, section 8).
4. Read the current manifest. The new generation is its generation plus 1, or 1.
5. Set `actions_evidenced` to False on every incoming row unless the provider is
   `yfinance` (only a download that asked for actions is action evidence).
6. Build the new months (`_commit_months`, below).
7. Build the new manifest. Write the raw audit copy: a copy of the source file
   if the metadata names an existing file, else `result.data` as received, in
   `data/raw/prices/`. In delta mode this is the fetched batch, not the store.
8. Write one atomic group (`atomic_write_group`): the metadata JSON in
   `data/snapshots/prices/`, the previous manifest (the old manifest bytes) and
   the new manifest. All three or none become visible. This is the commit point.
9. Delete every `*.parquet` in the dataset directory that neither manifest lists
   (`_remove_unreferenced_parts`). A file that cannot be deleted (open on
   Windows) stays until the next commit.
10. Return `PriceImportCommit`. `clean_path` is the manifest, `previous_snapshot_path`
    the previous manifest, `checksum` the store digest, `rows` the total rows.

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
   - Stamp the new rows against the stored month (`stamp_price_availability`).
   - Write the part (`write_price_part`). If the sha256 of the new bytes equals
     the stored entry, keep the old entry and write nothing.
   - A month that has no rows left is dropped from the manifest.
5. An untouched month after the first touched one (delta mode) is read for its
   instrument, date and `adjusted_close` columns only, to carry the last bar per
   instrument. See section 5.

## 5. Stamps across month boundaries

`stamp_price_availability` is unchanged: it is the one C1 rule of
[ADR-0009](decisions/ADR-0009-forward-paper-path.md) and runs for both commit modes.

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
  instruments that miss it (`_bars_before`).
- For an untouched month in delta mode, the carried bars of its instruments are
  compared (`_same_bars`). If they are equal, the month keeps its entry. If a
  carried bar differs (the delta changed the last bar of an earlier month), the
  month is restamped like a touched month, because the return of its first
  session may have changed.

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
   in range, read one part with the filters, so the schema stays.
3. Read each part with Parquet filters: `etf_ids` on the instrument column
   (`etf_id`, else `instrument_id`), `start` and `end` on `date`. With `columns`,
   read only those, plus the instrument and date columns that give the order.
   An empty `etf_ids` list reads no part and returns an empty frame with the
   requested columns (`None` means all instruments).
4. Concatenate the parts. Missing columns give nulls. Sort by instrument and
   date. `columns` returns exactly `frame[columns]` in that order.
5. For the default path, drop rows whose `source` is synthetic, unless the
   configuration allows them (the `source` column is read for this gate and
   dropped again from the result). An empty result is `unavailable`.
6. Convert `date` to Python `date` objects.

The result equals the full read, filtered. One call uses one manifest. If a
newer commit has removed a listed part, the read starts again once with the
current manifest. A second failure raises `FileNotFoundError`.

Other readers that do not load rows:

- `price_store_exists(path)`: month store or single file; creates nothing.
- `price_store_digest(path)`: the manifest digest, or None.
- `stored_price_columns(path)`: the union of the part schemas, without reading rows.
- `price_store_index(path, as_of=None)`: one row per (instrument, currency
  label) with `first` and `last` session and `rows`, and with `as_of` also
  `last_as_of`. It streams one record batch at a time.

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
makes the current manifest the previous one and deletes the parts that only the
older previous manifest listed. Rollback therefore reaches one generation back.
It raises `FileNotFoundError` when there is no previous manifest.
`DataService.rollback_latest_price_import` then loads the restored store and
validates it in memory.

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
   unstamped.
4. Write the manifest last (with the source column names). Remove the spill.

The migration does not delete or change the source file. A full validation scan
of the migrated store (owner decision 3) is (in progress on the branch): the
migration code checks dates only.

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
   read the index again.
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
checks when it was committed. Two writers do not run `validate_prices`:
`scripts/acquire_sp500.py` (it quarantines OHLC only) and
`universe_fetch.promote_staging`. The one full scan at migration is meant to
establish the invariant for the stored rows (in progress on the branch).

## 11. Failure and crash behaviour

| Event | Result |
|---|---|
| Crash before the manifest group is written | The old manifest stays valid. New parts and the raw copy remain unreferenced. The next commit reuses the generation number, overwrites a part of the same name and deletes unreferenced parts. |
| Crash inside the atomic group | The group is published as one unit by `atomic_write_group` (`core/atomic_io.py`): all three files or none. |
| Crash during migration | No manifest exists. The next call rebuilds from the source file. |
| Second writer | Waits up to 900 s, then `TimeoutError`. No write. |
| Row without a date | `ValueError` before any write. |
| Validation blocks the refresh | No commit. The delta, its `replace_ids` and the store digest are staged in `data/staging/prices_<date>.parquet`. The next refresh for the same date, span and mode reuses it without fetching, only if the store digest still matches. |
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

- A reader that loads instruments on first use (`PriceBook.from_root` without
  `eager=True`) can see two generations if a commit happens during its run.
- `load_prices` returns Python `date` objects. This takes about 5 times the
  memory of the old dictionary-encoded read for each row (estimate, not
  measured).
- Peak memory and run time on the real store are not measured yet.
- A dividend or split writes every month in which the instrument has rows, each
  month whole. The cost on the real store is not measured yet.
- The legacy files stay on disk until the rollout removes them. They are stale
  copies as of the migration.
- Rollout needs a one-time migration of each data root and an update of the
  checkout that the scheduled tasks run.
- Rollback reaches one generation back. `DataService.rollback_latest_price_import`
  and the MCP rollback preview load the restored or previous store whole.
- Readers that still load the whole store: `SignalService.generate_signals`,
  `ForecastService.run_forecasts`, `scripts/run_forecasts.py`,
  `DataService.validate_prices` and `dry_run_update` without a frame.
- Writers not yet on the month store (in progress on the branch):
  `universe_fetch.promote_staging` still writes both legacy files and
  `fetch_full_universe` reads the legacy `prices_daily.parquet` on resume.
  `scripts/acquire_sp500.py` (`step_commit_prices`) merges new rows into
  `data/clean/prices.parquet` and commits in whole-store mode. After migration
  that file is stale or gone, so the commit would replace the month store with
  the stale rows plus the new members, or with the new members only.
- The full validation scan at migration is not in the migration code (in
  progress on the branch).
- The effect of many part files on `data/backup_restore.py` is not checked.

## 15. Tests

- `tests/test_price_store_partitions.py`: commit modes and stamps, one-month
  delta, filtered reads, migration and its stamps, rollback, crash before the
  manifest, restamp across an untouched month, rows without a date, second
  writer, differing part columns, empty store, raw copy, month store over a
  legacy file, interrupted migration.
- `tests/test_price_store_readers.py`: registry digest, health row, data
  fingerprint, rollback preview, and the single-instrument and script readers.
- `tests/test_price_store_atomic.py`: a failed write leaves the previous file.
- `tests/application/test_incremental_price_refresh.py`,
  `tests/test_partial_price_refresh.py`, `tests/test_price_refresh_quarantine.py`:
  the refresh path.
- `tests/test_price_stamps.py`: the C1 rule, including rollback keeping stamps.
