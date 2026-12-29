# External Integrations & APIs

**Status:** Implementation Spec | **Dependencies:** Managed via `pyproject.toml` (Poetry)

> **Data path summary:** the client's primary card data now comes from the
> **pre-compiled cloud datasets** (§1, downloaded from GitHub Pages), not from
> direct API calls. Direct 17Lands / Scryfall calls remain as the **fallback**
> (§2–§3) and as the engine of the server ETL pipeline. This doc covers both.

## 1. Cloud Datasets (Primary Data Path)

The server ETL pipeline (§5 in `05-server-etl-pipeline.md`) compiles card stats
into `.json.gz` files every day and publishes them to GitHub Pages.

- **Base URL:** `constants.REMOTE_DATASET_BASE_URL` (GitHub Pages).
- **Manifest:** `manifest.json` — lists every dataset key (`SET_FORMAT_GROUP`),
  its filename, and a content `hash`. Also carries **`active_sets`**: the set
  codes the ETL resolved as playable for the published run (see
  `05-server-etl-pipeline.md` §5).
- **Calendar:** `calendar.json` — the resolved event schedule, published by the
  ETL as a **pipeline output** (see `05-server-etl-pipeline.md` §5). The repo
  carries no schedule input.
- **Report:** `report.json` — pipeline execution summary (used for the live
  dataset schedule page).
- **Client sync:** `src/dataset_updater.py` `DatasetUpdater.sync_datasets`:
  1. Fetches `manifest.json` and `report.json`.
  2. Downloads only keys whose leading `SET` segment is in the manifest's
     `active_sets`. The warehouse keeps historical sets forever; `active_sets`
     marks the live ones. The client does no independent liveness inference —
     that is deliberate, and inferring it from a second endpoint is how the two
     catalogs drifted apart before (§5F of the ETL doc).
  3. Downloads only missing/updated files (comparing `hash` against
     `Sets/local_manifest.json`).
  4. Verifies every payload before it may replace a working file: SHA-256 against
     the manifest, compressed and decompressed size caps, structural validation,
     and a destination confined to `Sets/`. A rejected file leaves the previous
     copy serving, and one failure does not block the others.
  5. Writes with atomic file replacement.
- **Auto-sync cadence:** at most **once per UTC day**, gated by
  `is_auto_synced_today()` (see `00-system-overview.md` §5). Manual downloads
  are unaffected. `sync_datasets` returns a typed `SyncResult`; the once-per-day
  stamp is written only on success, so a failed day is retried on the next
  launch, and a failed background sync surfaces as `datasets://syncFailed`.

The datasets are also what the **server-side** `extract.py`/`transform.py`
produce — the client never scrapes 17Lands directly in normal operation.

## 2. 17Lands.com API (Statistical Data — Fallback)

The application relies on 17Lands for win-rate data. When a cloud dataset is
missing or incomplete, `src/seventeenlands.py` fetches directly as a fallback.

Dominaria's [Scryfall set record](https://api.scryfall.com/sets/dom) uses `dar` for `arena_code` and `dom` for `code`. The scanner preserves the raw Arena event name and maps an exact `DAR` section to `DOM` for dataset selection. The same mapping applies to restored drafts, local unrated cards and searches in the set picker. 17Lands requests and dataset filenames use `DOM`.


### Set list

At startup, the app reuses a valid, nonempty `Temp/temp_set_list.json` for
24 hours. To refresh it, the app reads the expansion list, start dates and
formats from the 17Lands filters endpoint and completes the Scryfall set
listing. If either fetch or parse fails after retries, the app keeps the old
list and its timestamp so the next startup tries again. A successful refresh
fills missing dates and formats while retaining custom set and bonus sheet
mappings. Sets listed only on Scryfall remain available on release day.

Dominaria's [Scryfall set record](https://api.scryfall.com/sets/dom) uses `dar` for `arena_code` and `dom` for `code`. The scanner preserves the raw Arena event name and maps an exact `DAR` section to `DOM` for dataset selection. The same mapping applies to restored drafts, local unrated cards and searches in the set picker. 17Lands requests and dataset filenames use `DOM`.

