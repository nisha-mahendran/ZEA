from pathlib import Path


class UnsafePath(Exception):
    pass


BLOCKED_SUFFIXES = {".pem", ".key"}


def resolve_inside(root: Path, allowed_dirs: tuple[str, ...], relative: str) -> Path:
    """Turn a requested path into a real path, or raise UnsafePath."""
    if not relative or "\x00" in relative:
        raise UnsafePath("Path is empty or invalid")

    requested = Path(relative)
    if requested.is_absolute() or requested.drive:
        raise UnsafePath("Use a path relative to the repository root")

    root_real = root.resolve()
    # resolve() follows ".." and symlinks, so we check where the path REALLY ends up.
    full = (root_real / requested).resolve()

    if not full.is_relative_to(root_real):
        raise UnsafePath("Path is outside the repository")

    allowed = [(root_real / folder).resolve() for folder in allowed_dirs]
    if not any(full.is_relative_to(folder) for folder in allowed):
        raise UnsafePath("Path is not inside an allowed folder")

    parts = [part.lower() for part in full.relative_to(root_real).parts]
    if ".git" in parts:
        raise UnsafePath("Git internals are not readable")
    name = full.name.lower()
    if name.startswith(".env") or full.suffix.lower() in BLOCKED_SUFFIXES:
        raise UnsafePath("This file type is blocked")

    return full