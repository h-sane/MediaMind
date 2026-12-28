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

Rows that name a file in `docs/notes/` are the short version. Read that file before
changing the feature: it holds the behaviour, the reasons and the traps. New detail goes
there, and the row here changes only when its purpose or a rule in it changes.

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
| Copies across folders | A folder's Duplicates page is one list: its own sets plus every file that also lies in another folder. `core/copies.py`, `core/copy_sets.py`, `core/video_copies.py`, `core/keeper.py`. Code that deletes or moves files calls `departed.note` / `moved` (`core/departed.py`); a slow drive is busy, never missing. Notes: `docs/notes/copies-across-folders.md`. |
| Suggestions | What still waits, per folder, one tile per kind of work, worked out fresh from the functions Who's who and Duplicates read (`GET /v1/notices`, `api/routes/notices.py`); nothing is stored. Moving the ticked people is the one job done there (one batch, one Undo); answers, comparisons and deletes stay on their pages. A refresh updates tiles in place, never rebuilds them. Notes: `docs/notes/suggestions.md`. |
| Inboxes | Folders pictures arrive in and get sorted out of: folder role, Ready / Check / Other faces, moves, guests. `api/routes/folder_inbox.py`, `core/folder_role.py`, `core/reindex.py`, `core/move_copies.py`. Every number on the page is the engine's own list; the app never works Ready out again. Every route that moves people's files goes through `move_copies.split` and `send`. A No counts for the face it was given on, never the whole file. Notes: `docs/notes/inboxes.md`. |
| It's someone else | Who else a face in Who's who could be (s124). `core/faces/pick.py`: `everyone` = every named person from `example_cache` plus `global_persons` (People-view names have no examples), grouped under the registered folder holding most of their examples (inboxes last), else a linked one; `closest` = `classify.person_scores` against every folder's cached examples, no guest penalty. `api/routes/teach_pick.py` (`/teach/names`, `/teach/closest`, which leaves out the asked person, earlier Nos and people already in the picture); CLI `mediamind faces names|closest` (`cli_pick.py`). App: `TeachReviewViewModel` (Closest row, keys 1-5), `TeachPageViewModel.PickGroups`, the `ReviewElseFlyout` search in `TeachPage`. |
| Still downloading | A file another program is still writing is no scan's business (`core/downloading.py`). A new place that reads files by itself asks there first. Notes: `docs/notes/still-downloading.md`. |
| Folders left out | Folders that are ignored, kept for duplicates only, or not watched (`core/folder_choices.py`, `core/ignored_folders.py`, `store/parked_files.py`). Never add an "is it ignored" filter to a query. A new place that writes `files` rows for paths not from `scan_folder` checks `folder_choices.ignored_test()`; code that detects faces asks `no_faces_test()` or `no_faces_inside(root)`. Notes: `docs/notes/folders-left-out.md`. |
| People in this file | Who's who's row of every distinct face in a file (`core/faces/in_file.py`, `FileFacesStrip`). Every rename goes through `corrections.name_faces` and every "not them" through `corrections.not_them`; every `find_assignment` / `is_rejected` caller passes `frame_no`. A new screen that shows named faces hosts the strip. Notes: `docs/notes/people-in-this-file.md`. |
| People tab (V4) | The People home page and a page per person (`core/person_page.py`, `core/person_faces.py`, `core/people_hub.py`; design in `docs/PEOPLE_TAB_V4_DESIGN.md`). A new kind of answer goes through `person_faces.answer`, so it can be undone. Every method of `PeopleLayoutStore` goes through `_held`. Text of a box inside a tile lives in the item, never in the control. In every large view a video plays at once and **Delete file** is top right. Notes: `docs/notes/people-tab-v4.md`. |
| Strangers | A face nobody named is a stranger until it is in three different pictures. `store/strangers.py` is the one rule; a new list that asks about unnamed faces goes through it. Notes: `docs/notes/strangers.md`. |
| Face matching | How a face is scored and filed (`core/faces/classify.py`, `same_file.py`, `sort_writes.py`, `score_memory.py`). Change a threshold or rule only after a replay against answered faces; never delete or prune faces from the examples to gain accuracy. Every new way of answering calls `teach.link_files`; a new write of a sort goes through `sort_writes`; whoever reads examples skips `learn = 0`. Notes: `docs/notes/face-matching.md`. |
| Old `.mediamind` folders | Nothing runs from a folder's own `.mediamind` any more (ADR-0004); `mediamind folder tidy [--apply]` (`core/tidy.py`) copies the old move records it still holds into app data, rewrites the paths `organize_actions` and `global_move_actions` store for them, deletes the old thumbnail cache and removes the emptied folders. A folder with anything else in it (for example the CLI duplicate quarantine) is left alone. The scanner, watcher and path guard keep ignoring `.mediamind`. |
| `docs/ONE_INDEX_BLUEPRINT.md` | Staged build of ADR-0013 (one index for the app). Every index connection comes from `open_library_db` / `open_global_db`, every write lives in `store/`, every lookup by path in `store/file_lookup.py` (`tests/test_one_door.py`). A new write stays inside its folder (`scoped`), a new folder table needs a treatment in `unified_views`, a new shared table one in `migrate_shared`; commit one connection's write before another connection writes. Notes: `docs/notes/one-index.md`. |
| No faces found | Who's who's two lists of files without a face, and the rescans (`core/faces/rescan.py`, `store/unprocessed.py`, GIF handling). "kind IN (...)" lists are built from `placement.MEDIA_IN`; writes that can meet a busy index go through `store/db.when_free`. Notes: `docs/notes/no-faces-found.md`. |
| Page speed | What keeps a page from waiting: the separate pages process, kept answers, thumbnails, the order of index reads. A new read a page waits for goes into both lists (`api/pages.py` and `PagesHandler.cs`); a heavy read takes its `turn`, a background reader `behind_pages`, and neither holds a turn while it lists a drive. Never remove `share_python_evenly`. No `Path.resolve()` where a path may be on a vault (`reachability.same_drive_name`). A list is one read, never one per item, and a lookup by path goes through `file_lookup.at_paths`. A new page loads what is on screen first. Notes: `docs/notes/page-speed.md`. |
| Deletes | On the media pages a deleted file leaves the screen before anything is deleted: ask with `ViewerDelete.AskAsync` / `AskManyAsync`, take it off the page, then `RunAsync`. Agreeing to the Recycle Bin is never agreeing to a permanent delete. Notes: `docs/notes/deletes.md`. |
| Reuse | Nothing a scan read or worked out from a file may be worked out again (set 2026-12-11). Within one index: new per-file work needs a column or table and a case in `tests/test_no_repeat_work.py`; `store/renamed.py` finds a renamed file's old record. A known file that only changes place is never read again: `core/own_moves.py` for moves MediaMind makes, `core/moved_outside.py` for files moved in Explorer, also while the app was closed (watched folders). Sharing between folders comes only from the one index (ADR-0013); a folder index never reads another folder's index. |
| `docs/WORK_SCHEDULING.md` | What runs, what waits, and how much of the machine it takes. Nothing the user asks for is refused because something else runs: it queues (`JobManager.start`, `wait_until_free`), and a new route never answers "try again". New long job types join `HEAVY_JOB_TYPES` and pass `where=`; every job carries `Job.folder` and `Job.person`; moves and sorts in Who's who go through `LibraryQueue.cs`. Notes: `docs/notes/work-scheduling.md`. |
| `docs/WATCHDOG_PLAN.md` | Watched folders: arrivals, copy check across folders, faces, filing, the one quiet summary (`core/arrivals.py`, `core/watcher_settle.py`, `store/fingerprints.py`; decisions D1-D18 in the plan). A file is read only once it is finished. Tests: `tests/test_watch_flow.py`. Notes: `docs/notes/watched-folders.md`. |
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
  how the app is built, update `docs/USER_GUIDE.md`, `README.md` and the
  feature's file in `docs/notes/` (or this file) in the same change, without
  waiting to be asked.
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
