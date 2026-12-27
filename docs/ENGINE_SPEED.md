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

## Tried or looked at, and left alone

- **More indexes.** `EXPLAIN QUERY PLAN` over every read of Who's who, the People page and a sort shows no search
  without an index. The slow ones joined two of a folder's views, which no index can help.
- **WAL and transactions.** WAL is on, and writes go in transactions. `synchronous` stays at FULL: NORMAL would be a
  little quicker and can lose the last answers in a power cut.
- **Saving a duplicate check's files 50 at a time.** 3.3 s to 3.0 s for 1,000 tiny pictures; decoding real ones takes
  far longer than saving them.
- **WebP thumbnails.** 40% smaller, but 4 to 14 times slower to make and 1.5 times slower to open than JPEG. A kept
  thumbnail takes the engine 0.6 ms.
