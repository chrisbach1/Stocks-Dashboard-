import os
import math
import json
import pandas as pd
import streamlit as st
import requests
from requests.exceptions import RequestException, Timeout, ConnectionError as ReqConnError
from streamlit.components.v1 import html

API_BASE = os.environ.get("STOCKS_API_BASE", "http://127.0.0.1:5000")

st.set_page_config(page_title="Stocks Dashboard", page_icon="📈", layout="wide")
st.title("Stocks Dashboard")

# ---------------- Sidebar ----------------
with st.sidebar:
    st.header("Settings")
    ticker = st.text_input("Ticker", "AAPL").upper().strip()
    period = st.selectbox("Period", ["1mo", "3mo", "6mo", "ytd", "1y", "2y", "5y", "10y", "max"], index=2)
    interval = st.selectbox("Interval", ["1d", "1h", "30m", "15m", "5m", "1m"], index=0)
    st.caption("Tip: intraday intervals are limited for long periods.")
    show_backend_status = st.checkbox("Show backend status", value=True)

# ---------------- Helpers ----------------
def to_float(x):
    try:
        if x is None:
            return None
        v = float(x)
        return None if math.isnan(v) else v
    except Exception:
        return None

def fmt_num(x, nd=2):
    v = to_float(x)
    return "-" if v is None else f"{v:.{nd}f}"

def call_api(path, params=None, timeout=15):
    try:
        r = requests.get(f"{API_BASE}{path}", params=params or {}, timeout=timeout)
        r.raise_for_status()
        return True, r.json()
    except (ReqConnError, Timeout) as e:
        return False, f"Cannot reach API: {e}"
    except RequestException as e:
        try:
            return False, r.json()
        except Exception:
            return False, f"API error: {e}"

@st.cache_data(ttl=180)
def backend_alive():
    ok, res = call_api("/api/quote", {"ticker": "AAPL"}, timeout=5)
    return ok and isinstance(res, dict) and bool(res.get("ok"))

@st.cache_data(ttl=300)
def fetch_quote(t):
    return call_api("/api/quote", {"ticker": t}, timeout=15)

@st.cache_data(ttl=300)
def fetch_history(t, p, i):
    return call_api("/api/history", {"ticker": t, "period": p, "interval": i}, timeout=30)

# ----- Apex candlestick renderer (via CDN, no extra pip) -----
def render_apex_candlestick(df, title="Candlestick", height=360, decimals=2, compact=False):
    # Build OHLC structure for Apex: [{x: <iso>, y: [o,h,l,c]}, ...]
    cdata = []
    for _, row in df.iterrows():
        o, h, l, c = row.get("Open"), row.get("High"), row.get("Low"), row.get("Close")
        if pd.notna(o) and pd.notna(h) and pd.notna(l) and pd.notna(c):
            cdata.append({
                "x": row["Date"],  # ISO-like string from API is fine
                "y": [float(o), float(h), float(l), float(c)]
            })

    series_json = json.dumps([{"name": "OHLC", "data": cdata}], ensure_ascii=False)
    # options WITHOUT formatter
    options = {
        "chart": {"type": "candlestick", "height": height, "toolbar": {"show": True}, "zoom": {"enabled": True}},
        "xaxis": {"type": "datetime"},
        "yaxis": {"tooltip": {"enabled": True}},  # we'll set labels.formatter in JS
        "title": {"text": title, "align": "left"},
        "grid": {"borderColor": "#f1f3f5"}
    }
    options_json = json.dumps(options, ensure_ascii=False)

    # JS formatter: choose decimals or compact notation
    # compact=True uses K/M/B suffixes via Intl.NumberFormat
    js_formatter = (
        f"""(val) => new Intl.NumberFormat('en-US', {{
                notation: 'compact', maximumFractionDigits: {decimals}
            }}).format(val)"""
        if compact else
        f"""(val) => Number(val).toFixed({decimals})"""
    )

    html_content = f"""
    <div id="apex_candle" style="width:100%;"></div>
    <script src="https://cdn.jsdelivr.net/npm/apexcharts"></script>
    <script>
      const series = {series_json};
      const options = {options_json};
      // inject a real JS function AFTER parsing JSON
      options.yaxis = options.yaxis || {{}};
      options.yaxis.labels = options.yaxis.labels || {{}};
      options.yaxis.labels.formatter = {js_formatter};
      const chart = new ApexCharts(document.querySelector("#apex_candle"), {{...options, series}});
      chart.render();
    </script>
    """
    html(html_content, height=height+40)


# ---------------- Layout ----------------
col1, col2 = st.columns([3, 2])

if show_backend_status:
    st.caption("✅ API reachable" if backend_alive() else "⚠️ API not reachable")

if not ticker:
    st.info("Enter a ticker symbol to begin.")
    st.stop()

# --- Quote panel
ok_q, qres = fetch_quote(ticker)
if not ok_q or not qres.get("ok"):
    msg = qres if isinstance(qres, str) else qres.get("error", "Quote error")
    st.error(msg)
    st.stop()

q = qres.get("data", {}) or {}
with col2:
    st.subheader(f"{q.get('ticker', ticker)} Snapshot")
    price = q.get("last_price") if q.get("last_price") is not None else q.get("prev_close")
    c1, c2 = st.columns(2)
    c1.metric("Price", fmt_num(price))
    c2.metric("Prev Close", fmt_num(q.get("prev_close")))
    c1.metric("Day High", fmt_num(q.get("day_high")))
    c2.metric("Day Low", fmt_num(q.get("day_low")))
    c1.metric("52W High", fmt_num(q.get("year_high")))
    c2.metric("52W Low", fmt_num(q.get("year_low")))
    exch = q.get("exchange") or "?"
    curr = q.get("currency") or "?"
    st.caption(f"Exchange: {exch} • Currency: {curr}")
    mcap = to_float(q.get("market_cap"))
    if mcap is not None:
        try:
            st.caption(f"Market Cap: {int(mcap):,}")
        except Exception:
            st.caption(f"Market Cap: {mcap:,.0f}")

# --- History + Candlestick chart
ok_h, hres = fetch_history(ticker, period, interval)
if not ok_h or not hres.get("ok"):
    msg = hres if isinstance(hres, str) else hres.get("error", "History error")
    with col1:
        st.error(msg)
    st.stop()

rows = hres.get("data", [])
if not rows:
    with col1:
        st.warning("No historical data returned.")
    st.stop()

df = pd.DataFrame(rows).sort_values("Date")

with col1:
    st.subheader(f"{ticker} — {period} / {interval}")
    render_apex_candlestick(df, title=f"{ticker} Candlestick")

with st.expander("Show raw data"):
    st.dataframe(df.tail(200), width="stretch")

# Simple returns table
if "Close" in df.columns:
    try:
        r = pd.to_numeric(df["Close"], errors="coerce").pct_change()
        if r.notna().any():
            stats = r.describe()[["mean","std","min","25%","50%","75%","max"]].to_frame("Return")
            st.subheader("Daily Return Stats")
            st.table(stats.style.format({"Return": "{:.4f}"}))
    except Exception:
        pass

# Debug expanders (optional)
with st.expander("Debug: raw quote response"):
    st.json(qres)
with st.expander("Debug: raw history response"):
    st.json(hres)
