# Work scheduling: queues, priorities and CPU use

How the engine decides what runs, what waits, and how much of the machine each piece of
work may take. Code: `core/jobs.py` (the queue), `core/drives.py` (readers per drive),
`__main__.py` (process priority). Written 2026-12-05 after scans on a slow encrypted vault
made the whole app lag.

## The problem it solves

Before this, every job got its own thread the moment it was asked for. Nothing was queued
and nothing had a priority. Each scan brought its own pools: up to 8 file readers, up to 3
decode workers for the face model, and one model per scan. Several face scans of folders on
the same vault ran at once. They fought over one network link, so each read took longer.
The timeouts then measured time spent in line, not a broken file, and files were called
"timed out" or "unreadable". Pictures in the window loaded slowly because the scan readers
took the drive.


## Files that only change place

A file MediaMind knows is never read again because it moved; its record follows it.

- **Moved by MediaMind**: `core/own_moves.py` tells the watcher which files a move is about to put
  down, so they are not taken for new ones. The index follows during the move, every 10 seconds
  (`placement.INDEX_EVERY_S`).
- **Moved in Explorer, also while MediaMind is closed**: before a watched folder's new files are
  read, `core/moved_outside.follow` looks each one up by size and date. A record whose old file is
  gone from a drive that answers, with the same name or (renamed) the same hash, moves across with
  its names, answers and faces. Only the rest are read. A record whose file is missing waits while a
  file of its size is on its way in (`store/missing_files.py`), and no list shows it meanwhile.
  In a folder that is not watched this happens at its next scan.

## Every task says where it works

`Job.folder` (an absolute path) and `Job.person` go out with every job snapshot. The folder is
`where=`, else the library's own; a job that goes from folder to folder passes `folder=` to
`report_progress`. A new job without a library must be given one. The app shows the path under the
task's title, in the bar's one line and in the Status centre.

Every job type also has a title in the app (`ScanActivityViewModel.JobTitle`; `tests/test_pages.py`
fails on one without). Background work done outside `JobManager.start` (new files, the look for
copies in other folders) runs inside `JobManager.task`, which shows it with phases, a count and an
end once it has taken 1.5 s. `mark_busy` only keeps others off a folder and is never shown. On
every connection the app gets the ids of all running jobs and drops the lines of any other.

## The screen has a process of its own

Python runs one thread at a time in a process, so no order of queues inside the engine could keep
a page from waiting while files were read and the face model loaded: a finished picture once
took 85 s to leave it. On the one index the engine starts a second process (`api/pages.py`) that
answers only the reads a page waits for, at normal priority. Same 60 s of arriving videos and page
visits before and after (s180, a copy of a large index):

| Answer | One process | Two |
|---|---|---|
| Picture of a question | 6.6 s, worst 20.6 s | 2.0 s, worst 3.9 s (measured before one decode served picture and bubble) |
| Who's who, faces | 18.3 s | 1.3 s |
| Who's who, people | 37.3 s | 3.3 s |
| Duplicates (then still in the engine) | 38 s | 3.1 s |

The Duplicates page and the answers given in Who's who (a name, "not them", yes or no, ignore) are
answered there too (`ANSWERS`): they only write the index. What starts a job or touches a file
stays in the engine, whose locks for files and folders know only their own process.

Since 2026-12-27 the list of folders, whether a folder is watched, the People sidebar, a person's
picture and the thumbnails of No faces, Ignored and Group pictures are answered there too. Of the
pages, only Suggestions still asks the engine.

**Why Python stays** (2026-12-23): with nothing beside them these pages take 0.02 to 0.6 s on a large
index, and the same database reads 5 to 15 times longer beside four busy threads of one process. The
time is lost to sharing, not to the language; pictures and faces are already decoded and compared
in C and C++. Immich splits the same way: a server for the screen, workers for the jobs, and a
Python service for the face model.

Rejected: more queues and priorities in one process (they only make it rarer), and threads for the
server alone (they share the same lock).

## Every kind of work, and its class

