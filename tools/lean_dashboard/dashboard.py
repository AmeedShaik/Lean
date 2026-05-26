"""
LEAN Backtest Dashboard
=======================

Parses a QuantConnect LEAN local backtest ``results.json`` (the file written
by ``lean backtest`` into ``./backtests/<run>/``) and renders an interactive
Streamlit dashboard with:

* Headline statistics (Total Return, Sharpe, Win Rate, Drawdown, ...)
* Plotly equity curve with zoom / range slider
* Sortable orders table
* CSV exports tailored for downstream consumption in Power BI

The script is intentionally CFD-friendly: prices are kept as full-precision
floats so XAUUSD (and similar multi-decimal instruments) are not rounded.

Run
---
    pip install -r requirements.txt
    streamlit run dashboard.py
    # ...or pre-load a file:
    streamlit run dashboard.py -- --results /path/to/results.json
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Dict, Tuple

import pandas as pd
import plotly.graph_objects as go
import streamlit as st


# ---------------------------------------------------------------------------
# LEAN enum mappings (numeric -> human readable).
# Source: QuantConnect.Orders.OrderType / OrderStatus / OrderDirection.
# ---------------------------------------------------------------------------
ORDER_TYPE_MAP: Dict[int, str] = {
    0: "Market",
    1: "Limit",
    2: "StopMarket",
    3: "StopLimit",
    4: "MarketOnOpen",
    5: "MarketOnClose",
    6: "OptionExercise",
    7: "LimitIfTouched",
    8: "ComboMarket",
    9: "ComboLimit",
    10: "ComboLegLimit",
    11: "TrailingStop",
}

ORDER_STATUS_MAP: Dict[int, str] = {
    0: "New",
    1: "Submitted",
    2: "PartiallyFilled",
    3: "Filled",
    4: "Canceled",
    5: "None",
    6: "Invalid",
    7: "CancelPending",
    8: "UpdateSubmitted",
}

ORDER_DIRECTION_MAP: Dict[int, str] = {0: "Buy", 1: "Sell", 2: "Hold"}


# ---------------------------------------------------------------------------
# 1. JSON parsing & data extraction
# ---------------------------------------------------------------------------
def load_results(path: str | os.PathLike) -> Dict[str, Any]:
    """Load and return the raw LEAN ``results.json`` as a Python dict."""
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def extract_statistics(results: Dict[str, Any]) -> Dict[str, str]:
    """Return the flat ``Statistics`` dictionary from results.json.

    LEAN serialises every statistic as a string (e.g. ``"12.34%"`` or
    ``"1.234"``), so we keep the raw strings here and let the UI / Power BI
    coerce them as needed.
    """
    return dict(results.get("Statistics", {}))


def _parse_series_values(values: list) -> pd.DataFrame:
    """Normalise a LEAN chart ``Values`` array into ``[time, value]``.

    LEAN may emit either:
      * line points - ``{"x": <unix_seconds>, "y": <value>}``
      * candle bars - ``{"x": <unix_seconds>, "open": ..., "high": ...,
                         "low": ..., "close": ...}`` (newer LEAN versions)

    Both shapes are collapsed into a single 2-column frame.
    """
    if not values:
        return pd.DataFrame(columns=["time", "value"])

    df = pd.DataFrame(values)
    if "y" in df.columns:
        y = df["y"]
    elif "close" in df.columns:
        # Use the bar close as the equity sample.
        y = df["close"]
    else:
        raise ValueError("Series has neither 'y' nor 'close' fields.")

    out = pd.DataFrame(
        {
            "time": pd.to_datetime(df["x"], unit="s", utc=True),
            "value": pd.to_numeric(y, errors="coerce"),
        }
    )
    return out.dropna(subset=["value"]).reset_index(drop=True)


def extract_equity_curve(results: Dict[str, Any]) -> pd.DataFrame:
    """Extract the Strategy Equity time series.

    Returns a DataFrame with columns ``[time, equity]`` (UTC-aware).
    """
    try:
        values = results["Charts"]["Strategy Equity"]["Series"]["Equity"]["Values"]
    except KeyError as exc:
        raise KeyError(f"Equity curve not found in results.json: {exc}") from exc

    return _parse_series_values(values).rename(columns={"value": "equity"})


def extract_orders(results: Dict[str, Any]) -> pd.DataFrame:
    """Extract executed orders into a tidy DataFrame.

    Columns: ``order_id, time, symbol, type, direction, quantity, price,
    status, tag``. Quantity and price preserve full numeric precision so
    CFD instruments (XAUUSD, indices, ...) are not silently truncated.
    """
    orders = results.get("Orders", {}) or {}
    rows = []
    for oid, order in orders.items():
        # The Symbol field is sometimes a flat string and sometimes a full
        # Lean Symbol object - handle both shapes.
        sym = order.get("Symbol")
        if isinstance(sym, dict):
            sym_value = sym.get("Value") or sym.get("ID") or ""
        else:
            sym_value = sym or ""

        # Field naming varies slightly between LEAN versions; try the most
        # specific timestamp first, then fall back.
        ts = (
            order.get("LastFillTime")
            or order.get("Time")
            or order.get("CreatedTime")
            or order.get("LastUpdateTime")
        )
        time = pd.to_datetime(ts, utc=True, errors="coerce")

        rows.append(
            {
                "order_id": oid,
                "time": time,
                "symbol": sym_value,
                "type": ORDER_TYPE_MAP.get(order.get("Type"), order.get("Type")),
                "direction": ORDER_DIRECTION_MAP.get(
                    order.get("Direction"), order.get("Direction")
                ),
                "quantity": pd.to_numeric(order.get("Quantity"), errors="coerce"),
                "price": pd.to_numeric(order.get("Price"), errors="coerce"),
                "status": ORDER_STATUS_MAP.get(
                    order.get("Status"), order.get("Status")
                ),
                "tag": order.get("Tag", ""),
            }
        )

    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values("time").reset_index(drop=True)
    return df


# ---------------------------------------------------------------------------
# 2. CSV export (for Power BI)
# ---------------------------------------------------------------------------
def export_csvs(
    equity: pd.DataFrame,
    orders: pd.DataFrame,
    out_dir: str | os.PathLike = ".",
) -> Tuple[Path, Path]:
    """Write ``equity_curve.csv`` and ``orders.csv`` into ``out_dir``.

    * Timestamps are written as ISO 8601 with offset so Power BI parses them
      deterministically regardless of the user's locale.
    * Floats use 6 decimal places - enough headroom for XAUUSD (typically 2
      dp) and FX pairs (typically 5 dp) without losing precision.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    eq_path = out_dir / "equity_curve.csv"
    od_path = out_dir / "orders.csv"

    equity.to_csv(eq_path, index=False, date_format="%Y-%m-%dT%H:%M:%S%z")
    orders.to_csv(
        od_path,
        index=False,
        date_format="%Y-%m-%dT%H:%M:%S%z",
        float_format="%.6f",
    )
    return eq_path, od_path


