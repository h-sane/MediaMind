# MediaMind — User Guide

This guide covers the MediaMind desktop app for Windows: how to install or
start it, what each part does, and what to check when something looks wrong.
No coding knowledge is needed.

MediaMind is a file explorer built for photos and videos. It works on your
real folders. Nothing is imported into a hidden library, and nothing is
deleted or moved without you saying so.

---

## Starting the app

### From a release (no setup)

1. Download `MediaMind-<version>-WinUI-x64.zip` from the project's GitHub
   Releases page and unzip it.
2. Right-click **Install-MediaMind.ps1** and choose **Run with PowerShell**.
   Accept the admin prompt. The script trusts the test certificate that ships
   in the zip, installs the Windows App Runtime, then installs MediaMind.
3. Open **Files - Dev** from the Start menu. The app still carries that name
   and icon; the MediaMind name comes later.

The engine that finds faces and duplicates is bundled inside the app. You do
not install Python or start anything else.

Release v0.4.0 is older than this guide. It has the explorer, Scan for
People, the People sidebar and Suggestions. Who's who, the Duplicates page,
people's folders and automatic filing arrive with the next release; until
then they are in the build from source.

### From source (development)

See "Development setup" in the root [`README.md`](../README.md). In short:
build `winui-frontend/Files/`, then launch **Files - Dev** from the Start
menu. After a code change, close the app, build again, and launch again.

---

## What you see first

The window works like Windows File Explorer: a sidebar on the left, tabs
across the top, an address bar, a toolbar, and the folder's contents in the
middle.

On Who's who, Duplicates, the Studio and a people group, the address bar keeps
showing the folder you opened them from. Click any part of it to go there; the
last part takes you back to the folder itself. Search looks in that folder too.

Two things are different from File Explorer:

- **Folders show photos and videos only.** Documents and other files are
  still on disk, just not listed. Press **Ctrl+M**, or choose **Show all
  files**, to see everything. Press it again to go back.
- **People is near the top of the sidebar.** It lists everyone MediaMind has
  found in the folders you have scanned.

---

## The usual order of work

1. **Scan a folder for people.** This finds the faces and also finds
   duplicate copies.
2. **Name a few faces per person** in Who's who, then choose **Sort people
   now**.
3. **Answer the questions** MediaMind is not sure about (Needs your check).
4. **Clear out duplicates.**
5. Optional: **give each person a folder** and move their pictures into it.
6. Optional: **watch a folder** so new pictures are sorted as they arrive.

Each step is described below.

---

## 1. Scan for People

