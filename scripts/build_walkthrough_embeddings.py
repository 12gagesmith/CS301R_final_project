#!/usr/bin/env python3
"""Build the walkthrough store that search_guide searches.

Reads data/bulbapedia/chunks.jsonl (written by build_walkthrough_chunks.py),
embeds every chunk with the OpenAI API, and writes
data/bulbapedia/walkthroughs.sqlite: the chunks, their embeddings, and an
FTS5 keyword index of the same text. Needs OPENAI_API_KEY in .env. The whole
walkthrough text is about 52K tokens, so a build costs well under a cent.

Usage:
    python scripts/build_walkthrough_embeddings.py [--chunks data/bulbapedia/chunks.jsonl] [--out data/bulbapedia/walkthroughs.sqlite]

The store is rebuilt from scratch on every run. It is written to a temporary
file first, so a failed build leaves the previous store alone. It is
gitignored; chunks.jsonl is the committed record of the text.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

from pokeguide.guide import (  # noqa: E402
    EMBEDDING_MODEL,
    SCHEMA,
    STORE_PATH,
    Embedder,
    embed_openai,
    fill_keyword_index,
    pack,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CHUNKS = ROOT / "data" / "bulbapedia" / "chunks.jsonl"


def read_chunks(path: Path) -> list[dict]:
    chunks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not chunks:
        raise SystemExit(f"{path} has no chunks. Run scripts/build_walkthrough_chunks.py first.")
    return chunks


def build_store(chunks: list[dict], out: Path, embed: Embedder = embed_openai, model: str = EMBEDDING_MODEL) -> None:
    """Embed the chunks and write the store to out, replacing any earlier one."""
    vectors = embed([chunk["text"] for chunk in chunks], model)
    if len(vectors) != len(chunks):
        raise RuntimeError(f"Got {len(vectors)} embeddings for {len(chunks)} chunks.")

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    connection = sqlite3.connect(tmp)
    try:
        connection.executescript(SCHEMA)
        connection.executemany(
            "INSERT INTO chunk (id, game, page, revision, headings, text, embedding) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (c["id"], c["game"], c["page"], c["revision"],
                 json.dumps(c["headings"], ensure_ascii=False), c["text"], pack(v))
                for c, v in zip(chunks, vectors)
            ],
        )
        fill_keyword_index(connection)
        connection.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", [
            ("model", model),
            ("dimensions", str(len(vectors[0]))),
            ("built_at", datetime.now(timezone.utc).isoformat(timespec="seconds")),
        ])
        connection.commit()
    finally:
        connection.close()
    os.replace(tmp, out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--chunks", type=Path, default=DEFAULT_CHUNKS)
    parser.add_argument("--out", type=Path, default=STORE_PATH)
    args = parser.parse_args(argv)

    chunks = read_chunks(args.chunks)
    load_dotenv(ROOT / ".env")
    if not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("OPENAI_API_KEY isn't set. Copy .env.example to .env and add your key.")
    print(f"Embedding {len(chunks)} chunks with {EMBEDDING_MODEL}...")
    build_store(chunks, args.out)
    games = Counter(chunk["game"] for chunk in chunks)
    size = args.out.stat().st_size / 1_000_000
    print(f"Wrote {args.out} ({size:.1f} MB): " + ", ".join(f"{game} {n}" for game, n in games.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
