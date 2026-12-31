"""Runs the backend tests a change can affect, or all of them, on several processes.

    python backend/scripts/check.py          the affected tests
    python backend/scripts/check.py --all    every test (before promoting a build)
    python backend/scripts/check.py --why    what would run and why, without running it

A test is skipped only when it passed before and everything it used then is unchanged: the
functions it ran (in every thread), the names those refer to, the files it opened and the folders
it listed inside the repository. The map of this is kept in .pytest_cache and compared by content,
so it stays right across branches and worktrees. Whatever the map cannot answer runs every test,
and that rebuilds the map: no map, a broken map, an engine that does not load, other packages, code that runs at import, a week
since the last full run. If this script itself fails, plain pytest runs everything. Tests that
start Python run after any change to the engine.

Not seen: a result kept in memory by an earlier test, and a new route that shadows an old one.
The scheduled full run is for those: a failure the map would have skipped is reported, and that test
always runs until the next full run passes.
"""
from __future__ import annotations

import _lsprof
import ast
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
SRC, TESTS = BACKEND / "src", BACKEND / "tests"
MAP = BACKEND / ".pytest_cache" / "check-map.json"
MARKS = "not integration and not real_media"
PROCESSES = 4  # six were no faster on eight cores
FULL_EVERY_S = 7 * 24 * 3600
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def digest(value: str | bytes) -> str:
    return hashlib.sha1(value if isinstance(value, bytes) else value.encode()).hexdigest()[:12]


def rel(path: str | Path) -> str:
    return os.path.relpath(path, REPO).replace("\\", "/")


# --- what the code looks like now -----------------------------------------------------------

def ids(node: ast.AST, strings: bool = False) -> set[str]:
    """The names a piece of code uses; ".name" when it is reached through something else."""
    found = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            found.add(n.id)
        elif isinstance(n, ast.Attribute):
            found.add("." + n.attr)
        elif isinstance(n, ast.alias):
            found.add("." + n.name.split(".")[-1])
        elif strings and isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) < 200:
            found.update("." + p for p in n.value.split(".") if p.isidentifier())
    return found


class Module:
    def __init__(self, text: str, strings: bool = False):
        self.strings = strings  # test helpers name engine values in strings, for monkeypatch
        self.functions: dict[str, tuple[str, set[str]]] = {}
        self.names: dict[str, list[tuple[bool, str, set[str]]]] = defaultdict(list)
        self.loose: list[str] = []
        self._body(ast.parse(text).body, "", None)

    def _body(self, body, prefix: str, owner: str | None) -> None:
        for n in body:
            if isinstance(n, FUNCTION):
                text, refers = self.functions.get(prefix + n.name, ("", set()))  # a property has two
                self.functions[prefix + n.name] = (text + ast.dump(n), refers | ids(n, self.strings))
                cached = any("cache" in i for d in n.decorator_list for i in ids(d))
                self._bind({owner or n.name}, f"def {n.name}" + (ast.dump(n) if cached else ""),
                           ids(n) if cached else set())
            elif isinstance(n, ast.ClassDef):
                head = [*n.bases, *n.decorator_list, *n.keywords]
                self._bind({owner, n.name} - {None}, "class " + "".join(map(ast.dump, head)),
                           set().union(*map(ids, head)) if head else set())
                self._body(n.body, f"{prefix}{n.name}.", n.name)
            elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                bound = {x.id for t in targets for x in ast.walk(t) if isinstance(x, ast.Name)}
                self._bind(bound | ({owner} - {None}), ast.dump(n), ids(n))
                if not bound:
                    self.loose.append(ast.dump(n))
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    if a.name == "*":
                        self.loose.append(ast.dump(n))
                    self._bind({(a.asname or a.name).split(".")[0]},
                               f"import {getattr(n, 'module', '')} {a.name}", ids(a))
            elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) or isinstance(n, ast.Pass):
                pass
            elif isinstance(n, (ast.If, ast.Try)):
                self.loose.append(ast.dump(n.test) if isinstance(n, ast.If) else "try")
                for part in ("body", "orelse", "finalbody"):
                    self._body(getattr(n, part, []), prefix, owner)
                for h in getattr(n, "handlers", []):
                    self._body(h.body, prefix, owner)
            else:
                self.loose.append(ast.dump(n))

    def _bind(self, names: set[str], what: str, refers: set[str]) -> None:
        for name in names:  # an import or a plain function means something only in its own module
            self.names[name].append((what.startswith("import ") or what == f"def {name}",
                                      what if what == f"def {name}" else digest(what), refers))


