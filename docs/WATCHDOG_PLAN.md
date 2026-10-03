# Watched folders ("watchdog") and the Suggestions panel — plan

Status: plan, 2026-10-04 (session 104). Nothing here is built yet unless a section says so.
Read with `docs/PEOPLE_FOLDERS_AUTOFILE_PLAN.md` (filing into people's folders) and ADR-0009
(the watcher).

## 1. What the maintainer wants

He picks a few folders to watch: Downloads, a phone-import folder, a messaging app's media
folder. Whenever a picture or video lands in one of them, MediaMind, without being asked:

1. checks it for duplicates against **every file it has ever fingerprinted**, in any folder;
2. finds the faces in it and matches them to the people he has named anywhere;
3. files it into that person's folder when it is sure;
4. asks him when it is not sure, and tells him what it did, in one place he can see.

Example: a WhatsApp photo of Kestrel arrives in Downloads. Thirty seconds later it is in
Kestrel's folder, the strip says "Downloads: 1 new picture, filed to Kestrel", and the
Suggestions panel lists it under "Filed for you" with Undo. A second copy of the same photo
arrives a day later: it is not filed again; Suggestions says "Already in Kestrel" with
"Remove this copy" (asks first) and "Keep both".

## 2. What already exists (verified in code, 2026-10-04)

| Piece | Where | State |
|---|---|---|
| File-system watcher, native events, debounce, poll fallback | `backend/src/mediamind/core/watcher.py` | Works. Watches **every registered library** when auto-scan is on. Fixed today: a root that was only busy is now watched natively once it answers (was polled every 8 s for the whole session). |
| Per-file pipeline: hash (cached), duplicate check, face detect, match | `core/ingest.py::ingest_file`, `core/ingest_worker.py` | Works. Duplicate check is **inside one library only** (`_find_existing_match`). |
| Sorting new faces against names from every library | `api/app.py::_sort_by_named_examples` → `teach.apply_in_registry` | Works, but re-sorts the whole library and opens **every library database** on every batch (127 libraries here, 52 on the vault). |
| Recording what arrived, for Suggestions | `watch_arrivals` table, `GET pending?arrived=true` | Works. |
| Filing into people's folders (opt-in per folder), group pictures wait | `core/placement.py::auto_file_moves`, `execute_moves`, "auto-file" job | Built s100-101; never live-tested. |
| Watched folders settings page | `ViewModels/Settings/WatchedFoldersViewModel.cs` | Lists **all registered libraries** as "watched"; Add folder registers a library. |
| Suggestions panel (docked, badge on the toolbar) | `ViewModels/UserControls/MediaMind/SuggestionsViewModel.cs`, `SuggestionsPane` | Shows duplicates and "is this the same person?" cards for arrivals. |

## 3. Gaps

1. **Watched means every scanned folder.** Every Scan for People registers a library and the
   watcher watches all of them. That is 127 recursive watches here, 52 of them on the
   Cryptomator vault, where Windows change notifications are unreliable and a fallback poll
   re-lists every file. Immich documents the same limit: its folder watching "does not work"
   for network-mounted photos.
2. **Duplicates are only found inside one folder.** A download that already exists in
   `BANDS\KESTREL` is not recognised as a copy.
3. **Faces nobody has named go nowhere.** They sit as unnamed faces in the Downloads library;
   nothing ever asks about them.
4. **Every batch is slow on a big setup:** it opens all 127 library databases (offline vault
   folders cost a 5 s probe each) to gather examples.
5. **No single place says what happened.** Auto-filing runs as a job on the strip; questions
   go to Suggestions; copies are flagged silently.
6. **Files added while the app was closed** are never picked up: the watcher only sees live
   events, and the first poll only takes a baseline.

## 4. Decisions

**D1. Watching is explicit.** Only folders added under Settings → Watched folders (with
one-tap suggestions for Downloads, Pictures\Camera Roll and known messaging folders) are
watched. A folder scanned for people is indexed but not watched. Why: the user's intent is
"inbox" folders; watching the whole library tree costs I/O on the vault and froze folder
views. Migration: the first start after the change keeps watching folders that were added
through the settings page (they are marked in `libraries.json`, new field `watched: true`);
libraries created by scans become unwatched. The Watched folders page lists only watched ones.

**D2. One arrival pipeline, in this order, per file:**
1. *Settled:* the size is unchanged for 2 s and the file opens for reading (a download or copy
   in progress is not touched). Partial-download names (`.crdownload`, `.part`, `.tmp`) wait.
2. *Fingerprint:* content hash (sampled for large videos, as today) and, for pictures, the
   perceptual hash.
3. *Copy check across all folders* (D3).
4. *Faces:* detect and embed (the model loads on demand and unloads after 5 idle minutes, as
   today).
5. *Match* against the named examples from every folder (D5), with the existing thresholds:
   sure (`AUTO_SIM 0.45` plus margin), not sure (`0.32-0.45`), unknown.
6. *Act:* sure + the person has a folder + the watched folder files automatically → file it
   (D6). Not sure → a question in Suggestions. Unknown → the unknown pool (D4). Group picture
   → waits, as today.
7. *Say so:* one line on the strip per batch ("Downloads: 4 new — 2 filed to Kestrel, 1 needs
   an answer, 1 copy") and the Suggestions badge.

**D3. A global fingerprint index.** A new table in `global_people.sqlite3`:
`fingerprints(content_hash, size, phash, library_id, rel_path, seen_at)`, filled wherever a
file is hashed (`ingest.store_file_cache` is the single write point). An arrival whose content
hash is already there is an **exact copy**; a picture whose perceptual hash is within the
look-alike distance of one is a **look-alike** (numpy over the stored hashes: 20k pictures took
0.8 s in the s102 benchmark). A copy is never filed a second time and never deleted
automatically; Suggestions offers "Remove this copy" (Recycle Bin, asks first) or "Keep both".
This index also makes the Duplicates page able to check a new subfolder against its library
without re-reading the library (replacing today's "check the whole folder" notice).

**D4. Unknown faces become a question only when they repeat.** Following Immich's rule (a new
person needs at least 3 similar faces; a single face is a stranger until proven otherwise), an
unknown face joins an unnamed group if it is within the same-person distance of it, and a new
group is created only when 3 similar unknown faces exist across arrivals. A group of 3 or more
appears in Suggestions as "New face in 3 new pictures — who is this?" with Name / Not someone I
know. One-off faces stay in the pool and are re-checked on each batch, so the third picture of
a new friend triggers the question. Naming the group makes its faces examples and sorts again,
the same way "Someone new" works in Needs your check today.

**D5. Examples are cached globally.** `global_people.sqlite3` keeps the named examples
(name, embedding, library) and is updated when examples change (naming, removing examples, a
Yes in review). An arrival batch reads one table instead of opening every library database,
and an offline library no longer slows it down. The per-library sort stays for scans.

**D6. Filing rules.** Only sure matches of a person who has a folder, in a watched folder whose
"File new pictures into people's folders" is on (off by default, as today). Moves are
copy-then-delete through the journal, so a crash never loses a file, and each batch is undoable
from Suggestions and the strip. A file already in the person's folder (D3) is not moved. A
group picture waits for its answer, as today. Video: filed when a sure match is found in its
sampled frames, same as pictures.

**D7. Files added while the app was closed are caught up.** On start, and when a watched
folder comes back online, the watcher lists the folder once and compares it with the index;
anything new goes through D2. This is the only full listing, and it runs once.

**D8. The vault.** Native change events are tried first. Where they fail, a watched folder is
polled every 60 s (not 8 s), and only watched folders are polled. A folder that does not answer
is retried later, never polled meanwhile (built today).

**D9. Safety is unchanged:** nothing is deleted without a confirmation; every move is journaled
and undoable; every answer is durable across rescans.

## 5. The Suggestions panel: what it shows

It is the inbox for everything that happened **without the user starting it**: arrivals in
watched folders. Questions from a scan the user started stay in Who's who (decided s102, kept).

Sections, top to bottom, each hidden when empty:

1. **Filed for you** — the last batches that were filed: thumbnail strip, "4 pictures moved to
   Kestrel's folder", **Undo**, **Open folder**. Clears itself after 7 days or when dismissed.
   This is the cause-and-effect line for automatic work.
2. **Is this Kestrel?** — not-sure matches in arrivals, one card each, the same answers and keys
   as Needs your check (Yes, No, Ignore face, Someone else), the picture opens full size beside
   the answers. Grouped by person.
3. **Who is this?** — new face groups (D4) with their faces, Name / Not someone I know.
4. **Copies** — arrivals that already exist (D3): both pictures side by side, where the other
   copy lives, **Remove this copy** / **Keep both**.
5. **Group pictures** — arrivals with several named people waiting for a folder answer.

Empty state: "Nothing new. Watching Downloads and 2 other folders." with **Watch a folder…**.
The toolbar button shows the count of cards waiting; the strip names the panel when a batch
leaves something in it.

## 6. Phases

| Phase | Work | Proof |
|---|---|---|
| W1 | `watched` flag on libraries; watcher and poll only for watched; settings page lists them; migration | Backend tests; live: scan a folder, check it is not watched; add Downloads, check it is |
| W2 | Settled-file detection, catch-up on start (D7), 60 s poll fallback (D8) | Tests with a file growing on disk; live copy of a large video into the test inbox |
| W3 | Global fingerprint index (D3), filled by `store_file_cache`; arrival copy check; Duplicates subfolder check uses it | Tests: exact and look-alike across two libraries; live: copy a picture from one test folder into the inbox |
| W4 | Global example cache (D5); arrival matching reads it | Test: batch with an offline library takes no probe time |
| W5 | Unknown-face pool and groups (D4) | Tests: 2 similar unknown faces = no question, the 3rd = one group |
| W6 | Suggestions sections 1-5, strip summary line | Live on `test/inbox` with all five kinds, UIA measurements, screenshots in `test/` |
| W7 | Filing live test (never done since s101): sure match, copy, group picture, undo | Live on test folders only |

Each phase ends with its tests green and a build; W6-W7 need the running app.

## 7. What the maintainer can still change

- The unknown-face threshold (3 pictures) and the Copies default (ask; never remove on its own).
- Whether "File new pictures into people's folders" should be on by default for Downloads (plan: off).
- Which folders the one-tap suggestions offer.
