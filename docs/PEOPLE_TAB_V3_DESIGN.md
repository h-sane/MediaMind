# People tab V3 — one place to find anyone and everything they are in

Status: design and build plan, 2026-12-14. Replaces the page described in
`PEOPLE_VIEW_V2_DESIGN.md` (s93/s94), which still reads the per-folder data shape, opens a
person only as a pop-up of a few faces, and has no tags, no "all their files" and no export.

## What the page is for

Two questions, answered in a fraction of a second:

1. **"Show me everything with this person (or these people)."** Their own folder (the destination
   folder the user set) holds most of it, but not everything: group pictures the user chose to keep
   elsewhere, event folders scanned for faces but never sorted (a wedding), files in other
   libraries. The People tab is the one place that shows all of it together and can export it.
2. **"Show me this group."** How people relate comes from the folders: a top scanned folder holds
   group folders, a group folder holds the members' own folders (`bands` → `orbit` → each member).
   The tab lets the user walk that structure like Explorer, and pick several members at once.

In V3 nothing on this page moves a file. Merge, tags, pins and hide are index or layout changes; export
only reads files and writes one new zip. V4 (`PEOPLE_TAB_V4_DESIGN.md`) gives each person a page that
also moves files and corrects faces; where the two differ, V4 holds.

## The page

```
[ People | Folders ]  [ search names and tags…        ]  [Not named yet] [Hidden (3)] [Select]
Same person?   (o) Nettle  ↔  (o) Netle   96%   [Same person] [Different]     ‹ 1 of 4 ›
Pinned   (o) (o) (o) [bands folder]
Tags     [All 412] [family 9] [friend 23] [orbit 5] …
-----------------------------------------------------------------------------------------
(o) (o) (o) (o) (o) (o) (o) (o)        virtualized grid of circular faces, name + file count
```

- **Same person?** at the top: pairs of named people whose faces look alike (the rule the People
  view already used, `same_person.pairs`: centre of each person's faces and their cached examples,
  similarity ≥ `MERGE_SUGGESTION_MIN_SIM`, names sharing a word first). One pair at a time with
  arrows; Same person folds one name into the other (`POST /people-view/same-person`, the existing
  merge), Different remembers the pair (`not-same-person`). Hidden when there is none.
