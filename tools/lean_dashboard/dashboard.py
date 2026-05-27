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
from typing import Any, Dict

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


def extract_benchmark(results: Dict[str, Any]) -> pd.DataFrame:
    """Extract the Benchmark price series, if LEAN emitted one.

    LEAN writes benchmark prices to ``Charts -> Benchmark -> Series ->
    Benchmark -> Values``. Returns an empty DataFrame if no benchmark
    is present in the results.

    Returns a DataFrame with columns ``[time, benchmark]`` (UTC-aware).
    """
    try:
        values = results["Charts"]["Benchmark"]["Series"]["Benchmark"]["Values"]
    except KeyError:
        return pd.DataFrame(columns=["time", "benchmark"])

    return _parse_series_values(values).rename(columns={"value": "benchmark"})


def compute_drawdown(equity: pd.DataFrame) -> pd.DataFrame:
    """Compute the running drawdown from peak, in percent.

    Drawdown at time t is ``(equity_t - max(equity_0..t)) / max(...) * 100``,
    so values are <= 0. Useful both for the dashboard and for Power BI
    (drawdown analytics, max-drawdown duration).

    Returns a DataFrame with columns ``[time, drawdown_pct]``.
    """
    if equity.empty:
        return pd.DataFrame(columns=["time", "drawdown_pct"])

    running_max = equity["equity"].cummax()
    drawdown_pct = (equity["equity"] - running_max) / running_max * 100.0
    return pd.DataFrame(
        {"time": equity["time"].values, "drawdown_pct": drawdown_pct.values}
    )


