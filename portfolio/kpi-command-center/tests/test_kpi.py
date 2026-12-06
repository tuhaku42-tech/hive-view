import sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kpi


def test_rollup_sum_and_mean():
    pts = [(date(2026, 1, d), float(d)) for d in range(1, 11)]
    assert kpi.rollup(pts, "M", "revenue") == [("2026-01", 55.0)]
    assert kpi.rollup(pts, "M", "conversion_rate") == [("2026-01", 5.5)]


def test_anomaly_detected():
    pts = [(date(2026, 1, 1).fromordinal(date(2026, 1, 1).toordinal() + i), 100.0 + (i % 3)) for i in range(40)]
    pts[35] = (pts[35][0], 500.0)
    flags = kpi.anomalies(pts)
    assert len(flags) == 1 and flags[0]["direction"] == "spike"


def test_end_to_end_idempotent(tmp_path):
    injected = kpi.make_demo_drops(tmp_path / "daily_drops", days=400)
    s1 = kpi.ingest(tmp_path / "daily_drops", tmp_path / "archive", tmp_path / "m.csv")
    assert s1["files"] == 400 and s1["master_rows"] == 2000
    kpi.make_demo_drops(tmp_path / "daily_drops", days=400)  # same days again
    s2 = kpi.ingest(tmp_path / "daily_drops", tmp_path / "archive", tmp_path / "m.csv")
    assert s2["master_rows"] == 2000  # no duplicates
    summary = kpi.render(kpi.load(tmp_path / "m.csv"), tmp_path, 3.0)
    assert (tmp_path / "dashboard.html").stat().st_size > 5000
    series = kpi.load(tmp_path / "m.csv")
    flagged = {f["date"] for pts in series.values() for f in kpi.anomalies(pts)}
    assert len(set(injected) & flagged) >= 3  # injected anomalies are caught
