"""`mediamind index migrate`: build the one app-wide index beside the folder indexes."""

from __future__ import annotations

import logging
import time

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


def add_parsers(sub) -> list:
    index = sub.add_parser("index", help="the app-wide index (not used by the app yet)").add_subparsers(
        dest="cmd", required=True)
    m = index.add_parser("migrate", help="combine the folder indexes into one; they are only read. "
                                         "Close the app first when using --apply")
    m.add_argument("--apply", action="store_true", help="write index.sqlite3 (default: report only)")
    m.add_argument("--json", action="store_true")
    m.set_defaults(func=cmd_migrate)
    return [m]
