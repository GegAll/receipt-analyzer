"""Automatic PDF and photo receipt extractor using the Gemini API (standard library only).

Drop receipt PDFs or photos (.pdf, .jpg, .jpeg, .png, .webp, .heic, .heif) into `inbox/`
and run:

    python extract.py --analyze

Environment:
    GEMINI_API_KEY  Required API key from Google AI Studio (can also live in a local .env file).
    GEMINI_MODEL    Optional model override (default: gemini-2.5-flash).
"""

from __future__ import annotations

import argparse
import base64
import calendar
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from analyze import (
    export_csv,
    export_item_stats_csv,
    export_monthly_summary_csv,
    export_yearly_summary_csv,
    generate_report,
    load_receipts,
    verify_receipt,
)
from rewe_parser import parse_rewe_file

SUPPORTED_EXTENSIONS: dict[str, str] = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}

LOCAL_EXTENSIONS = {".pdf", ".txt"}

MAX_INLINE_BYTES = 18 * 1024 * 1024  # ~18 MB raw before base64 encoding
DEFAULT_MODEL = "gemini-2.5-flash"
MANIFEST_NAME = ".extract_manifest.json"

DEFAULT_CATEGORIES = [
    "Dairy & Eggs",
    "Meat & Fish",
    "Produce",
    "Plant-Based Protein",
    "Frozen & Ready Meals",
    "Household & Personal Care",
    "Pantry",
    "Beverages & Tea",
    "Bakery",
    "Snacks & Sweets",
    "Other",
]


def load_dotenv(env_path: Path) -> None:
    """Minimal .env reader so users don't have to export GEMINI_API_KEY in every shell."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug or "receipt"


def build_prompt(schema_text: str) -> str:
    categories = ", ".join(f'"{c}"' for c in DEFAULT_CATEGORIES)
    return f"""Extract this supermarket receipt into a single JSON object matching the JSON Schema below.

Rules:
- Return ONLY valid JSON (no markdown fences, no commentary).
- Include EVERY line item printed on the receipt in the exact order shown. Do not omit or summarize items.
- Keep `raw_name` exactly as printed on the receipt.
- Decode abbreviations into a clear human-readable `name` (keep the local product name and add an English translation in parentheses if helpful, e.g. "Räuchertofu (Smoked tofu)").
- Assign `category` from this list whenever possible: {categories}.
- Convert decimal commas (e.g. "1,79") to JSON numbers (1.79).
- Set `unit` to "kg" for weighed items, "l" for volume items, or "pcs" for count items.
- For each item, ensure `line_total` matches the amount charged for that line (negative discounts on their own line should be included with a negative `unit_price` and `line_total` if printed separately).
- Match `tax_code` ("A" or "B") from the receipt (in German supermarkets typically A = 19% VAT, B = 7% VAT — follow whatever the receipt itself prints).
- Fill `tax_breakdown`, `total`, `payments` (`bonus_used`, `card_paid`, `cash_paid`, using 0.0 when absent), and `loyalty` (if a loyalty program or coupons are printed; otherwise omit `loyalty`).
- Double-check that: sum(items.line_total) == total, and bonus_used + card_paid + cash_paid == total.

