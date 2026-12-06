# Pay-cycle document automation

Turns one spreadsheet of contractor hours and rates into finished paperwork:
- a PDF **payslip** and a PDF **payment advice** for each contractor, in their pay currency
- a PDF **invoice** for each client, in the client's billing currency
- an **email draft** (`.eml`, marked unsent) for each contractor with both PDFs attached.
  Nothing is sent automatically.
- `run_log.json`, which records the **locked FX rates** (ECB daily reference feed, with the
  date and run time), every figure and every skipped record
- `slack_summary.json` for a finance channel. It is posted only with `--post-slack` and a webhook.

Bad rows don't stop the run. They are skipped and listed for review: the sample
includes a contractor with a missing email, missing hours and an unknown currency.

## Demo
`sample_pay_cycle.csv` holds 5 sample contractors and 2 clients in EUR, USD, GBP and ZAR.
The real run used live ECB rates for Dec 4, 2026. See [`sample-output/`](sample-output/).

```bash
pip install reportlab requests pytest
python payroll.py sample_pay_cycle.csv --out sample-output   # live ECB rates
python payroll.py sample_pay_cycle.csv --rates saved_ecb.xml  # reproducible rerun
pytest -q tests
```
Money is handled with `Decimal` and half-up rounding to the cent. FX rates are EUR cross rates.

The same logic ports directly to an **n8n** workflow: Google Sheets node, then a Code
node (this logic), then an HTML-to-PDF step, then Gmail "create draft" and a Slack node.
It can also run on a schedule as a plain Python job.

*Built by an AI-assisted development team. Sample names and data are fictional.*
