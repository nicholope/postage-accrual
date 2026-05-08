"""
generate_journal.py — Deterministic Journal Entry Generator
Postage Expense Accrual Automation

Replaces classifier.py. No AI involved.

Logic:
  - Pull shipments where shipDate falls within 7 days of month-end
  - Map carrier/serviceCode → COA account from config.yaml
  - Generate accrual entry (month-end date) + reversing entry (1st of next month)

No confidence scoring, no Claude API calls, no review queue.
Deterministic, auditable, fast.
"""

import logging
from datetime import datetime, date, timedelta
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


# ── Data Structures ───────────────────────────────────────────────────────────

@dataclass
class AccrualDecision:
    shipmentId: str
    requiresAccrual: bool
    accrualDate: str
    reversalDate: str
    accrualAmount: float
    debitAccount: dict
    creditAccount: dict
    confidence: int       # Always 100 — deterministic
    reasoning: str
    carrierCode: str
    serviceCode: str


# ── Account Mapping ───────────────────────────────────────────────────────────

def map_account(carrier_code: str, service_code: str, config: dict) -> dict:
    """
    Map carrier + service code to the correct COA account from config.
    Falls back to Expenses:Shipping:Other if no match found.
    """
    accounts = config.get("accounts", {}).get("shipping_expense", [])

    # Try exact carrier + service match first
    for acct in accounts:
        if (acct.get("carrierCode", "").lower() == carrier_code.lower() and
                acct.get("serviceCode", "").lower() == service_code.lower()):
            return {"name": acct["name"], "qboId": acct.get("qboId", "TBD")}

    # Try carrier-only match
    for acct in accounts:
        if acct.get("carrierCode", "").lower() == carrier_code.lower():
            return {"name": acct["name"], "qboId": acct.get("qboId", "TBD")}

    # Fallback to Other
    for acct in accounts:
        if acct.get("carrierCode", "") == "other":
            return {"name": acct["name"], "qboId": acct.get("qboId", "TBD")}

    return {"name": "Expenses:Shipping:Other", "qboId": "TBD"}


# ── Date Logic ────────────────────────────────────────────────────────────────

def get_accrual_window(month_end: str, days_back: int = 7) -> tuple[date, date]:
    """
    Return (window_start, window_end) for shipments to accrue.
    window_start = month_end - days_back
    window_end   = month_end
    """
    end = datetime.strptime(month_end, "%Y-%m-%d").date()
    start = end - timedelta(days=days_back - 1)
    return start, end


def get_reversal_date(month_end: str, rule: str = "first_of_month") -> str:
    """First of next month (or first business day)."""
    end = datetime.strptime(month_end, "%Y-%m-%d").date()
    if end.month == 12:
        first_next = date(end.year + 1, 1, 1)
    else:
        first_next = date(end.year, end.month + 1, 1)

    if rule == "first_business_day":
        while first_next.weekday() >= 5:
            first_next += timedelta(days=1)

    return first_next.isoformat()


# ── Filter Shipments ──────────────────────────────────────────────────────────

def filter_accrual_shipments(
    shipments: list[dict],
    month_end: str,
    days_back: int = 7
) -> tuple[list[dict], int]:
    """
    Filter shipments to those with shipDate in the accrual window.
    Returns (accrual_candidates, excluded_count).
    """
    window_start, window_end = get_accrual_window(month_end, days_back)
    candidates = []
    excluded = 0

    for s in shipments:
        ship_date_str = (s.get("shipDate") or s.get("createDate") or "")[:10]
        if not ship_date_str:
            excluded += 1
            continue
        try:
            ship_date = datetime.strptime(ship_date_str, "%Y-%m-%d").date()
        except ValueError:
            excluded += 1
            continue

        if window_start <= ship_date <= window_end:
            candidates.append(s)
        else:
            excluded += 1

    logger.info(
        f"Accrual window: {window_start} → {window_end} ({days_back} days)\n"
        f"  Candidates: {len(candidates)} | Outside window: {excluded}"
    )
    return candidates, excluded


# ── Main Generator ────────────────────────────────────────────────────────────

def generate_accrual_decisions(
    shipments: list[dict],
    config: dict,
) -> list[AccrualDecision]:
    """
    Generate AccrualDecision objects for all shipments in the accrual window.

    All decisions are deterministic — confidence is always 100.
    No Claude API calls.
    """
    month_end = config["month_end_date"]
    days_back = config.get("accrual_window_days", 7)
    reversal_rule = config.get("reversal_date_rule", "first_of_month")
    min_amount = config.get("min_accrual_amount", 5.00)
    accrued_liability = config["accounts"]["accrued_liability"]
    reversal_date = get_reversal_date(month_end, reversal_rule)

    # Filter to accrual window
    candidates, excluded = filter_accrual_shipments(shipments, month_end, days_back)

    decisions = []
    skipped_materiality = 0

    for s in candidates:
        cost = float(s.get("shipmentCost") or 0) + float(s.get("insuranceCost") or 0)

        # Materiality check
        if cost < min_amount:
            skipped_materiality += 1
            continue

        carrier = s.get("carrierCode", "other")
        service = s.get("serviceCode", "")
        ship_date = (s.get("shipDate") or s.get("createDate") or "")[:10]

        debit_account = map_account(carrier, service, config)
        credit_account = {
            "name": accrued_liability["name"],
            "qboId": accrued_liability.get("qboId", "TBD"),
        }

        decisions.append(AccrualDecision(
            shipmentId=str(s.get("shipmentId")),
            requiresAccrual=True,
            accrualDate=month_end,
            reversalDate=reversal_date,
            accrualAmount=round(cost, 2),
            debitAccount=debit_account,
            creditAccount=credit_account,
            confidence=100,
            reasoning=(
                f"Label purchased {ship_date} (within {days_back}-day accrual window). "
                f"Carrier: {carrier}/{service}. Expense obligation incurred at ship date."
            ),
            carrierCode=carrier,
            serviceCode=service,
        ))

    if skipped_materiality:
        logger.info(f"Materiality filter: skipped {skipped_materiality} labels below ${min_amount}")

    total = sum(d.accrualAmount for d in decisions)
    logger.info(
        f"Generated {len(decisions)} accrual entries — "
        f"${total:,.2f} total | reversal date: {reversal_date}"
    )

    return decisions
