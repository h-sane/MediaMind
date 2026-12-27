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
