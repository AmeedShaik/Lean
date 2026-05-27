# LEAN Backtest Dashboard

A small Streamlit app that parses a QuantConnect LEAN `results.json` and
renders an interactive dashboard for a CFD/Forex strategy (built around
XAUUSD, but instrument-agnostic).

## Install

```bash
cd tools/lean_dashboard
pip install -r requirements.txt
```

## Run locally

After running `lean backtest`, point the dashboard at the generated
`results.json` (Lean CLI writes one per run under `./backtests/<run>/`):

```bash
# Pre-load a file from the command line:
streamlit run dashboard.py -- --results ../../backtests/<run>/results.json

# Or just launch and use the sidebar to paste a path / upload a file:
streamlit run dashboard.py
```

You can also set `LEAN_RESULTS_PATH` in the environment to provide a default.

## Deploy to Streamlit Community Cloud

The app is structured so it deploys to [share.streamlit.io](https://share.streamlit.io)
without any changes. Use the upload widget in the sidebar to push your
`results.json` from your laptop to the hosted app.

1. Sign in to <https://share.streamlit.io> with your GitHub account and
   authorise it to read this fork.
2. Click **Create app -> Deploy a public app from GitHub**.
3. Fill in the form:

   | Field | Value |
   |---|---|
   | Repository | `AmeedShaik/Lean` |
   | Branch | `master` (or whichever branch holds this folder) |
   | Main file path | `tools/lean_dashboard/dashboard.py` |
   | App URL | pick anything, e.g. `lean-xauusd-dashboard` |

4. Open **Advanced settings** and set **Python version** to `3.11` (the
   pinned versions in `requirements.txt` are tested on 3.11 and 3.12).
   Streamlit Cloud ignores `runtime.txt`; the dropdown is the only
   supported way to pin Python.
5. Click **Deploy**. First boot installs `pandas`, `plotly`, and `streamlit`
   from the co-located `requirements.txt` and takes ~2 minutes.

Once deployed, the app lives at
`https://<app-url>.streamlit.app`. Open it, upload a `results.json` from
your laptop via the sidebar uploader, and the dashboard will render.

### Notes for hosted use

* Streamlit Community Cloud's filesystem is ephemeral, so the **Write CSVs
  to disk** button is not useful there - prefer the **Download
  equity_curve.csv / orders.csv** buttons, which stream files straight to
  your browser.
* The bundled `.streamlit/config.toml` raises the upload size cap to
  500 MB so long backtests with tick-resolution data can still be uploaded.
* If you would rather not upload `results.json` each session, commit a
  small sample file under `tools/lean_dashboard/sample/` and use the path
  field in the sidebar instead - paths are evaluated relative to the
  repo root on Cloud.

## What it shows

* **Headline statistics** - Total Return, Sharpe Ratio, Win Rate, Drawdown,
  and a few other commonly-tracked KPIs from the `Statistics` block, plus a
  collapsible view of the full statistics dictionary.
* **Equity curve** - Plotly line chart with zoom and a range slider, sourced
  from `Charts -> Strategy Equity -> Series -> Equity -> Values`. UNIX
  timestamps are converted to UTC datetimes. If `Charts -> Benchmark` is
  present, the benchmark price series is overlaid (rebased to the starting
  equity value so the comparison is on the same scale).
* **Drawdown** - running drawdown-from-peak in percent, computed from the
  equity curve and rendered as a filled-area Plotly chart.
* **Daily PnL** - day-over-day change in portfolio value (UTC days),
  rendered as green/red bars with a small win/loss-day summary underneath.
* **Orders table** - sortable Streamlit dataframe sourced from `Orders`,
  with numeric `Type`, `Status`, and `Direction` enums mapped to readable
  labels and prices preserved to 5 decimal places (XAUUSD ticks are not
  rounded).

## CSV exports for Power BI

Use the **Export for Power BI** section to either:

* click *Write equity_curve.csv, orders.csv, drawdown.csv, daily_pnl.csv*
  (writes into the directory shown in the sidebar, default `./exports` -
  local runs only), or
* use the per-file *Download* buttons (works locally and on Cloud).

All four files use ISO 8601 timestamps with offsets (or `YYYY-MM-DD` for
the daily file) so Power BI's locale-aware parser handles them
deterministically. Floats are written with 6 decimal places.

### Suggested Power BI model

* `equity_curve.csv` -> fact table for time-series visuals (line chart of
  portfolio value).
* `drawdown.csv` -> fact table for drawdown analytics (max-drawdown
  duration, underwater curve).
* `daily_pnl.csv` -> fact table for trade-day summaries (win-rate by
  weekday, monthly heatmap, cumulative PnL).
* `orders.csv` -> fact table for trade-level analytics (PnL by direction,
  fills per day, slippage versus reference price, etc.).
* A simple Date dimension joined on `time` / `date` lets you slice all of
  them by day/week/month for the Equity Market Intelligence Report.
