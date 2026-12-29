"""Undo for what the model changes in the working folder, one answer ("turn") at a time.

Before a file tool or a command runs, the state it may change is kept here, afterwards the new one:

  undo/<turn>.json      {"root", "at", "undone", "files": {path: {"before", "after"}}, "dirs": [...], "missed": [...]}
  undo/blobs/<sha256>   file contents, each once

"before"/"after" are [blob, mode], or null where the file did not exist.  A file tool names its file.  A command may
change anything, so the whole folder is compared before and after it (sizes and times first; only what looks new is
read).  Not covered, and said so where it matters: folders a tool can rebuild (tools.SKIP_DIRS, .git among them),
links, files over MAX_FILE, commands in folders over MAX_FILES or MAX_TOTAL, other computers (SSH), MCP servers.

Restoring never overwrites what came later: a file that is not as the model left it is reported as a conflict, and
is only touched when the person says so.
"""
import hashlib
import json
import os
import re
import stat
import threading
import time
from pathlib import Path

from . import auth, sandbox

MAX_FILE = 5_000_000
MAX_FILES = 10_000
MAX_TOTAL = 200_000_000        # bytes; a larger folder is not compared around commands
KEEP_DAYS, KEEP_TURNS = 14, 200
TURN_RE = re.compile(r"[A-Za-z0-9_-]{8,80}\Z")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}

_lock = threading.RLock()
_seen: dict[str, dict] = {}    # folder -> {path: (signature, blob)}: files whose content is known and kept
_pruned = 0.0


class UndoError(Exception):
    pass


def _dir() -> Path:
    d = auth.STATE_DIR / "undo"
    (d / "blobs").mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _file(turn: str) -> Path:
    if not TURN_RE.match(turn or ""):
        raise UndoError("ungültige Kennung")
    return _dir() / f"{turn}.json"


def _load(turn: str) -> dict | None:
    try:
        d = json.loads(_file(turn).read_text())
        return d if isinstance(d, dict) and isinstance(d.get("files"), dict) else None
    except (OSError, ValueError):
        return None


def _store(turn: str, d: dict) -> None:
    f = _file(turn)
    tmp = f.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(d, out, ensure_ascii=False)
    tmp.replace(f)


