"""Monthly receipt analyzer prototype (standard library only).

Usage:
    python analyze.py
    python analyze.py --dir sample_receipts --month 2026-12 --export-csv monthly_items.csv
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any


def money(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def verify_receipt(receipt: dict[str, Any]) -> list[str]:
    """Check that extracted line items, tax groups, and payments match the total."""
    issues: list[str] = []
    label = f"{receipt.get('date')} {receipt.get('store')} #{receipt.get('receipt_number', '?')}"

    total = money(receipt["total"])
    items_sum = sum((money(item["line_total"]) for item in receipt["items"]), Decimal("0.00"))
    if items_sum != total:
        issues.append(f"[{label}] Line items sum ({items_sum:.2f}) != receipt total ({total:.2f})")

    payments = receipt.get("payments", {})
    paid_sum = (
        money(payments.get("bonus_used", 0))
        + money(payments.get("card_paid", 0))
        + money(payments.get("cash_paid", 0))
    )
    if paid_sum != total:
        issues.append(f"[{label}] Payments sum ({paid_sum:.2f}) != receipt total ({total:.2f})")

    tax_breakdown = receipt.get("tax_breakdown", {})
    for code, info in tax_breakdown.items():
        code_sum = sum(
            (money(item["line_total"]) for item in receipt["items"] if item.get("tax_code") == code),
            Decimal("0.00"),
        )
        expected_gross = money(info["gross"])
        if code_sum != expected_gross:
            issues.append(
                f"[{label}] Tax group {code} items ({code_sum:.2f}) != gross ({expected_gross:.2f})"
            )

    return issues


def load_receipts(directory: Path, month: str | None) -> list[dict[str, Any]]:
    receipts: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("."):
            continue
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "total" not in data:
            continue
        if month and not data.get("date", "").startswith(month):
            continue
        receipts.append(data)
    return receipts


def export_csv(receipts: list[dict[str, Any]], output_path: Path) -> None:
    fieldnames = [
        "date",
        "store",
        "category",
        "name",
        "raw_name",
        "quantity",
        "unit",
        "unit_price",
        "line_total",
        "tax_code",
    ]
    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in receipts:
            for item in r["items"]:
                writer.writerow(
                    {
                        "date": r["date"],
                        "store": r["store"],
                        "category": item["category"],
                        "name": item["name"],
                        "raw_name": item["raw_name"],
                        "quantity": item["quantity"],
                        "unit": item["unit"],
                        "unit_price": f"{item['unit_price']:.2f}",
                        "line_total": f"{item['line_total']:.2f}",
                        "tax_code": item["tax_code"],
                    }
                )


def _infer_month_label(receipts: list[dict[str, Any]], month: str | None) -> str:
    if month:
        return month
    months = sorted({str(r.get("date", ""))[:7] for r in receipts if len(str(r.get("date", ""))) >= 7})
    if len(months) == 1:
        return months[0]
    return "all"


def _export_period_summary_csv(
    receipts: list[dict[str, Any]],
    output_path: Path,
    period_col: str,
    prefix_len: int,
    period_override: str | None = None,
) -> None:
    """Create or update a period summary CSV (one row per month or year)."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if period_override:
        grouped[period_override] = list(receipts)
    else:
        for r in receipts:
            p_key = str(r.get("date", ""))[:prefix_len]
            grouped[p_key if len(p_key) == prefix_len else "unknown"].append(r)

    base_cols = [
        period_col,
        "receipts_count",
        "total_spending",
        "bonus_redeemed",
        "out_of_pocket",
        "bonus_earned",
        "included_vat",
    ]

    existing_rows: dict[str, dict[str, str]] = {}
    existing_categories: set[str] = set()

    if output_path.is_file():
        with output_path.open("r", newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames:
                for col in reader.fieldnames:
                    if col not in base_cols:
                        existing_categories.add(col)
            for row in reader:
                row_period = (row.get(period_col) or "").strip()
                if row_period:
                    existing_rows[row_period] = dict(row)

    for label, period_receipts in grouped.items():
        total_spent = sum((money(r["total"]) for r in period_receipts), Decimal("0.00"))
        bonus_used = sum(
            (money(r.get("payments", {}).get("bonus_used", 0)) for r in period_receipts),
            Decimal("0.00"),
        )
        out_of_pocket = total_spent - bonus_used
        bonus_earned = sum(
            (money(r.get("loyalty", {}).get("bonus_earned", 0)) for r in period_receipts),
            Decimal("0.00"),
        )
        total_tax = sum(
            (
                money(info["tax"])
                for r in period_receipts
                for info in r.get("tax_breakdown", {}).values()
            ),
            Decimal("0.00"),
        )

        by_category: dict[str, Decimal] = defaultdict(Decimal)
        for r in period_receipts:
            for item in r["items"]:
                by_category[item["category"]] += money(item["line_total"])

        new_row: dict[str, str] = {
            period_col: label,
            "receipts_count": str(len(period_receipts)),
            "total_spending": f"{total_spent:.2f}",
            "bonus_redeemed": f"{bonus_used:.2f}",
            "out_of_pocket": f"{out_of_pocket:.2f}",
            "bonus_earned": f"{bonus_earned:.2f}",
            "included_vat": f"{total_tax:.2f}",
        }
        for cat, amt in by_category.items():
            new_row[cat] = f"{amt:.2f}"
            existing_categories.add(cat)
        existing_rows[label] = new_row

    fieldnames = base_cols + sorted(existing_categories)

    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for p_key in sorted(existing_rows.keys()):
            row = existing_rows[p_key]
            filled = {col: row.get(col, "0.00" if col not in (period_col, "receipts_count") else "") for col in fieldnames}
            writer.writerow(filled)


def export_monthly_summary_csv(
    receipts: list[dict[str, Any]],
    output_path: Path,
    month: str | None = None,
) -> None:
    """Create or update a monthly summary CSV (one row per YYYY-MM)."""
    _export_period_summary_csv(receipts, output_path, "month", 7, month)


def export_yearly_summary_csv(
    receipts: list[dict[str, Any]],
    output_path: Path,
) -> None:
    """Create or update a yearly summary CSV (one row per YYYY)."""
    _export_period_summary_csv(receipts, output_path, "year", 4, None)


def export_item_stats_csv(receipts: list[dict[str, Any]], output_path: Path) -> None:
    """Export per-article stats: times bought, total quantity, total spent, min/max/avg price."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}

    for r in receipts:
        for item in r["items"]:
            name = item["name"].strip()
            unit = item["unit"]
            key = (name.lower(), unit)
            unit_price = Decimal(str(item["unit_price"]))
            qty = Decimal(str(item["quantity"]))
            line_total = money(item["line_total"])

            if key not in groups:
                groups[key] = {
                    "name": name,
                    "category": item["category"],
                    "unit": unit,
                    "purchase_count": 0,
                    "total_quantity": Decimal("0"),
                    "total_spent": Decimal("0.00"),
                    "prices": [],
                }
            g = groups[key]
            g["purchase_count"] += 1
            g["total_quantity"] += qty
            g["total_spent"] += line_total
            g["prices"].append(unit_price)

    fieldnames = [
        "name",
        "category",
        "unit",
        "purchase_count",
        "total_quantity",
        "total_spent",
        "min_price",
        "max_price",
        "avg_price",
    ]
    rows = sorted(groups.values(), key=lambda g: (-g["total_spent"], g["name"].lower()))

    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for g in rows:
            prices: list[Decimal] = g["prices"]
            min_p = min(prices).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            max_p = max(prices).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            total_qty: Decimal = g["total_quantity"]
            if total_qty != 0:
                avg_p = (g["total_spent"] / total_qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            else:
                avg_p = (sum(prices, Decimal("0")) / Decimal(len(prices))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            qty_str = (
                str(int(total_qty))
                if total_qty == total_qty.to_integral_value()
                else f"{total_qty:.3f}".rstrip("0").rstrip(".")
            )
            writer.writerow(
                {
                    "name": g["name"],
                    "category": g["category"],
                    "unit": g["unit"],
                    "purchase_count": g["purchase_count"],
                    "total_quantity": qty_str,
                    "total_spent": f"{g['total_spent']:.2f}",
                    "min_price": f"{min_p:.2f}",
                    "max_price": f"{max_p:.2f}",
                    "avg_price": f"{avg_p:.2f}",
                }
            )


def generate_report(receipts: list[dict[str, Any]], month: str | None) -> str:
    all_issues: list[str] = []
    for r in receipts:
        all_issues.extend(verify_receipt(r))

    total_spent = sum((money(r["total"]) for r in receipts), Decimal("0.00"))
    bonus_used = sum((money(r.get("payments", {}).get("bonus_used", 0)) for r in receipts), Decimal("0.00"))
    net_out_of_pocket = total_spent - bonus_used
    bonus_earned = sum((money(r.get("loyalty", {}).get("bonus_earned", 0)) for r in receipts), Decimal("0.00"))
    total_tax = sum(
        (
            money(info["tax"])
            for r in receipts
            for info in r.get("tax_breakdown", {}).values()
        ),
        Decimal("0.00"),
    )

    by_category: dict[str, Decimal] = defaultdict(Decimal)
    count_by_category: dict[str, int] = defaultdict(int)
    all_items: list[tuple[str, dict[str, Any]]] = []
    repeated_names: dict[str, float] = defaultdict(float)

    for r in receipts:
        for item in r["items"]:
            cat = item["category"]
            by_category[cat] += money(item["line_total"])
            count_by_category[cat] += 1
            all_items.append((r["date"], item))
            if item["unit"] == "pcs":
                repeated_names[item["name"]] += float(item["quantity"])

    period_label = month or "All loaded receipts"
    lines: list[str] = [
        f"=== Monthly Receipt Analysis ({period_label}) ===",
        f"Receipts processed : {len(receipts)}",
        f"Total basket value : {total_spent:.2f} EUR",
        f"Bonus redeemed     : -{bonus_used:.2f} EUR",
        f"Out-of-pocket paid : {net_out_of_pocket:.2f} EUR",
        f"Bonus earned       : +{bonus_earned:.2f} EUR",
        f"Included VAT       : {total_tax:.2f} EUR",
        "",
        "--- Verification ---",
    ]

    if all_issues:
        lines.extend(f"WARNING: {issue}" for issue in all_issues)
    else:
        lines.append("OK: All line items, tax groups, and payment sums match receipt totals.")

    lines.extend(["", "--- Spending by Category ---"])
    sorted_cats = sorted(by_category.items(), key=lambda kv: kv[1], reverse=True)
    for cat, amount in sorted_cats:
        pct = (amount / total_spent * Decimal("100")) if total_spent > 0 else Decimal("0")
        lines.append(f"{cat:<28} {amount:>7.2f} EUR  ({pct:>5.1f}%)  [{count_by_category[cat]} lines]")

    lines.extend(["", "--- Top 5 Largest Line Items ---"])
    top_items = sorted(all_items, key=lambda pair: money(pair[1]["line_total"]), reverse=True)[:5]
    for dt, item in top_items:
        lines.append(
            f"{money(item['line_total']):>6.2f} EUR | {item['name']} ({item['quantity']} {item['unit']}, {dt})"
        )

    lines.extend(["", "--- Optimization Signals ---"])
    top_cat, top_amt = sorted_cats[0]
    top_pct = (top_amt / total_spent * Decimal("100")) if total_spent > 0 else Decimal("0")
    lines.append(
        f"- Biggest driver: '{top_cat}' is {top_pct:.1f}% of total spend ({top_amt:.2f} EUR)."
    )
    if total_spent > 0:
        eff_rate = (bonus_earned / total_spent * Decimal("100"))
        lines.append(
            f"- Loyalty return: You earned {bonus_earned:.2f} EUR back ({eff_rate:.1f}% of basket value)."
        )
    bulk_candidates = [(name, qty) for name, qty in repeated_names.items() if qty >= 2]
    if bulk_candidates:
        bulk_candidates.sort(key=lambda kv: kv[1], reverse=True)
        preview = ", ".join(f"{name} (x{int(qty)})" for name, qty in bulk_candidates[:5])
        lines.append(f"- Multi-buy / bulk candidates: {preview}.")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze structured receipt JSON files.")
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path(__file__).parent / "sample_receipts",
        help="Directory containing receipt JSON files.",
    )
    parser.add_argument(
        "--month",
        type=str,
        default=None,
        help="Filter receipts by YYYY-MM (e.g., 2026-12).",
    )
    parser.add_argument(
        "--export-csv",
        type=Path,
        default=None,
        help="Optional path to export all line items as CSV.",
    )
    parser.add_argument(
        "--export-summary-csv",
        type=Path,
        default=None,
        help="Optional path to create/update the monthly spending summary CSV.",
    )
    parser.add_argument(
        "--export-yearly-summary-csv",
        type=Path,
        default=None,
        help="Optional path to create/update the yearly spending summary CSV.",
    )
    parser.add_argument(
        "--export-item-stats-csv",
        type=Path,
        default=None,
        help="Optional path to export per-article frequency and min/max/avg price CSV.",
    )
    args = parser.parse_args()

    receipts = load_receipts(args.dir, args.month)
    if not receipts:
        print(f"No receipts found in {args.dir} (month={args.month}).")
        return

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


if __name__ == "__main__":
    main()
