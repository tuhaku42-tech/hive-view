#!/usr/bin/env python3
"""IIIF manuscript harvester.

Discovers manifests from IIIF collections (Presentation API v2 or v3) or from a
seed list, extracts catalogue metadata, page (canvas) counts and image-service
URLs, and stores everything in SQLite with de-duplication so runs can resume.
Optionally downloads small page images through the IIIF Image API.

Polite by default: one request per --delay seconds, an identifying User-Agent,
and no request is repeated for a manifest already stored.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

import requests

UA = "iiif-harvester/1.0 (portfolio demo; polite crawler)"


def _label(value) -> str:
    """Flatten IIIF v2/v3 label/value structures into plain text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " | ".join(_label(v) for v in value if v is not None)
    if isinstance(value, dict):
        if "@value" in value:
            return str(value["@value"])
        # v3 language map: {"en": ["..."], "none": ["..."]}
        parts = []
        for v in value.values():
            parts.append(_label(v))
        return " | ".join(p for p in parts if p)
    return str(value)


@dataclass
class Page:
    index: int
    label: str
    width: int | None
    height: int | None
    image_service: str | None


@dataclass
class Manuscript:
    manifest_id: str
    label: str
    metadata: dict = field(default_factory=dict)
    pages: list[Page] = field(default_factory=list)

    @property
    def key(self) -> str:
        return hashlib.sha1(self.manifest_id.encode()).hexdigest()[:16]


def parse_manifest(doc: dict) -> Manuscript:
    """Parse a IIIF Presentation v2 or v3 manifest into a Manuscript."""
    mid = doc.get("@id") or doc.get("id") or ""
    ms = Manuscript(manifest_id=mid, label=_label(doc.get("label")))
    for entry in doc.get("metadata", []) or []:
        k = _label(entry.get("label")).strip()
        v = _label(entry.get("value")).strip()
        if k:
            ms.metadata[k] = (ms.metadata[k] + " | " + v) if k in ms.metadata else v
    canvases = []
    if "sequences" in doc:  # v2
        for seq in doc.get("sequences", []):
            canvases.extend(seq.get("canvases", []))
    else:  # v3
        canvases = [c for c in doc.get("items", []) if c.get("type") == "Canvas"]
    for i, c in enumerate(canvases, 1):
        service = None
        if "images" in c:  # v2
            for img in c.get("images", []):
                svc = (img.get("resource") or {}).get("service")
                if isinstance(svc, list):
                    svc = svc[0] if svc else None
                if svc:
                    service = svc.get("@id") or svc.get("id")
                    break
        else:  # v3
            for ap in c.get("items", []):
                for anno in ap.get("items", []):
                    body = anno.get("body") or {}
                    svcs = body.get("service") or []
                    if isinstance(svcs, dict):
                        svcs = [svcs]
                    if svcs:
                        service = svcs[0].get("@id") or svcs[0].get("id")
                        break
        ms.pages.append(Page(i, _label(c.get("label")), c.get("width"), c.get("height"), service))
    return ms


