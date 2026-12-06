# KPI command center: daily ingestion, anomaly flags, dashboard

- **Ingest:** every CSV dropped into `daily_drops/` (`date,metric,value`) is merged into
  `master_kpi_log.csv`. Re-sending a day replaces it instead of duplicating it, and
  processed files move to `archive/`.
- **Roll-ups:** Daily, Weekly, Monthly, Quarterly and Annual per metric (sums for counts,
  means for rates), with period-over-period variance.
- **Anomalies:** each day is scored against its trailing 28-day baseline and flagged when
  |z| ≥ 3. In the demo, all 4 deliberately injected anomalies were caught.
- **Dashboard:** a self-contained [`sample-output/dashboard.html`](sample-output/dashboard.html)
  with inline SVG, no external scripts.
- **Google Workspace version:** [`Code.gs`](Code.gs) does the same ingestion and anomaly
  flagging in Apps Script (Drive folder, then the Master_KPI_Log sheet, then the Anomalies
  sheet) on a daily trigger, ready for a Looker Studio front end. It is syntax-checked
  but not yet run in a live Workspace.

```bash
python kpi.py --demo --root workdir --out sample-output   # 400 days of synthetic data
pytest -q tests
```

*Built by an AI-assisted development team. All data is synthetic.*