class Code:
    """Hashes of the present state, by the keys a test's record uses."""

    def __init__(self) -> None:
        self.texts = {rel(p): p.read_bytes() for p in [*SRC.rglob("*.py"), *TESTS.glob("*.py")]}
        self.modules = {p: Module(t.decode("utf-8-sig"), p.startswith("backend/tests/"))
                        for p, t in self.texts.items() if not is_test(p)}
        self.where: dict[str, list[str]] = defaultdict(list)
        self.files: dict[str, list[str]] = defaultdict(list)
        for path, module in self.modules.items():
            self.files[Path(path).stem].append(path)
            for name in module.names:
                self.where[name].append(path)
        self._kept: dict[str, str | None] = {}

    def _names(self, path: str, start: set[str]) -> str:
        """Every module-level name reached from `start`: a module's own first, else every value or
        class of that name. Of a plain function elsewhere only its presence counts: what it does is
        recorded when it runs, but its removal breaks whoever imports or patches it."""
        seen, todo, parts = set(), [(path, n) for n in start], []
        while todo:
            at, name = todo.pop()
            own = at in self.modules and name in self.modules[at].names
            name = name.lstrip(".")
            if not own:
                parts += [f"file {p}" for p in self.files.get(name, ())]
            for home in [at] if own else self.where.get(name, ()):
                if (home, name, own) in seen:
                    continue
                seen.add((home, name, own))
                for private, what, refers in self.modules[home].names[name]:
                    if own or not private:
                        parts.append(f"{home} {name} {what}")
                        todo += [(home, r) for r in refers]
                    elif f"def {name}" == what:
                        parts.append(f"{home} {name}")
        return digest("\n".join(sorted(parts)))

    def now(self, key: str) -> str | None:
        if key not in self._kept:
            self._kept[key] = self._now(key)
        return self._kept[key]

    def _now(self, key: str) -> str | None:
        kind, _, what = key.partition(":")
        if kind == "f":
            path, _, name = what.partition("::")
            if path not in self.modules:
                return None
            f = self.modules[path].functions.get(name)
            return digest(f[0] + self._names(path, f[1])) if f else digest(self.texts[path])
        if kind == "s":
            return digest("".join(f"{p} {digest(t)}" for p, t in sorted(self.texts.items()) if not is_test(p)))
        if kind == "t":
            text = self.texts.get(what)
            return text and digest(digest(text) + self._names("", ids(ast.parse(text), strings=True)))
        try:
            if kind == "d":
                return digest((REPO / what).read_bytes())
            return digest("\n".join(sorted(n for n in os.listdir(REPO / what) if n != "__pycache__")))
        except OSError:
            return "gone"

    def everything(self, at_import: list[str]) -> dict[str, str]:
        """What no single test answers for: a change here runs them all."""
        packages = sorted({f"{d.metadata['Name']} {d.version}" for d in importlib.metadata.distributions()})
        settings = sorted(f"{k}={v}" for k, v in os.environ.items() if k.startswith("MEDIAMIND_"))
        shared = [p for p in self.texts if p.startswith("backend/tests/") and not is_test(p)]
        return {
            "the installed packages or Python": digest(sys.version + "\n".join(packages)),
            "a MEDIAMIND_ setting": digest("\n".join(settings)),
            "the test settings or this script": digest(
                (BACKEND / "pyproject.toml").read_bytes() + Path(__file__).read_bytes()),
            "conftest.py or a test helper": digest(b"".join(p.encode() + self.texts[p] for p in sorted(shared))),
            "code that runs at import": digest("\n".join(
                [f"{p} {x}" for p, m in sorted(self.modules.items()) for x in m.loose]
                + [f"{k} {self.now(k)}" for k in sorted(at_import)])),
        }


def is_test(path: str) -> bool:
    return path.startswith("backend/tests/test_")


# --- inside each pytest process: write down what every test uses ------------------------------

