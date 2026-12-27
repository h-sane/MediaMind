# Watched folders ("watchdog") and the Suggestions panel — plan

Status: plan, 2026-10-04 (session 104); the maintainer's answers folded in the same day (session 105).
**W1 (explicit watched folders) is built.** W2-W8 were built together in session 106 against the
contract in §8; see that session's handoff for what was verified.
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

**D1. Watching is explicit (built, s105).** A folder scanned for people is indexed but not
watched. The maintainer (2026-10-04): after every scan, ask whether to watch it; also reachable from
the folder view; watching a folder watches all its subfolders; when subfolders are already
watched, say so ("x, y, z already being watched, add the others too").
- *After a scan:* the strip asks "Watch BANDS for new pictures and videos?" with **Watch** /
  **Not now**, for every scan the user started (people or duplicates), on any page. Not asked
  when the folder, or a folder above it, is already watched. With watched subfolders: "Kestrel
  and Xylo are already watched. Watch the rest of BANDS too?" / **Watch all of BANDS**.
- *Folder view:* an eye toggle **Watch** next to Scan for People, lit while the folder is
  watched itself or through a watched folder above it. Pressing it in a covered subfolder says
  which folder covers it. Results show on the strip (8 s), errors stay.
- *Settings → Watched folders* lists only watched folders; **Add folder…** and the suggested
  inboxes (Downloads etc., now shown regardless of the old auto-scan setting) watch;
  **Stop watching** only unmarks (the library and all its names and answers stay).
- *Storage:* `libraries.json` field `watched` (missing = false). `GET /v1/libraries/watch`
  (`path` or `library_id`) returns `watched`, `covered_by`, `watched_inside`;
  `PUT /v1/libraries/watch {path, watched}` registers a never-scanned folder when turning on.
- *Watcher:* one recursive OS watch per watched folder that is not inside another watched
  folder (a watched child keeps its own mark and gets its own watch if the parent is turned
  off); a folder turned off has its OS watch removed. The poll fallback runs every 60 s, only
  for watched folders. The global auto-scan setting no longer gates library watching; its
  "system" value still drives the whole-drive discovery tally.
- *Migration:* every existing library starts unwatched. The maintainer's settings had auto-scan
  "off", so nothing was being delivered before; the change removes the 127 idle recursive
  OS watches (52 on the vault) that were scheduled anyway.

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

**D3. A global fingerprint index.** The maintainer asked (2026-10-04) whether comparing each new file
with every other file is too expensive. It is not, with this index: an exact copy is one
indexed lookup by content hash (microseconds, whatever the library size); a look-alike compares
the new pictures' 64-bit perceptual hashes with all stored ones at once in numpy (a few seconds
per batch even for a very large collection), once per batch, not per
file; faces are compared with the named examples (thousands), not with every face. The cost
that does matter is reading the new file once to hash it, which happens anyway.
 A new table in `global_people.sqlite3`:
`fingerprints(content_hash, size, phash, library_id, rel_path, seen_at)`, filled wherever a
file is hashed (`ingest.store_file_cache` is the single write point). An arrival whose content
hash is already there is an **exact copy**; a picture whose perceptual hash is within the
look-alike distance of one is a **look-alike** (numpy over the stored hashes: 20k pictures took
about a second in the benchmark). A copy is never filed a second time and never deleted
automatically; Suggestions offers "Remove this copy" (Recycle Bin, asks first) or "Keep both".
This index also makes the Duplicates page able to check a new subfolder against its library
without re-reading the library (replacing today's "check the whole folder" notice).

**D4. Unknown faces become a question only when they repeat.** (Suggestions stage 4: two open groups whose average faces are at least `MAYBE_SAME_SIM`, a little below the same-person distance, are also asked about as "Same person?"; the answer merges them (`unknown_faces.merge_groups`, the other group closes as `merged`, faces taken out of it stay out) or records the pair in `unknown_groups_apart`.) Following Immich's rule (a new
person needs at least 3 similar faces; a single face is a stranger until proven otherwise), an
unknown face joins an unnamed group if it is within the same-person distance of it, and a new
group is created only when similar unknown faces exist in **3 different files** (the maintainer,
2026-10-04). Frames from one video count as one file; exact copies and look-alikes (D3) count
as one file. A group of 3 or more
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

**D10. It runs in the background (the maintainer, 2026-10-04).** MediaMind starts when Windows signs
in (MSIX `StartupTask`, on by default with a setting to turn it off), without opening a window:
the engine and the watcher run, and a tray icon shows it is there. Closing the window keeps it
running in the tray (Quit from the tray menu ends it). Most work happens without being asked:
copy check, faces, filing where allowed, questions queued in Suggestions for when he is free.

