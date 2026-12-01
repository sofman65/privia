"""
Corpus tools.

    python -m app.cli.corpus fetch                      # download + verify checksums
    python -m app.cli.corpus ingest --email you@x.com   # register files for that user's organization
        [--create-user --password ...]                  # create the user (and org) if missing

``ingest`` only registers documents (status ``pending``); a running worker
(``python -m app.worker``) processes them.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

import httpx
from sqlalchemy import select

from app.core.database import SessionLocal, engine
from app.core.security import hash_password
from app.models.organization import Organization
from app.models.user import User
from app.services.documents import DocumentMetadata, register_document

BACKEND_DIR = Path(__file__).resolve().parents[2]
MANIFEST = BACKEND_DIR / "corpus" / "manifest.json"
DEFAULT_DIR = BACKEND_DIR / "corpus" / "files"


def load_manifest() -> list[dict]:
    return json.loads(MANIFEST.read_text())["documents"]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(directory: Path) -> int:
    directory.mkdir(parents=True, exist_ok=True)
    failures = 0
    with httpx.Client(follow_redirects=True, timeout=120, headers={"User-Agent": "privia-corpus-fetch"}) as client:
        for entry in load_manifest():
            target = directory / entry["filename"]
            if target.exists() and _sha256(target) == entry["sha256"]:
                print(f"ok      {entry['id']:<14} {target.name} (cached)")
                continue
            print(f"fetch   {entry['id']:<14} {entry['fetch_url']}")
            res = client.get(entry["fetch_url"], headers={"Accept": entry["accept"], "Accept-Language": "eng"})
            res.raise_for_status()
            digest = hashlib.sha256(res.content).hexdigest()
            if digest != entry["sha256"]:
                failures += 1
                print(
                    f"MISMATCH {entry['id']}: got sha256 {digest}, manifest has {entry['sha256']}.\n"
                    "         The publisher changed the file. Check it, then update the manifest.",
                    file=sys.stderr,
                )
                continue
            target.write_bytes(res.content)
            print(f"ok      {entry['id']:<14} {target.name} ({len(res.content):,} bytes)")
    return failures


async def ingest(directory: Path, email: str, create_user: bool, password: str | None) -> int:
    async with SessionLocal() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user is None:
            if not create_user:
                print(f"No user {email}; sign up first or pass --create-user", file=sys.stderr)
                return 1
            org = Organization(name=f"{email}'s workspace")
            user = User(email=email, full_name=None, password_hash=hash_password(password) if password else "", organization=org)
            db.add_all([org, user])
            await db.commit()
            print(f"created user {email} (organization {user.organization_id})")

        missing = 0
        for entry in load_manifest():
            path = directory / entry["filename"]
            if not path.exists():
                print(f"missing {entry['id']}: run `python -m app.cli.corpus fetch` first", file=sys.stderr)
                missing += 1
                continue
            doc, created = await register_document(
                db,
                organization_id=user.organization_id,
                uploaded_by=user.id,
                filename=entry["filename"],
                content_type=entry["accept"],
                data=path.read_bytes(),
                metadata=DocumentMetadata(
                    title=entry["title"],
                    doc_type=entry["doc_type"],
                    company=entry.get("company"),
                    period=entry.get("period"),
                    source_url=entry.get("source_url"),
                ),
            )
            print(f"{'queued ' if created else 'exists '} {entry['id']:<14} {doc.id} ({doc.status})")
    await engine.dispose()
    return 1 if missing else 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli.corpus")
    sub = parser.add_subparsers(dest="command", required=True)
    p_fetch = sub.add_parser("fetch", help="download corpus files and verify checksums")
    p_fetch.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    p_ingest = sub.add_parser("ingest", help="register corpus files for a user's organization")
    p_ingest.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    p_ingest.add_argument("--email", required=True)
    p_ingest.add_argument("--create-user", action="store_true")
    p_ingest.add_argument("--password")
    args = parser.parse_args()

    if args.command == "fetch":
        sys.exit(1 if fetch(args.dir) else 0)
    sys.exit(asyncio.run(ingest(args.dir, args.email, args.create_user, args.password)))


if __name__ == "__main__":
    main()