class Recorder:
    def __init__(self, out: str, skip: set[str]):
        self.out, self.skip = out, skip
        self.tests: dict[str, dict] = {}
        self.fixtures: dict[str, set[str]] = {}
        self.outside: set[str] = set()
        self.current: set[str] = self.outside
        self.keys: dict[int, tuple[str, object]] = {}  # by id, with the object kept: hashing code is slow
        # C profilers, a third of the cost of a trace function: the main thread's, and one per other thread
        self.main = _lsprof.Profiler(builtins=False, subcalls=False)
        self.others: list[tuple[threading.Thread, _lsprof.Profiler, dict[int, int]]] = []
        self.root = os.path.normcase(str(REPO)) + os.sep
        self.code = tuple(os.path.normcase(str(p)) + os.sep for p in (SRC, TESTS))
        sys.addaudithook(self._audit)
        threading.setprofile(self._thread_began)
        self.main.enable()

    def _thread_began(self, frame, _event, _arg):
        profiler = _lsprof.Profiler(builtins=False, subcalls=False)
        self.others.append((threading.current_thread(), profiler, {}))
        self._used(frame.f_code)
        profiler.enable()  # takes this function's place in the new thread

    def _switch(self, to: set[str]) -> None:
        """Gives what ran since the last switch to the present record, and starts filling another.
        Between tests only the main thread counts: other threads are finishing a test's work there."""
        for entry in self.main.getstats():
            self._used(entry.code)
        self.main.clear()
        for other in list(self.others):
            thread, profiler, counted = other
            ended = not thread.is_alive()
            for entry in profiler.getstats():  # never cleared: the thread may be calling right now
                if counted.get(id(entry.code)) != entry.callcount:
                    counted[id(entry.code)] = entry.callcount
                    if self.current is not self.outside:
                        self._used(entry.code)
            if ended:
                self.others.remove(other)
        running, codes = list(sys._current_frames().values()), set()  # a call is counted when it ends
        while running:
            frame = running.pop()
            codes.add(frame.f_code)
            if frame.f_back:
                running.append(frame.f_back)
        for record in (self.current, to):
            self.current = record
            for code in codes if record is not self.outside else ():
                self._used(code)

    def _used(self, code) -> None:
        kept = self.keys.get(id(code))
        if kept:
            if kept[0]:
                self.current.add(kept[0])
            return
        key = ""
        if code.co_flags & 1 and code.co_name[0] != "<":  # a function, not a class or module body
            path = os.path.normcase(os.path.abspath(code.co_filename))
            name = code.co_qualname.split(".<locals>")[0] if sys.version_info >= (3, 11) else code.co_name
            key = f"f:{rel(code.co_filename)}::{name}" if path.startswith(self.code) else ""
            if is_test(key[2:]):
                key = ""
        self.keys[id(code)] = (key, code)
        if key:
            self.current.add(key)

    def _audit(self, event: str, args: tuple) -> None:
        if event in ("subprocess.Popen", "_winapi.CreateProcess"):
            if "python" in str(args[:2]).lower():  # it may run any of our code
                self.current.add("s:")
        elif event in ("open", "os.listdir", "os.scandir") and self.current is not self.outside:
            if not args or not isinstance(args[0], (str, os.PathLike)):
                return
            path = os.path.abspath(os.fspath(args[0]))
            if not isinstance(path, str) or not (os.path.normcase(path) + os.sep).startswith(self.root):
                return
            if "__pycache__" in path or ".pytest_cache" in path or f"{os.sep}.git{os.sep}" in path:
                return
            if event == "open":
                if "importlib" in sys._getframe(1).f_code.co_filename:
                    return
                writes = isinstance(args[1], str) and set(args[1]) & set("wax+")
                if not writes:
                    self.current.add("d:" + rel(path))
            else:
                self.current.add("l:" + rel(path))

    def pytest_collection_modifyitems(self, config, items):
        keep = [i for i in items if i.nodeid not in self.skip]
        config.hook.pytest_deselected(items=[i for i in items if i.nodeid in self.skip])
        items[:] = keep

    def hook_test(self, item):
        self._switch(used := set())
        start = time.perf_counter()
        self.main.enable()  # a test may have switched it off
        try:
            return (yield)
        finally:
            self._switch(self.outside)
            for name in item.fixturenames:
                used |= self.fixtures.get(name, set())
            used.add("t:" + rel(item.path))
            self.tests.setdefault(item.nodeid, {}).update(
                used=sorted(used), seconds=round(time.perf_counter() - start, 3))

    def hook_fixture(self, fixturedef):
        if fixturedef.scope == "function":
            return (yield)
        before, used = self.current, set()
        self._switch(used)
        try:
            return (yield)
        finally:
            self._switch(before)
            self.fixtures.setdefault(fixturedef.argname, set()).update(used)
            if before is not self.outside:
                before |= used

    def pytest_runtest_logreport(self, report):
        test = self.tests.setdefault(report.nodeid, {})
        test["ok"] = test.get("ok", True) and not report.failed

    def pytest_sessionfinish(self):
        threading.setprofile(None)
        self.main.disable()
        self._switch(self.outside)
        Path(self.out).write_text(json.dumps({"tests": self.tests, "outside": sorted(self.outside)}))


