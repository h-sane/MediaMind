"""Which kind of folder a library is: an inbox or a people folder.

An *inbox* is where pictures arrive and get sorted out of (Downloads, Telegram Desktop, WhatsApp):
nobody belongs there. A *people folder* is where people's pictures are kept (BANDS\\ORBIT). Who's who
and the sort treat them differently: an inbox has no members or guests, and its people's files are
moved out to their own folders. The user's choice is kept on the library (Library.role); without
one, `guess_role` decides, and the page asks once.
"""

from __future__ import annotations

import os
from pathlib import Path

INBOX, PEOPLE = "inbox", "people"
ROLES = (INBOX, PEOPLE)

# Folder names that only ever collect what other people send or the browser saves.
ARRIVAL_NAMES = ("downloads", "whatsapp", "whatsapp images",
                 "whatsapp video", "telegram", "signal", "airdrop", "received files")


def _downloads() -> str | None:
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return os.path.normcase(os.path.join(home, "Downloads")) if home else None


def _arrives(name: str) -> bool:
    folded = name.casefold()
    return folded in ARRIVAL_NAMES or folded.endswith("gram desktop")  # Telegram and its forks


def guess_role(path: str, folders_inside: int, members: int) -> tuple[str | None, str]:
    """(role or None, why). `folders_inside`: people's own folders inside this folder; `members`:
    people with enough examples named here to belong (teach.MEMBER_EXAMPLES)."""
    # The arrival places come before `members`: answering an inbox's questions names faces in it,
    # which would otherwise turn it into a people folder after a few answers.
    if folders_inside:
        return PEOPLE, "People's own folders are inside it."
    p = os.path.normcase(os.path.normpath(path))
    dl = _downloads()
    if dl and (p == dl or p.startswith(dl + os.sep)):
        return INBOX, "It is your Downloads folder."
    if any(_arrives(part) for part in Path(path).parts[1:]):
        return INBOX, "Chat apps save the pictures you're sent in folders like this one."
    if members:
        return PEOPLE, "People were named here as belonging to it."
    return None, ""


def is_inbox(registry, library_id: str) -> bool:
    """Only an explicit choice counts here: the sort never changes on a guess."""
    lib = registry.get(library_id) if registry is not None else None
    return bool(lib and lib.role == INBOX)


if __name__ == "__main__":
    assert guess_role(r"D:\Media\Kotatogram Desktop", 0, 0)[0] == INBOX
    assert guess_role(r"D:\Media\Telegram Desktop\Chats", 0, 0)[0] == INBOX
    assert guess_role(r"D:\BANDS", 3, 0)[0] == PEOPLE
    assert guess_role(r"D:\Media\Kotatogram Desktop", 0, 2)[0] == INBOX
    assert guess_role(r"D:\Fans", 0, 2)[0] == PEOPLE
    assert guess_role(r"D:\Media\Kotatogram Desktop\..\BANDS", 1, 0)[0] == PEOPLE
    assert guess_role(r"D:\BANDS", 0, 0) == (None, "")
    print("folder_role self-check ok")
