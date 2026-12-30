# REWE Receipt Analyzer

A lightweight Python toolkit and interactive dashboard for extracting **REWE in-store eBons** and **REWE Lieferservice invoices**, verifying receipt math deterministically, tracking **REWE Bonus** earnings and redemptions, and analyzing spending across months and years — **with no API key required** for REWE PDFs.

## Features
- **Local, no-API-key PDF parsing** (`rewe_parser.py`): Auto-detects and parses both **REWE in-store eBons** and **REWE Lieferservice invoices (`Rechnung`)**, including multi-page tables, weighed items, deposits/returns (`Pfand`), vouchers (`Coinstar Münzbon`, `Pfandbon`), cash change (`Rückgeld`), and **REWE Bonus** coupons.
  - Uses `pdftotext` (automatically switches to `-raw` for Lieferservice invoices to avoid diagonal `Kopie` watermark scrambling), with fallbacks to `pypdf`, `pdfplumber`, `fitz`, or a pure-Python PDF reader.
- **Auto-organizing batch extractor** (`extract.py`): Recursively scans `inbox/`, validates required fields and math checks, writes structured JSON files to `receipts/`, and automatically files each PDF into `inbox/<YYYY>/<MonthName>/` based on its receipt date (`--no-organize` to disable).
- **Deterministic math verification** (`analyze.py`): Checks line items, tax groups (`A`/`B`), and payment totals on every receipt.
- **Multi-year CSV exports**:
  - `all_items.csv` — every individual line item across all receipts
  - `monthly_summary.csv` — one row per `YYYY-MM` (totals, bonus redeemed/earned, out-of-pocket, VAT, and spending by category)
  - `yearly_summary.csv` — one row per `YYYY` with the same breakdown
  - `item_stats.csv` — per-article `purchase_count`, `total_quantity`, `total_spent`, `min_price`, `max_price`, and `avg_price`
- **Interactive Streamlit + Plotly dashboard** (`app.py`):
  - Filter by **Year**, **Month**, **Store**, and **Category**
  - KPI cards for total spending, out-of-pocket paid, bonus/vouchers redeemed, and bonus earned (`%` return)
  - Interactive **Monthly**, **Yearly**, and **All-Time Cumulative** graphs for spending, bonus earned vs. redeemed, and category breakdowns
  - Searchable **Items & Prices** table with a **Unit Price Over Time** chart
  - **Drag-and-drop PDF uploader** in the sidebar to process and auto-file new receipts straight from the GUI
  - **Open PDF in browser** and **Download PDF** buttons when inspecting any individual receipt
  - Dedicated **Verification** tab surfacing any math/tax/payment warnings
- **Optional Gemini API mode**: Use `--backend gemini` (or drop image photos like `.jpg`, `.png`, `.webp`, `.heic` into `inbox/`) with a `GEMINI_API_KEY` for non-PDF or non-REWE receipts.

## Quick Start

### 1. Extract & Analyze REWE PDFs (No API Key Needed)
Drop your REWE PDFs anywhere inside `inbox/` (root folder or nested folders like `inbox/2026/December/`) and run:

```bash
python extract.py --analyze --export-csv all_items.csv --export-summary-csv monthly_summary.csv --export-yearly-summary-csv yearly_summary.csv --export-item-stats-csv item_stats.csv
```

- Already-extracted files are tracked in `receipts/.extract_manifest.json` and skipped on subsequent runs.
- Use `--overwrite` to re-extract files in place after parser updates (no duplicate `_2.json` files).
- Use `--dry-run` to preview which files would be processed.

### 2. Launch the Interactive Dashboard
```bash
pip install -r requirements-gui.txt
streamlit run app.py
```

### 3. Re-run Analysis Without Re-extracting
```bash
python analyze.py --dir receipts --export-summary-csv monthly_summary.csv --export-yearly-summary-csv yearly_summary.csv --export-item-stats-csv item_stats.csv
```

Filter to a single month:
```bash
python analyze.py --dir receipts --month 2026-12 --export-csv monthly_items.csv
```

Test with the included sample receipt:
```bash
python analyze.py --month 2026-12
```

## Optional: Photos via Gemini API
The core CLI scripts use only the Python standard library. To extract **photos** (`.jpg`, `.jpeg`, `.png`, `.webp`, `.heic`, `.heif`) or force Gemini on PDFs:

1. Copy `.env.example` to `.env` and add your key from Google AI Studio:
   ```text
   GEMINI_API_KEY=your_api_key_here
   ```
2. Run:
   ```bash
   python extract.py --backend gemini --analyze
   ```

## Project Structure
| File | Description |
| :--- | :--- |
| `app.py` | Interactive Streamlit + Plotly dashboard with uploader & PDF viewer |
| `extract.py` | Recursive batch extractor, auto-organizer, and manifest tracker |
| `rewe_parser.py` | Local, no-API-key parser for REWE eBon and Lieferservice PDFs |
| `analyze.py` | Receipt math verifier, category aggregator, and CSV exporter |
| `schema.json` | JSON Schema defining the structured receipt format |
| `requirements-gui.txt` | Dependencies for the optional Streamlit dashboard (`streamlit`, `plotly`, `pandas`) |
| `.env.example` | Optional template for `GEMINI_API_KEY` |
| `sample_receipts/` | Sample extracted REWE receipt JSON |

## Privacy
Personal receipt files and generated outputs are excluded by `.gitignore`:
- `inbox/` (original PDFs/photos)
- `receipts/` (extracted JSONs and `.extract_manifest.json`)
- `*.csv` (exported summaries and line items)
- `.env` (API keys)
