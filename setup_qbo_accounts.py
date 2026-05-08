#!/usr/bin/env python3
"""
setup_qbo_accounts.py — Create QBO Chart of Accounts
Postage Expense Accrual Automation

Creates all required shipping expense and accrued liability accounts
in QBO sandbox, then updates config.yaml with the real account IDs.

Run once after OAuth setup:
    python3 setup_qbo_accounts.py
"""

import os
import json
import requests
import yaml
from dotenv import load_dotenv

load_dotenv()

SANDBOX_URL = "https://sandbox-quickbooks.api.intuit.com/v3/company"
CONFIG_PATH = "config.yaml"

# Accounts to create
ACCOUNTS_TO_CREATE = [
    {
        "Name": "Shipping - FedEx Home Delivery",
        "AccountType": "Expense",
        "AccountSubType": "ShippingFreightDelivery",
        "config_key": "Expenses:Shipping:FedEx:HomeDelivery",
    },
    {
        "Name": "Shipping - FedEx Ground",
        "AccountType": "Expense",
        "AccountSubType": "ShippingFreightDelivery",
        "config_key": "Expenses:Shipping:FedEx:Ground",
    },
    {
        "Name": "Shipping - FedEx 2Day",
        "AccountType": "Expense",
        "AccountSubType": "ShippingFreightDelivery",
        "config_key": "Expenses:Shipping:FedEx:2Day",
    },
    {
        "Name": "Shipping - UPS Ground",
        "AccountType": "Expense",
        "AccountSubType": "ShippingFreightDelivery",
        "config_key": "Expenses:Shipping:UPS:Ground",
    },
    {
        "Name": "Shipping - USPS Ground Advantage",
        "AccountType": "Expense",
        "AccountSubType": "ShippingFreightDelivery",
        "config_key": "Expenses:Shipping:USPS:GroundAdvantage",
    },
    {
        "Name": "Shipping - Other",
        "AccountType": "Expense",
        "AccountSubType": "ShippingFreightDelivery",
        "config_key": "Expenses:Shipping:Other",
    },
    {
        "Name": "Accrued Shipping",
        "AccountType": "Other Current Liability",
        "AccountSubType": "OtherCurrentLiabilities",
        "config_key": "Liabilities:AccruedShipping",
    },
]


def get_headers() -> dict:
    token = os.environ["QBO_ACCESS_TOKEN"]
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def create_account(realm_id: str, account: dict) -> dict:
    """Create a single account in QBO. Returns the created account with ID."""
    payload = {
        "Name": account["Name"],
        "AccountType": account["AccountType"],
        "AccountSubType": account["AccountSubType"],
    }
    resp = requests.post(
        f"{SANDBOX_URL}/{realm_id}/account",
        headers=get_headers(),
        params={"minorversion": "65"},
        json=payload,
    )

    if resp.status_code in (200, 201):
        created = resp.json().get("Account", {})
        return {"id": created["Id"], "name": created["Name"]}
    else:
        # Check if account already exists
        if "Duplicate" in resp.text or "6240" in resp.text:
            return None
        resp.raise_for_status()


def update_config(id_map: dict):
    """Update config.yaml with real QBO account IDs."""
    with open(CONFIG_PATH) as f:
        config = yaml.safe_load(f)

    # Update shipping expense accounts
    for acct in config["accounts"]["shipping_expense"]:
        ledger_name = acct["name"]
        if ledger_name in id_map:
            acct["qboId"] = id_map[ledger_name]

    # Update accrued liability
    liability_name = config["accounts"]["accrued_liability"]["name"]
    if liability_name in id_map:
        config["accounts"]["accrued_liability"]["qboId"] = id_map[liability_name]

    with open(CONFIG_PATH, "w") as f:
        yaml.dump(config, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

    print(f"\n✅ config.yaml updated with real QBO account IDs")


def main():
    realm_id = os.environ["QBO_REALM_ID"]
    print("=" * 60)
    print("QBO Account Setup — postage-accrual (Sandbox)")
    print("=" * 60)
    print(f"Realm ID: {realm_id}\n")

    id_map = {}

    for acct in ACCOUNTS_TO_CREATE:
        print(f"Creating: {acct['Name']} ({acct['AccountType']})...")
        result = create_account(realm_id, acct)
        if result:
            print(f"  ✅ Created — ID: {result['id']}")
            id_map[acct["config_key"]] = result["id"]
        else:
            print(f"  ⚠️  Already exists or skipped")

    if id_map:
        print(f"\nAccount ID map:")
        for k, v in id_map.items():
            print(f"  {k}: {v}")
        update_config(id_map)
    else:
        print("\n⚠️  No accounts created — all may already exist")

    print("\n✅ Done. Run the pipeline:")
    print("   python3 main.py --month 2026-04 --dry-run")


if __name__ == "__main__":
    main()
