import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.config import settings
from app.safe_paths import UnsafePath, resolve_inside

MAX_FILE_BYTES = 200_000
MAX_LINES = 200
MAX_LINE_CHARS = 500
MAX_ENTRIES = 200
MAX_MATCHES = 50
MAX_FILES_SCANNED = 2000
MAX_DIFF_CHARS = 20_000
GIT_TIMEOUT_SECONDS = 15
SKIP_DIRS = {".git", "node_modules", "vendor"}
COMMIT_RE = re.compile(r"[0-9a-f]{7,40}")


class ToolError(Exception):
    pass


@dataclass(frozen=True)
class CodeScope:
    root: Path
    allowed_dirs: tuple[str, ...]


def default_scope() -> CodeScope:
    folders = tuple(
        part.strip() for part in settings.shop_allowed_dirs.split(",") if part.strip()
    )
    return CodeScope(root=Path(settings.shop_repo_path), allowed_dirs=folders)


def _safe(scope: CodeScope, relative) -> Path:
    if not isinstance(relative, str):
        raise ToolError("path must be text")
    return resolve_inside(scope.root, scope.allowed_dirs, relative)


def _relative(scope: CodeScope, full: Path) -> str:
    return full.relative_to(scope.root.resolve()).as_posix()


def _is_root(relative) -> bool:
    return isinstance(relative, str) and relative.strip() in ("", ".")


