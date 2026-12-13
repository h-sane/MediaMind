# One index database for the whole app

Status: accepted 2026-12-07. Built; the real data was switched on 2026-12-11. What still works folder by folder
is listed in `docs/ONE_INDEX_BLUEPRINT.md`.

MediaMind keeps **one index database in app data**, for every folder on every drive.
A folder the user adds becomes a row in it and a filter on file paths, not a database of
its own. A person is **one record**, with faces in any number of folders.

## Why

Folders got their own database so that a folder's data could travel inside it. ADR-0004
moved the index off the drive into app data, so that reason is gone and only the costs
remain:

- A person is stored once per folder and stitched together by name at read time.
- Every cross-folder view opens each database in turn, and gets slower with every folder.
- Folders inside folders index the same files twice and disagree about them.
- A second store (`global_people.sqlite3`) copies fingerprints, face examples and person
  links out of the folder databases, and those copies have to be kept in step.
- SQLite attaches 10 databases by default (125 at most), and in WAL mode a change across
  attached databases is not atomic, so a file moving between folders cannot be one
  transaction.

Established media managers keep one catalog spanning folders and drives, and treat folders
and volumes as rows with an online or offline state.

## Rejected

- **One database per drive.** A person's pictures span drives, so the stitching stays. A
  vault or network share is not a volume Windows can identify.
- **A shared summary over the folder databases.** This is today's shape. A second copy of
  the truth is the thing that drifts.

## Rules the design must keep

1. **A file is indexed once**, as (volume, path inside the volume), however many added
   folders contain it.
2. **A volume is identified without its drive letter**: volume serial and GUID where
   Windows has them, plus a small marker file with a random id for vaults and shares.
3. **Offline is a state, never a deletion.** A missing drive marks its files offline. Nothing
   is removed from the index because it could not be read.
4. **One writer at a time.** Reads never write. Writes are short transactions; hashing,
   inference and clustering happen outside them.
5. **People are matched incrementally.** New faces are compared with existing people and only
   the unnamed ones are clustered. Reclustering every face does not scale in one index.
6. **User decisions are backed up automatically.** Names, assignments and rejections cannot
   be rebuilt by rescanning, and one file now holds all of them: rotating backups through
   SQLite's backup API, plus a readable export.
7. **The index stays on a local disk**, never on a network share, vault or removable drive.
8. **Library ids stay valid** in the API, the CLI and page addresses; they name an added
   folder.

## Migration

Build the new database beside the old ones, merging files by volume and path. People merge by
existing links first, and by name only when their faces also match: two different people can
share a name, so a doubtful pair stays separate and is asked about. Where two folder indexes
disagree, a user's answer beats an automatic one, and two user answers that disagree go to a
list for the user to settle, never resolved silently. Verify the counts of files, faces, named people and user decisions. Keep the
old databases untouched until the user confirms.

## Open facts to test before building

- Whether a Cryptomator vault keeps the same UNC path and volume identity across unlocks.
  Rule 2's marker file covers it if not.
- The WAL-reset race in SQLite (fixed in 3.51.3, 3.50.7 and 3.44.6). The development
  environment runs 3.45.1, which predates the fixes, and the app and the CLI write the same
  file: ship a fixed version.
