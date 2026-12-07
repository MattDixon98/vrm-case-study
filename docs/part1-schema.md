# Part 1: Schema Design

## Approach: a dimensional (star) model

The model has **fact tables** that hold the numbers (cashflow amounts, NAVs,
IRRs, hedge notionals) and **dimension tables** that describe them (which
fund, deal, currency, date, and which version of the projections).

This is a **star schema**: each fact table sits in the centre with its
dimension tables linked directly around it, like the points of a star. Any
question is answered by joining the fact table to the dimensions it needs,
one join each, which keeps queries simple and fast for reporting and
analysis.

The three entities in the brief each become a fact table:

| Brief entity | Fact table | Grain (one row = …) |
|---|---|---|
| Cashflow | `cashflow` | one projected cashflow, for one deal, in one projection version |
| NAV schedule | `nav` | the NAV of one fund's exposure to one currency, on one date, in one projection version |
| (IRR) | `irr` | one IRR: per currency, or for the whole fund in its base currency |
| FX hedge trade | `fx_hedge_trade` | one forward trade, from recommendation through to settlement |

They share these dimensions:

| Dimension | Describes |
|---|---|
| `dim_fund` | The fund and its base currency |
| `dim_deal` | A loan the fund holds, and its local currency |
| `dim_currency` | ISO currency codes |
| `dim_date` | One row per calendar day, with year, quarter, quarter-end and roll-date flags |
| `dim_cashflow_type` | Investment, Interest, Principal Repayment |
| `dim_snapshot` | Each row is one version of a fund's cashflow projections, meaning the complete set as the client sent it. Each revision is a new version, so old and new figures sit side by side. |

## Diagram

The same tables are also defined as a JSON Schema in
[part1-schema.json](part1-schema.json): column types, allowed values and
required fields for every table.

```mermaid
erDiagram
    %% Layout: each relationship is written so the upper box comes first.
    %% Row 1: dim_fund. Row 2: dim_deal, dim_snapshot.
    %% Row 3: the fact tables. Row 4: dim_cashflow_type, dim_date, dim_currency.

    dim_fund ||--o{ dim_deal : ""
    dim_deal ||--o{ cashflow : ""
    dim_snapshot ||--o{ cashflow : ""
    dim_fund ||--o{ cashflow : ""
    cashflow }o--|| dim_cashflow_type : ""
    cashflow }o--|| dim_date : ""
    cashflow }o--|| dim_currency : ""

    dim_snapshot ||--o{ nav : ""
    dim_fund ||--o{ nav : ""
    nav }o--|| dim_date : ""
    nav }o--|| dim_currency : ""

    dim_snapshot ||--o{ irr : ""
    dim_fund ||--o{ irr : ""
    irr }o--|| dim_currency : ""

    dim_snapshot ||--o{ fx_hedge_trade : ""
    dim_fund ||--o{ fx_hedge_trade : ""
    fx_hedge_trade }o--|| dim_date : ""
    fx_hedge_trade }o--|| dim_currency : ""

    dim_fund {
        int fund_key PK
        varchar fund_code "natural key from the client"
        varchar fund_name
        char3 base_currency
        date valid_from
        date valid_to
        bool is_current
    }
    dim_deal {
        int deal_key PK
        varchar deal_code "natural key from the client"
        int fund_key FK
        char3 local_currency
        varchar deal_name
        date valid_from
        date valid_to
        bool is_current
    }
    dim_snapshot {
        int snapshot_key PK
        int fund_key FK
        date as_of_date "client's projection date"
        timestamp received_at
        varchar source_file_hash "the uploaded file"
        varchar content_hash "the cleaned cashflows"
        bool is_current "latest projections for the fund"
    }
    cashflow {
        int snapshot_key FK
        int fund_key FK
        int deal_key FK
        int cashflow_date_key FK
        int cashflow_type_key FK
        int currency_key FK
        varchar source_row_id "client's row ID"
        decimal amount_local
        decimal amount_base_client "as supplied"
        int carried_from_snapshot_key "set if copied from an older snapshot"
    }
    nav {
        int snapshot_key FK
        int fund_key FK
        int currency_key FK
        int valuation_date_key FK
        decimal cashflow_local "net cashflow that day"
        decimal nav_local
        decimal nav_base "at the client's projection rate"
        decimal irr_used
        varchar method_version
    }
    irr {
        int snapshot_key FK
        int fund_key FK
        int currency_key FK
        varchar scope "CURRENCY or FUND"
        decimal irr
        varchar method_version
    }
    fx_hedge_trade {
        varchar trade_ref PK
        int fund_key FK
        int snapshot_key FK
        int sell_currency_key FK
        int buy_currency_key FK
        int recommended_date_key FK
        int approved_date_key FK
        int trade_date_key FK
        int value_date_key FK
        int settled_date_key FK
        varchar status
        varchar action "NEW ROLL INCREASE DECREASE CLOSE"
        varchar rolled_from_trade_ref
        decimal nav_hedged
        decimal hedge_ratio
        decimal notional_sell
        decimal notional_buy
        decimal forward_rate
    }
    dim_cashflow_type {
        int cashflow_type_key PK
        varchar name
        varchar direction "OUTFLOW or INFLOW"
    }
    dim_date {
        int date_key PK "YYYYMMDD"
        date full_date
        int year
        int quarter
        int month
        bool is_quarter_end
        bool is_business_day
        bool is_hedge_roll_date
    }
    dim_currency {
        int currency_key PK
        char3 iso_code
        varchar name
        int minor_units
    }
```

