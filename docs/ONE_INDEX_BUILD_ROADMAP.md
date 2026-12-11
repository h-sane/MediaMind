# One index: session-by-session build roadmap

Written in session 142. It divides the rest of ADR-0013 (see `ONE_INDEX_BLUEPRINT.md` for the
schema, merge rules and the stage 2-4 design) into sessions that each leave the app working.
Each session does only its own row, writes a handoff in `.claude/handoffs/` (naming and contents
as in the global rules, linking the previous one), and updates the "Status" column here.

## Rules for every session in this chain

1. Read, in order: the newest handoff, this file, `ONE_INDEX_BLUEPRINT.md`, ADR-0013.
2. Do your row and stop. Do not start the next row early, even if time is left; use the time
   to verify your own work harder. Finish with the handoff, then commit on `development`.
3. Work in a git worktree for backend edits. Any save under `backend/src` restarts his live
   dev engine and can kill a scan. Merge into the main checkout only when the suite is green.
4. Test on temp data: set `MEDIAMIND_DATA_DIR` to a temp folder before touching anything that
   opens an index. Real app data is touched only in session 9, with him.
5. A row is done only when its "Proof" is shown by running it, not reading it. A flaky test is
   a defect: the suite has failed once per full run under load (a different test each time,
   each passing alone), so a session that has quiet-machine time makes the full suite stable.
6. The app keeps running on the old per-folder files until session 9. Every commit before then
   must leave the engine startable (`tests/test_engine_start.py`).