if os.environ.get("CHECK_JOB") and __name__ != "__main__":
    import pytest

    Recorder.pytest_runtest_protocol = pytest.hookimpl(wrapper=True, tryfirst=True)(Recorder.hook_test)
    Recorder.pytest_fixture_setup = pytest.hookimpl(wrapper=True)(Recorder.hook_fixture)

    def pytest_configure(config):
        job = json.loads(Path(os.environ["CHECK_JOB"]).read_text())
        config.pluginmanager.register(Recorder(job["out"], set(job["skip"])))


# --- choosing and running -------------------------------------------------------------------

def load_map() -> dict | None:
    """This checkout's map, else the newest of another checkout: it is compared by content."""
    places = [MAP]
    if not MAP.exists():
        listed = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=REPO, capture_output=True,
                                text=True, encoding="utf-8").stdout
        others = [Path(line[9:]) / MAP.relative_to(REPO) for line in listed.splitlines() if line.startswith("worktree ")]
        places = sorted((p for p in others if p.exists()), key=lambda p: -p.stat().st_mtime)
    for place in places:
        try:
            kept = json.loads(place.read_text())
            kept["tests"], kept["everything"], kept["full_at"], kept["outside"], kept["leaks"]
            return kept
        except (OSError, ValueError, KeyError, TypeError):
            print(f"check: the map could not be read, so it is made again ({place.name})")
    return None


LOAD_ALL = """
import importlib, pkgutil, mediamind
print(mediamind.__file__, flush=True)
def stop(name): raise
for m in pkgutil.walk_packages(mediamind.__path__, "mediamind.", stop):
    importlib.import_module(m.name)
"""


def choose(kept: dict | None, code: Code, loads: bool = True) -> tuple[set[str], str]:
    """The tests that may be skipped, and why everything runs when none may."""
    if not loads:
        return set(), "a part of the engine does not load"
    if kept is None:
        return set(), "no map yet"
    for what, was in code.everything(kept["outside"]).items():
        if kept["everything"].get(what) != was:
            return set(), f"{what} changed"
    if time.time() - kept["full_at"] > FULL_EVERY_S:
        return set(), "a week since the last full run"
    return {n for n, t in kept["tests"].items() if t["ok"] and n not in kept["leaks"]
            and all(code.now(k) == h for k, h in t["used"].items())}, ""