**D11. Notifications.** One Windows notification for everything that arrived: files, faces found,
duplicates. It is sent once nothing has arrived or been scanned for 30 minutes
(`core/arrival_summary.py`, persisted across restarts), and can be turned off in Settings. (Until
2026-12-17 each exact copy notified at once and the rest was summarised every 30 seconds; the
maintainer asked for the single one.) The quick-action window for a copy opens from Compare on the
Duplicates page.

**D12. Quick access.** The tray icon opens a compact Suggestions window (the same cards as the
panel) without opening the full explorer; its badge shows the count waiting.

**D13. Drives that come and go.** A watched folder on a network drive or the vault that is not
available is left alone and checked again every minute; when it appears it is watched and
caught up (D7). Built in W1 for the watch itself (a root that does not answer is retried, never
polled meanwhile); the catch-up is W2.

**D15. An inbox starts with faces on (the maintainer, 2026-12-08).** Watching a folder marked as
an inbox turns faces on without asking: sorting what arrives is why it is watched. A folder
already watched keeps its choice.

**D16. Source and destination folders (the maintainer, 2026-12-14, Suggestions stage 1).** A watched
folder can be called a source (`role` "inbox": pictures arrive here) or a destination (`role`
"people": people's folders are here), from Settings → Watched folders. `PUT /v1/libraries/watch`
takes `role`; choosing one turns faces on unless the call says `faces: false`, so a watched
source or destination matches arrivals without a Scan button. The destination check
(`core/misplaced.py`, step 7 of `arrivals.run_batch`, for any watched folder with faces on): an
arrival inside a named person's home folder whose faces name only other people is recorded in
the shared `misplaced_arrivals` table (written through `store/inbox_writes.py`), so Suggestions
lists it without opening any folder's index (`GET /v1/suggestions` key `misplaced`; a row whose
file is gone is closed as `gone`). Answers: `POST /v1/inbox/misplaced/{id}/move` (a
`misplaced-move` job over `placement.execute_moves`, only when exactly one of its names has a home
folder) and `/keep` ("It belongs here": never asked again for that path). Nothing moves by itself:
auto-file stays its own switch. Rejected: computing the check on every Suggestions read (it would
open every folder index each time).

**D17. Ready to move, from every folder (the maintainer, 2026-12-14, Suggestions stage 2).** When the
same person has pictures ready in several folders, Suggestions shows one row for that person
(section Ready to move) with how many are ready in each folder, and one button, **Move from all
folders** ("Move 12 pictures from all 3 folders to KESTREL"). `GET /v1/people/ready-everywhere`
counts, per person with a home folder, what Move for that person would take in each registered
folder (`placement.classify` on that folder's own index, nothing on disk read; folders read in
parallel, unreachable ones counted). `POST /v1/people/move-everywhere` {person, library_ids} is one
`people-move-everywhere` job that runs the Move page's own per-person move (`folder_inbox._plan`,
`placement.execute_moves`) in each folder in turn, holding that folder busy while it moves: each
folder stays its own undoable batch, a folder busy with another job or offline is skipped and
reported, and byte-identical files already in the person's folder stay where they are. Move in one
folder still takes only that folder's files (the Move fix); this is the deliberate, labelled
exception. The app reads the list beside `/v1/suggestions`, so a slow folder never holds the page up.
Rejected: adding it to the `/v1/suggestions` read itself (it would open every folder index on every
visit, which the one-index audit removed).

**D14. Copies everywhere, faces where chosen (the maintainer, 2026-10-18).** Each watched folder has a
faces switch (`Library.watch_faces`). Off, an arrival is hashed and copy-checked only: the ingest
worker passes no face model, and the arrivals batch stops after the copy check (no matching,
no unknown pool, no filing). Copies can turn up anywhere; faces of strangers in Downloads should
never reach Suggestions. A newly watched folder starts with faces off; the Watch answer to the
after-scan prompt turns them on (the user just scanned it for people). Folders watched before
D14 keep faces on, so nothing changed under the user. Turning faces off forgets the folder's
waiting unknown faces; already-detected faces in its index stay (a people scan uses them).
Turning faces on later does not reach back to arrivals that came in copies-only; Scan for
People does. Rejected: one global switch (the user wants both kinds at once), and a separate
"duplicate watch" list (two lists of folders for one watcher).

**D18. Watch checks the folder at once, and copies count across folders (the maintainer, 2026-12-20).**
Replaces parts of D1 and D14 and the copies part of §5:
- Pressing Watch (toolbar, Settings) turns faces on and starts one scan of what is already there,
  copies then faces (`WatchedFolders.StartAsync`). Copies only is a choice in Settings afterwards.
- A check of a folder (Check again, Scan for People, Watch) also compares its files with every
  other folder in the index (`core/copies.record_folder`), not only with each other. At engine
  start and after a job that changes files, every watched folder is compared again from the index.
