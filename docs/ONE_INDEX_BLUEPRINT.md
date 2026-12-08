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

- `volumes(id, key UNIQUE, root)` — `key` is `serial:<volume serial>` for a local drive,
  `share:<\\server\share>` for a share or vault (a mapped letter is first turned into its
  share, so one vault is never keyed twice), and `unmounted:<root>` for a drive that is away
  at migration time, resolved when it returns. A marker file for vaults and shares comes in
  stage 3, because stage 1 writes nothing into the user's drives.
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
