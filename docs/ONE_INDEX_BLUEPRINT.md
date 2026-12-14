# One index: build blueprint

How `docs/adr/0013-one-index-for-the-whole-app.md` gets built. Today 163 calls in 40
engine files open a folder index or the shared people store, so this goes in stages that
each leave the app working.

## Stages

| # | Stage | The app uses | State |
|---|---|---|---|
| 1 | New database and `mediamind index migrate`, beside the old ones | old | done (s141) |
| 2 | One data-access layer: every reader and writer goes through it, still on the old files | old | done (s146): writes live in `store/`, lookups by path in `store/file_lookup.py`, `tests/test_one_door.py` enforces it |
| 3 | The layer switches to the new database; backups and export; `index migrate` becomes the first-run step he confirms | new | 3a done (s147): reads, read-only, behind `MEDIAMIND_INDEX=unified` |
| 4 | Delete the stitching: `global_people` links, example cache, fingerprint copies, per-folder fan-out | new | |

Stage 2 is the bulk of the work and the reason stage 3 can be one switch. Nothing runs the
migration by itself: the stable and dev apps share app data, so it is a command until stage 3.

## Schema

Everything is in `<app data>/index.sqlite3`.

- `volumes(id, key UNIQUE, root)` — `key` is `serial:<volume serial>` for a local drive,
  `share:<\\server\share>` for a share or vault (a mapped letter is first turned into its
  share, so one vault is never keyed twice), and `unmounted:<root>` for a drive that is away
  at migration time, resolved when it returns. A marker file for vaults and shares comes in
  stage 3, because stage 1 writes nothing into the user's drives.
- `folders(id, volume_id, path, name, watched, watch_faces, role)` — `id` is today's library id.
- `files(id, volume_id, path, path_key UNIQUE per volume, kind, size, mtime, content_hash,
  decoded_ok, phash)` — `path` is from the volume root; `path_key` is its casefold, because
  Windows paths ignore capitals.
- `persons(id, auto_label, name, provider_id, centroid)` and
  `person_folders(person_id, folder_id, membership, primary_folder_path)` — member or guest, and
  the home folder (a path relative to that folder), are facts about a person in a folder.
- `faces` — as today, one set per file however many folders held it.
- Answers, keyed by content, box and frame as today: `face_assignments`, `rejected_matches`,
  `rejected_face_regions`, `rejected_person_files`.
- `manual_tags(volume_id, path, person_id)`, `no_face_kept(volume_id, path)`.
- `dismissed_merge_suggestions(person_a_id, person_b_id)`.
- `migration_conflicts(id, kind, detail)` — what the user has to settle.
- `id_map(library_id, kind, old_id, new_id)` for people, faces and files. Stage 3 moves
  tables that hold old ids (`folder_binding_members`, `route_choices`, `pending_matches`,
  `global_person_links`, `unknown_faces`, the id lists in `binding_suggestions` and
  `folder_bindings`) by this map, never by re-deriving the merge.

Stage 1 carries only what cannot be rebuilt, plus files, faces and people. Duplicate scans,
flags, bindings, suggestions, move history and the shared store's tables stay where they are
until stage 3 moves them; each needs its reader moved at the same moment. Among those are
user answers that stage 1's counts therefore do not cover, and stage 3's must: dismissed and
resolved duplicates, dismissed flags, folder bindings, review decisions in
`pending_matches`, group rules, and the undo history.

## Merge rules

1. **Folders**: deepest first, so the closest folder's faces describe a file two folders hold.
2. **People**: join the pairs linked in `global_people`, then the people two folders put on the
   same face (never joining two different names; that is listed). Then join the same name and provider
   only when the face centroids are at least `SUGGEST_MATCH_THRESHOLD` (0.5) alike. A same
   name below that stays two people and is listed. A join that would bring together a pair
   the user answered "not the same" (`dismissed_merge_suggestions`, `dismissed_global_links`),
   directly or through a third person, is not made and is listed. Two different home folders
   in one joined person are listed.
3. **Names on faces**: two records are about one face when `find_assignment` would say so (box
   overlap of 0.5 and the same video frame), not only when the boxes are equal. A user's
   assignment beats a cluster's. Two user assignments to different people for one face are
   both left out and listed. So is a user's name for a face against a "No" for that same
   person from another folder.
4. **Counts**: every source answer must end up carried, folded into an identical one, or
   listed. The command fails otherwise.

## Safety

- The old databases are opened with `mode=ro` (never `immutable`, which would skip the
  write-ahead log) and each is read inside one transaction. They are never changed.
- The build goes to `index.building.sqlite3` and is renamed only after the counts pass.
- A dry run (the default) builds into a temporary folder and prints the report.
- A folder whose index cannot be read stops the migration: a partial index would look
  complete.

## Two people with one name

Today a name is the glue: `example_cache.name_key`, `group_rules`, `home_prompt_dismissed`,
`pick.everyone` and renaming all go by it. Where the merge keeps two same-name people apart,
stage 3 must move those to person ids and show the two apart (home folder under the name).
Until the report shows how many such pairs there are, assume it is needed.

## Left for stage 3

Backups of the new file (SQLite backup API, rotating) and a readable export; the SQLite
version (3.45.1 predates the WAL-reset fix); volume marker files; manifests under
`library_index/<key>/manifests/` stay where organize undo points, so that folder is never
deleted wholesale.

## Build plan for stages 2 to 4 (s142)

Stage 1's dry run on a copy of the real indexes passed its own count check (179 folders, 171
with an index; 88,762 file rows became 84,956 files, 82,781 face rows 75,953 faces, 4,988 people
4,058; 94 items to settle). The design below came from a planning pass over the code.