### Set list

At startup, the app reuses a valid, nonempty `Temp/temp_set_list.json` for
24 hours. To refresh it, the app reads the expansion list, start dates and
formats from the 17Lands filters endpoint and completes the Scryfall set
listing. If either fetch or parse fails after retries, the app keeps the old
list and its timestamp so the next startup tries again. A successful refresh
fills missing dates and formats while retaining custom set and bonus sheet
mappings. Sets listed only on Scryfall remain available on release day.

### A. Card Ratings Endpoint

- **URL:** `https://www.17lands.com/api/card_data`
- **Method:** GET
- **Parameters:**
  - `expansion`: Case-sensitive expansion identifier (e.g., `OTJ`, `Cube - Powered`).
  - `event_type`: Event Type (e.g., `PremierDraft`).
  - `time_period`: Preset such as `ALL_TIME` or `LATEST_EVENT`.
  - `colors`: Optional filter (e.g., `UB`).
  - `user_group`: Optional player group; omitted for All users.

`Seventeenlands._unwrap_card_payload()` accepts either a bare card list or a
`data` list inside a response object. Before caching or applying ratings, every
row must have a nonblank string name, string-or-null image fields (`url`,
`url_back`), and finite values for the statistics consumed by the client.
Booleans are rejected as statistics; game counts must be nonnegative integers
compatible with integer conversion. Missing/null statistics remain valid and
become zero during processing; compatible numeric strings and negative
improvement values remain supported. A malformed row rejects the entire response
before existing ratings or raw cache files are changed.

### B. Rate Limiting Strategy (CRITICAL)

- **Cache Directory:** Store responses in `Temp/RawCache/`.
- **Naming Convention:** `{set}_{format}_{time_period}_{color}_{user}_v2.json`, lowercased. The version marker avoids caches from the retired card-ratings route.
- **Staleness Check:** Valid, nonempty caches younger than 12 hours bypass the network. Invalid, unreadable, empty, or stale caches trigger a fetch.
- **Cache Writes:** Nonempty validated responses replace raw caches atomically. Cache IO failures are logged without discarding a successful download. Empty responses are valid but are not cached.
- **Throttling:** Sleeps **1.5 seconds** after each archetype fetched from the network; cache hits do not sleep.

### C. Manual Dataset Persistence

`FileExtractor.export_card_data()` serializes the assembled dataset to a unique
temporary file inside Sets, rejecting non-finite JSON numbers. It runs the
existing `check_file_integrity()` check on that file before installing it with
`os.replace()`. Serialization, write, validation, and replacement failures leave
the previous destination intact and return an empty filename; temporary files
are cleaned up, with cleanup failures logged. Successful installation invalidates
the local dataset listing cache.

The download window updates `latest_dataset`, writes configuration, and reports
success only when export returns a filename. An empty filename produces a save
error while retaining the active selection.

The manual integrity check remains a basic structural check, including a minimum
of ten cards; it is not the stricter cloud payload validator. It currently
examines only the first card's structure. Raw-response validation covers all rows
but does not replace complete validation of assembled local metadata.

Regression coverage is in `tests/test_seventeenlands.py`,
`tests/test_file_extractor_extra.py`, and `tests/test_download_panel.py`, covering
malformed responses/caches, sparse valid statistics, failed export preservation,
temporary-file cleanup, and activation only after a successful save.

## 3. Scryfall API (Metadata Backup & Tag Harvesting)

### A. Community Tags (`otags`)

The app uses the `ScryfallTagger` to harvest community-sourced roles to feed the Compositional Brain.

- **Endpoint:** `https://api.scryfall.com/cards/search?q=set:{SET} ({QUERY})`
- **Queries:** Complex regex combinations (e.g., `otag:removal OR otag:board-wipe`).
- **Cache:** Stored in `Temp/RawCache/{set}_scryfall_tags.json` for 12 hours.
- **Rate Limit:** Strictly enforces a 0.5s backoff to avoid HTTP 429 penalties.

