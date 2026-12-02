#!/usr/bin/env python3
"""Download PokéAPI data into a local cache of raw JSON responses.

This is step 1 of 2. Step 2 (scripts/build_pokeapi_db.py) turns the cache
into SQLite. The tools never call PokéAPI live (see SPEC.md, "Data access").

Usage:
    python scripts/download_pokeapi.py [--concurrency 5] [--cache-dir data/pokeapi/raw]

Files already in the cache are skipped, so an interrupted run can be resumed by
running the script again. To re-download everything, delete the cache folder.

Cache layout (one file per API response):
    _index/<resource>.json           the full list of entries for a resource
    <resource>/<id>.json             e.g. pokemon/25.json for /pokemon/25/
    pokemon-encounters/<id>.json     for /pokemon/25/encounters
    _failures.json                   requests that failed on the last run, if any
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import httpx

BASE_URL = "https://pokeapi.co/api/v2/"
API_PREFIX = "/api/v2/"
DEFAULT_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "pokeapi" / "raw"
USER_AGENT = "pokemon-guide-agent-downloader/0.1 (noncommercial class project)"

# Every entry of these resources is downloaded.
RESOURCES = [
    # Pokémon data
    "pokemon",
    "pokemon-species",
    "pokemon-form",
    "type",
    "ability",
    "stat",
    # Moves
    "move",
    "move-learn-method",
    "move-damage-class",
    # Evolution
    "evolution-chain",
    "evolution-trigger",
    # Encounters and places
    "encounter-method",
    "encounter-condition",
    "encounter-condition-value",
    "location",
    "location-area",
    "region",
    # Games
    "version",
    "version-group",
    "generation",
]

MAX_ATTEMPTS = 6
RETRY_STATUSES = {429, 500, 502, 503, 504}
REQUEST_TIMEOUT = 30.0


class RequestFailed(Exception):
    pass


def cache_path(cache_dir: Path, url: str) -> Path:
    """Map an API URL to its file in the cache."""
    path = urlparse(url).path
    if not path.startswith(API_PREFIX):
        raise ValueError(f"Not a PokéAPI v2 URL: {url}")
    parts = path[len(API_PREFIX):].strip("/").split("/")
    if len(parts) == 2:  # /pokemon/25/
        resource, ident = parts
        return cache_dir / resource / f"{ident}.json"
    if len(parts) == 3:  # /pokemon/25/encounters
        resource, ident, sub = parts
        return cache_dir / f"{resource}-{sub}" / f"{ident}.json"
    raise ValueError(f"Unexpected PokéAPI URL shape: {url}")


def write_json(path: Path, data: object) -> None:
    """Write atomically so an interrupted run never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class Downloader:
    def __init__(self, client: httpx.AsyncClient, cache_dir: Path, concurrency: int):
        self.client = client
        self.cache_dir = cache_dir
        self.semaphore = asyncio.Semaphore(concurrency)
        self.failures: dict[str, str] = {}

    async def get_json(self, url: str) -> object:
        """GET a URL, retrying on rate limits, server errors, and network errors."""
        delay = 1.0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            async with self.semaphore:
                try:
                    response = await self.client.get(url)
                except httpx.TransportError as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    retry_after = None
                else:
                    if response.status_code == 200:
                        return response.json()
                    if response.status_code not in RETRY_STATUSES:
                        raise RequestFailed(f"HTTP {response.status_code}")
                    error = f"HTTP {response.status_code}"
                    retry_after = response.headers.get("Retry-After")
            if attempt == MAX_ATTEMPTS:
                raise RequestFailed(f"{error} (gave up after {MAX_ATTEMPTS} attempts)")
            wait = float(retry_after) if retry_after and retry_after.isdigit() else delay
            await asyncio.sleep(wait)
            delay = min(delay * 2, 30.0)
        raise AssertionError("unreachable")

    async def fetch_index(self, resource: str) -> list[str]:
        """Return the detail URL of every entry of a resource, caching the list."""
        path = self.cache_dir / "_index" / f"{resource}.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            results: list[dict] = []
            url: str | None = f"{BASE_URL}{resource}/?limit=100000"
            while url:
                page = await self.get_json(url)
                results.extend(page["results"])
                url = page["next"]
            if len(results) != page["count"]:
                raise RequestFailed(
                    f"{resource} index has {len(results)} entries, expected {page['count']}"
                )
            data = {"count": len(results), "results": results}
            write_json(path, data)
        return [entry["url"] for entry in data["results"]]

    async def fetch(self, url: str, progress: Progress) -> None:
        """Download one URL into the cache unless it is already there."""
        path = cache_path(self.cache_dir, url)
        try:
            if not path.exists():
                write_json(path, await self.get_json(url))
        except (RequestFailed, ValueError) as exc:
            self.failures[url] = str(exc)
        progress.tick()

    async def fetch_all(self, label: str, urls: list[str]) -> None:
        progress = Progress(label, len(urls))
        await asyncio.gather(*(self.fetch(url, progress) for url in urls))


