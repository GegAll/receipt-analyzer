"""Interactive Streamlit + Plotly dashboard for REWE receipt analysis.

Run:
    pip install -r requirements-gui.txt
    streamlit run app.py
"""

from __future__ import annotations

import calendar
import json
import webbrowser
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from analyze import load_receipts, verify_receipt
from extract import (
    build_output_path,
    load_manifest,
    organize_source_file,
    save_manifest,
    validate_required_fields,
)
from rewe_parser import parse_rewe_file

DEFAULT_INBOX_DIR = Path(__file__).parent / "inbox"
DEFAULT_RECEIPTS_DIR = Path(__file__).parent / "receipts"

st.set_page_config(
    page_title="REWE Receipt Analyzer",
    page_icon="🧾",
    layout="wide",
)


def _dir_signature(directory: Path) -> tuple[tuple[str, float], ...]:
    if not directory.is_dir():
        return ()
    return tuple(
        sorted(
            (p.name, p.stat().st_mtime)
            for p in directory.glob("*.json")
            if not p.name.startswith(".")
        )
    )


@st.cache_data(show_spinner=False)
def load_data(directory_str: str, _sig: tuple[tuple[str, float], ...]) -> tuple[pd.DataFrame, pd.DataFrame, list[dict[str, Any]], dict[int, str]]:
    directory = Path(directory_str)
    if not directory.is_dir():
        return pd.DataFrame(), pd.DataFrame(), [], {}

    # Load JSON files together with their filenames so we can reverse-map to source PDFs via the manifest.
    receipts: list[dict[str, Any]] = []
    id_to_filename: dict[int, str] = {}
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("."):
            continue
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "total" not in data:
            continue
        id_to_filename[len(receipts)] = path.name
        receipts.append(data)

    receipt_rows: list[dict[str, Any]] = []
    item_rows: list[dict[str, Any]] = []

    for idx, r in enumerate(receipts):
        date_str = str(r.get("date", ""))
        year = date_str[:4] if len(date_str) >= 4 else "Unknown"
        month = date_str[:7] if len(date_str) >= 7 else "Unknown"
        total = float(r.get("total", 0.0))
        payments = r.get("payments") or {}
        bonus_used = float(payments.get("bonus_used", 0.0))
        card_paid = float(payments.get("card_paid", 0.0))
        cash_paid = float(payments.get("cash_paid", 0.0))
        out_of_pocket = round(total - bonus_used, 2)
        loyalty = r.get("loyalty") or {}
        bonus_earned = float(loyalty.get("bonus_earned", 0.0))
        included_vat = round(
            sum(float(info.get("tax", 0.0)) for info in (r.get("tax_breakdown") or {}).values()),
            2,
        )
        issues = verify_receipt(r)
        receipt_no = str(r.get("receipt_number") or "")
        store = str(r.get("store") or "Unknown")

        receipt_rows.append(
            {
                "id": idx,
                "date": date_str,
                "year": year,
                "month": month,
                "store": store,
                "receipt_number": receipt_no,
                "items_count": len(r.get("items") or []),
                "total": round(total, 2),
                "bonus_used": round(bonus_used, 2),
                "out_of_pocket": out_of_pocket,
                "card_paid": round(card_paid, 2),
                "cash_paid": round(cash_paid, 2),
                "bonus_earned": round(bonus_earned, 2),
                "included_vat": included_vat,
                "status": "OK" if not issues else "WARN",
                "issues": "; ".join(issues),
            }
        )

        for item in r.get("items") or []:
            item_rows.append(
                {
                    "receipt_id": idx,
                    "date": date_str,
                    "year": year,
                    "month": month,
                    "store": store,
                    "receipt_number": receipt_no,
                    "category": str(item.get("category") or "Other"),
                    "name": str(item.get("name") or item.get("raw_name") or ""),
                    "raw_name": str(item.get("raw_name") or ""),
                    "quantity": float(item.get("quantity", 0.0)),
                    "unit": str(item.get("unit") or "pcs"),
                    "unit_price": float(item.get("unit_price", 0.0)),
                    "line_total": float(item.get("line_total", 0.0)),
                    "tax_code": str(item.get("tax_code") or ""),
                }
            )

    rdf = pd.DataFrame(receipt_rows)
    idf = pd.DataFrame(item_rows)
    if not rdf.empty:
        rdf = rdf.sort_values("date", ascending=False).reset_index(drop=True)
    return rdf, idf, receipts, id_to_filename


