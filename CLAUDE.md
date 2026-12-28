# CLAUDE.md — MediaMind

Guidance for Claude Code (and human contributors) working in this repository.

## What this project is

**MediaMind** is an open-source, AI-powered, **filesystem-first** desktop media
manager. It works directly on real folders the user chooses, helps them find
duplicates and organize media by the people in it, and never hides files inside
a proprietary library.

It is **NOT** a photo gallery and **NOT** a Google Photos replacement. The
filesystem is the source of truth; MediaMind is a safe, transparent assistant
for organizing it.

- License: **Apache-2.0** (application code). Downloadable face-recognition
  models carry their own licenses (e.g., InsightFace `buffalo_l` is
  non-commercial/research-only) — the app must surface a model's license before
  it is downloaded.
- Stack: **WinUI 3 (C#/.NET)** frontend in `winui-frontend/Files/`, with the
  **Python (FastAPI)** engine bundled inside it and reached over localhost
  HTTP/WebSocket. See `docs/BLOCK5_UI_BLUEPRINT.md` for the frontend and
  `docs/IMPLEMENTATION_PLAN.md` for the engine.

## Current state

- **Version 0 (working prototype):** `prototype/sort_media.py` — a validated
  single-file CLI that face-sorts a folder of mixed media.
  `prototype/sort_faces.py` is the earlier images-only version (reference
  only). See `prototype/HANDOFF.md` for the full prototype context.
- **The app (WinUI):** the single frontend is the **WinUI Explorer clone** in
  `winui-frontend/Files/` (the "Block 5" overhaul, ADR-0012), built on the
  MIT-licensed Files app, with the Python engine **bundled inside it** and the
  People flow surfaced natively (Who's who, Duplicates, People sidebar,
  Suggestions, people's folders, Watched Folders). "Build/release the app"
  means this app plus the bundled engine, packaged as a sideload MSIX. GitHub
  Releases continue by number: v0.3.x were the retired Electron app, v0.4.0+
  carry this one. See the `.claude/handoffs/` session history (s73+) and
  `docs/BLOCK5_UI_BLUEPRINT.md`.
- **Retired Electron frontend:** the earlier Electron + React app (`app/`) was
  removed from the repository on 2026-10-02 and remains in git history up to
  v0.3.7. `docs/PRD.md` and `docs/IMPLEMENTATION_PLAN.md` describe the target
  feature set and backend architecture accurately; their UI-flow descriptions
  predate the WinUI app.

## Product identity & UX doctrine (non-negotiable)

MediaMind is a **media-first, feature-rich** file explorer — not a plain file
explorer with media features bolted on. The Files-clone shell is only the base.
Four rules bind every UI change:

1. **Media-first by default.** Folder views show **media** (images/video) by
   default, with a visible toggle to show all files. Never dump PDFs/Word/markdown
   at the user as the default — that is the single thing that makes this MediaMind.
2. **Flagship features are first-class and discoverable.** Scan-for-People, the
   People/Person view, Suggestions, Consolidation, duplicate detection, and
   watch-a-folder are the *highlights* — they belong on visible command bars,
   near the top of the sidebar, and in onboarding. They must **never** be buried
   two or three levels deep (right-click submenus, settings pages) as the only way
   to reach them. Design the information architecture deliberately: sidebar order,
   what a page leads to next, the whole flow.
3. **Cause and effect (visible feedback).** Every backend action MUST produce a
   visible frontend effect — pending state, progress, success, and error — in the
   main UI, not a hidden status flyout or a swallowed log line. A backend action
   with no visible effect is a broken app, regardless of whether the backend
   "worked."
4. **A person is one set across every folder.** Physically their pictures live
   in many folders and libraries; inside MediaMind every face of that person is
   one set. Faces, avatars, counts and suggestions draw from all folders (the
   global people store, links and same-name persons), never only the current
   one. A blank avatar or "unknown" because this folder lacks a sample is a bug.

## How to work on this project

- **A specific complaint is an instance of a class, never the whole bug.** When a
  problem is pointed out, infer the intent, then proactively sweep the whole
  affected surface for every sibling instance and fix the class. Do not fix only
  the named item and declare done — that makes the user the QA. The QA is you.
- **Verify end-to-end from the user's perspective**, on realistic data, with the
  result visible on screen — by automation *or* by hand. Never verify on a fixture
  rigged to skip the failing condition, and never report "done/verified" for a
  path exercised only through an API or automation backdoor.
- **Handoffs are proactive and extensive.** Context must survive session
  boundaries (the user works across many short sessions). After meaningful work,
  update `.claude/handoffs/` richly enough that the next session continues without
  re-grilling, then push it to the private repository (see "Two repositories").
- **Frontend-design skill is mandatory, no exceptions.** Before writing or
  editing any frontend UI code — WinUI XAML, CSS, any visual
  surface — invoke the `frontend-design` skill first, even for a small,
  surgical tweak to an existing view. This is a hard rule (set 2026-09-03
  after a UI change shipped without it); there is no "too small to bother"
  exception. When the maintainer sends a concrete visual reference (a screenshot),
  treat it as ground truth to match. For everything the reference doesn't pin
  down, aim for simple, minimal and classy with very easy UX, and steer clear
  of the layouts he has already rejected: controls stacked under or over
  media instead of in a column on the right, cards whose buttons clip or
  crowd, features reachable only through a right-click or a settings page,
  and feedback tucked into a status flyout.

- **Own the front end completely (non-negotiable, set 2026-09-26).** The maintainer
  focuses on backend/functionality and delegates *all* UI craft to Claude; a UI
  that ships clipped, cramped or half-checked is a failure, however correct the
  code. For every UI change: (1) design against real constraints first — the
  container's fixed/first-item sizing (WinUI `GridView` sizes every cell from the
  first one), narrow widths, truncation, and every state (unnamed, duplicate,
  error, hover, empty, loading, long names); (2) after building, launch the
  running app and **measure** it — UI Automation bounding rectangles (control
  inside its card, nothing clipped or overlapping, dialogs open and fit the
  window; privacy-safe, numbers only) and/or screenshots *inside the `test`
  folder only*; (3) exercise each new control (open dialogs, cancel out) and read
  the log monitor; (4) the final report states exactly what was verified and how,
  and anything not checked. Never say "ready" for UI you have not looked at.
  Re-check after every follow-up edit. Do not wait to be told about size, fit,
  spacing, truncation or state coverage.

## Repository map

| Path | Role |
|---|---|
| `backend/` | Python engine package `mediamind` (FastAPI, core pipeline, providers, store). |
| `winui-frontend/Files/` | The app: WinUI 3 frontend with the bundled engine, built on Files. Its upstream guidelines are in `AGENTS.md` there (imported by that folder's `CLAUDE.md`); its commit and pull-request sections describe the upstream Files project, and the git workflow below applies instead. MediaMind's own code sits mostly under `src/Files.App/Services/MediaMind/`, `Views/People/`, `Utils/MediaMind/` and `Actions/MediaMind/`. Some upstream files sit under paths that folder's `.gitignore` excludes (`Release/`, `*.pubxml`); a new file there needs `git add -f`. |
| `prototype/sort_media.py` | V0 engine, the reference the backend's `core/` was ported from. Reference only; leave it unchanged. |
| `prototype/sort_faces.py` | Original images-only prototype. Reference only. |
| `prototype/HANDOFF.md` | Original prototype handoff (context, decisions, limitations). |
| `docs/PRD.md` | Product requirements for Version 1. |
| `docs/IMPLEMENTATION_PLAN.md` | Architecture, stack, milestones for Version 1. |
| Studio | Picture tools that make new files from a Duplicates set; collage first (s120). Engine: `core/collage.py` (one layout engine for preview and save; never overwrites, saves the next free `collage_NNN.jpg` beside the first picture), `api/routes/studio.py`, CLI `mediamind studio collage`. A set of videos or GIFs makes a video collage (`core/video_collage.py`: same layouts, as long as the longest, sound of the first that has any, job `studio-collage`, route `/studio/collage/video`); pictures and videos are never mixed. App: `Views/Studio/StudioPage`, `ViewModels/Studio/`, address `studio:{library}:{group}:{under}` in `Utils/MediaMind/MediaMindPages.cs`. |
| Copies across folders | A folder's Duplicates page is one list: its own sets and, since 2026-12-20, every file that also lies in another folder (WATCHDOG_PLAN D18). `core/copies.py`: `record_folder` compares a folder with the rest of the index after every check, `Presence` says ok / offline / gone for a path (offline only when the drive itself said it is not there, `reachability.reachable_now`; a slow answer is a busy drive, never a missing one, and `is_root_reachable` is only for work that must not hang; gone also when the app itself removed or moved the file after its folder was last listed, `core/departed.py`, shared by the engine, the pages process and the CLI: a new place that deletes or moves files calls `departed.note` / `moved`), `Recheck` compares the watched folders again at start and after jobs that change files. Pairs are `arrival_copies` rows, one for every copy of a file, written only after asking for the other file itself, and closed for good once a file of theirs is gone (`close_dead`); `core/copy_sets.py` puts them and the folder's own sets together, so every copy is in one set (id below zero when the folder has no set of its own for it), answered by its files through `/duplicates/sets/remove|keep`, which compare the live files before anything goes. A set wholly inside the folder goes through `/duplicates/execute-job` with `file_ids`: exactly those files, never whatever else is marked "trash", and without waiting for other work in the folder. Videos across folders: `core/video_copies.py` (kinds same / lookalike / longer) and its background `Filler`. Two videos with the same data under another header date are exact (`video_signature.same_stream`). The copy suggested to stay: `core/keeper.py`, the one rule for every set. The page asks every 3 s with `known=<version>` and merges what changed, so nothing needs a reload. A copy on an away drive is listed with the reason; a file that is gone leaves. Watch (toolbar, Settings) checks the folder at once, copies then faces (`WatchedFolders.StartAsync`). |
| Suggestions | A list of reminders, not a place to work (2026-12-14 redo): per watched folder (the outermost, subfolders included), one entry per kind of work still waiting, each with one button that opens the page where it is dealt with, in a new tab, and up to 4 thumbnails. Kinds: `duplicates` (copies still on disk: every file of a set but one, plus `elsewhere`, how many of them copy a file in another folder), opens `duplicates:{lib}::`), `review` (Needs your check), `groups` (Group pictures) and `person` (ready / check / other / confirm counts from `/inbox/ready`); and `misplaced` (new arrivals recorded in `misplaced_arrivals` that, by the index now, still sit in one person's folder naming only others: `core/misplaced.find`, one entry per owner, `folder` opens that folder); `review`, `groups` and `person` open `teach:{lib}:` focused on that filter row and tab (`Utils/MediaMind/WhosWhoFocus.cs`, taken once by `TeachPageViewModel.ApplyFocus`). Nothing is stored: `GET /v1/notices` (`api/routes/notices.py`) recomputes each folder from the same functions Who's who and Duplicates read (`folder_inbox.ready_for`, `placement.library_questions`, `pending_matches`, `load_scan`) after `forget_missing`, so an entry clears itself once its files are dealt with on any page or in Explorer. Each folder's part is cached; every write request naming the folder, every write without one, and every finished job mark it stale (an epoch guards reads that overlap a write); it is re-read after `FRESH_SECONDS` anyway, and the route waits up to `WAIT_SECONDS` for stale parts (`still_reading`). No-one-named and No-faces backlogs are left out on purpose. The app refreshes on job ends, watched-folder changes and every 20 s while the page is visible. No answers, comparisons or deletes live here any more; the old `/v1/suggestions` route and its answer routes stay for the CLI (`mediamind inbox list|copy`) and the tray's notifier. The activity strip's finished rows and arrival lines close 5 s after they end (`ArrivalsLineViewModel.Shown`); failures and open questions stay. App: `Views/MediaMind/SuggestionsView` (hosted by `SuggestionsPage` at `suggestions:` and by the tray's window), `ViewModels/UserControls/MediaMind/SuggestionsViewModel.cs`, `NoticeItem.cs`, `Utils/MediaMind/SuggestionsNavigation.cs`. |
| Inboxes | Folders pictures arrive in and get sorted out of (s123). `Library.role` "inbox" / "people" / None in `libraries.json`; `core/folder_role.py` guesses (arrival-place names before "people named here") and `is_inbox` (an explicit choice only) gives every `apply_teaching` caller one guest rule. `api/routes/folder_inbox.py`: role, ready list, move plan/move (this folder's index only, `placement.inbox_plan`), already-there copies to the Recycle Bin. Every move and undo fixes the index through `core/reindex.py`: a file landing in another library takes its names, Nos and found faces along (by content hash, people matched by name) and is indexed there at once, watched or not. CLI `mediamind folder role`, `mediamind faces move-out` (`cli_inbox.py`). App: `TeachPageViewModel.Inbox.cs`, `TeachPage.Inbox.cs`. A file of one named person that also holds another face that is not a background face (`is_background`) and is not the same person (embedding match against the named faces in the file) is held (`placement.HeldFace`, `NamedFile.held`): `classify` does not move it, `GET /inbox/ready` lists per person `check` (open question about that face) and `other`. Every number on the page is the engine's own list (2026-12-24): `/inbox/ready` gives each person's `files` (what Ready shows, or, with no folder, what waits for one), `check`, `other`, `copies` and `groups`, each file in exactly one, and `ready_total` = every `ready` + `groups_ready` (group pictures a rule has a folder for, their own row); the app shows those lists and never works Ready out again (`TilesOf`), and one person's Move takes only their `ready`. A No counts for the face it was given on, never for the whole file (`placement.NOT_ANSWERED_NO`): ignoring a stranger must make the file ready. `tests/test_ready_numbers.py`. A person's page is one tile per file with Ready / Check / Other faces tabs (`TeachPageViewModel.Sections.cs`; in a people folder the first tab is Their files, unfiltered); Move takes Ready only. Move works the same in every folder, not only an inbox: it takes only the ready files of the folder on screen (`under`, the picked subfolder, through `/inbox/ready` and `/inbox/move`), files already inside a person's folder further down stay (`placement.loose`), and nothing in the app moves from every folder at once (the engine still has `api/routes/ready_everywhere.py`, WATCHDOG_PLAN D17, a per-folder move in each folder in turn, but its Suggestions button went with the 2026-12-14 redo). A person's page (and their count in the list) leaves out files inside a person's own folder below the one on screen (`homes` from `/inbox/ready`, `placement.homes_in`, `TeachPageViewModel.AlreadyHome`) unless that folder is picked; All and the other tabs keep the whole folder. Copies are answered on Duplicates only, never in a pop-up of a move (2026-12-24): `core/move_copies.py`. A file Duplicates already lists as an exact copy of one in its destination is not ready (`listed`: `copies` per person, `copies_total`); one met only during a move stays and is put on Duplicates before anything moves (`send`, result `to_duplicates`); a pair the user kept there moves (`split`). Every route that moves people's files goes through `split` and `send`. the app shows it as a second line under the counts (`TeachPageViewModel.LooseText`). The group-picture "do the same for every picture of exactly these people" box starts unticked and is unticked after every answer (`GroupRemember`; engine `remember` defaults to false). In a folder that is not an inbox, someone whose primary folder is outside it is a guest (`teach_people`, unless the membership switch says otherwise), and a move of a single-name file out of the folder waits until the user confirms it (`placement.waiting_confirm`; global table `move_confirmed` via `POST /inbox/confirm`, or a user-named face): `/inbox/ready` lists it per person under `confirm` (with `leaving`), and totals `confirm_total` and `guests_ready_total`; `here.confirm` in `/teach/stats`. Move everyone never takes leaving files; `guests: true` on `/inbox/move` moves the confirmed ones. App: To confirm tab and Ready to move (`TeachPageViewModel.Sections.cs`), Move guests' files in the header. |
| It's someone else | Who else a face in Who's who could be (s124). `core/faces/pick.py`: `everyone` = every named person from `example_cache` plus `global_persons` (People-view names have no examples), grouped under the registered folder holding most of their examples (inboxes last), else a linked one; `closest` = `classify.person_scores` against every folder's cached examples, no guest penalty. `api/routes/teach_pick.py` (`/teach/names`, `/teach/closest`, which leaves out the asked person, earlier Nos and people already in the picture); CLI `mediamind faces names|closest` (`cli_pick.py`). App: `TeachReviewViewModel` (Closest row, keys 1-5), `TeachPageViewModel.PickGroups`, the `ReviewElseFlyout` search in `TeachPage`. |
| Still downloading | A file another program is still writing is no scan's business (`core/downloading.py`): `set_apart` keeps it out of the duplicate and face scans and `rescan` leaves it alone, so it has no row, no "Not scanned" note and no copies; what an earlier scan recorded of it is taken out (`forget`, `store/unfinished_files.py`). A picture that ends the way its kind ends (`video_file.ends_whole`) is whole and is not decoded for this; the others are asked 32 to a helper thread, never one each. A new place that reads files by itself asks there first. The watcher holds it (`SettleTracker.arriving`) and takes it in once whole; in a folder that is not watched it is only listed. One that stopped long ago (10 min pictures, 1 h videos, nobody writing it) is damaged, not downloading: listed under Not scanned, and never a look-alike. `GET /v1/downloading` (engine only), CLI `mediamind folder downloading`. App: `Utils/MediaMind/Downloads.cs` (asked every 4 s): a line in the bottom bar, a count in Who's who's header, a mark on the file in folder views (`ListedItem.IsDownloading`). |
| Folders left out | Folders inside a folder that are ignored, kept for duplicates only, or only left out of its watch (s183, s184). The choices are three lists of absolute paths in `folder_choices.json` (`core/folder_choices.py`), never in `libraries.json`: an older app sharing that file fails on a field it does not know. **Ignored**: `scan_folder` does not walk in, the watcher and `IngestWorker` drop what arrives, and every record of its files leaves the index (`core/ignored_folders.py`), so no page, count or query needs to know about ignoring; never add an "is it ignored" filter to a query. The rows are parked in `parked_files.sqlite3` (`store/parked_files.py`) and put back by a restore; faces and names are keyed by content, so the scan the app starts after a restore reads no file again. A new place that writes `files` rows for paths it did not get from `scan_folder` checks `folder_choices.ignored_test()`. **Duplicates only**: the `files` rows stay, so copies are still found; faces, questions and hand labels are parked the same way (`parked_files.park_faces`) and nothing looks for faces there again. Unlike ignoring this needs a check: code that detects faces asks `folder_choices.no_faces_test()` (absolute paths) or `no_faces_inside(root)` (index paths), and so do the lists that count files without a face (`placement`), or the whole folder would show under No faces found. A folder is in one of these two lists, never both, and what is below it follows. **Not watched**: known data stays; new files are left alone by the watcher, the catch-up and the scan that Watch starts (`watching: true` on `POST /scans`, `ignored_folders.not_left_out`), not by a scan the user asks for. Routes `GET|PUT /v1/folder-choices`; CLI `mediamind folder choices`. App: one window with one choice per folder (`FolderLevel`) for all of it, `Utils/MediaMind/FolderChoicesDialog.cs` over `Views/MediaMind/FolderChoicesView`, opened by Scan for People (one folder), Watch, Settings > Watched folders, Who's who "Choose folders" and the right-click `IgnoreFolderAction`. A choice made while a job works there is saved and followed at once; the index follows in a queued `folder-choices` job (`ignored_folders.choose_now` / `settle`). Before a watch the window first asks about the folder as a whole: faces and duplicates, or duplicates only (`FolderChoicesResult.Faces` to `WatchedFolders.StartAsync`). The second is `watch_faces` off and a `dedupe` scan, never a duplicates-only mark on the folder, so its known faces stay; and `POST /scans` with `watching: true` on a folder watched without faces runs `dedupe` whatever type was asked. Known limit: by path, so a renamed ignored folder is a new one. |
| People in this file | Who's who's row of every distinct face in a file (s137). `core/faces/in_file.py` (one entry per person; a video position comes from the sampled frame number), `GET /teach/faces/{id}/in-file` and, for a file known only by path (Suggestions' filed and folder-check pictures), `GET /v1/faces/in-file?path=`; CLI `mediamind faces in-file <folder> <face id or file>`. App: `FileFacesViewModel`, `Views/People/FileFacesStrip` (also the Suggestions viewer). Names, Nos and ignores are keyed by content, box **and video frame** (schema v18, `store/frame_backfill.py`): every `find_assignment` / `is_rejected` caller passes `frame_no`. Correcting a name (s140): every rename goes through `core/faces/corrections.name_faces`, "not them" through `corrections.not_them` (they apply the answer in every registered folder holding the file, over `teach.add_examples` / `not_person`); both record a No in `rejected_matches`, which `apply_teaching`, `persist_face_scan` and `ingest` all honour. CLI `mediamind faces rename|not-them`. The correction row lives in `FileFacesStrip` (`CanName` where the screen has no picker of its own), so a new screen that shows named faces hosts the strip. An unnamed face's open question comes with it (`maybe` in `in_file.py`): the closest people leave that person out, so every screen that shows them must also ask "Is this X?" (the strip does, unless `Asks` is off or `AskedAbove` says the screen asks itself). Also: Who's who selection bar, People person pop-up, `Utils/MediaMind/FileFacesDialog` (right-click a file). |
| People tab (V4) | A home page that says what is worth doing, and a page per person that shows, moves and corrects everything of theirs (docs/PEOPLE_TAB_V4_DESIGN.md; the snapshot under it is docs/PEOPLE_TAB_V3_DESIGN.md). Addresses `People`, `people-in:{folder}` (a group: the folder holding several people's own folders; its page lists those residents, then named people only seen in its files, then the folders inside it that are nobody's own, `people_hub.families`; `people-in:c:{id}` is a collection), `people:{tab}:{person}`; a person is `n:{name}` or, unnamed, `p:{library}:{number}` (`core/who.py`). Engine `core/person_page.py` (files by folder and the reason each lies there, from the `placement` functions Who's who reads), `core/person_faces.py` (`evidence`: the examples, what each brought in, what was filed; `answer`, `recheck`, `take_back`; `overview` for the home page), `api/routes/person_page.py`, CLI `cli_person.py` (`people show|faces|answer|recheck|home|move`). What the page asks is Who's who's own list (`pending_repeats.open_folded`): one question a file, none about a face that already has a name, none about someone already in the file; in `placement` such a guess in another frame no longer holds the file from Move. Every answer can be undone: `store/face_answers.py` keeps what was known of those faces and puts exactly that back, so a new kind of answer goes through `person_faces.answer`. Group pictures: a rule (`group_rules`) is "every time", `group_picks` is the folder picked while still asked (a file already in it is in its place, not waiting: `Rules.picks`, read by `_in_shared`); `group_folders` are a group folder's own places for pictures of several of its people (`placement.shared_for`, nearest group first; a file in one is not asked about), CLI `mediamind people group-folders`. The page follows every write and every job's end, from any page (`PersonPage.Fresh.cs`, `MediaMindApiClient.Wrote`): counts at once (`places?kept=true`), the page after. Group pictures tab: every file of a set of people can be picked and moved, whatever its reason. App: `Views/People/PersonPage*`, `ViewModels/People/PersonPageViewModel*`, `PeopleHomePageViewModel.Home.cs`. A box inside a tile keeps its text in the item, never in the control: grids reuse controls for the next person. In every large view a video plays at once and **Delete file** is top right; every bar over picked files or faces has **Delete files** (both through `Utils/MediaMind/ViewerDelete`); a screen with face bubbles and no picker of its own sets `FileFacesViewModel.Suggests`, so an unnamed face shows its top matches. Snapshot: engine `core/people_hub.py`: one snapshot of the one index (who is who via `load_overview`, a folder tree of every file under a registered folder from `core/people_files.py`, the files each person's face is in, each person's own folder), rebuilt in the background when `unified_views.index_version` or the layout changes, at once after an engine write (`people_hub.forget` from the app's write middleware). `people_layout.json` is read and written by the engine, the pages process and the CLI, so every method of `PeopleLayoutStore` goes through `_held`, which reads the file again when it changed; a store that reads once shows stale pins and tags. Routes `api/routes/people_hub.py`: `/people-view/hub`, `/files` (all / home / elsewhere, several people any or together), `/folders` and `/folder-files` (the old Folders view, which the app no longer shows: one folder view, the groups), `/people-tags`, `/export` (zip job `people-export`, `core/people_export.py`, never replaces a file). Tags live in `people_layout.json`. CLI `mediamind people list|files|tag|export` (`cli_people.py`). Speed: `backend/scripts/bench_people_hub.py`; numbers in the design doc. Needs the one index; the page says so otherwise. |
| Strangers | A face nobody named is a stranger until it is in three different pictures (2026-12-28). `store/strangers.py`: `strangers(conn, face_ids)` is the one rule, read by `placement._held_faces` (Check, Other faces, Ready, Move, arrivals), `pending_repeats.open_folded` (every "Is this Ana?") and `/teach/faces` (`background`, only beside someone named: where nobody is named it may be the first picture of someone new). With no guess: under 3 pictures, or like one face the user removed. With a guess: asked, since known people turn up once too (their other faces have a name by now), unless the guess is weak and two faces like it were removed; do not apply the count to guesses without a replay against answered faces. Derived on each read, never stored, no face deleted, so a minus, a name or a rescan is followed at once; pairs are compared once per process and only new faces after that. Removed faces keep their look in `embeddings` (content, frame, box). A new list that asks about unnamed faces goes through it. CLI `mediamind faces strangers <folder>`. `tests/test_strangers.py`. |
| Face matching | `core/faces/classify.py`: a score is the nearest examples blended with the centre of all of them, each example face counted once (`classify.distinct`: a file inside nested registered folders reaches the pool once per folder), and `AUTO_SIM` is calibrated on that. The bar depends on how many different looks were confirmed (`BARS`; examples closer than `SAME_LOOK` are one look), and a face closer to one the user refused for that person than to any example is asked about, never filed (`teach.refused_faces`). `face_assignments.learn = 0` keeps a name and teaches nothing: whoever reads examples skips it. Only a named person is ever asked about (`face_writes.add_pending_match`). `core/faces/same_file.py`: faces join a person already known in their file (at sort, and on a Yes through `teach.link_files`; every new way of answering calls it). A sort works everything out before it writes and saves in short goes (`core/faces/sort_writes.py`), so an answer never waits for it; a new write of a sort goes through there. `core/faces/score_memory.py` keeps each face's best people between sorts of a whole folder, keyed by content (nothing to invalidate): a change to how a face is scored must stay a function of the face, that person's examples and whether they are a guest, or the memory returns old scores. Faces are never deleted or pruned from the examples to gain accuracy: measured on a replay of answered questions, dropping outliers or keeping one face per file did not help, so change thresholds or rules only after a replay against answered faces. |
| Old `.mediamind` folders | Nothing runs from a folder's own `.mediamind` any more (ADR-0004); `mediamind folder tidy [--apply]` (`core/tidy.py`) copies the old move records it still holds into app data, rewrites the paths `organize_actions` and `global_move_actions` store for them, deletes the old thumbnail cache and removes the emptied folders. A folder with anything else in it (for example the CLI duplicate quarantine) is left alone. The scanner, watcher and path guard keep ignoring `.mediamind`. |
| `docs/ONE_INDEX_BLUEPRINT.md` | Staged build of ADR-0013 (one index for the app). Stage 1 exists: `mediamind index migrate [--apply]` (`cli_index.py`, `store/migrate_index.py`, `migrate_people.py`, `unified_schema.py`, `core/volumes.py`) builds `index.sqlite3` beside the folder indexes, which it only reads. `mediamind index settle` lists and answers what the migration would not decide (`store/settle.py`), `mediamind index export` writes names, Nos and tags to a readable file; index folders no registered folder owns are counted and left alone. New person numbers start at 1,000,000 so an old one never finds a different person (`migrate_shared.remap_layout` moves the People layout across). Stage 2 is done: every index connection comes from `open_library_db` / `open_global_db` (`store/db.py`), every write lives in `store/` and every lookup by path in `store/file_lookup.py`; `tests/test_one_door.py` fails on a new bypass, and a `MOVED` marker makes both doors refuse. Stage 3 is under way: with `MEDIAMIND_INDEX=unified` (tests only) a folder and the shared people store both read and write `index.sqlite3` (`store/unified_views.py`, `store/scoped.py`, `store/migrate_shared.py`), and the whole backend suite passes in both modes. All writers share that one file's lock, so commit one connection's write before another connection writes. A new folder-index table needs a treatment in `unified_views`, a new shared table that holds a person or face id needs one in `migrate_shared`, and a new write must stay inside its folder: through `scoped`, or a subquery on the unqualified table name. A test that seeds a folder uses `insert` from `tests/conftest.py`. The app uses one index per folder until the switch (`store/switch.py`, `mediamind index switch|rollback`, `api/routes/index.py`, `Utils/MediaMind/OneIndexDialog.cs` from Settings > Advanced); after it `library_index/MOVED` makes both doors open `index.sqlite3`, and `MEDIAMIND_INDEX` only forces a mode in tests. |
| No faces found | Who's who's two lists: `scanned: false` (the scan never got through the file, `reason` says why, kept in `store/unprocessed.py`) and scanned with no face. `core/faces/rescan.py`: `make_rescan_runner` (a job of type "faces" over named files, result `rescan: true`) and `Sweeper`, which retries missed files by itself every 30 min, 3 tries, in watched folders with faces on (in one that never had a full scan, only files that arrived while it was watched). `POST /scans/files`, CLI `mediamind faces rescan <folder> [--all] [--dry-run]`. A rescan of files picked by hand (`paths` on `POST /scans/files`) is `thorough`: files with no stored faces get `InsightFaceProvider.get_faces_hard` (confidence 0.3, a second pass at 1280, faces from 20 px, under 40 px only at score 0.6), and files whose every stored face carries a "not a face" answer have those answers cleared (`restore_ignored`, `rejected_faces.clear_regions`); the automatic `Sweeper` does neither. GIFs are media everywhere (`scanner.MEDIA_KINDS`; `placement.MEDIA_IN` builds every "kind IN (...)" list from it, so a kind added there never drops out of Who's who): faces from `loaders.sample_gif_frames` (also the thumbnail source), exact copies by content hash, not near-duplicates (no picture hash for a GIF). `scanner.kind_of` reads the first 4 bytes of a `.gif`; a file that is not GIF is a video (chat apps save "GIFs" as MP4), and the loader falls back to video frames for what Pillow cannot open. `tests/test_gifs.py`. Writes that can meet a busy index go through `store/db.when_free`, so a file is postponed and never dropped. App: `TeachPageViewModel.NoFaceScan.cs`. |
| Page speed | What keeps a page from waiting (s168). The faces of the file on screen are cut from one opening of it (`face_pictures.prepare_now`, `engine.load_video_frames`), and the app asks for a bubble only while its strip is still shown. A face picture is cut where the face is found (`engine.extract_file_faces`, `face_pictures.keep_found`) and filed by content hash, frame and box (`face_thumb_cache/by-content`), so a move or another folder's view never cuts it again; `core/face_filler.py` makes the missing ones after the file thumbnails; the app asks for a kept one first (`cached=true`) and only the cuts queue (`Utils/MediaMind/NewestFirstGate.cs`, never a caller's own gate around `FaceThumbnailAsync`). A thumbnail already kept is answered from the index alone, without touching the file's drive (`cached=true` on `/fs/thumbnail`, `thumbnails.cached_thumbnail`); `core/thumbnail_filler.py` makes the missing ones ahead (files of named people first; it waits for jobs and pages). A grid asks for the kept one first and queues only what is missing (`PersonFileViewModel`). What is on screen is answered by a process of its own (s180): on the one index the engine starts `python -m mediamind --pages` (`api/pages.py`), which runs the same app with only the questions in `PAGES` and the index-only answers in `ANSWERS` (never a route that starts a job or touches a file), has no jobs and no watching, logs to `pages.log`, and ends with the engine; the app sends it those questions (`Services/MediaMind/PagesHandler.cs`, the same list, kept equal by `tests/test_pages.py`) and asks the engine when it is not there. A new read a page waits for goes into both lists and must not need `app.state` beyond the registry. Only Suggestions, listings of a drive, jobs and whatever touches a file are still the engine's. What one process wrote reaches the kept answers of the others through `core/marks.py`, so a cache of what is shown keys on `marks.at(...)`, and a write drops caches before its answer is sent (`_ExampleCacheMarker`). Background readers wait while either process answers (`foreground.wait_for_pages`, told over a pipe). `__main__.share_python_evenly` sets Python's switch interval to 0.2 ms: SQLite hands the lock back on every row, and at the default a read beside two busy threads took 177 s instead of 0.14 s; never remove it. Heavy reads of the index run one at a time, in the queue of `core/foreground.py`: what is on screen, then the rest of the page, then background reading (`behind_pages`), which also waits while a page is being answered; side by side they multiply each other's time (first screen after a start 36 s against 6 s). A new heavy read takes its `turn`, a new background reader `behind_pages`, and neither holds a turn while it lists a drive. While a job moves or removes files (`jobs.FILE_JOB_TYPES`) nothing else lists a drive to check what is there (`copies.stand_aside`). `reachability.same_drive_name` replaces `Path.resolve()` wherever a path may be on a vault (a resolve is a network trip). `whos_who_cache` serves the last answer after a background commit and works it out again behind it; after a watcher job it serves it once more, marked `X-MediaMind-Kept` and dropped, so the page shows at once and asks again (a folder files keep arriving in never waits); a user's write drops it. An arrivals job's face matching is background reading too (`behind_pages`): side by side with a page it took 80 s for 8 files, 3 s alone. The app's 100 s request limit is reported as busy (`MediaMindApiClient.SendRequestAsync`), never as a drive problem. The "slow request" line says how long it waited for its turn. `core/kept_answers.py` keeps those answers on disk for the next start: each is served once, marked `X-MediaMind-Kept`, and `TeachPageViewModel.LoadAsync` then asks again; a user's write, a job they started or any CLI command removes the `generation` file, which voids them all. Only keys in `_KEPT` are kept: a page that never asks twice must not get one. `forget_missing(only=paths)` after a delete or move looks at those files alone: pass the paths. Who's who loads faces, people and questions first and everything else once they are on screen (`TeachPageViewModel.LoadAsync`). An open Who's who reads again when an `arrivals` job of its folder ends (`TeachPage.Arrivals.cs`): only on screen, and not while something is selected (`TeachPageViewModel.IsChoosing`) or a popup is open. Per folder, person and file counts read `main.faces` / `main.persons` by key next to the folder's `files` view (`persons.files_per_person`): joining two of the folder's views to each other cannot use an index (over 8 s on 20,000 files), and a list is one read, never one per item (`tests/test_one_read_for_many.py`). An action over many files, faces or people is one request, looks its person up once and saves once (`tag_files`, `reject_faces`, `reindex._Writes`), and finds a file by path only through `file_lookup.at_paths`: `WHERE path = ?` on a folder's `files` view reads the whole folder. Engine timings outside Who's who: `backend/scripts/bench_engine.py`, `docs/ENGINE_SPEED.md`. A new page follows the same order: what is on screen first, the rest after. |
| Deletes | On the media pages a deleted file leaves the screen before anything is deleted (2026-12-28). Ask with `ViewerDelete.AskAsync` / `AskManyAsync`, take it off the page, then `RunAsync` behind it (never throws; `DeleteOutcome.Left` and `Reason` say what goes back to its place). A read that began before the engine answered must not bring it back (`PersonPageViewModel.leaving`; Who's who holds refreshes with `BeginWrite`; Duplicates `removedCopies`). Agreeing to the Recycle Bin is never agreeing to a permanent delete. Without a bin, `POST /v1/fs/delete` deletes and clears the index in one request: on a network drive it asks nothing first (`pathsafe.on_a_share`), since every question about a file is another trip. With one, the app deletes (Ctrl+Z works) and `POST /v1/fs/deleted` clears the index. `api/deleted_files.forget` looks up those files by path and never lists a folder; no page calls forget-missing after a delete. A question is settled by naming or removing the face it asks about, too: `FileFacesViewModel.Settle`. Both log how long they took. |
| Reuse | Nothing a scan read or worked out from a file may be worked out again (set 2026-12-11). Within one index: new per-file work needs a column or table and a case in `tests/test_no_repeat_work.py`; `store/renamed.py` finds a renamed file's old record. A known file that only changes place is never read again: `core/own_moves.py` for moves MediaMind makes, `core/moved_outside.py` for files moved in Explorer, also while the app was closed (watched folders). Sharing between folders comes only from the one index (ADR-0013); a folder index never reads another folder's index. |
| `docs/WORK_SCHEDULING.md` | What runs, what waits, and how much of the machine it takes (s130); priorities, locks and what a busy computer costs (s195). One face model is shared by every job (`ProviderManager.create`), and a move or sort takes its folder in the same step as it looks (`jobs.FolderTaken`). Long scans (`HEAVY_JOB_TYPES`, started with `where=`) queue in `core/jobs.py`: one per drive, one face scan app-wide, user before watcher, then FIFO; a waiting scan has state "queued", phase "waiting", and does not block other work on its folder. Background reading never refuses a user's action (2026-12-23): `jobs.wait_until_free` raises `FolderBusy` for it (409 with `X-MediaMind-Busy`), the app's one request path sends the request again until the folder is free, and `IngestWorker` starts nothing new there meanwhile (`user_waits`). **Nothing the user asks for is refused because something else runs** (2026-12-28): a job that needs a folder to itself (`FOLDER_JOB_TYPES`) queues in `JobManager.start` behind what works there, in the order asked (`takes=` names every folder it needs), and its runner works out what to do when it starts; a new route never looks first and answers "try again". An action done within its request calls `wait_until_free` before it changes anything, and names its files in the request: never save a mark first and act on everything marked. Who's who also lines up one folder's moves and sorts in the app (`Utils/MediaMind/LibraryQueue.cs`), and every new caller of those routes goes through it. `core/drives.read_workers` sizes a scan's reader pools by drive (SSD 8, spinning/USB/unknown 2, network/vault 3); scans open videos through their own gate (`loaders.SCAN_VIDEO_OPENS`) so thumbnails never wait behind them. The engine runs at below-normal CPU priority (`__main__._below_the_app`). New long job types join `HEAVY_JOB_TYPES` and pass `where=`. Copy removal claims only its files (`core/file_claims.py`), never the folder. Every job carries `Job.folder` (a path) and `Job.person` to the screen: a new job passes them, and `report_progress(folder=)` when it goes from folder to folder. Watched arrivals are read by a lane per drive for pictures and one for videos (`core/ingest_worker.py`); a video waits until it is whole (`core/video_file.py`). A file's hash kind never changes once recorded (`core/ingest.store_file_cache`; large videos are sampled), a copy sent to the Recycle Bin is compared by slices (`copy_sets.alike`), and only a permanent delete reads both through (`hashing.same_bytes`) when its fingerprints don't settle it. |
| `docs/WATCHDOG_PLAN.md` | Plan for watched folders (arrivals: copy check across folders, faces, filing, background start, notifications) and Suggestions (now a page, see the Suggestions row). Decisions D1-D14, phases W1-W9; W1-W8 built and live-tested (s107). D14: each watched folder is copies-only unless its faces switch (`Library.watch_faces`) is on. D16: a source or destination kind (`role`, chosen in Settings → Watched folders) turns faces on. D17: a Move from all folders job per person (engine only since the Suggestions redo). The watch path (2026-12-14): `arrivals.run_batch` checks each new file against every folder's fingerprints (`fingerprints.find_copies`: exact by the `content_hash` index, look-alikes by `hamming` over all stored phashes kept in one numpy array, topped up by rowid and read ahead at start by `fingerprints.warm`; about 0.6 ms a file at 200,000 files, 2 ms at a million; a copy in the file's own folder is preferred) and folds same-folder copies, and copies or look-alikes arriving together, into the folder's latest dedupe groups (`store/duplicates.add_found`, a `watch-` scan if none), so Duplicates and Suggestions need no new check; ingest's own folder check uses the same array per folder (`ingest._PhashIndex`); `apply_teaching(only_file_ids=)` reads only the batch's faces. The result adds `duplicates`, `copies_elsewhere`, `ready`/`ready_for` and `no_faces` for the arrivals line and the activity strip. A batch that needs faces is read twice: fingerprints, then `arrivals.check_copies` records its copies, then faces, so a copy never waits for the face model; `run_batch(checked=)` takes that result. A file is read only once it is finished (`watcher_settle.SettleTracker` + `video_file.unfinished` + `shared_open.held_for_writing`), an empty file is never a copy of anything, and a copy whose other file is on a drive that is away is recorded but not listed or counted (`arrivals.confirmed`). The only notification is one summary after 30 quiet minutes (`core/arrival_summary.py`, job `arrivals-summary`). `mediamind inbox clean` repairs matches recorded from unfinished files. Tests: `tests/test_watch_flow.py`. Engine side: `core/watcher_settle.py`, `core/arrivals.py`, `core/example_cache.py`, `core/unknown_faces.py`, `store/fingerprints.py`, `api/routes/inbox.py`. |
| `.claude/handoffs/` | Current session handoffs (session 09+, gitignored here and kept in the private repository, see "Two repositories"). |
| App icon | The MediaMind logo (shutter blades filling a folder) lives as vector in `docs/brand/` (`mediamind-logo.svg`, the folder alone, used for every icon; `mediamind-logo-tile.svg`, on its dark rounded tile, for posts and pages). Every icon and tile in `Assets/AppTiles/` (Dev, Preview, Release, high contrast) and each `Logo.ico` (window, taskbar, tray) is generated from it by `python scripts/make_app_icons.py` (needs Pillow and cairosvg, dev only): it keeps every file name and size, so the manifest needs no edit. Badges and high-contrast files are one-colour silhouettes. Change the logo in the SVG and run the script; never edit the PNGs by hand. |
| `scripts/private-sync.ps1` | Syncs this folder, git-ignored notes included, with the private repository; `-Pull` only fetches handoffs written elsewhere. |

**Dev environment:** a Python 3.10+ venv with InsightFace/ONNX/OpenCV
installed (see `backend/pyproject.toml` for exact dependencies).
Face inference runs through OpenVINO on an Intel graphics chip when `openvino` is
installed (FP32, the same faces as ONNX Runtime, about 4.5x faster), three files at a
time; otherwise ONNX Runtime on the CPU, one at a time. `MEDIAMIND_FACE_DEVICE`
(`auto`/`gpu`/`cpu`/`onnx`) and `MEDIAMIND_FACE_WORKERS` pin either; the engine
log says which was used ("Face inference: ...", "looked for faces in N files ...").
The packaged MSIX engine does not bundle `openvino` yet.

- **Build and relaunch the app:** stop the running `Files` process and the
  engine's Python process, then from `winui-frontend/Files/` run
  `dotnet msbuild src/Files.App/Files.App.csproj -p:Configuration=Debug -p:Platform=x64 -v:m`
  and launch with `Start-Process "shell:AppsFolder\FilesDev_ykqwq8d6ps0ag!App"`
  (launch through the package identity, not the raw exe). This works with the
  .NET SDK and Build Tools alone; the Developer PowerShell command in that
  folder's `AGENTS.md` needs a full Visual Studio install.
  If the launch does nothing (no `Files` process, nothing new in the app's
  `debug.log`), check the `AppXDeploymentServer/Operational` event log: error
  `0x80073CFB` means Windows refused to re-register the rebuilt dev package at
  the same version. Raise the fourth number of `Version` in
  `src/Files.App/Package.appxmanifest` and in the built `AppxManifest.xml`, then
  `Add-AppxPackage -Register <InstallLocation>\AppxManifest.xml`. Do not
  `Remove-AppxPackage`: that wipes the shell's own settings in the package's
  LocalState.
- **The dev app's engine runs straight from `backend/src`**, so every backend
  edit must leave the package importable while the app is open. The engine ends
  with its app, also when the app is killed (`MEDIAMIND_APP_PID`), so stopping
  `Files` is enough before a build.
- **Command line:** `backend/src/mediamind/cli.py` is the `mediamind` command
  (`mediamind dupes scan|apply|undo`), for the maintainer and for AI agents working
  on real folders. It is a second front door to the same engine: it registers
  folders in the shared `libraries.json` (which the registry re-reads when
  another process changed it) and runs the app's own job runners against the
  same library index, so CLI results show in the app. New features get a CLI
  command alongside the UI so they can be tried on real data early. Re-run
  `pip install -e backend --no-deps` in the venv after adding an entry point.
- **Dev loop (set 2026-12-11):** The maintainer does his real work and testing in
  "Files - Dev" on his own data (`%APPDATA%\MediaMind`, which "MediaMind (stable)" from
  `scripts\promote-stable.ps1` reads too; run one at a time). Agents test there too (set 2026-12-22), since real data shows
  the real problems: no screenshots, file and folder names masked in everything read, and nothing
  that moves or deletes his files or answers a question for him. Destructive logic and invented
  people go to "MediaMind (test)": after a build, `scripts\test-app.ps1` registers it beside his
  app with its data in `%USERPROFILE%\MediaMind-Test\data` (drive it with
  `mediamind app <command> --app MediaMindTest`; set `MEDIAMIND_DATA_DIR` to that folder for CLI
  runs). A session in its own worktree adds `-Name <word>`: its own app, `MediaMindTest<word>`, with
  its own data and a copy of that worktree's engine. `python -m pytest tests/seed_test_app.py` (from `backend/`) seeds it with invented people and group pictures. `MEDIAMIND_DEV_RELOAD=1` (user env) makes the dev engine exit on a
  `.py` change and the app restarts it (MediaMindEngineService restarts an engine
  that exits after 10 s or more). Screen changes: build only the app with
  `-p:BuildProjectReferences=false` (about 4 min). Before rebuilding, check the
  engine log for a running job and ask before closing a window he is using.
- **Testing without taking his screen:** drive the app only through its automation
  channel, `mediamind app …` (`Services/MediaMind/MediaMindAutomation.cs`, a named pipe
  of this Windows user): `tabs`, `open <folder> [--page duplicates|whos-who]`,
  `select`/`close <tab>`, `find [text]`, `invoke <id or label>` (or `command:<code>`, for a right-click menu command), `set <id> <value>` (a number scrolls a list),
  `click <label>` (what a click on a tile does), `shot <out.png>` (no pop-ups or playing video). It runs inside the app against its own controls, so it never
  activates, focuses or raises the window (verified: the foreground window stays the
  same). Never use SendKeys, clicks, SetForegroundWindow or `files-dev.exe <folder>`
  (it calls Activate and BringToForegroundEx). Screenshots: only while the selected
  tab is a `test\` folder (check `app tabs` first). Never automate a delete while he
  is using the same window: check the engine log for his jobs.
- **Backend tests:** from `backend/`, with the venv's Python,
  `python -m pytest -m "not integration and not real_media"`.

Note: NumPy 2.x works fine with insightface 1.0.1 — the `numpy<2` pin
mentioned in the V0 handoff is obsolete for current environments.

## Logging doctrine (non-negotiable, set 2026-11-30)

Every process MediaMind runs is logged, so a session can watch it live and fix
bugs and slow spots from evidence. Logs live in the app data `logs` folder
(`%APPDATA%\MediaMind\logs`): `engine.log` for the app's engine, `cli.log` for
the `mediamind` command. `frozen-engine.log` / `frozen-cli.log` hold every thread's stack when Python
stood still for 2 minutes (`logging_setup.watch_for_freeze`), when the engine's loop stood still for 3 s,
or when it crashed in native code; empty means none happened.

- Every job logs its start, each phase change, a progress line at least every
  10 seconds (done/total), and its end with state, elapsed time and result.
  `core/jobs.py` does this for every job; a runner run outside `JobManager`
  (the CLI) logs its own start and end. The last line of a job, `steps:`, gives
  the seconds, CPU share and MB read of each step (`ctx.step(name)` names one
  inside a phase): read it before saying what made a job slow.
- Every failure is logged with its traceback (`logger.exception`), never
  swallowed. A skipped file is logged with the reason.
- New code that runs longer than a moment, touches files, or talks to another
  process logs what it is doing at INFO. Prefer one throttled line over a line
  per file.
- When running anything on real data, watch the log while it runs and report
  timings and errors from it. Mask paths when reading logs from his real
  folders into the transcript.

## Safety rules (non-negotiable)

These override performance, convenience, and elegance. They exist because users
point MediaMind at irreplaceable personal media.

1. **Never break user media.** No operation may corrupt, truncate, or lose a
   user file — even on crash, power loss, or mid-run failure.
2. **Never delete user files without explicit confirmation.** No automatic
   deletion, ever. Deletion requires a clear, informed user action.
3. **Safety before performance.** A slower safe path beats a faster risky one.
4. **The filesystem is the source of truth.** Databases and caches are indexes
   that can always be rebuilt by rescanning; they never hold data the user
   can't see on disk.
5. **Preserve the V0 safety invariants** in every reimplementation:
   - Moves are **copy-then-delete** (a mid-run failure never loses data).
   - **Everything routes somewhere** — no file is ever silently skipped;
     undecodable or ambiguous files go to a visible holding area.
   - Every file operation is recorded in a **manifest / audit trail**.
   - A **dry-run / preview** mode exists for every destructive-adjacent
     operation and changes nothing.
   - Operations end with a **verifiable count check** (inputs vs. handled).
6. **Review before commit.** Automatic decisions (face matches, dedupe picks)
   go through a user review stage before anything is finalized. Nothing is
   permanently moved without confirmation.
7. **Undo-friendly.** Prefer reversible operations; keep enough information to
   undo the last organization action.

## Two repositories: check the private one for handoffs and dev notes

| Repository | Holds |
|---|---|
| `h-sane/MediaMind` (public, remote `origin`) | The product: code, tests, user and developer docs, releases. |
| `h-sane/MediaMind-private` (private) | Session handoffs (`.claude/handoffs/`), audits and other `.claude/` notes, local settings, and a copy of the code as of the last sync. No test media, datasets or build output. |

Start every session by getting the latest handoffs, and push every new or changed
handoff (and any other dev note) to the private repository before the session ends.

- **Local session** (`C:\…\MediaMind`): `scripts\private-sync.ps1 -Pull` at the
  start, `scripts\private-sync.ps1 -Message "Handoff s<NN>"` after writing one.
  It uses its own git directory beside the project (`MediaMind-private.git`).
- **Cloud session:** this clone has no handoffs. Attach and clone
  `h-sane/MediaMind-private` outside this repository, read the newest file in its
  `.claude/handoffs/` (highest date, then session number), write new ones there,
  then commit and push to its `main`.
- Never add the private repository as a remote of this one, and never copy its
  contents into a commit here.

## Nothing private goes to GitHub (non-negotiable)

This section is about the public repository; the private one may hold names, paths
and secrets, though still no personal media. This repository is public. No real person's name, and no name of a folder, file,
drive or account from the maintainer's computer, goes into anything pushed: code,
tests, comments, docs, commit messages, branch and tag names, issues, release notes
or release files. Use invented names in examples and fixtures, and never paste real
paths, file names or log lines. The same holds for the data behind them: no media,
screenshots, databases, logs, manifests or exports, and no counts or details read
from the maintainer's own library. The commit email address is not private.

`scripts/privacy_scan.py` checks this against the names in MediaMind's own app data
plus the local list `.claude/privacy-terms.txt`. Its `pre-push` and `commit-msg`
hooks must be installed (`python scripts/privacy_scan.py install`, once per clone)
and are never bypassed. A hit is fixed by renaming; a term is allowed only when it
is an ordinary word. Issue text, release notes and release files do not pass
through git: scan them with the same script before publishing.

## Git workflow (mandatory, automatic — no confirmation needed)

The maintainer does not manage git for this repo; Claude Code does, every session, without being asked.

1. **`main` is never committed to directly.** All work happens on a `development`
   branch (create it if it doesn't exist; branch it from `main` if so).
2. **Commit checkpoints proactively.** Any time a meaningful chunk of
   architectural or feature work is finished — not just when told to commit —
   stage and commit it on `development` with a clear message. Don't let
   finished work sit uncommitted across a session boundary.
3. **Merge `development` → `main` at verified checkpoints**, i.e. once the
   work on `development` builds/typechecks and its tests pass — not mid-feature
   or on unverified code. Use a normal merge (or fast-forward if clean); never
   force-push `main`.
4. Never rewrite `main` history (`reset --hard`, `push --force`, amending
   pushed commits). If `main` and `development` diverge unexpectedly, stop and
   surface it instead of resolving it silently.
5. This overrides the general "commit/push only when asked" default — for
   this repo specifically, git hygiene is Claude's standing responsibility.

## Engineering rules

- **Keep architecture modular.** Small, single-purpose modules with clear
  interfaces. Avoid large files — split before a file grows unwieldy
  (guideline: ~300–400 lines is a smell, not a hard limit).
- **Keep commits focused.** One logical change per commit, with a message that
  explains why.
- **Avoid unnecessary dependencies.** Every new dependency must justify itself;
  prefer the standard library and already-present packages.
- **Write clean documentation.** User docs and developer docs are part of the
  feature, not an afterthought. Claude writes and maintains every file in
  this repository, docs included: when a change alters what the user sees or
  how the app is built, update `docs/USER_GUIDE.md`, `README.md` and this
  file in the same change, without waiting to be asked.
- **Keep public APIs stable.** Backend HTTP API, plugin interfaces, and CLI
  flags are contracts. Preserve backward compatibility whenever practical;
  when a break is unavoidable, document the migration.
- **Always explain architectural decisions.** Significant decisions get a short
  rationale in the relevant doc (or the handoff) — what was chosen, what was
  rejected, and why.
- **Prefer readability over cleverness.** Code is read far more than written.
- **Avoid premature optimization.** Optimize when a measurement says so.
- **Cross-platform:** support **Windows first, Linux second, macOS third.**
  Use `pathlib` / path-safe APIs, never hardcode separators, and stay
  unicode-path-safe (the V0 loaders show the pattern).

## Development conventions

- **Python:** 3.10+, PEP 8, type hints on public functions, `pathlib.Path` for
  all paths. Per-file try/except in pipelines — one bad file must never crash a
  run (V0 pattern).
- **C#/XAML:** follow `winui-frontend/Files/AGENTS.md` and its `.editorconfig`;
  keep changed files in CRLF; keep C# plain (exotic pattern syntax has crashed
  the XAML compiler on clean builds).
- **Tests:** backend logic gets pytest coverage; face detection stays behind an
  injectable interface so tests never need the 300 MB model (see
  `prototype/HANDOFF.md` §6). Safety invariants (routing, count checks, dry-run,
  copy-then-delete) are the highest-priority test targets.
- **Docs:** product docs in `docs/`, session continuity notes in
  `.claude/handoffs/` (gitignored; the early ones are in its `history/` folder),
  user-facing usage in `README.md` files.
- **Dependency note:** insightface 1.0.1 + onnxruntime 1.27 work with
  NumPy 2.x (verified in the dev venv). The V0 handoff's `numpy<2` pin applied
  to older insightface releases only.
