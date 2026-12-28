# People tab V4

The People tab answers four questions: who is in my pictures, where is everything of one person,
what still has to be put right, and why does MediaMind think this is them. V3
(`PEOPLE_TAB_V3_DESIGN.md`) built the snapshot everything here reads. V4 gives each person a page of
their own, lets that page move files and correct faces, and makes the home page say what is worth
doing before anything is searched for.

## Pages and addresses

| Address | Page |
|---|---|
| `People` | Everyone |
| `people-in:{folder}` | A group: the people whose own folders lie in that folder, then those only seen in its files |
| `people-in:c:{id}` | A collection, shown as a group page |
| `people:{tab}:{person}` | One person; tab 0 files, 1 faces, 2 group pictures |

A named person is addressed by name (`n:{name in small letters}`), so a tab, a bookmark or Back still
finds them after the index was rebuilt or two entries became one. Somebody without a name is addressed
by their entry (`p:{library}:{number}`). `Utils/MediaMind/MediaMindPages.cs` builds and reads them.

## Home page

1. Search first, at the top: names, tags, groups. Enter opens whoever is first.
2. Chips narrow everyone down to the people something is to be done about: questions waiting, barely
   checked (many files from one confirmed look, or from none), files outside their folder, no folder
   yet, not named yet. The line under each face then
   says how much of it there is, and a click opens the tab where it is dealt with.
3. "Worth a look": at most three cards, the person each of the first three matters most for.
4. Pinned people and folders, groups, collections, tags, then everyone. Everyone lists named people; the unnamed stay
   behind the "Not named yet" chip and search. That chip leaves out a face seen in one file and nowhere else
   (`again == 0`: no unnamed or unassigned face in another file matches it at the clustering bar), unless it is
   pinned, tagged or in a collection. A file count alone would not do: a face in a new file joins a person by itself
   only when almost identical, so the person would stay at one file and never come back.

Search puts names that start with what was typed first, then names that contain it, then people found by a tag
or a folder. A name typed on a tile belongs to that person (`NameDraft`), never to the box: the grid
reuses its boxes, and the next person would get the name.

Groups are not made by hand. A folder that holds the own folders of two or more people is a group, and a
group inside a bigger one is nested in it (`people_hub` "families"). Moving a person's folder changes
their group and nothing has to be updated.

A group page shows one tile per person, never a person inside another's tile: first the residents (own folder inside
the group's), then the visitors, named people seen in its files whose folder is elsewhere or not set, with "Seen here
in N files" (`people_hub.families`). Unnamed faces are not listed there. Below them come the folders right inside the
group that are nobody's own folder, each with why: faces to name (opens Who's who), duplicates only, shared, or nobody
recognised. Picking one person on the home page opens their page; the pop-up is for several. It offers Show all its files, Open the folder
and Pin. A collection opens the same page with only Pin. A pinned folder that is not a group opens in a new tab.

The page shows the last answer at once and asks again behind it. Coming back to it restores the search,
the chip, the folder and the scroll position.

## A person's page

**Files.** Every file they are in, grouped by the folder it lies in, their own folder first. Each file has
its name and one reason (`why`):

| `why` | Meaning |
|---|---|
| `home` | In their own folder |
| `group_home` | With others, in the folder of one of them or the one their rule names |
| `ready`, `ready_group` | Can move to their folder, or to the group's |
| `check` | Another face in it needs a look first |
| `others` | Only them by the faces, but in somebody else's own folder |
| `group` | Several named people and no rule yet |
| `no_folder` | They have no folder of their own |
| `copy` | An exact copy of a file already there; Duplicates deals with it |
| `kept` | With others, and the user said to leave it here |

Every reason but the first two is a filter with something to do under it (`FileMoveVisibility`,
`FileNextText`): select, choose a folder and move; or the page or tab where it is dealt with. A new
reason needs one too: a count nobody can act on is a dead end.

The reasons come from the same functions Who's who reads (`placement`), so the two pages never disagree
about what is ready.

**Faces.** What the engine compares new faces with, and what it filed because of that:

- *Used as examples*: with how many faces each one brought in, and a mark on one unlike the rest.
- *Is this them?*: too close to call.
- *Filed without asking*: the least certain first.
- *Theirs, but not used as examples*.

One click stops a face from being used as an example and keeps the file theirs. "Not them" takes the name
off and keeps faces like it from being matched again. Every answer sorts that person's unanswered faces
again, so a wrong example takes back what it brought in. Quick answers one after another share one job.

Any answer can be undone from its message. `store/face_answers.py` keeps what was known of those faces before
(names, Nos, whether they are learned from) and puts exactly that back; the sort after it returns what
had followed from the answer. The last 50 are kept while the engine runs. A No also counts against faces like
it, so undoing one looks through every face without a name again, not only the ones answered.