Open a folder and choose **Scan for People** on the toolbar (it is also in
the folder's right-click menu). Scan one group of pictures at a time rather
than a whole drive: a scan of a few thousand files finishes in minutes, and
a scan of tens of thousands can take hours.

If the folder has folders inside it, MediaMind first asks what to look for in
each: **Faces and duplicates** (already chosen), **Duplicates only**, or
**Ignore**. Choose, then press **Scan**. **Cancel** changes nothing. The choice
beside **All folders** sets every folder at once, or only the ones you searched
for. With several folders selected, they are scanned without asking.

Your choice is remembered; see *Choose what to find in each folder* below. You can
change it at any time, also while MediaMind is working in that folder: it is saved at
once, and what is already known there is put right as soon as that work is done.

The first scan downloads the face-recognition model (about 300 MB). Its
license is shown before the download starts.

On a computer with an Intel graphics chip, the scan runs the face model on
the graphics chip and reads several files at once, which is about four
times faster and finds exactly the same faces. Elsewhere it runs on the
processor.

While a scan runs, the task bar along the bottom of the window shows what it
is doing: finding files, reading file details, identifying files, looking for
faces, looking for duplicates, grouping faces into people, saving. It never
covers the page, so you can keep browsing. Click it to open the list of every
task. Long videos on a slow or network drive can take a while per file; the
list says so when one file is taking long. While it looks for copies in your
other folders, the list says that too, and how many videos it has compared.

A scan only reads your files. You can **stop** it from the task list; nothing on
your drive changes, and the people and duplicates you already had stay as
they were.

A later scan of the same folder, even after you rename files or folders inside
it with another program, uses what is already
known and only reads files that are new or changed. A stopped scan keeps what
it had read. A file that cannot be opened as a picture or video is tried twice,
then left alone until it changes.

Files that could not be read are listed afterwards under **Not scanned**, at
the bottom of the folder view, each with a still from it where one can be made.
Double-click a row (or **Open**) to play it. To tag several at once, tick them
(or **Select all**), choose **Tag N selected…** and pick the person.

### Choose what to find in each folder

| Choice | What MediaMind does with the folder |
|---|---|
| **Faces and duplicates** | Finds copies and recognizes people. Every folder starts like this. |
| **Duplicates only** | Finds copies, but looks for no faces. Faces it already found there leave Who's who and People. Good for receipts, wallpapers and screenshots. |
| **Ignore** | Leaves the folder alone completely: not scanned, not watched, and its faces, duplicates and questions leave every page. |

Nothing on your disk is moved, changed or deleted by any of them, and you still
see the folder when you browse. A copy of one of its pictures in another folder
keeps its faces and names there. The choice also holds for the folders inside
that folder.

You can choose in these places:

- **Before a scan**, in the window that **Scan for People** opens.
- **After a scan**, on the folder's **Who's who** page: press **Choose
  folders…** next to the folder list, choose for each folder and press **Save**.
  This is the one to use when a scan took in folders it shouldn't have.
- **When you watch a folder**, and later in **Settings → Watched folders**; there
  a folder can also be set to **Don't watch** (see *Watched folders*).
- **In the folder view**: right-click one or more folders and choose **Ignore
  in MediaMind…**.

To look for everything again, choose **Faces and duplicates** in any of these
places. A short scan follows and the faces return with the names they had; files
that did not change are not read again. If you press **Scan for People** on a
folder set to duplicates only, MediaMind asks whether to find faces too.

This can't be changed while MediaMind is still scanning around the folder. Stop
the scan, or wait for it. If you rename an ignored or duplicates-only folder,
MediaMind takes it for a new folder, so choose again.

---

## 2. Who's who: name people

Choose **Who's who** on the toolbar while you are in a scanned folder. The
page shows the faces found there.

1. Select a few clear faces of one person. Five good examples is plenty.
2. Type a name under **Name as**, or pick someone you have already named.
3. Repeat for the other people.
4. Choose **Sort people now**. MediaMind matches every photo and video in the
   folder to your examples. It sorts only when you choose this.

After MediaMind was closed, Who's who opens with the lists as you left them and
brings them up to date a moment later. Anything you answered or moved never
comes back.

You never have to wait for the page, and nothing you ask for is refused because
something else is running: a move asked for during another move or a scan gets in
line, shows in the bar at the bottom, and starts by itself. A name or an answer shows at once and is
saved behind. Moves and sorts of one folder take turns: ask for the next one
while one runs and it says **Next in line**, then runs by itself, also if you
go to another page. If one fails, the page shows why and puts things back.
Closing the window keeps them going in the tray; **Quit** from the tray (or
shutting down) stops MediaMind and drops what is still waiting.

Things to know:

- **A name carries across folders.** Name someone in one folder, and a later
  scan of another folder recognises them from the same examples.
- **The list on the left** has one row per person, plus rows for **No one
  named yet**, **Needs your check**, **Group pictures**, and **No faces
  found**. A count line at the top says how many files are sorted, how many
  have faces nobody is named on yet, and how many have no faces. Sorted only
  means someone in the file is named, not that it is in its place, so a
  second line says how many pictures and videos still lie in the folder
  itself (not in a folder inside it) and why: ready to move, a person with no
  folder yet, another face to check, a group picture waiting or left here,
  and so on. It is hidden when nothing is left loose.
- **Guests.** Someone whose own folder is outside this one, or who only turns
  up in a few pictures here, is listed under **Guests**, apart from the people
  the folder is about. Only
  people with files in the folder on screen are listed; names from other
  folders are still recognised and can be typed, but are not listed here. Use the
  **Belongs to this folder** switch to move a person either way. An inbox
  (below) has no guests.
- **A guest's files in two tabs.** **With this folder's people** holds the
  files where someone who belongs to the folder is named too: a wrong name on
  the guest there loses no picture, as the file is already someone's here.
  **Guest only** holds the files where only the guest is named: check these
  closely.
- **A guest's files move out only after you confirm them.** When a guest has
  their own folder somewhere else, their files here wait in a **To confirm**
  tab on their page. Look at each one, pick the ones that really are them (or
  none, for all of them) and press **Ready to move**. Nothing moves yet: Move
  on their bar takes the confirmed files to their folder, or **Move guests'
  files** at the top takes every guest's confirmed files at once. **Move
  everyone ready** never takes them; it only moves files into folders inside
  this one. Files you named yourself count as confirmed. An inbox needs no
  confirming: everything in it is meant to leave.
- **Two faces in one picture are two people.** If two faces in the same
  picture both look like the same person, only the closer match is sorted to
  them; the other waits in Needs your check.
- **Strangers are left out by themselves.** Someone caught in the background of
  one or two pictures asks you nothing and holds no file back. MediaMind brings
  a face without a name up only once it is in **three different pictures** (a
  video, or one picture saved several times, counts once). Removing a face takes
  it out of that count at once, and other faces like it are not brought up again.
  When a face looks like someone you named ("Is this Ana?") you are still asked
  the first time, because people you know turn up once too; a weak guess stops
  after you have removed two faces like it. Nothing is deleted: the face is still
  in **People in this picture**, where you can name it. In a picture with nobody
  named, every face still shows under No one named yet.
- **Ignore faces you don't care about.** Select strangers, people in the
  background or faces on a poster and choose **Ignore** in the bar at the
  bottom. They leave the page and are not asked about again, also after a
  rescan; the files stay as they are. (A named example is removed with
  **Remove examples** first.)
- **View full size.** Open any face to see the whole picture or video. The
  column on the right shows who the circled face is, the closest-matching
  people, and **Someone else** to search every name; it also has **Not them**
  and **Ignore this face**. When the sort suggests someone for an unnamed face
  ("Maybe …", as in a person's Check tab), **Yes, this is …** (Y) names it as
  that person in one press; the closest matches leave that person out. **Delete file** is on the picture itself, as on
  every full-size screen, and always asks first. Double-click the picture or
  video to open it in your player. Left and Right move between faces, 1 to 5
  pick a match, Y says yes to the suggested name, I ignores, Delete deletes the file, Ctrl+scroll zooms, 0 fits
  the picture again, Esc goes back.

### Needs your check

After a sort, faces MediaMind is unsure about wait here as yes-or-no
questions, grouped by person (the person with the most questions first). The
picture or video is shown full height, with the answers in a column on the
right. The answer buttons stay in the same place for every question, and
messages appear over the bottom of the page, so nothing moves under your
mouse. The list keeps its order while you work through it: answered
questions leave and new ones join at the end.

Answers stick. An answer you give while a sort is running is kept: the sort
leaves that face as you said and does not ask about it again. If an answer
can't be saved (for example the question was already settled elsewhere), a
red **Not saved** message appears at the top of the page and the list is read
again, so nothing fails silently.

A file is asked about once per person. Answering one frame of a video (Yes,
No, Ignore, or another name) settles that video for that person. A file that
already shows someone (another frame was matched to them) is not asked about
them again. The same clip saved twice under different names is one question,
and your answer counts for both copies.

In a group's folder, the people named there come first. Someone named only in
another folder is suggested only when the match is clearly better. Two or more
frames of a video that agree on a person file the video without asking.

Faces in one file also help each other. Once one face is known to be someone
(you said so, or MediaMind was sure), a turned or half-hidden face that looks
like it in the same file is filed under the same name. This happens as soon as
you answer, with no sort needed.

**Answering many at once.** When several questions are about the same person,
**Select all (n) of (name)**, above the list, shows all those faces side by
side. Look them over, click any wrong one to leave it out, then choose **Yes to
all** (or press `Y`). The ones you left out stay in the list, to be answered
one at a time. **Back to one at a time** (or `Esc`) changes nothing. You can
also pick several rows in the list with `Ctrl` or `Shift`.

Below the closest people, **People in this video** (or **picture**) shows a
round face for everyone found in the file, named or not, one per person. The
one with the ring is who the question is about. A face with no name has a red
minus on it: one click removes a face you don't need (a bad angle, a stranger)
for good. **Remove all (n) faces without a name** under the row does the same
for every unnamed face at once, and is there for a single one too. The file
itself is not touched. Click any face:

- a video jumps to the moment that face was seen and plays from there; a
  picture outlines it;
- for a face other than the ringed one, **Yes** and **No** wait and the other
  answers are about the face you clicked: pick a name under **Or is it one of
  them?** or in **It's someone else** to name it there and then (any question
  waiting about that face is answered too), or **Ignore** it;
- click the ringed face to go back to the question.

So a video with many people can be named from one card. A video is looked at
in up to ten moments spread across it, so someone who appears only between
them is not listed. The same row shows when you open a single face full size,
and in Group pictures.

### Putting a wrong name right

MediaMind names faces by itself when they match closely, and sometimes it is
wrong. Any name can be changed, whoever gave it:

- **In a row of people** (as above), click the wrong face. **Not (name)** takes
  the name off. To give the right one, use the names on that screen; in Group
  pictures, type it in the box under the row.
- **In a person's face grid**, select the wrong faces, then **Name as** for the
  right person, or **Not (name)** if you don't know who they are.
- **On the People page**, open the person. On **Faces**, press **Not them** or
  **Someone else…** under the wrong one; on **Files**, pick the wrong files and
  choose **Not them**.
- **In any folder**, right-click a picture or video and choose **People in this
  file**. This also works after files have been moved into a person's folder.

MediaMind remembers the correction: later sorts and scans do not give that face
the wrong name again. Naming it that person yourself undoes this. The
correction holds in every folder that has that file on record. Faces you named
yourself and faces MediaMind named are shown apart in a row of people, so
correcting one of MediaMind's does not touch yours. Correcting a name does not
move any file.

On the same card, **(name)'s examples** shows up to six faces you named as that
person, to compare against. For someone named in another folder (a guest
here), they come from that folder.

Every Yes is a new example, so the next sort recognises more by itself. What
stays here is what MediaMind cannot tell on its own yet: small, turned or
blurry faces.

| Key | Answer |
|---|---|
| `Y` | Yes, this is that person |
| `N` | No |
| `I` | Ignore this face in this file (someone in the background, say). The file will not be linked to that person, even after a rescan |
| `1` to `5` | It's the first to fifth person under **Or is it one of them?** |
| `S` | Skip for now |
| `A` | Select everyone asked about this person |
| `D` or `Del` | Delete the file (asks first) |
| `F` | Full screen |

**Or is it one of them?**, under the answers, shows the five people the face
looks most like after the one asked about, with a face of each, closest
first. Click one (or press its number) to say it's them. It leaves out
anyone you already said No to for this face, and anyone already named in
the same picture. Only people with a face you named in Who's who can be
compared: someone you named only in the People view appears here once you
have named one face of theirs in Who's who.

**It's someone else** opens a list of everyone you have named in any folder,
including names given in the People view. Names are grouped under the folder
each person belongs to: this folder's own people first, then the other
folders A to Z, each with its names A to Z. Type to find a name; **Enter**
picks it when only one is left. A name nobody has yet shows **Add "name" as
someone new**. A new name joins the people list at once, and is also used in
every other folder you scan later, so scanning that person's own folder
already recognises them. Every yes becomes an example, but nothing is sorted
by itself: choose **Sort people now** when you want the new examples applied.

### No faces found

GIFs are listed here and scanned like pictures and videos: a few frames of each
are checked for faces, identical copies show up in Duplicates, and a new GIF
in a watched folder is checked as it arrives. Chat apps often save a "GIF" as
a short MP4 video under a .gif name; MediaMind recognises it by what is inside
the file and handles it as a video.

Two lists, with the number of files in each:

- **Not scanned**: the scan never got through these. The line under a file's
  name says why, for example a video that never finished downloading. MediaMind
  tries them again by itself while the folder is watched with faces on, up to
  three times. A file that is incomplete or empty has to be downloaded again.
- **No face**: the scan looked at these and found nobody.

**Scan all files again** above the list looks for faces in the whole list, and
**Scan again** on the right does it for the files you picked. Pick several with
**Ctrl** or **Shift**, or with **Select all**. The page stays usable meanwhile.

You can start a scan for one file, move to another and start that one too: they
run one after another, and each file in the list says **Scanning…** or
**Waiting to scan…**. **Scan all** takes those files in as well; while it runs,
the single buttons for the files it covers are off.
Files in which a face is found leave the list and show up with the other faces.

Scanning again by hand takes a closer look than the first scan: the detector
accepts fainter faces, looks again on a finer grid for small and distant ones,
and counts faces down to 20 pixels wide. That takes about a second per picture
and a few seconds per video. If you once answered "not a face" for every face
in a file, scanning it again takes those answers back and the faces return to
Who's who for you to check. A file that still has no face after this has none
the detector can see, for example a drawing, a heavily turned head or a face
hidden behind something.

Every button on the right answers for all the files you picked:

- **Add to (name)**: shown when the file is inside someone's folder (the one
  you chose with **Choose folder…**). It then appears in that person's
  pictures. **Add all N files from (name)'s folder** does the same for every
  file of that folder still on the list. Key: **A**.
