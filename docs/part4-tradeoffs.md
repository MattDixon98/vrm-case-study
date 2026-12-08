# Part 4: Trade-offs

> - How would you architect the backend to serve analytics and hedge
>   recommendations to a client-facing web application?
> - What changes if cashflow projections are revised mid-quarter and hedges
>   are already in-flight?

## 1. Serving analytics to the web application

A Django REST API reads the warehouse and a React app presents it, following
the serving layer from a project of mine ([Data Jockey](https://github.com/MattDixon98/data-jockey)).

```mermaid
flowchart LR
    W[(Warehouse<br/>Postgres)] -->|read-only| A[Django REST API]
    A -->|JSON| C[Web server<br/>HTTPS]
    C --> B[React app<br/>charts and tables]
```

The pipeline computes every IRR, NAV and recommendation once per snapshot, and
the API only reads the stored rows. Django uses unmanaged models with a
`SELECT`-only database user, so serving can't write. The React app shows the
IRR table, a NAV line chart per currency with the hedged notional drawn over
it, and the trade table. It is served from the same domain as the API, so
there's no CORS to configure.

![Fund I GBP NAV with the hedged notional over it](img/fund-i-gbp-nav-hedge.png)

*The NAV chart for Fund I's GBP exposure, drawn from the Part 3 output by
[scripts/plot_nav_hedge.py](../scripts/plot_nav_hedge.py).*

| Endpoint | Shown as |
|---|---|
| `GET /funds/{fund}/irr/` | IRR table |
| `GET /funds/{fund}/nav/?currency=GBP` | NAV line chart |
| `GET /funds/{fund}/hedges/` | Trade table |

Each endpoint returns the fund's latest projections by default, and an
optional `?snapshot=` returns an earlier version, for example to compare
before and after a revision. A snapshot's results never change, so the
browser can cache them. It tells the server which snapshot it already has,
and if that's still the latest the server replies "not modified" (`304`) without
querying the database or sending the data again.

| Decision | Chosen | Instead of | Why |
|---|---|---|---|
| When analytics run | In the pipeline | On each request | Results only change with a new snapshot, and are checked once |
| Database | Postgres | A daily SQLite file | Client data needs per-user permissions, and snapshots arrive during the day |
| Tenant isolation | Postgres row-level security on `fund_key` | Filtering in each API endpoint only | The database itself hides other clients' funds, so a missing filter in one endpoint can't leak them |

## 2. Revised projections with hedges in flight

When a client sends revised projections, the pipeline loads them as a new snapshot, recalculates NAV and recommends hedges again.
Forwards placed under the old projections are still open, though, and may now be the wrong size based on the revision.<br>
See a hypothetical example below:

| Date | What happens |
|---|---|
| 31/03/2026 | The fund agrees to sell GBP 99.8m for EUR on 30/06/2026, matching its GBP NAV |
| 15/05/2026 | Revised projections say the borrower will repay GBP 40m of principal early, on 31/05/2026 |
| 31/05/2026 | The GBP 40m arrives and is converted to EUR to return to investors, so GBP NAV falls to about GBP 60m |
| 30/06/2026 | The forward still requires the fund to deliver GBP 99.8m |

For that month GBP 40m of the hedge has no GBP asset behind it, so the fund is over-hedged. If GBP rises, the forward loses on the whole GBP 99.8m while the loan only gains on GBP 60m.<br>
What happens to each existing trade depends on how far it has got.

| Trade status | What happens |
|---|---|
| `recommended`, `approved` | `superseded`, and a new recommendation needs approving |
| `submitted` | Left alone and counted as hedged, because the bank may have executed it |
| `traded` | Left alone, with the gap traded as `INCREASE` or `DECREASE` |

When working out the new trade, the pipeline counts `submitted` trades as
already hedged, because otherwise a forward the bank hasn't confirmed yet would
look unhedged and be recommended a second time.

In the example, the open forward is a contract with the bank and can't be
changed from GBP 99.8m to GBP 60m. Instead the pipeline recommends a
`DECREASE`, a second forward agreed on 15/05/2026 that buys GBP 40m back for
EUR on 30/06/2026. Both forwards settle that day, as a net sale of about
GBP 60m. Before approving it, the approver sees the NAV schedules from the old
and new projections side by side, so they can see why it's needed.

### Rebalance now or at the next roll

Part 2 waits for the next roll date, which avoids extra trades but can leave the hedge wrong for up to 3 months, while rebalancing on every revision means paying trading costs for every small change.
I'd use a tolerance band, leaving the hedge alone while it's within, say, 10% below or 2% above NAV, and adjusting it straight away outside that.
The band is tighter above NAV because an under-hedge only leaves some of the loan unprotected, but an over-hedge sells GBP the fund doesn't own, which is a bet on GBP falling.
In the example the hedge is GBP 40m too big, so it's adjusted on 15/05/2026 rather than at the 30/06/2026 roll.

### Live FX rates

Analytics keep using the client's rates so a snapshot's results stay
reproducible, and live rates are stored separately as timestamped rate sets.
Hedges are sized in local currency, so a rate move alone never triggers a
trade. Live rates matter for the forwards already open.

- **Cost of rebalancing.** They value each open forward, so the approver can
  see the gain or loss a `DECREASE` locks in.
- **Cash at each roll.** If GBP rises 3% against EUR, the GBP 99.8m forward
  loses about EUR 3.4m, paid in cash on 30 June. The loan gains about the same,
  but not in cash until it repays, so the fund needs to see the shortfall
  coming.

On the web app, figures that use live rates change whenever new rates
arrive, not just with a new snapshot, so the browser only caches them for a
few minutes.