def run(skip: set[str], known: dict, only: set[str] | None = None, processes: int = PROCESSES) -> tuple[dict, set, list[str], bool]:
    """Runs what is not skipped. Returns the records, what ran at import, the output, and whether it finished."""
    cost: dict[str, float] = {}
    for path in sorted(TESTS.glob("test_*.py")):
        name = "tests/" + path.name
        tests = {n: t for n, t in known.items() if n.startswith(name + "::")}
        left = [n for n in tests if n not in skip]
        if only is not None:
            left = [n for n in only if n.startswith(name + "::")]
        unchanged = tests and only is None and all(n in skip for n in tests)
        if left or (only is None and not unchanged):
            cost[name] = sum(tests[n]["seconds"] if n in tests else 1 for n in left) if tests else 5.0
    if not cost:
        return {}, set(), [], True
    count = min(processes, len(cost), 1 + int(sum(cost.values()) // 15))
    shares: list[list] = [[0.0, []] for _ in range(count)]
    for name, seconds in sorted(cost.items(), key=lambda c: -c[1]):
        least = min(shares, key=lambda s: s[0])
        least[0] += seconds
        least[1].append(name)
    records, outside, outputs, finished = {}, set(), [], True
    skip = skip if only is None else {n for n in known if n not in only}
    with tempfile.TemporaryDirectory(prefix="mediamind-check-", ignore_cleanup_errors=True) as temp:
        jobs = []
        for i, (_, names) in enumerate(shares):
            job, out, log = (Path(temp) / f"{i}.{x}" for x in ("job", "out", "log"))
            job.write_text(json.dumps({"out": str(out), "skip": sorted(skip)}))
            env = {**os.environ, "CHECK_JOB": str(job), "PYTHONPATH": f"{SRC}{os.pathsep}{BACKEND / 'scripts'}"}
            command = [sys.executable, "-m", "pytest", "-q", "-p", "check", "-p", "no:cacheprovider", "-m", MARKS,
                       "--tb=short", "--disable-warnings", f"--basetemp={Path(temp) / f't{i}'}", *names]
            with open(log, "wb") as log_file:
                jobs.append((subprocess.Popen(command, cwd=BACKEND, env=env, stdout=log_file, stderr=log_file), out, log))
        for process, out, log in jobs:
            ended = process.wait()
            if ended not in (0, 5):  # 5: every test of these files was skipped
                finished = finished and ended == 1  # 1: ran to the end, with failures
                outputs.append(log.read_text("utf-8", "replace"))
            if out.exists():
                part = json.loads(out.read_text())
                records.update({n: t for n, t in part["tests"].items() if "used" in t and "ok" in t})
                outside.update(part["outside"])
    return records, outside, outputs, finished


def main() -> int:
    began, full = time.time(), "--all" in sys.argv
    with tempfile.TemporaryDirectory(prefix="mediamind-check-", ignore_cleanup_errors=True) as data:
        loading = subprocess.Popen([sys.executable, "-c", LOAD_ALL], cwd=BACKEND, text=True, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL,
                                   env={**os.environ, "PYTHONPATH": str(SRC), "MEDIAMIND_DATA_DIR": data})
        code, kept = Code(), load_map()  # meanwhile
        found = (loading.communicate()[0].splitlines() or [""])[0]
    if not found or not Path(found).resolve().is_relative_to(SRC):
        print(f"check: 'mediamind' comes from {found or 'nowhere'}, not from this checkout. Nothing was tested.")
        return 2
    skippable, reason = choose(kept, code, loading.returncode == 0)
    known = kept["tests"] if kept else {}
    skip = set() if full else skippable
    if "--why" in sys.argv:
        print(f"would run {len(known) - len(skip)} of {len(known)}. {reason}")
        for name in sorted(set(known) - skip)[:40]:
            used = [k for k, h in known[name]["used"].items() if code.now(k) != h]
            print(" ", name, "<-", ", ".join(used[:3]) or "failed last time")
        return 0
    records, outside, outputs, finished = run(skip, known)
    full = not skip
    failed = {n for n, t in records.items() if not t["ok"]}
    unstable: set[str] = set()
    if 0 < len(failed) <= 10:  # four processes at once are slow enough to break a test that waits
        again, _, _, _ = run(set(), {**known, **records}, only=failed, processes=1)
        unstable = {n for n in failed if again.get(n, {}).get("ok")}
        records.update({n: again[n] for n in unstable})
        failed -= unstable
    leaks = (failed & skippable) if full else set()

    edited = any(not (REPO / p).exists() or (REPO / p).read_bytes() != t for p, t in code.texts.items())
    fresh = {n: {**t, "used": {k: code.now(k) for k in t["used"]}} for n, t in records.items()}
    alive = {f"tests/{p.name}" for p in TESTS.glob("test_*.py")}
    tests = {n: t for n, t in {**({} if full else known), **fresh}.items() if n.split("::")[0] in alive}
    rerun = {n.split("::")[0] for n in records}
    tests = {n: t for n, t in tests.items() if n in records or n in skip or n.split("::")[0] not in rerun}
    at_import = sorted(outside if full else {*kept["outside"], *outside})
    if tests and finished and not edited:  # edited while it ran: nobody knows which version was tested
        MAP.parent.mkdir(exist_ok=True)
        temp = MAP.with_suffix(f".{os.getpid()}")
        temp.write_text(json.dumps({
            "tests": tests, "outside": at_import, "everything": code.everything(at_import),
            "full_at": time.time() if full else kept["full_at"],
            "leaks": sorted(leaks if full else kept["leaks"])}))
        os.replace(temp, MAP)

    for output in outputs if failed or not finished else []:
        print(output[-6000:])
    if unstable:
        print("check: failed beside the others and passed alone:", ", ".join(sorted(unstable)))
    if leaks:
        print("check: THE MAP WOULD HAVE SKIPPED THESE FAILURES, they always run from now on:", ", ".join(sorted(leaks)))
    why = f" Everything ran: {reason}." if full and reason else ""
    print(f"check: {len(records)} tests ran in {time.time() - began:.0f} s, {len(skip)} unaffected ones skipped."
          f" {'THE RUN DID NOT FINISH' if not finished else f'{len(failed)} FAILED' if failed else 'All passed'}.{why}")
    return 0 if finished and not failed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as wrong:  # never a reason to test less
        print(f"check: {type(wrong).__name__}: {wrong}. The map is dropped and plain pytest runs everything.")
        MAP.unlink(missing_ok=True)
        sys.exit(subprocess.run([sys.executable, "-m", "pytest", "-q", "-m", MARKS], cwd=BACKEND,
                                env={**os.environ, "PYTHONPATH": str(SRC)}).returncode)
