"""
shipstation.py — ShipStation API Ingest Layer
Postage Expense Accrual Automation

Pulls label purchases for a given date range from ShipStation v1 REST API.
Handles pagination, deduplication, and raw JSON archival.
"""

import os
import json
import logging
import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

SS_BASE_URL = "https://ssapi.shipstation.com"
PAGE_SIZE = 500


# ── Auth ──────────────────────────────────────────────────────────────────────

def get_auth() -> tuple[str, str]:
    """Return (api_key, api_secret) from environment."""
    key = os.environ.get("SHIPSTATION_API_KEY")
    secret = os.environ.get("SHIPSTATION_API_SECRET")
    if not key or not secret:
        raise EnvironmentError("SHIPSTATION_API_KEY and SHIPSTATION_API_SECRET must be set")
    return key, secret


# ── Fetch Shipments ───────────────────────────────────────────────────────────

def fetch_shipments(date_start: str, date_end: str) -> list[dict]:
    """
    Pull all shipments for a date range from ShipStation API.
    Handles pagination automatically (500 records/page).

    Args:
        date_start: "YYYY-MM-DD" start of range (inclusive)
        date_end:   "YYYY-MM-DD" end of range (inclusive)

    Returns:
        List of shipment dicts with all fields.
    """
    auth = get_auth()
    all_shipments = []
    page = 1

    logger.info(f"Fetching ShipStation shipments: {date_start} → {date_end}")

    while True:
        response = requests.get(
            f"{SS_BASE_URL}/shipments",
            auth=auth,
            params={
                "createDateStart": f"{date_start} 00:00:00",
                "createDateEnd": f"{date_end} 23:59:59",
                "includeShipmentItems": False,
                "pageSize": PAGE_SIZE,
                "page": page,
            },
        )
        response.raise_for_status()
        data = response.json()

        shipments = data.get("shipments", [])
        total = data.get("total", 0)
        all_shipments.extend(shipments)

        logger.info(f"  Page {page}: {len(shipments)} records (total: {total})")

        # Check if we've fetched everything
        if len(all_shipments) >= total or len(shipments) < PAGE_SIZE:
            break

        page += 1

    logger.info(f"Fetched {len(all_shipments)} total shipments")
    return all_shipments


# ── Carrier Filter ──────────────────────────────────────────────────────────────

# Carriers billed via prepaid wallet — expense recognized at label purchase,
# no month-end accrual needed
PREPAID_CARRIERS = {"ups_walleted"}


def filter_prepaid_carriers(shipments: list[dict]) -> tuple[list[dict], int]:
    """Remove prepaid wallet shipments — these are expensed at purchase, not accrued."""
    accrual_eligible = [s for s in shipments if s.get("carrierCode") not in PREPAID_CARRIERS]
    excluded = len(shipments) - len(accrual_eligible)
    if excluded:
        logger.info(f"Prepaid filter: excluded {excluded} wallet shipments (ups_walleted)")
    return accrual_eligible, excluded


# ── Deduplication ─────────────────────────────────────────────────────────────

def init_dedup_db(db_path: Path):
    """Initialize SQLite dedup log."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS processed_shipments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shipment_id TEXT UNIQUE NOT NULL,
            shipment_hash TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            month_end TEXT
        )
    """)
    conn.commit()
    conn.close()


def shipment_hash(shipment: dict) -> str:
    """Generate a stable hash for a shipment record."""
    key = f"{shipment.get('shipmentId')}:{shipment.get('shipmentCost')}:{shipment.get('shipDate')}"
    return hashlib.sha256(key.encode()).hexdigest()


def filter_unprocessed(
    shipments: list[dict],
    db_path: Path,
    month_end: str
) -> tuple[list[dict], int]:
    """
    Filter out already-processed shipments.
    Returns (unprocessed_shipments, skipped_count).
    """
    init_dedup_db(db_path)
    conn = sqlite3.connect(str(db_path))

    unprocessed = []
    skipped = 0

    for s in shipments:
        sid = str(s.get("shipmentId"))
        row = conn.execute(
            "SELECT 1 FROM processed_shipments WHERE shipment_id=?", (sid,)
        ).fetchone()

        if row:
            skipped += 1
        else:
            unprocessed.append(s)

    conn.close()

    if skipped:
        logger.info(f"Dedup filter: skipped {skipped} already-processed shipments")

    return unprocessed, skipped


def mark_as_processed(shipments: list[dict], db_path: Path, month_end: str):
    """Mark shipments as processed in SQLite dedup log."""
    conn = sqlite3.connect(str(db_path))
    for s in shipments:
        sid = str(s.get("shipmentId"))
        h = shipment_hash(s)
        try:
            conn.execute(
                "INSERT OR IGNORE INTO processed_shipments "
                "(shipment_id, shipment_hash, fetched_at, month_end) VALUES (?,?,?,?)",
                (sid, h, datetime.now().isoformat(), month_end)
            )
        except Exception as e:
            logger.warning(f"Could not mark shipment {sid} as processed: {e}")
    conn.commit()
    conn.close()


# ── Raw Archive ───────────────────────────────────────────────────────────────

def save_raw(shipments: list[dict], output_dir: Path, date_start: str, date_end: str) -> Path:
    """Save raw API response to data/raw/ for auditability."""
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{date_start}_{date_end}_shipments.json"
    path = output_dir / filename
    path.write_text(json.dumps(shipments, indent=2))
    logger.info(f"Raw data saved: {path} ({len(shipments)} records)")
    return path


# ── Main Ingest ───────────────────────────────────────────────────────────────

def ingest_shipments(
    date_start: str,
    date_end: str,
    month_end: str,
    raw_dir: Path,
    db_path: Path,
) -> list[dict]:
    """
    Full ingest pipeline:
      1. Fetch from ShipStation API
      2. Save raw JSON
      3. Filter already-processed (dedup)
      4. Return unprocessed shipments

    Args:
        date_start:  Fetch start date "YYYY-MM-DD"
        date_end:    Fetch end date "YYYY-MM-DD"
        month_end:   Month-end date for dedup log context
        raw_dir:     Directory for raw JSON archive
        db_path:     Path to SQLite dedup database

    Returns:
        List of unprocessed shipment records ready for classification.
    """
    shipments = fetch_shipments(date_start, date_end)
    save_raw(shipments, raw_dir, date_start, date_end)

    # Exclude prepaid wallet carriers (expensed at purchase, not accrued)
    shipments, prepaid_excluded = filter_prepaid_carriers(shipments)

    unprocessed, skipped = filter_unprocessed(shipments, db_path, month_end)
    logger.info(
        f"Ingest complete: {len(unprocessed)} eligible, "
        f"{prepaid_excluded} prepaid excluded, {skipped} dedup skipped"
    )
    return unprocessed
