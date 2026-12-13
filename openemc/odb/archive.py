"""Safe access to ODB++ archives and exploded directory trees.

An ODB++ "job" is a directory containing ``matrix/``, ``steps/``, ``symbols/``
and ``misc/``.  It is distributed either exploded, as a tar/tgz archive, or as
a zip (KiCad's ``kicad-cli pcb export odb`` defaults to zip).

This module loads such a job into a normalized in-memory view:
``member path (relative to the job root) -> bytes``.  Working in memory avoids
ever writing attacker-controlled paths to disk and makes the rest of the reader
independent of the container format.  For callers that need files on disk,
:meth:`ArchiveView.extract_to` writes the already-validated members with a
second containment check.

Safety rules:

* absolute paths, drive letters, ``..`` components and NUL bytes are rejected;
* symlinks, hardlinks and device/FIFO tar entries are skipped (not followed);
* duplicate member names are de-duplicated with a warning;
* not a single byte is extracted to the repository tree.
"""

from __future__ import annotations

import gzip
import os
import re
import tarfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath


class ArchiveError(Exception):
    """Raised when an archive cannot be opened or is not an ODB++ job."""


_MATRIX_RE = re.compile(r"(?:^|/)matrix/(?:matrix|matrix\.dat)$", re.IGNORECASE)


def _normalize_member_name(name: str) -> str | None:
    """Return a safe normalized relative POSIX path, or ``None`` if unsafe."""

    if not name or "\x00" in name:
        return None
    candidate = name.replace("\\", "/").strip()
    if candidate.startswith("/"):
        return None
    # Windows drive letters and UNC-ish paths.
    if re.match(r"^[A-Za-z]:", candidate) or candidate.startswith("//"):
        return None
    path = PurePosixPath(candidate)
    parts: list[str] = []
    for part in path.parts:
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def _iter_directory(root: Path, warnings: list[str]) -> Iterator[tuple[str, bytes]]:
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if not name.startswith(".git"))
        for filename in sorted(filenames):
            full = Path(dirpath) / filename
            if full.is_symlink():
                warnings.append(f"skipped symlink in exploded job: {full}")
                continue
            try:
                relative = full.relative_to(root).as_posix()
            except ValueError:
                continue
            normalized = _normalize_member_name(relative)
            if normalized is None:
                warnings.append(f"skipped unsafe path in exploded job: {relative}")
                continue
            try:
                yield normalized, full.read_bytes()
            except OSError as exc:
                warnings.append(f"could not read {relative}: {exc}")


def _iter_zip(path: Path, warnings: list[str]) -> Iterator[tuple[str, bytes]]:
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError(f"not a readable zip archive: {path}") from exc
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                warnings.append(f"skipped symlink member: {info.filename}")
                continue
            normalized = _normalize_member_name(info.filename)
            if normalized is None:
                warnings.append(f"skipped unsafe archive member: {info.filename!r}")
                continue
            try:
                yield normalized, archive.read(info)
            except (RuntimeError, OSError, zipfile.BadZipFile) as exc:
                warnings.append(f"could not read {info.filename}: {exc}")


def _iter_tar(path: Path, warnings: list[str]) -> Iterator[tuple[str, bytes]]:
    try:
        archive = tarfile.open(path, mode="r:*")  # noqa: SIM115 - closed below
    except (tarfile.TarError, OSError) as exc:
        raise ArchiveError(f"not a readable tar archive: {path}") from exc
    with archive:
        for member in archive:
            if not member.isfile():
                if member.issym() or member.islnk():
                    warnings.append(f"skipped link member: {member.name}")
                elif member.isdev():
                    warnings.append(f"skipped device member: {member.name}")
                continue
            normalized = _normalize_member_name(member.name)
            if normalized is None:
                warnings.append(f"skipped unsafe archive member: {member.name!r}")
                continue
            try:
                stream = archive.extractfile(member)
                if stream is None:
                    warnings.append(f"could not read archive member: {member.name}")
                    continue
                yield normalized, stream.read()
            except (tarfile.TarError, OSError) as exc:
                warnings.append(f"could not read {member.name}: {exc}")


