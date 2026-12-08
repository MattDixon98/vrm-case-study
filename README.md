# Fund-Level Risk Analytics & Hedge Recommendations

See my response to the [case study brief](brief.md):

| Part | Document |
|---|---|
| 1. Schema design | [docs/part1-schema.md](docs/part1-schema.md), [docs/part1-schema.json](docs/part1-schema.json) |
| 2. Pipeline design | [docs/part2-pipeline.md](docs/part2-pipeline.md), [docs/cashflow-upload-v1.json](docs/cashflow-upload-v1.json) |
| 3. Implementation | This README and [src/vrm/](src/vrm/) |
| 4. Trade-offs | [docs/part4-tradeoffs.md](docs/part4-tradeoffs.md) |

Below I outline how to run the code, how I implemented the solution and the
assumptions I made along the way. Please keep in mind that I'm not a banker 🫣,
so I have made a few guesses about how a fund might calculate the NAV and IRR.

## How to run it

You'll need Python 3.11 or newer, and every command runs from the repo root.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m vrm                      # Fund I from the sample XLSX
python -m vrm --fund "Fund II"     # the other fund
python -m vrm path/to/upload.csv   # a CSV works too
pytest                             # the tests
```

Results are written to `output/` as four CSVs named after the fund, such as
`fund_i_hedge_trades.csv`, covering the issue report, IRRs, NAV schedules and
hedge trades in the table layouts from [Part 1](docs/part1-schema.md).

The chart in [Part 4](docs/part4-tradeoffs.md) is drawn from the same output.
To redraw it, run `pip install -e ".[docs]"` and then
`python scripts/plot_nav_hedge.py`.

## Approach

The code follows the pipeline steps in [Part 2](docs/part2-pipeline.md), and
each module only reads what the step before it produced.

| Module | Pipeline step | Does |
|---|---|---|
| [ingest/](src/vrm/ingest/) | 1–2 | Reads CSV or XLSX and checks rows, deals and the whole file |
| [cleaning.py](src/vrm/cleaning.py) | 2 | One function per field that repairs a raw value or rejects it |
| [models.py](src/vrm/models.py) | 2–5 | Pydantic models for the [upload contract](docs/cashflow-upload-v1.json) and the output tables |
| [analytics.py](src/vrm/analytics.py) | 4 | IRR and NAV schedules |
| [hedging.py](src/vrm/hedging.py) | 5 | Roll dates, trade sizing and what to do when a hedge is already open |
| [\_\_main\_\_.py](src/vrm/__main__.py) | | The command line |

**Validation.** A value is repaired only if fix is obvious, like a stray
spaces in a `date` or `3,000,000` as text, and otherwise its row is rejected.
A value which can't be repaired means the entire deal can't be processed, because an IRR without its
principal repayment looks plausible but is wrong. In the sample all 126 rows
load, three after a repair.

**IRR.** The same calculation as Excel's XIRR, solved by bisection because it
always converges. Each currency's IRR uses the local amounts, and the fund IRR
uses the base (EUR) amounts so that deals in different currencies can be added
together.

**NAV.** On each date, NAV is the present value of the remaining cashflows,
discounted at the currency's IRR. Counting each day's own cashflow as remaining
gives NAV(0) = 0 and a final NAV equal to the last cashflow, as the brief's
sanity checks require.

**Hedging.** For each non-EUR currency, a 3-month forward exchanges 100% of
NAV into EUR, and a new forward replaces it every 3 months. The hedge recommendations
give the amount to exchange but not the rate, which the bank sets when the
trade is placed, so the code needs no live FX prices.

**Reruns.** Each trade's ID includes a fingerprint of the projections, so if
the same projections are run again, even as a CSV instead of an XLSX, they give
the same IDs and update the existing trades rather than duplicating them.

## Assumptions

**About the data**

- Each upload is a client's complete set of projections for a fund, not just
  the rows that changed, so it can be stored as a new version (Part 1).
- The sample has no deal IDs, so a deal is fund + currency, which only works
  while a fund holds one loan per currency. Beyond that, the optional
  `Deal ID` column would become required.
- Each deal's FX rate is the ratio of its base and local amounts, and those
  client rates are used for the analytics rather than market rates. One fixed
  rate per currency means the fund IRR has no FX gain or loss in it.
- Dates are used as given. Some quarter-ends fall on a weekend (30/09/2029 is
  a Sunday), which a holiday calendar would adjust in production.
- The file has no projection date, so hedges are planned from the first
  cashflow.

**About the method**

- IRR uses an actual/365 day count, as Excel's XIRR does.
- Each forward is sized at NAV after that day's cashflow, because NAV on the
  first date is 0 and would otherwise hedge nothing.
- Roll dates run every 3 months from the first cashflow, and the last forward
  settles on the final cashflow date.
- A fund only ever sells currencies forward. A currency it owed money in would
  need a forward buying it, which isn't supported.
- Rejecting a file when more than 5% of rows fail is my choice of threshold,
  not one from the brief. A few bad rows are likely typos, but that many
  suggests the whole export is broken, and maybe the client should be contacted.
- A deal with any rejected rows keeps its projections from the previous upload,
  flagged as out of date. I've assumed hedging on old figures is better than
  under-hedging the currency, though a client might prefer to hold hedging
  until the deal is fixed.

**What the sample data shows**

- Each deal has 19 quarterly interest payments over 20 quarters, so the last
  one looks missing. The data is used as received, which is why the IRRs sit a
  little below each deal's interest rate.
- The last GBP forward covers GBP 97.6m, but GBP 100m is repaid when it ends,
  so about GBP 2.4m arrives unhedged. That's because NAV is the repayment
  discounted back three months, and the brief asks for 100% of NAV to be hedged.
- Fund II is Fund I scaled by 1.4, so its IRRs are the same and its NAVs are
  1.4 times larger.

## Tests

| File | Covers |
|---|---|
| [test_cleaning.py](tests/test_cleaning.py) | Every repair and rejection for each field |
| [test_models.py](tests/test_models.py) | The upload contract and trade rules |
| [test_ingest.py](tests/test_ingest.py) | The FX check, deal and file rejection, duplicates, CSV vs XLSX, the content hash |
| [test_analytics.py](tests/test_analytics.py) | IRR and NAV against hand-worked cases and the brief's checks |
| [test_hedging.py](tests/test_hedging.py) | Roll dates, every case of `decide_action`, sizing and stable trade references |
| [test_sample.py](tests/test_sample.py) | End to end on the sample, including Fund II and the command line |