| Class | Work | Rule |
|---|---|---|
| P0, what you are looking at | Who's who and its pictures (own process), thumbnails, folder listing, Suggestions read, reachability probes, people pictures | Never queued. Protected by headroom: scans leave cores free and read fewer files at once on slow drives. |
| P1, short user actions | teach-sort (Sort), sort plans, moves (`people-move`, `organize-execute`, global moves), copy removal (`dedupe-execute`, `inbox-remove-copies`), merge, materialize | Taken at once, never refused. They start at once unless something works in one of their folders; then they queue there, in the order asked (see below). Copy removal holds only the files it names (`core/file_claims.py`, `PER_FILE_JOB_TYPES`) and runs beside anything else in the folder; the others never overlap another job on the same folder (`EXCLUSIVE_JOB_TYPES`). |
| P1, video collage | `studio-collage` (Studio) | Starts at once, although it can run for minutes: you are waiting for these few files, and behind a long scan of the same drive it would wait hours. So it is not in `HEAVY_JOB_TYPES`. It only reads its videos and writes one new file. |
| P2, long user scans | face scan (`faces`), duplicate check (`dedupe`) | Queue: one per drive, and one face scan in the whole app. First come, first served. |
| P3, background | watched-folder arrivals and ingest, the watcher's catch-up, thumbnail pre-warm, example backfill | Small batches; not queued (see Known limits). Waits, between files and while reading one, for as long as a page waits for an answer. |

### Every thread and pool in the engine

| Work | Where | Runs on | At once | Class |
|---|---|---|---|---|
| HTTP requests from the app | uvicorn | its thread pool | per request | P0 |
| Video thumbnails (open a video) | `core/loaders.py` `_VIDEO_OPENS` | request threads | 3 opens | P0 (scans use their own gate, below) |
| Suggestions read | `api/routes/suggestions.py` | `suggestions` pool | 8 folders | P0: reads each folder's small index, many small reads |
| Folder face/media counts | `core/folder_stats.py`, `core/media_index.py` | own pools | 4 each | P0: listing and stat calls |
| People of every folder | `core/global_people.py` | per call | up to 8 folders | P0: one small index per folder |
| Group folders for a person | `core/placement.py` | per call | 8 listings | P1: folder listings only |
| Reachability probe | `core/reachability.py` | per probe | 4 | P0 |
| Short user actions | `core/jobs.py` | one thread per job | unlimited; exclusive per folder, except copy removal (per file) | P1 |
| Face scan | `core/faces/scan.py` | job thread + readers + decoders | 1 app-wide; readers = drive count; decoders = min(3 on a graphics chip, drive count); video opens through `SCAN_VIDEO_OPENS` (2) | P2 |
| Duplicate check | `core/dedupe.py` | job thread + readers | 1 per drive; readers = drive count, pictures apart from videos | P2 |
| Watched-folder ingest and arrivals | `core/ingest_worker.py`, `core/arrivals.py` | one worker thread | 1 file at a time | P3 |
| Watcher and its catch-up | `core/watcher.py` | own threads | 1 per folder caught up | P3 |
| Thumbnail pre-warm | `core/thumb_prewarm.py` | own pool | 2 | P3 |
| Example backfill and refresh | `core/example_cache.py` | one thread | 1 | P3 |
| Move journal resume at start | `api/app.py` | one thread | 1 | P3 |