- **Move into a person's folder**: a button for each person whose folder is
  inside this folder (ORBIT shows its members). One click moves the file there
  and adds it to that person.
- **Keep it here**: it stays where it is and is not asked about again. Key: **K**.
- **Move to a folder…**, or **Delete** (asks first, Recycle Bin where the drive has one).

Nothing on disk changes when you add or keep a file. A file you move is
settled by where it lands: in someone's folder it is added to them, anywhere
else it counts as kept, so it never comes back to the list.

---

## 3. Duplicates

Choose **Duplicates** on the toolbar. No face scan is needed: on a folder
that has never been checked, the page checks it for duplicates by itself and
shows how far along it is (with **Cancel**). Scan for People also looks for
copies as its first step, and **Check again** re-runs the check.

**Every folder counts, not only this one.** Each check compares the folder's
files with every file in every folder MediaMind knows. A copy in another
folder is a set like any other, titled "Also in Kestrel", with the folder of
each copy under its name; keep either one, remove the other, or say they are
not duplicates.

**The page keeps itself up to date.** New files in a watched folder are
checked as they arrive and their copies show here by themselves. A file that
was moved or deleted leaves its set, and a set you answered does not come back.
Nothing needs **Check again** or a reload. While you look at one set, the pictures
of the next ten are fetched, so they are there when you move on.

**A copy on a drive that isn't connected** is listed too, because MediaMind
remembers every file it has read. Its card says "Its drive isn't connected",
and the picture appears by itself a few seconds after you connect the drive.
Until then nothing in that set can be removed, since the two files have to be
compared again first. A file that is there but can't be read says that instead.
A drive that is connected but busy (a vault being scanned, say) is not called
disconnected: a picture that isn't ready says "No preview right now" and is
asked for again. Before a copy goes, the one you keep is read again, and if it
can't be, nothing is removed.

If you open Duplicates in a subfolder whose pictures are newer than the last
check, or in a subfolder of a scanned folder that was never checked, the page
says so and offers a button naming the folder the check will cover. It never
starts a check of a large parent folder without asking.

There are two kinds, on two tabs:

- **Exact** copies are the same file, or the same video saved twice. A chat
  app that sends a video again writes a new date inside the file; the picture
  and sound in it are the same data, so it counts as an exact copy. Keeping
  any one loses nothing.
- **Look alike** copies show the same picture or video at a different size
  or quality: a resized photo, a video forwarded through a chat app that
  shrank it. Keep the best one. Videos count as look-alikes when they are the same length and the
  frames at their start, middle and near their end match. The first check of
  a folder with many videos takes a few minutes for this; later checks reuse
  what it learned and only look at new or changed videos. A picture with nothing
  to compare (a black frame, a blank page) is never called a look-alike of
  another; only an identical file counts as its copy.