**Stage 2: make the two existing front doors the only doors.** `open_library_db(root)` and
`open_global_db()` already are what 213 call sites use. Only `core/example_cache.py` and
`store/fingerprints.py` open an index file themselves. Steps: a `sqlite3.Connection` subclass
(`IndexConn`, carries `root`) as `factory` of both doors; remove those two bypasses; move the
roughly 45 write statements outside `store/` into `store/` functions and the 15 lookups by
path with them; a guard in both doors that raises when `<app data>/library_index/MOVED` exists
(an older engine then refuses instead of drifting); `tests/test_one_door.py` fails on any open
outside the doors and any write to index tables outside `store/`, starting with an allowlist
that each commit shrinks.

**Stage 3: switch behind the doors.** `open_library_db(root)` opens `index.sqlite3` and creates
TEMP views named like today's tables, so read SQL stays unchanged (volume and path prefix are
literals in the view; a `persons` view includes people with a face under the folder). Writes go
through explicit SQL in `store/`, not INSTEAD OF triggers (they break `lastrowid`, UPSERT and
shared-file deletes). A request holding two connections to one file would block itself: commit
before another connection writes, or pass one connection. Flag `MEDIAMIND_INDEX=folders|unified`;
the whole suite runs under both. The tables stage 1 leaves out (duplicate scans, flags,
bindings, pending matches, organize records, arrivals, the shared store's tables) join the
schema with a `folder_id` and move through `id_map`. First run: confirm screen with the dry-run
counts and the "to settle" count, then `migrate --apply`, a backup, a readable export of names
and answers, old databases made read-only and `MOVED` written. `mediamind index rollback`
reverses it and renames, never deletes. Needs a SQLite version with the WAL-reset fixes.

**As built in 3a** (`store/unified_views.py`): every folder-index table is either narrowed from
the new database (files, faces, persons, answers, tags), read from the old folder index
because it is not migrated and holds no ids, or read from it with its ids translated through
`id_map`. `tests/test_unified_reads.py` fails on a table with no treatment. A folder is found
by its library id, never by asking the drive, so a locked vault still reads. The shared people
store is still the old file, so its links hold old person ids until 3b.

**As built in 3b so far** (s148): the folder tables live in `index.sqlite3` with a `folder_id`
(`migrate` carries them through `id_map`), and the unified connection is writable. Writes name
`main.<table>` and fence themselves with a subquery on the folder's view; what differs between the
two modes is in `store/scoped.py`. Deleting a person from a folder removes only that folder's
`person_folders` row while others hold the person. A folder keeps its records by volume and path,
so a new library id takes them over. All folders now share one write lock. The shared people store's
tables are in `index.sqlite3` too: `open_global_db` opens it, and `migrate` carries every row
through `store/migrate_shared.py` (person and face ids translated, rows about something gone left
behind and counted, move records keeping their rowid). The index is built aside and renamed into
place, because another thread can otherwise open it half-built. `MOVED` stops only the old files.

**Stage 4**, after two weeks on the new index with no rollback: delete the links, example cache,
fingerprint copies and the per-folder loops, one commit each.

Order of stage 2, riskiest first: A scan and teaching writes; B the shared people store (two
connections); C moves, organize, undo; D duplicates; E read-only routes and the CLI. One commit
per group, the suite green and the app on the old files after each.

## Reads of every folder (moved during the soak, 2026-12-13)

The switch moved the data but left readers asking each folder in turn, which is as slow as before. These
now ask the index once, and rollback is unaffected because the folder-index code paths are unchanged:

- Named faces for matching and for "It's someone else" (`example_cache`): no copy table is built or read.
- Suggestions: only folders with a flag or an open question about an arrival are opened.
- A person's picture from another folder: one query for who has the name.
- Startup no longer copies every folder's file hashes into `fingerprints`.
- Recent arrivals for Suggestions and the inbox (2026-12-14): only watched folders that took a file in
  during the arrival window are opened; the index says which in one query.
- A guest's pictures from other folders ("examples elsewhere", 2026-12-14): one pass over the person's
  faces, where it used to work out every named example in the index to find who has the name and then
  open each of those folders.
- The People sidebar (2026-12-14): every folder's people tree comes from one request,
  `GET /v1/people-trees`, answered in one pass over the index. The app falls back to asking each folder
  when the engine is older.
- "Ready to move" counts from every folder: only folders holding someone named are opened.

Move used to plan from every registered folder, opening each and reporting its name ("Reading <folder>"
on the activity card), twice per Move. Since 2026-12-14 it takes only the folder you are in, so it opens
that one (`placement.inbox_plan`).

Stage 4 is now deletion only. Still per folder by design: a correction is carried only to the folders
that hold the file (a twin face row of the same picture still gets the answer), Move from all folders (each folder is its own
undoable batch) and the Suggestions to-do lines (each folder's own counts, kept for a minute). The old
`GET /v1/global/move-suggestions` still reads each linked folder, but the app no longer calls it.

## Known limits with nested folders (accepted at row 150)

Two registered folders, one inside the other, share their files in one index. Left as they are until stage 4:

- A rescan of the inner folder replaces its faces, so the outer folder's open questions about them go; the
  next sort asks again. No name or "No" is lost: those are keyed by the picture, not the face row.
- A scan blends a person's average face with the scanned folder's weight only, so it leans toward the last
  folder scanned. Matching uses the named examples of every folder, which this does not touch.
- Automatic labels (`Person_001`) can repeat between folders. They are placeholders, never an identity.

Commit points were checked: face scans and arrivals commit file by file, so no scan holds the one write
lock while it reads from a drive.
