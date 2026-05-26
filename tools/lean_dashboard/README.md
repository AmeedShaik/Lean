# LEAN Backtest Dashboard

A small Streamlit app that parses a QuantConnect LEAN `results.json` and
renders an interactive dashboard for a CFD/Forex strategy (built around
XAUUSD, but instrument-agnostic).

## Install

```bash
cd tools/lean_dashboard
pip install -r requirements.txt
```

## Run

After running `lean backtest`, point the dashboard at the generated
`results.json` (Lean CLI writes one per run under `./backtests/<run>/`):

```bash
# Pre-load a file from the command line:
streamlit run dashboard.py -- --results ../../backtests/<run>/results.json

# Or just launch and use the sidebar to paste a path / upload a file:
streamlit run dashboard.py
```

You can also set `LEAN_RESULTS_PATH` in the environment to provide a default.

## What it shows

* **Headline statistics** - Total Return, Sharpe Ratio, Win Rate, Drawdown,
  and a few other commonly-tracked KPIs from the `Statistics` block, plus a
  collapsible view of the full statistics dictionary.
* **Equity curve** - Plotly line chart with zoom and a range slider, sourced
  from `Charts -> Strategy Equity -> Series -> Equity -> Values`. UNIX
  timestamps are converted to UTC datetimes.
* **Orders table** - sortable Streamlit dataframe sourced from `Orders`,
  with numeric `Type`, `Status`, and `Direction` enums mapped to readable
  labels and prices preserved to 5 decimal places (XAUUSD ticks are not
  rounded).

## CSV exports for Power BI

Use the **Export for Power BI** section to either:

* click *Write equity_curve.csv and orders.csv to disk* (writes into the
  directory shown in the sidebar, default `./exports`), or
* use the per-file *Download* buttons.

Both files use ISO 8601 timestamps with offsets so Power BI's locale-aware
parser handles them deterministically. Floats are written with 6 decimal
places.

### Suggested Power BI model

* `equity_curve.csv` -> fact table for time-series visuals (line chart of
  portfolio value, drawdown calculations via DAX).
* `orders.csv` -> fact table for trade-level analytics (P&L by direction,
  fills per day, slippage versus reference price, etc.).
* A simple Date dimension joined on `time` lets you slice both by
  day/week/month for the Equity Market Intelligence Report.
