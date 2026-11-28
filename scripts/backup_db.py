"""
scripts/backup_db.py — Nightly MongoDB backup to its own private R2 bucket.

Why: MongoDB Atlas free tier (M0) keeps NO backups. One wrong command, a bug or
a hacked login and the data is gone for good. This copies every collection of
the app database into one compressed file and uploads it to a SEPARATE R2
bucket (not the media bucket), then deletes backups older than the keep window.

What it writes:  db/<database>/<YYYY-MM-DD_HHMM>.tar.gz
  inside: manifest.json (time, database, counts) + one <collection>.jsonl per
  collection, MongoDB Extended JSON (canonical), so ObjectIds and dates come
  back exactly. Restore with scripts/restore_db.py.

Settings (server .env):
  BACKUP_R2_BUCKET            e.g. nutriblend-backups   (must NOT be the media bucket)
  BACKUP_R2_ACCESS_KEY_ID     key limited to that bucket
  BACKUP_R2_SECRET_ACCESS_KEY
  BACKUP_KEEP_DAYS            default 30
  (R2_ACCOUNT_ID / R2_ENDPOINT_URL and MONGO_URI / MONGO_DB_NAME are reused.)

Run (server, from ~/nutriblend — scripts/ is not baked into the image):
  docker compose run --rm -T -v "$PWD/scripts:/srv/scripts:ro" api python scripts/backup_db.py
Add --dry-run to only print what would be backed up.
"""

import io
import json
import os
import sys
import tarfile
from datetime import datetime, timedelta, timezone

import boto3
import certifi
from bson import json_util
from pymongo import MongoClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.core.config import settings  # noqa: E402


def _need(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"ERROR: {name} is not set in .env")
    return value


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    bucket = _need("BACKUP_R2_BUCKET")
    if bucket == settings.R2_BUCKET:
        sys.exit("ERROR: BACKUP_R2_BUCKET must be a separate bucket, not the media bucket")
    keep_days = int(os.environ.get("BACKUP_KEEP_DAYS", "30"))

    now = datetime.now(timezone.utc)
    client = MongoClient(settings.MONGO_URI, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=20000)
    db = client[settings.MONGO_DB_NAME]

    counts: dict[str, int] = {}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in sorted(db.list_collection_names()):
            lines = [json_util.dumps(doc, json_options=json_util.CANONICAL_JSON_OPTIONS) for doc in db[name].find()]
            counts[name] = len(lines)
            data = ("\n".join(lines) + ("\n" if lines else "")).encode()
            info = tarfile.TarInfo(f"{name}.jsonl")
            info.size = len(data)
            info.mtime = int(now.timestamp())
            tar.addfile(info, io.BytesIO(data))
        manifest = json.dumps({
            "created_at": now.isoformat(),
            "database": settings.MONGO_DB_NAME,
            "host": settings.MONGO_URI.split("@")[-1].split("/")[0],
            "counts": counts,
            "format": "mongodb-extended-json-canonical/jsonl",
        }, indent=2).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(manifest)
        info.mtime = int(now.timestamp())
        tar.addfile(info, io.BytesIO(manifest))
    body = buf.getvalue()

    key = f"db/{settings.MONGO_DB_NAME}/{now.strftime('%Y-%m-%d_%H%M')}.tar.gz"
    total = sum(counts.values())
    print(f"backup: {len(counts)} collections, {total} documents, {len(body)/1e3:.1f} KB -> {bucket}/{key}")
    for name, n in counts.items():
        print(f"  {name:22} {n}")
    if dry_run:
        print("dry run: nothing uploaded")
        return

    endpoint = settings.R2_ENDPOINT_URL or f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
    s3 = boto3.client(
        "s3", endpoint_url=endpoint, region_name="auto",
        aws_access_key_id=_need("BACKUP_R2_ACCESS_KEY_ID"),
        aws_secret_access_key=_need("BACKUP_R2_SECRET_ACCESS_KEY"),
    )
    s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/gzip")
    stored = s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
    if stored != len(body):
        sys.exit(f"ERROR: uploaded size {stored} != {len(body)}")
    print("uploaded OK")

    cutoff = now - timedelta(days=keep_days)
    removed = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"db/{settings.MONGO_DB_NAME}/"):
        for obj in page.get("Contents", []):
            if obj["LastModified"] < cutoff and obj["Key"] != key:
                s3.delete_object(Bucket=bucket, Key=obj["Key"])
                removed += 1
    print(f"old backups removed (older than {keep_days} days): {removed}")


if __name__ == "__main__":
    main()
