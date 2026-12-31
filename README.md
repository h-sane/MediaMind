# MediaMind

**An open-source, AI-powered, filesystem-first media manager.**

MediaMind works directly on real folders you choose — no import step, no
proprietary library, no cloud. It finds duplicate photos and videos, recognizes
the people in your media (with a face-recognition model *you* pick and
download), and helps you organize everything safely: every automatic decision
waits for your review, every file operation is audited, and nothing is ever
deleted without your explicit confirmation.

> **Status: v0.4 — early release, Windows.** The app is a media-first file
> explorer (a fork of the open-source Files app, WinUI 3) with the Python
> engine bundled inside it: Scan for People, Who's who, Duplicates, a folder
> per person, watched folders, and a Studio that makes collages from a set of
> look-alike pictures. See the
> [User Guide](docs/USER_GUIDE.md). The validated Version 0 prototype lives
> in [`prototype/`](prototype/) and is still usable as a CLI. Contributions
> welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md).

## Why MediaMind?

- **Not another photo gallery.** The filesystem is the source of truth.
  MediaMind organizes *your* folders; it doesn't trap media in a library.
- **Local & private.** Everything runs on your machine. No account, no
  telemetry, no network — except the model download you ask for.
- **Safe by design.** Copy-then-delete moves, full audit manifest, dry-run
  previews, review-before-commit, undo. Inherited from a prototype built
  around the rule *"never lose a file."*
- **Open models.** Face recognition providers are downloadable plugins with
  their licenses shown up front. Choose the model that fits your library.

## Version 1 features

1. **Duplicate detection** — exact copies, plus look-alike photos and videos
   (resized, re-encoded, lower quality), resolved in a few clicks.
2. **Face recognition (Beta)** — zero-training person clustering across
   photos, GIFs, *and videos*, with configurable model providers.
3. **Review before saving** — media with several people gets one final home
   you choose; no duplicate copies.
4. **Person naming** — `Person_001` → `John`, persisted as a known identity.
5. **Known-people matching** — new media lands in *"John (Pending)"* until you
   confirm it.
6. **Review everywhere** — nothing moves permanently without confirmation.

## Documentation

| Doc | Purpose |
|---|---|
| [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) | How to install and use the app |
| [`docs/PRD.md`](docs/PRD.md) | Product requirements (Version 1) |
| [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md) | Architecture, stack, milestones |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Safety, engineering and code-style rules |
| [`prototype/HANDOFF.md`](prototype/HANDOFF.md) | Version 0 prototype context |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | How to report bugs, suggest features, or submit code |

## Repository layout

```
winui-frontend/Files/  The app: WinUI 3 frontend, built on the open-source
                       Files app, with the engine bundled inside
backend/               Python engine (FastAPI) — scanning, dedupe, faces,
                       safe organizing
prototype/             Version 0 CLI scripts (validated reference implementation)
docs/                  Product & engineering documentation
```

## Tech stack

WinUI 3 + C#/.NET (UI) · Python + FastAPI (engine) ·
ONNX Runtime + InsightFace (faces) · scikit-learn DBSCAN (clustering) ·
OpenCV + Pillow/pillow-heif (decoding, incl. HEIC/AVIF) · SQLite (index).

## Development setup

**Prerequisites:** Windows 10/11, Python 3.11+, the .NET SDK with the Windows
App SDK build tools.

```bash
# Engine (Python)
python -m venv .venv
.venv\Scripts\activate
pip install -e "backend[dev]"
```

**Build and launch the app** (PowerShell, from `winui-frontend/Files/`):

```powershell
dotnet msbuild src/Files.App/Files.App.csproj -p:Configuration=Debug -p:Platform=x64 -v:m
Start-Process "shell:AppsFolder\FilesDev_ykqwq8d6ps0ag!App"
```

