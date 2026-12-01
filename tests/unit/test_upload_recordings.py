"""Off-server recording copy: verification, marker, never deleting locally."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tools import upload_recordings as up


class FakeS3:
    def __init__(self, corrupt: str | None = None, fail: str | None = None) -> None:
        self.objects: dict[str, tuple[int, dict[str, str]]] = {}
        self.corrupt = corrupt
        self.fail = fail

    def upload_file(self, path: str, bucket: str, key: str, ExtraArgs: dict[str, Any]) -> None:  # noqa: N803
        if self.fail and key.endswith(self.fail):
            raise RuntimeError("EntityTooLarge")
        meta = dict(ExtraArgs["Metadata"])
        if self.corrupt and key.endswith(self.corrupt):
            meta["sha256"] = "0" * 64
        self.objects[f"{bucket}/{key}"] = (Path(path).stat().st_size, meta)

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        size, meta = self.objects[f"{Bucket}/{Key}"]
        return {"ContentLength": size, "Metadata": meta}


def _session(root: Path, name: str, finished: bool = True) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "tbt.galrec").write_bytes(b"x" * 1000)
    (d / "data.galrec").write_bytes(b"y" * 10)
    if finished:
        (d / "manifest.json").write_text("{}")
    return d


def test_pending_skips_unfinished_uploaded_and_non_dates(tmp_path: Path) -> None:
    a = _session(tmp_path, "2026-12-01")
    _session(tmp_path, "2026-12-02", finished=False)  # recorder still running
    b = _session(tmp_path, "2026-11-30")
    (b / up.MARKER).write_text("{}")
    (tmp_path / "scratch").mkdir()
    assert up.pending(tmp_path) == [a]


def test_upload_verifies_and_marks_without_deleting(tmp_path: Path) -> None:
    s = _session(tmp_path, "2026-12-01")
    s3 = FakeS3()
    done, errors = up.run(s3, "rec", [s])  # type: ignore[arg-type]
    assert errors == []
    marker = json.loads((s / up.MARKER).read_text())
    names = {f["name"]: f for f in marker["files"]}
    assert set(names) == {"tbt.galrec", "data.galrec", "manifest.json"}
    assert names["tbt.galrec"]["sha256"] == hashlib.sha256(b"x" * 1000).hexdigest()
    assert names["tbt.galrec"]["key"] == "recordings/2026-12-01/tbt.galrec"
    assert (s / "tbt.galrec").exists()  # local copy kept
    assert up.pending(tmp_path) == []
    assert done[0]["session"] == "2026-12-01"


@pytest.mark.parametrize("kw", [{"corrupt": "data.galrec"}, {"fail": "tbt.galrec"}])
def test_a_mismatch_or_failure_leaves_no_marker(tmp_path: Path, kw: dict[str, str]) -> None:
    s = _session(tmp_path, "2026-12-01")
    _, errors = up.run(FakeS3(**kw), "rec", [s])  # type: ignore[arg-type]
    assert len(errors) == 1
    assert not (s / up.MARKER).exists()
    assert up.pending(tmp_path) == [s]  # retried next run


def test_oversize_failure_names_the_plan_limit(tmp_path: Path) -> None:
    assert "50 MB" in up._too_large_hint(up.FREE_PLAN_MAX_BYTES + 1)
    assert up._too_large_hint(10) == ""