def compute_daily_pnl(equity: pd.DataFrame) -> pd.DataFrame:
    """Resample the equity curve to daily and compute day-over-day PnL.

    The equity curve is sampled at LEAN's chart resolution (often
    sub-daily); we take the last point of each UTC day and diff. The
    first day has no prior reference and is dropped.

    Returns a DataFrame with columns ``[date, pnl, equity_close]``.
    """
    if equity.empty:
        return pd.DataFrame(columns=["date", "pnl", "equity_close"])

    daily = (
        equity.set_index("time")["equity"]
        .resample("1D")
        .last()
        .dropna()
    )
    pnl = daily.diff()
    out = pd.DataFrame({"date": daily.index, "equity_close": daily.values, "pnl": pnl.values})
    return out.dropna(subset=["pnl"]).reset_index(drop=True)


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
    drawdown: pd.DataFrame | None = None,
    daily_pnl: pd.DataFrame | None = None,
) -> Dict[str, Path]:
    """Write the cleaned DataFrames into ``out_dir`` as CSVs.

    Always writes ``equity_curve.csv`` and ``orders.csv``. If the optional
    ``drawdown`` / ``daily_pnl`` frames are supplied, also writes
    ``drawdown.csv`` and ``daily_pnl.csv`` so the same files can drive the
    Power BI Equity Market Intelligence Report directly.

    * Timestamps are written as ISO 8601 with offset so Power BI parses them
      deterministically regardless of the user's locale.
    * Floats use 6 decimal places - enough headroom for XAUUSD (typically 2
      dp) and FX pairs (typically 5 dp) without losing precision.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: Dict[str, Path] = {}

    eq_path = out_dir / "equity_curve.csv"
    equity.to_csv(eq_path, index=False, date_format="%Y-%m-%dT%H:%M:%S%z")
    written["equity_curve"] = eq_path

    od_path = out_dir / "orders.csv"
    orders.to_csv(
        od_path,
        index=False,
        date_format="%Y-%m-%dT%H:%M:%S%z",
        float_format="%.6f",
    )
    written["orders"] = od_path

    if drawdown is not None and not drawdown.empty:
        dd_path = out_dir / "drawdown.csv"
        drawdown.to_csv(
            dd_path,
            index=False,
            date_format="%Y-%m-%dT%H:%M:%S%z",
            float_format="%.6f",
        )
        written["drawdown"] = dd_path

    if daily_pnl is not None and not daily_pnl.empty:
        dp_path = out_dir / "daily_pnl.csv"
        daily_pnl.to_csv(
            dp_path,
            index=False,
            date_format="%Y-%m-%d",
            float_format="%.6f",
        )
        written["daily_pnl"] = dp_path

    return written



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
    benchmark = extract_benchmark(results)
    orders = extract_orders(results)
    drawdown = compute_drawdown(equity)
    daily_pnl = compute_daily_pnl(equity)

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

    # ---- Equity curve (with optional benchmark overlay) -------------------
    st.subheader("Equity curve")
    if equity.empty:
        st.warning("No equity curve points found in results.json.")
    else:
        show_benchmark = False
        if not benchmark.empty:
            show_benchmark = st.checkbox(
                "Overlay benchmark (rebased to starting equity)",
                value=True,
                help=(
                    "LEAN's benchmark is a price series. We rebase it so its "
                    "first point matches the starting equity value, which "
                    "makes a like-for-like visual comparison."
                ),
            )

        fig = go.Figure()
        fig.add_trace(
            go.Scatter(
                x=equity["time"],
                y=equity["equity"],
                mode="lines",
                name="Equity",
                line=dict(width=2, color="#FFB000"),
                hovertemplate=(
                    "%{x|%Y-%m-%d %H:%M:%S}<br>$%{y:,.2f}<extra></extra>"
                ),
            )
        )
        if show_benchmark:
            # Rebase benchmark prices so the first sample equals the starting
            # equity value -- otherwise the two series live on different
            # scales and the comparison is meaningless.
            start_equity = float(equity["equity"].iloc[0])
            start_benchmark = float(benchmark["benchmark"].iloc[0])
            scale = start_equity / start_benchmark if start_benchmark else 1.0
            fig.add_trace(
                go.Scatter(
                    x=benchmark["time"],
                    y=benchmark["benchmark"] * scale,
                    mode="lines",
                    name="Benchmark (rebased)",
                    line=dict(width=1.5, dash="dot", color="#5A9CFF"),
                    hovertemplate=(
                        "%{x|%Y-%m-%d %H:%M:%S}<br>$%{y:,.2f}<extra>"
                        "Benchmark</extra>"
                    ),
                )
            )
        fig.update_layout(
            xaxis_title="Time (UTC)",
            yaxis_title="Portfolio value (account currency)",
            xaxis=dict(rangeslider=dict(visible=True), type="date"),
            margin=dict(l=10, r=10, t=30, b=10),
            height=480,
            legend=dict(orientation="h", yanchor="bottom", y=1.02),
        )
        st.plotly_chart(fig, use_container_width=True)

    # ---- Drawdown ----------------------------------------------------------
    st.subheader("Drawdown from peak (%)")
    if drawdown.empty:
        st.info("No drawdown data (equity curve is empty).")
    else:
        dd_fig = go.Figure()
        dd_fig.add_trace(
            go.Scatter(
                x=drawdown["time"],
                y=drawdown["drawdown_pct"],
                mode="lines",
                name="Drawdown %",
                fill="tozeroy",
                line=dict(width=1.2, color="#E74C3C"),
                hovertemplate=(
                    "%{x|%Y-%m-%d %H:%M:%S}<br>%{y:.2f}%<extra></extra>"
                ),
            )
        )
        dd_fig.update_layout(
            xaxis_title="Time (UTC)",
            yaxis_title="Drawdown (%)",
            yaxis=dict(ticksuffix="%"),
            margin=dict(l=10, r=10, t=10, b=10),
            height=300,
        )
        st.plotly_chart(dd_fig, use_container_width=True)

    # ---- Daily PnL bars ----------------------------------------------------
    st.subheader("Daily PnL (account currency)")
    if daily_pnl.empty:
        st.info("Backtest is too short to derive a daily PnL series.")
    else:
        colors = ["#2ECC71" if v >= 0 else "#E74C3C" for v in daily_pnl["pnl"]]
        pnl_fig = go.Figure()
        pnl_fig.add_trace(
            go.Bar(
                x=daily_pnl["date"],
                y=daily_pnl["pnl"],
                marker_color=colors,
                name="Daily PnL",
                hovertemplate="%{x|%Y-%m-%d}<br>$%{y:,.2f}<extra></extra>",
            )
        )
        pnl_fig.update_layout(
            xaxis_title="Date (UTC)",
            yaxis_title="PnL",
            margin=dict(l=10, r=10, t=10, b=10),
            height=320,
            bargap=0.15,
        )
        st.plotly_chart(pnl_fig, use_container_width=True)
        # Quick win/loss-day stats so the bars are interpretable at a glance.
        wins = int((daily_pnl["pnl"] > 0).sum())
        losses = int((daily_pnl["pnl"] < 0).sum())
        flat = int((daily_pnl["pnl"] == 0).sum())
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Up days", f"{wins}")
        c2.metric("Down days", f"{losses}")
        c3.metric("Flat days", f"{flat}")
        c4.metric("Avg daily PnL", f"${daily_pnl['pnl'].mean():,.2f}")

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
    if st.button("Write equity_curve.csv, orders.csv, drawdown.csv, daily_pnl.csv"):
        written = export_csvs(equity, orders, out_dir, drawdown, daily_pnl)
        st.success(
            "Wrote:\n"
            + "\n".join(f"* {p}" for p in written.values())
        )

    # In-browser downloads as a convenience (works on Streamlit Cloud too).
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
    c3, c4 = st.columns(2)
    c3.download_button(
        "Download drawdown.csv",
        data=drawdown.to_csv(
            index=False,
            date_format="%Y-%m-%dT%H:%M:%S%z",
            float_format="%.6f",
        ),
        file_name="drawdown.csv",
        mime="text/csv",
        disabled=drawdown.empty,
    )
    c4.download_button(
        "Download daily_pnl.csv",
        data=daily_pnl.to_csv(
            index=False,
            date_format="%Y-%m-%d",
            float_format="%.6f",
        ),
        file_name="daily_pnl.csv",
        mime="text/csv",
        disabled=daily_pnl.empty,
    )


if __name__ == "__main__":
    render_dashboard()
