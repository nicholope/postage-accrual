#!/usr/bin/env python3
"""
main.py — Orchestrator
Postage Expense Accrual Automation

Usage:
    python3 main.py --month 2026-04 --dry-run     # Phases 1-3, no QBO writes
    python3 main.py --month 2026-04 --post         # Full pipeline, posts to QBO
    python3 main.py --review                        # Print current review_queue.json

Recommended close calendar:
    28th of month  → python3 main.py --month YYYY-MM --dry-run  (review output)
    30th of month  → python3 main.py --month YYYY-MM --post     (go live)
"""

import os
import sys
import json
import logging
import argparse
from datetime import datetime, date, timedelta
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

sys.path.insert(0, str(Path(__file__).parent / "src"))
from shipstation import ingest_shipments, mark_as_processed
from generate_journal import generate_accrual_decisions
from accrual_builder import build_journal_entries, write_ledger_file, build_accrual_summary
from ledger_validator import run_validation_gate, archive_ledger_file
from narrative import generate_narrative
from qbo_publisher import publish_to_qbo

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("main")

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
LEDGER_DIR = DATA_DIR / "ledger"
ARCHIVE_DIR = DATA_DIR / "ledger" / "archive"
OUTPUT_DIR = DATA_DIR
DB_PATH = DATA_DIR / "postage_accrual.db"
CONFIG_PATH = BASE_DIR / "config.yaml"


# ── Helpers ───────────────────────────────────────────────────────────────────

def load_config(path: str = str(CONFIG_PATH)) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def month_to_date_range(month: str) -> tuple[str, str]:
    year, mon = map(int, month.split("-"))
    start = date(year, mon, 1)
    end = date(year, mon + 1, 1) - timedelta(days=1) if mon < 12 else date(year, 12, 31)
    return start.isoformat(), end.isoformat()


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_review():
    review_path = OUTPUT_DIR / "review_queue.json"
    if not review_path.exists() or review_path.stat().st_size == 0:
        print("✅ No items in review queue.")
        return
    items = json.loads(review_path.read_text())
    if not items:
        print("✅ Review queue is empty.")
        return
    print(f"\n⚠️  Review Queue — {len(items)} items\n{'─'*60}")
    for item in items:
        print(f"  Shipment: {item.get('shipmentId')} | "
              f"Reason: {item.get('_skipReason', 'unknown')}")


def cmd_run(month: str, dry_run: bool, config: dict):
    mode = "DRY RUN" if dry_run else "LIVE"
    logger.info(f"{'='*60}")
    logger.info(f"Postage Accrual Pipeline — {month} [{mode}]")
    logger.info(f"{'='*60}")

    date_start, date_end = month_to_date_range(month)
    month_end = date_end
    config["month_end_date"] = month_end

    # ── Phase 1: Ingest ───────────────────────────────────────────────────────
    logger.info("\n📥 Phase 1: ShipStation Ingest")
    shipments = ingest_shipments(
        date_start=date_start,
        date_end=date_end,
        month_end=month_end,
        raw_dir=RAW_DIR,
        db_path=DB_PATH,
    )

    total_fetched = len(shipments)
    prepaid_excluded = sum(
        1 for s in json.loads((RAW_DIR / f"{date_start}_{date_end}_shipments.json").read_text())
        if s.get("carrierCode") == "ups_walleted"
    )
    zero_cost = sum(
        1 for s in shipments
        if (float(s.get("shipmentCost") or 0) + float(s.get("insuranceCost") or 0)) == 0
    )

    if not shipments:
        logger.info("No new shipments to process.")
        return

    logger.info(f"  {len(shipments)} eligible shipments")

    # ── Phase 2: Generate Journal Entries (deterministic) ─────────────────────
    logger.info("\n📋 Phase 2: Generate Accrual Entries")
    decisions = generate_accrual_decisions(shipments, config)

    if not decisions:
        logger.info("No shipments fall within accrual window. Done.")
        return

    total_accrued = sum(d.accrualAmount for d in decisions)
    logger.info(f"  {len(decisions)} entries | ${total_accrued:,.2f} total")

    # ── Phase 3: Ledger Validation ────────────────────────────────────────────
    logger.info("\n📒 Phase 3: Ledger Validation")

    # Convert decisions to journal entries
    from dataclasses import asdict
    # accrual_builder expects AccrualDecision-like objects — decisions are compatible
    entries = build_journal_entries(decisions, config.get("reversal_date_rule", "first_of_month"))

    ledger_path = LEDGER_DIR / f"batch_{month}.ledger"
    write_ledger_file(entries, ledger_path, month_end)

    passed, validation_result = run_validation_gate(ledger_path, OUTPUT_DIR)
    if not passed:
        logger.error(f"❌ Ledger validation failed. QBO posting halted.")
        return

    archive_ledger_file(ledger_path, ARCHIVE_DIR)
    logger.info(f"  ✅ Validation passed")

    # ── Claude Narrative ──────────────────────────────────────────────────────
    logger.info("\n🤖 Generating CPA Narrative")
    narrative_path = generate_narrative(
        decisions=decisions,
        month_end=month_end,
        total_shipments=total_fetched + prepaid_excluded,
        prepaid_excluded=prepaid_excluded,
        zero_cost_excluded=zero_cost,
        config=config,
        output_dir=OUTPUT_DIR,
    )
    if narrative_path:
        logger.info(f"  📄 {narrative_path}")

    if dry_run:
        logger.info(f"\n🛑 DRY RUN complete — QBO posting skipped")
        logger.info(f"   Ledger:    {ledger_path}")
        logger.info(f"   Narrative: {narrative_path}")
        return

    # ── Phase 4: QBO Publishing ───────────────────────────────────────────────
    logger.info("\n📤 Phase 4: QBO Publishing")
    pub_summary = publish_to_qbo(
        decisions=decisions,
        db_path=DB_PATH,
        output_dir=OUTPUT_DIR,
        dry_run=False,
    )

    mark_as_processed(shipments, DB_PATH, month_end)

    logger.info(f"\n{'='*60}")
    logger.info(f"✅ Pipeline complete — {month} [{mode}]")
    logger.info(f"   Accrued: ${total_accrued:,.2f} across {len(decisions)} labels")
    logger.info(f"   QBO entries posted: {pub_summary['posted']}")
    logger.info(f"{'='*60}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Postage Expense Accrual Automation")
    parser.add_argument("--month", help="Month to process (YYYY-MM)")
    parser.add_argument("--dry-run", action="store_true", help="Skip QBO posting")
    parser.add_argument("--post", action="store_true", help="Full pipeline including QBO")
    parser.add_argument("--review", action="store_true", help="Print review queue")
    parser.add_argument("--config", default=str(CONFIG_PATH), help="Path to config.yaml")
    args = parser.parse_args()

    config = load_config(args.config)

    if args.review:
        cmd_review()
        return

    if not args.month:
        parser.error("--month is required (e.g. --month 2026-04)")
    if not args.dry_run and not args.post:
        parser.error("Specify --dry-run or --post")

    cmd_run(args.month, dry_run=not args.post, config=config)


if __name__ == "__main__":
    main()
