#!/usr/bin/env python3
"""KPI command center: ingest daily CSV drops, roll up, flag anomalies, render a dashboard.

Workflow (mirrors the Google Apps Script version in Code.gs):
  1. Every CSV dropped into daily_drops/ (columns: date, metric, value) is ingested
     into master_kpi_log.csv. Re-ingesting the same date+metric replaces the value
     (idempotent), and processed files move to archive/.
  2. Roll-ups are computed per metric for Daily, Weekly, Monthly, Quarterly, Annual.
  3. Each daily value is scored against its trailing 28-day mean/std; |z| >= threshold
     is flagged as an anomaly, plus period-over-period variance.
  4. A self-contained dashboard.html (inline SVG, no external scripts) is written.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import math
import random
import shutil
import statistics
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

PERIODS = {"D": lambda d: d.isoformat(), "W": lambda d: f"{d.isocalendar()[0]}-W{d.isocalendar()[1]:02d}",
           "M": lambda d: f"{d.year}-{d.month:02d}", "Q": lambda d: f"{d.year}-Q{(d.month - 1) // 3 + 1}",
           "Y": lambda d: str(d.year)}
SUM_METRICS = {"revenue", "orders", "new_customers", "support_tickets"}  # others are averaged


def ingest(drops: Path, archive: Path, master: Path) -> dict:
    data: dict[tuple[str, str], float] = {}
    if master.exists():
        with open(master, newline="") as f:
            for r in csv.DictReader(f):
                data[(r["date"], r["metric"])] = float(r["value"])
    archive.mkdir(parents=True, exist_ok=True)
    files, rows, bad = 0, 0, []
    for p in sorted(drops.glob("*.csv")):
        files += 1
        with open(p, newline="") as f:
            for i, r in enumerate(csv.DictReader(f), 2):
                try:
                    date.fromisoformat(r["date"])
                    data[(r["date"], r["metric"].strip())] = float(r["value"])
                    rows += 1
                except (KeyError, ValueError):
                    bad.append(f"{p.name}:{i}")
        shutil.move(str(p), archive / p.name)
    with open(master, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "metric", "value"])
        for (d, m), v in sorted(data.items()):
            w.writerow([d, m, v])
    return {"files": files, "rows": rows, "bad_rows": bad, "master_rows": len(data)}


def load(master: Path) -> dict[str, list[tuple[date, float]]]:
    series = defaultdict(list)
    with open(master, newline="") as f:
        for r in csv.DictReader(f):
            series[r["metric"]].append((date.fromisoformat(r["date"]), float(r["value"])))
    for m in series:
        series[m].sort()
    return series


def rollup(points, period: str, metric: str) -> list[tuple[str, float]]:
    buckets = defaultdict(list)
    for d, v in points:
        buckets[PERIODS[period](d)].append(v)
    agg = sum if metric in SUM_METRICS else statistics.fmean
    return [(k, round(agg(v), 2)) for k, v in sorted(buckets.items())]


def anomalies(points, window: int = 28, z: float = 3.0) -> list[dict]:
    out = []
    for i in range(window, len(points)):
        hist = [v for _, v in points[i - window:i]]
        mu, sd = statistics.fmean(hist), statistics.pstdev(hist)
        if sd == 0:
            continue
        score = (points[i][1] - mu) / sd
        if abs(score) >= z:
            out.append({"date": points[i][0].isoformat(), "value": points[i][1], "baseline": round(mu, 2),
                        "z": round(score, 2), "direction": "spike" if score > 0 else "drop"})
    return out


def variance(roll: list[tuple[str, float]]) -> float | None:
    if len(roll) < 2 or roll[-2][1] == 0:
        return None
    return round((roll[-1][1] - roll[-2][1]) / abs(roll[-2][1]) * 100, 1)


def svg_line(points, flags, w=560, h=150) -> str:
    vals = [v for _, v in points]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    sx = (w - 10) / max(1, len(points) - 1)
    xy = [(5 + i * sx, h - 5 - (v - lo) / span * (h - 10)) for i, (_, v) in enumerate(points)]
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in xy)
    fd = {f["date"] for f in flags}
    dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#d1495b"><title>{d.isoformat()}: {v}</title></circle>'
                   for (x, y), (d, v) in zip(xy, points) if d.isoformat() in fd)
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" role="img"><polyline fill="none" stroke="#2e86ab" '
            f'stroke-width="1.5" points="{path}"/>{dots}</svg>')


def render(series, out: Path, z: float) -> dict:
    cards, summary = [], {}
    for m, pts in sorted(series.items()):
        flags = anomalies(pts, z=z)
        rolls = {p: rollup(pts, p, m) for p in PERIODS}
        var = {p: variance(r) for p, r in rolls.items()}
        summary[m] = {"latest": pts[-1][1], "anomalies": len(flags), "variance_pct": var,
                      "recent_flags": flags[-5:]}
        chips = " ".join(f'<span class="chip {"up" if (v or 0) >= 0 else "down"}">{p}: {"n/a" if v is None else f"{v:+.1f}%"}</span>'
                         for p, v in var.items())
        rows = "".join(f"<tr><td>{f['date']}</td><td>{f['value']}</td><td>{f['baseline']}</td><td>{f['z']}</td><td>{f['direction']}</td></tr>"
                       for f in flags[-6:][::-1]) or "<tr><td colspan=5>No anomalies</td></tr>"
        cards.append(f'<section class="card"><h2>{html.escape(m.replace("_", " ").title())}</h2>'
                     f'<p class="big">{pts[-1][1]:,.2f}</p><p>{chips}</p>{svg_line(pts[-120:], flags)}'
                     f'<details><summary>{len(flags)} anomalies flagged (|z| &ge; {z})</summary><table><tr><th>Date</th>'
                     f'<th>Value</th><th>28-day baseline</th><th>z</th><th>Type</th></tr>{rows}</table></details></section>')
    last = max(p[-1][0] for p in series.values()).isoformat()
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>KPI Command Center (demo)</title><style>
body{{font-family:system-ui,sans-serif;margin:0;background:#f4f6f8;color:#1b2631}}header{{background:#1f3a5f;color:#fff;padding:18px 24px}}
main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:16px;padding:16px}}.card{{background:#fff;border-radius:10px;padding:14px 16px;box-shadow:0 1px 3px #0002}}
.big{{font-size:28px;font-weight:700;margin:4px 0}}.chip{{display:inline-block;font-size:12px;padding:2px 7px;border-radius:9px;margin:2px}}.up{{background:#e3f4ea;color:#1e7b45}}.down{{background:#fbe7e9;color:#a02334}}
table{{border-collapse:collapse;font-size:13px;width:100%}}td,th{{border-bottom:1px solid #eee;padding:3px 5px;text-align:left}}footer{{padding:8px 24px 24px;font-size:12px;color:#555}}</style>
<header><h1 style="margin:0">KPI Command Center</h1><div>Synthetic demo data, through {last}. Chips = latest period vs previous (Day, Week, Month, Quarter, Year). Red dots = anomalies.</div></header>
<main>{''.join(cards)}</main><footer>Generated by kpi.py (portfolio demo; built with AI assistance). Data is synthetic.</footer></html>"""
    (out / "dashboard.html").write_text(page, encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def make_demo_drops(drops: Path, days: int = 400, seed: int = 7) -> list[str]:
    """Write one CSV per day with seasonality, trend, noise and a few injected anomalies."""
    rng = random.Random(seed)
    drops.mkdir(parents=True, exist_ok=True)
    start = date(2026, 12, 4) - timedelta(days=days - 1)
    injected = {start + timedelta(days=d) for d in (120, 233, 301, 377)}
    for i in range(days):
        d = start + timedelta(days=i)
        wk = 1 + 0.25 * math.sin(2 * math.pi * d.weekday() / 7)
        vals = {"revenue": 12000 * wk * (1 + i / 900) + rng.gauss(0, 600),
                "orders": 210 * wk * (1 + i / 1000) + rng.gauss(0, 12),
                "new_customers": 35 * wk + rng.gauss(0, 4),
                "conversion_rate": 2.4 + 0.2 * math.sin(i / 30) + rng.gauss(0, 0.06),
                "support_tickets": 48 + rng.gauss(0, 5)}
        if d in injected:
            k = rng.choice(list(vals))
            vals[k] *= rng.choice([0.35, 2.2])
        with open(drops / f"daily_{d.isoformat()}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "metric", "value"])
            for k, v in vals.items():
                w.writerow([d.isoformat(), k, round(max(v, 0), 2)])
    return sorted(x.isoformat() for x in injected)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path("workdir"))
    ap.add_argument("--out", type=Path, default=Path("sample-output"))
    ap.add_argument("--z", type=float, default=3.0)
    ap.add_argument("--demo", action="store_true", help="generate 400 days of synthetic drops first")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    injected = make_demo_drops(a.root / "daily_drops") if a.demo else []
    stats = ingest(a.root / "daily_drops", a.root / "archive", a.root / "master_kpi_log.csv")
    summary = render(load(a.root / "master_kpi_log.csv"), a.out, a.z)
    series = load(a.root / "master_kpi_log.csv")
    caught = sorted({f["date"] for pts in series.values() for f in anomalies(pts, z=a.z)} & set(injected))
    print(json.dumps({"caught_injected": caught, "ingest": {k: v for k, v in stats.items() if k != "bad_rows"}, "injected_anomaly_days": injected,
                      "flags": {m: s["anomalies"] for m, s in summary.items()}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