class Progress:
    def __init__(self, label: str, total: int):
        self.label = label
        self.total = total
        self.done = 0
        self.step = max(1, total // 20)  # print about every 5%
        print(f"{label}: {total} requests", flush=True)

    def tick(self) -> None:
        self.done += 1
        if self.done % self.step == 0 or self.done == self.total:
            print(f"  {self.label}: {self.done}/{self.total}", flush=True)


def referenced_item_urls(cache_dir: Path) -> list[str]:
    """Items named in evolution details (evolution stones, held items, ...).

    Only these items are downloaded, not all ~2,200, so evolution methods can
    show English item names.
    """
    urls: set[str] = set()

    def walk(node: dict) -> None:
        for detail in node["evolution_details"]:
            for key in ("item", "held_item"):
                if detail.get(key):
                    urls.add(detail[key]["url"])
        for child in node["evolves_to"]:
            walk(child)

    for path in sorted((cache_dir / "evolution-chain").glob("*.json")):
        walk(json.loads(path.read_text(encoding="utf-8"))["chain"])
    return sorted(urls)


async def run(cache_dir: Path, concurrency: int) -> int:
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT,
        limits=limits,
        follow_redirects=True,
    ) as client:
        downloader = Downloader(client, cache_dir, concurrency)

        # 1. The list of entries for each resource.
        print(f"Fetching indexes for {len(RESOURCES)} resources", flush=True)
        index_results = await asyncio.gather(
            *(downloader.fetch_index(r) for r in RESOURCES), return_exceptions=True
        )
        indexes: dict[str, list[str]] = {}
        for resource, result in zip(RESOURCES, index_results):
            if isinstance(result, BaseException):
                downloader.failures[f"{BASE_URL}{resource}/"] = str(result)
            else:
                indexes[resource] = result

        # 2. Every entry, plus each Pokémon's encounters.
        for resource, urls in indexes.items():
            await downloader.fetch_all(resource, urls)
        if "pokemon" in indexes:
            encounter_urls = [url.rstrip("/") + "/encounters" for url in indexes["pokemon"]]
            await downloader.fetch_all("pokemon-encounters", encounter_urls)

        # 3. Items that evolution chains refer to (needs step 2's chains).
        await downloader.fetch_all("item (from evolutions)", referenced_item_urls(cache_dir))

    failures_path = cache_dir / "_failures.json"
    if downloader.failures:
        write_json(failures_path, downloader.failures)
        print(f"\n{len(downloader.failures)} requests failed; see {failures_path}")
        for url, error in list(downloader.failures.items())[:10]:
            print(f"  {url}: {error}")
        print("Run the script again to retry them.")
        return 1
    failures_path.unlink(missing_ok=True)
    print(f"\nDone. Cache is complete in {cache_dir}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--concurrency", type=int, default=5, help="requests in flight at once (default: 5)"
    )
    parser.add_argument(
        "--cache-dir", type=Path, default=DEFAULT_CACHE_DIR,
        help=f"where to save raw responses (default: {DEFAULT_CACHE_DIR})",
    )
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    return asyncio.run(run(args.cache_dir, args.concurrency))


if __name__ == "__main__":
    sys.exit(main())
