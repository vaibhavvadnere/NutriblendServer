"""
scripts/restore_db.py — Put a backup made by scripts/backup_db.py back into MongoDB.

  List backups:   ... python scripts/restore_db.py --list
  Restore:        ... python scripts/restore_db.py <key-or-"latest"> --yes-restore-into <database>

Safety:
  * --yes-restore-into must name the database in MONGO_DB_NAME exactly.
  * Refuses if any collection in the backup already has documents in the
    target database (restore into an empty database). Add --drop to replace
    those collections instead — that deletes what is there now.
  * After restoring, restart the api (docker compose up -d --force-recreate api)
    so it recreates its indexes.

Run (server, from ~/nutriblend):
  docker compose run --rm -T -v "$PWD/scripts:/srv/scripts:ro" api python scripts/restore_db.py --list
"""

import io
import json
import os
import sys
import tarfile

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


def _s3():
    endpoint = settings.R2_ENDPOINT_URL or f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
    return boto3.client(
        "s3", endpoint_url=endpoint, region_name="auto",
        aws_access_key_id=_need("BACKUP_R2_ACCESS_KEY_ID"),
        aws_secret_access_key=_need("BACKUP_R2_SECRET_ACCESS_KEY"),
    )


def _keys(s3, bucket: str) -> list[dict]:
    out = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"db/{settings.MONGO_DB_NAME}/"):
        out.extend(page.get("Contents", []))
    return sorted(out, key=lambda o: o["Key"])


def main() -> None:
    args = sys.argv[1:]
    bucket = _need("BACKUP_R2_BUCKET")
    s3 = _s3()
    if not args or args[0] == "--list":
        for o in _keys(s3, bucket):
            print(f"{o['Key']}   {o['Size']/1e3:.1f} KB   {o['LastModified']:%Y-%m-%d %H:%M} UTC")
        return

    key = args[0]
    if key == "latest":
        found = _keys(s3, bucket)
        if not found:
            sys.exit("no backups found")
        key = found[-1]["Key"]
    if "--yes-restore-into" not in args:
        sys.exit("ERROR: add --yes-restore-into <database name> to confirm")
    target = args[args.index("--yes-restore-into") + 1] if args.index("--yes-restore-into") + 1 < len(args) else ""
    if target != settings.MONGO_DB_NAME:
        sys.exit(f"ERROR: --yes-restore-into must be exactly '{settings.MONGO_DB_NAME}'")
    drop = "--drop" in args

    body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    client = MongoClient(settings.MONGO_URI, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=20000)
    db = client[settings.MONGO_DB_NAME]
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as tar:
        manifest = json.loads(tar.extractfile("manifest.json").read())
        print(f"restoring {key} (made {manifest['created_at']}) into {db.name}")
        names = [m.name[:-6] for m in tar.getmembers() if m.name.endswith(".jsonl")]
        busy = [n for n in names if db[n].estimated_document_count() > 0]
        if busy and not drop:
            sys.exit(f"ERROR: these collections are not empty: {busy}. Add --drop to replace them.")
        for name in names:
            raw = tar.extractfile(f"{name}.jsonl").read().decode()
            docs = [json_util.loads(line) for line in raw.splitlines() if line.strip()]
            if drop:
                db[name].drop()
            if docs:
                db[name].insert_many(docs, ordered=False)
            print(f"  {name:22} {len(docs)}")
    print("done. Now restart the api so it recreates indexes.")


if __name__ == "__main__":
    main()