def collection_children(doc: dict) -> tuple[list[str], list[str]]:
    """Return (sub_collection_urls, manifest_urls) for a v2 or v3 collection."""
    subs, mans = [], []
    for c in doc.get("collections", []) or []:
        subs.append(c.get("@id"))
    for m in doc.get("manifests", []) or []:
        mans.append(m.get("@id"))
    for item in (doc.get("items", []) or []) + (doc.get("members", []) or []):
        t = item.get("type") or item.get("@type") or ""
        u = item.get("id") or item.get("@id")
        if "Collection" in t:
            subs.append(u)
        elif "Manifest" in t:
            mans.append(u)
    return [s for s in subs if s], [m for m in mans if m]


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS manuscripts(
              key TEXT PRIMARY KEY, manifest_id TEXT UNIQUE, label TEXT,
              metadata_json TEXT, page_count INTEGER, harvested_at TEXT);
            CREATE TABLE IF NOT EXISTS pages(
              key TEXT, idx INTEGER, label TEXT, width INTEGER, height INTEGER,
              image_service TEXT, PRIMARY KEY(key, idx));
            CREATE TABLE IF NOT EXISTS errors(url TEXT, error TEXT, at TEXT);
            """
        )

    def has(self, manifest_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM manuscripts WHERE manifest_id=?", (manifest_id,)).fetchone() is not None

    def save(self, ms: Manuscript) -> None:
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.db.execute(
            "INSERT OR REPLACE INTO manuscripts VALUES(?,?,?,?,?,?)",
            (ms.key, ms.manifest_id, ms.label, json.dumps(ms.metadata, ensure_ascii=False), len(ms.pages), now),
        )
        self.db.executemany(
            "INSERT OR REPLACE INTO pages VALUES(?,?,?,?,?,?)",
            [(ms.key, p.index, p.label, p.width, p.height, p.image_service) for p in ms.pages],
        )
        self.db.commit()

    def error(self, url: str, err: str) -> None:
        self.db.execute("INSERT INTO errors VALUES(?,?,?)", (url, err[:500], time.strftime("%Y-%m-%dT%H:%M:%S%z")))
        self.db.commit()

    def export(self, csv_path: Path, json_path: Path) -> int:
        rows = self.db.execute(
            "SELECT key, manifest_id, label, metadata_json, page_count, harvested_at FROM manuscripts ORDER BY label"
        ).fetchall()
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["key", "manifest_id", "label", "page_count", "language", "date", "title", "harvested_at"])
            for k, mid, label, mj, pc, at in rows:
                md = json.loads(mj)
                lang = next((v for kk, v in md.items() if "lang" in kk.lower()), "")
                date = next((v for kk, v in md.items() if "date" in kk.lower()), "")
                title = md.get("Title", "")
                w.writerow([k, mid, label, pc, lang, date, title, at])
        data = [
            {"key": k, "manifest_id": mid, "label": label, "metadata": json.loads(mj), "page_count": pc}
            for k, mid, label, mj, pc, _ in rows
        ]
        json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return len(rows)


class Harvester:
    def __init__(self, store: Store, delay: float = 1.0, session: requests.Session | None = None):
        self.store = store
        self.delay = delay
        self.s = session or requests.Session()
        self.s.headers["User-Agent"] = UA
        self._last = 0.0

    def get_json(self, url: str) -> dict:
        wait = self.delay - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            try:
                r = self.s.get(url, timeout=60)
                self._last = time.time()
                if r.status_code in (429, 503):
                    time.sleep(5 * (attempt + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except (requests.RequestException, ValueError) as e:
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))
        raise RuntimeError("unreachable")

    def discover(self, collection_url: str, limit: int) -> Iterator[str]:
        queue, seen, found = [collection_url], set(), 0
        while queue and found < limit:
            url = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            try:
                doc = self.get_json(url)
            except Exception as e:  # noqa: BLE001
                self.store.error(url, repr(e))
                continue
            subs, mans = collection_children(doc)
            for m in mans:
                if found >= limit:
                    break
                found += 1
                yield m
            queue.extend(subs)

    def harvest(self, urls: Iterable[str], keyword: str | None = None) -> dict:
        stats = {"fetched": 0, "skipped_existing": 0, "filtered_out": 0, "errors": 0, "saved": 0}
        for url in urls:
            if self.store.has(url):
                stats["skipped_existing"] += 1
                continue
            try:
                ms = parse_manifest(self.get_json(url))
                stats["fetched"] += 1
            except Exception as e:  # noqa: BLE001
                self.store.error(url, repr(e))
                stats["errors"] += 1
                continue
            hay = (ms.label + " " + json.dumps(ms.metadata, ensure_ascii=False)).lower()
            if keyword and keyword.lower() not in hay:
                stats["filtered_out"] += 1
                continue
            self.store.save(ms)
            stats["saved"] += 1
        return stats

    def download_pages(self, out_dir: Path, per_manuscript: int, size: str = "!400,400") -> int:
        out_dir.mkdir(parents=True, exist_ok=True)
        n = 0
        rows = self.store.db.execute(
            "SELECT key, idx, image_service FROM pages WHERE image_service IS NOT NULL AND idx<=? ORDER BY key, idx",
            (per_manuscript,),
        ).fetchall()
        for key, idx, svc in rows:
            target = out_dir / f"{key}_{idx:04d}.jpg"
            if target.exists():
                continue
            url = f"{svc.rstrip('/')}/full/{size}/0/default.jpg"
            wait = self.delay - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                r = self.s.get(url, timeout=60)
                self._last = time.time()
                r.raise_for_status()
                target.write_bytes(r.content)
                n += 1
            except requests.RequestException as e:
                self.store.error(url, repr(e))
        return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="harvest.sqlite")
    ap.add_argument("--manifest", action="append", default=[], help="seed manifest URL (repeatable)")
    ap.add_argument("--collection", help="IIIF collection URL to crawl for manifests")
    ap.add_argument("--limit", type=int, default=25, help="max manifests to discover from --collection")
    ap.add_argument("--keyword", help="keep only manuscripts whose label/metadata contains this text")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--images", type=int, default=0, help="download first N page images per manuscript")
    ap.add_argument("--out", default="sample-output")
    a = ap.parse_args(argv)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    store = Store(Path(a.db))
    h = Harvester(store, delay=a.delay)
    urls = list(a.manifest)
    if a.collection:
        urls += list(h.discover(a.collection, a.limit))
    stats = h.harvest(urls, keyword=a.keyword)
    if a.images:
        stats["images_downloaded"] = h.download_pages(out / "images", a.images)
    stats["total_in_db"] = store.export(out / "manuscripts.csv", out / "manuscripts.json")
    (out / "run_stats.json").write_text(json.dumps(stats, indent=2))
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