Small reads (listings, a folder's index file) gain from parallel requests on every kind of
drive, because the drive or the OS can reorder them. Whole-file reads are what a slow drive
must not get many of at once, so only those are capped per drive.

P1 jumping ahead of P2 is the practical form of "shortest job first": the job type is a good
size estimate (a Sort takes seconds, a scan takes minutes), and shortest-first is the proven
best order for the average wait (Schrage; Harchol-Balter et al., *Analysis of SRPT
scheduling*, 2001).

## Nothing is refused because something else runs

Set 2026-12-28, after a second move was answered with "try again when it's done". The user's part ends
with the click.

- **Jobs that need a folder to themselves** (`FOLDER_JOB_TYPES`) queue in `JobManager.start`. `takes` names
  every folder the job needs; it waits for whatever works in one of them and for the jobs that asked for one
  before it, never for a scan that has not started. New files being read stand aside (`user_waits`). A job in
  line keeps nobody else off the folder, is shown as waiting, and can be cancelled. Its runner works out what
  to do when it starts, so a file an earlier move took elsewhere is found there or left out.
- **Actions done within their request** (undo, a group picture put away, a merge of two names) call
  `wait_until_free` before they change anything. After a moment it raises `FolderBusy`; the app sends the
  request again until the folder is free, so no request holds a thread for the length of a scan.
- **A scan asked for twice** is the same scan. Behind a move it waits in the queue.

The queue is in memory: a move still in line when MediaMind closes does not run, and its files are where
they were.

- **What a folder is looked at for** (ignore, duplicates only, all again) counts from the click: scans, the
  watcher and moves read the choice as they go. Only the index waits, since the running job may still write
  what the choice takes out: a `folder-choices` job puts it right afterwards (`ignored_folders.settle`), by the
  choices as they are then. `folder_choices_pending.json` keeps it over a restart.

Still answered with "wait": switching to one index, which restarts the engine.

## Why a queue, and why not round robin

- **Round robin between two scans of one drive is the worst choice.** It interleaves their
  reads. On a spinning disk, parallel sequential reads cost 2 to 10 times the throughput
  because the heads jump between files (Kołaczkowski, *Performance impact of parallel disk
  access*, 2020). On a network vault both scans share one link. With jobs of similar size,
  round robin also makes the average finish later than first-come-first-served: both end
  near the end instead of one ending halfway.
- **Different drives run in parallel.** They don't share anything, so waiting would waste
  time.
- **One face scan at a time across the app.** The model runs on one graphics chip (or every
  core). Two scans each run at half speed and hold two models in memory, so nothing is
  gained.
- **A duplicate check and a face scan of the same folder now run one after the other.** The
  second reuses the hashes the first stored (`files` cache), so it reads almost nothing.
- **User before watcher.** A queued scan you started goes ahead of any scan started with
  `triggered_by="watcher"`, even one queued earlier. Within a class, first come, first served.

A waiting scan does not block other work on its folder: you can still sort and move. When its
turn comes it checks again, and it also waits for a move working on its folder to end.
Cancelling a waiting scan ends it at once without it running.

## What a scan remembers, so it is not worked out twice

| Work | Remembered under | Shared across folders |
|---|---|---|
| File hash, picture hash, size in pixels | the folder's `files` row: path, size, date | on the one index |
| Full hash of a video filed under a sampled one | `files.full_hash` | on the one index |
| Video fingerprint, frames read for the longer-version check | `video_signatures` | on the one index |
| Faces found | `embeddings`, by content hash | on the one index |
| A file that cannot be decoded | `unprocessed_files`: tried twice per folder, then left until it changes | no |
| Thumbnails | name, size, date, so a renamed folder keeps them | yes |

Still worked out on every scan, from the database and not from the files: grouping faces into
people (4 s for 19,000 faces), picture and video look-alike comparison (under 1 s for 20,000
files), and the folder listing itself. Before the one-index switch each folder has its own index, so
a scan of an outer or inner folder reads its files again; a folder index never opens another's.
`tests/test_no_repeat_work.py` fails if a second scan or a scan after a rename opens a media file
again, or, on the one index, a scan of an outer or inner folder.

## How many files a scan reads at once (per drive)

`core/drives.read_workers(path)`:

| Drive | Readers | Why |
|---|---|---|
| SSD | 8 | Parallel reads keep an SSD's queue busy; gains level off around 8. |
| Spinning disk or USB stick | 2 | Parallel whole-file reads make the heads jump between files. Detected from Windows' "seek penalty" answer. |
| Network share, UNC path, encrypted vault (WebDAV, WinFsp) | 4 (`MEDIAMIND_REMOTE_READERS`), pictures 12 | One link serves every read. Whole-video reads in parallel are what timed files out; a picture only waits for its file to open. |

**Pictures on a remote drive** (`core/drives.picture_readers`): opening a file on a vault over cloud
storage takes about a second whatever its size, and reading a picture after that takes almost
nothing. The waits overlap: 3 at once gave 2.7 pictures a second, 8 to 16 gave 4 to 8.5, and 32 no
more than 16. So pictures are fingerprinted 12 at a time there, and a face scan reads them ahead of
the models (`core/read_ahead.py`, at most 24 waiting in memory, none over 16 MB). A picture that
could not be read ahead is read in its turn, under the scan's own time limit.

A disk that doesn't answer the seek-penalty question (often a USB disk behind a bridge chip,
the likeliest spinning disk) gets the cautious count of 2.

