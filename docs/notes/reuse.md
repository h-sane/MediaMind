# Reuse

Nothing a scan read or worked out from a file may be worked out again (set 2026-12-11). Within one index: new per-file work needs a column or table and a case in `tests/test_no_repeat_work.py`; `store/renamed.py` finds a renamed file's old record. A known file that only changes place is never read again: `core/own_moves.py` for moves MediaMind makes, `core/moved_outside.py` for files moved in Explorer, also while the app was closed (watched folders). Sharing between folders comes only from the one index (ADR-0013); a folder index never reads another folder's index.
