"""
ledger_validator.py — Ledger CLI Validation Layer
Postage Expense Accrual Automation

Validates every Claude-generated journal entry via Ledger CLI
before anything touches QBO. Three-way gate:
  ✅ Exit 0, balanced     → proceed to QBO
  ❌ Non-zero exit        → log error, skip QBO, alert
  🆕 Unknown account      → queue for COA addition review
"""

import subprocess
import logging
import json
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

# Known account prefixes — entries outside these flag for COA review
KNOWN_ACCOUNT_PREFIXES = [
    "Expenses:Shipping",
    "Liabilities:AccruedShipping",
]


# ── Validation ────────────────────────────────────────────────────────────────

def validate_ledger_file(ledger_path: Path) -> dict:
    """
    Run `ledger balance` on a .ledger file.
    Returns a result dict with status, output, errors.

    Status values:
      "ok"              → balanced, proceed to QBO
      "ledger_error"    → Ledger rejected the file
      "unknown_account" → Entry references account not in known prefixes
    """
    result = {
        "status": None,
        "ledger_path": str(ledger_path),
        "stdout": "",
        "stderr": "",
        "unknown_accounts": [],
        "validated_at": datetime.now().isoformat(),
    }

    if not ledger_path.exists():
        result["status"] = "ledger_error"
        result["stderr"] = f"File not found: {ledger_path}"
        return result

    # Run ledger balance
    proc = subprocess.run(
        ["ledger", "-f", str(ledger_path), "bal"],
        capture_output=True,
        text=True,
    )

    result["stdout"] = proc.stdout
    result["stderr"] = proc.stderr

    if proc.returncode != 0:
        logger.error(f"Ledger validation failed: {proc.stderr}")
        result["status"] = "ledger_error"
        return result

    # Check for unknown accounts in the file
    unknown = _check_unknown_accounts(ledger_path)
    if unknown:
        result["status"] = "unknown_account"
        result["unknown_accounts"] = unknown
        logger.warning(f"Unknown accounts found: {unknown}")
        return result

    result["status"] = "ok"
    logger.info(f"✅ Ledger validation passed: {ledger_path.name}")
    return result


def _check_unknown_accounts(ledger_path: Path) -> list[str]:
    """
    Parse the ledger file and flag any account names not matching
    known prefixes. Returns list of unknown account names.
    """
    unknown = []
    content = ledger_path.read_text()

    for line in content.splitlines():
        line = line.strip()
        # Account lines start with a known pattern (spaces + account name + amount)
        if line.startswith(";") or not line:
            continue
        # Check lines that look like posting lines (contain $ and a colon)
        if "$" in line and ":" in line:
            parts = line.split()
            # Find the account name token (before the $ amount)
            for i, token in enumerate(parts):
                if "$" in token:
                    account = " ".join(parts[:i]).strip()
                    if account and not any(
                        account.startswith(prefix)
                        for prefix in KNOWN_ACCOUNT_PREFIXES
                    ):
                        if account not in unknown:
                            unknown.append(account)
                    break

    return unknown


# ── Three-Way Gate ────────────────────────────────────────────────────────────

def run_validation_gate(
    ledger_path: Path,
    output_dir: Path
) -> tuple[bool, dict]:
    """
    Three-way gate:
      ✅ ok              → returns (True, result)
      ❌ ledger_error    → logs, writes error report, returns (False, result)
      🆕 unknown_account → writes to coa_review.json, returns (False, result)
    """
    result = validate_ledger_file(ledger_path)

    if result["status"] == "ok":
        return True, result

    elif result["status"] == "ledger_error":
        error_path = output_dir / f"validation_error_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        error_path.write_text(json.dumps(result, indent=2))
        logger.error(
            f"❌ Ledger validation failed. Error report: {error_path}\n"
            f"   stderr: {result['stderr'][:300]}"
        )
        return False, result

    elif result["status"] == "unknown_account":
        coa_path = output_dir / "coa_review.json"
        existing = []
        if coa_path.exists():
            existing = json.loads(coa_path.read_text())

        for acct in result["unknown_accounts"]:
            if acct not in [e.get("account") for e in existing]:
                existing.append({
                    "account": acct,
                    "detected_in": str(ledger_path.name),
                    "detected_at": result["validated_at"],
                    "action_needed": "Add to QBO COA and config.yaml, then rerun",
                })

        coa_path.write_text(json.dumps(existing, indent=2))
        logger.warning(
            f"🆕 Unknown accounts queued for COA review: {result['unknown_accounts']}\n"
            f"   See: {coa_path}"
        )
        return False, result

    return False, result


# ── Archive ───────────────────────────────────────────────────────────────────

def archive_ledger_file(ledger_path: Path, archive_dir: Path) -> Path:
    """
    Copy validated .ledger file to archive with timestamp.
    These become the permanent plain-text audit trail.
    """
    archive_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = ledger_path.stem
    archive_path = archive_dir / f"{stem}_{timestamp}.ledger"
    archive_path.write_text(ledger_path.read_text())
    logger.info(f"📁 Archived: {archive_path}")
    return archive_path
