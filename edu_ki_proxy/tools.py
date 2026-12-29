"""Local tools the model can call. File tools are confined to the chat's working folder, bash runs in a
sandbox around it (sandbox.py) where bubblewrap is available."""
import asyncio
import os
import re
import signal
from pathlib import Path

from . import sandbox, trace, undo

MAX_OUT = 30_000
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}


class ToolError(Exception):
    pass


def _root(workdir: str) -> Path:
    root = Path(workdir).expanduser().resolve()
    if not root.is_dir():
        raise ToolError(f"working folder does not exist: {workdir}")
    return root


def _path(root: Path, p: str) -> Path:
    full = (root / p).resolve()  # absolute p replaces root; .resolve() follows symlinks
    if full != root and not full.is_relative_to(root):
        raise ToolError(f"path is outside the working folder: {p}")
    if _protected(full):
        raise ToolError(f"path is protected (keys and sessions): {p}")
    return full


def _writable(root: Path, p: str) -> Path:
    """A path the model may write: not inside a .git folder, whose hooks and config git would run later."""
    full = _path(root, p)
    if ".git" in full.relative_to(root).parts:
        raise ToolError(f"files inside .git are not writable for the model: {p}")
    return full


def _clip(text: str) -> str:
    if len(text) <= MAX_OUT:
        return text
    return text[:MAX_OUT] + f"\n... [truncated, {len(text) - MAX_OUT} more characters]"


def _read_text(f: Path) -> str:
    if not f.is_file():
        raise ToolError(f"not a file: {f.name}")
    data = f.read_bytes()
    if b"\0" in data[:8192]:
        raise ToolError("binary file")
    return data.decode("utf-8", errors="replace")


def format_read(text: str, offset=1, limit=2000) -> str:
    """Line-numbered slice of a text, as the model sees it (shared with the SSH backend)."""
    lines = text.splitlines()
    offset = max(int(offset), 1)
    chunk = lines[offset - 1: offset - 1 + int(limit)]
    out = "\n".join(f"{i:>6}\t{l}" for i, l in enumerate(chunk, offset))
    if offset - 1 + len(chunk) < len(lines):
        out += f"\n... [{len(lines)} lines total, use offset to read more]"
    return out or "(empty file)"


def apply_edit(text: str, old_string: str, new_string: str, replace_all=False) -> tuple[str, int]:
    """Exact-match replacement with the uniqueness rule (shared with the SSH backend)."""
    n = text.count(old_string)
    if not old_string:
        raise ToolError("old_string must not be empty (use write_file to create files)")
    if n == 0:
        raise ToolError("old_string not found in file (it must match exactly, including whitespace)")
    if n > 1 and not replace_all:
        raise ToolError(f"old_string occurs {n} times; add more context to make it unique or set replace_all")
    return text.replace(old_string, new_string), n


def read_file(root, path, offset=1, limit=2000):
    return format_read(_read_text(_path(root, path)), offset, limit)


def write_file(root, path, content):
    f = _writable(root, path)
    old_lines = len(_read_text(f).splitlines()) if f.exists() else None
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(content, encoding="utf-8")
    meta = {"created": old_lines is None, "added": len(content.splitlines()), "removed": old_lines or 0}
    return f"{'Created' if old_lines is None else 'Overwrote'} {path} ({len(content.encode())} bytes)", meta


def edit_file(root, path, old_string, new_string, replace_all=False):
    f = _writable(root, path)
    new_text, n = apply_edit(_read_text(f), old_string, new_string, replace_all)
    f.write_text(new_text, encoding="utf-8")
    meta = {"created": False, "added": len(new_string.splitlines()) * n, "removed": len(old_string.splitlines()) * n}
    return f"Edited {path} ({n} replacement{'s' if n > 1 else ''})", meta