The face scan's decode workers also stay under the count for videos, since decoding reads the file.
Scans open videos through their own gate of 2 (`loaders.SCAN_VIDEO_OPENS`), apart from the 3
the window's thumbnails use, so a scan on a slow vault can never make video thumbnails wait.

## CPU

- **The engine runs below normal CPU priority** (`BELOW_NORMAL_PRIORITY_CLASS`, set at
  start). The app's window is in a normal-priority process, so it always gets the processor
  first, even when a scan's model threads use every core. The engine's own threads stay
  equal to each other. Measured again on 2026-12-27 against normal priority, and with the model's
  idle threads sleeping instead of spinning, twice each on one Windows machine with four cores: no
  difference that held in both rounds, on the pages or on the other programs. So it stays as it is.
- **Inference threads**: a scan's model uses every core but two
  (`MEDIAMIND_SCAN_RESERVED_CORES`, default 2), and with one face scan at a time that budget
  is no longer multiplied.
- **One loaded face model for every job** (`ProviderManager.create`): a copy takes 0.5 to 1.1 GB and
  brings threads of its own. It goes when the last job lets go of it. Whoever needs another setting
  (a closer look has a lower cutoff) sets it on a copy of the detector, never on the shared one.
- **Native code that holds Python's lock stops the whole engine**, whatever its priority. The two
  found: `ml_dtypes` (loaded early, `load_what_stops_the_engine`) and decoding every file to see
  whether it is whole (`core/downloading.py` now recognises pictures by their last bytes).
- **Not used: Windows' background mode** (`PROCESS_MODE_BACKGROUND_BEGIN`). It would also
  lower disk priority, but Microsoft warns that threads in it must not share locks with
  other threads, and every engine thread shares Python's GIL with the threads serving the
  app. That risks stalls in what you are looking at. Measure before trying it.

## Quiet and busy, measured (2026-12-27)

Windows, 4 cores, invented files, the requests the app makes, every 0.35 s; median / slowest answer.
"Busy" is everything at once: a face scan with the real model, a duplicate check behind it, a new
file a second in a watched folder, Sort people every 10 s, one other program for every core and one
that writes to the drive without a pause. Two rounds of each version, taken in turn.

| | Quiet | Busy, before s195 | Busy, after |
|---|---|---|---|
| Who's who, faces | 0.6 / 0.7 s | 0.5 / 0.6 s | 0.6 / 1.1 s |
| Who's who, people | 0.3 / 0.4 s | 0.0 / 0.4 s | 0.5 / 0.7 s |
| People page | 0.04 / 0.1 s | 0.4 / 0.7 s | 0.06 / 0.5 s |
| One person's page | 0.5 / 0.5 s | 0.4 / 1.2 s | 0.5 / 0.5 s |
| One person's files | 0.8 / 1.0 s | 0.5 / 0.5 s | 0.5 / 0.6 s |
| Duplicates | 0.4 / 0.6 s | 0.2 / 0.4 s | 0.1 / 0.1 s |
| Name a face | 0.03 / 0.06 s | 0.2 / 0.4 s | 0.08 / 0.2 s |
| Ignore a face | 0.02 / 0.03 s | 0.6 / 2.0 s | 0.07 / 1.2 s |
| People sidebar | 0.06 / 0.07 s | 25.8 / 42.8 s | 0.08 / 0.5 s |
| A person's picture | 0.09 / 0.1 s | 16.7 / 66.9 s | 0.1 / 0.1 s |
| Thumbnail in No faces, Ignored, groups | 0.01 / 0.03 s | 8.6 / 14.4 s | 0.01 / 0.04 s |
| List of folders | 0.00 / 0.00 s | 6.8 / 14.2 s | 0.00 / 0.04 s |
| Suggestions | 0.01 / 0.03 s | 4.3 / 11.9 s | 0.3 / 1.0 s |
| Sort people, until it begins | - | 3.3 / 20.0 s | 0.2 / 2.7 s |
| Start of the engine | 2.1 / 2.2 s | 1.8 / 2.2 s | 2.0 / 2.2 s |