- **Search** matches names and tags in one box, as you type, case- and accent-insensitive. A tag
  search shows everyone carrying the tag (`orbit` shows the group's members). Typing a person's
  name shows that person; Enter on a single result opens them.
- **Tags** are free words on a person (family, friend, a group's name), several per person. Chips
  under the search box filter by tag with their counts. A person's tags are edited on their page.
  Folder groups also act as tags without typing anything: a person whose folder sits inside
  `bands/orbit` matches a search for `orbit` (shown as a grey "folder" tag, not stored).
- **Select** turns on tick boxes on the tiles; with people ticked a bar offers **Show their files**
  with **Any of them / All together**. That opens the files page for the set.
- **Pinned** and **Hidden** carry over from V2 unchanged (same `people_layout.json` keys).

### A person's page (in the tab, Back returns to the grid)

```
‹ Back   (o) Nettle  [rename]   family  friend  [+ tag]                     [Open their folder] [Export…]
         1,204 files · 1,150 in their folder · 54 elsewhere (31 group pictures, 23 in other folders)
[ All | In their folder | Elsewhere ]                                      sort: newest ▾
[thumb][thumb][thumb][thumb][thumb][thumb]  … virtualized, thumbnails load as they scroll in
```

- **All** = every file in their destination folder (with or without a found face) + every file
  anywhere holding one of their faces + every file tagged with them by hand. Each file appears
  once. A file outside their folder is marked with where it is.
- **Export…** asks where to save `<name>.zip` and runs a job (progress on the page; the zip is
  written beside as `.part` and renamed when complete; files stored, not recompressed, so it runs
  at disk speed). It exports what the current tab shows.
- Several people: the same page, titled with their names, with the Any / All switch.

### Folders (how people relate)

```
‹ bands › orbit                                                        [Show everyone's files]
Folders   [members folder: (o)(o)(o) 5 people · 2,310 files] [tour 2025: (o)(o) 3 people · 180 files]
People    (o) Nettle  (o) Jasper  (o) Wren          ← people whose own folder is directly here
Files     [thumb][thumb]…                            ← files lying in this folder itself
```

- The roots are the registered folders that are not inside another registered folder. Every level
  lists its subfolders that hold faces or someone's own folder, each with a stack of the faces
  most often found below it and counts; then the people whose own folder is at this level; then the
  files directly in the folder.
- A folder that is someone's own folder opens their person page (it shows the folder's files and
  their pictures elsewhere, which is exactly the "all of them" view).
- **Show everyone's files** = the several-people page for everyone found below this folder.
- Collections (V2's manual groups) stay as top-level cards in this view.

## Engine

`core/people_hub.py` reads the one index (ADR-0013) once and keeps a snapshot in memory; every
answer after that is made from the snapshot plus, for file lists, one batched read of the rows
asked for.

| Part | How it is read | Kept as |
|---|---|---|
| who is who | `people_overview.load_overview` (the same union of person number, name key and global link that Who's who uses) | `Person` per identity, Same person? pairs |
| folders | one pass over `files`, only paths under registered folders (`core/people_files.py`) | a folder tree with file ids and totals rolled up |
| faces | `faces` with a person, and `manual_tags` | per person: the set of file ids they are in |
| own folders | `placement.primary_folders`, else `person_folders.primary_folder_path` | per person: their folder in the tree and its file ids |
| tags, pins, hidden, collections | `people_layout.json` | as they are |

The two halves (who is who, and folders + faces) are read in parallel on two connections.

**Freshness.** Each read checks `PRAGMA data_version` on one connection kept for it
(`unified_views.index_version`, O(1)) and the modified times of `people_layout.json` and
`libraries.json`.

- After a write that went through the engine (a name, a merge, a move), the next read waits for a
  new snapshot, so the page never shows the state before the user's own change.
- After a change made behind the page (a scan, the watcher, another program) the page keeps
  answering at once from the snapshot it has, and a new one is made in the background, at most
  once every 5 seconds while a scan keeps committing. The read after it has finished gets it.
- Setting tags changes the snapshot in place; it never re-reads the index.

**Endpoints** (`api/routes/people_hub.py`, all under `/v1`):

| Endpoint | What | Cost |
|---|---|---|
| `GET /people-view/hub` | everyone (id, name, counts, tags, folder tags, their folder, face for the tile, pinned), tag chips with counts, Same person? pairs, hidden, collections | O(P) once per snapshot, then the same bytes: O(1) |
| `POST /people-view/files` `{people, part, together}` | one person (part `all`, `home` = their own folder, `elsewhere` = the rest), or several (any of them, or `together` = files with all of them) | O(k log N) to fetch k rows by id; set work O(Σkᵢ) for any, O(min kᵢ · n) for together |
| `GET /people-view/folders?path=` | one level of the Folders view: crumbs, folder tiles with file and people counts, the person a folder belongs to, up to 4 faces per tile | O(children + people below shown) from the tree |
| `GET /people-view/folder-files?path=&below=` | every file in and below a folder (or, with `below=false`, only the ones right in it), newest first | O(k log N) |
| `PUT /people-view/people-tags?person=` `{tags}` | set a person's tags | O(1) layout write + O(P) to redo the chips |
| `POST /people-view/export` `{people, part, together, to}` | zip those files into `to` as a job (`people-export`) | O(bytes), files stored, not compressed |
| `GET /people-view/persons/{folder}/{n}/thumbnail` | a person's face (existing route, disk cache) | O(1) after the first time |

Making a snapshot is O(N + F + P) for N files, F faces and P people, plus who-is-who. Search on the
page runs over the hub answer in memory: O(P) per key press, no request.

P = people, N = files in the index, k = files in the answer, n = people asked for. A files list
carries only what a tile needs (`[id, folder index, name, kind, size, time]` with the folders
listed once), and the app asks for thumbnails only for tiles on screen through the existing
`/v1/fs/thumbnail` cache.

**Export.** The zip is written as `<name>.part` beside the target and put in place with a hard
link (or, on FAT/exFAT, a check and a rename), so an existing file is never replaced and a
cancelled or failed export leaves nothing behind. Files that vanished since the list was made are
skipped and counted. Clashing names inside the zip get " (2)".

**CLI.** `mediamind people list|files|tag|export` runs the same code (`cli_people.py`).

**Speed fixes found while measuring** (these also make Who's who faster):

- `unified_overview.folder_people`: the planner picked the covering faces index for the "seen in"
  read when the index had no statistics (7.9 s on 10,000 files). A unary `+` keeps it on
  `idx_faces_file`: 0.01 s.
- `teach._faces_with_hash(named_only=True)`: reads only files whose hash a person was named on,
  instead of every face (0.78 s to 0.28 s on 200,000 files).
- `same_person.pairs`: examples grouped by name key once, instead of a scan of all examples per
  person (O(P·E) to O(P + E)).

## Build stages

1. **Engine** (this doc's Engine section): `core/people_hub.py`, `api/routes/people_hub.py`,
   tags in `people_layout.json`, export job `people-export`, CLI `mediamind people files|tag|export`,
   tests, benchmark. The V2 `/overview` keeps working until stage 3 switches the page.
2. **The page**: People grid, Same person?, search and tag chips, person page with All / In their
   folder / Elsewhere, export, tags editor, Select → several people.
3. **Folders view** (removed from the app 2026-12-26, see `PEOPLE_TAB_V4_DESIGN.md`; its engine routes remain): the V2 Folders view stays (its tree already follows the folders: top folder,
   group, member folders, with collections and pins), and gains what was missing. Each folder
   card says "N people · M files" (`files` on each folder node of `/overview`, the subtree total
   summed once per snapshot, so O(1) a card). Inside a folder, **Files here** and **Everything
   inside** open the person pop-up on that folder (`/folder-files?below=`, O(files in it) or
   O(files and folders below)), with the same zip export (`/export` with `folder` and `below`).
   The sidebar's People group pages are unchanged.

## Decisions

- Tags live in `people_layout.json` beside pins, under the person's name key (`n:<name key>`, or
  the entry id for someone not named), and are read from every key the person has, so a merge keeps them. Not a new index
  table: they are a view preference, like pins, and need no migration.
- The People tab shows named people; people not named yet stay one switch away ("Not named yet")
  because Who's who is where they get names.
- Folder tags (a person's folder inside `bands/orbit` matches `orbit`) come from the path, never
  stored, so they follow the disk.
- One index only. The People tab reads `index.sqlite3`; with the per-folder files (before the
  switch) the endpoints answer with an empty page and say why.

## Measured

`backend/scripts/bench_people_hub.py` makes a synthetic one index and times the real HTTP routes
(median of 5, Linux container, warm disk cache). Names are made up ("Person 0001",
`music/group_001/member_01`).

| Answer | 3,000 people, 200,000 files, 340,000 faces (129 MB) | 500 people, 40,000 files (25 MB) |
|---|---|---|
| first read (snapshot made) | 1,834 ms | 361 ms |
| everyone (the page opens) | 8.7 ms | 2.4 ms |
| one person, all files | 4.5–4.8 ms (122–166 files) | 3.7–4.0 ms |
| one person, their own folder | 3.9 ms | 3.0 ms |
| one person, elsewhere | 4.8 ms | 4.6 ms |
| 5 people, any of them | 9.8 ms (635 files) | 8.4 ms (738 files) |
| 2 people, together | 3.1 ms | 3.3 ms |
| Folders: top | 3.8 ms | 3.3 ms |
| Folders: 250 group tiles | 6.0 ms | 4.1 ms (41 tiles) |
| Folders: one group | 2.9 ms | 3.8 ms |
| everyone's files in a group | 6.5 ms (559 files) | 6.8 ms (683 files) |
| search (in memory, per key) | 0.1 ms | <0.1 ms |
| is anything new? (every read) | <0.1 ms | <0.1 ms |
| read right after a scan changed the index | 3.3 ms (old snapshot) | 3.5 ms |
| new snapshot, in the background | 1,804 ms | 286 ms |

The snapshot is the one slow step, and it happens once after the engine starts (or once in the
background after a scan). Of its 1.8 s, 1.6 s is who-is-who, which Who's who itself already pays
on every open; the folder tree is 0.35 s and faces 0.19 s.