Close the running app before building. The development build starts the
engine straight from `backend/src`. With the user environment variable
`MEDIAMIND_DEV_RELOAD=1` the engine exits whenever its code changes and the
app starts it again on the new code within seconds, so engine changes need
no rebuild or relaunch. Screen (C#/XAML) changes need a build; after the
first full build, building only the app project is quicker:
`dotnet msbuild src/Files.App/Files.App.csproj -p:Configuration=Debug -p:Platform=x64 -p:BuildProjectReferences=false`.

**Stable and dev side by side:** `scripts\promote-stable.ps1` copies the
current dev build and a snapshot of the engine code into a second app,
**MediaMind (stable)**, which keeps working unchanged while the dev app
("Files - Dev") is rebuilt. Both share the same MediaMind data, so open only
one at a time. `scripts\app-shot.ps1` screenshots the app without bringing
it to the front, and only while a `test\` folder's tab is selected.

**Run backend tests:**

```bash
cd backend
python -m pytest -m "not integration and not real_media"   # model-free, fast
```

**Command line (for people and AI agents):** installing the engine also
installs a `mediamind` command. It runs the same engine and store as the app,
so a scan started here is reviewed in the app's Duplicates page. Every step
prints a short summary (`--json` for one JSON object), logs to `cli.log`, and
nothing moves without `--yes`.

```bash
mediamind dupes scan  "D:\Photos"          # find duplicates; review them in the app
mediamind dupes apply "D:\Photos"          # dry run: exact copies that would move
mediamind dupes apply "D:\Photos" --yes    # move exact copies to quarantine
mediamind dupes undo  "<manifest.csv from apply>" --yes
mediamind studio collage a.jpg b.jpg --border 2   # new collage_001.jpg next to a.jpg
mediamind faces scan  "D:\Inbox" --watch  # Scan for People, then watch the folder
mediamind faces rescan "D:\Inbox"            # look again at files the scan never got through (--all: no-face files too)
mediamind faces move-out "D:\Inbox" --person "Larch"   # dry run: her pictures into her folder
mediamind faces names "D:\Inbox"             # everyone named anywhere, by their folder
mediamind faces closest "D:\Inbox" 123       # who else face 123 looks like
mediamind people show "Larch"              # her files folder by folder, and why each lies there
mediamind people faces "Larch"             # the faces MediaMind knows her by, and what it filed from them
mediamind people move "Larch"              # dry run: her files into her folder (--yes moves them)
mediamind folder role "D:\Inbox" inbox      # say a folder is an inbox (pictures arrive, then move out)
mediamind folder choices "D:\People" --ignore Receipts   # leave a folder inside it out (--duplicates-only: copies but no faces; --restore: everything again)
mediamind inbox list                       # copies, filed batches and new faces that arrived in watched folders
mediamind inbox copy 12 remove-other --yes # keep the new copy, Recycle Bin the one already there
mediamind app open "D:\Photos" --page duplicates  # drive the open app without taking the screen
mediamind app shot page.png                        # picture of the window, drawn by the app
```

Only byte-identical copies are moved, into `.mediamind\duplicates\<date>\`
inside the folder. Delete that folder yourself once you are happy.
See the [User Guide](docs/USER_GUIDE.md#the-command-line).

## Releases

Releases are a sideload package (`MediaMind-<version>-WinUI-x64.zip`) on
GitHub Releases, signed with a test certificate. The install steps are in
the [User Guide](docs/USER_GUIDE.md).

## Credits

The desktop app in `winui-frontend/Files/` is built on
[Files](https://github.com/files-community/Files) (MIT; see `LICENSE-MIT`
and `LICENSE-MPL` in that folder). MediaMind's own code there lives mostly
under `Services/MediaMind/`, `Views/People/` and `Utils/MediaMind/`.

An earlier Electron + React frontend was retired in favour of this app; it
remains in the git history up to v0.3.7.

**Model license note:** Face recognition models are downloaded on first use,
with their license shown in-app before download. InsightFace `buffalo_l` is
non-commercial / research-only. OpenCV YuNet+SFace is Apache-2.0 (permissive).

## License

Code: [Apache-2.0](LICENSE). Downloadable face-recognition models carry their
own licenses (shown in-app before download) — e.g., InsightFace's `buffalo_l`
model pack is licensed for non-commercial research use.