The quiet column is another machine than the busy ones, so do not compare them to the tenth. Over
twelve busy rounds of each version on six machines, the old one met "database is locked" or left a
question unanswered for 100 s in seven; the new one in none, with 4.6 s as its slowest answer. A page
that was not waiting for anything can take a little longer than before: the face scan next to it now
gets through its work instead of standing still. A drive that stops for three seconds still holds up every
answer for three seconds (seen once). Not measured: a drive that never answers while everything else
is busy.

Almost no memory left (another program takes it until under 1 GB is free and keeps using it, beside
MediaMind's own work; two rounds of each version): slow, but it keeps answering. The slowest answer
was 9.2 s and nothing was refused; before s195 five questions had no answer in 100 s and 12 were refused.
The face scan crawls, some pages take 4 to 9 s at their worst, and the engine stood still for 3 s once.

## Locks

- **The index has one writer at a time.** Read and work out first, then write in short goes:
  `core/faces/sort_writes.py` is the pattern (at most 200 rows or 0.25 s, then a gap longer than the
  0.1 s a waiting connection sleeps; answers given meanwhile are looked at again; no lock when
  nothing is new). A sort once held the lock for 16 s, and a name given meanwhile waited for it.
- **Never ask for a lock while writing the index**, except the four that never write while held
  (`copies`, `folder_choices`, `jobs`, `libraries`). A run of the whole test suite with every lock
  watched (2026-12-27: 50 locks, 114 orders) found no two taken in opposite order. It covers only
  what the tests do.
- **A busy index delays a save, it never cancels it.** Results that cannot be worked out again for
  free go through `store/db.when_free`; fingerprints that could not be saved stay in their buffer
  (`store/fingerprints.py`). Whoever reads rows that another thread buffers calls `flush()` first,
  which also waits for the rows being written at that moment.
- **A new, empty index** is made aside with one wait for the disk (`store/new_database.py`), not one
  for every table: 0.2 s instead of 0.7 to 1.1 s on Windows, and seconds on a slow disk.
- **Two jobs that move files in one folder**: the look and the start are one step
  (`jobs.FolderTaken`, answered with 409), or two requests at the same moment both passed.
- **Every save is flushed to the drive** (SQLite's default). Leaving that out would be faster beside
  a program that keeps the drive busy, but a power cut could take the last answers and the records
  an undo needs.

## Logs

`engine.log` shows the queue: "Job X (faces) waits for job Y (faces) on the same drive or
face model", then "Job X (faces) starts after waiting 42.0s", or "cancelled before it
started". Every job ends with one line that says where its time went, for example "steps: hashing
41.0 s (6% of one core, 210 MB read), detecting 90.2 s (240% of one core, 35 MB read)". A long step
with a low CPU share waited for a drive. CPU and MB are the whole engine's during that step, the
index included. "Copies in other folders" ends with the seconds of each of its own parts. Each drive's class is logged once: "Drive C: is ssd: long jobs read 8 files at
once".

## Known limits

- The `mediamind` command line is a separate process with its own job manager. A CLI scan
  and an app scan of the same drive do not queue behind each other.
- A vault reached both by a UNC path and a mapped drive letter counts as two drives.
- A drive's class is decided once per engine start. A disk plugged into a letter that
  earlier had another kind of disk keeps the old class until the engine restarts.
- Arrivals and ingest are not queued behind scans: they are small and you are waiting for
  them in Suggestions. They read one file at a time.

## Who's who: moves and sorts take turns in the app

The engine queues a second move in a folder while one runs; the app also lines them up
(`Utils/MediaMind/LibraryQueue.cs`): one per folder, in the order asked, for sorts, person
and inbox moves, group-picture placement, copy removal, move undo and no-face moves.
Names and answers don't queue. The line lives in the app's process: closing the window to the tray keeps it, Quit drops it
(Quit also stops the engine).

## Watched folders

New files are read as they arrive by one lane per drive for pictures and one per drive for
videos (`core/ingest_worker.py`), so a long video or a slow drive holds up nothing else; each
lane reads as many files at once as the drive takes (`core/drives.read_workers`). A video
waits until all of it is there (`core/video_file.py`), and positions past the end of a cut-off
one are not searched for. Every video logs its size, and its time split into fingerprint, faces
and thumbnail. In dev mode a pending code reload stops new files being taken; the catch-up at
the next start finds them.

### What a video costs, and the measured floor (2026-12-10, one laptop)

- **Hash** (`core/hashing.identity_hash`): a new video of 64 MiB or more is sampled (five 1 MiB
  slices), unless a file of its size is already recorded in full. An unchanged file keeps its
  kind of hash for good. A copy sent to the Recycle Bin is compared by slices spread over both files (`copy_sets.alike`); a permanent delete also needs matching fingerprints or both files read through.
- **Frames** (`core/loaders.sample_keyframes`): one seek per frame and the keyframe decoded alone;
  short clips decode forward. Frame numbers from 100 up; older faces keep 0 to 9.
- **Face model**: about 90 ms a frame on the Intel graphics chip, and the largest cost for a local
  video. Parallel calls gain 14 %, batches nothing; half precision was not faster in the pipeline.
- **A vault stored in cloud storage**: every uncached read is a download of about 1 s, with or
  without the vault's encryption in the path. Reads of one file queue; different files overlap
  (4 at once halved the time per video, 8 tripled it). Only keeping the folder offline removes this.

## What a page costs

Measured 2026-12-11 on the engine alone (no app drawing), repeat calls, on a large real library:

| Read | Before | After | What was wrong |
|---|---|---|---|
| Who's who, people list | 1.85 s | 0.08 s | opened every folder's index; now reads the example cache |
| People tree | 0.23 s | 0.05 s | three queries per person; now grouped, from a covering index (schema v19) |
| Who's who, faces | 0.6 s | 0.3 s | built every face tile to send 300 |
| Suggestions | 4 s | 1.5 to 2 s | waited 3 s on every visit for a folder that takes longer |

### On the one index

Measured on a copy of a large real library (s152), first read, engine alone. "Folder indexes"
is what the app does until the switch.

| Page | Folder indexes | One index |
|---|---|---|
| People view | 2.2 s (13.5 s before the link lookup was fixed) | 16 s (later, 2026-12-11, on a fresh copy: 0.6-1.2 s on the one index against 0.9-1.7 s on folder indexes) |
| Suggestions | 3 s | 3 s |
| One large folder: person list | 0.2 to 0.6 s | 0.5 to 1.1 s |
| One large folder: Who's who faces | 0.5 s | 0.6 s |
| One large folder: pending matches | 0.6 s | 0.9 s |

The People view is the one that is not ready: it opens every folder three times (face data,
named persons, link suggestions), and each open builds that folder's views. The way out is one
pass over the whole index for this page.

Rules that keep it so: no query inside a loop over people or files on a page read; a page read
never opens every folder's index (use `core/example_cache.py`); build only the page that is sent;
a slow folder is waited for once, not on every request.

Not measured: the app's own drawing time, which is on top of these.