def list_dir(root, path="."):
    d = _path(root, path)
    if not d.is_dir():
        raise ToolError(f"not a directory: {path}")
    entries = sorted(d.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    return "\n".join(e.name + ("/" if e.is_dir() else "") for e in entries[:500]) or "(empty directory)"


def _walk(base: Path):
    hidden = set(sandbox.protected())
    for dp, dns, fns in os.walk(base):
        dns[:] = [d for d in dns if d not in SKIP_DIRS and Path(dp, d) not in hidden]
        for fn in fns:
            yield Path(dp) / fn


def _protected(p: Path) -> bool:
    return any(p == x or p.is_relative_to(x) for x in sandbox.protected())


def glob(root, pattern, path="."):
    base = _path(root, path)
    hits = [p for p in base.glob(pattern) if not SKIP_DIRS.intersection(p.relative_to(root).parts) and not _protected(p)]
    hits.sort()
    return "\n".join(str(p.relative_to(root)) for p in hits[:500]) or "no matches"


def grep(root, pattern, path=".", include=None):
    base = _path(root, path)
    try:
        rx = re.compile(pattern)
    except re.error as e:
        raise ToolError(f"invalid regex: {e}")
    out = []
    files = [base] if base.is_file() else _walk(base)
    for f in files:
        if include and not f.match(include):
            continue
        real = f.resolve()               # a link in the folder must not lead grep out of it
        if not real.is_relative_to(root) or _protected(real):
            continue
        try:
            if f.stat().st_size > 1_000_000:
                continue
            text = _read_text(f)
        except (ToolError, OSError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                out.append(f"{f.relative_to(root)}:{i}:{line[:300]}")
                if len(out) >= 200:
                    return "\n".join(out) + "\n... [limited to 200 matches]"
    return "\n".join(out) or "no matches"


async def bash(root, command, timeout=120, network=False, box=True):
    """``network`` and ``box`` come from the chat's settings, never from the model's arguments (see run())."""
    timeout = min(max(int(timeout), 1), 600)
    boxed = box and sandbox.available()
    if network and boxed and not sandbox.network_available():
        raise ToolError(f"network access is switched on, but it does not work here: {sandbox.problem(True)}")
    argv = sandbox.argv(root, ["bash", "-c", command], network) if boxed else ["bash", "-c", command]
    git_before = sandbox.git_id(root)
    try:
        code, out = await _run(argv, root, timeout)
    finally:
        removed = sandbox.clean_new_repo(root) if boxed and sandbox.git_id(root) != git_before else []
    text = out.decode("utf-8", errors="replace")
    if len(text) > MAX_OUT:  # keep the tail: errors are usually at the end
        text = f"[truncated {len(text) - MAX_OUT} chars]\n" + text[-MAX_OUT:]
    if removed:
        text += "\n[the sandbox removed git hooks and settings that would run outside it: " + ", ".join(removed) + "]"
    return f"{text}\n[exit code {code}]".strip()


async def _run(argv: list[str], cwd: Path, timeout: int) -> tuple[int, bytes]:
    """(exit code, stdout and stderr) of a command.  Its output goes through a pipe, not the socket uvloop (under
    uvicorn) hands to subprocesses: pasta drops a command's output when that is a socket."""
    r, w = os.pipe()
    try:
        proc = await asyncio.create_subprocess_exec(*argv, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=w, stderr=w,
                                                    start_new_session=True)
    except BaseException:
        os.close(r)
        raise
    finally:
        os.close(w)
    reader = asyncio.StreamReader()
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(r, "rb", 0))

    async def finished() -> bytes:
        out = await reader.read()          # until everything the command started has closed its output
        await proc.wait()
        return out

    try:
        out = await asyncio.wait_for(finished(), timeout)
        return proc.returncode, out
    except asyncio.TimeoutError:
        os.killpg(proc.pid, signal.SIGKILL)       # the sandbox's processes end with it (--die-with-parent)
        await proc.wait()
        raise ToolError(f"command timed out after {timeout}s")
    finally:
        transport.close()


SYNC = {"read_file": read_file, "write_file": write_file, "edit_file": edit_file,
        "list_dir": list_dir, "glob": glob, "grep": grep}


MAX_VIEW = 2_000_000


def read_raw(workdir: str, path: str) -> str:
    """Whole file for the UI's file panel (confined like the tools)."""
    f = _path(_root(workdir), path)
    if f.is_file() and f.stat().st_size > MAX_VIEW:
        raise ToolError("file too large to preview")
    return _read_text(f)


def ls(workdir: str, path: str = ".") -> list[dict]:
    root = _root(workdir)
    d = _path(root, path)
    if not d.is_dir():
        raise ToolError(f"not a directory: {path}")
    entries = sorted((e for e in d.iterdir() if e.name not in SKIP_DIRS), key=lambda e: (not e.is_dir(), e.name.lower()))
    return [{"name": e.name, "dir": e.is_dir()} for e in entries[:1000]]


async def _undo_note(turn: str, was: dict | None) -> dict | None:
    try:
        return await asyncio.to_thread(undo.after, turn, was)
    except (OSError, undo.UndoError) as e:
        trace.log("undo", failed=str(e))
        return None


async def run(workdir: str, name: str, args: dict, conn: dict | None = None,
              network: bool = False, box: bool = True, turn: str | None = None) -> tuple[str, dict | None]:
    """Returns (output text for the model, optional metadata for the UI). `conn` = SSH connection: run there.
    `network`: the chat allows network access for sandboxed commands; `box`: false where the person switched the
    sandbox off (the page then asks before every command); `turn`: the answer the call belongs to, whose changes
    can be undone (undo.py; meta["undo"] says how many files)."""
    if conn:
        from . import remote
        return await remote.run_tool(conn, workdir, name, args)
    root = _root(workdir)
    if turn and name in ("write_file", "edit_file", "bash"):
        try:
            was = await asyncio.to_thread(undo.before, root, name, args)
        except (OSError, undo.UndoError) as e:           # no room, say: the work goes on, without undo
            was = None
            trace.log("undo", failed=str(e))
        try:
            text, meta = await run(workdir, name, args, None, network, box)
        except BaseException:
            await _undo_note(turn, was)                  # a failed command may have changed something all the same
            raise
        return text, {**(meta or {}), "undo": await _undo_note(turn, was)}
    try:
        if name == "bash":
            if extra := set(args) - {"command", "timeout"}:     # e.g. "network": that is the person's choice
                raise ToolError(f"bad arguments for bash: {', '.join(sorted(extra))}")
            return await bash(root, **args, network=network, box=box), None
        if name in SYNC:
            res = await asyncio.to_thread(SYNC[name], root, **args)
            text, meta = res if isinstance(res, tuple) else (res, None)
            return _clip(text), meta
    except TypeError as e:
        raise ToolError(f"bad arguments for {name}: {e}")
    except OSError as e:
        raise ToolError(str(e))
    raise ToolError(f"unknown tool: {name}")