### B. Bulk Resolution

If the local Arena Database fails to resolve an ID, the app sends a bulk query using the `/cards/collection` endpoint in chunks of 75.

## 4. Local MTGA SQLite Database (Zero-Day Fallback)

To ensure the app works seamlessly on Day 1 of a new set release without waiting for 3rd party APIs, it queries local game files.

- **Path:** `MTGA_Data/Downloads/Raw/Raw_CardDatabase_*.sqlite`
- **Logic:** Joins `Cards` with `Localizations_enUS` and `Enums` to instantly resolve numeric `GrpId`s into English card names, CMCs, and Base Types.
- **Custom Installs:** Users can manually map custom installation paths via the UI (**Settings tab -> Locations**, formerly `File -> Locate MTGA Data Folder`).

## 5. GitHub Releases (Self-Update)

Releases ship the **desktop bundles** (tag `v<desktop-version>` from
`desktop/src-tauri/tauri.conf.json` — the single source of the desktop version —
currently `v1.0.5`). The desktop app is the only client and the only self-updating
one; the tkinter app — and its update channel — was removed.

### A. Legacy tkinter self-update channel — removed

The tkinter `src/app_update.py` self-update channel was **deleted** on
2026-08-14 (architecture-review issue03). It had become a zombie: it compared
the desktop release tag (`v0.39.0` → `0.39`) against the tkinter
`APPLICATION_VERSION` (`4.19`) with `float(...)`, which can never fire, and the
desktop app owns update notifications (§5.B below). The tkinter UI itself was
removed entirely on 2026-08-15, so no tkinter asset exists or is attached to
releases.

**Version series (how the numbers relate):**

- **root `APPLICATION_VERSION`** (`src/constants/versions.py`): retained only as
  the bootstrap migration marker for `config.settings.last_run_version`; it is
  not a release version and nothing compares it against desktop tags anymore.
- **desktop version**: single source is `desktop/src-tauri/tauri.conf.json` (it
  names the `.dmg`/`.msi`, fills `Info.plist`, drives the release tag). Every
  other desktop literal — including `mtga_bridge/version.py` — is rewritten
  from it by `bump_desktop_version.py` (one command, one input); the guard
  `test_desktop_version_is_consistent_across_manifests` re-verifies each site
  against it.
- **release tag `v<desktop-version>`**: derived from `tauri.conf.json` by
  `publish-release.yml`.

### B. Desktop app

The desktop app's version series (v1.x) has the single source
`desktop/src-tauri/tauri.conf.json`; the runtime literal
`mtga_bridge/version.py` and every other manifest copy are rewritten from it by
`bump_desktop_version.py`. Its bundles (`.dmg`/`.app` on macOS, `.msi`/`.exe`
on Windows) are attached to the release by `publish-release.yml`, with SHA-256
checksums.

On every launch, `app_update_notifier.py` fetches the latest release tag
~3s after boot on a daemon thread. When the tag is newer than the desktop's own
version it emits `update://available`, and the frontend shows a bottom-right
toast with an "Open Releases" link that opens the Releases page in the OS
browser. There is **no auto-download or in-place install** — users grab the new
bundle from the Releases page themselves.

## 6. Security & Compliance Checklist

1. [x] **User Agent:** All HTTP requests include a descriptive User-Agent header (e.g., `MTGADraftTool/5.0 (Contact: repo_url)`).
2. [x] **Read-Only:** The app never attempts to write to MTGA memory or inject inputs. It interacts strictly via `Player.log` and Local SQLite mapping.
3. [x] **Data Minimization:** Logs or deck lists are never uploaded to any server unless the user explicitly exports them.
4. [x] **Checksum Verification:** Every release ships SHA-256 checksums so users can verify downloads (see the README Security section).
