"""
accrual_builder.py — Journal Entry Builder
Postage Expense Accrual Automation

Takes AccrualDecision objects from generate_journal.py
and builds Ledger CLI journal entries (accrual + reversing).
"""

import logging
from datetime import datetime, date, timedelta
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

from generate_journal import AccrualDecision

logger = logging.getLogger(__name__)


# ── Data Structures ───────────────────────────────────────────────────────────

@dataclass
class JournalEntry:
    date: str
    description: str
    debit_account: str
    credit_account: str
    amount: float
    shipment_id: str
    entry_type: str  # "accrual" | "reversal"


# ── Reversal Date Logic ───────────────────────────────────────────────────────

def get_reversal_date(accrual_date: str, rule: str = "first_of_month") -> str:
    """
    Calculate reversal date based on config rule.
    - first_of_month: 1st of the month following accrual_date
    - first_business_day: first Mon-Fri of following month
    """
    dt = datetime.strptime(accrual_date, "%Y-%m-%d").date()

    # First day of next month
    if dt.month == 12:
        first_of_next = date(dt.year + 1, 1, 1)
    else:
        first_of_next = date(dt.year, dt.month + 1, 1)

    if rule == "first_of_month":
        return first_of_next.isoformat()

    elif rule == "first_business_day":
        candidate = first_of_next
        while candidate.weekday() >= 5:  # 5=Saturday, 6=Sunday
            candidate += timedelta(days=1)
        return candidate.isoformat()

    else:
        logger.warning(f"Unknown reversal_date_rule '{rule}', defaulting to first_of_month")
        return first_of_next.isoformat()


# ── Entry Builder ─────────────────────────────────────────────────────────────

def build_journal_entries(
    decisions: list[AccrualDecision],
    reversal_date_rule: str = "first_of_month"
) -> list[JournalEntry]:
    """
    Convert AccrualDecision objects into pairs of JournalEntry objects
    (one accrual + one reversing entry per decision).
    """
    entries = []

    for d in decisions:
        if not d.requiresAccrual or d.accrualAmount <= 0:
            continue

        debit_name = d.debitAccount.get("name", "Expenses:Shipping:Other")
        credit_name = d.creditAccount.get("name", "Liabilities:AccruedShipping")

        # Determine reversal date
        reversal_date = d.reversalDate or get_reversal_date(d.accrualDate, reversal_date_rule)

        # Accrual entry
        entries.append(JournalEntry(
            date=d.accrualDate,
            description=f"Accrued Postage - {_carrier_from_account(debit_name)} #{d.shipmentId}",
            debit_account=debit_name,
            credit_account=credit_name,
            amount=d.accrualAmount,
            shipment_id=d.shipmentId,
            entry_type="accrual",
        ))

        # Reversing entry
        entries.append(JournalEntry(
            date=reversal_date,
            description=f"Reversing - Accrued Postage #{d.shipmentId}",
            debit_account=credit_name,
            credit_account=debit_name,
            amount=d.accrualAmount,
            shipment_id=d.shipmentId,
            entry_type="reversal",
        ))

    logger.info(f"Built {len(entries)} journal entries ({len(entries)//2} accrual pairs)")
    return entries


def _carrier_from_account(account_name: str) -> str:
    """Extract carrier name from account string for description."""
    parts = account_name.split(":")
    return parts[-1] if parts else "Postage"


# ── Ledger File Writer ────────────────────────────────────────────────────────

def write_ledger_file(entries: list[JournalEntry], output_path: Path, month_end: str) -> Path:
    """
    Write journal entries to a .ledger file sorted by date.
    Accruals first, then reversals.
    """
    sorted_entries = sorted(entries, key=lambda e: (e.date, e.entry_type))

    lines = [
        f"; ============================================================",
        f"; Postage Accrual Batch — Month-End {month_end}",
        f"; Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"; Entries: {len([e for e in entries if e.entry_type == 'accrual'])} accruals + "
        f"{len([e for e in entries if e.entry_type == 'reversal'])} reversals",
        f"; ============================================================",
        "",
    ]

    for entry in sorted_entries:
        lines.extend([
            f"{entry.date} * {entry.description}",
            f"    {entry.debit_account:<45}  ${entry.amount:.2f}",
            f"    {entry.credit_account:<45} -${entry.amount:.2f}",
            "",
        ])

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines))
    logger.info(f"Ledger file written: {output_path}")
    return output_path


# ── Summary Report ────────────────────────────────────────────────────────────

def build_accrual_summary(
    decisions: list[AccrualDecision],
    entries: list[JournalEntry],
    month_end: str,
    output_path: Path
) -> Path:
    """
    Generate accrual_summary_YYYY-MM.md for controller review.
    """
    accrual_entries = [e for e in entries if e.entry_type == "accrual"]
    total_amount = sum(e.amount for e in accrual_entries)

    # Breakdown by carrier
    by_carrier: dict[str, float] = {}
    by_carrier_count: dict[str, int] = {}
    for e in accrual_entries:
        carrier = _carrier_from_account(e.debit_account)
        by_carrier[carrier] = by_carrier.get(carrier, 0) + e.amount
        by_carrier_count[carrier] = by_carrier_count.get(carrier, 0) + 1

    # Review queue count
    review_count = sum(1 for d in decisions if d.confidence < 80 and d.requiresAccrual)

    lines = [
        f"# Postage Accrual Summary — {month_end}",
        f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M')}  ",
        f"**Accounting Basis:** Accrual  ",
        "",
        "---",
        "",
        "## Overview",
        "",
        f"| Metric | Value |",
        f"|--------|-------|",
        f"| Total Accrued | ${total_amount:,.2f} |",
        f"| Labels Accrued | {len(accrual_entries)} |",
        f"| Reversals Scheduled | {len([e for e in entries if e.entry_type == 'reversal'])} |",
        f"| Sent to Review Queue | {review_count} |",
        "",
        "## Breakdown by Carrier",
        "",
        "| Carrier | Labels | Amount |",
        "|---------|--------|--------|",
    ]

    for carrier, amount in sorted(by_carrier.items(), key=lambda x: -x[1]):
        lines.append(f"| {carrier} | {by_carrier_count[carrier]} | ${amount:,.2f} |")

    lines.extend([
        "",
        "## Accrual Entries",
        "",
        "| Shipment ID | Date | Amount | Carrier | Confidence | Reasoning |",
        "|-------------|------|--------|---------|------------|-----------|",
    ])

    for d in sorted(decisions, key=lambda x: x.accrualDate or ""):
        if d.requiresAccrual:
            carrier = _carrier_from_account(d.debitAccount.get("name", ""))
            lines.append(
                f"| {d.shipmentId} | {d.accrualDate} | ${d.accrualAmount:.2f} "
                f"| {carrier} | {d.confidence}% | {d.reasoning} |"
            )

    lines.extend([
        "",
        "---",
        "",
        "> **For Controller Review:** Verify totals against ShipStation cost report. "
        "Check review_queue.json for labels requiring manual decision. "
        "All entries validated by Ledger CLI before QBO posting.",
    ])

    output_path.write_text("\n".join(lines))
    logger.info(f"Summary report written: {output_path}")
    return output_path