## The fact tables

### `cashflow`

**Grain:** one row per projected cashflow, per deal, per projection version.

| Column | Type | Notes |
|---|---|---|
| `snapshot_key` | FK → `dim_snapshot` | Which projection version this row belongs to |
| `fund_key` | FK → `dim_fund` | Stored on the fact as well as on the deal, so fund-level queries don't need to join through `dim_deal` |
| `deal_key` | FK → `dim_deal` | |
| `cashflow_date_key` | FK → `dim_date` | |
| `cashflow_type_key` | FK → `dim_cashflow_type` | |
| `currency_key` | FK → `dim_currency` | The deal's local currency |
| `source_row_id` | text | The client's own row ID, so an issue report can point to their row |
| `amount_local` | decimal(20,4) | Signed: investment < 0, interest and principal > 0 |
| `amount_base_client` | decimal(20,4) | The base amount **as the client supplied it**, i.e. at the client's projected FX rate. Used for the fund-level IRR (see below). |
| `carried_from_snapshot_key` | FK → `dim_snapshot`, nullable | Set when the row was copied from an older snapshot because the deal's new projections were rejected. Non-null means "out of date". |

- **Money is stored as exact decimals.** Only the IRR calculation converts to float.
- **A revision adds rows, it never overwrites them.** A revised projection
  arrives as a new `dim_snapshot` row plus a new set of `cashflow`
  rows. The old rows stay, so we can always answer "what did we believe
  when we placed that hedge?"
- **Every snapshot is a complete picture of the fund.** NAV and hedges are
  per fund × currency, so a deal missing from a snapshot would quietly
  under-hedge. If a deal's new projections are rejected, its rows from the
  previous snapshot are copied in, with `carried_from_snapshot_key` set, so
  reports can flag them as out of date.
- **Analytics use the client's FX rates, not market rates.** Future spot
  rates can't be known, and the rates implied by the client's projections
  are the one consistent assumption. It also means a snapshot's analytics
  depend only on that snapshot, so recomputing them always gives the same
  answer. Market rates are used only when sizing and pricing hedges
  (`fx_hedge_trade.forward_rate`), and hedges are sized in local currency.

### `nav`

**Grain:** one row per fund × currency × valuation date × projection version.
This table is the NAV schedule.

