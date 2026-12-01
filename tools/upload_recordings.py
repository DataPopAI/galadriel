"""Copy finished recordings off the server to Supabase Storage over its S3 API (BUILD_PLAN 4.4).

    tools/upload_recordings.py              # every finished session not yet uploaded
    tools/upload_recordings.py 2026-12-02   # one session, even if already uploaded

A session is finished once its manifest.json exists (the recorder writes it last). Each file goes to
s3://$RECORDINGS_S3_BUCKET/recordings/<date>/<file> with its sha256 in the object metadata; after the
upload the object is read back with HEAD and its size and sha256 must match the local file. Only when
every file of the session matches is <session>/.uploaded.json written. Local files are never deleted:
removing them stays a manual, approved step.

Env (in /etc/galadriel/env): RECORDINGS_S3_ENDPOINT, RECORDINGS_S3_REGION, RECORDINGS_S3_BUCKET,
RECORDINGS_S3_KEY_ID, RECORDINGS_S3_SECRET. Supabase needs path-style addressing.

Supabase's Free plan caps one object at 50 MB; a full session's tbt.galrec is larger, so the upload of
that file fails with EntityTooLarge until the project is on Pro (and its global file-size limit is
raised in Storage settings). The error says so instead of failing silently.

Exit codes: 0 all uploaded or nothing to do, 1 an upload or verification failed, 2 env missing.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import boto3
from botocore.config import Config

from engine.plumbing.paths import recordings_dir

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

MARKER = ".uploaded.json"
MANIFEST = "manifest.json"
PREFIX = "recordings"
ENV = (
    "RECORDINGS_S3_ENDPOINT",
    "RECORDINGS_S3_REGION",
    "RECORDINGS_S3_BUCKET",
    "RECORDINGS_S3_KEY_ID",
    "RECORDINGS_S3_SECRET",
)
FREE_PLAN_MAX_BYTES = 50 * 1024 * 1024
CHUNK = 8 * 1024 * 1024


class UploadError(RuntimeError):
    pass


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def session_files(session: Path) -> list[Path]:
    """Every regular file of the session except our own marker, sorted for a stable order."""
    return sorted(p for p in session.iterdir() if p.is_file() and p.name != MARKER)


def pending(root: Path) -> list[Path]:
    """Finished sessions (manifest present) without a marker, oldest first."""
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if not d.is_dir():
            continue
        try:
            dt.date.fromisoformat(d.name)
        except ValueError:
            continue
        if (d / MANIFEST).exists() and not (d / MARKER).exists():
            out.append(d)
    return out


def _too_large_hint(size: int) -> str:
    if size <= FREE_PLAN_MAX_BYTES:
        return ""
    return (
        f" ({size / 1048576:.0f} MB is over the Supabase Free plan's 50 MB per-object limit:"
        " the project must be on Pro with the Storage file-size limit raised)"
    )


def upload_session(client: S3Client, bucket: str, session: Path) -> dict[str, Any]:
    """Upload and verify every file; write the marker only when all match. Returns the marker record."""
    files = []
    for p in session_files(session):
        size = p.stat().st_size
        digest = sha256_of(p)
        key = f"{PREFIX}/{session.name}/{p.name}"
        try:
            client.upload_file(str(p), bucket, key, ExtraArgs={"Metadata": {"sha256": digest}})
        except Exception as e:  # boto3 raises several unrelated classes here
            raise UploadError(f"{key}: upload failed: {e}{_too_large_hint(size)}") from e
        head = client.head_object(Bucket=bucket, Key=key)
        got_size = head.get("ContentLength")
        got_sha = head.get("Metadata", {}).get("sha256")
        if got_size != size or got_sha != digest:
            raise UploadError(f"{key}: verification failed (size {got_size} vs {size}, sha256 {got_sha} vs {digest})")
        files.append({"name": p.name, "key": key, "bytes": size, "sha256": digest})
    record = {
        "session": session.name,
        "bucket": bucket,
        "uploaded_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "files": files,
    }
    tmp = session / (MARKER + ".tmp")
    tmp.write_text(json.dumps(record, indent=2) + "\n")
    tmp.replace(session / MARKER)
    return record


def make_client(env: dict[str, str]) -> S3Client:
    return boto3.client(
        "s3",
        endpoint_url=env["RECORDINGS_S3_ENDPOINT"],
        region_name=env["RECORDINGS_S3_REGION"],
        aws_access_key_id=env["RECORDINGS_S3_KEY_ID"],
        aws_secret_access_key=env["RECORDINGS_S3_SECRET"],
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 5, "mode": "standard"}),
    )


def run(client: S3Client, bucket: str, sessions: Iterable[Path]) -> tuple[list[dict[str, Any]], list[str]]:
    done, errors = [], []
    for s in sessions:
        try:
            done.append(upload_session(client, bucket, s))
        except UploadError as e:
            errors.append(str(e))
    return done, errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dates", nargs="*", help="YYYY-MM-DD sessions; default: every finished session not yet uploaded")
    a = ap.parse_args()
    missing = [k for k in ENV if not os.environ.get(k)]
    if missing:
        print(f"upload_recordings: missing {', '.join(missing)} in /etc/galadriel/env", file=sys.stderr)
        return 2
    env = {k: os.environ[k] for k in ENV}
    root = recordings_dir()
    if a.dates:
        sessions = [root / d for d in a.dates]
        absent = [s.name for s in sessions if not (s / MANIFEST).exists()]
        if absent:
            print(f"upload_recordings: no finished session for {', '.join(absent)}", file=sys.stderr)
            return 1
    else:
        sessions = pending(root)
    done, errors = run(make_client(env), env["RECORDINGS_S3_BUCKET"], sessions)
    summary = {
        "uploaded": [{"session": r["session"], "bytes": sum(f["bytes"] for f in r["files"])} for r in done],
        "errors": errors,
    }
    print(json.dumps(summary, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