def format_month_label(ym: str) -> str:
    if len(ym) == 7 and ym[4] == "-" and ym[5:7].isdigit():
        m_num = int(ym[5:7])
        if 1 <= m_num <= 12:
            return f"{ym} ({calendar.month_name[m_num]})"
    return ym


def compute_item_stats(idf: pd.DataFrame) -> pd.DataFrame:
    if idf.empty:
        return pd.DataFrame()
    grouped = (
        idf.groupby(["name", "category", "unit"], as_index=False)
        .agg(
            purchase_count=("line_total", "count"),
            total_quantity=("quantity", "sum"),
            total_spent=("line_total", "sum"),
            min_price=("unit_price", "min"),
            max_price=("unit_price", "max"),
        )
    )
    grouped["avg_price"] = grouped.apply(
        lambda row: (row["total_spent"] / row["total_quantity"])
        if row["total_quantity"] != 0
        else row["min_price"],
        axis=1,
    )
    for col in ("total_spent", "min_price", "max_price", "avg_price"):
        grouped[col] = grouped[col].round(2)
    grouped["total_quantity"] = grouped["total_quantity"].round(3)
    return grouped.sort_values("total_spent", ascending=False).reset_index(drop=True)


def main() -> None:
    st.title("🧾 REWE Receipt Analyzer")

    with st.sidebar:
        st.header("Data & Filters")
        dir_input = st.text_input("Receipts folder", value=str(DEFAULT_RECEIPTS_DIR))
        if st.button("Reload receipts", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

        st.divider()
        st.subheader("Upload New Receipt(s)")
        uploaded_files = st.file_uploader(
            "Drop REWE PDF(s) here",
            type=["pdf"],
            accept_multiple_files=True,
            help="Automatically extracts, verifies math, saves JSON to receipts/, and files the PDF under inbox/<YYYY>/<MonthName>/.",
        )
        if uploaded_files and st.button("Process uploaded receipt(s)", type="primary", use_container_width=True):
            inbox_dir = DEFAULT_INBOX_DIR
            inbox_dir.mkdir(parents=True, exist_ok=True)
            out_dir = Path(dir_input)
            out_dir.mkdir(parents=True, exist_ok=True)
            manifest = load_manifest(out_dir)

            messages: list[tuple[str, str]] = []
            for up in uploaded_files:
                temp_path = inbox_dir / up.name
                if temp_path.exists():
                    counter = 2
                    while True:
                        cand = inbox_dir / f"{temp_path.stem}_{counter}{temp_path.suffix}"
                        if not cand.exists():
                            temp_path = cand
                            break
                        counter += 1
                temp_path.write_bytes(up.getvalue())

                try:
                    receipt = parse_rewe_file(temp_path)
                    schema_issues = validate_required_fields(receipt)
                    math_issues = [] if schema_issues else verify_receipt(receipt)
                    all_issues = schema_issues + math_issues

                    out_path = build_output_path(out_dir, receipt, temp_path)
                    out_path.write_text(
                        json.dumps(receipt, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                    )
                    moved_path = organize_source_file(temp_path, inbox_dir, receipt.get("date", ""))
                    final_rel = moved_path.relative_to(inbox_dir).as_posix()
                    manifest[final_rel] = out_path.name
                    save_manifest(out_dir, manifest)

                    if all_issues:
                        messages.append(
                            ("warning", f"{up.name} → {final_rel} (saved with warnings: {'; '.join(all_issues)})")
                        )
                    else:
                        messages.append(
                            ("success", f"{up.name} → {final_rel} ({receipt.get('total', 0):.2f} €, OK)")
                        )
                except Exception as exc:
                    messages.append(("error", f"{up.name} failed: {exc}"))

            st.session_state["upload_messages"] = messages
            st.cache_data.clear()
            st.rerun()

    for level, msg in st.session_state.pop("upload_messages", []):
        if level == "success":
            st.success(msg)
        elif level == "warning":
            st.warning(msg)
        else:
            st.error(msg)

    receipts_dir = Path(dir_input)
    rdf, idf, raw_receipts, id_to_filename = load_data(str(receipts_dir), _dir_signature(receipts_dir))
    manifest = load_manifest(receipts_dir)
    json_to_pdf_rel = {json_name: rel_path for rel_path, json_name in manifest.items()}

    if rdf.empty:
        st.warning(
            f"No receipt JSON files found in `{receipts_dir}`.\n\n"
            "Run `python extract.py` first to extract your PDFs into `receipts/`."
        )
        return

    with st.sidebar:
        years = sorted(rdf["year"].unique().tolist(), reverse=True)
        selected_year = st.selectbox("Year", options=["All"] + years, index=0)

        month_pool = rdf if selected_year == "All" else rdf[rdf["year"] == selected_year]
        months = sorted(month_pool["month"].unique().tolist(), reverse=True)
        selected_month = st.selectbox(
            "Month",
            options=["All"] + months,
            format_func=lambda v: "All" if v == "All" else format_month_label(v),
            index=0,
        )

        stores = sorted(rdf["store"].unique().tolist())
        selected_store = st.selectbox("Store", options=["All"] + stores, index=0)

        all_categories = sorted(idf["category"].unique().tolist()) if not idf.empty else []
        selected_categories = st.multiselect(
            "Categories (optional)",
            options=all_categories,
            default=[],
            help="Filters category charts and the Items & Prices tab.",
        )

    # Apply receipt-level filters
    f_rdf = rdf.copy()
    if selected_year != "All":
        f_rdf = f_rdf[f_rdf["year"] == selected_year]
    if selected_month != "All":
        f_rdf = f_rdf[f_rdf["month"] == selected_month]
    if selected_store != "All":
        f_rdf = f_rdf[f_rdf["store"] == selected_store]

    valid_ids = set(f_rdf["id"].tolist())
    f_idf = idf[idf["receipt_id"].isin(valid_ids)].copy() if not idf.empty else pd.DataFrame()
    if selected_categories and not f_idf.empty:
        f_idf = f_idf[f_idf["category"].isin(selected_categories)]

    # Top KPI cards
    total_spent = float(f_rdf["total"].sum())
    bonus_used = float(f_rdf["bonus_used"].sum())
    out_of_pocket = float(f_rdf["out_of_pocket"].sum())
    bonus_earned = float(f_rdf["bonus_earned"].sum())
    warn_count = int((f_rdf["status"] == "WARN").sum())
    return_pct = (bonus_earned / total_spent * 100.0) if total_spent > 0 else 0.0

    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Total Spending", f"{total_spent:,.2f} €")
    k2.metric("Out-of-Pocket", f"{out_of_pocket:,.2f} €")
    k3.metric("Bonus / Vouchers Used", f"{bonus_used:,.2f} €")
    k4.metric("Bonus Earned", f"{bonus_earned:,.2f} €", delta=f"{return_pct:.1f}% return")
    k5.metric(
        "Receipts",
        f"{len(f_rdf)}",
        delta=f"{warn_count} warning(s)" if warn_count else "All OK",
        delta_color="inverse" if warn_count else "normal",
    )

    tab_overview, tab_receipts, tab_items, tab_verify = st.tabs(
        ["📊 Overview & Graphs", "🧾 Receipts", "🛒 Items & Prices", "✅ Verification"]
    )

    # --- Tab 1: Overview & Graphs ---
    with tab_overview:
        if f_rdf.empty:
            st.info("No receipts match the current filters.")
        else:
            granularity = st.radio(
                "View by",
                options=["Monthly", "Yearly", "All-Time Cumulative"],
                horizontal=True,
            )

            if granularity == "Monthly":
                agg = (
                    f_rdf.groupby("month", as_index=False)
                    .agg(
                        total=("total", "sum"),
                        out_of_pocket=("out_of_pocket", "sum"),
                        bonus_used=("bonus_used", "sum"),
                        bonus_earned=("bonus_earned", "sum"),
                        receipts=("id", "count"),
                    )
                    .sort_values("month")
                )
                x_col = "month"
                x_title = "Month"
            elif granularity == "Yearly":
                agg = (
                    f_rdf.groupby("year", as_index=False)
                    .agg(
                        total=("total", "sum"),
                        out_of_pocket=("out_of_pocket", "sum"),
                        bonus_used=("bonus_used", "sum"),
                        bonus_earned=("bonus_earned", "sum"),
                        receipts=("id", "count"),
                    )
                    .sort_values("year")
                )
                x_col = "year"
                x_title = "Year"
            else:
                agg = (
                    f_rdf.groupby("date", as_index=False)
                    .agg(
                        total=("total", "sum"),
                        out_of_pocket=("out_of_pocket", "sum"),
                        bonus_used=("bonus_used", "sum"),
                        bonus_earned=("bonus_earned", "sum"),
                        receipts=("id", "count"),
                    )
                    .sort_values("date")
                )
                for col in ("total", "out_of_pocket", "bonus_used", "bonus_earned"):
                    agg[col] = agg[col].cumsum().round(2)
                x_col = "date"
                x_title = "Date"

            c_left, c_right = st.columns(2)

            with c_left:
                if granularity == "All-Time Cumulative":
                    fig_spend = px.line(
                        agg,
                        x=x_col,
                        y=["total", "out_of_pocket"],
                        title="Cumulative Spending vs. Out-of-Pocket (€)",
                        labels={"value": "EUR", x_col: x_title, "variable": "Metric"},
                    )
                else:
                    fig_spend = go.Figure()
                    fig_spend.add_bar(name="Total Spending", x=agg[x_col], y=agg["total"])
                    fig_spend.add_bar(name="Out-of-Pocket", x=agg[x_col], y=agg["out_of_pocket"])
                    fig_spend.update_layout(
                        barmode="group",
                        title=f"{granularity} Spending vs. Out-of-Pocket (€)",
                        xaxis_title=x_title,
                        yaxis_title="EUR",
                    )
                st.plotly_chart(fig_spend, use_container_width=True)

            with c_right:
                if granularity == "All-Time Cumulative":
                    fig_bonus = px.line(
                        agg,
                        x=x_col,
                        y=["bonus_earned", "bonus_used"],
                        title="Cumulative Bonus Earned vs. Redeemed / Vouchers (€)",
                        labels={"value": "EUR", x_col: x_title, "variable": "Metric"},
                    )
                else:
                    fig_bonus = go.Figure()
                    fig_bonus.add_bar(name="Bonus Earned", x=agg[x_col], y=agg["bonus_earned"])
                    fig_bonus.add_bar(name="Bonus / Vouchers Used", x=agg[x_col], y=agg["bonus_used"])
                    fig_bonus.update_layout(
                        barmode="group",
                        title=f"{granularity} Bonus Earned vs. Redeemed / Vouchers (€)",
                        xaxis_title=x_title,
                        yaxis_title="EUR",
                    )
                st.plotly_chart(fig_bonus, use_container_width=True)

            st.subheader("Spending by Category")
            if not f_idf.empty:
                cat_df = (
                    f_idf.groupby("category", as_index=False)["line_total"]
                    .sum()
                    .rename(columns={"line_total": "amount"})
                    .sort_values("amount", ascending=True)
                )
                fig_cat = px.bar(
                    cat_df,
                    x="amount",
                    y="category",
                    orientation="h",
                    title="Total Spending by Category (€)",
                    labels={"amount": "EUR", "category": "Category"},
                    text_auto=".2f",
                )
                st.plotly_chart(fig_cat, use_container_width=True)
            else:
                st.info("No line items match the selected categories.")

    # --- Tab 2: Individual Receipts ---
    with tab_receipts:
        if f_rdf.empty:
            st.info("No receipts match the current filters.")
        else:
            display_cols = [
                "date",
                "store",
                "receipt_number",
                "items_count",
                "total",
                "bonus_used",
                "out_of_pocket",
                "bonus_earned",
                "included_vat",
                "status",
            ]
            st.dataframe(
                f_rdf[display_cols],
                use_container_width=True,
                hide_index=True,
                column_config={
                    "date": "Date",
                    "store": "Store",
                    "receipt_number": "Receipt #",
                    "items_count": "Items",
                    "total": st.column_config.NumberColumn("Total (€)", format="%.2f"),
                    "bonus_used": st.column_config.NumberColumn("Bonus/Voucher Used (€)", format="%.2f"),
                    "out_of_pocket": st.column_config.NumberColumn("Out-of-Pocket (€)", format="%.2f"),
                    "bonus_earned": st.column_config.NumberColumn("Bonus Earned (€)", format="%.2f"),
                    "included_vat": st.column_config.NumberColumn("VAT (€)", format="%.2f"),
                    "status": "Status",
                },
            )
            st.download_button(
                "Download filtered receipts CSV",
                data=f_rdf[display_cols].to_csv(index=False).encode("utf-8"),
                file_name="filtered_receipts.csv",
                mime="text/csv",
            )

            st.subheader("Inspect Individual Receipt")
            options = f_rdf.to_dict("records")
            chosen = st.selectbox(
                "Select a receipt",
                options=options,
                format_func=lambda r: (
                    f"{r['date']} | {r['store']} | #{r['receipt_number'] or '?'} | "
                    f"{r['total']:.2f} € ({r['status']})"
                ),
            )
            if chosen:
                raw_r = raw_receipts[chosen["id"]]
                json_name = id_to_filename.get(chosen["id"], "")
                pdf_rel = json_to_pdf_rel.get(json_name)
                pdf_path = (DEFAULT_INBOX_DIR / pdf_rel) if pdf_rel else None
                if pdf_path and pdf_path.is_file():
                    col_open, col_dl, col_path = st.columns([1, 1, 3])
                    if col_open.button("Open PDF in browser", key=f"open_pdf_{chosen['id']}", use_container_width=True):
                        webbrowser.open(pdf_path.resolve().as_uri())
                    col_dl.download_button(
                        "Download PDF",
                        data=pdf_path.read_bytes(),
                        file_name=pdf_path.name,
                        mime="application/pdf",
                        key=f"dl_pdf_{chosen['id']}",
                        use_container_width=True,
                    )
                    col_path.caption(f"Source file: `inbox/{pdf_rel}`")
                else:
                    st.caption("Source PDF not found in `inbox/` (no manifest entry).")

                if chosen["issues"]:
                    st.warning(f"Verification issues: {chosen['issues']}")
                items_df = pd.DataFrame(raw_r.get("items") or [])
                if not items_df.empty:
                    st.dataframe(items_df, use_container_width=True, hide_index=True)
                loyalty = raw_r.get("loyalty") or {}
                if loyalty.get("coupons"):
                    st.caption(f"REWE Bonus Coupons (earned {loyalty.get('bonus_earned', 0):.2f} €):")
                    st.dataframe(pd.DataFrame(loyalty["coupons"]), use_container_width=True, hide_index=True)

    # --- Tab 3: Items & Price History ---
    with tab_items:
        stats_df = compute_item_stats(f_idf)
        if stats_df.empty:
            st.info("No items match the current filters.")
        else:
            search = st.text_input("Search article", placeholder="e.g. Mozzarella, Tofu, Banane...")
            if search.strip():
                stats_view = stats_df[
                    stats_df["name"].str.contains(search.strip(), case=False, na=False)
                ]
            else:
                stats_view = stats_df

            st.dataframe(
                stats_view,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "name": "Article",
                    "category": "Category",
                    "unit": "Unit",
                    "purchase_count": "Times Bought",
                    "total_quantity": "Total Qty",
                    "total_spent": st.column_config.NumberColumn("Total Spent (€)", format="%.2f"),
                    "min_price": st.column_config.NumberColumn("Min Price (€)", format="%.2f"),
                    "max_price": st.column_config.NumberColumn("Max Price (€)", format="%.2f"),
                    "avg_price": st.column_config.NumberColumn("Avg Price (€)", format="%.2f"),
                },
            )
            st.download_button(
                "Download item stats CSV",
                data=stats_view.to_csv(index=False).encode("utf-8"),
                file_name="item_stats.csv",
                mime="text/csv",
            )

            st.subheader("Article Price Over Time")
            article_choices = stats_view["name"].unique().tolist()
            if article_choices:
                selected_article = st.selectbox("Select an article", options=article_choices)
                hist = f_idf[f_idf["name"] == selected_article].sort_values("date")
                if not hist.empty:
                    fig_hist = px.line(
                        hist,
                        x="date",
                        y="unit_price",
                        color="store",
                        markers=True,
                        title=f"Unit Price History: {selected_article}",
                        labels={"date": "Date", "unit_price": "Unit Price (€)", "store": "Store"},
                    )
                    st.plotly_chart(fig_hist, use_container_width=True)

    # --- Tab 4: Verification ---
    with tab_verify:
        warn_df = f_rdf[f_rdf["status"] == "WARN"]
        if warn_df.empty:
            st.success(f"All {len(f_rdf)} filtered receipt(s) passed every math, tax, and payment check!")
        else:
            st.warning(f"{len(warn_df)} receipt(s) have verification issues:")
            st.dataframe(
                warn_df[["date", "store", "receipt_number", "total", "issues"]],
                use_container_width=True,
                hide_index=True,
            )


if __name__ == "__main__":
    main()
