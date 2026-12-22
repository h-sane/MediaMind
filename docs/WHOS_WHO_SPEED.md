# Who's who speed (December 2026)

What made Who's who slow, what changed, and what is left. All numbers are from
`backend/scripts/bench_whos_who.py` on a made-up folder: 20,000 files, about 47,000 faces,
505 people, 11,228 answered faces, one-index layout (`MEDIAMIND_INDEX=unified`), a 4-core
cloud machine. No real files or names. Run it again with:

    cd backend
    PYTHONPATH=src python scripts/bench_whos_who.py --files 20000 --keep /tmp/ww20k
    PYTHONPATH=src python scripts/bench_whos_who.py --files 20000 --keep /tmp/ww20k --profile sort

## Before and after (seconds)

| Action | Before | After |
|---|---|---|
| Open the page, all its calls at once, first time after the engine starts | 65.5 | 4.2 to 4.6 |
| Open the page again (nothing changed) | 64.0 | 0.05 to 0.6 |
| Open the page after an answer (the engine works the page out again within 3 s of quiet) | 62.6 | 0.12 |
| Review tab: "Or is it one of them?" tiles | 8.4 | 0.07 |
| Review tab: faces of this file (bubbles list) | 6.5 | 0.05 |
| Review tab: all bubble pictures of a file | 6.9 | 0.12 |
| Review tab: one bubble picture already made | 0.017 | 0.004 |
| Review tab: the big picture | 0.15 | 0.05 |
| Review tab: answering Yes or No | 9.4 | 0.2 |
| Ready to move | 9.5 | 0.43 |
| Group pictures | 2.0 (3.4 after the Ignore-this-file merge) | 0.82 |
| Sort people now (whole job) | 40.7 | about 8 |

## What made it slow

- **The one-index layout's views.** A folder's files, faces and people are views over the whole
  index. Reading through a view per person or per face re-ran the folder's file range each time
  (about 50 ms a read). The sort read each person's file count that way: 505 reads, 25 s.
  Now these reads go to the index's own tables by key, with one check that the file is in the
  folder, or one read for everyone.
- **Work repeated on every click.** Each call worked its answer out from scratch, and the page
  makes 13 calls. Answers are now kept until the index changes (`core/whos_who_cache.py`), and
  after a change the engine works the page out again in the background once things are quiet,
  so the next open finds them ready.
- **Pictures decoded again for every face.** A file with 10 faces was read and decoded 10 times
  for its bubbles. Now once per frame, and the next 3 questions' pictures are made ahead
  (`core/face_pictures.py`).
- **Comparing each face with everyone, one person at a time.** The closest-matches tiles and the
  sort read every face again for each of 500 people. Now all examples are compared in one product
  per block of faces (`core/faces/classify.py`, `core/faces/pick.py`).
- **Embeddings read when they were not needed.** The held-faces check and the examples read
  every face's embedding (2 KB each); now only the few faces that need one.

## What is left, and why

- **Sort people now, about 8 s at 47,000 faces.** About 4.5 s is scoring every face against every
  person's nearest examples: the product itself is 1.0 s at full use of 4 cores (the floor for a
  full re-sort in numpy), picking each person's nearest 3 of their examples another 3 s (numpy has
  no grouped top-3; a padded table, rounds of max and other layouts were tried and were slower).
  The rest is many small steps of about 0.4 to 1.2 s each (same-file links, saving each filed
  face's record, matching answers to faces). The next step would be keeping scores between sorts
  and working out again only the people whose examples changed; not done yet.
- **The very first open after the engine starts, about 4 s.** That is working every list out once.
  Since 2026-12-22 the last run's lists show meanwhile (`core/kept_answers.py`), unless something
  was answered, moved or run from the command line since they were read.
  After that, opens are 0.05 to 0.6 s.