- Every copy of a file is in one set on the folder's Duplicates page (`core/copy_sets.merged`, s167):
  `arrival_copies` has a row for every pair (at most `MAX_COPIES` a file), an own set takes in the
  outside copies of its files, and files here that share an exact copy outside are one set. Files are
  never joined through a look-alike alone. Such sets are answered by their files
  (`/duplicates/sets/remove`, `/sets/keep`); each file to go is compared, as it is now, with one that
  stays. The separate strip is gone.
- Videos are matched across folders by fingerprint (`core/video_copies.py`): kind "same" (the same
  video data under another header, shown as exact), "lookalike" and "longer". Videos without a
  fingerprint get one in the background after start (`Filler`, job `video-fingerprints`): one at a
  time, only while no other job runs and no page waits, and a drive that stops answering is left
  alone for 15 minutes. A comparison waits for a slow drive for seconds only, then trusts the index.
- The copy suggested to stay is `core/keeper.py`'s everywhere: clearly better first, then the place
  (a person's own folder, a folder of sorted people, any other, an inbox).
- A copy whose other file is on a drive that is away is listed, with that reason (`state`
  "offline"); only a file known to be gone drops out. Until 2026-12-20 it was hidden until the
  drive was back. Nothing of such a set is removed until both files can be compared again.
- Suggestions covers watched folders only, the outermost ones, each with its subfolders.
- A file the app moves keeps its place in its sets (`reindex_moved`, `duplicates.move_members`); moved to
  another folder, it becomes a pair with what stayed.
- A slow drive is not an away one: folders are listed in the background (`copies._listing`), a page waits
  a second at most, and only the drive's own silence, twice in a row, reads as not connected. Listing one
  vault folder of thousands was measured at up to 24 s.
Rejected: caching the Duplicates answer by index version alone (a file deleted in Explorer changes
no index, which is how sets with blank pictures stayed listed).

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
| W1 **done s105** | `watched` flag; watch API; watcher and 60 s poll only for watched folders, one watch per watched tree; prompt after every scan; toolbar Watch toggle; settings lists watched only | 8 backend tests; live on `test/watch_w1` (see s105 handoff) |
| W2 | Settled-file detection (size steady 2 s, file opens, partial-download names wait); catch-up on start and when a folder comes back online (D7, D13). What the catch-up finds is never filed by itself, unless it was put there after the watch began or the watch saw it land (`watcher._came_since`, `_mark_landed`): then it is a new file like any other | Tests with a file growing on disk; live copy of a large video into the test inbox |
| W3 | Global fingerprint index (D3), filled by `store_file_cache`; arrival copy check; Duplicates subfolder check uses it | Tests: exact and look-alike across two libraries; live: copy a picture from one test folder into the inbox |
| W4 | Global example cache (D5); arrival matching reads it | Test: batch with an offline library takes no probe time |
| W5 | Unknown-face pool and groups: 3 different files, video frames and copies count once (D4) | Tests: 2 files = no question, the 3rd file = one group; 3 frames of one video = no question |
| W6 | Background: start at sign-in, tray icon, closing keeps it running (D10) | Live: sign out and in on the dev machine, drop a file with the window closed |
| W7 | Notifications and the quick-action window for copies (D11, D12) | Live: copy a picture into the test inbox, notification, Review, Keep both |
| W8 | Suggestions sections 1-5, strip summary line | Live on `test/inbox` with all five kinds, UIA measurements, screenshots in `test/` |
| W9 | Filing live test (never done since s101): sure match, copy, group picture, undo | Live on test folders only |

Each phase ends with its tests green and a build; W6-W9 need the running app.

## 7. What the maintainer can still change

- The unknown-face threshold (3 files) and the Copies default (ask; never remove on its own).
- Whether start-at-sign-in is on by default (plan: on, with a setting).
- Whether "File new pictures into people's folders" should be on by default for Downloads (plan: off).
- Which folders the one-tap suggestions offer.

## 8. Build contract (session 106)

W2-W8 were built in parallel by several implementers; this section is the contract they share.

### Backend: the arrival batch

`IngestWorker.on_batch_done(library_id, paths)` (`api/app.py`) runs the D2 steps after ingest as
one job, type **`arrivals`**, `triggered_by="watcher"`, on the watched library. Its `result`:

| key | meaning |
|---|---|
| `folder` | the watched folder's display name |
| `new` | files in the batch |
| `filed`, `filed_to` | files moved to people's folders, and those people's names |
| `questions` | not-sure matches waiting in Suggestions |
| `copies`, `exact_copies` | arrivals that already exist; up to 5 `{id, path, other_path, other_folder}` exact ones (absolute paths) for notifications |
| `unknown_groups` | new "who is this?" groups created by this batch |
| `group_pictures` | group pictures waiting for a folder answer |
| `needs_home` | names in this batch who have no home folder yet (s108) |

New tables in `global_people.sqlite3`: `fingerprints` (D3), `arrival_copies`, the example cache
(D5), `unknown_faces` / `unknown_groups` (D4), and `inbox_dismissed` (dismissed filed batches).

### Backend: the inbox API (`api/routes/inbox.py`)

- `GET /v1/inbox` → `{watching: {count, names[≤3]}, filed: [{id, library_id, person_names, dest_folder, count, sample_paths[≤6], at, can_undo}], unknown_groups: [{id, file_count, faces: [{library_id, face_id}] (≤12), at}], copies: [{id, kind: "exact"|"lookalike", library_id, path, other_path, other_library_id, other_folder, at}], group_pictures: [{library_id, library_name, count}]}`. Paths are absolute. Filed batches older than 7 days or dismissed are left out; resolved copies and named or dismissed groups are left out.
- `POST /v1/inbox/filed/{id}/undo` and `/dismiss`; `POST /v1/inbox/copies/{id}/keep` and `/remove` (Recycle Bin, only after the app asked); `POST /v1/inbox/unknown-groups/{id}/name {name}` and `/dismiss` ("Not someone I know": those faces never come back). All answer `{status, job_id?, detail?}`.
- "Is this Kestrel?" questions keep their existing route: `GET /v1/libraries/{id}/pending?arrived=true`.
- s108: `GET /v1/inbox` also returns `needs_home: [{name, library_id, person_id, count}]`, one per name across the
  watched folders' recent arrivals, for named people with no home folder. The folder is set with the existing
  `PUT /v1/libraries/{id}/teach/people/{person_id}/primary-location`; `POST /v1/inbox/needs-home/dismiss {name}`
  ("Not now") records the name in `home_prompt_dismissed` and it is not asked again (`core/home_prompts.py`).
- s108: `GET /v1/people-view/persons/{library}/{person}/thumbnail` falls back to the same person's faces in other
  folders (same global person, or the same name) when this folder has none; a named person with no face anywhere
  is a 404, never marked "not a person".

The C# side of this contract is `MediaMindApiClient.Inbox` and the `Inbox*` records in
`MediaMindDtos.cs`.

### As built (session 106, backend W3-W5 and the inbox)

Where the backend differs from, or adds to, the contract above:

- `fingerprints` is keyed by the **absolute path** (`path, library_id, content_hash, size, phash,
  seen_at`), not `library_id` + `rel_path`: a folder registered inside another indexes a file once,
  and moves (`placement.execute_moves`, undo) just repoint the row. Filled through a buffer in
  `store/fingerprints.py` (flushed every 500 rows or 5 s, after every finished job, and at the start
  of each arrival batch); backfilled from every library's off-drive index once per start.
- The copy check ignores other files of the same batch, and drops index rows whose file is gone.
- Example cache table: `example_cache`. Kept fresh by `core/example_cache.Refresher`: after every
  successful write request under `/v1/libraries/{id}/` (that library), under `/v1/global/` or
  `/v1/people-view/` (every library), and after every finished job.
- `global_move_actions` gained `label`, `library_id`, `person_names`; a filed batch's `id` is that
  table's `rowid`. Undoing one runs a job (`auto-file-undo`) and adds the files to the new table
  `filing_declined`, so they are never filed by themselves again when the watcher sees them back.
- `filed/{id}/undo` and `unknown-groups/{id}/name` answer `{status: "started", job_id}` (naming
  sorts the folders involved again in a `teach-sort` job). `copies/{id}/remove` answers 409 when the
  file changed, is gone, or the Recycle Bin refused it (nothing is ever deleted outright).
- A batch made only of removals starts no `arrivals` job.
- Not built here: the Duplicates page checking a new subfolder against the index (W3 table row).

### Frontend

- **W6:** start at sign-in on by default (MSIX `StartupTask`), launched hidden; closing the window
  keeps MediaMind and its engine running in the tray (Files' `LeaveAppRunning` and tray icon,
  defaulted on); the engine starts on a hidden start too. Settings → Watched folders has the
  switches.
- **W7:** on an `arrivals` job: one Windows notification per exact copy (Review opens a small
  quick-action window: both pictures, Remove this copy (asks first), Keep both, Open folder) and
  at most one summary notification per 3 minutes for the rest (opens Suggestions). Each kind can
  be turned off in Settings → Watched folders. The tray menu opens a compact Suggestions window
  (D12) and its tooltip shows the count waiting.
- **W8:** the Suggestions panel shows §5's sections in order, each hidden when empty, with §5's
  empty state; the activity strip shows one summary line per `arrivals` job ("Downloads: 4 new —
  2 filed to Kestrel, 1 needs an answer, 1 copy") naming Suggestions when something waits there.