7. No private names in anything committed (the project's privacy hooks run on commit).

## Sessions

| # | Status | Work | Proof |
|---|---|---|---|
| 143 | done (s143) | **Group 0 and A.** `IndexConn` (a `sqlite3.Connection` subclass carrying `root`) as the `factory` of `open_db` and `open_global_db`; remove the two bypasses (`core/example_cache.py` `_open_index`, `store/fingerprints.py`); the `MOVED` guard (raises `IndexMoved` when `<app data>/library_index/MOVED` exists); `tests/test_one_door.py` with an allowlist; then convert group A: the face scan and teaching writes (`store/persons.py`, `core/ingest.py`, `core/faces/{scan,teach,in_file,corrections}.py`, `core/reindex.py`, `core/arrivals.py`, `core/placement.py`, `api/routes/teach.py`, `api/routes/inbox.py`): writes move into `store/` functions, each naming `main.<table>`. Then the user promotes stable once (script: `scripts\promote-stable.ps1`) so the guard reaches it. | Suite green; `test_one_door` passes with a smaller allowlist; a test that a `MOVED` file makes both doors refuse; engine start test |
| 144 | done (s144) | **Group B.** The shared people store and the code stitching it to folders: `core/global_people.py`, `api/routes/global_people.py`, `core/unknown_faces.py`, `core/example_cache.py`, `store/fingerprints.py`, people overview and view. Apply the one-connection rule: a request never holds two write connections to one file (commit before the other writes, or pass one connection). | Tests `test_global_people_store`, `test_global_moves`, `test_people_overview`, `test_people_view_api`, `test_suggestions`; allowlist smaller |
| 145 | done (s145); the allowlist is already empty | **Groups C and D.** Moves, organize and undo (`api/routes/organize.py`, `core/tidy.py`, `materialize`, `bindings`, `multi_person`); duplicates (`duplicates`, `duplicate_flags`, `scans`). | `test_undo_and_records`, `test_materialize`, `test_bindings_*`, `test_tidy`, `test_multi_person`, `test_dedupe*`, `test_duplicates*` |
| 146 | done (s146) | **Group E and stage 2 closed.** Every remaining route and CLI command; the allowlist reaches empty; the 15 lookups by path become store functions (`file_id_for(conn, rel)` builds `path_key` in Python). Update `CLAUDE.md` repo map and the blueprint's stage table. | `test_one_door` with an empty allowlist; full suite twice in a row |
| 147 | done (s147) | **Stage 3a: reading from the new database.** `MEDIAMIND_INDEX=folders\|unified`, read inside the two doors only. In `unified`, `open_library_db(root)` opens `index.sqlite3` and creates TEMP views named like today's tables (volume and path prefix as escaped literals; `persons` view = person has a `person_folders` row here or a face under this folder). Test fixtures build `index.sqlite3` through `migrate`. | Read-only tests pass under both flag values |
| 148 | done (s149) | **Stage 3b: writing to the new database.** Explicit writes in `store/` for `unified` (no INSTEAD OF triggers: they break `lastrowid` and UPSERT). Add the tables stage 1 leaves out, each with a `folder_id`: scans, duplicates, flags, bindings, `pending_matches`, `route_choices`, organize and manifest records, arrivals, the shared store's tables; extend `migrate` and its count check to carry them through `id_map`. | The whole suite passes under `unified` too, with `busy_timeout` at 1 s in tests so a self-block fails instead of hanging |
| 149 | done (s152); the settle screen is built with row 150's confirm screen | **Stage 3c: ids and the unsettled.** Remap person ids in page addresses and `people_layout.json` through `id_map`; decide what happens to the roughly 170 index folders with no registered folder (orphans); the "to settle" list (split names, two names, faces named two ways, names against a "No") readable and answerable after the switch; a readable export of names, assignments, rejections and tags (`mediamind index export`). | Tests for each of the four settle kinds; export round-trip |
| 150 | done (s154): confirm screen and question window seen in the running app; People measured faster on the one index (WORK_SCHEDULING) | **Stage 3d: the switch.** The first-run confirm screen in the app (invoke `frontend-design:frontend-design` first; show dry-run counts, the "to settle" count, and "close MediaMind stable first"); backup with the SQLite backup API (keep 5); old databases checkpointed and made read-only, `MOVED` written; refuse on a SQLite older than the WAL-reset fixes; `mediamind index rollback` (never deletes, renames the new file). | Switch and rollback on a temp copy, end to end; screen measured in the running app |
| 151 | switched 2026-12-11; soak to 2026-12-25; his checks of People, Suggestions, Duplicates and undo open | **The real switch, with him present.** Dry run on the real data, copy first, then the switch, then his own check of People, Suggestions, Duplicates and undo. Start the two-week soak. | His checks pass; the engine log shows no index errors |
| 152+ | | **Stage 4, after the soak, one commit per item:** `global_people` links and their tables, `example_cache`, fingerprint copies, the 179-folder loops (single queries instead), the `MEDIAMIND_INDEX` flag, `_V1.._v18`, `_migrate_legacy_index`, `legacy_scrub`. `migrate_index.py` and the old files stay until he removes the old files himself. | Suite green after each; profiling before any move off the views |

**Row 150 also:** `unified_schema.py` needs the covering index `idx_faces_tiles` (folder indexes have it since schema v19); without it the people tree is slow again after the switch.

## Decisions already made (do not reopen without evidence)

- Views for reads, explicit `store/` SQL for writes. Reason: a trigger resets `lastrowid` (15
  uses), a view cannot take UPSERT (about 10 sites), and a delete through a child folder's view
  would remove a file its parent also holds.
- The two existing doors (`open_library_db`, `open_global_db`) stay the only doors; 213 call
  sites are not renamed. The one-line `_open_db` wrappers in routes stay.
- `discovery`, `folder_stats` and `media_index` databases are separate and out of scope.
- Both a `MOVED` marker (clear message, older engines promoted after session 143) and
  read-only old files (stops engines older than that, with a database error) are used.
- Settled silently: a user answer beats an automatic one; identical answers fold; the deepest
  folder's faces win; a cluster guess never replaces a name. Listed and answered later: two
  user answers that disagree, same name with unlike faces, a join blocked by "not the same",
  a name against a "No", two home folders.
