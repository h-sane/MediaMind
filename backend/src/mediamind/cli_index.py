"""`mediamind index migrate`: build the one app-wide index beside the folder indexes."""

from __future__ import annotations

import json
import logging
import time
from contextlib import closing
from pathlib import Path

from mediamind.core.libraries import LibraryRegistry

logger = logging.getLogger("mediamind.cli")


def cmd_migrate(args) -> int:
    from mediamind.cli import _emit
    from mediamind.store.migrate_index import MigrationError, migrate

    started = time.monotonic()
    logger.info("index migrate started (%s)", "apply" if args.apply else "dry run")
    try:
        report = migrate(LibraryRegistry(), apply=args.apply)
    except MigrationError as exc:
        logger.error("index migrate stopped: %s", exc)
        return 1
    except Exception:
        logger.exception("index migrate failed")
        return 1
    logger.info("index migrate finished in %.1fs", time.monotonic() - started)
    _emit({"mode": "built" if args.apply else "dry run, nothing written", **report}, args.json)
    return 0


def cmd_settle(args) -> int:
    from mediamind.cli import _emit
    from mediamind.store import settle

    try:
        with closing(settle.open_index()) as conn:
            if args.number is None:
                found = settle.items(conn)
                if args.json:
                    print(json.dumps(found))
                else:
                    for i in found:
                        people = ", ".join(f"{p['name']} [{p['id']}]" for p in i["persons"])
                        print(f"{i['id']}  {i['kind']}  {i['detail']}  {people}  {'; '.join(i['files'])}")
                    _emit({"to settle": len(found)}, False)
                return 0
            settle.answer(conn, args.number, args.answer or "")
            logger.info("index settle: item %d answered %r", args.number, args.answer)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("index settle: %s", exc)
        return 1
    return 0


def cmd_export(args) -> int:
    from mediamind.cli import _emit
    from mediamind.store import export_index, settle

    try:
        with closing(settle.open_index()) as conn:
            written = export_index.write(conn, Path(args.file))
    except OSError as exc:
        logger.error("index export: %s", exc)
        return 1
    logger.info("index export finished: %s", written)
    _emit(written, args.json)
    return 0


def cmd_switch(args) -> int:
    from mediamind.cli import _emit
    from mediamind.store import switch
    from mediamind.store.migrate_index import MigrationError

    registry = LibraryRegistry()
    try:
        if args.cmd == "rollback":
            report = switch.rollback(registry)
        elif args.yes:
            report = switch.switch(registry)
        else:
            from mediamind.store.migrate_index import migrate

            report = {"mode": "preview, nothing changed; run again with --yes", **switch.state(),
                      **migrate(registry)}
    except (switch.SwitchError, MigrationError) as exc:
        logger.error("index %s: %s", args.cmd, exc)
        return 1
    except Exception:
        logger.exception("index %s failed", args.cmd)
        return 1
    _emit(report, args.json)
    return 0


def add_parsers(sub) -> list:
    index = sub.add_parser("index", help="the app-wide index (used once switched)").add_subparsers(
        dest="cmd", required=True)
    m = index.add_parser("migrate", help="combine the folder indexes into one; they are only read. "
                                         "Close the app first when using --apply")
    m.add_argument("--apply", action="store_true", help="write index.sqlite3 (default: report only)")
    m.add_argument("--json", action="store_true")
    m.set_defaults(func=cmd_migrate)

    s = index.add_parser("settle", help="list what the migration left for you, or answer one")
    s.add_argument("number", type=int, nargs="?")
    s.add_argument("answer", nargs="?", help="same, different, none, dismiss, a person's number, or keep:<number> (both names are that person)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_settle)

    e = index.add_parser("export", help="write names, Nos and tags to a readable file")
    e.add_argument("file", help="a new .json file; never overwritten")
    e.add_argument("--json", action="store_true")
    e.set_defaults(func=cmd_export)

    w = index.add_parser("switch", help="use one index from now on. Close every MediaMind first")
    w.add_argument("--yes", action="store_true", help="do it (default: preview only)")
    r = index.add_parser("rollback", help="go back to the folder indexes as they were at the switch")
    for p in (w, r):
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=cmd_switch)
    return [m, s, e, w, r]
