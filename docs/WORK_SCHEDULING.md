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

## Every kind of work, and its class

| Class | Work | Rule |
|---|---|---|
| P0, what you are looking at | thumbnails, folder listing, Suggestions read, reachability probes, people pictures | Never queued. Protected by headroom: scans leave cores free and read fewer files at once on slow drives. |
| P1, short user actions | teach-sort (Sort), sort plans, moves (`people-move`, `organize-execute`, global moves), copy removal (`dedupe-execute`, `inbox-remove-copies`), merge, materialize | Start at once. Still never overlap another job on the same folder (`EXCLUSIVE_JOB_TYPES`). |
| P2, long user scans | face scan (`faces`), duplicate check (`dedupe`) | Queue: one per drive, and one face scan in the whole app. First come, first served. |
| P3, background | watched-folder arrivals and ingest, the watcher's catch-up, thumbnail pre-warm, example backfill | Small batches, one file at a time; not queued (see Known limits). |

P1 jumping ahead of P2 is the practical form of "shortest job first": the job type is a good
size estimate (a Sort takes seconds, a scan takes minutes), and shortest-first is the proven
best order for the average wait (Schrage; Harchol-Balter et al., *Analysis of SRPT
scheduling*, 2001).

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

## How many files a scan reads at once (per drive)

`core/drives.read_workers(path)`:

| Drive | Readers | Why |
|---|---|---|
| SSD | 8 | Parallel reads keep an SSD's queue busy; gains level off around 8. |
| Spinning disk or USB stick | 2 | Parallel whole-file reads make the heads jump between files. Detected from Windows' "seek penalty" answer. |
| Network share, UNC path, encrypted vault (WebDAV, WinFsp) | 3 (`MEDIAMIND_REMOTE_READERS`) | One link serves every read. Whole-video reads in parallel are what timed files out. |

The face scan's decode workers also stay under this count, since decoding reads the file.

## CPU

- **The engine runs below normal CPU priority** (`BELOW_NORMAL_PRIORITY_CLASS`, set at
  start). The app's window is in a normal-priority process, so it always gets the processor
  first, even when a scan's model threads use every core. The engine's own threads stay
  equal to each other.
- **Inference threads**: a scan's model uses every core but two
  (`MEDIAMIND_SCAN_RESERVED_CORES`, default 2), and with one face scan at a time that budget
  is no longer multiplied.
- **Not used: Windows' background mode** (`PROCESS_MODE_BACKGROUND_BEGIN`). It would also
  lower disk priority, but Microsoft warns that threads in it must not share locks with
  other threads, and every engine thread shares Python's GIL with the threads serving the
  app. That risks stalls in what you are looking at. Measure before trying it.

## Logs

`engine.log` shows the queue: "Job X (faces) waits for job Y (faces) on the same drive or
face model", then "Job X (faces) starts after waiting 42.0s", or "cancelled before it
started". Each drive's class is logged once: "Drive C: is ssd: long jobs read 8 files at
once".

## Known limits

- The `mediamind` command line is a separate process with its own job manager. A CLI scan
  and an app scan of the same drive do not queue behind each other.
- A vault reached both by a UNC path and a mapped drive letter counts as two drives.
- A drive's class is decided once per engine start. A disk plugged into a letter that
  earlier had another kind of disk keeps the old class until the engine restarts.
- The watched-folder ingest model is separate from a scan's model, so a face scan and a
  watched folder's faces can both hold one.
- Arrivals and ingest are not queued behind scans: they are small and you are waiting for
  them in Suggestions. They read one file at a time.