| Column | Type | Notes |
|---|---|---|
| `snapshot_key` | FK → `dim_snapshot` | The projections the NAV was computed from |
| `fund_key` | FK → `dim_fund` | |
| `currency_key` | FK → `dim_currency` | Exposure currency (GBP, USD, …) |
| `valuation_date_key` | FK → `dim_date` | |
| `cashflow_local` | decimal(20,4) | Net cashflow on that date (all deals in that currency) |
| `nav_local` | decimal(20,4) | PV of all cashflows on or after that date, discounted at `irr_used` |
| `nav_base` | decimal(20,4) | `nav_local` converted at the client's projection rate for that currency (the local/base ratio of its cashflows), for fund-level views |
| `irr_used` | decimal(12,10) | The currency IRR used to discount |
| `method_version` | text | Which version of the calculation produced the row, e.g. `v1` (actual/365 day count, NAV includes that day's cashflow). A change to the calculation gets a new version, so old and new results can be compared. |

- **Grouped by currency, not deal,** because hedges are placed per currency.
  A per-deal NAV could be added later as a separate fact table.
- **Valuation dates** are every cashflow date plus every hedge roll date,
  so hedge sizing always reads a stored value.

### `irr`

**Grain:** one row per fund × currency × projection version, plus one
fund-level row.

| Column | Type | Notes |
|---|---|---|
| `snapshot_key` | FK → `dim_snapshot` | The projections the IRR was computed from |
| `fund_key` | FK → `dim_fund` | |
| `currency_key` | FK → `dim_currency` | For the fund-level row, this is the fund's base currency |
| `scope` | enum | `CURRENCY` (local-currency cashflows) or `FUND` (all cashflows in base currency) |
| `irr` | decimal(12,10) | Annual effective rate, actual/365. 0.0995 = 9.95% |
| `method_version` | text | As above |

The IRR is also copied onto `nav` as `irr_used`, but the fund-level
IRR has no per-date NAV row to sit on, so it needs its own table.

### `fx_hedge_trade`

**Grain:** one row per forward trade.

This is an **accumulating snapshot** fact table. One row follows a trade
through its stages, and gets a date filled in as it reaches each one:

```
recommended → approved → submitted → traded → settled
     ↘ rejected / superseded     ↘ rejected (by the bank) / failed
```

`submitted` means the order has been sent to the bank but not yet
confirmed. If the bank's response times out, the trade stays `submitted`
rather than being marked failed straight away, because it may well have
been executed. A reconciliation job asks the bank about it first. It
becomes `failed` only once the bank confirms it has no such trade and it
still can't be placed (Part 2).

| Column | Type | Notes |
|---|---|---|
| `trade_ref` | text | Unique reference, **built from** fund, sell currency, trade date and snapshot (e.g. `FUND-I-GBP-20270331-S42`). So a re-run of the recommendation step for the same inputs arrives at the same row rather than a new one. Also sent to the bank as the order ID, so a retried submission can't create a second trade. |
| `fund_key` | FK → `dim_fund` | The fund the trade hedges |
| `snapshot_key` | FK → `dim_snapshot` | The projections the trade was sized from |
| `sell_currency_key` | FK → `dim_currency` | The currency being hedged, e.g. GBP |
| `buy_currency_key` | FK → `dim_currency` | The fund's base currency, e.g. EUR |
| `recommended_date_key` | FK → `dim_date` | When the pipeline proposed the trade |
| `approved_date_key` | FK → `dim_date` | When it was approved; empty until then |
| `trade_date_key` | FK → `dim_date` | The roll date the trade is (or was) placed on |
| `value_date_key` | FK → `dim_date` | When the forward settles, 3 months after the trade date |
| `settled_date_key` | FK → `dim_date` | When it actually settled; empty until then |
| `status` | enum | `recommended`, `approved`, `submitted`, `traded`, `settled`, `rejected`, `failed` or `superseded` |
| `action` | enum | `NEW`, `ROLL`, `INCREASE`, `DECREASE` or `CLOSE` |
| `rolled_from_trade_ref` | text | Links each quarter's forward to the one it replaces, so a currency's whole rolling programme can be read as one chain |
| `nav_hedged` | decimal(20,4) | The NAV the trade was sized from, in the sell currency |
| `hedge_ratio` | decimal(5,4) | The share of NAV hedged: 1.0 (100%) per the brief |
| `notional_sell` | decimal(20,4) | Amount of the sell currency delivered at settlement |
| `notional_buy` | decimal(20,4) | Amount of base currency received; known once traded |
| `forward_rate` | decimal(18,10) | Indicative when recommended; the executed rate once traded |

**Rows are updated in only one way:** an empty date or status is filled in
as the trade progresses. Amounts and currencies never change once a trade
is executed. If a revision changes the NAV, the result is a **new**
`INCREASE` or `DECREASE` trade, not an edit to the existing one.

**Unique keys:** `trade_ref`, and equivalently (`fund_key`,
`sell_currency_key`, `trade_date_key`, `snapshot_key`). There is at most one
recommended trade per fund, currency and trade date for a given set of
projections.

## How it relates to Fund, Deal and Currency

- **Fund → Deal: one-to-many.** `dim_deal.fund_key` records it. Every fact
  table also carries `fund_key` directly, which is the usual star-schema
  approach: one join to filter by fund.
- **Fund → base currency.** Each fund has one base currency (EUR for both
  sample funds). Fund-level figures (`irr` with `scope = 'FUND'`,
  `nav.nav_base`) are in that currency.
- **Deal → local currency.** Each deal has exactly one currency. A loan in
  more than one currency would be modelled as separate deals.
- **Exposure is grouped by Fund × Currency.** FX risk depends on how much
  value the fund holds in a currency, not which loan it's in, so NAV and
  hedges are calculated on the fund's total in each currency. For example,
  if a fund has three GBP loans they are hedged as one total, usually with a
  single GBP forward each quarter (a very large hedge may be split across a
  few banks). Cashflows are still stored per deal so each loan can be
  reported on and traced.
- **Currency is used more than once by some tables.** A hedge trade has a
  sell currency and a buy currency, and both point to the same
  `dim_currency`. In dimensional modelling this is called a **role-playing
  dimension**. `dim_date` is used the same way: cashflow date, valuation
  date, trade date, value date.

## Example queries

GBP NAV schedule for Fund I, on the latest projections:

```sql
SELECT d.full_date, n.cashflow_local, n.nav_local
FROM nav n
JOIN dim_fund     f ON f.fund_key = n.fund_key
JOIN dim_currency c ON c.currency_key = n.currency_key
JOIN dim_date     d ON d.date_key = n.valuation_date_key
JOIN dim_snapshot s ON s.snapshot_key = n.snapshot_key
WHERE f.fund_name = 'Fund I' AND c.iso_code = 'GBP' AND s.is_current
ORDER BY d.full_date;
```

Hedged notional by quarter and currency:

```sql
SELECT d.year, d.quarter, c.iso_code, SUM(t.notional_sell) AS hedged
FROM fx_hedge_trade t
JOIN dim_date     d ON d.date_key = t.trade_date_key
JOIN dim_currency c ON c.currency_key = t.sell_currency_key
WHERE t.status IN ('traded', 'settled')
GROUP BY d.year, d.quarter, c.iso_code
ORDER BY d.year, d.quarter, c.iso_code;
```

How did a revision change NAV? Compare two snapshots side by side:

```sql
SELECT d.full_date, s.as_of_date, n.nav_local
FROM nav n
JOIN dim_snapshot s ON s.snapshot_key = n.snapshot_key
JOIN dim_date     d ON d.date_key = n.valuation_date_key
WHERE n.fund_key = :fund AND n.currency_key = :gbp
  AND s.as_of_date IN (:before, :after)
ORDER BY d.full_date, s.as_of_date;
```

## Schema evolution

| Change | How it's handled |
|---|---|
| **Fund projections revised** | New `dim_snapshot` row with new fact rows. Nothing is overwritten. `is_current` moves to the new snapshot. |
| **A fund or deal's details change** (renamed, restructured, base currency changed) | **Slowly changing dimension, type 2:** history is kept by adding a **new row** for each change instead of overwriting the old one. The old row is closed (`valid_to` set, `is_current = false`) and a new row is inserted with the new details. Facts keep pointing to the version that was true at the time. This is what the `valid_from`, `valid_to` and `is_current` columns on `dim_fund` and `dim_deal` are for. |
| **Clients start supplying a deal ID** | The sample has no deal ID, and has one loan per fund per currency, so `deal_code` is currently derived from fund + currency (e.g. `FUND-I-GBP`). `Deal ID` is already an optional column in the upload format ([cashflow-upload-v1.json](cashflow-upload-v1.json)); once clients send it, it fills `deal_code` instead, and v2 of the format makes it required. `dim_deal` already exists, so no table changes. This matters once a fund holds two loans in the same currency. |
| **New attribute needed** (e.g. deal seniority, sector) | Add a nullable column to the dimension. Existing queries are unaffected. |
| **New measure needed** (e.g. NAV sensitivity to rates) | Add a nullable column to the fact table, or a new fact table if it has a different grain. |
| **New cashflow type** (e.g. Fee, PIK interest) | A new row in `dim_cashflow_type`, not a schema change. The analytics reject unknown types rather than treating them as zero. |
| **Calculation method changes** | Recompute, adding **new rows** to `nav` and `irr` tagged with the new `method_version`. The old rows are kept, so both versions can be compared side by side; old results are never edited. |
| **Client changes their file layout** | Handled before the warehouse: one column-mapping config per client, and every raw file is kept unchanged so it can be re-processed (see Part 2). |
| **Breaking changes to the input contract** | The upload format is published as a versioned JSON Schema, [cashflow-upload-v1.json](cashflow-upload-v1.json), and the Pydantic models (Part 3) follow the same versions. Within a version only additive changes are allowed (new optional fields); a breaking change gets a new version, and both are accepted while clients migrate. |
| **Database migrations** | Two parts.<br><br>**Structure:** every change to tables or columns is a versioned migration script (SQL), kept in the repo and applied automatically on deploy, so every environment has the same schema.<br><br>**Data:** filling a new column is a backfill job: an SQL update for simple cases, or re-running the ETL pipeline from the stored raw files when the value has to be derived again.<br><br>Changes are made in small backwards-compatible steps: add the new column → backfill it → switch queries over → drop the old column in a later release. The pipeline keeps running throughout. |

## What the star schema doesn't do by itself

A star schema is designed for **reading and analysing**. It doesn't
enforce the rules needed while data is being **written**, such as:

- only one current snapshot per fund;
- a trade's status only moves forward;
- an executed trade's amounts are never changed;
- a retried step doesn't create duplicate rows.

In this design those rules live in **the pipeline** (Part 2): validation
before loading, idempotency keys on every step, and a single writer per
table