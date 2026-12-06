# IIIF manuscript harvester

Finds digitised manuscripts in public IIIF libraries, records their catalogue
metadata and every page's image-service URL in SQLite, and can download small page
images for OCR/HTR. Runs can be resumed: a manifest already in the database is never
fetched twice.

**What it shows:** crawling a public API politely (rate limit, retries, an identifying
User-Agent), parsing IIIF Presentation v2 and v3, idempotent storage, CSV/JSON
export, and unit tests.

## Demo run (real public data, Dec 5, 2026)
- 5 Vatican Library manuscripts given as seeds (including Vat.gr.1209, Codex Vaticanus)
- Manifests found automatically by crawling the Bodleian Libraries' top IIIF collection
- 2 thumbnail pages per manuscript, via the IIIF Image API

Output is in [`sample-output/`](sample-output/): `manuscripts.csv`, `manuscripts.json`,
`run_stats.json` and `images/`.

## Use
```bash
pip install requests pytest
python harvester.py --manifest https://digi.vatlib.it/iiif/MSS_Vat.gr.1209/manifest.json \
  --collection https://iiif.bodleian.ox.ac.uk/iiif/collection/top --limit 25 \
  --keyword greek --images 2 --delay 1 --out sample-output
pytest -q tests
```
Key options: `--keyword` keeps only matching manuscripts, `--images N` downloads the
first N pages per manuscript, and `--db` sets the SQLite path.

## Next steps a client project would add
Transcription with Kraken/eScriptorium or a vision model (uncertain passages get
flagged, never invented), fuzzy full-text search with SQLite FTS5, and a review
dashboard.

*Built by an AI-assisted development team. Code tested before publishing.*