def _int(value, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError(f"{name} must be a whole number from {low} to {high}")
    return value


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def _git(scope: CodeScope, args: list[str]) -> str:
    try:
        done = subprocess.run(
            ["git", "--no-pager", *args],
            cwd=scope.root.resolve(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolError(f"git could not run: {exc}") from exc
    if done.returncode != 0:
        raise ToolError(f"git failed: {done.stderr.strip()[:300]}")
    return done.stdout


def list_files(scope: CodeScope, relative: str = "") -> dict:
    root_real = scope.root.resolve()

    if _is_root(relative):
        entries = [
            {"path": folder, "type": "dir"}
            for folder in scope.allowed_dirs
            if (root_real / folder).is_dir()
        ]
        return {"path": "", "entries": entries, "truncated": False}

    requested = (
        relative.replace("\\", "/").strip("/") if isinstance(relative, str) else ""
    )
    requested_parts = requested.split("/")
    allowed_dirs = tuple(
        folder.replace("\\", "/").strip("/") for folder in scope.allowed_dirs
    )
    if (
        requested
        and requested not in allowed_dirs
        and all(part not in ("", ".", "..") for part in requested_parts)
    ):
        children = set()
        for folder in allowed_dirs:
            parts = folder.split("/")
            if folder.startswith(requested + "/"):
                child = "/".join(parts[: len(requested_parts) + 1])
                if (root_real / child).is_dir():
                    children.add(child)
        if children:
            return {
                "path": requested,
                "entries": [
                    {"path": child, "type": "dir"} for child in sorted(children)
                ],
                "truncated": False,
            }

    full = _safe(scope, relative)
    if not full.is_dir():
        raise ToolError("Not a folder")

    entries = []
    truncated = False
    for child in sorted(full.iterdir(), key=lambda item: item.name.lower()):
        try:
            resolve_inside(
                scope.root, scope.allowed_dirs, _relative(scope, child.resolve())
            )
        except (ValueError, UnsafePath):
            continue  # hidden: blocked, or a link that leads outside
        if len(entries) >= MAX_ENTRIES:
            truncated = True
            break
        entries.append(
            {
                "path": child.relative_to(root_real).as_posix(),
                "type": "dir" if child.is_dir() else "file",
            }
        )
    return {"path": _relative(scope, full), "entries": entries, "truncated": truncated}


def read_file(
    scope: CodeScope, relative: str, start_line: int = 1, end_line: int | None = None
) -> dict:
    start = _int(start_line, "start_line", 1, 1_000_000)
    full = _safe(scope, relative)
    if not full.is_file():
        raise ToolError("File not found")
    if full.stat().st_size > MAX_FILE_BYTES:
        raise ToolError("File is too large to read")

    data = full.read_bytes()
    if b"\x00" in data[:8000]:
        raise ToolError("Binary file")

    lines = data.decode("utf-8", errors="replace").splitlines()
    total = len(lines)
    if start > total:
        raise ToolError(f"File has only {total} lines")

    last_allowed = start + MAX_LINES - 1
    if end_line is None:
        end = last_allowed
    else:
        end = min(_int(end_line, "end_line", start, 1_000_000), last_allowed)

    chosen = lines[start - 1 : end]
    last_returned = start + len(chosen) - 1
    return {
        "path": _relative(scope, full),
        "start_line": start,
        "end_line": last_returned,
        "total_lines": total,
        "lines": [
            {"n": start + index, "text": _clip(text, MAX_LINE_CHARS)}
            for index, text in enumerate(chosen)
        ],
        "more_lines_after": last_returned < total,
    }


def _iter_files(base: Path):
    if base.is_file():
        yield base
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in SKIP_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def search_code(scope: CodeScope, pattern: str, relative: str = "") -> dict:
    if not isinstance(pattern, str) or not 2 <= len(pattern.strip()) <= 200:
        raise ToolError("pattern must be text of 2 to 200 characters")
    needle = pattern.strip().lower()

    if _is_root(relative):
        root_real = scope.root.resolve()
        bases = [(root_real / folder).resolve() for folder in scope.allowed_dirs]
    else:
        bases = [_safe(scope, relative)]

    matches: list[dict] = []
    scanned = 0
    truncated = False
    stop = False

    for base in bases:
        if stop:
            break
        if not base.exists():
            continue
        for path in _iter_files(base):
            if scanned >= MAX_FILES_SCANNED:
                truncated = True
                stop = True
                break
            try:
                rel = _relative(scope, path.resolve())
                full = resolve_inside(scope.root, scope.allowed_dirs, rel)
            except (ValueError, UnsafePath):
                continue
            try:
                if full.stat().st_size > MAX_FILE_BYTES:
                    continue
                data = full.read_bytes()
            except OSError:
                continue
            if b"\x00" in data[:8000]:
                continue

            scanned += 1
            for number, line in enumerate(
                data.decode("utf-8", errors="replace").splitlines(), start=1
            ):
                if needle in line.lower():
                    if len(matches) >= MAX_MATCHES:
                        truncated = True
                        stop = True
                        break
                    matches.append(
                        {"path": rel, "line": number, "text": _clip(line.strip(), 300)}
                    )
            if stop:
                break

    return {
        "pattern": pattern,
        "matches": matches,
        "truncated": truncated,
        "files_scanned": scanned,
    }


def git_log(scope: CodeScope, relative: str, max_count: int = 10) -> dict:
    count = _int(max_count, "max_count", 1, 20)
    rel = _relative(scope, _safe(scope, relative))
    output = _git(
        scope,
        [
            "log",
            f"--max-count={count}",
            "--date=iso-strict",
            "--format=%H%x1f%an%x1f%ad%x1f%s",
            "--",
            rel,
        ],
    )
    commits = []
    for line in output.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 4:
            continue
        commits.append(
            {
                "commit": parts[0],
                "author": parts[1],
                "date": parts[2],
                "subject": _clip(parts[3], 200),
            }
        )
    return {"path": rel, "commits": commits}


def git_show(scope: CodeScope, commit: str, relative: str) -> dict:
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise ToolError("commit must be 7 to 40 lowercase hex characters")
    rel = _relative(scope, _safe(scope, relative))
    output = _git(
        scope,
        [
            "show",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--format=commit %H%n%s",
            commit,
            "--",
            rel,
        ],
    )
    return {
        "commit": commit,
        "path": rel,
        "diff": _clip(output, MAX_DIFF_CHARS),
        "truncated": len(output) > MAX_DIFF_CHARS,
    }