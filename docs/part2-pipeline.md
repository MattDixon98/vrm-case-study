# Part 2: Pipeline Design

Table names refer to the star schema in [Part 1](part1-schema.md).

## Principles

1. **Inputs are kept and never overwritten.** Every uploaded file is stored
   exactly as received. Each time a client sends revised projections for a
   fund, that full set of cashflows is stored as a new version (a
   `dim_snapshot`) next to the earlier ones. Any number can be traced back
   to the file it came from.
2. **Every step can run twice safely.** Re-running a step with the same
   inputs gives the same rows, not duplicates. Retries and backfills are
   then routine.
3. **Recommending a trade is separate from executing one.** The pipeline
   proposes hedges automatically, but a trade is only placed after approval.

## Overview

The pipeline moves data through three layers, following the usual
**landing → staging → warehouse** pattern.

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
        M[(Market data<br/>spot / forwards)] --> G
        S((Quarterly<br/>roll date)) --> G
        G --> I[6. Approve & execute]
        I --> G
    end
    subgraph Serving
        E --> R[API / dashboards]
        G --> R
    end
```

| Layer | What's in it | Rules |
|---|---|---|
| **Landing** | Raw files in object storage (e.g. S3), exactly as received | Never edited or deleted. Lets us re-process if validation rules change. |
| **Staging** | Rows after parsing and cleaning, plus `data_issue` rows | Temporary, one set per upload |
| **Warehouse** | The dimensions and facts from Part 1 | Only loaded from staging once checks pass |

Two small tables keep track of the pipeline itself.

- `ingestion_batch` has one row per uploaded file (file hash, fund, status,
  timestamps). `dim_snapshot.source_file_hash` joins to it, so every
  snapshot can be traced to the upload it came from.
- `data_issue` has one row per problem found (client row ID, field, raw value, warning or error).

## Triggers and dependencies

| Step | Triggered by | Needs | Writes |
|---|---|---|---|
| 1. Land | A client upload | none | Raw file, `ingestion_batch` |
| 2. Validate & clean | Step 1 finishing | 1 | Staging rows, `data_issue` |
| 3. Load snapshot | Step 2 passing its checks | 2 | `dim_snapshot`, `cashflow` |
| 4. Analytics | A new snapshot loaded, or a method change | 3 | `irr`, `nav` |
| 5. Recommend hedges | New analytics, **or** a quarterly roll date, **or** on demand | 4 + market data + existing trades (from earlier runs of step 6) | `fx_hedge_trade` rows with status `recommended` |
| 6. Approve & execute | A person approving | 5 | Same rows move to `approved` → `submitted` → `traded` → `settled` |

- **Mostly triggered by events.** A new upload flows through steps 1–5 on
  its own, with no waiting for a nightly batch.
- **The roll date is a scheduled trigger.** Hedges have to roll every 3
  months even if no new data has arrived. On a roll date, step 5 runs
  against the latest analytics.
- **Step 5 checks what's already hedged.** It recommends only the
  difference between the target and the forwards already in place.
  Otherwise every run would hedge the full NAV again. Those forwards were
  placed by step 6 in earlier quarters, so on a fund's first run there are
  none.
- **Everything runs per fund.** A bad upload for Fund II doesn't hold up
  Fund I, and funds can run in parallel.
- **Orchestration.** Each step depends on the one before it, so the
  pipeline needs a tool that runs steps in order, with declared
  dependencies, retries, and a history of every run. This could be a
  workflow tool such as Airflow, Dagster or Prefect, or a simpler
  scheduled ETL process around the database, using the status columns
  already in the design to track how far each fund has got.

## Where each piece of logic lives

| Component | Responsible for | Writes |
|---|---|---|
| **Ingestion** | Landing files, column mappings per client, validation and cleaning (Part 3's `cleaning.py`, `models.py`, `ingest.py`), loading the snapshot | Raw files, `ingestion_batch`, `data_issue`, `dim_fund`, `dim_deal`, `dim_snapshot`, `cashflow` |
| **Analytics** | IRR and NAV (Part 3's `analytics.py`), using only the snapshot's cashflows and the client's FX rates | `irr`, `nav` |
| **Hedging** | Hedge policy (100% ratio, 3-month tenor, roll calendar, minimum trade size), comparing target vs live trades, the trade lifecycle | `fx_hedge_trade` |
| **Market data** | FX spot and forward rates, holiday calendars | Rate tables, business-day flags in `dim_date` |
| **Serving** | Read-only API and dashboards over the warehouse | Nothing |

The rule that keeps them separate is that **each component writes only its own
tables, and reads everything else.** Every table has exactly one
owner, so a bug in one component can't corrupt another's data. Analytics works only from the snapshot's
cashflows, hedging sizes trades from the NAV that analytics stored rather
than computing its own, and serving can only read.

## Dirty data handling

The format clients should send is published as a JSON Schema,
[cashflow-upload-v1.json](cashflow-upload-v1.json). It is the **contract**, and
tells clients exactly what a valid row looks like. The pipeline is more
tolerant than the contract, so a row that fails isn't automatically
rejected but goes through the rules below. In the sample, 123 of 126 rows
meet the contract, and the other 3 are repaired. The projection
(as-of) date is sent with the upload rather than in each row. If the
client doesn't give it, the date received is used and a warning is logged.

What happens to a problem depends on **whether fixing it needs a guess**.

| Severity | Examples (from the sample data) | What happens |
|---|---|---|
| **Repair** (warning) | `GPB` → `GBP` (only one valid code uses those letters, and the implied FX rate agrees), a date with a stray backtick or extra spaces, `3,000,000` vs `3000000` | Fixed, logged in `data_issue` with the raw value, and loaded |
| **Reject row** (error) | A date that can't be read, an unknown currency, an investment with a positive amount, an FX rate that doesn't match the rest of the deal, a duplicate ID | Not loaded, and logged in `data_issue` |
| **Reject file** | A required column missing, a fund with two base currencies, too many rows rejected (e.g. over 5%) | Nothing is loaded, and the client and ops team are alerted |

Two rules are specific to this data.

- **Never load part of a deal.** If any cashflow in a deal is rejected,
  none of that deal's new rows are loaded. An IRR calculated without the
  principal repayment looks reasonable but is wrong, valid deals in the
  fund still load. <br>Because every snapshot must cover the whole fund
  (Part 1), the deal's rows from the previous snapshot are copied into the
  new one with `carried_from_snapshot_key` set, and reports show them as
  out of date. If the deal has never loaded before, there is nothing to
  copy, so it is missing from the snapshot. In either case the issue is
  logged in `data_issue` and the client is asked for a revised file.
- **Report back to the client.** Each `data_issue` row carries the client's
  own row ID and raw value, so the report can say "row 17: `GPB` corrected
  to `GBP`". If the same fix keeps happening, ask the client to fix their
  export.

## Idempotency

Idempotent means running a step twice has the same effect as running it once.
Each step has a key that detects "already done".

| Step | Key | If it runs again |
|---|---|---|
| 1. Land | Hash of the file contents | The existing `ingestion_batch` is returned, and nothing new is stored |
| 3. Load snapshot | Fund + `content_hash` (hash of the **cleaned** cashflows) | The same projections sent again (even as CSV instead of XLSX, or with rows reordered) don't create a new snapshot or trigger anything downstream |
| 4. Analytics | Snapshot + `method_version` | Existing `irr` / `nav` rows are kept (delete-and-reinsert for that key if forced) |
| 5. Recommend | `trade_ref`, built from fund + currency + roll date + snapshot | Upsert: the recommendation is updated, not duplicated. Only rows still `recommended` can be updated. |
| 6. Execute | `trade_ref`, sent to the bank as the order ID | The bank rejects a duplicate order ID, so a retry can't create a second trade |

**Execution needs the most care,** because it's the only step that affects
the outside world. The trade is marked `submitted` *before* the order is
sent. If the bank's response times out, it stays `submitted`. It is
**not** marked failed, because the bank may have executed it. A
reconciliation job asks the bank about that `trade_ref` before anything is
retried, so a slow response can't lead to a duplicate trade. If the bank
has no record of the order, it is resubmitted with the same `trade_ref`.
If it still can't be placed, it is marked `failed` and the ops team is
alerted, and the next run of step 5 recommends a new hedge.

## Enforcing Part 1's write rules

Part 1 notes that a star schema doesn't enforce the rules that matter
when data is written, so it gets enforced through the pipeline design. In each case the
pipeline code follows the rule, and a database constraint refuses the write
if the code ever doesn't.

| Rule | Enforced by |
|---|---|
| **One current snapshot per fund** | A partial unique index, `dim_snapshot (fund_key) WHERE is_current`. Step 3 clears the old flag and sets the new one in the same transaction as the load, so readers never see zero or two current snapshots. |
| **A trade's status only moves forward** | Every status change goes through one function, `transition(trade, to)`, which checks a list of allowed moves (below). The update is conditional, `UPDATE … SET status = :to WHERE trade_ref = :ref AND status = :from`, so if two workers race, only one succeeds. The other updates 0 rows and stops. |
| **Executed trades never change** | Step 5's upsert only matches rows still `recommended`. A database trigger rejects any change to amounts, currencies, trade date or value date once a trade is `submitted` or later. Empty dates and `notional_buy` / `forward_rate` can still be filled in. |
| **A retried step doesn't create duplicates** | The idempotency keys above, each backed by a unique constraint: `ingestion_batch (file_hash)`, `dim_snapshot (fund_key, content_hash)`, `irr` / `nav (snapshot_key, currency_key, …, method_version)`, `fx_hedge_trade (trade_ref)`. |

The allowed status moves are below.

| From | To |
|---|---|
| `recommended` | `approved`, `rejected`, `superseded` |
| `approved` | `submitted`, `superseded` (newer projections arrived before it was sent) |
| `submitted` | `traded`, `rejected` (the bank refused it), `failed` (the bank has no record of it and it couldn't be placed) |
| `traded` | `settled` |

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
    value_date = dim_date.next_roll_date(after=roll_date)

    # Include currencies with an open forward but no exposure left, so they get closed.
    currencies = nav.currencies(snapshot) | fx_hedge_trade.open_currencies(fund)

    for currency in currencies - {fund.base_currency}:
        target = HEDGE_RATIO * exposure_to_hedge(snapshot, currency, roll_date)
        maturing = fx_hedge_trade.maturing(fund, currency, on=roll_date)
        live = fx_hedge_trade.open_notional(fund, currency, after=roll_date)

        action, notional = decide_action(target, live, maturing, min_trade_size(currency))
        if action:
            fx_hedge_trade.upsert_recommendation(     # only touches rows still 'recommended'
                trade_ref=make_trade_ref(fund, currency, roll_date, snapshot),
                action=action, notional_sell=notional,
                rolled_from=maturing if action == "ROLL" else None,
                trade_date=roll_date, value_date=value_date,
            )

    fx_hedge_trade.supersede(fund, older_than=snapshot)   # not yet sent to the bank


def decide_action(target, live, maturing, min_trade):
    if target == 0:
        return ("CLOSE", live) if live > 0 else (None, 0)    # exposure gone
    if live == 0:
        if target < min_trade:
            return None, 0
        return ("ROLL" if maturing else "NEW"), target       # nothing open yet
    gap = target - live                                      # top up or reduce
    if abs(gap) < min_trade:
        return None, 0
    return ("INCREASE" if gap > 0 else "DECREASE"), abs(gap)


def exposure_to_hedge(snapshot, currency, on_date):
    row = nav.get(snapshot, currency, on_date)
    return 0 if row is None else row.nav_local - row.cashflow_local   # see Open questions


# --- Step 6: Execution -----------------------------------------------------

def on_approved(trade, approver):
    transition(trade, "recommended", "approved", approved_by=approver)
    transition(trade, "approved", "submitted")        # recorded before sending
    try:
        confirmation = bank.submit_forward(trade, order_id=trade.trade_ref)
    except Timeout:
        return                                        # stays 'submitted' until reconciled
    if confirmation.rejected:
        transition(trade, "submitted", "rejected")
    else:
        transition(trade, "submitted", "traded", forward_rate=confirmation.rate)


def transition(trade, from_status, to_status, **fields):
    """The only way a status changes. See 'Enforcing Part 1's write rules'."""
    if fx_hedge_trade.update_where(trade, status=from_status, set_status=to_status, **fields) == 0:
        raise ConcurrentChange(trade)                 # another worker moved it first
```

## Open questions and notes

- **Which NAV is hedged.** As defined in the brief, NAV(t) includes that
  day's cashflow. Hedging that figure would cover a coupon that's received
  and converted at spot the same day. The pseudocode hedges NAV after that
  day's cashflow. This needs confirming, because the brief says "100% of NAV".
- **The last quarter.** The final forward should mature on the principal
  repayment date and be sized to the principal, so they settle together.
  After that, NAV is 0 and nothing is open, so no further trade is
  recommended. `CLOSE` is for the other case, where a forward is still open but
  the exposure has gone (a loan repaid early, or dropped from the
  projections).
- **Minimum trade size.** A revision that moves NAV by a few thousand
  shouldn't produce a trade. `decide_action` skips changes below a minimum
  size per currency, or within a band such as 95–105% of target.
- **Netting across funds.** Exposure is per fund, as the brief asks.
  Netting the same currency across funds would mean fewer, larger trades.
  It's a natural next step.
