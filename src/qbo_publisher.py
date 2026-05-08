"""
qbo_publisher.py — QBO Publishing Layer
Postage Expense Accrual Automation

Posts validated accrual and reversing journal entries to QuickBooks Online.
Both entries posted as separate API calls in the same batch run
(QBO API has no native auto-reversal flag).

Requires:
  - QBO_CLIENT_ID, QBO_CLIENT_SECRET, QBO_REALM_ID in .env
  - QBO_ACCESS_TOKEN, QBO_REFRESH_TOKEN in .env (from initial OAuth flow)
"""

import os
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import requests
from requests.auth import HTTPBasicAuth

logger = logging.getLogger(__name__)

QBO_BASE_URL = "https://sandbox-quickbooks.api.intuit.com/v3/company"
QBO_TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
TOKEN_EXPIRY_BUFFER_SECONDS = 300  # Refresh if within 5 min of expiry


# ── Token Management ──────────────────────────────────────────────────────────

class QBOTokenManager:
    """Manages OAuth 2.0 access/refresh token lifecycle."""

    def __init__(self):
        self.client_id = os.environ["QBO_CLIENT_ID"]
        self.client_secret = os.environ["QBO_CLIENT_SECRET"]
        self.realm_id = os.environ["QBO_REALM_ID"]
        self.access_token = os.environ.get("QBO_ACCESS_TOKEN", "")
        self.refresh_token = os.environ.get("QBO_REFRESH_TOKEN", "")
        self.token_expires_at = float(os.environ.get("QBO_TOKEN_EXPIRES_AT", "0"))

    def get_valid_token(self) -> str:
        """Return a valid access token, refreshing proactively if near expiry."""
        now = datetime.now().timestamp()
        if now >= (self.token_expires_at - TOKEN_EXPIRY_BUFFER_SECONDS):
            logger.info("Access token near expiry — refreshing...")
            self._refresh_access_token()
        return self.access_token

    def _refresh_access_token(self):
        """Exchange refresh token for new access + refresh token pair."""
        response = requests.post(
            QBO_TOKEN_URL,
            auth=HTTPBasicAuth(self.client_id, self.client_secret),
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
            },
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        data = response.json()

        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        expires_in = data.get("expires_in", 3600)
        self.token_expires_at = datetime.now().timestamp() + expires_in

        # Update environment (caller should persist to .env in production)
        os.environ["QBO_ACCESS_TOKEN"] = self.access_token
        os.environ["QBO_REFRESH_TOKEN"] = self.refresh_token
        os.environ["QBO_TOKEN_EXPIRES_AT"] = str(self.token_expires_at)
        logger.info("✅ Token refreshed successfully")


# ── COA Pre-Check ─────────────────────────────────────────────────────────────

def verify_account_exists(token_manager: QBOTokenManager, qbo_id: str) -> bool:
    """Verify a QBO account ID exists before posting."""
    realm_id = token_manager.realm_id
    token = token_manager.get_valid_token()
    url = f"{QBO_BASE_URL}/{realm_id}/account/{qbo_id}"

    response = requests.get(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        params={"minorversion": "65"},
    )

    if response.status_code == 200:
        return True
    elif response.status_code == 404:
        logger.warning(f"QBO account ID {qbo_id} not found")
        return False
    else:
        response.raise_for_status()
        return False


def preflight_coa_check(
    decisions: list,
    token_manager: QBOTokenManager,
    output_dir: Path
) -> tuple[list, list]:
    """
    Verify all account IDs in approved decisions exist in QBO.
    Returns (verified_decisions, failed_decisions).
    Failed decisions written to review_queue.json.
    """
    verified = []
    failed = []
    checked_ids = {}  # Cache results to avoid repeat API calls

    for d in decisions:
        debit_id = d.debitAccount.get("qboId")
        credit_id = d.creditAccount.get("qboId")

        for acct_id, acct_name in [(debit_id, d.debitAccount.get("name")),
                                    (credit_id, d.creditAccount.get("name"))]:
            if acct_id not in checked_ids:
                checked_ids[acct_id] = verify_account_exists(token_manager, acct_id)

            if not checked_ids[acct_id]:
                logger.error(f"Account not found in QBO: {acct_name} (ID: {acct_id})")
                failed.append(d)
                break
        else:
            verified.append(d)

    if failed:
        review_path = output_dir / "review_queue.json"
        existing = []
        if review_path.exists():
            existing = json.loads(review_path.read_text())
        for d in failed:
            from dataclasses import asdict
            existing.append({**asdict(d), "_skipReason": "QBO account ID not found"})
        review_path.write_text(json.dumps(existing, indent=2))
        logger.warning(f"{len(failed)} decisions halted — QBO account IDs missing")

    return verified, failed


