from flask import Flask, request, jsonify
from flask_cors import CORS
import yfinance as yf
import pandas as pd

app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": "*"}})

def jerror(msg, code=400):
    return jsonify({"ok": False, "error": msg}), code

# --- Helpers -------------------------------------------------
def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten MultiIndex/tuple columns returned by yfinance."""
    if isinstance(df.columns, pd.MultiIndex):
        level0 = df.columns.get_level_values(0)
        common = {"Open", "High", "Low", "Close", "Adj Close", "Volume"}
        if any(n in level0 for n in common):
            df.columns = level0
        else:
            df.columns = [
                "_".join([str(x) for x in tup if x is not None and str(x) != ""])
                for tup in df.columns.to_list()
            ]
    else:
        # Rare case: columns are tuples but not MultiIndex
        new_cols, modified = [], False
        for c in df.columns:
            if isinstance(c, tuple):
                modified = True
                new_cols.append("_".join([str(x) for x in c if x]))
            else:
                new_cols.append(c)
        if modified:
            df.columns = new_cols
    return df

def pick_col(df: pd.DataFrame, *names: str):
    """Pick a column from candidates, case-insensitive."""
    colmap = {str(c).lower(): c for c in df.columns}
    for n in names:
        if n in df.columns:
            return n
        key = n.lower()
        if key in colmap:
            return colmap[key]
    return None

# --- Endpoints ----------------------------------------------
@app.get("/api/quote")
def quote():
    ticker = (request.args.get("ticker") or "").upper().strip()
    if not ticker:
        return jerror("Missing ?ticker=", 400)

    t = yf.Ticker(ticker)
    fi = t.fast_info or {}

    # Build robust snapshot from recent history (fallback to fast_info)
    try:
        hist = t.history(period="1mo", interval="1d", auto_adjust=False)
    except Exception as e:
        return jerror(f"yfinance history error: {e}", 502)

    last_price = None
    day_high = day_low = open_ = prev_close = None

    if hist is not None and not hist.empty:
        last = hist.iloc[-1]
        if len(hist) > 1:
            prev = hist.iloc[-2]
            prev_close = float(prev.get("Close")) if pd.notna(prev.get("Close")) else None
        last_price = float(last.get("Close")) if pd.notna(last.get("Close")) else None
        day_high   = float(last.get("High"))  if pd.notna(last.get("High"))  else None
        day_low    = float(last.get("Low"))   if pd.notna(last.get("Low"))   else None
        open_      = float(last.get("Open"))  if pd.notna(last.get("Open"))  else None

    # Compute 52-week stats
    try:
        y52 = t.history(period="1y", interval="1d", auto_adjust=False)
        year_high = float(y52["High"].max()) if not y52.empty else None
        year_low  = float(y52["Low"].min())  if not y52.empty else None
    except Exception:
        year_high = fi.get("year_high")
        year_low  = fi.get("year_low")

    data = {
        "ticker": ticker,
        "currency": fi.get("currency"),
        "exchange": fi.get("exchange"),
        "last_price": last_price or fi.get("last_price") or fi.get("previous_close"),
        "day_high": day_high or fi.get("day_high"),
        "day_low": day_low or fi.get("day_low"),
        "open": open_ or fi.get("open"),
        "prev_close": prev_close or fi.get("previous_close"),
        "year_high": year_high,
        "year_low": year_low,
        "market_cap": fi.get("market_cap"),
        "shares": fi.get("shares"),
        "source": "history+fast_info" if (hist is not None and not hist.empty) else "fast_info_only",
    }
    return jsonify({"ok": True, "data": data})

@app.get("/api/history")
def history():
    ticker = (request.args.get("ticker") or "").upper().strip()
    period = (request.args.get("period") or "6mo").lower().strip()
    interval = (request.args.get("interval") or "1d").lower().strip()
    if not ticker:
        return jerror("Missing ?ticker=", 400)

    try:
        df = yf.download(
            tickers=ticker,
            period=period,
            interval=interval,
            progress=False,
            threads=False,
            auto_adjust=False,
            group_by="column",
        )
    except Exception as e:
        return jerror(f"Download error: {e}", 502)

    if df is None or df.empty:
        return jerror(f"No history for '{ticker}' (period={period}, interval={interval}).", 404)

    df = df.reset_index()
    df = flatten_columns(df)

    # Time column
    time_col = "Datetime" if "Datetime" in df.columns else ("Date" if "Date" in df.columns else df.columns[0])
    try:
        df[time_col] = pd.to_datetime(df[time_col]).dt.strftime("%Y-%m-%dT%H:%M:%S")
    except Exception:
        df[time_col] = df[time_col].astype(str)

    cO  = pick_col(df, "Open")
    cH  = pick_col(df, "High")
    cL  = pick_col(df, "Low")
    cC  = pick_col(df, "Close", "Adj Close")
    cV  = pick_col(df, "Volume")
    missing = [n for n, v in {"Open": cO, "High": cH, "Low": cL, "Close": cC, "Volume": cV}.items() if v is None]
    if missing:
        return jerror(f"History missing expected columns: {missing}", 502)

    out = df[[time_col, cO, cH, cL, cC, cV]].rename(
        columns={time_col: "Date", cO: "Open", cH: "High", cL: "Low", cC: "Close", cV: "Volume"}
    )

    if len(out) > 10000:
        out = out.tail(10000)

    return jsonify({"ok": True, "data": out.to_dict(orient="records"),
                    "meta": {"ticker": ticker, "period": period, "interval": interval}})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
