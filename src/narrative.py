"""
narrative.py — Claude CPA Narrative Generator
Postage Expense Accrual Automation

Claude's role in this pipeline:
  - Receives final journal entry data
  - Produces a professional CPA-ready accrual summary
  - Flags anomalies (cost spikes, carrier mix shifts, zero-cost volume)
  - Explains methodology in plain language for controller review
"""

import os
import json
import logging
from datetime import datetime
from pathlib import Path

import anthropic

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an expert accounting assistant specializing in e-commerce operations.
Your job is to review postage accrual data and produce a clean, professional month-end
summary for controller and CPA review. Be concise, flag anomalies, and write in plain
professional language. No fluff."""


def build_narrative_prompt(
    decisions: list,
    month_end: str,
    total_shipments: int,
    prepaid_excluded: int,
    zero_cost_excluded: int,
    config: dict,
) -> str:
    total_accrued = sum(d.accrualAmount for d in decisions)
    reversal_date = decisions[0].reversalDate if decisions else "N/A"
    window_days = config.get('accrual_window_days', 7)

    # Carrier breakdown
    by_carrier: dict[str, dict] = {}
    for d in decisions:
        carrier = d.carrierCode
        if carrier not in by_carrier:
            by_carrier[carrier] = {"count": 0, "amount": 0.0, "services": set()}
        by_carrier[carrier]["count"] += 1
        by_carrier[carrier]["amount"] += d.accrualAmount
        by_carrier[carrier]["services"].add(d.serviceCode)

    carrier_lines = []
    for carrier, data in sorted(by_carrier.items(), key=lambda x: -x[1]["amount"]):
        avg = data["amount"] / data["count"]
        services = ", ".join(sorted(data["services"]))
        carrier_lines.append(
            f"  {carrier}: {data['count']} labels | "
            f"${data['amount']:,.2f} total | "
            f"${avg:.2f} avg | services: {services}"
        )

    # Anomaly detection — do it here so Claude has clean inputs
    high_cost = [d for d in decisions if d.accrualAmount > 200]
    high_cost_lines = [
        f"  #{d.shipmentId}: ${d.accrualAmount:.2f} ({d.carrierCode}/{d.serviceCode})"
        for d in sorted(high_cost, key=lambda x: -x.accrualAmount)
    ]

    # Carrier avg cost anomaly (flag if avg > $100)
    high_avg_carriers = [
        f"  {c}: ${d['amount']/d['count']:.2f} avg"
        for c, d in by_carrier.items()
        if d["amount"] / d["count"] > 100
    ]

    # Top 5 highest cost labels
    top5 = sorted(decisions, key=lambda d: -d.accrualAmount)[:5]
    top5_lines = [
        f"  #{d.shipmentId}: ${d.accrualAmount:.2f} ({d.carrierCode}/{d.serviceCode})"
        for d in top5
    ]

    return f"""Generate a month-end postage accrual summary for controller review.

ENTITY: {config.get('entity_name', 'Your Company')}
MONTH-END: {month_end}
REVERSAL DATE: {reversal_date}
ACCRUAL WINDOW: Last {window_days} days of month ({month_end[:8]}{int(month_end[8:])-window_days+1:02d} – {month_end})

PIPELINE SUMMARY:
  Total shipments fetched (full month): {total_shipments}
  Prepaid wallet labels excluded (ups_walleted): {prepaid_excluded}
  Zero-cost labels excluded: {zero_cost_excluded}
  Labels in accrual window with cost >= ${config.get('min_accrual_amount', 5)}: {len(decisions)}
  Total accrual amount: ${total_accrued:,.2f}

CARRIER BREAKDOWN:
{chr(10).join(carrier_lines)}

TOP 5 HIGHEST COST LABELS:
{chr(10).join(top5_lines)}

ANOMALY INPUTS (pre-detected):
  Labels over $200: {len(high_cost)}
{chr(10).join(high_cost_lines) if high_cost_lines else '  None'}
  Carriers with avg cost > $100:
{chr(10).join(high_avg_carriers) if high_avg_carriers else '  None'}

Please produce a ## Postage Accrual Summary in markdown with these exact sections:

1. **Overview** — single table: reporting period, total shipments, labels accrued,
   total accrual, reversal date
2. **Carrier Breakdown** — table with columns: Carrier | Service | Labels | Total | Avg/Label | % of Total
3. **Exclusions** — one-line each explaining why prepaid and zero-cost were excluded
4. **Methodology** — 2 sentences max: expense recognized at ship date per accrual basis;
   7-day window captures labels shipped near month-end whose carrier invoices
   may not be received until the following period
5. **Anomaly Flags** — use the pre-detected inputs above; if none, state "No anomalies detected"
6. **Reversal Confirmation** — one line confirming {reversal_date} reversal
7. **Disclaimer** — one line

Be precise. Use exact numbers from the data provided. No estimates or approximations."""


def generate_narrative(
    decisions: list,
    month_end: str,
    total_shipments: int,
    prepaid_excluded: int,
    zero_cost_excluded: int,
    config: dict,
    output_dir: Path,
) -> Path:
    """
    Generate CPA narrative summary using Claude.
    Saves to output_dir/accrual_summary_YYYY-MM.md
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise EnvironmentError("ANTHROPIC_API_KEY not set")

    if not decisions:
        logger.info("No accrual decisions — skipping narrative generation")
        return None

    month_str = month_end[:7]  # YYYY-MM
    output_path = output_dir / f"accrual_summary_{month_str}.md"

    logger.info("Generating CPA narrative with Claude...")

    client = anthropic.Anthropic(api_key=api_key)
    message = client.messages.create(
        model="claude-haiku-4-5",
        max_tokens=2048,
        system=SYSTEM_PROMPT,
        messages=[{
            "role": "user",
            "content": build_narrative_prompt(
                decisions, month_end, total_shipments,
                prepaid_excluded, zero_cost_excluded, config
            )
        }],
    )

    response_text = message.content[0].text

    header = (
        f"# Postage Accrual Package — {config.get('entity_name', 'Your Company')}\n"
        f"**Month-End:** {month_end}  \n"
        f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M')}  \n"
        f"**Source:** ShipStation API → Ledger CLI → Claude AI  \n\n"
        f"---\n\n"
    )

    output_path.write_text(header + response_text)
    logger.info(f"✅ Narrative saved: {output_path}")
    return output_path