# ── Journal Entry Payload Builder ─────────────────────────────────────────────

def build_je_payload(
    txn_date: str,
    description: str,
    debit_account_id: str,
    debit_account_name: str,
    credit_account_id: str,
    credit_account_name: str,
    amount: float,
    shipment_id: str,
) -> dict:
    """Build a QBO JournalEntry API payload."""
    return {
        "TxnDate": txn_date,
        "Adjustment": False,
        "PrivateNote": f"Auto-generated | ShipStation #{shipment_id} | postage-accrual pipeline",
        "Line": [
            {
                "DetailType": "JournalEntryLineDetail",
                "Amount": amount,
                "Description": description,
                "JournalEntryLineDetail": {
                    "PostingType": "Debit",
                    "AccountRef": {
                        "value": debit_account_id,
                        "name": debit_account_name,
                    },
                },
            },
            {
                "DetailType": "JournalEntryLineDetail",
                "Amount": amount,
                "Description": description,
                "JournalEntryLineDetail": {
                    "PostingType": "Credit",
                    "AccountRef": {
                        "value": credit_account_id,
                        "name": credit_account_name,
                    },
                },
            },
        ],
    }


# ── QBO API Post ──────────────────────────────────────────────────────────────

def post_journal_entry(
    payload: dict,
    token_manager: QBOTokenManager,
) -> dict:
    """Post a single JournalEntry to QBO. Returns the API response."""
    realm_id = token_manager.realm_id
    token = token_manager.get_valid_token()
    url = f"{QBO_BASE_URL}/{realm_id}/journalentry"

    response = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        params={"minorversion": "65"},
        json=payload,
    )

    if response.status_code not in (200, 201):
        logger.error(f"QBO API error {response.status_code}: {response.text[:300]}")
        response.raise_for_status()

    return response.json()


# ── SQLite Dedup Log ──────────────────────────────────────────────────────────

