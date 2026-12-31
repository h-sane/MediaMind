# Contributing to MediaMind

Thanks for your interest in contributing! MediaMind is an early-stage
open-source project (v0.1) — help of all kinds is welcome, from bug reports
to code.

## Not a coder? You can still help

- **Report a bug or suggest a feature** by opening a
  [GitHub Issue](../../issues/new/choose) — pick the template that fits.
  You don't need to know why something broke, just what you did and what
  happened.
- Screenshots and steps to reproduce are the most useful thing you can
  include.

## Ways to contribute code

1. Check open [Issues](../../issues) — anything unassigned is fair game.
   For larger changes, open an issue first to discuss the approach before
   writing code.
2. Fork the repo and create a branch off `main`.
3. Follow the safety, engineering and code-style rules below.
4. Make sure the checks in `.github/workflows/ci.yml` pass locally before
   opening a PR:
   ```bash
   cd backend && python -m pytest -m "not integration"
   python scripts/check.py   # only the tests your change can break
   ```
5. Open a pull request against `main` with a clear description of what
   changed and why.

## Project status

MediaMind is at v0.1. Duplicate Detection is the most tested feature;
Facial Recognition is functional but marked **Beta** in the UI — expect
rougher edges there. See [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) for the
current feature list and [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md)
for architecture.

## Safety rules (non-negotiable)

These override performance, convenience, and elegance. They exist because users
point MediaMind at irreplaceable personal media.

1. **Never break user media.** No operation may corrupt, truncate, or lose a
   user file — even on crash, power loss, or mid-run failure.
2. **Never delete user files without explicit confirmation.** No automatic
   deletion, ever. Deletion requires a clear, informed user action.
3. **Safety before performance.** A slower safe path beats a faster risky one.
4. **The filesystem is the source of truth.** Databases and caches are indexes
   that can always be rebuilt by rescanning; they never hold data the user
   can't see on disk.
5. **Preserve the V0 safety invariants** in every reimplementation:
   - Moves are **copy-then-delete** (a mid-run failure never loses data).
   - **Everything routes somewhere** — no file is ever silently skipped;
     undecodable or ambiguous files go to a visible holding area.
   - Every file operation is recorded in a **manifest / audit trail**.
   - A **dry-run / preview** mode exists for every destructive-adjacent
     operation and changes nothing.
   - Operations end with a **verifiable count check** (inputs vs. handled).
6. **Review before commit.** Automatic decisions (face matches, dedupe picks)
   go through a user review stage before anything is finalized. Nothing is
   permanently moved without confirmation.
7. **Undo-friendly.** Prefer reversible operations; keep enough information to
   undo the last organization action.

## Engineering rules

- **Keep architecture modular.** Small, single-purpose modules with clear
  interfaces. Avoid large files — split before a file grows unwieldy
  (guideline: ~300–400 lines is a smell, not a hard limit).
- **Keep commits focused.** One logical change per commit, with a message that
  explains why.
- **Avoid unnecessary dependencies.** Every new dependency must justify itself;
  prefer the standard library and already-present packages.
- **Write clean documentation.** User docs and developer docs are part of the
  feature, not an afterthought: when a change alters what the user sees or
  how the app is built, update `docs/USER_GUIDE.md`, `README.md` and the
  feature's file in `docs/notes/` in the same change.
- **Keep public APIs stable.** Backend HTTP API, plugin interfaces, and CLI
  flags are contracts. Preserve backward compatibility whenever practical;
  when a break is unavoidable, document the migration.
- **Always explain architectural decisions.** Significant decisions get a short
  rationale in the relevant doc (or the handoff) — what was chosen, what was
  rejected, and why.
- **Prefer readability over cleverness.** Code is read far more than written.
- **Avoid premature optimization.** Optimize when a measurement says so.
- **Cross-platform:** support **Windows first, Linux second, macOS third.**
  Use `pathlib` / path-safe APIs, never hardcode separators, and stay
  unicode-path-safe (the V0 loaders show the pattern).

## Development conventions

- **Python:** 3.10+, PEP 8, type hints on public functions, `pathlib.Path` for
  all paths. Per-file try/except in pipelines — one bad file must never crash a
  run (V0 pattern).
- **C#/XAML:** follow `winui-frontend/Files/AGENTS.md` and its `.editorconfig`;
  keep changed files in CRLF; keep C# plain (exotic pattern syntax has crashed
  the XAML compiler on clean builds).
- **Tests:** backend logic gets pytest coverage; face detection stays behind an
  injectable interface so tests never need the 300 MB model (see
  `prototype/HANDOFF.md` §6). Safety invariants (routing, count checks, dry-run,
  copy-then-delete) are the highest-priority test targets.
- **Docs:** product docs in `docs/`, session continuity notes in
  `.claude/handoffs/` (gitignored; the early ones are in its `history/` folder),
  user-facing usage in `README.md` files.
- **Dependency note:** insightface 1.0.1 + onnxruntime 1.27 work with
  NumPy 2.x (verified in the dev venv). The V0 handoff's `numpy<2` pin applied
  to older insightface releases only.

## Code of conduct

Be respectful and constructive. Disagreements about code are fine;
personal attacks aren't.