**Group pictures** (redone 2026-12-28; it was cards with three pictures and a Move that only took files
"waiting", so with everything in somebody's folder there was nothing to press). A work place: the sets of
people on the left ("Everyone" first), the picked set's files beside it by the folder they lie in, all of
them, whatever their reason. One folder is chosen for the set (`GroupDestinations`: group folders nearest
first, each person's own, their common folder, any other); files already in it leave the list, so Select
all, let go of some, Move, choose another folder, Select all empties the set in rounds. Move takes the
picked files through the same plan, question and undo as the Files tab. A click toggles a file
(`SelectionMode=Multiple`), because letting go of a few out of hundreds is the main gesture. The choice is
kept as `picked` unless a rule ("every time", the box) already stands.

**Always up to date.** The page listens to every write the app makes (`MediaMindApiClient.Wrote`) and every
job that ends, from any page (`PersonPage.Fresh.cs`). The reasons and counts are asked for at once with
`places?kept=true`, which reads them afresh over the snapshot at hand; the page itself, which needs a new
snapshot (5 to 9 s on a large index), follows, one read at a time. Before, each answer threw away the read
the one before it had started, so ten answers in a row left the counts old for over a minute.

**Group folders.** `group_folders` lists, per group folder on disk, where its pictures of several people go.
Membership is where people's own folders lie, so nobody lists members by hand. `placement.shared_for` offers
the common group's folders nearest first, and a file inside one is not a question.

**The column on the right.** Their folder, tags, who they belong with by their folders, who they are often
seen with, and the folders their files are in.

## Moving

Nothing moves without a preview: how many files, where to, who else is in them, whose folder they leave, and
what cannot be reached. The plan carries a hash, and the move is refused when the files changed since. The
move itself is the one every other page uses: copy, check, then delete the original, with a manifest and Undo.
A file whose exact copy is in the destination stays and goes on the Duplicates page.

## What counts as known

The bar a face has to pass depends on how many different looks of the person were confirmed
(`core/faces/classify.py`). Examples closer than `SAME_LOOK` to each other are one look: fifty frames of one
video say no more than one picture. With one look the bar is highest, with two it is lower, from three on it is the
usual one. A face that is closer to one the user refused than to any example is not filed; it is asked about.

`face_assignments.learn` (schema v22) lets a face keep its name and teach nothing.

## Engine

| Route | What it answers |
|---|---|
| `GET /people-view/overview` | Everyone, folders, families; `kept=true` takes the last answer |
| `GET /people-view/insights` | Per person: looks, faces filed, questions |
| `GET /people-view/person` | Files, folders, groups, relations |
| `GET /people-view/person/places` | The reason for each file, and the rules for sets of people |
| `GET /people-view/person/faces` | Examples, questions, filed and left-out faces |
| `POST /people-view/person/answer` | yes, no, someone else, stop using, use again; faces or whole files |
| `POST /people-view/person/answer/undo` | Takes one answer back, by the `undo` it was given |
| `POST /people-view/person/recheck` | Sorts one person's faces again |
| `PUT /people-view/person/home` | Their folder |
| `POST /people-view/person/move-plan`, `/move` | Preview and move |
| `PUT /people-view/group-rule` | Where a set of people's pictures go; `ask` keeps the folder and makes no rule |
| `GET`, `PUT /people-view/group-folders` | The folders a group keeps pictures of several people in |
| `POST /people-view/export` | A zip of everything shown, or of the files picked |

Reads are answered by the pages process (`api/pages.py`), so a scan or a move never makes the page wait. Code:
`core/people_hub.py` (snapshot), `core/person_page.py`, `core/person_faces.py`,
`api/routes/person_page.py`. CLI: `mediamind people` (`cli_people.py`, `cli_person.py`).

## Decided against

- **Judging whether her matches are right.** A wrong example looks convincing to the engine by definition. The page
  shows what decided and lets the user judge.
- **Deleting faces to gain accuracy.** Measured before (see "Face matching" in `CLAUDE.md`): it does not help, and it
  loses what the user confirmed.
- **A second, folder-by-folder view** (removed 2026-12-26). It placed each person by the first folder that happened to
  hold a face of theirs, so a person's own folder card swallowed them and every unnamed stranger counted as a person.
  Two views that disagree are worse than one; groups already follow the chosen folders.
- **Groups made by hand.** The folders already say it, and a second list would drift from them. Collections stay for
  what folders do not say.
- **A pop-up for one person.** It could not hold folders, faces and groups at once, and Back did not lead to it. It
  remains for several people picked together and for a folder's files.
