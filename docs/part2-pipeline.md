# Part 2: Pipeline Design

Table names refer to the star schema in [Part 1](part1-schema.md), plus two
tables that track the pipeline itself, `ingestion_batch` with one row per
uploaded file and `data_issue` with one row per problem found.

## Overview

```mermaid
flowchart LR
    subgraph Ingestion
        A[Client upload<br/>portal / SFTP / API] --> B[1. Land raw file<br/>object storage]
        B --> C[2. Validate & clean<br/>into staging]
        C -->|rejected rows| Q[(data_issue<br/>issue report)]
        C --> D[3. Load snapshot<br/>dim_snapshot + cashflow]
    end
    subgraph Analytics
        D --> E[4. Compute IRR & NAV<br/>irr + nav]
    end
    subgraph Hedging
        E --> G[5. Recommend hedges<br/>fx_hedge_trade]
        S((Quarterly<br/>roll date)) --> G
        G --> I[6. Approve & execute]
        I --> G
    end
    subgraph Serving
        E --> R[API / dashboards]
        G --> R
    end
```


## Triggers and dependencies

| Step | Triggered by | Writes |
|---|---|---|
| 1. Land | A client upload | Raw file, `ingestion_batch` |
| 2. Validate & clean | Step 1 | Staging rows, `data_issue` |
| 3. Load snapshot | Step 2 passing its checks | `dim_snapshot`, `cashflow` |
| 4. Analytics | A new snapshot, or a method change | `irr`, `nav` |
| 5. Recommend hedges | New analytics, a quarterly roll date, or on demand | `fx_hedge_trade` as `recommended` |
| 6. Approve & execute | A person approving | The same rows, through to `settled` |

Steps 1–5 run off events so a new upload flows straight through, and the roll
date is the one scheduled trigger because hedges roll every 3 months even
without new data. Step 5 also sizes against trades already placed by step 6
(see [Part 4](part4-tradeoffs.md)). The steps would run on an orchestrator
such as Dagster, which handles the step order, retries and the quarterly roll
date in one place.

## Where each piece of logic lives