JSON Schema:
{schema_text}
"""


def call_gemini(
    file_path: Path,
    mime_type: str,
    prompt: str,
    api_key: str,
    model: str,
    timeout: int = 120,
) -> dict[str, Any]:
    raw_bytes = file_path.read_bytes()
    if len(raw_bytes) > MAX_INLINE_BYTES:
        raise ValueError(
            f"File is {len(raw_bytes) / (1024 * 1024):.1f} MB, which exceeds the 18 MB inline API limit."
        )

    encoded = base64.b64encode(raw_bytes).decode("ascii")
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {
                        "inline_data": {
                            "mime_type": mime_type,
                            "data": encoded,
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        },
    }

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            response_data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini API HTTP {exc.code}: {body[:500]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error calling Gemini API: {exc.reason}") from exc

    candidates = response_data.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"No candidates returned by Gemini API: {str(response_data)[:400]}")

    parts = candidates[0].get("content", {}).get("parts") or []
    text_chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and "text" in p]
    raw_text = "\n".join(text_chunks).strip()
    if not raw_text:
        raise RuntimeError("Gemini API returned an empty response.")

    # Strip accidental markdown code fences if a model ever adds them.
    if raw_text.startswith("```"):
        raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
        raw_text = re.sub(r"\s*```$", "", raw_text)

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Model output was not valid JSON: {exc}\nSnippet: {raw_text[:300]}") from exc

    if not isinstance(parsed, dict):
        raise RuntimeError("Expected a JSON object for the receipt.")
    return parsed


def validate_required_fields(receipt: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    for key in ("store", "date", "currency", "items", "total", "payments"):
        if key not in receipt:
            issues.append(f"Missing required field: '{key}'")

    items = receipt.get("items")
    if not isinstance(items, list) or not items:
        issues.append("Field 'items' must be a non-empty list.")
        return issues

    required_item_keys = (
        "raw_name",
        "name",
        "category",
        "quantity",
        "unit",
        "unit_price",
        "line_total",
        "tax_code",
    )
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            issues.append(f"Item #{idx} is not an object.")
            continue
        for key in required_item_keys:
            if key not in item:
                issues.append(f"Item #{idx} missing required field: '{key}'")
    return issues


def load_manifest(output_dir: Path) -> dict[str, str]:
    manifest_path = output_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def save_manifest(output_dir: Path, manifest: dict[str, str]) -> None:
    manifest_path = output_dir / MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_output_path(output_dir: Path, receipt: dict[str, Any], source_path: Path) -> Path:
    date = str(receipt.get("date") or "unknown-date").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        date = slugify(date)
    store = slugify(str(receipt.get("store") or "store"))
    receipt_no = receipt.get("receipt_number")
    suffix = slugify(str(receipt_no)) if receipt_no else slugify(source_path.stem)
    candidate = output_dir / f"{date}_{store}_{suffix}.json"
    if not candidate.exists():
        return candidate
    counter = 2
    while True:
        numbered = output_dir / f"{date}_{store}_{suffix}_{counter}.json"
        if not numbered.exists():
            return numbered
        counter += 1


def organize_source_file(
    source_path: Path,
    input_dir: Path,
    receipt_date: str,
) -> Path:
    """Move a receipt file into `<input_dir>/<YYYY>/<MonthName>/` based on its extracted date.

    Creates the year and/or month folder automatically if it does not exist yet.
    Returns the final Path of the file (unchanged if date is missing or file is already there).
    """
    m = re.match(r"^(\d{4})-(\d{2})-\d{2}$", str(receipt_date or "").strip())
    if not m:
        return source_path
    year, month_str = m.group(1), m.group(2)
    month_num = int(month_str)
    if not (1 <= month_num <= 12):
        return source_path

    month_name = calendar.month_name[month_num]
    target_dir = input_dir / year / month_name
    target_dir.mkdir(parents=True, exist_ok=True)

    # Already in the right folder?
    if source_path.parent.resolve() == target_dir.resolve():
        return source_path

    dest = target_dir / source_path.name
    if dest.exists():
        counter = 2
        while True:
            numbered = target_dir / f"{source_path.stem}_{counter}{source_path.suffix}"
            if not numbered.exists():
                dest = numbered
                break
            counter += 1

    shutil.move(str(source_path), str(dest))
    return dest


def discover_files(input_dir: Path) -> list[Path]:
    """Recursively discover supported receipt files inside input_dir."""
    return sorted(
        p
        for p in input_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )


def main() -> None:
    base_dir = Path(__file__).parent
    load_dotenv(base_dir / ".env")

    parser = argparse.ArgumentParser(
        description="Extract receipt PDFs/photos into structured JSON matching schema.json."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=base_dir / "inbox",
        help="Folder containing receipt PDFs/photos (default: inbox/).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=base_dir / "receipts",
        help="Folder where extracted JSON files are saved (default: receipts/).",
    )
    parser.add_argument(
        "--schema",
        type=Path,
        default=base_dir / "schema.json",
        help="Path to the receipt JSON schema (default: schema.json).",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "local", "gemini"),
        default="auto",
        help=(
            "Extraction backend: 'local' parses REWE PDFs/TXT offline with no API key; "
            "'gemini' uses the Gemini API for any PDF/photo; 'auto' (default) uses local "
            "for .pdf/.txt and Gemini for photos."
        ),
    )
    parser.add_argument(
        "--model",
        type=str,
        default=os.environ.get("GEMINI_MODEL", DEFAULT_MODEL),
        help=f"Gemini model name (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--api-key",
        type=str,
        default=os.environ.get("GEMINI_API_KEY", ""),
        help="Gemini API key (defaults to GEMINI_API_KEY env var or .env file).",
    )
    parser.add_argument(
        "--no-organize",
        action="store_true",
        help="Do not move extracted files into inbox/<YYYY>/<MonthName>/ folders.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-extract files even if already recorded in the output manifest.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List files that would be extracted without calling the API.",
    )
    parser.add_argument(
        "--analyze",
        action="store_true",
        help="Run monthly spending analysis after extraction completes.",
    )
    parser.add_argument(
        "--month",
        type=str,
        default=None,
        help="Optional YYYY-MM filter passed to analysis when --analyze is set.",
    )
    parser.add_argument(
        "--export-csv",
        type=Path,
        default=None,
        help="Optional line-items CSV export path when --analyze is set.",
    )
    parser.add_argument(
        "--export-summary-csv",
        type=Path,
        default=None,
        help="Optional monthly summary CSV path (created/updated per month) when --analyze is set.",
    )
    parser.add_argument(
        "--export-yearly-summary-csv",
        type=Path,
        default=None,
        help="Optional yearly summary CSV path (created/updated per year) when --analyze is set.",
    )
    parser.add_argument(
        "--export-item-stats-csv",
        type=Path,
        default=None,
        help="Optional per-article frequency and min/max/avg price CSV path when --analyze is set.",
    )
    args = parser.parse_args()

    if not args.input.exists():
        args.input.mkdir(parents=True, exist_ok=True)
        print(f"Created input folder: {args.input}")
        print(
            "Drop receipt PDFs/photos (.pdf, .jpg, .jpeg, .png, .webp, .heic, .heif) there and re-run."
        )
        return

    files = discover_files(args.input)
    if not files:
        print(f"No supported receipt files found in {args.input}.")
        print(f"Supported extensions: {', '.join(sorted(SUPPORTED_EXTENSIONS))}")
        return

    args.output.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(args.output)

    to_process: list[Path] = []
    skipped = 0
    for f in files:
        rel_key = f.relative_to(args.input).as_posix()
        existing_rel = manifest.get(rel_key)
        if not args.overwrite and existing_rel and (args.output / existing_rel).is_file():
            print(f"[SKIP] {rel_key} -> already extracted as {existing_rel}")
            skipped += 1
            continue
        to_process.append(f)

    if args.dry_run:
        print(f"\nDry run: {len(to_process)} file(s) would be extracted, {skipped} skipped.")
        for f in to_process:
            rel_key = f.relative_to(args.input).as_posix()
            mode = (
                "local"
                if (args.backend == "local" or (args.backend == "auto" and f.suffix.lower() in LOCAL_EXTENSIONS))
                else "gemini"
            )
            print(f"  - {rel_key} ({SUPPORTED_EXTENSIONS[f.suffix.lower()]}, backend={mode})")
        return

    needs_gemini = any(
        args.backend == "gemini" or (args.backend == "auto" and f.suffix.lower() not in LOCAL_EXTENSIONS)
        for f in to_process
    )
    if needs_gemini and not args.api_key:
        print(
            "ERROR: GEMINI_API_KEY is required for image photos or --backend gemini.\n"
            "Set it in your environment or .env file, or use --backend local for REWE PDF/TXT receipts.",
            file=sys.stderr,
        )
        sys.exit(1)

    prompt = ""
    if needs_gemini:
        schema_text = args.schema.read_text(encoding="utf-8")
        prompt = build_prompt(schema_text)

    extracted = 0
    warnings = 0
    failed = 0

    for f in to_process:
        rel_key = f.relative_to(args.input).as_posix()
        ext = f.suffix.lower()
        mime_type = SUPPORTED_EXTENSIONS[ext]
        use_local = args.backend == "local" or (args.backend == "auto" and ext in LOCAL_EXTENSIONS)
        if use_local:
            print(f"[EXTRACT] {rel_key} ({mime_type}) using local REWE parser...")
        else:
            print(f"[EXTRACT] {rel_key} ({mime_type}) using Gemini ({args.model})...")
        try:
            if use_local:
                receipt = parse_rewe_file(f)
            else:
                receipt = call_gemini(
                    file_path=f,
                    mime_type=mime_type,
                    prompt=prompt,
                    api_key=args.api_key,
                    model=args.model,
                )
            schema_issues = validate_required_fields(receipt)
            math_issues = [] if schema_issues else verify_receipt(receipt)
            all_issues = schema_issues + math_issues

            existing_rel = manifest.get(rel_key)
            if args.overwrite and existing_rel:
                out_path = args.output / existing_rel
            else:
                out_path = build_output_path(args.output, receipt, f)
            out_path.write_text(
                json.dumps(receipt, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            final_rel = rel_key
            if not args.no_organize:
                moved_path = organize_source_file(f, args.input, receipt.get("date", ""))
                if moved_path != f:
                    final_rel = moved_path.relative_to(args.input).as_posix()
                    if rel_key in manifest and rel_key != final_rel:
                        del manifest[rel_key]
                    print(f"[MOVE] {rel_key} -> {final_rel}")

            manifest[final_rel] = out_path.name
            save_manifest(args.output, manifest)
            extracted += 1

            if all_issues:
                warnings += 1
                print(f"[WARN] Saved {out_path.name} with verification issues:")
                for issue in all_issues:
                    print(f"       - {issue}")
            else:
                print(f"[OK]   Saved {out_path.name} (all math checks passed)")
        except Exception as exc:
            failed += 1
            print(f"[FAIL] {rel_key}: {exc}", file=sys.stderr)

    print(
        f"\nDone: {extracted} extracted ({warnings} with warnings), "
        f"{skipped} skipped, {failed} failed."
    )

    if args.analyze:
        print("")
        receipts = load_receipts(args.output, args.month)
        if not receipts:
            print(f"No receipts found in {args.output} (month={args.month}).")
        else:
            print(generate_report(receipts, args.month))
            if args.export_csv:
                export_csv(receipts, args.export_csv)
                print(f"\nExported line items to: {args.export_csv}")
            if args.export_summary_csv:
                export_monthly_summary_csv(receipts, args.export_summary_csv, args.month)
                print(f"Updated monthly summary CSV: {args.export_summary_csv}")
            if args.export_yearly_summary_csv:
                export_yearly_summary_csv(receipts, args.export_yearly_summary_csv)
                print(f"Updated yearly summary CSV: {args.export_yearly_summary_csv}")
            if args.export_item_stats_csv:
                export_item_stats_csv(receipts, args.export_item_stats_csv)
                print(f"Exported item price/frequency CSV: {args.export_item_stats_csv}")

    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