def log_posted_entry(
    db_path: Path,
    shipment_id: str,
    entry_type: str,
    qbo_txn_id: str,
    amount: float,
    txn_date: str,
):
    """Record a successfully posted QBO entry in SQLite for reconciliation."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS posted_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shipment_id TEXT NOT NULL,
            entry_type TEXT NOT NULL,
            qbo_txn_id TEXT NOT NULL,
            amount REAL NOT NULL,
            txn_date TEXT NOT NULL,
            posted_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        INSERT INTO posted_entries
        (shipment_id, entry_type, qbo_txn_id, amount, txn_date, posted_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        shipment_id, entry_type, qbo_txn_id,
        amount, txn_date,
        datetime.now().isoformat()
    ))
    conn.commit()
    conn.close()


def is_already_posted(db_path: Path, shipment_id: str, entry_type: str) -> bool:
    """Check if a shipment entry has already been posted to QBO."""
    if not db_path.exists():
        return False
    conn = sqlite3.connect(str(db_path))
    # Ensure table exists before querying
    conn.execute("""
        CREATE TABLE IF NOT EXISTS posted_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shipment_id TEXT NOT NULL,
            entry_type TEXT NOT NULL,
            qbo_txn_id TEXT NOT NULL,
            amount REAL NOT NULL,
            txn_date TEXT NOT NULL,
            posted_at TEXT NOT NULL
        )
    """)
    conn.commit()
    row = conn.execute(
        "SELECT 1 FROM posted_entries WHERE shipment_id=? AND entry_type=?",
        (shipment_id, entry_type)
    ).fetchone()
    conn.close()
    return row is not None


# ── Main Publisher ────────────────────────────────────────────────────────────

def publish_to_qbo(
    decisions: list,
    db_path: Path,
    output_dir: Path,
    dry_run: bool = False,
) -> dict:
    """
    Post accrual + reversing entries for all approved decisions.
    Returns summary dict with counts and any errors.

    Both entries posted as separate calls (QBO has no native auto-reversal via API).
    QBO transaction IDs stored in SQLite alongside shipmentId for reconciliation.
    """
    summary = {
        "posted": 0,
        "skipped_dedup": 0,
        "errors": [],
        "qbo_txn_ids": [],
    }

    if dry_run:
        logger.info("[DRY RUN] Skipping all QBO API calls")
        for d in decisions:
            logger.info(
                f"  [DRY RUN] Would post: accrual ${d.accrualAmount:.2f} "
                f"on {d.accrualDate} + reversal on {d.reversalDate} "
                f"for shipment {d.shipmentId}"
            )
        summary["posted"] = len(decisions) * 2
        return summary

    token_manager = QBOTokenManager()

    # COA pre-check
    verified, failed = preflight_coa_check(decisions, token_manager, output_dir)
    if failed:
        logger.warning(f"Skipping {len(failed)} decisions due to missing QBO accounts")

    for d in verified:
        debit_id = d.debitAccount.get("qboId")
        debit_name = d.debitAccount.get("name")
        credit_id = d.creditAccount.get("qboId")
        credit_name = d.creditAccount.get("name")

        # ── Accrual Entry ──────────────────────────────────────────────────────
        if not is_already_posted(db_path, d.shipmentId, "accrual"):
            try:
                accrual_payload = build_je_payload(
                    txn_date=d.accrualDate,
                    description=f"Accrued Postage - {debit_name.split(':')[-1]} #{d.shipmentId}",
                    debit_account_id=debit_id,
                    debit_account_name=debit_name,
                    credit_account_id=credit_id,
                    credit_account_name=credit_name,
                    amount=d.accrualAmount,
                    shipment_id=d.shipmentId,
                )
                accrual_resp = post_journal_entry(accrual_payload, token_manager)
                accrual_txn_id = accrual_resp["JournalEntry"]["Id"]

                log_posted_entry(
                    db_path, d.shipmentId, "accrual",
                    accrual_txn_id, d.accrualAmount, d.accrualDate
                )
                summary["posted"] += 1
                summary["qbo_txn_ids"].append(accrual_txn_id)
                logger.info(f"✅ Accrual posted: #{d.shipmentId} → QBO TxnID {accrual_txn_id}")

            except Exception as e:
                logger.error(f"❌ Failed to post accrual for {d.shipmentId}: {e}")
                summary["errors"].append({"shipmentId": d.shipmentId, "type": "accrual", "error": str(e)})
                continue  # Skip reversal if accrual failed
        else:
            logger.info(f"Skipping duplicate accrual: {d.shipmentId}")
            summary["skipped_dedup"] += 1

        # ── Reversing Entry ────────────────────────────────────────────────────
        if not is_already_posted(db_path, d.shipmentId, "reversal"):
            try:
                reversal_payload = build_je_payload(
                    txn_date=d.reversalDate,
                    description=f"Reversing - Accrued Postage #{d.shipmentId}",
                    debit_account_id=credit_id,   # Flip debit/credit
                    debit_account_name=credit_name,
                    credit_account_id=debit_id,
                    credit_account_name=debit_name,
                    amount=d.accrualAmount,
                    shipment_id=d.shipmentId,
                )
                reversal_resp = post_journal_entry(reversal_payload, token_manager)
                reversal_txn_id = reversal_resp["JournalEntry"]["Id"]

                log_posted_entry(
                    db_path, d.shipmentId, "reversal",
                    reversal_txn_id, d.accrualAmount, d.reversalDate
                )
                summary["posted"] += 1
                summary["qbo_txn_ids"].append(reversal_txn_id)
                logger.info(f"✅ Reversal posted: #{d.shipmentId} → QBO TxnID {reversal_txn_id}")

            except Exception as e:
                logger.error(f"❌ Failed to post reversal for {d.shipmentId}: {e}")
                summary["errors"].append({"shipmentId": d.shipmentId, "type": "reversal", "error": str(e)})
        else:
            logger.info(f"Skipping duplicate reversal: {d.shipmentId}")
            summary["skipped_dedup"] += 1

    return summary
