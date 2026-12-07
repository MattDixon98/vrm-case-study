# Case Study Brief

## Context

You are joining a fund-level hedging platform that helps private credit funds manage FX risk.

Funds hold deals in multiple currencies and report in a single base currency. The platform ingests deal and cashflow data from clients, computes risk metrics, and recommends hedging strategies to manage FX exposure.

The platform serves both internal analytics workflows and a client-facing web application.

## Task

The business wants to add **Fund-Level Risk Analytics & Hedge Recommendations**:

- Ingest projected cashflow schedules per deal — each with a type (Investment, Interest, Principal Repayment), currency, and date.
- Compute risk analytics per fund: IRR (currency-level and fund-level) and a NAV schedule per currency.
  - NAV(0) = 0
  - NAV(t) = Net Present Value of all remaining cashflows at time t, for t > 0
  - The discount factor to calculate PV is the relevant IRR
  - As a sanity check, your schedule should satisfy NAV(0) = 0 and NAV at the final cashflow date = the position's exit (terminal) value.
- Generate FX hedge recommendations: for each non-base-currency exposure, produce FX forward trades on a 3-month rolling basis at 100% of NAV.

## What We're Asking

### Part 1 — Schema Design (written)

Sketch data model definitions for the cashflow, NAV schedule, and FX hedge trade entities. Explain how they relate to Fund, Deal, and Currency, and how you'd handle schema evolution.

### Part 2 — Pipeline Design (written + pseudocode)

Design the pipeline from cashflow ingestion to hedge generation. Address:

- Trigger mechanism and step dependencies
- Where each piece of logic lives and how you'd separate concerns (e.g., ingestion vs. analytics vs. data serving)
- Dirty data handling and idempotency

### Part 3 — Implementation (code)

Build a Python module that reads the sample cashflow data, validates and cleans it using Pydantic models, and computes IRR (currency-level and fund-level) and the NAV schedule for Fund I. Include tests.

### Part 4 — Trade-offs (written, brief)

- How would you architect the backend to serve analytics and hedge recommendations to a client-facing web application?
- What changes if cashflow projections are revised mid-quarter and hedges are already in-flight?

## Data Input

- You are provided with a sample cashflow CSV containing projected cashflows for two funds across multiple currencies.
- Load and validate the data records. The data contains intentional errors (e.g., currency code typos, inconsistent date formats, numeric formatting issues). Identifying and handling these is part of the exercise.

## Deliverables

A GitHub repository containing:

- Design document (markdown) for Parts 1, 2, and 4
- Working Python code for Part 3 with tests
- README with your approach and assumptions

## Evaluation Criteria

- System design reasoning and trade-off analysis
- Schema design sensibility
- Code quality, testing, and data validation
- Understanding of distributed system interactions
- Clarity of communication
