# How fast the engine answers

Two scripts time the engine on invented pictures and people, never on a real library:

- `python backend/scripts/bench_engine.py`: starting the engine, listing and searching a big folder, thumbnails,
  a duplicate check, new files in a watched folder.
- `python backend/scripts/bench_whos_who.py`: Who's who and Sort people ([WHOS_WHO_SPEED.md](WHOS_WHO_SPEED.md)).

Run them before and after a change that is meant to make something faster, on the same computer. A change that moves
no number is not made. What the app itself does (drawing a grid, scrolling) is not in here: that needs the app on Windows.

## Starting point (2026-12-27, a 4-core Linux machine, 1,500 pictures, 20,000 listed files)

| What | ms |
|---|---|
| Starting the engine process until it answers | 1,111 |
| Listing a folder of 20,000 files (`/fs/list`) | 364 |
| Searching it (`/fs/search`) | 135 |
| Duplicate check of 1,500 new pictures | 5,331 |
| The same check again | 555 |
| Opening Duplicates | 14 |
| 300 thumbnails, made | 3,095 |
| 300 thumbnails, kept ones | 1,379 |
| 60 new files in a watched folder | 431 |
| 1 new file in a watched folder | 32 |

Later runs of the same code gave 5 to 10% either way, so compare old and new in alternating rounds before believing a
small difference.

## What changed on 2026-12-27

On the invented folder of `bench_whos_who.py` (20,000 files, 47,000 faces, 505 people, one index):

| What | Before | After | How |
|---|---|---|---|
| A person's files (search by person, a person's page) | over 8 s, cut off | 23 ms | one read by key instead of the folder's views per face |
| Pictures of several people (`/multi-person`) | over 8 s, cut off | 0.43 s | one read instead of one per picture |
| Move suggestions across folders | over 8 s, cut off | 1.6 s | each folder opened once |
| People across folders | 520 questions, 198 ms | 16 questions, 158 ms | links read at once |
| The Duplicates list | 653 questions, 143 ms | 51 questions, 110 ms | every set's files in one read |
| Who's who, the People list | 4.4 s | 0.8 s | everyone's file count in one keyed read |
| Sort people after an answer, or with nothing changed | 8.4 s | 2.4 s | scores kept between sorts |
| Sort people, first time after a start | 9.5 s | 6.7 s | two blocks of faces at a time |

The table at the top did not move: none of these changes touch it.

### A page and its pictures at the same time

Every table here times one request at a time. The app asks for a page's data and its face pictures together, and that
was another story: on 6,000 files, the seven reads behind Who's who one after the other, beside eight threads asking
for face pictures without a pause (the engine and its pages process over HTTP):

| | Alone | Beside pictures, before | Beside pictures, after |
|---|---|---|---|
| The seven reads together | 1.5 s | over 45 s (cut off) | 1.9 to 3.3 s |
| Naming 100 faces | 0.08 s | 1.6 s | 0.1 s |
| Naming one face | 9 ms | 170 ms | 40 ms |

SQLite hands Python's lock back at every row, so each picture being answered takes its share of every one of the
thousands of rows a page reads. A picture now lets the read or the answer that is running finish (`foreground.after_this_read`, 2 s
at most) and then goes, before the next read is through: the pictures still appear while the rest of the page loads.

### Actions over many files

A second pass timed every route the engine has (93 that read, 140 that write) and followed each loop over files, faces
or people that asks the index something. On an invented folder of 6,000 files, one index:

| What | Before | After | How |
|---|---|---|---|
| Naming 200 faces | 2.5 s | 0.2 s | a face is found by its number, not by listing the folder's files |
| "Not them" for 60 faces | 0.5 s | 0.04 s | the same |
| Answering 200 review questions | 0.6 s | 0.3 s | the same |
| Organizing 5,400 files into people's folders | 25 s | 1.6 s | a moved file is found by its key, not by reading the folder |
| Undoing that | 31 s | 2.0 s | the same |
| Organize preview, 30 bound folders | 2.0 s | 0.2 s | bound folders compared once per folder, not once per file |
| Folder suggestions, 150 of them | 11 s | 0.4 s | the folder's files read once for all of them |
| No faces found: 100 files are this person | 1.5 to 1.9 s | 0.09 s | the person looked up once, all saved together |
| Ignoring 100 faces | 1.1 s | 0.03 s | one request and one save instead of 100 |
| Tagging 50 files a scan could not read | 1.8 s | 0.04 s | one request and one save instead of 50 |
| People page after a pin or a hidden person (20,000 files) | 0.3 to 0.5 s | 0.15 to 0.25 s | who is who is kept until the index changes |

Fewer saves without a number worth a row on this machine's fast disk: moving everyone's files, marking duplicates,
keeping files with no face, the first opening of People. Each save waits for the disk, so a slow one gains more.

Already quick, and left alone (6,000 files, under 0.35 s for 200 to 300 files): moving, copying, deleting and undoing
in the folder view, renaming and merging people, ignoring files and bringing them back, folder choices, pins, hiding,
tags, export, group rules and folders, watching a folder.

## Tried or looked at, and left alone

- **More indexes.** `EXPLAIN QUERY PLAN` over every read of Who's who, the People page and a sort shows no search
  without an index. The slow ones joined two of a folder's views, which no index can help.
- **WAL and transactions.** WAL is on, and writes go in transactions. `synchronous` stays at FULL: NORMAL would be a
  little quicker and can lose the last answers in a power cut.
- **Saving a duplicate check's files 50 at a time.** 3.3 s to 3.0 s for 1,000 tiny pictures; decoding real ones takes
  far longer than saving them.
- **"Not duplicates" for many sets.** 12 ms per set, the cards leave the screen at once, and a set that fails comes
  back alone.
- **WebP thumbnails.** 40% smaller, but 4 to 14 times slower to make and 1.5 times slower to open than JPEG. A kept
  thumbnail takes the engine 0.6 ms.
