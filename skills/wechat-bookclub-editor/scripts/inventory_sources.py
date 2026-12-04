#!/usr/bin/env python3
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

TEXT_SUFFIXES = {".md", ".txt", ".srt", ".vtt"}
AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def kind(path: Path) -> str:
    if path.suffix.lower() in TEXT_SUFFIXES:
        return "transcript_or_note"
    if path.suffix.lower() in AUDIO_SUFFIXES:
        return "audio"
    return "other"


def sibling_texts(path: Path) -> list[str]:
    if not path.parent.exists():
        return []
    tokens = {x for x in path.stem.replace("《", "").replace("》", "").split("-") if len(x) >= 4}
    found = []
    for item in path.parent.iterdir():
        if not item.is_file() or item.suffix.lower() not in TEXT_SUFFIXES or item == path:
            continue
        if not tokens or any(token in item.stem for token in tokens):
            found.append(str(item.resolve()))
    return sorted(found)


def inspect(raw: str) -> dict:
    path = Path(raw).expanduser().resolve()
    record = {"path": str(path), "exists": path.exists()}
    if not path.exists() or not path.is_file():
        return record
    stat = path.stat()
    record.update({
        "kind": kind(path),
        "suffix": path.suffix.lower(),
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        "sha256": sha256(path),
        "sibling_text_candidates": sibling_texts(path),
    })
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description="Inventory book-club sources without modifying them.")
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--outputs", nargs="*", default=[], help="Optional generated deliverables to hash")
    parser.add_argument("--output", help="Optional JSON manifest path")
    args = parser.parse_args()
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": [inspect(x) for x in args.paths],
        "outputs": [inspect(x) for x in args.outputs],
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    tracked = payload["sources"] + payload["outputs"]
    return 0 if all(item["exists"] for item in tracked) else 2


if __name__ == "__main__":
    raise SystemExit(main())