| Component | Responsible for | Writes |
|---|---|---|
| **Ingestion** | Landing, column mappings per client, validation and cleaning (Part 3's `ingest/` package, `cleaning.py`, `models.py`) | `ingestion_batch`, `data_issue`, dimensions, `dim_snapshot`, `cashflow` |
| **Analytics** | Calculating IRR and NAV from the snapshot's cashflows (Part 3's `analytics.py`) | `irr`, `nav` |
| **Hedging** | Hedge policy, sizing against open trades, the trade lifecycle (Part 3's `hedging.py`) | `fx_hedge_trade` |
| **Serving** | Read-only API and dashboards | — |

Each component writes only its own tables and reads the rest, so a bug in one
can't corrupt another's data. Hedging sizes trades from the NAV analytics
stored rather than computing its own.

## Dirty data handling

The upload format is published as a JSON Schema contract,
[cashflow-upload-v1.json](cashflow-upload-v1.json). The pipeline is more
tolerant than the contract, and what happens to a problem depends on whether
fixing it needs a guess. In the sample, 123 of 126 rows meet the contract and
the other 3 are repaired.

| Severity | Example | What happens |
|---|---|---|
| **Repair** | `GPB` → `GBP` | Fixed, logged with the raw value, and loaded |
| **Reject row** | An unknown currency | Not loaded, and logged |
| **Reject file** | A missing column | Nothing loaded, and the client and ops team alerted |

When a row is rejected, the rest of that deal's new rows are held back too.
The deal keeps the row from its last good projections and marks it as
carried over (see
[`cashflow`](part1-schema.md#cashflow) in Part 1). Every problem is logged in
`data_issue` against the client's own row ID, so the report we send back can
say "row 17, `GPB` corrected to `GBP`".

## Idempotency

Each step has a key that identifies its work, and it checks for that key
before doing anything, so a retry, re-upload or backfill finds the earlier
result instead of creating a duplicate. The keys are also unique in the
database, so even two runs at the same time can't both write.

| Step | Key | If it runs again |
|---|---|---|
| 1. Land | Hash of the file | Recognised as already received, so nothing is processed again |
| 3. Load snapshot | Fund + hash of the cleaned cashflows | The same projections, even as CSV instead of XLSX or reordered, don't create a new snapshot |
| 4. Analytics | Snapshot + `method_version` | Skipped, since results already exist for that snapshot and method |
| 5. Recommend | `trade_ref` | Upserts, and only rows still `recommended` can change |
| 6. Execute | `trade_ref`, sent as the bank's order ID | The bank rejects the duplicate |

## Pseudocode

```python
# --- Steps 1-3: Ingestion --------------------------------------------------

def on_upload(fund_code, file_bytes, as_of_date):
    file_hash = sha256(file_bytes)
    if ingestion_batch.exists(file_hash):
        return                                        # same file already processed

    batch = ingestion_batch.create(file_hash, fund_code, raw=store_raw(file_bytes))
    result = validate_rows(read_rows(batch.raw_path))  # Part 3
    data_issue.insert(batch.id, result.issues)
    if should_reject_file(result):                    # missing columns, >5% rejected, ...
        return reject(batch, notify=fund_code)

    # Never load part of a deal. Deals with errors keep their previous rows.
    clean = complete_deals(result) + cashflow.carry_forward(fund_code, deals_with_errors(result))
    content_hash = hash_cashflows(clean)

    with warehouse.transaction():                     # all or nothing
        if dim_snapshot.exists(fund_code, content_hash):
            return batch.set_status("duplicate")      # same projections, new file
        fund, deal_keys = upsert_dimensions(fund_code, clean)   # SCD type 2
        snapshot = dim_snapshot.insert(fund, as_of_date, file_hash, content_hash)
        cashflow.insert(snapshot, deal_keys, clean)
        dim_snapshot.make_current(snapshot)
        batch.set_status("loaded")

    trigger("run_analytics", fund_code, snapshot.key)


# --- Step 4: Analytics -----------------------------------------------------

METHOD_VERSION = "v1"                                 # actual/365, NAV includes that day's cashflow

def run_analytics(fund_code, snapshot_key):
    if irr.exists(snapshot_key, METHOD_VERSION):
        return                                        # already done

    result = fund_analytics(cashflow.load(snapshot_key))   # Part 3

    with warehouse.transaction():
        irr.insert(snapshot_key, METHOD_VERSION, result.irrs)
        nav.insert(snapshot_key, METHOD_VERSION, result.nav_schedules)

    trigger("recommend_hedges", fund_code)


# --- Step 5: Hedge recommendations -----------------------------------------

HEDGE_RATIO = 1.00                                    # 100% of NAV

def recommend_hedges(fund_code, as_of=today()):
    fund = dim_fund.current(fund_code)
    snapshot = dim_snapshot.current(fund_code)
    roll_date = dim_date.next_roll_date(on_or_after=as_of)

    # Include currencies with an open forward but no exposure left, so they get closed.
    currencies = nav.currencies(snapshot) | fx_hedge_trade.open_currencies(fund)

    for currency in currencies - {fund.base_currency}:
        row = nav.get(snapshot, currency, roll_date)
        # Size at NAV after that day's cashflow. NAV(t) still counts cash paid or
        # received on the roll date, which would hedge nothing at inception and
        # over-hedge by a coupon on every coupon date.
        exposure = 0 if row is None else row.nav_local - row.cashflow_local
        target = HEDGE_RATIO * exposure
        maturing = fx_hedge_trade.maturing(fund, currency, on=roll_date)
        live = fx_hedge_trade.open_notional(fund, currency, after=roll_date)  # submitted + traded

        action, notional = decide_action(target, live, maturing, min_trade_size(currency))  # hedging.py
        if action:
            fx_hedge_trade.upsert_recommendation(     # only touches rows still 'recommended'
                trade_ref=make_trade_ref(fund, currency, roll_date, snapshot),
                action=action,
                notional_sell=notional,
                rolled_from=maturing if action == "ROLL" else None,
                trade_date=roll_date,
                value_date=min(dim_date.next_roll_date(after=roll_date),
                               final_cashflow_date(snapshot, currency)),
            )

    fx_hedge_trade.supersede(fund, older_than=snapshot)   # not yet sent to the bank


# --- Step 6: Execution -----------------------------------------------------

def on_approved(trade, approver):
    transition(trade, "recommended", "approved", approved_by=approver)
    transition(trade, "approved", "submitted")        # recorded before sending
    try:
        confirmation = bank.submit_forward(trade, order_id=trade.trade_ref)
    except Timeout:
        return    # may have executed, so stays 'submitted' until a reconciliation job checks with the bank
    if confirmation.rejected:
        transition(trade, "submitted", "rejected")
    else:
        transition(trade, "submitted", "traded", forward_rate=confirmation.rate)
```
