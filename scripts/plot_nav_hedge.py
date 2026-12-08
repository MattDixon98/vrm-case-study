"""Draws the sample chart in Part 4: Fund I's GBP NAV with the hedged notional over it.

Run from the repo root with matplotlib installed (pip install -e ".[docs]"):

    python scripts/plot_nav_hedge.py
"""

import matplotlib.pyplot as plt

from vrm.analytics import fund_analytics
from vrm.hedging import recommend_hedges
from vrm.ingest import content_hash, ingest
from vrm.models import Currency, fund_code

cashflows = ingest("data/CST_Case_Study_data_1_1.xlsx").for_fund(fund_code("Fund I"))
analytics = fund_analytics(cashflows)
trades = recommend_hedges(analytics, content_hash(cashflows)[:8])

# NAV after each day's cashflow, which is what each forward is sized to.
# The last date is left out because NAV is 0 once the principal repays.
nav = analytics.nav_schedules[Currency.GBP][:-1]
nav_dates = [p.valuation_date for p in nav]
nav_values = [p.exposure_after_cashflow / 1_000_000 for p in nav]

# Each forward is held from its trade date to its value date, so draw it as steps
gbp = [t for t in trades if t.sell_currency == Currency.GBP]
hedge_dates = [t.trade_date for t in gbp] + [gbp[-1].value_date]
hedge_values = [t.notional_sell / 1_000_000 for t in gbp] + [gbp[-1].notional_sell / 1_000_000]

plt.figure(figsize=(8, 4))
plt.plot(nav_dates, nav_values, marker="o", label="NAV after the day's cashflow")
plt.step(hedge_dates, hedge_values, where="post", label="Hedged notional")
plt.ylim(96, 101)
plt.ylabel("GBP m")
plt.title("Fund I, GBP: NAV and hedged notional (axis starts at 96m)")
plt.legend()
plt.grid(alpha=0.3)
plt.tight_layout()
plt.savefig("docs/img/fund-i-gbp-nav-hedge.png", dpi=150)
