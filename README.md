# postage-accrual

**Postage Expense Accrual Automation** — An end-to-end pipeline that pulls ShipStation label data, generates month-end accrual and reversing journal entries via Ledger CLI, produces a CPA-ready narrative with Claude AI, and posts validated entries directly to QuickBooks Online.

Built for e-commerce businesses on carrier accounts (FedEx, UPS, USPS) where postage invoices arrive after month-end close.

---

## What It Does

At month-end, postage labels shipped in the last 7 days may not yet be invoiced by the carrier. This pipeline automates the accrual:

1. **Pulls shipment data** from ShipStation API for the full month
2. **Filters** out prepaid wallet labels (already expensed) and zero-cost labels
3. **Identifies accrual candidates** — labels shipped within the configurable window (default: last 7 days of month)
4. **Generates journal entries** — accrual dated month-end + reversing entry dated 1st of next month
5. **Validates via Ledger CLI** — double-entry check before anything touches QBO
6. **Generates a CPA narrative** with Claude AI — carrier breakdown, anomaly flags, methodology note
7. **Posts to QuickBooks Online** — individual journal entries per shipment with QBO TxnIDs stored for reconciliation

---

## Outputs

| File | Purpose |
|------|---------|
| `data/ledger/batch_YYYY-MM.ledger` | Validated Ledger CLI journal entries |
| `data/accrual_summary_YYYY-MM.md` | CPA-ready narrative (Claude AI) |
| `data/postage_accrual.db` | SQLite log — dedup + QBO TxnID reconciliation |
| `data/raw/YYYY-MM-DD_shipments.json` | Raw ShipStation API response (audit trail) |

---

## Requirements

- Python 3.10+
- [Ledger CLI](https://ledger-cli.org/) (`brew install ledger`)
- ShipStation account with API access
- QuickBooks Online account + Intuit Developer app (OAuth 2.0)
- Anthropic API key

---

## Setup

**1. Clone and create virtual environment**
```bash
git clone https://github.com/nicholope/postage-accrual.git
cd postage-accrual
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**2. Configure credentials**
```bash
cp .env.example .env
```
Edit `.env` with your keys — see `.env.example` for all required values. Never commit `.env`.

**3. QBO OAuth setup (one-time)**
```bash
python3 oauth_setup.py
```
Opens browser → authorize app → tokens saved to `.env` automatically.

**4. Create QBO accounts (one-time)**
```bash
python3 setup_qbo_accounts.py
```
Creates shipping expense and accrued liability accounts in QBO, updates `config.yaml` with real account IDs.

---

## Usage

**Dry run — safe preview, no QBO writes**
```bash
python3 main.py --month 2026-04 --dry-run
```

**Live run — full pipeline including QBO posting**
```bash
python3 main.py --month 2026-04 --post
```

**Review flagged items**
```bash
python3 main.py --review
```

---

## Configuration

Edit `config.yaml` before each month-close run:

```yaml
month_end_date: "2026-04-30"       # Target month-end
accrual_window_days: 7             # Days back from month-end to capture
min_accrual_amount: 5.00           # Materiality threshold
reversal_date_rule: first_of_month # or first_business_day
```

---

## Project Structure

```
postage-accrual/
├── src/
│   ├── shipstation.py        # ShipStation API ingest + dedup
│   ├── generate_journal.py   # Deterministic accrual entry generator
│   ├── accrual_builder.py    # Ledger CLI journal file writer
│   ├── ledger_validator.py   # Ledger CLI validation (three-way gate)
│   ├── narrative.py          # Claude AI CPA narrative generator
│   └── qbo_publisher.py      # QBO OAuth + journal entry posting
├── data/
│   ├── raw/                  # Raw ShipStation responses (gitignored)
│   ├── ledger/               # Generated .ledger files (gitignored)
│   └── postage_accrual.db    # SQLite dedup + reconciliation (gitignored)
├── main.py                   # Orchestrator
├── oauth_setup.py            # One-time QBO OAuth flow
├── setup_qbo_accounts.py     # One-time QBO COA creation
├── config.yaml               # Month-close configuration
├── .env.example              # Credentials template
└── requirements.txt          # Python dependencies
```

---

## Carrier Support

| Carrier | Service | Accrual Eligible |
|---------|---------|-----------------|
| FedEx | Home Delivery, Ground, 2Day | ✅ |
| UPS | Ground | ✅ |
| USPS (via Stamps.com) | Ground Advantage | ✅ |
| UPS Walleted | Ground Saver | ❌ Prepaid — excluded |

Prepaid wallet labels (billed at purchase via ShipStation wallet) are excluded — expense is already recognized at label purchase, no accrual needed.

---

## Recommended Close Calendar

| Day | Action |
|-----|--------|
| 28th | `python3 main.py --month YYYY-MM --dry-run` — review ledger + narrative |
| 30th | `python3 main.py --month YYYY-MM --post` — post to QBO |
| 1st | Verify reversals posted in QBO |

---

## Related

- [ledger-draw](https://github.com/nicholope/ledger-draw) — Lender draw request automation
- [ledger-k1](https://github.com/nicholope/ledger-k1) — K-1 data prep for real estate partnerships

---

## License

MIT
