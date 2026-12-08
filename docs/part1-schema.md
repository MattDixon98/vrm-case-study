# Part 1: Schema Design

## Key decisions

I've designed a star schema, with each entity in the brief as a fact table on shared
fund, deal, currency, date and snapshot dimensions. Every client upload is a
new snapshot that never overwrites the last, so each hedge traces back to the
projections it was sized from.

## Tables

| Fact table | One row is | Brief entity |
|---|---|---|
| `cashflow` | one projected cashflow, for one deal, in one snapshot | Cashflow |
| `nav` | one fund's NAV in one currency on one date, in one snapshot | NAV schedule |
| `irr` | one IRR, per currency or for the whole fund, in one snapshot | (IRR) |
| `fx_hedge_trade` | one forward, from recommendation to settlement | FX hedge trade |

| Dimension | Describes |
|---|---|
| `dim_fund` | The fund and its base currency |
| `dim_deal` | A loan the fund holds, and its local currency |
| `dim_currency` | ISO currency codes |
| `dim_date` | One row per day, with quarter-end and roll-date flags |
| `dim_cashflow_type` | Investment, Interest, Principal Repayment |
| `dim_snapshot` | One version of a fund's projections, as the client sent it |

Column types, allowed values and required fields for every table are in
[part1-schema.json](part1-schema.json).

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

## Design notes

### `cashflow`

- **Amounts are exact decimals**, signed so an investment is negative and
  interest and principal are positive. Only the IRR solver converts to float.
- **`amount_base_client` is the base amount as the client sent it**, at their
  projected FX rate, and the fund-level IRR is calculated from it.
- **`carried_from_snapshot_key` marks reused rows.** A rejected deal keeps its
  last good projections (see the README assumptions), and this column points
  to the snapshot they came from.

### `nav` and `irr`

- **NAV is stored per currency, not per deal,** as the brief asks.
- **NAV is stored on cashflow and hedge roll dates,** so every hedge can be
  traced to the NAV it was sized from.
- **Each row also stores that day's cashflow** in `cashflow_local`, so hedges
  can be sized on NAV after the cashflow is paid.
- **`method_version` records how a row was calculated** (`v1` is actual/365,
  NAV including that day's cashflow). A new method adds new rows next to the
  old ones rather than replacing them.
- **The fund IRR gets its own table** because it has no per-date NAV row to
  sit on. Currency IRRs are also copied onto `nav` as `irr_used`.

### `fx_hedge_trade`

One row follows a trade through its life, getting a date filled in at each
stage.

```
recommended → approved → submitted → traded → settled
     ↘ rejected / superseded     ↘ rejected (by the bank) / failed
```

- **`trade_ref` is built from fund, currency, trade date and snapshot** (e.g.
  `FUND-I-GBP-20270331-S42`), so re-running a recommendation updates the same
  row. It is also sent to the bank as the order ID, so a retried submission
  can't create a second trade.
- **`submitted` means sent but not confirmed.** If the bank times out, the
  trade stays `submitted` until a reconciliation job checks with the bank,
  because it may well have been executed (Part 2).
- **Trades are updated in place.** A trade date or status is
  added at each step, but amounts and currencies never change once a trade
  is submitted. Revisions
  while a trade is open are covered in [Part 4](part4-tradeoffs.md).
- **`rolled_from_trade_ref` points to the forward each trade replaces,** so a
  currency's quarterly forwards can be followed back to the first one.

## Relationships

- **Fund → Deal is one-to-many,** and every fact table also carries
  `fund_key` so a fund filter is one join.
- **Each fund has one base currency** (EUR for both sample funds), and
  fund-level figures are in it.
- **Each deal has one local currency.** A loan in two currencies would be two
  deals. The sample has no deal IDs, so a deal is fund + currency until
  clients send one.
- **`dim_currency` and `dim_date` are used in several roles,** for example a
  trade's sell and buy currencies, or its trade and value dates.

```sql
-- GBP NAV schedule for Fund I, on the latest projections
SELECT d.full_date, n.cashflow_local, n.nav_local
FROM nav n
JOIN dim_fund     f ON f.fund_key = n.fund_key
JOIN dim_currency c ON c.currency_key = n.currency_key
JOIN dim_date     d ON d.date_key = n.valuation_date_key
JOIN dim_snapshot s ON s.snapshot_key = n.snapshot_key
WHERE f.fund_name = 'Fund I' AND c.iso_code = 'GBP' AND s.is_current
ORDER BY d.full_date;
```

## Schema evolution

| Change | How it's handled |
|---|---|
| Projections revised | A new `dim_snapshot` with new fact rows, and `is_current` moves to it |
| A fund or deal changes (renamed, new base currency) | Keep both versions. The old row gets an end date and a new row is added, so older records still show the details that applied when they were made. |
| Clients start sending deal IDs | `Deal ID` is already optional in the upload format and fills `deal_code` when present, so no table changes |
| New attribute or measure | A nullable column, or a new fact table if the grain differs |
| New cashflow type (e.g. Fee) | Add a new row in `dim_cashflow_type`. Analytics reject unknown types rather than treating them as zero. |
| Calculation method changes | New `nav` and `irr` rows under a new `method_version`, with the old rows kept for comparison |
| Client data handling | Clients reporting data differently requires a column mapping per client, before the warehouse (Part 2) |
| New version of the upload format | A new version of the JSON Schema ([cashflow-upload-v1.json](cashflow-upload-v1.json)) and Pydantic models, with both versions accepted while clients migrate |
| Database changes | Versioned migration scripts applied on deploy, in backwards-compatible steps (add column, backfill, switch reads, drop the old one later) |

A star schema is built for reading, so it doesn't enforce rules on writes,
such as one current snapshot per fund or a trade's status only moving
forward. Part 2 enforces those in the pipeline and with database constraints.