def _looks_like_zip(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            return stream.read(4).startswith(b"PK\x03\x04")
    except OSError:
        return False


def _looks_like_gzip_or_tar(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            header = stream.read(512)
    except OSError:
        return False
    if header.startswith(b"\x1f\x8b"):
        return True
    return len(header) >= 262 and header[257:262] == b"ustar"


def _read_members(path: Path, warnings: list[str]) -> dict[str, bytes]:
    if path.is_dir():
        members: dict[str, bytes] = {}
        for name, data in _iter_directory(path, warnings):
            if name in members:
                warnings.append(f"duplicate member path {name!r}; keeping last")
            members[name] = data
        return members

    suffix = path.name.lower()
    if suffix.endswith(".zip") or _looks_like_zip(path):
        iterator = _iter_zip(path, warnings)
    elif suffix.endswith(
        (".tgz", ".tar.gz", ".tar", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
    ) or _looks_like_gzip_or_tar(path):
        iterator = _iter_tar(path, warnings)
    else:
        raise ArchiveError(f"unsupported archive format: {path}")

    members = {}
    try:
        for name, data in iterator:
            if name in members:
                warnings.append(f"duplicate member path {name!r}; keeping last")
            members[name] = data
    except (tarfile.TarError, zipfile.BadZipFile, OSError, EOFError) as exc:
        warnings.append(f"archive read stopped early: {exc}")
        if not members:
            raise ArchiveError(f"could not read archive {path}: {exc}") from exc
    return members


def _find_job_root(members: dict[str, bytes], warnings: list[str]) -> str:
    candidates: list[str] = []
    for name in members:
        match = _MATRIX_RE.search(name)
        if not match:
            continue
        prefix = name[: match.start()].strip("/")
        candidates.append(prefix)

    if candidates:
        # Shallowest candidate is the job root; a nested "matrix" inside a
        # documentation directory must not win.
        unique = sorted(
            set(candidates), key=lambda value: (value.count("/") + (1 if value else 0), value)
        )
        root = unique[0]
        if not any(name.startswith(f"{root}/steps/") for name in members) and root:
            warnings.append(f"job root {root!r} has no steps/ directory")
        return root

    # No matrix: accept a single top-level directory as the job root so that
    # malformed jobs still produce useful warnings rather than an exception.
    top_level = {name.split("/", 1)[0] for name in members if "/" in name}
    if len(top_level) == 1:
        root = next(iter(top_level))
        warnings.append(f"no matrix/matrix found; using top-level directory {root!r}")
        return root
    warnings.append("no matrix/matrix found in archive")
    return ""


@dataclass
class ArchiveView:
    """Normalized, read-only view of an ODB++ job."""

    source: str
    job_root: str
    members: dict[str, bytes] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._casefold = {name.casefold(): name for name in self.members}

    # -- basic access ----------------------------------------------------
    def find(self, path: str) -> str | None:
        """Resolve *path* case-sensitively first, then case-insensitively."""

        normalized = _normalize_member_name(path)
        if normalized is None:
            return None
        if normalized in self.members:
            return normalized
        return self._casefold.get(normalized.casefold())

    def exists(self, path: str) -> bool:
        return self.find(path) is not None

    def read_bytes(self, path: str) -> bytes:
        actual = self.find(path)
        if actual is None:
            raise KeyError(path)
        return _maybe_decompress(actual, self.members[actual])

    def read_text(self, path: str, encoding: str = "utf-8") -> str:
        data = self.read_bytes(path)
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            return data.decode("latin-1", errors="replace")

    def read_optional_text(self, path: str, encoding: str = "utf-8") -> str | None:
        if not self.exists(path):
            return None
        try:
            return self.read_text(path, encoding)
        except (KeyError, OSError, EOFError):
            return None

    def files_under(self, prefix: str = "") -> list[str]:
        normalized = _normalize_member_name(prefix) if prefix else None
        if prefix and normalized is None:
            return []
        needle = f"{normalized}/" if normalized else ""
        return sorted(name for name in self.members if name.startswith(needle))

    def dirs_under(self, prefix: str = "") -> list[str]:
        names = set()
        normalized = _normalize_member_name(prefix) if prefix else None
        if prefix and normalized is None:
            return []
        needle = f"{normalized}/" if normalized else ""
        for name in self.members:
            if not name.startswith(needle):
                continue
            remainder = name[len(needle) :]
            if "/" in remainder:
                names.add(remainder.split("/", 1)[0])
        return sorted(names)

    # -- ODB++ specific --------------------------------------------------
    @property
    def job_name(self) -> str:
        explicit = self.read_optional_text("misc/job_name")
        if explicit:
            return explicit.strip()
        if self.job_root:
            return PurePosixPath(self.job_root).name
        return Path(self.source).stem

    def step_names(self) -> list[str]:
        names = []
        for name in self.members:
            if not name.startswith("steps/"):
                continue
            parts = name.split("/")
            if len(parts) >= 3 and parts[1] and parts[1] != ".sum":
                names.append(parts[1])
        return sorted(set(names))

    def layer_names(self, step: str) -> list[str]:
        prefix = f"steps/{step}/layers/"
        names = set()
        for name in self.members:
            if name.startswith(prefix):
                remainder = name[len(prefix) :]
                if "/" in remainder:
                    names.add(remainder.split("/", 1)[0])
        return sorted(names)

    def layer_file(self, step: str, layer: str, filename: str) -> str | None:
        return self.find(f"steps/{step}/layers/{layer}/{filename}")

    def step_file(self, step: str, filename: str) -> str | None:
        return self.find(f"steps/{step}/{filename}")

    # -- optional materialization ---------------------------------------
    def extract_to(self, directory: str | os.PathLike[str]) -> Path:
        """Write all members below *directory* (safe, containment-checked).

        Normally unnecessary; provided for debugging, external tools and tests
        that explicitly want a temporary exploded job.
        """

        destination = Path(directory).resolve()
        destination.mkdir(parents=True, exist_ok=True)
        for name, data in self.members.items():
            target = (destination / name).resolve()
            try:
                target.relative_to(destination)
            except ValueError as exc:  # pragma: no cover - already validated
                raise ArchiveError(f"refusing to extract outside destination: {name}") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return destination


def _maybe_decompress(name: str, data: bytes) -> bytes:
    if data.startswith(b"\x1f\x8b") or name.lower().endswith(".gz"):
        try:
            return gzip.decompress(data)
        except (OSError, EOFError):
            return data
    return data


def open_archive(path: str | os.PathLike[str]) -> ArchiveView:
    """Open an exploded directory, zip, tar, tgz or tar.gz ODB++ job."""

    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"ODB++ path does not exist: {source}")
    warnings: list[str] = []
    all_members = _read_members(source, warnings)
    if not all_members:
        raise ArchiveError(f"no readable files in {source}")

    job_root = _find_job_root(all_members, warnings)
    if job_root:
        prefix = f"{job_root}/"
        rebased = {
            name[len(prefix) :]: data
            for name, data in all_members.items()
            if name.startswith(prefix)
        }
        dropped = len(all_members) - len(rebased)
        if dropped:
            warnings.append(f"ignored {dropped} file(s) outside job root {job_root!r}")
    else:
        rebased = all_members

    if not rebased:
        raise ArchiveError(f"no files under job root in {source}")
    return ArchiveView(
        source=str(source),
        job_root=job_root,
        members=rebased,
        warnings=warnings,
    )