- **Longer versions** (on the Look alike tab, titled "3 versions of one
  video") are videos of different lengths where the longer ones start with
  the whole of a shorter one: a clip and its extended version, or a 15, 30
  and 45 second cut of the same recording. The longest is kept by default,
  even when a shorter one is sharper, because only the longest has all of it.
  A version with something added before the start, or a clip cut from the
  middle, is not found. Two different videos that only begin the same way
  (the same intro) are not put together.

**Every copy is in one set,** those in other folders too, whether they are the
same, look alike or run longer. Each card names its folder and says its size
in pixels.

**Which copy is suggested to stay.** A copy that is clearly better stays,
wherever it is: the longer video, the larger picture, the one much less
compressed (more than twice the file size). When they are as good as each other
(the same length and size in pixels), the one in the person's own folder stays
and the one that just arrived is the one to remove, also when its file is
somewhat bigger: that is only another encoding. Example: a photo in
your chat downloads that Kestrel's folder already has is suggested for removal;
a one-minute video whose copy in Kestrel's folder has only the first 30 seconds
is suggested to stay.

Right before anything is removed from a set that reaches into another folder,
the files are compared once more. If one of them changed, or no longer matches
a copy you keep, the whole set stays and the page says why.

After an update, MediaMind reads a few frames of every video it has not
compared before, in the background ("Reading videos, to find their copies"),
and their copies appear as it goes.

Videos play on their cards, muted, and the copy under the pointer has sound.
GIFs animate on their cards. When a set opens, all its videos and GIFs start
from the beginning together. A set with videos has one playback bar under the
copies: play or pause them all, see how long they are, and click or drag
anywhere on the bar to send every copy to that moment, which is the quickest
way to check that two videos really are the same at the start, middle and
end. **Mute all** keeps every copy silent, even under the pointer.

When the videos in a set have different lengths, the bar runs to the end of
the longest, and a coloured strip under it shows where each one ends. Each
card shows its length with a dot in the same colour. A shorter video waits on
its last frame until the longest ends, then they all start again together.

Removing asks once. Tick "Don't ask again" and neither **Keep** nor
**Delete all** asks after that; **Ask before deleting again** under the
buttons turns the question back on.

For each set, click the copy to keep, or press its number. To keep more than
one, tick the box next to the number on each copy you want: **Keep** then
keeps every ticked copy and removes the rest, and the set is done (it does
not come back with the kept copies). The last ticked copy can't be unticked;
use **Delete all** to remove every copy. Then:

| Key | Action |
|---|---|
| `K` | Keep the chosen (or ticked) copies and remove the others |
| `D` | Delete all: remove every copy in the set, the chosen one too |
| `N` | Not duplicates. The set is not shown again unless a file changes |
| `S` | Skip |
| `F` | View the copy full screen (Left and Right show the other copies) |

Removed copies go to the Recycle Bin. On a drive that has no Recycle Bin the
page tells you the delete is permanent before you confirm. **Select all**
lets you clear many sets in one go; a card in the corner counts the
deletions as they happen.

### Studio: a collage from a set

Look-alike pictures and videos are often worth keeping together rather than
deleting. **Studio** (next to **Skip**, on any set with two or more pictures or
two or more videos, including copies in other folders) opens the set in the
Studio. A set of videos (or GIFs) makes a video collage, described below.

- **Left:** the set's pictures, none chosen yet. Tick the ones to use, or drag
  them onto the collage. Drag one up or down to
  change the order, or drag it onto the collage to add it at the end. The
  number on each picture is its place in the collage.
- **Middle:** the collage, exactly as it will be saved.
- **Right:** **Layout** (**Side by side** keeps every picture whole at one
  height; **Stacked** keeps them whole at one width; **Grid** puts them in
  equal cells), for a grid the number of **Columns** and whether each picture
  **fills the cell** (its edges are trimmed) or is shown **whole**, the
  **Border** width and its colour, and **Save collage**.

Saving writes a new picture, `collage_001.jpg` (then 002, and so on), in the
folder of the first picture. It never replaces a file, and the originals are
not touched. **Back to the set** returns to the same set in Duplicates, where
you can remove the originals if you no longer want them.

**Videos** work the same way, with the same layouts, and play together in a new
`collage_001.mp4`:

- The preview shows one moment of each video.
- The collage is as long as the longest video. A shorter one holds its last
  picture until the end.
- The sound is from the first video in your order that has any.
- It takes 2 to 9 videos. **Save collage** counts how far it is, and the task
  bar at the bottom can stop it; stopping leaves no file behind. You can leave
  the page while it works.
- A copy on a drive that isn't connected is left out.

---

## 4. The People page

**People** in the sidebar shows everyone across all scanned folders, and what
is worth doing about them.

- **Search** is at the top: a name, a tag, or the name of a folder people live
  in. Press Enter to open the first person found. Case and accents don't
  matter.
- **The row of buttons under it** shows only the people something waits for:
  **Questions waiting**, **Barely checked** (many files, but you confirmed one
  look of them or none), **Files outside their folder**, **No folder yet** and
  **Not named yet**. The line under each face says how much there is, and a
  click opens the page where you deal with it.
- **Worth a look** shows up to three people to start with, and why.
- **Groups, from your folders**: when the own folders of two or more people lie
  in one bigger folder, they are a group. Say Nettle and Jasper each have a
  folder in `Orbit`, and `Orbit` lies in `Bands`: then `Orbit` is a group
  inside the group `Bands`. You don't set anything up, and moving a person's
  folder moves them to the other group. Open a group to see one tile for each
  person whose folder is in it, followed by the named people who only appear in
  its files (marked **Seen here in N files**). **Folders without a person**, below
  them, lists the folders in there that are nobody's own, with their file count;
  one with faces to name opens Who's who. **Show all its files**, **Open the
  folder** and **Pin** are above them.
- **Everyone** is below: everybody you have named, with the number of files each
  is in. Sort them by files, name or newest with the button beside the search.
  People without a name are under **Not named yet**, where each has a box to
  type it in. Someone whose face is in one file and nowhere else is left out of
  that list; they appear by themselves once the face turns up in another file,
  and search still finds them.
- **Pin** people you look at often (move the mouse over a face), and put people
  into **Collections** for what your folders don't say.
- **Possible duplicates** flags two entries that may be one person: their faces
  look alike, or their names do ("Kestrel" and "Kestrel Vane", or two spellings of one
  name). A shared surname alone is not enough. Answer **Same person** or
  **Different people**.
- **Pick several** (the button with the ticks) lets you click several people,
  then **Show their files**: choose **Files with any of them**, or **Files with
  all of them together** (only pictures where every picked person appears).

### A person's page

Click a person. Their page has three tabs, and a column on the right with their
folder, their tags, who they belong with by your folders, who they are often
seen with, and where their files are.

**Files** shows every photo and video they are in, one folder after the other.
Their own folder comes first, then the others, each with its place on your
drive. The buttons above show only a part, for example **Can move** or **In someone
else's folder**, and right under them is what you can do with that part: **Select
all** or pick some, choose where they go (their own folder unless you say another),
and **Move**. **Needs a check** has **Look at them**, **Copies** opens Duplicates, and
**Group pictures to move** opens the Group pictures tab. You can find a file by its name, sort them, and open a
folder with the button beside its name. Click a file to pick it; **View** or a
double-click shows it large, with everyone in it on the right.

In the large view a video plays at once. **Full screen** (the button at the top
right of the picture, or F) gives the picture the whole screen, with the answers
still beside it; Esc brings the page back. **Delete file** is next to it and asks
first, unless you have ticked "don't ask again". When a face is compared with one
of the examples, **Stop using** and **Not them** sit beside that example, so a
blurry or wrong one can go while you answer. A face with no name is picked for you.
When MediaMind thinks it knows who it is, it asks first: **Is this …?** with a face
of theirs, **Yes** (Y) and **No** (N). Under it are the other people the face looks
like: click one, or press 1 to 5, to name it. After a No the same face stays picked,
so you can choose who it is.
Pictures that have been shown once appear at once; the others are made in the
background, files of named people first.

- **Choose their folder** (in the right column) sets the folder their pictures
  belong in. This alone moves nothing.
- **Move … to their folder** first shows how many files would move, where to,
  whose folder they leave, and what can't be moved and why. Nothing happens
  until you confirm. **Undo** puts them back.
- Pick files to **move** only those, to say it's **Not them**, to save them
  as a zip, or to **Delete files**.
- **Delete files** is on the bar whenever you have files or faces picked, here
  and in Who's who. It names the files and asks first. Where the drive has a
  Recycle Bin they go there; a drive without one (a vault, for example) deletes
  them for good, and the question says so. Tick **Don't ask again, even though
  it can't be undone** to delete in one press from then on; **Ask before
  deleting again**, under the large view's buttons, brings the question back.
- **Export as zip** saves what is shown (or picked) in one zip file in a folder
  you pick. It never writes over a file that is already there. Files that can't
  be read (a drive that's away) are left out, and the line says how many.

Naming the face you are asked about, or removing it with its minus, answers the
question as well as **Yes** or **No** does, and it leaves the list at once.

**Faces** shows why MediaMind thinks a face is this person:

- **Used as examples**: the faces every new face is compared with. Only faces
  you confirmed are here. Each says how many faces it brought in, and one that
  doesn't look like the others is marked. **Stop using** keeps the file theirs,
  but MediaMind no longer learns from that face: good for a blurry or
  half-covered one. **Use again** turns it back on.
- **Is this (name)?**: too close to call. A **Yes** becomes an example.
- **Filed without asking you**: MediaMind decided these. The least certain come
  first, each with how much it is alike. **Not them** takes the name off.

After every answer MediaMind looks at that person's faces again, and faces that
were filed only because of a wrong example are taken back. **Undo** in the
message at the bottom takes the last answer back, and what followed from it.
**Sort again** also compares them with every face nobody has named yet.

Someone you confirmed only once is easy to mix up with others, so MediaMind is
stricter with them: it files only very close faces and asks you about the rest.
A few clear faces from different days help the most.

**Group pictures** is for the pictures and videos that show them with somebody
else. On the left is everyone they are pictured with, one row for each set of
people, and **Everyone** for all of them. Beside it are those files, under the
folder each lies in now. To file them:

1. Click a row, for example "Ana, 15 files".
2. Choose the folder under **Move to**: a group folder, the folder of one of
   them, directly in the folder that holds all of theirs, or **Another folder…**.
   Choosing moves nothing.
3. Press **Select all**, then click the pictures that should stay out of it. Or
   click only the ones you want; Shift+click takes a whole stretch, and the
   button beside a folder's name takes that folder.
4. Press **Move**. You see what will move before it does, and can undo it.

What has moved leaves the list, so **Not there yet** always shows what is left.
Choose another folder and **Select all** takes the rest. **In …** shows what is
in the chosen folder already, and **All** shows both. Pictures that already lie
in one person's folder are listed too: they can go to any other.

Tick **Send new pictures of exactly these people there too** to have it done
without being asked from now on. **Leave them where they are**, in the same
drop-down, stops the questions about them.

#### Group folders

A group is a folder that holds several people's own folders. It can list the
folders where you keep pictures of more than one of them, such as `mixed`,
`all` or a theme. Open the group on the People page and use **Add folder…**
under **Folders for pictures of several people here**, or choose **Add a group
folder for …** in the drop-down.

For two members of one group, that group's folders are listed first, then the
folders of the group above it. For people from different groups, only the
folders of the group they share are listed. When the nearest group has just one
folder it is already picked. A picture already lying in one of these folders is
not asked about again. Adding a folder moves nothing.

The **…** menu has the rest: rename, **Same person as**, and **Remove from
People**, which only hides them. Your photos are not touched, and **Hidden** on
the People page brings them back.

### Suggestions

**Suggestions** (the button with the count on the toolbar) opens in a new tab
and shows what still waits for you in the folders you watch, each with its
subfolders. Under each folder there is one line per kind of work. Click a line
to open it; the button on it goes straight to the page for that work.

- **Ready to move**: "58 files of 21 people". Open it to see each person, how
  many files and which folder they go to. Untick anyone who should stay, then
  press **Move 58 files**. You are asked once more before anything moves, and
  **Undo** puts the files back. People whose folder is somewhere outside this
  one start unticked. **Open Who's who** does the same work picture by picture.
- **Faces to check**: how many pictures have a face to look at, and who they
  are about. Click a person to open Who's who on them.
- **Group pictures**: pictures with more than one person that wait for you to
  choose a folder.
- **Duplicates**: split into **Exact copies** and **Look alike**. Click one to
  open that list on the Duplicates page. Nothing is deleted from here.
- **In someone else's folder**: new pictures that arrived in one person's own
  folder but show only other people. Click one to open that folder. It goes once
  those pictures are moved or deleted, or once they name that person too.

The buttons at the top (**Ready to move**, **Duplicates** and so on) show one
kind of work in all folders. **Open all** opens every line at once.

- **An entry goes away by itself** once nothing of it is left: when you move,
  answer, delete or keep the files on their page, or delete or move them in
  Explorer. The page checks every folder again each time something changes,
  when you come back to it, and every 20 seconds while it is open. It counts
  every registered folder, watched or not. A folder that can't be read now
  (a locked vault) is counted at the top and shows again once it is back.
- Files where nobody is named, or with no faces at all, are not listed here;
  Who's who shows them in **No one named yet** and **No faces found**.

---

### Inboxes: folders that pictures arrive in

Some folders are where pictures **arrive**: Downloads, Telegram Desktop,
another Telegram app, WhatsApp. Nobody belongs there; the pictures are on their way
to each person's own folder. Other folders are where people's pictures **live**
(a folder per group or per person). Who's who works differently for the two.

- The first time you open Who's who on a folder, a bar at the top asks **Is this
  folder an inbox?** MediaMind's guess is the highlighted answer (it says why:
  for example, chat apps save the pictures you're sent in folders like this
  one). Answer once; change it later from the **Inbox** / **People folder**
  button at the top. Changing it never moves a file.
- In an inbox the list on the left has three parts. **Ready to move**: people with
  files that can go to their folder now, and one row for group pictures you
  already chose a folder for. **Nothing ready yet**: people who have a folder,
  but whose files here all wait for an answer. **Needs a folder**: choose one for
  them first. Under each name you see where every file of theirs stands, for
  example "9 ready to move, 1 to check, 2 with other faces, 3 group pictures".
  Each number is the number of files on that tab, and the rows under Ready to
  move add up to the number on **Move everyone ready**. Each list starts with the person who has the most files ready to move
  (the others by files here), so the biggest moves come first; the order follows
  the counts as files move. There are no Guests and no Belongs to this folder switch, and
  everyone in the inbox is sorted alike.
- A person's page shows **one tile per file** and counts files, not faces. Three
  tabs sort those files so the safe ones can be skimmed first: **Ready** (nobody
  else in the file needs you; this is what Move takes), **Check** (another face
  the sort is unsure about, shown under "Maybe …": name it, or remove it with the
  minus on the tile) and **Other faces** (another face that nobody has named and
  that keeps coming back: name it, or remove it with the minus). A tiny background
  face never holds a file back, and neither does a stranger (see below). A
  file with two named people is not here: it waits in **Groups**. When you
  answer the other face (name it, or remove it), the file goes to Ready and the
  number on **Move everyone ready** goes up with it. For someone with no folder
  yet the first tab is called **Their files**, because nothing can move until
  you choose a folder.
- Select a person and press **Move 12 to LARCH**: only that person's pictures in
  **this** folder move, into their folder. **Move everyone ready** at the top
  does it for everyone who has a folder at once. You see what goes where
  first, and confirm.
- A picture already in the person's folder as an identical copy is not moved.
  After the move **Compare copies** opens (it also stays as a button at the top):
  both files side by side, and for each pair you choose **Keep the one in the
  folder**, **Keep this one instead**, **Keep both** or **Delete both**. Only
  byte-identical files are listed, so the two never differ in quality. A better
  version of the same picture is moved as its own file and shows up in
  Duplicates.
- A move joins the queue as soon as you confirm it. You can go on to the next
  person and press Move there too.
- The names travel with the pictures: everything you answered in the inbox
  is known in the person's folder too, even when that folder isn't watched, so
  nothing is asked twice and nothing you taught is lost.
- When the move is done, the message has an **Undo** button that puts the
  files back, names included.
- A watched inbox also offers **File new pictures by themselves** in the
  Inbox button's menu: new pictures of people who have a folder are filed
  there as they arrive.

Who's who on a **watched** folder keeps itself up to date: when new files have
been checked, they and the new counts appear without pressing Refresh, and
nothing you are looking at moves. While you have faces or pictures selected, or a
menu or name box open, it waits until you are done. A page in another tab catches
up when you go back to it.

## 5. A folder for each person

In Who's who, select a person. The bar under the folder row has:

- **Choose folder…** sets the folder on disk where this person's pictures
  belong. It is the same for that name in every folder you scan. Nothing
  moves yet.
- **Create folder** (shown while the person has no folder) makes a new
  folder for them and sets it as their folder in one step. It is named after
  the person and goes into the folder you are looking at (or the subfolder
  you picked in it). You can change the name, and **Make it in** lists that
  folder's subfolders and the places other people's folders are in;
  **Browse…** picks anywhere else. The next folder you make from here starts
  at the place you used last, until you close the app. A folder of that name already there is used as it is. Nothing
  moves yet.
- **Move 12 to LARCH** moves that person's pictures and videos that are in
  the folder you are looking at (and in the subfolder you picked in it) into
  their folder. Files in other folders stay where they are: open that folder
  to move them. A file already inside someone's own folder further down stays
  there. You see the counts first and confirm.
- A person's page shows only their files still to sort here. Files already in
  someone's own folder inside this one (like BANDS\Ben) are not on it, so after
  a move the person's files leave the page. **All**, **No one named** and the
  other tabs still show the whole folder, inner folders included, and scanning
  still covers the inner folders. Pick a folder above the grid to see just
  that folder and the people in it.
- **Move everyone ready** at the top does the same for everyone who has a
  folder at once. It shows in any folder that holds ready files.
- When some of a person's files hold another face, the person's page has the
  tabs **Their files** (all of their files in this folder), **Check** and
  **Other faces**, as in an inbox. Move takes only the files with no other
  face to check.

How the move behaves:

- Each file is copied first and removed from its old place only after the
  copy is complete.
- A file that is already in the person's folder as an identical copy stays
  where it is and is not copied again.
- You can **stop** a move from the task list. The files already moved are put
  back, and folders the move created are removed again if they are empty.
- A finished move can be undone from its message (**Undo**) or from the
  People page.
- The index follows the files with their names, so the person's folder knows
  them at once (see Inboxes above).

A name that no face carries any more (its pictures were deleted, say) is
removed by itself at the next Sort, unless it has a folder, a file added to it
by hand, or an answer of yours behind it.

### Group pictures

A picture with more than one named person can only live in one place, so
MediaMind asks, also when none of them has a folder yet. Under **Group
pictures**, choose for each one: a person's folder, an existing or new
**group folder**, or **Leave it where it is**.
Tick **Do the same for every picture of exactly these people** and the
answer is remembered, including for new pictures later. The box starts
unticked for every picture: without it, only that one picture is answered.

A person's own page lists only the pictures and videos where they are the
only one named. Their group pictures are answered here instead, so a line
under the tabs says how many there are and where they stand: waiting for
your choice, answered earlier (left where they are, or put in a group
folder), moved by a choice you saved, or waiting until someone in them has
a folder. **Open Group pictures** goes to the ones waiting. **Ask me again**
brings back the ones answered earlier, and forgets a choice saved for
exactly the same people, so each comes back to Group pictures to be asked
about. Nothing moves until you answer.

If the list can't be read for a moment (a sort still writing, a slow drive),
the group pictures already on screen stay until the next refresh reads them.

**Delete** (or the Delete key) removes a picture you don't want at all. It
asks first, and the file goes to the Recycle Bin where the drive has one.
Under the choices, **Already named in this file** shows a round picture of
each person in it.

Folder dialogs open at the last folder you picked or moved files into, also
when that folder is on a mapped network drive or a vault.

---

## 6. Watched folders

A watched folder is one MediaMind keeps an eye on: new pictures and videos
that land in it, or in any of its subfolders, are checked as they arrive.
A video that is still downloading is left alone until all of it is there, even if
the download pauses. One that stays incomplete and untouched for an hour (ten
minutes for a picture) is treated as damaged and checked as it is.

Before a copy goes to the Recycle Bin, MediaMind compares parts spread over both
files. Before one is deleted for good (a drive without a Recycle Bin), it asks for
more: the pictures must also look the same, or both files are read in full.

**Moving files yourself is fine.** Move or rename files in Explorer, also while
MediaMind is closed: in a watched folder it recognises the ones it already knows
and only updates where they are, so names, answers and faces stay. Only files
that are really new are checked. In a folder you don't watch, this happens at its
next scan.

Scanning a folder does not watch it; you choose which folders to watch.

When you press **Watch**, a window first asks what to look for in the folder:

- **Faces and duplicates**: both checks below.
- **Duplicates only**: only the copy check. No faces are looked for, neither now
  nor in new files. People already known there stay.

What is already in the folder and its subfolders is then checked once (you can
follow or cancel it in the bar at the bottom). From then on every new file goes
through the same checks:

- **Copies**: compared with every picture and video you already have.
- **Faces**, unless you chose Duplicates only: sorted by the people you have named. Faces you haven't named wait
  in Who's who under No one named yet, and filing works if you turn it on.

**Choosing what to watch inside a folder.** The same window lists the folders
inside. Besides the three choices a scan has, there is **Don't watch**: new files
there are left alone, what MediaMind already knows stays, and you can still scan
the folder yourself. **Duplicates only** for one of them and **Ignore** mean the
same here as everywhere else, so faces found there before leave too. Setting
**All folders** to Duplicates only makes the whole watch duplicates only. To change the choice later, press **Choose folders…** beside
the folder in **Settings → Watched folders**.

To change later whether a whole folder is checked for faces, use **Look for
faces** for it in **Settings → Watched folders**.

Each watched folder in **Settings → Watched folders** has a **Kind of folder**:

- **Source (new pictures arrive here)**, such as Downloads or a phone import:
  new pictures are matched to the people you've named as they arrive, with no
  Scan button to press. Sure matches are ready to move on the folder's Who's who
  page; nothing moves until you press Move (unless you ticked **File new
  pictures into people's folders**).
- **Destination (people's folders)**, the folder that holds each person's own
  folder: a new picture put into one person's folder that shows only someone
  else is pointed out in Suggestions, under **In someone else's folder**.

Choosing either one turns **Look for faces** on for that folder. You can untick
it again afterwards.

Unticking **Look for faces**, or no longer watching the folder, stops looking
for faces and drops that folder's waiting "who is this?" faces. Turning faces
on later applies to pictures that arrive from then on; run Scan for People for
the ones already there. A watched folder inside another watched folder keeps
its own choice: Family can look for faces while the Photos folder around it
checks copies only.

Three ways to watch a folder:

- **After a scan.** When Scan for People finishes, a card in the corner
  asks "Watch BANDS for new pictures and videos?". Choose **Watch** or **Not
  now**. If some subfolders are already watched, it names them ("Kestrel and
  Xylo are already watched. Watch the rest of BANDS too?").
- **From the folder.** Press **Watch** (the eye) on the toolbar, next to Scan
  for People. It is lit while the folder is watched. In a subfolder of a
  watched folder it is lit too; pressing it tells you which folder covers it.
  It works the same on the folder's Who's who and Duplicates pages.
- **From Settings.** Open **Settings → Watched folders** and choose **Add
  folder…**, or press **Watch** on a suggested folder such as Downloads.

**Stop watching** (in Settings, or pressing the lit toolbar button) only stops
the watching. The folder stays scanned, with every name and answer kept. A
watched folder on a network or vault drive that is not available is watched
as soon as it appears.

Tick **File new pictures into people's folders** on a watched folder that
looks for faces to have
confident matches moved into each person's folder by themselves. Group
pictures still wait for your answer in Who's who (the Group pictures entry
on Suggestions opens it, even for a folder that was only watched, never scanned).
A copy of a picture you already have is never filed; it waits under Copies.
This is off until you turn it on for a folder.

**What a new file goes through, with no Scan or Sort to press.** Each file
that lands in a watched folder is checked within about a second:

- **Duplicates, against everything.** This comes first, before faces are looked
  for, so a copy shows without waiting for the face model to load. It is compared with every file in every
  folder MediaMind knows (exact copies by their fingerprint, look-alike pictures
  and videos by what they show), not only with the folder it landed in. A copy of a file
  in the same folder joins that folder's Duplicates page at once, next to the
  sets already there, and the duplicates entry on Suggestions counts it (5
  duplicates become 6). Copies that land together pair with each other too. A
  copy of a file in **another** folder is a set on the Duplicates page of the
  folder it landed in, and the same entry counts it.
- **Faces**, for a folder that looks for faces: a picture with only people you
  named is ready to move (Who's who, and the person's entry on Suggestions
  goes up by one), a picture with several named people is a group picture,
  a face that is likely but not sure is asked as "Is this…?", and a picture
  with no faces is counted under No faces.

While the window is open, the corner cards show one line per watched
folder for what it last picked up: "Downloads: 3 new — 1 file ready to move
for Kestrel, 1 duplicate, 1 file with no faces". **Open Suggestions** on it
shows what waits for you. Like a
notification, the line goes away by itself 5 seconds after the folder is done;
whatever still waits stays on the Suggestions page until you deal with it.

### In the background

MediaMind keeps watching when you are not looking at it:

- **It starts when Windows starts**, in the tray (the MediaMind icon by the
  clock), without opening a window.
- **Closing the window keeps it running** in the tray. To stop it completely,
  right-click the tray icon and choose **Quit**.
- **Click the tray icon** to open the Suggestions page in a window of its own,
  without the full explorer; **Open MediaMind** at its bottom opens it in the
  explorer instead. Hovering the
  icon shows how many suggestions are waiting. Right-click it for **Open
  MediaMind**, **Suggestions** and **Quit**.
- **It waits for a download to finish.** A file is checked for faces and
  duplicates only once it is whole: it has stopped changing, no program is
  still writing it, and the picture or video is complete. A paused download
  is left alone until it resumes. (A file that is still incomplete and
  untouched after an hour, or ten minutes for a picture, is read as it is.)
- **A duplicate of a file on a drive that is not connected** is flagged all the
  same, on Duplicates and Suggestions, with a note that the drive is away.
- **One notification.** Once nothing new has arrived for 30 minutes and the
  scans are done, Windows shows how many files arrived, how many faces were
  found in them and how many are duplicates. Clicking it opens Suggestions.

These are switches under **Settings → Watched folders → In the
background**. If start at sign-in was turned off in Task Manager, the page
says so, and it can only be turned back on there.

---

## Long tasks and the task bar

Scans, sorts, moves, duplicate checks and duplicate removal show their
progress in the task bar, a thin bar along the bottom of the window, below
the sidebar and the page. It never covers what you are working on.

- **Closed**, it is one line: the task running now with a small progress bar,
  and "+2 more" when there are others. When something needs you (a question
  such as "Watch this folder?", a task that failed, duplicates to review), a
  warning sign leads the line. With nothing running it says "No tasks
  running".
- **Every line says what is being done**, and in which folder: "Taking in new
  files" first reads them to look for copies, then compares them with your other
  folders, then looks for faces, each with its count. A line goes when its work
  ends. What is on your screen always goes first; these tasks wait for it.
- **Click the line** to open the list of every task above the bar. The page
  shrinks to make room instead of being covered. Every task is one row: a
  sign for running, done (a green tick) or failed (a red sign, with the
  reason in red), its name, its progress, what it is doing or what it found,
  and its buttons on the right. Click the line again to close the list. It
  opens only when you click it.
- **Every task says where it works.** The folder's path is under the task's name
  and in the one line of the closed bar; a long path is shortened in the middle,
  and hovering shows all of it. A task about one person names them, and one that
  goes through several folders shows the one it is in.
- **Finished tasks leave by themselves** 5 seconds after they end, also a
  duplicate check that found duplicates (they wait on the Suggestions page
  until you review them). A running task stays while it runs, a task that
  failed stays until you close it, and a question such as "Watch this
  folder?" stays while it waits for your answer.
- **A scan shows all its steps.** A face scan or a duplicate check has one
  bar for the whole job, with its percentage beside it, and the bar only
  moves forward. Under the task's name a line such as "Step 2 of 4: Find
  faces" says which step is running, and lists the steps from the start, so
  you can see what is still to come. Hover over that line to read all of it.

Long scans take turns. One face scan runs at a time in the whole app, and one
scan (faces or duplicates) per drive; scans of folders on different drives
run side by side. A scan that has to wait shows a clock and "Queued: starts
when the job ahead finishes", and starts by itself when its turn comes.
While it waits you can still sort, move and remove copies in that folder.
Short tasks such as Sort and moves never wait behind a scan. Cancelling a
queued scan removes it without running it. Scans also read fewer files at
once from a network drive or an encrypted vault, so pictures keep loading
while they run, and the engine runs at a lower CPU priority than the window.

Tasks that can be stopped safely have a **Cancel** button in the list, and it
tells you what stopping will and will not change before you confirm. The
first duplicate check of a folder also shows its progress in the middle of
the empty Duplicates page.

Videos play only while you can see them. One in another tab, scrolled out of
view, or in a minimised window pauses, and carries on when it is back.

---

## The command line

MediaMind also works from a terminal, so you or an AI agent can run it on a
folder without opening the app. It is installed with the engine as the
`mediamind` command (in the development setup it lives in the engine's
Python environment, for example `C:\Users\<you>\faces-env\Scripts\mediamind.exe`).
The command line and the app share one engine and one store: what you start
in the terminal shows up in the app.

**Finding duplicates.** `mediamind dupes scan "D:\Photos"` adds the folder to
MediaMind (as the app's **Check** button does), reads it and its subfolders,
and changes nothing. It prints how many exact copies it found, how much space
they take, and how many groups only look alike. Then open the folder in the
app and choose **Duplicates**: the groups are there to look at, pick keepers
and delete, exactly as if the app had run the check. If the app was already
showing that page, open it again to load the new results.

**Removing exact copies from the terminal** (optional; the app's Duplicates
page does the same with pictures in front of you):

1. `mediamind dupes apply "D:\Photos"` shows what would move and changes
   nothing. Add `--yes` to do it.
2. Only byte-identical copies move. For each set of identical files the best
   one stays: one you marked **Keep** in the app, otherwise the largest
   picture, then the one in a named folder rather than "New folder" or
   "Unknown", then the oldest. Pictures and videos that merely look alike
   are never moved.
3. The copies move into `.mediamind\duplicates\<date and time>\` inside the
   folder, keeping their folder layout. On the same drive this is instant and
   has no size limit, and later scans skip that folder. Look through it, then
   delete it yourself to free the space. The app stops listing moved copies.
4. A file, or the copy being kept, that changed after the scan is skipped and
   listed in the manifest. Scan again to include it.

**Correcting a name from the terminal:**
`mediamind faces in-file "D:\Photos" "Tripeach.mp4"` lists the faces in a
file with their numbers. `mediamind faces rename "D:\Photos" "Alex" 41` says
face 41 is Alex; `mediamind faces not-them "D:\Photos" 41` only takes the
wrong name off; for a face listed as "no name, maybe Alex" it says it is not Alex.

**Deleting a whole set from the terminal**, like **Delete all** in the app:
`mediamind dupes groups "D:\Photos"` lists the sets of the last scan with
their numbers (`--json` adds every file), and
`mediamind dupes delete "D:\Photos" --group 12` shows what would move;
add `--yes` to move every copy of set 12, the suggested keeper too, into the
same quarantine folder. Repeat `--group` for more sets.

To put everything back, run the `undo` line that `apply` or `delete` prints, for example
`mediamind dupes undo "D:\Photos\.mediamind\duplicates\20261129-185328\manifest.csv" --yes`,
then scan again so the app lists them.

**Driving the app from the terminal** (for AI agents and scripts): while MediaMind is
open, `mediamind app` works it without touching your screen. The window is never
brought to the front or focused, so you can keep working in other windows.
`mediamind app tabs` lists the open tabs, `mediamind app open "D:\Photos" --page duplicates`
opens a folder's Duplicates page in a new tab, `mediamind app find Keep` lists the
controls and text on the page, `mediamind app invoke StudioButton` presses one,
`mediamind app set BorderSlider 3` moves a slider, and `mediamind app shot page.png`
saves a picture of the window as the app draws it, even behind other windows (not
while it is minimised). Only programs running as you can use it.

**Scan for People from the terminal.** `mediamind faces scan "D:\Inbox"`
runs the same scan as the toolbar button and sorts the faces against everyone
you have named; open the folder's Who's who to see the result. Add `--watch`
to watch the folder afterwards, faces included.

**Scan files with no face again from the terminal.** `mediamind faces rescan
"D:\Inbox"` looks again at the files the scan never got through. Add `--all` for
those in which it found no face too, and `--dry-run` to see the list only.

**Empty an inbox from the terminal.** `mediamind folder role "D:\Inbox"` says
whether a folder is an inbox or a people folder (and why); add `inbox`,
`people` or `auto` to set it. `mediamind faces move-out "D:\Inbox"` shows what
would move into people's folders (a dry run); add `--person "Larch"` for one
person and `--yes` to move. Undo it from the app.

**Copies that arrived in watched folders, from the terminal.** `mediamind inbox list`
lists the copies that arrived (each with its number), filed batches and new
faces waiting. `mediamind inbox copy 12 remove` shows what removing copy 12
would do (a dry run); `remove` takes the new copy, `remove-other` the one that
was already there, `keep` keeps both. Add `--yes` to do it; removals go to the
Recycle Bin and are refused if either file changed since the check.

**Who else a face could be, from the terminal.** `mediamind faces names
"D:\Inbox"` lists everyone named in any folder, by the folder they belong to:
the names It's someone else offers. `mediamind faces closest "D:\Inbox" 123`
lists the five people face 123 looks most like after the one its question
asks about (`--limit` for more). `mediamind faces in-file "D:\Inbox" 123`
lists everyone in the file that face 123 is in, and how far into a video each
one is.

**A collage from the terminal**, like the Studio:
`mediamind studio collage a.jpg b.jpg c.jpg` saves the pictures side by side as
the next free `collage_NNN.jpg` next to the first one. `--layout column` stacks
them, `--layout grid` (with `--columns 3`, and `--whole` to show whole pictures
instead of filling each cell) makes a grid, `--border 2` adds a 2% border and
`--background "#000000"` makes it black.

Add `--json` to any command to get its summary as one line of JSON. The
command exits with 0 when everything worked, 1 when some files failed (the
manifest says which), and 2 when the input was wrong. Everything it does is
written to `cli.log` in MediaMind's logs folder (see below).

`mediamind index migrate` is a preview of a coming change: one index for all your
folders instead of one each. On its own it only reports what combining them would
do, as counts, and writes nothing. `--apply` writes the combined file
(`index.sqlite3`, beside the others). Your current indexes are only read, and the
app does not use the new file yet.

**People from the terminal.** `mediamind people list` lists everyone.
`mediamind people show "Larch"` shows her files folder by folder and why each
lies there, and `mediamind people faces "Larch"` the faces MediaMind knows her
by and what it filed because of them, with a number for each.
`mediamind people answer "Larch" --faces 412 --say no` says face 412 isn't her
(`yes`, `someone --who "Nettle"`, `leave_out` and `learn` work the same way).
`mediamind people home "Larch" --to "D:\People\Larch"` sets her folder, and
`mediamind people move "Larch"` shows what would move there; add `--yes` to
move it.

**Choose folders from the terminal.** `mediamind folder choices "D:\People"` lists
the folders inside and which are ignored, kept for duplicates only, or left out of
the watch. `--ignore Receipts Wallpapers` ignores those two, `--duplicates-only
Receipts` finds copies there but no faces, `--restore Receipts` looks for faces and
duplicates again (scan the folder afterwards), and `--unwatch` and `--watch` leave
folders out of the watch or put them back.

`mediamind folder tidy` removes the `.mediamind` folders that older versions left
inside your folders. Nothing MediaMind uses lives there any more. Old move records
are copied into MediaMind's own data first, so Undo still finds them, and the old
thumbnail cache is deleted (it is rebuilt when needed). A folder holding anything
else is left alone and listed. Without `--apply` it only reports; folders on a drive
that is not connected are skipped, so run it again once the drive is back.

Links of the `files-dev:` kind that did not come from the app itself cannot open
network folders, shell locations or MediaMind pages.

---

## Keyboard shortcuts

Everyday File Explorer shortcuts work as you expect (tabs, copy and paste,
rename, delete, refresh). The MediaMind ones:

| Shortcut | Where | Action |
|---|---|---|
| `Ctrl+M` | Any folder | Show all files / photos and videos only |
| `1`–`9` | Who's who viewer | Name the face as that person |
| `Y` | Who's who viewer | Yes, the face is the suggested person |
| `Left` / `Right` | Viewers | Previous / next |
| `Y` `N` `I` `S` `D` | Needs your check | Yes, No, Ignore, Skip, Delete file |
| `K` `N` `S` | Duplicates | Keep and remove others, Not duplicates, Skip |
| `F` | Any picture or video viewer | Full screen |
| `0` | Any viewer | Fit the picture again |
| `Esc` | Any viewer | Leave full screen, then go back |

---

## File safety

1. **Nothing is deleted without you confirming it.** Deletes go to the
   Recycle Bin wherever the drive has one. Where it has none, nothing is deleted
   unless the screen asked you to delete permanently. A file that changed after
   you reviewed it is kept. A deleted file leaves the screen at once and the delete
   itself runs behind it, so you can go straight on. If it could not be deleted
   (another program has it open, the drive went away), it comes back to its place
   and a message says why. Holding the Delete key deletes one file, not several.
2. **Moves copy first.** A file is removed from its old place only after the
   copy is complete, so a crash or a pulled cable mid-move loses nothing. A file
   that arrives in a folder while it is being moved stays where it landed. A folder
   that contains a folder shortcut (junction) is not moved to another drive, and
   scans do not look inside such shortcuts.
3. **You review before anything is final.** Uncertain matches are questions,
   not decisions, and a move shows you what it will do first.
4. **Every move is recorded** as it happens, which is what lets it be undone.
   Undo gives a file back its old name. If one file of a move has since gone
   missing, Undo says so and still restores the rest and the moves before it.
5. **Your folders are the truth.** MediaMind's own records can always be
   rebuilt by scanning again.
6. **Your folders stay yours while MediaMind works.** Making new folders is
   never blocked by MediaMind. A file MediaMind is reading (to fingerprint it
   or check that a download finished) can still be renamed, moved or deleted
   in Explorer. Windows itself never lets a folder be renamed or moved while a
   file in it is open, so a folder whose video is playing on screen or being
   read for faces at that moment waits until that ends. If Explorer says a
   folder is open in another program, Resource Monitor (Start, type `resmon`,
   CPU tab, Associated Handles, search for the folder's name) shows which
   program has it.

---

## One index for all folders

MediaMind has kept a separate index for each folder. You can combine them into one, so a person is the
same person everywhere. Your pictures and videos are not touched.

1. Close MediaMind (stable) and any `mediamind` command.
2. Open **Settings > Advanced > One index for all folders** (MediaMind also offers it once, on the first
   start where it can be done).
3. Read what would be carried over. Nothing has changed yet.
4. Click **Switch to one index**, then close MediaMind and open it again.

What it could not decide for you is asked on the same screen afterwards: **Open**, then **Answer them**.
The questions are listed on the left; click any of them, or use **Previous** and **Next**. The picture or
video is in the middle. On the right are the question, the face it is about, and each person's own faces
with the button that picks them. An answered question leaves the list. So does one you have settled another
way: you named the face or said who it is not, you emptied one of two groups with the same name, or you
deleted the file. A drive that is only disconnected closes nothing.

If two names are one person spelled two ways, use **Same person, keep …** with the name you want to stay.
**Rename…** shows the people in the file on screen: pick a face to name it, or to say it is **not**
them. **Ignore face** drops it from the person, and **Delete file…** removes the file after asking.

The old indexes are copied aside and kept, read-only. `mediamind index rollback` goes back to them;
answers given since the switch are written to a readable file first. `mediamind index export out.json`
writes your names, "not them" answers and tags to a file at any time after the switch.

The switch needs SQLite 3.51.3 or newer (or 3.50.7, 3.44.6) in the engine's Python.

## Folders MediaMind will not add

A temporary folder, or a folder inside a code project (one with a `.git` folder above it), is not added
to your library: what is in there is usually test material, and its faces would mix with your people. You
see a message saying why. Folders already added are not affected.

## Where MediaMind keeps its own data

| Place | What is there |
|---|---|
| `%APPDATA%\MediaMind\` | The list of scanned folders, each folder's index of files, faces and names, settings, the record of people across folders, and the history of moves |
| `.mediamind\` inside a folder | Nothing new is written there, except the duplicate copies the `mediamind dupes` command sets aside. Records left by earlier versions stay and still work |
| `%APPDATA%\MediaMind\logs\engine.log` | What the engine did, with any error in full |
| `~\.insightface\` | The downloaded face-recognition model |

---

## If something looks wrong

| What you see | What to do |
|---|---|
| A page says the MediaMind engine isn't running | Close the app fully and open it again. If it repeats, look at the end of `engine.log` |
| A scan seems stuck on one file | Open the task list from the bar at the bottom: it names the file and how long it has been on it. Long videos on a network or encrypted drive are slow. If it is truly stuck, stop the scan and start it again |
| Who's who says the folder hasn't been scanned | Run Scan for People on that folder first, then open Who's who again |
| Faces couldn't be loaded | The folder's drive is probably not connected or not unlocked. Connect it and open the page again |
| A video shows one still frame instead of playing | Windows cannot play that video's format inside the app. **Open file** plays it in your video player |
| A folder looks empty | It may hold no photos or videos. Press `Ctrl+M` to show all files |
| An opened tab says the drive is unplugged | Reconnect the drive and press Refresh |

To read the last 50 lines of the engine log, in PowerShell:

```powershell
Get-Content "$env:APPDATA\MediaMind\logs\engine.log" -Tail 50
```

---

## Known limits

- The app installs as **Files - Dev** with a test certificate. A signed
  build under the MediaMind name is not ready yet.
- Moving a person's files, group pictures, and automatic filing from watched
  folders are the newest features and have had the least real-world use.
  Try them on a small folder first.
- Undoing a people-move puts the files back, but those files need a rescan
  before their faces show again.
- An ignored or duplicates-only folder that is renamed outside MediaMind counts as a new folder.
- A picture moved into a different scanned folder is recognised there after
  that folder's next scan.
- Windows only for now.

## Files still downloading

A file that is still downloading or being copied is left alone: no scan reads it, and it is not listed in Who's who or Duplicates. The bar at the bottom of the window says how many there are, and each one carries a download mark in its folder. In a watched folder it is checked by itself once it is complete; in any other folder, scan again then. The line and the mark go as soon as the file is complete, or two minutes after a download stopped moving; they come back if it goes on. A download that stopped over an hour ago is listed under No faces found, Not scanned, with the reason.

## Copies met during a move

If a person's folder already has an exact copy of a file, the file stays where it is and waits on the Duplicates page, where you choose which copy to keep. If you choose to keep both, the next Move takes it.
