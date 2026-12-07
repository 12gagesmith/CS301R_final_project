#!/usr/bin/env python3
"""Compare embeddings-only and hybrid walkthrough search on the search cases.

Each case in scripts/search_cases.json is a query, a game, and the section IDs
that count as a hit. For each method this prints the rank (1-5) of the first
hit in the top 5, or "-" if there is none, and the number of cases with a hit.
Needs the built store and OPENAI_API_KEY; the queries are embedded in one call.

    .venv/bin/python scripts/compare_search.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokeguide.guide import METHODS, RESULT_COUNT, GuideStore, embed_openai  # noqa: E402

CASES_FILE = Path(__file__).with_name("search_cases.json")


def load_cases() -> list[dict]:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))


def hit_rank(store: GuideStore, case: dict, vector, method: str) -> int | None:
    """The rank of the first expected section in the top 5, or None."""
    results = store.search(case["query"], vector, case["game"], method=method)
    for rank, result in enumerate(results, start=1):
        if result.chunk.id in case["expected"]:
            return rank
    return None


def compare(store: GuideStore, cases: list[dict], vectors) -> dict[str, list[int | None]]:
    """For each method, the hit rank of every case."""
    return {
        method: [hit_rank(store, case, vector, method) for case, vector in zip(cases, vectors)]
        for method in METHODS
    }


def main() -> int:
    store = GuideStore()
    cases = load_cases()
    vectors = embed_openai([case["query"] for case in cases], store.model)
    ranks = compare(store, cases, vectors)

    order = ("embeddings", "hybrid")
    labels = [f"{c['query']} ({c['game']})" + (" [known miss]" if "known_miss" in c else "") for c in cases]
    width = max(map(len, labels))
    print(f"{'case':<{width}}  " + "  ".join(f"{m:>10}" for m in order))
    for i, label in enumerate(labels):
        cells = "  ".join(f"{ranks[m][i] or '-':>10}" for m in order)
        print(f"{label:<{width}}  {cells}")
    totals = "  ".join(f"{f'{sum(r is not None for r in ranks[m])}/{len(cases)}':>10}" for m in order)
    print(f"{f'hits in top {RESULT_COUNT}':<{width}}  {totals}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
