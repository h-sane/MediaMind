# One index: build blueprint

How `docs/adr/0013-one-index-for-the-whole-app.md` gets built. Today 163 calls in 40
engine files open a folder index or the shared people store, so this goes in stages that
each leave the app working.

## Stages

| # | Stage | The app uses | State |
|---|---|---|---|
| 1 | New database and `mediamind index migrate`, beside the old ones | old | this stage |
| 2 | One data-access layer: every reader and writer goes through it, still on the old files | old | next |
| 3 | The layer switches to the new database; backups and export; `index migrate` becomes the first-run step he confirms | new | |
| 4 | Delete the stitching: `global_people` links, example cache, fingerprint copies, per-folder fan-out | new | |

Stage 2 is the bulk of the work and the reason stage 3 can be one switch. Nothing runs the
migration by itself: the stable and dev apps share app data, so it is a command until stage 3.

## Schema

Everything is in `<app data>/index.sqlite3`.

- `volumes(id, key UNIQUE, root)` — `key` is `serial:<volume serial>` for a drive letter and
  `share:<\\server\share>` otherwise. A marker file for vaults and shares comes in stage 3,
  because stage 1 writes nothing into the user's drives.
- `folders(id, volume_id, path, name, watched, watch_faces, role)` — `id` is today's library id.
- `files(id, volume_id, path, path_key UNIQUE per volume, kind, size, mtime, content_hash,
  decoded_ok, phash)` — `path` is from the volume root; `path_key` is its casefold, because
  Windows paths ignore capitals.
- `persons(id, auto_label, name, provider_id, centroid, primary_folder_path)` and
  `person_folders(person_id, folder_id, membership)` — member or guest is a fact about a
  person in a folder, not about the person.
- `faces` — as today, one set per file however many folders held it.
- Answers, keyed by content, box and frame as today: `face_assignments`, `rejected_matches`,
  `rejected_face_regions`, `rejected_person_files`.
- `manual_tags(volume_id, path, person_id)`, `no_face_kept(volume_id, path)`.
- `dismissed_merge_suggestions(person_a_id, person_b_id)`.
- `migration_conflicts(id, kind, detail)` — what the user has to settle.

Stage 1 carries only what cannot be rebuilt, plus files, faces and people. Duplicate scans,
flags, bindings, suggestions, move history and the shared store's tables stay where they are
until stage 3 moves them; each needs its reader moved at the same moment.

## Merge rules

1. **Folders**: deepest first, so the closest folder's faces describe a file two folders hold.
2. **People**: join the pairs linked in `global_people`. Then join the same name and provider
   only when the face centroids are at least `SUGGEST_MATCH_THRESHOLD` (0.5) alike. A same
   name below that stays two people and is listed.
3. **Names on faces**: a user's assignment beats a cluster's. Two user assignments to
   different people for one face are both left out and listed. So is a user's name for a face
   against a "No" for that same person from another folder.
4. **Counts**: every source answer must end up carried, folded into an identical one, or
   listed. The command fails otherwise.

## Safety

- The old databases are opened read-only and never changed.
- The build goes to `index.building.sqlite3` and is renamed only after the counts pass.
- A dry run (the default) builds into a temporary folder and prints the report.
- A folder whose index cannot be read stops the migration: a partial index would look
  complete.

## Left for stage 3

Backups of the new file (SQLite backup API, rotating) and a readable export; the SQLite
version (3.45.1 predates the WAL-reset fix); volume marker files; manifests under
`library_index/<key>/manifests/` stay where organize undo points, so that folder is never
deleted wholesale.
