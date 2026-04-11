"""
Monthly bookkeeping report generator.

Produces an Excel workbook with:
- Summary tab (revenue, expenses, net income, vs last month + last year)
- By Category tab (breakdown by category with amounts)
- Transactions tab (all transactions with categorization)
- Review tab (transactions that needed manual review)
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
from categorizer import CategorizedTransaction, summarize_by_category
from config import get_output_dir
from openpyxl.styles import Alignment, Font, PatternFill

# Color palette
COLOR_HEADER = "4F81BD"
COLOR_INCOME = "E2EFDA"
COLOR_EXPENSE = "FCE4D6"
COLOR_REVIEW = "FFF2CC"
COLOR_TOTAL = "D9E1F2"


def generate_monthly_report(
    month: str,
    auto_categorized: list[CategorizedTransaction],
    needs_review: list[CategorizedTransaction],
    previous_month: dict[str, float] | None = None,
    previous_year: dict[str, float] | None = None,
) -> Path:
    """
    Generate a monthly bookkeeping Excel report.

    Returns the path to the generated file.
    """
    wb = openpyxl.Workbook()

    all_txns = auto_categorized + needs_review
    by_category = summarize_by_category(all_txns)

    _build_summary_tab(wb, month, by_category, previous_month, previous_year)
    _build_by_category_tab(wb, by_category)
    _build_transactions_tab(wb, auto_categorized, "Transactions")
    _build_transactions_tab(wb, needs_review, "Needs Review")

    # Remove default sheet
    if "Sheet" in wb.sheetnames:
        del wb["Sheet"]

    output_dir = get_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{month}-summary.xlsx"

    wb.save(output_path)
    print(f"Report saved: {output_path}")
    return output_path


def _build_summary_tab(
    wb: openpyxl.Workbook,
    month: str,
    by_category: dict[str, float],
    previous_month: dict[str, float] | None,
    previous_year: dict[str, float] | None,
) -> None:
    ws = wb.create_sheet("Summary", 0)
    month_name = datetime.strptime(month, "%Y-%m").strftime("%B %Y")

    # Title
    ws["A1"] = f"Monthly Bookkeeping — {month_name}"
    ws["A1"].font = Font(bold=True, size=14)
    ws.merge_cells("A1:D1")

    ws["A2"] = f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    ws["A2"].font = Font(italic=True, color="888888")

    # Headers
    headers = ["Category", "This Month", "Last Month", "Last Year"]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=4, column=col, value=header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=COLOR_HEADER)
        cell.alignment = Alignment(horizontal="center")

    # Income categories
    row = 5
    income_total = 0.0
    expense_total = 0.0

    income_cats = {
        cat: amt
        for cat, amt in by_category.items()
        if any(k in cat.lower() for k in ["income", "revenue", "sales"])
    }
    expense_cats = {
        cat: amt for cat, amt in by_category.items() if cat not in income_cats
    }

    # Income section
    _section_header(ws, row, "INCOME")
    row += 1
    for cat, amt in income_cats.items():
        income_total += amt
        prev_m = (previous_month or {}).get(cat, 0)
        prev_y = (previous_year or {}).get(cat, 0)
        _data_row(ws, row, cat, amt, prev_m, prev_y, COLOR_INCOME)
        row += 1

    _total_row(ws, row, "Total Income", income_total, COLOR_TOTAL)
    row += 2

    # Expense section
    _section_header(ws, row, "EXPENSES")
    row += 1
    for cat, amt in expense_cats.items():
        expense_total += amt
        prev_m = (previous_month or {}).get(cat, 0)
        prev_y = (previous_year or {}).get(cat, 0)
        _data_row(ws, row, cat, amt, prev_m, prev_y, COLOR_EXPENSE)
        row += 1

    _total_row(ws, row, "Total Expenses", expense_total, COLOR_TOTAL)
    row += 2

    # Net income
    net = income_total - expense_total
    _total_row(ws, row, "NET INCOME", net, "C6EFCE" if net >= 0 else "FFC7CE")

    # Column widths
    ws.column_dimensions["A"].width = 30
    for col in "BCD":
        ws.column_dimensions[col].width = 16


def _section_header(ws: Any, row: int, title: str) -> None:
    cell = ws.cell(row=row, column=1, value=title)
    cell.font = Font(bold=True)
    cell.fill = PatternFill("solid", fgColor="EEEEEE")


def _data_row(
    ws: Any,
    row: int,
    label: str,
    amount: float,
    prev_month: float,
    prev_year: float,
    fill_color: str,
) -> None:
    fill = PatternFill("solid", fgColor=fill_color)
    ws.cell(row=row, column=1, value=label).fill = fill

    for col, val in enumerate([amount, prev_month, prev_year], 2):
        cell = ws.cell(row=row, column=col, value=val)
        cell.number_format = '"$"#,##0.00'
        cell.fill = fill
        cell.alignment = Alignment(horizontal="right")


def _total_row(ws: Any, row: int, label: str, amount: float, fill_color: str) -> None:
    fill = PatternFill("solid", fgColor=fill_color)
    label_cell = ws.cell(row=row, column=1, value=label)
    label_cell.font = Font(bold=True)
    label_cell.fill = fill

    amount_cell = ws.cell(row=row, column=2, value=amount)
    amount_cell.font = Font(bold=True)
    amount_cell.number_format = '"$"#,##0.00'
    amount_cell.fill = fill
    amount_cell.alignment = Alignment(horizontal="right")


def _build_by_category_tab(
    wb: openpyxl.Workbook,
    by_category: dict[str, float],
) -> None:
    ws = wb.create_sheet("By Category")

    headers = ["Category", "Amount", "% of Total"]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=COLOR_HEADER)

    total = sum(by_category.values())

    for row, (cat, amt) in enumerate(by_category.items(), 2):
        ws.cell(row=row, column=1, value=cat)
        amt_cell = ws.cell(row=row, column=2, value=amt)
        amt_cell.number_format = '"$"#,##0.00'
        amt_cell.alignment = Alignment(horizontal="right")

        pct = (amt / total * 100) if total else 0
        pct_cell = ws.cell(row=row, column=3, value=pct / 100)
        pct_cell.number_format = "0.0%"
        pct_cell.alignment = Alignment(horizontal="right")

    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 12


def _build_transactions_tab(
    wb: openpyxl.Workbook,
    transactions: list[CategorizedTransaction],
    sheet_name: str,
) -> None:
    ws = wb.create_sheet(sheet_name)

    headers = [
        "Date",
        "Vendor",
        "Amount",
        "Category",
        "Confidence",
        "Source",
        "Description",
    ]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=COLOR_HEADER)

    for row, txn in enumerate(transactions, 2):
        ws.cell(row=row, column=1, value=txn.date)
        ws.cell(row=row, column=2, value=txn.vendor)

        amt_cell = ws.cell(row=row, column=3, value=txn.amount)
        amt_cell.number_format = '"$"#,##0.00'
        amt_cell.alignment = Alignment(horizontal="right")

        ws.cell(row=row, column=4, value=txn.category)

        pct_cell = ws.cell(row=row, column=5, value=txn.confidence)
        pct_cell.number_format = "0%"

        ws.cell(row=row, column=6, value=txn.source)
        ws.cell(
            row=row, column=7, value=txn.description[:100] if txn.description else ""
        )

        if txn.needs_review:
            fill = PatternFill("solid", fgColor=COLOR_REVIEW)
            for col in range(1, 8):
                ws.cell(row=row, column=col).fill = fill

    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 30
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["D"].width = 25
    ws.column_dimensions["E"].width = 12
    ws.column_dimensions["F"].width = 14
    ws.column_dimensions["G"].width = 40