def _keep(data: bytes) -> str:
    sha = hashlib.sha256(data).hexdigest()
    f = _dir() / "blobs" / sha
    if not f.exists():
        tmp = f.with_name(f"{sha}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        tmp.replace(f)
    return sha


def _sig(f: Path):
    """What tells a changed file from an unchanged one without reading it; None: no such file."""
    try:
        st = f.lstat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino


def _state(root: Path, rel: str, checked: bool = False):
    """[blob, mode] of a file, None when there is none, False when it cannot be kept (too large, unreadable, no
    regular file, a link on the way)."""
    f = root / rel
    try:
        st = f.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE or not (checked or f.parent.resolve() == f.parent):
        return False
    sig = (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
    known = _seen.setdefault(str(root), {})
    if (k := known.get(rel)) and k[0] == sig and (_dir() / "blobs" / k[1]).exists():
        return [k[1], stat.S_IMODE(st.st_mode)]
    try:
        sha = _keep(f.read_bytes())
    except OSError:
        return False
    known[rel] = (sig, sha)
    return [sha, stat.S_IMODE(st.st_mode)]


def _scan(root: Path) -> dict | None:
    """{"files": {path: state}, "dirs": set, "all": whether every folder could be read}; None when the folder is too
    large to keep (someone's whole home, say): nothing is read then."""
    names, dirs, complete, total = [], set(), [True], 0
    hidden = set(sandbox.protected())

    def failed(_e):
        complete[0] = False

    for dp, dns, fns in os.walk(root, onerror=failed):
        here = Path(dp)
        dns[:] = [d for d in dns if d not in SKIP_DIRS and here / d not in hidden and not (here / d).is_symlink()]
        dirs.update(str((here / d).relative_to(root)) for d in dns)
        for fn in fns:
            try:
                size = (here / fn).lstat().st_size
            except OSError:
                continue
            total += size if size <= MAX_FILE else 0
            names.append(str((here / fn).relative_to(root)))
            if len(names) > MAX_FILES or total > MAX_TOTAL:
                return None
    return {"files": {n: _state(root, n, True) for n in names}, "dirs": dirs, "all": complete[0]}


def _new_dirs(root: Path, rel: str) -> list[str]:
    out, p = [], (root / rel).parent
    while p != root and p.is_relative_to(root) and not p.exists():
        out.append(str(p.relative_to(root)))
        p = p.parent
    return out


def before(root: Path, name: str, args: dict) -> dict | None:
    """What has to be known before a tool runs; goes to after() unread."""
    root = root.resolve()
    with _lock:
        if name == "bash":
            was = _scan(root) or {"files": {}, "dirs": set(), "all": False, "blind": True}
        else:
            full = (root / str(args.get("path") or "")).resolve()
            if full == root or not full.is_relative_to(root):
                return None                              # the tool will refuse it
            rel = str(full.relative_to(root))
            was = {"files": {rel: _state(root, rel)}, "one": rel, "new_dirs": _new_dirs(root, rel)}
        was["root"] = root
        was["sigs"] = {rel: _sig(root / rel) for rel, st in was["files"].items() if st is False}
        return was


def after(turn: str, was: dict | None) -> dict | None:
    """Adds what changed since before() to the turn. Returns {"files": n, "missed": n, "blind": bool} of the whole
    turn; blind: a command ran in a folder too large to compare."""
    if not was:
        return None
    root = was["root"]
    with _lock:
        d = _load(turn)
        if not d and was.get("blind"):
            d = {}
        d = {"root": str(root), "at": int(time.time()), "undone": False, "files": {}, "dirs": [], "missed": [],
             "blind": False, **(d or {})}
        if d["root"] != str(root):
            return None
        files, dirs, missed = d["files"], set(d["dirs"]), set(d["missed"])
        known, whole = was["files"], "one" in was or was["all"]
        if "one" in was:
            now = {was["one"]: _state(root, was["one"])}
            dirs.update(x for x in was["new_dirs"] if (root / x).is_dir())
        elif was.get("blind"):
            now, d["blind"] = {}, True
        else:
            s = _scan(root)
            now = dict(s["files"]) if s else {}
            d["blind"] = d["blind"] or not s             # it grew beyond the limit: only the old files are compared
            if s and whole:
                dirs.update(s["dirs"] - was["dirs"])
            for rel in known:
                if rel not in now:
                    now[rel] = _state(root, rel)
        for rel, new in now.items():
            if rel not in known and not whole:
                continue                                 # unknown whether it was there: never call it new
            old = known.get(rel)
            if old is False or new is False:             # not kept: said, not undone
                if not (old is False and new is False and was["sigs"].get(rel) == _sig(root / rel)):
                    missed.add(rel)
            elif old != new:
                first = files[rel]["before"] if rel in files else old
                files[rel] = {"before": first, "after": new}
                if first == new:
                    del files[rel]
        if files or missed or d["blind"]:
            d.update(files=files, dirs=sorted(dirs), missed=sorted(missed)[:200], undone=False)
            _store(turn, d)
        else:
            _file(turn).unlink(missing_ok=True)          # changed back: nothing left to undo
    _prune()
    return {"files": len(files), "missed": len(missed), "blind": d["blind"]}


def info(turn: str) -> dict | None:
    d = _load(turn)
    if not d:
        return None
    kinds = [{"path": p, "kind": "created" if c["before"] is None else "deleted" if c["after"] is None else "changed"}
             for p, c in sorted(d["files"].items())]
    return {"root": d["root"], "undone": d["undone"], "files": kinds, "missed": d["missed"], "blind": bool(d.get("blind"))}


def count(turn: str) -> dict | None:
    d = _load(turn) if TURN_RE.match(turn or "") else None
    return {"files": len(d["files"]), "missed": len(d["missed"]), "blind": bool(d.get("blind"))} if d else None


def restore(turn: str, workdir: str, redo: bool = False, force: bool = False) -> dict:
    """Puts the turn's files back as they were (redo: as the model left them). Nothing is touched when files have
    changed since and force is not set: {"conflicts": [...]} then."""
    with _lock:
        d = _load(turn)
        if not d:
            raise UndoError("Zu dieser Antwort gibt es auf diesem Rechner keine Sicherung (mehr).")
        root = Path(d["root"])
        if Path(workdir).expanduser().resolve() != root or not root.is_dir():
            raise UndoError("Die Sicherung gehört zu einem anderen Ordner.")
        have, want = ("before", "after") if redo else ("after", "before")
        todo, conflicts, blocked = {}, [], []
        for rel, c in d["files"].items():
            now = _state(root, rel)
            if now == c[want]:
                continue
            if now is False or not _inside(root, rel):
                blocked.append(rel)                      # a link, a folder or a huge file is there now: hands off
                continue
            if now != c[have]:
                conflicts.append(rel)
            if c[want] is not None and not (_dir() / "blobs" / c[want][0]).exists():
                raise UndoError(f"Die Sicherung von {rel} fehlt.")
            todo[rel] = c[want]
        if (conflicts or blocked) and not force:
            return {"done": False, "conflicts": sorted(conflicts), "blocked": sorted(blocked)}
        failed = []
        for rel, target in todo.items():
            f = root / rel
            try:
                if target is None:
                    f.unlink()
                else:
                    f.parent.mkdir(parents=True, exist_ok=True)
                    if not _inside(root, rel):
                        raise OSError("Pfad führt aus dem Ordner")
                    tmp = f.with_name(f".{f.name}.undo-tmp")
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                    with os.fdopen(fd, "wb") as out:
                        out.write((_dir() / "blobs" / target[0]).read_bytes())
                    os.chmod(tmp, target[1])
                    tmp.replace(f)
            except OSError as e:
                failed.append(f"{rel}: {e.strerror or e}")
        if not redo:                                     # folders the model made, when nothing is left in them
            for x in sorted(d["dirs"], key=len, reverse=True):
                if _inside(root, x + "/x"):
                    try:
                        (root / x).rmdir()
                    except OSError:
                        pass
        d["undone"] = not redo
        _store(turn, d)
    return {"done": True, "files": sorted(todo), "blocked": sorted(blocked), "failed": failed, "undone": d["undone"]}


def _inside(root: Path, rel: str) -> bool:
    """No link on the way, no way out of the folder, not a protected place (keys, sessions, .git)."""
    f = root / rel
    if ".." in Path(rel).parts or ".git" in Path(rel).parts or not f.parent.resolve().is_relative_to(root):
        return False
    if any(f == x or f.is_relative_to(x) for x in sandbox.protected()):
        return False
    p = f.parent
    while p != root:
        if p.is_symlink():
            return False
        p = p.parent
    return True


def _prune() -> None:
    """Now and then: old turns go, then contents no turn refers to."""
    global _pruned
    if time.time() - _pruned < 3600:
        return
    _pruned = time.time()
    with _lock:
        turns = sorted(_dir().glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        old = time.time() - KEEP_DAYS * 86400
        used = {k[1] for files in _seen.values() for k in files.values()}
        for i, f in enumerate(turns):
            if i >= KEEP_TURNS or f.stat().st_mtime < old:
                f.unlink(missing_ok=True)
                continue
            for c in ((_load(f.stem) or {}).get("files") or {}).values():
                used.update(s[0] for s in (c["before"], c["after"]) if s)
        for b in (_dir() / "blobs").iterdir():
            if b.name.split(".")[0] not in used and b.stat().st_mtime < time.time() - 3600:
                b.unlink(missing_ok=True)