# ---------------------------------------------------------------------------
# 3. Streamlit UI
# ---------------------------------------------------------------------------
HEADLINE_STATS = [
    "Total Return",
    "Net Profit",
    "Sharpe Ratio",
    "Sortino Ratio",
    "Win Rate",
    "Loss Rate",
    "Drawdown",
    "Total Orders",
    "Compounding Annual Return",
    "Profit-Loss Ratio",
]


def _resolve_results_path() -> str | None:
    """Read ``--results`` from the CLI or fall back to ``$LEAN_RESULTS_PATH``."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--results", default=None)
    args, _ = parser.parse_known_args()
    return args.results or os.environ.get("LEAN_RESULTS_PATH")


def render_dashboard() -> None:
    st.set_page_config(
        page_title="LEAN Backtest Dashboard",
        layout="wide",
        page_icon=":chart_with_upwards_trend:",
    )
    st.title("LEAN Backtest Dashboard - XAUUSD")

    # ---- Sidebar: pick a results.json --------------------------------------
    default_path = _resolve_results_path() or ""
    with st.sidebar:
        st.header("Backtest source")
        results_path = st.text_input("Path to results.json", value=default_path)
        uploaded = st.file_uploader("...or upload results.json", type=["json"])
        out_dir = st.text_input("CSV output directory", value="./exports")

    if uploaded is not None:
        results = json.load(uploaded)
    elif results_path and Path(results_path).is_file():
        results = load_results(results_path)
    else:
        st.info(
            "Provide a path to a LEAN `results.json` in the sidebar "
            "or upload one to begin."
        )
        return

    stats = extract_statistics(results)
    equity = extract_equity_curve(results)
    orders = extract_orders(results)

    # ---- Headline metrics --------------------------------------------------
    st.subheader("Headline statistics")
    visible = [k for k in HEADLINE_STATS if k in stats]
    # Render as rows of up to 5 columns so we get a proper grid rather
    # than vertical stacking inside a single column.
    for start in range(0, len(visible), 5):
        chunk = visible[start : start + 5]
        cols = st.columns(5)
        for col, key in zip(cols, chunk):
            col.metric(key, stats.get(key, "n/a"))

    with st.expander("All statistics"):
        st.json(stats)

    # ---- Equity curve ------------------------------------------------------
    st.subheader("Equity curve")
    if equity.empty:
        st.warning("No equity curve points found in results.json.")
    else:
        fig = go.Figure()
        fig.add_trace(
            go.Scatter(
                x=equity["time"],
                y=equity["equity"],
                mode="lines",
                name="Equity",
                line=dict(width=2),
                hovertemplate=(
                    "%{x|%Y-%m-%d %H:%M:%S}<br>$%{y:,.2f}<extra></extra>"
                ),
            )
        )
        fig.update_layout(
            xaxis_title="Time (UTC)",
            yaxis_title="Portfolio value (account currency)",
            xaxis=dict(rangeslider=dict(visible=True), type="date"),
            margin=dict(l=10, r=10, t=30, b=10),
            height=480,
        )
        st.plotly_chart(fig, use_container_width=True)

    # ---- Orders ------------------------------------------------------------
    st.subheader(f"Orders ({len(orders):,})")
    if orders.empty:
        st.info("No orders in this backtest.")
    else:
        st.dataframe(
            orders,
            use_container_width=True,
            hide_index=True,
            column_config={
                # XAUUSD typically has 2dp; FX has 5dp. 5dp covers both
                # without rounding XAUUSD ticks.
                "price": st.column_config.NumberColumn("price", format="%.5f"),
                "quantity": st.column_config.NumberColumn(
                    "quantity", format="%.4f"
                ),
                "time": st.column_config.DatetimeColumn(
                    "time", format="YYYY-MM-DD HH:mm:ss"
                ),
            },
        )

    # ---- CSV export --------------------------------------------------------
    st.subheader("Export for Power BI")
    if st.button("Write equity_curve.csv and orders.csv to disk"):
        eq_path, od_path = export_csvs(equity, orders, out_dir)
        st.success(f"Wrote:\n* {eq_path}\n* {od_path}")

    # In-browser downloads as a convenience.
    c1, c2 = st.columns(2)
    c1.download_button(
        "Download equity_curve.csv",
        data=equity.to_csv(index=False, date_format="%Y-%m-%dT%H:%M:%S%z"),
        file_name="equity_curve.csv",
        mime="text/csv",
    )
    c2.download_button(
        "Download orders.csv",
        data=orders.to_csv(
            index=False,
            date_format="%Y-%m-%dT%H:%M:%S%z",
            float_format="%.6f",
        ),
        file_name="orders.csv",
        mime="text/csv",
    )


if __name__ == "__main__":
    render_dashboard()
