"""Archive handling: exploded dirs, zip/tgz, job-root discovery and safety."""

from __future__ import annotations

import tarfile
import zipfile

import pytest

from openemc.odb import load
from openemc.odb.archive import ArchiveError, open_archive
from tests.odb.conftest import write_job


def test_exploded_zip_and_tgz_are_equivalent(job_factory) -> None:
    exploded = job_factory(name="a")
    zipped = job_factory(packaging="zip", name="b")
    tgz = job_factory(packaging="tgz", name="c")

    boards = [load(path) for path in (exploded, zipped, tgz)]
    for board in boards:
        assert board.step == "PCB"
        assert len(board.stackup) == 6
        assert board.outline is not None
        assert board.net("GND") is not None
        assert board.components[0].refdes == "R1"
    assert boards[0].bounds == boards[1].bounds == boards[2].bounds


def test_nested_job_root_is_found(job_factory) -> None:
    # tgz_job puts everything below "job/", which open_archive must strip.
    path = job_factory(packaging="tgz")
    archive = open_archive(path)
    assert archive.job_root == "job"
    assert archive.exists("matrix/matrix")
    assert "steps/pcb/layers/f.cu/features" in archive.members


def test_matrix_dat_alias(tmp_path) -> None:
    files = {"steps/pcb/stephdr": "UNITS=MM\n"}
    root = write_job(tmp_path / "job", files=files)
    (root / "matrix" / "matrix").rename(root / "matrix" / "matrix.dat")
    archive = open_archive(root)
    assert archive.exists("matrix/matrix.dat")
    board = load(root)
    assert len(board.stackup) == 6


def test_zip_path_traversal_members_are_skipped(tmp_path) -> None:
    job = write_job(tmp_path / "job")
    archive_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        for path in job.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(job).as_posix())
        archive.writestr("../evil.txt", "owned")
        archive.writestr("/absolute.txt", "owned")
        archive.writestr("steps/../../escape.txt", "owned")
    view = open_archive(archive_path)
    assert not any("evil" in name or "absolute" in name for name in view.members)
    assert all(".." not in name for name in view.members)
    assert any("unsafe" in warning for warning in view.warnings)


def test_tar_links_are_skipped(tmp_path) -> None:
    job = write_job(tmp_path / "job")
    archive_path = tmp_path / "evil.tgz"
    with tarfile.open(archive_path, "w:gz") as archive:
        for path in job.rglob("*"):
            if path.is_file():
                archive.add(path, arcname=f"job/{path.relative_to(job).as_posix()}")
        link = tarfile.TarInfo("job/passwd")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        archive.addfile(link)
    view = open_archive(archive_path)
    assert not view.exists("passwd")
    assert any("link" in warning for warning in view.warnings)


def test_extract_to_is_contained(job, tmp_path) -> None:
    view = open_archive(job)
    destination = view.extract_to(tmp_path / "extracted")
    assert (destination / "matrix" / "matrix").is_file()
    assert (destination / "steps" / "pcb" / "profile").is_file()


def test_nonexistent_path_is_fatal(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        open_archive(tmp_path / "missing.zip")
    with pytest.raises(FileNotFoundError):
        load(tmp_path / "missing.zip")


def test_invalid_archive_returns_diagnostic_board(tmp_path) -> None:
    path = tmp_path / "broken.zip"
    path.write_bytes(b"not a zip")
    board = load(path)
    assert board.warnings
    assert board.stackup == []


def test_empty_directory_is_an_archive_error(tmp_path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ArchiveError):
        open_archive(empty)
