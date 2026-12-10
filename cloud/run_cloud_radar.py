#!/usr/bin/env python3
"""
US Stock Sector Rotation Radar & HK$10,000 Paper Trading Cloud Engine
- Zero external dependencies (Python 3 standard library only)
- Fetches live Yahoo Finance OHLCV + FX (USDHKD=X)
- Fetches live financial news RSS (CNBC, Google News, Yahoo Finance)
- Marks HK$10,000 portfolio to market, enforces Stop-Loss / Take-Profit
- Auto-rebalances Long/Short swing positions when slots open
- Builds interactive GitHub Pages dashboard at docs/index.html
"""

import csv
import datetime
import json
import math
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SNAP_DIR = DATA_DIR / "snapshots"
DOCS_DIR = ROOT / "docs"
REPORTS_DIR = ROOT / "reports"

for d in (DATA_DIR, SNAP_DIR, DOCS_DIR, REPORTS_DIR):
    d.mkdir(parents=True, exist_ok=True)

HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
FEE_RATE = 0.001  # 0.10% simulated commission + slippage
MAX_POSITIONS = 4
ALLOC_PER_POS_HKD = 2000.0

MACRO_TICKERS = ["SPY", "QQQ", "IWM", "^TNX", "DX-Y.NYB", "^VIX", "USDHKD=X"]

SECTOR_ETFS = [
    ("XLK", "Technology (科技)"),
    ("SMH", "Semiconductors (半導體)"),
    ("IGV", "Software (軟體)"),
    ("XLF", "Financials (金融)"),
    ("XLV", "Healthcare (醫療保健)"),
    ("XLE", "Energy (能源)"),
    ("XLI", "Industrials (工業)"),
    ("XLY", "Consumer Disc. (非必需消費)"),
    ("XLP", "Consumer Staples (必需消費)"),
    ("XLU", "Utilities (公用事業)"),
    ("XLB", "Materials (原物料)"),
    ("XLRE", "Real Estate (房地產)"),
    ("XLC", "Comm. Services (通訊服務)"),
    ("IBB", "Biotech (生技)"),
]

DEFAULT_CANDIDATES = [
    "MU", "SNPS", "NVDA", "AVGO", "MSFT", "ADBE", "CRM", "OKTA", "FTNT", "TSLA",
    "COIN", "HOOD", "JPM", "GS", "LLY", "UNH", "JNJ", "XOM", "CVX", "CAT",
    "GE", "COST", "WMT", "META", "AMZN", "GOOGL", "AAPL", "ORCL", "PLTR", "SMCI",
    "IBB", "SMH", "XLC", "XLU", "XLP", "XLE", "IGV"
]

RSS_FEEDS = [
    ("CNBC Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069"),
    ("CNBC Tech", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910"),
    ("Google News US Stocks", "https://news.google.com/rss/search?q=US+stock+market+Fed+semiconductor+OR+sector+rotation&hl=en-US&gl=US&ceid=US:en"),
    ("Yahoo Finance Top", "https://finance.yahoo.com/news/rssindex"),
]

BULL_WORDS = {
    "surge", "surges", "rally", "rallies", "jump", "jumps", "beat", "beats", "upgrade",
    "upgraded", "record", "breakout", "growth", "bullish", "outperform", "soar", "soars",
    "gain", "gains", "strong", "boost", "buyback", "rebound", "inflows", "resilient"
}
BEAR_WORDS = {
    "drop", "drops", "plunge", "plunges", "slump", "slumps", "fall", "falls", "downgrade",
    "downgraded", "bear", "bearish", "miss", "misses", "hawkish", "hike", "rates", "selloff",
    "sell-off", "warning", "lawsuit", "antitrust", "gatekeeper", "probe", "delay", "cut", "risk"
}


def http_get(url: str, timeout: int = 15) -> bytes:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def sma(vals, period):
    if len(vals) < period:
        return None
    return round(sum(vals[-period:]) / period, 4)


def rsi14(closes):
    if len(closes) < 16:
        return None
    gains, losses = 0.0, 0.0
    for i in range(len(closes) - 14, len(closes)):
        diff = closes[i] - closes[i - 1]
        if diff > 0:
            gains += diff
        else:
            losses += abs(diff)
    avg_g, avg_l = gains / 14.0, losses / 14.0
    if avg_l == 0:
        return 100.0
    rs = avg_g / avg_l
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def fetch_ticker(symbol: str):
    encoded = urllib.parse.quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?interval=1d&range=1y"
    try:
        raw = json.loads(http_get(url).decode("utf-8"))
        res = raw["chart"]["result"][0]
        meta = res["meta"]
        q = res["indicators"]["quote"][0]
        closes, highs, lows, vols = [], [], [], []
        for c, h, l, v in zip(q.get("close", []), q.get("high", []), q.get("low", []), q.get("volume", [])):
            if c is not None:
                closes.append(float(c))
                highs.append(float(h if h is not None else c))
                lows.append(float(l if l is not None else c))
                vols.append(float(v if v is not None else 0.0))
        if len(closes) < 5:
            return None

        price = float(meta.get("regularMarketPrice") or closes[-1])
        prev_close = float(meta.get("previousClose") or (closes[-2] if len(closes) >= 2 else price))
        chg_1d = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

        n = len(closes)
        ret_1w = round(((price - closes[-6]) / closes[-6]) * 100.0, 2) if n >= 6 else 0.0
        ret_1m = round(((price - closes[-22]) / closes[-22]) * 100.0, 2) if n >= 22 else 0.0
        ret_3m = round(((price - closes[-64]) / closes[-64]) * 100.0, 2) if n >= 64 else 0.0

        s20, s50, s200 = sma(closes, 20), sma(closes, 50), sma(closes, 200)
        r14 = rsi14(closes)

        h52 = max(highs)
        dist_52w = round(((price - h52) / h52) * 100.0, 2) if h52 > 0 else 0.0
        low20 = round(min(lows[-20:]), 2)
        high20 = round(max(highs[-20:]), 2)

        avg_vol20 = sum(vols[-21:-1]) / 20.0 if n >= 21 else 0.0
        cur_vol = float(meta.get("regularMarketVolume") or vols[-1])
        vol_ratio = round(cur_vol / avg_vol20, 2) if avg_vol20 > 0 else 1.0

        trend = "Neutral"
        if s20 is not None and s50 is not None:
            if price > s20 and s20 > s50:
                trend = "Bullish"
            elif price < s20 and price > s50:
                trend = "Pullback"
            elif price < s20 and s20 < s50:
                trend = "Bearish"
            elif price > s20 and price < s50:
                trend = "Rebound"

        return {
            "symbol": symbol,
            "name": meta.get("shortName") or meta.get("longName") or symbol,
            "currency": meta.get("currency", "USD"),
            "price": round(price, 4),
            "prev_close": round(prev_close, 4),
            "chg_1d_pct": chg_1d,
            "ret_1w_pct": ret_1w,
            "ret_1m_pct": ret_1m,
            "ret_3m_pct": ret_3m,
            "sma20": s20,
            "sma50": s50,
            "sma200": s200,
            "rsi14": r14,
            "vol_ratio": vol_ratio,
            "avg_vol_20d": round(avg_vol20, 0),
            "dist_52w_high": dist_52w,
            "support_20d": low20,
            "resistance_20d": high20,
            "trend": trend,
            "rs_1m_vs_spy": 0.0,
            "rs_3m_vs_spy": 0.0,
            "quant_score": 0.0,
        }
    except Exception as exc:
        print(f"[WARN] Failed to fetch {symbol}: {exc}")
        return None


def fetch_news():
    headlines = []
    seen = set()
    for source, url in RSS_FEEDS:
        try:
            xml_bytes = http_get(url, timeout=12)
            root = ET.fromstring(xml_bytes)
            for item in root.findall(".//item")[:12]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if not title or title in seen:
                    continue
                seen.add(title)
                words = set(re.findall(r"[a-zA-Z\-]+", title.lower()))
                score = len(words & BULL_WORDS) - len(words & BEAR_WORDS)
                headlines.append({
                    "source": source,
                    "title": title,
                    "link": link,
                    "pub_date": pub,
                    "sentiment": score,
                })
        except Exception as exc:
            print(f"[WARN] RSS failed ({source}): {exc}")
    return headlines[:30]


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def append_csv(path: Path, row: dict):
    exists = path.exists() and path.stat().st_size > 0
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        if not exists:
            writer.writeheader()
        writer.writerow(row)


def read_csv(path: Path):
    if not path.exists():
        return []
    with path.open("r", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def recalc_portfolio(pf, tickers, usdhkd, now_iso):
    long_mkt = 0.0
    short_collat = 0.0
    short_notional = 0.0
    unrealized = 0.0
    alerts = []

    for pos in pf["positions"]:
        sym = pos["symbol"]
        if sym not in tickers:
            continue
        cur = float(tickers[sym]["price"])
        pos["current_price"] = round(cur, 4)
        entry = float(pos["entry_price"])
        shares = float(pos["shares"])
        cost = shares * entry

        if pos["side"] == "LONG":
            mkt = shares * cur
            pnl = mkt - cost
            pnl_pct = (pnl / cost * 100.0) if cost > 0 else 0.0
            long_mkt += mkt
            unrealized += pnl
            pos["market_value_usd"] = round(mkt, 2)
            pos["unrealized_pnl_usd"] = round(pnl, 2)
            pos["unrealized_pnl_hkd"] = round(pnl * usdhkd, 2)
            pos["unrealized_pnl_pct"] = round(pnl_pct, 2)
            if pos["stop_loss"] > 0 and cur <= pos["stop_loss"]:
                alerts.append(("SL", pos))
            elif pos["take_profit"] > 0 and cur >= pos["take_profit"]:
                alerts.append(("TP", pos))
        else:
            pnl = (entry - cur) * shares
            pnl_pct = (pnl / cost * 100.0) if cost > 0 else 0.0
            eq_val = cost + pnl
            short_collat += eq_val
            short_notional += shares * cur
            unrealized += pnl
            pos["market_value_usd"] = round(eq_val, 2)
            pos["unrealized_pnl_usd"] = round(pnl, 2)
            pos["unrealized_pnl_hkd"] = round(pnl * usdhkd, 2)
            pos["unrealized_pnl_pct"] = round(pnl_pct, 2)
            if pos["stop_loss"] > 0 and cur >= pos["stop_loss"]:
                alerts.append(("SL", pos))
            elif pos["take_profit"] > 0 and cur <= pos["take_profit"]:
                alerts.append(("TP", pos))

    total_usd = float(pf["cash_usd"]) + long_mkt + short_collat
    total_hkd = total_usd * usdhkd
    init_hkd = float(pf["initial_capital_hkd"])
    init_usd = float(pf["initial_capital_usd"])

    pf["last_updated"] = now_iso
    pf["current_usdhkd"] = round(usdhkd, 4)
    pf["cash_hkd"] = round(float(pf["cash_usd"]) * usdhkd, 2)
    pf["long_exposure_usd"] = round(long_mkt, 2)
    pf["short_exposure_usd"] = round(short_notional, 2)
    pf["unrealized_pnl_usd"] = round(unrealized, 2)
    pf["unrealized_pnl_hkd"] = round(unrealized * usdhkd, 2)
    pf["total_equity_usd"] = round(total_usd, 2)
    pf["total_equity_hkd"] = round(total_hkd, 2)
    pf["total_return_hkd_pct"] = round((total_hkd - init_hkd) / init_hkd * 100.0, 2)
    pf["total_return_usd_pct"] = round((total_usd - init_usd) / init_usd * 100.0, 2)
    pf["alerts"] = [f"{kind}: {p['side']} {p['symbol']} @ {p['current_price']}" for kind, p in alerts]
    return alerts


def close_position(pf, pos, reason, usdhkd, now_iso, today_str):
    cur = float(pos["current_price"])
    entry = float(pos["entry_price"])
    shares = float(pos["shares"])
    cost = shares * entry
    exit_notional = shares * cur
    fee = round(exit_notional * FEE_RATE, 4)
    gross = (cur - entry) * shares if pos["side"] == "LONG" else (entry - cur) * shares
    net_usd = gross - fee
    net_hkd = round(net_usd * usdhkd, 2)

    pf["cash_usd"] = round(float(pf["cash_usd"]) + cost + net_usd, 4)
    pf["realized_pnl_usd"] = round(float(pf["realized_pnl_usd"]) + net_usd, 2)
    pf["realized_pnl_hkd"] = round(float(pf["realized_pnl_hkd"]) + net_hkd, 2)
    pf["total_fees_usd"] = round(float(pf["total_fees_usd"]) + fee, 4)
    pf["closed_trades"] = int(pf["closed_trades"]) + 1
    if net_usd > 0:
        pf["winning_trades"] = int(pf["winning_trades"]) + 1

    pf["positions"] = [p for p in pf["positions"] if p["symbol"] != pos["symbol"]]
    append_csv(DATA_DIR / "trades.csv", {
        "timestamp": now_iso,
        "date": today_str,
        "action": f"CLOSE_{pos['side']}",
        "symbol": pos["symbol"],
        "shares": round(shares, 6),
        "price_usd": round(cur, 4),
        "notional_usd": round(exit_notional, 2),
        "notional_hkd": round(exit_notional * usdhkd, 2),
        "fee_usd": fee,
        "realized_hkd": net_hkd,
        "note": reason,
    })
    print(f"[TRADE] AUTO CLOSE_{pos['side']} {pos['symbol']} @ ${cur} | Realized HK${net_hkd} ({reason})")


def open_position(pf, sym, side, alloc_hkd, ticker, usdhkd, now_iso, today_str, thesis, catalyst, invalidation):
    cur = float(ticker["price"])
    alloc_usd = round(alloc_hkd / usdhkd, 2)
    fee = round(alloc_usd * FEE_RATE, 4)
    if alloc_usd + fee > float(pf["cash_usd"]):
        return False

    shares = round(alloc_usd / cur, 6)
    sl = round(cur * 0.93, 2) if side == "LONG" else round(cur * 1.08, 2)
    tp = round(cur * 1.12, 2) if side == "LONG" else round(cur * 0.88, 2)

    pf["cash_usd"] = round(float(pf["cash_usd"]) - (alloc_usd + fee), 4)
    pf["total_fees_usd"] = round(float(pf["total_fees_usd"]) + fee, 4)
    pf["positions"].append({
        "id": f"{today_str}-{sym}-{side}",
        "symbol": sym,
        "side": side,
        "opened_at": now_iso,
        "entry_price": round(cur, 4),
        "current_price": round(cur, 4),
        "shares": shares,
        "notional_usd": alloc_usd,
        "notional_hkd": round(alloc_hkd, 2),
        "market_value_usd": alloc_usd,
        "unrealized_pnl_usd": 0.0,
        "unrealized_pnl_hkd": 0.0,
        "unrealized_pnl_pct": 0.0,
        "stop_loss": sl,
        "take_profit": tp,
        "thesis": thesis,
        "catalyst": catalyst,
        "invalidation": invalidation,
    })
    append_csv(DATA_DIR / "trades.csv", {
        "timestamp": now_iso,
        "date": today_str,
        "action": f"OPEN_{side}",
        "symbol": sym,
        "shares": shares,
        "price_usd": round(cur, 4),
        "notional_usd": alloc_usd,
        "notional_hkd": round(alloc_hkd, 2),
        "fee_usd": fee,
        "realized_hkd": 0.0,
        "note": thesis,
    })
    print(f"[TRADE] AUTO OPEN_{side} {sym} @ ${cur} (HK${alloc_hkd})")
    return True


def build_html_dashboard(snapshot, portfolio, news_analysis, trades, equity):
    today_str = snapshot["date"]
    template_path = ROOT / "scripts" / "build_dashboard.ps1"
    # Render clean self-contained HTML directly from Python
    html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>美股波段題材雷達 &amp; HK$10,000 雲端實時模擬盤 ({today_str})</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
  <style>
    :root {{ --bg:#0b1020; --card:#131a2e; --card2:#19233d; --border:#263459; --text:#e6edf7; --muted:#93a4c3; --green:#22c55e; --red:#ef4444; --amber:#f59e0b; --blue:#38bdf8; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft JhengHei",sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }}
    .container {{ max-width:1380px; margin:0 auto; padding:24px 20px 60px; }}
    header {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
    h1 {{ margin:0; font-size:24px; }}
    .subtitle {{ color:var(--muted); font-size:13px; margin-top:4px; }}
    .badge {{ display:inline-block; padding:3px 10px; border-radius:999px; font-size:12px; font-weight:600; }}
    .badge-long {{ background:rgba(34,197,94,.16); color:var(--green); border:1px solid rgba(34,197,94,.35); }}
    .badge-short {{ background:rgba(239,68,68,.16); color:var(--red); border:1px solid rgba(239,68,68,.35); }}
    .badge-neutral {{ background:rgba(56,189,248,.14); color:var(--blue); border:1px solid rgba(56,189,248,.35); }}
    .grid-kpi {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:14px; margin-bottom:24px; }}
    .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px 18px; }}
    .kpi-label {{ color:var(--muted); font-size:12px; }}
    .kpi-val {{ font-size:24px; font-weight:700; margin-top:6px; }}
    .kpi-sub {{ font-size:12px; color:var(--muted); margin-top:4px; }}
    .pos {{ color:var(--green); }} .neg {{ color:var(--red); }}
    .section-title {{ font-size:18px; font-weight:700; margin:28px 0 12px; display:flex; align-items:center; justify-content:space-between; gap:10px; }}
    .grid-2 {{ display:grid; grid-template-columns:1.15fr 1fr; gap:18px; }}
    @media (max-width:980px) {{ .grid-2 {{ grid-template-columns:1fr; }} }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th,td {{ padding:10px; text-align:left; border-bottom:1px solid var(--border); }}
    th {{ color:var(--muted); font-size:12px; cursor:pointer; }}
    .num {{ text-align:right; font-variant-numeric:tabular-nums; }}
    .macro-pills {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(145px,1fr)); gap:10px; margin-bottom:14px; }}
    .pill {{ background:var(--card2); border:1px solid var(--border); border-radius:10px; padding:10px 12px; }}
    .pill-sym {{ font-size:12px; color:var(--muted); }}
    .pill-px {{ font-size:17px; font-weight:700; margin-top:2px; }}
    .tabs {{ display:flex; gap:8px; }}
    .tab-btn {{ background:var(--card2); color:var(--muted); border:1px solid var(--border); padding:6px 14px; border-radius:8px; cursor:pointer; font-size:13px; font-weight:600; }}
    .tab-btn.active {{ background:var(--blue); color:#071222; border-color:var(--blue); }}
    .opp-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(350px,1fr)); gap:16px; }}
    .opp-card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; display:flex; flex-direction:column; gap:10px; }}
    .opp-head {{ display:flex; justify-content:space-between; align-items:flex-start; }}
    .opp-sym {{ font-size:20px; font-weight:800; }}
    .opp-meta {{ display:grid; grid-template-columns:repeat(3,1fr); gap:8px; background:var(--card2); border-radius:8px; padding:10px; font-size:12px; }}
    .opp-meta div span {{ display:block; color:var(--muted); font-size:11px; }}
    .opp-risk {{ font-size:12px; color:#fbbf24; background:rgba(245,158,11,.08); border-left:3px solid var(--amber); padding:8px 10px; border-radius:4px; }}
    .news-list {{ list-style:none; padding:0; margin:0; max-height:300px; overflow-y:auto; }}
    .news-list li {{ padding:8px 0; border-bottom:1px solid var(--border); font-size:13px; display:flex; justify-content:space-between; gap:10px; }}
    a {{ color:var(--blue); text-decoration:none; }} a:hover {{ text-decoration:underline; }}
    .chart-box {{ position:relative; height:320px; }} .chart-box-sm {{ position:relative; height:240px; }}
    .disclaimer {{ margin-top:32px; font-size:12px; color:var(--muted); border-top:1px solid var(--border); padding-top:14px; }}
  </style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>美股波段題材雷達 &amp; HK$10,000 雲端實時模擬盤</h1>
      <div class="subtitle" id="headerMeta"></div>
    </div>
    <div>
      <span class="badge badge-neutral" id="regimeBadge"></span>
      <span class="badge badge-long" id="fxBadge"></span>
    </div>
  </header>

  <div class="grid-kpi" id="kpiGrid"></div>

  <div class="grid-2">
    <div class="card">
      <div class="section-title" style="margin-top:0">總經與 Fed 儀表板</div>
      <div class="macro-pills" id="macroPills"></div>
      <div id="macroSummary" style="font-size:13px; color:#d4deef;"></div>
    </div>
    <div class="card">
      <div class="section-title" style="margin-top:0">HK$10,000 模擬帳戶淨值走勢 (HKD)</div>
      <div class="chart-box-sm"><canvas id="equityChart"></canvas></div>
    </div>
  </div>

  <div class="section-title"><span>目前模擬持倉明細（自動停損 / 停利監控）</span><span class="subtitle" id="posSummary"></span></div>
  <div class="card" style="overflow-x:auto;">
    <table>
      <thead><tr><th>標的</th><th>方向</th><th class="num">股數</th><th class="num">進場價</th><th class="num">現價</th><th class="num">未實現損益 (HKD)</th><th class="num">報酬率</th><th class="num">停損 / 停利</th><th>論點與失效條件</th></tr></thead>
      <tbody id="positionsBody"></tbody>
    </table>
  </div>

  <div class="section-title"><span>14 檔板塊 &amp; 主題 ETF 輪動強弱（相對 SPY）</span><span class="subtitle">點擊表頭排序</span></div>
  <div class="grid-2">
    <div class="card"><div class="chart-box"><canvas id="sectorChart"></canvas></div></div>
    <div class="card" style="overflow-x:auto; max-height:360px; overflow-y:auto;">
      <table id="sectorTable">
        <thead><tr><th data-key="symbol">ETF</th><th data-key="sector_label">板塊</th><th class="num" data-key="price">現價</th><th class="num" data-key="ret_1w_pct">1W%</th><th class="num" data-key="ret_1m_pct">1M%</th><th class="num" data-key="rs_1m_vs_spy">1M RS</th><th class="num" data-key="rsi14">RSI14</th><th data-key="trend">趨勢</th></tr></thead>
        <tbody id="sectorBody"></tbody>
      </table>
    </div>
  </div>

  <div class="section-title">
    <span>精選多空波段機會</span>
    <div class="tabs">
      <button class="tab-btn active" onclick="filterOpps('ALL',this)">全部</button>
      <button class="tab-btn" onclick="filterOpps('LONG',this)">做多</button>
      <button class="tab-btn" onclick="filterOpps('SHORT',this)">做空 / 避險</button>
    </div>
  </div>
  <div class="opp-grid" id="oppGrid"></div>

  <div class="section-title"><span>最新雲端抓取美股新聞流 (RSS 情緒掃描)</span></div>
  <div class="card"><ul class="news-list" id="newsFeed"></ul></div>

  <div class="section-title"><span>歷史交易紀錄 (trades.csv)</span></div>
  <div class="card" style="overflow-x:auto;">
    <table>
      <thead><tr><th>時間</th><th>動作</th><th>標的</th><th class="num">股數</th><th class="num">成交價</th><th class="num">金額 (HKD)</th><th class="num">費用 (USD)</th><th class="num">已實現 (HKD)</th><th>備註</th></tr></thead>
      <tbody id="tradesBody"></tbody>
    </table>
  </div>

  <div class="disclaimer">※ 本儀表板由 GitHub Actions 免費雲端定時自動更新，行情取自 Yahoo Finance 真實報價，含 0.10% 模擬手續費與滑價，僅供量化與策略驗證研究，不構成投資建議。</div>
</div>
<script>
  const SNAPSHOT = {json.dumps(snapshot, ensure_ascii=False)};
  const PORTFOLIO = {json.dumps(portfolio, ensure_ascii=False)};
  const NEWS = {json.dumps(news_analysis, ensure_ascii=False)};
  const TRADES = {json.dumps(trades, ensure_ascii=False)};
  const EQUITY = {json.dumps(equity, ensure_ascii=False)};

  const fmtPct = v => (Number(v||0)>0?'+':'')+Number(v||0).toFixed(2)+'%';
  const clsPct = v => Number(v||0)>=0?'pos':'neg';
  const fmtHkd = v => 'HK$'+Number(v||0).toLocaleString('en-US',{{minimumFractionDigits:2,maximumFractionDigits:2}});
  const fmtUsd = v => 'US$'+Number(v||0).toLocaleString('en-US',{{minimumFractionDigits:2,maximumFractionDigits:2}});

  document.getElementById('headerMeta').textContent = `雲端更新：`+SNAPSHOT.timestamp+` ｜ SPY: `+fmtUsd(SNAPSHOT.macro.SPY.price)+` (`+fmtPct(SNAPSHOT.macro.SPY.chg_1d_pct)+`)`;
  document.getElementById('regimeBadge').textContent = NEWS.market_regime || '自動監控中';
  document.getElementById('fxBadge').textContent = `USD/HKD `+Number(SNAPSHOT.usdhkd).toFixed(4);

  const totalPnlHkd = PORTFOLIO.total_equity_hkd - PORTFOLIO.initial_capital_hkd;
  const longPct = PORTFOLIO.total_equity_usd>0?(PORTFOLIO.long_exposure_usd/PORTFOLIO.total_equity_usd*100).toFixed(1):'0.0';
  const shortPct = PORTFOLIO.total_equity_usd>0?(PORTFOLIO.short_exposure_usd/PORTFOLIO.total_equity_usd*100).toFixed(1):'0.0';
  const winRate = PORTFOLIO.closed_trades>0?((PORTFOLIO.winning_trades/PORTFOLIO.closed_trades)*100).toFixed(1)+'%':'尚無平倉';

  document.getElementById('kpiGrid').innerHTML = [
    {{label:'總資產淨值 (HKD)',val:fmtHkd(PORTFOLIO.total_equity_hkd),sub:fmtUsd(PORTFOLIO.total_equity_usd)+' ｜ 本金 HK$10,000',cls:''}},
    {{label:'累計報酬 (HKD)',val:fmtPct(PORTFOLIO.total_return_hkd_pct),sub:'總損益 '+fmtHkd(totalPnlHkd),cls:clsPct(PORTFOLIO.total_return_hkd_pct)}},
    {{label:'可用現金 (HKD)',val:fmtHkd(PORTFOLIO.cash_hkd),sub:fmtUsd(PORTFOLIO.cash_usd)+' ｜ 累計費用 '+fmtUsd(PORTFOLIO.total_fees_usd),cls:''}},
    {{label:'多空部位曝險',val:`多 `+longPct+`% / 空 `+shortPct+`%`,sub:`持倉數：`+(PORTFOLIO.positions||[]).length+` 檔`,cls:''}},
    {{label:'未實現 / 已實現損益',val:fmtHkd(PORTFOLIO.unrealized_pnl_hkd),sub:`已實現：`+fmtHkd(PORTFOLIO.realized_pnl_hkd)+` ｜ 勝率：`+winRate,cls:clsPct(PORTFOLIO.unrealized_pnl_hkd)}}
  ].map(k=>`<div class="card"><div class="kpi-label">`+k.label+`</div><div class="kpi-val `+k.cls+`">`+k.val+`</div><div class="kpi-sub">`+k.sub+`</div></div>`).join('');

  document.getElementById('macroPills').innerHTML = [
    {{l:'S&P 500 (SPY)',o:SNAPSHOT.macro.SPY,p:'$'}},{{l:'Nasdaq 100 (QQQ)',o:SNAPSHOT.macro.QQQ,p:'$'}},
    {{l:'Russell 2000 (IWM)',o:SNAPSHOT.macro.IWM,p:'$'}},{{l:'10Y 美債殖利率',o:SNAPSHOT.macro.TNX,s:'%'}},
    {{l:'美元指數 (DXY)',o:SNAPSHOT.macro.DXY}},{{l:'恐慌指數 (VIX)',o:SNAPSHOT.macro.VIX}}
  ].filter(m=>m.o).map(m=>`<div class="pill"><div class="pill-sym">`+m.l+`</div><div class="pill-px">`+(m.p||'')+Number(m.o.price).toFixed(2)+(m.s||'')+`</div><div class="`+clsPct(m.o.chg_1d_pct)+`" style="font-size:12px;">1D `+fmtPct(m.o.chg_1d_pct)+` ｜ 1M `+fmtPct(m.o.ret_1m_pct)+`</div></div>`).join('');

  if (NEWS.macro_bullets) document.getElementById('macroSummary').innerHTML = '<ul style="padding-left:18px;margin:6px 0 0;">'+NEWS.macro_bullets.map(b=>'<li style="margin-bottom:6px;">'+b+'</li>').join('')+'</ul>';

  new Chart(document.getElementById('equityChart'), {{
    type:'line',
    data:{{labels:EQUITY.map(e=>(e.timestamp||e.date).slice(5,16).replace('T',' ')),datasets:[{{label:'淨值 (HKD)',data:EQUITY.map(e=>Number(e.equity_hkd)),borderColor:'#38bdf8',backgroundColor:'rgba(56,189,248,0.14)',fill:true,tension:0.25}}]}},
    options:{{responsive:true,maintainAspectRatio:false,plugins:{{legend:{{display:false}}}},scales:{{x:{{ticks:{{color:'#93a4c3'}},grid:{{color:'#1e293b'}}}},y:{{ticks:{{color:'#93a4c3'}},grid:{{color:'#1e293b'}}}}}}}}
  }});

  const pos = PORTFOLIO.positions||[];
  document.getElementById('posSummary').textContent = `共 `+pos.length+` 筆持倉`;
  document.getElementById('positionsBody').innerHTML = pos.length ? pos.map(p=>`<tr><td><strong>`+p.symbol+`</strong></td><td><span class="badge `+(p.side==='LONG'?'badge-long':'badge-short')+`">`+p.side+`</span></td><td class="num">`+Number(p.shares).toFixed(4)+`</td><td class="num">`+fmtUsd(p.entry_price)+`</td><td class="num">`+fmtUsd(p.current_price)+`</td><td class="num `+clsPct(p.unrealized_pnl_hkd)+`">`+fmtHkd(p.unrealized_pnl_hkd)+`</td><td class="num `+clsPct(p.unrealized_pnl_pct)+`">`+fmtPct(p.unrealized_pnl_pct)+`</td><td class="num">SL $`+p.stop_loss+`<br/>TP $`+p.take_profit+`</td><td><div style="font-size:12px;">`+(p.thesis||'')+`</div><div style="font-size:11px;color:#f59e0b;">失效：`+(p.invalidation||'')+`</div></td></tr>`).join('') : '<tr><td colspan="9" style="text-align:center;color:#93a4c3;">目前空倉</td></tr>';

  let sectors = [...(SNAPSHOT.sectors||[])];
  new Chart(document.getElementById('sectorChart'), {{
    type:'bar',
    data:{{labels:sectors.map(s=>s.symbol),datasets:[{{label:'1M 相對 SPY 強弱 (RS%)',data:sectors.map(s=>s.rs_1m_vs_spy),backgroundColor:sectors.map(s=>s.rs_1m_vs_spy>=0?'rgba(34,197,94,0.75)':'rgba(239,68,68,0.75)'),borderRadius:4}}]}},
    options:{{indexAxis:'y',responsive:true,maintainAspectRatio:false,plugins:{{legend:{{labels:{{color:'#e6edf7'}}}}}},scales:{{x:{{ticks:{{color:'#93a4c3'}},grid:{{color:'#1e293b'}}}},y:{{ticks:{{color:'#e6edf7',font:{{weight:'bold'}}}},grid:{{display:false}}}}}}}}
  }});
  let sk='rs_1m_vs_spy', sa=false;
  function renderSectors(){{
    sectors.sort((a,b)=>typeof a[sk]==='number'?(sa?a[sk]-b[sk]:b[sk]-a[sk]):(sa?String(a[sk]).localeCompare(String(b[sk])):String(b[sk]).localeCompare(String(a[sk]))));
    document.getElementById('sectorBody').innerHTML = sectors.map(s=>`<tr><td><strong>`+s.symbol+`</strong></td><td>`+s.sector_label+`</td><td class="num">$`+Number(s.price).toFixed(2)+`</td><td class="num `+clsPct(s.ret_1w_pct)+`">`+fmtPct(s.ret_1w_pct)+`</td><td class="num `+clsPct(s.ret_1m_pct)+`">`+fmtPct(s.ret_1m_pct)+`</td><td class="num `+clsPct(s.rs_1m_vs_spy)+`"><strong>`+fmtPct(s.rs_1m_vs_spy)+`</strong></td><td class="num">`+(s.rsi14??'-')+`</td><td><span class="badge `+(s.trend==='Bullish'?'badge-long':s.trend==='Bearish'?'badge-short':'badge-neutral')+`">`+s.trend+`</span></td></tr>`).join('');
  }}
  document.querySelectorAll('#sectorTable th[data-key]').forEach(th=>th.addEventListener('click',()=>{{const k=th.getAttribute('data-key');if(sk===k)sa=!sa;else{{sk=k;sa=false;}}renderSectors();}}));
  renderSectors();

  const opps = NEWS.opportunities||[];
  window.filterOpps = function(f, btn){{
    document.querySelectorAll('.tab-btn').forEach(b=>b.classList.remove('active')); if(btn) btn.classList.add('active');
    const list = f==='ALL'?opps:opps.filter(o=>o.side===f);
    document.getElementById('oppGrid').innerHTML = list.map(o=>{{
      const m = SNAPSHOT.all_tickers[o.symbol]||{{}};
      return `<div class="opp-card"><div class="opp-head"><div><div class="opp-sym">`+o.symbol+` <span style="font-size:13px;color:#93a4c3;">`+(o.name||m.name||'')+`</span></div><div style="font-size:12px;color:#93a4c3;">`+(o.theme||'')+`</div></div><span class="badge `+(o.side==='LONG'?'badge-long':'badge-short')+`">`+o.side+`</span></div><div class="opp-meta"><div><span>現價 / 1D</span><strong>$`+Number(m.price||0).toFixed(2)+` (<span class="`+clsPct(m.chg_1d_pct)+`">`+fmtPct(m.chg_1d_pct)+`</span>)</strong></div><div><span>1M RS</span><strong class="`+clsPct(m.rs_1m_vs_spy)+`">`+fmtPct(m.rs_1m_vs_spy)+`</strong></div><div><span>趨勢 / RSI14</span><strong>`+(m.trend||'-')+` / `+(m.rsi14??'-')+`</strong></div><div><span>20D 支撐 / 壓力</span><strong>$`+(m.support_20d??'-')+` / $`+(m.resistance_20d??'-')+`</strong></div><div><span>停損 / 停利</span><strong>$`+o.stop_loss+` / $`+o.take_profit+`</strong></div><div><span>倉位</span><strong>`+(o.allocated_hkd?fmtHkd(o.allocated_hkd):'觀察')+`</strong></div></div><p style="font-size:13px;margin:0;"><strong>催化：</strong>`+o.catalyst+`</p><p style="font-size:13px;margin:0;"><strong>論點：</strong>`+o.thesis+`</p><div class="opp-risk"><strong>風險：</strong>`+o.invalidation+`</div></div>`;
    }}).join('');
  }};
  window.filterOpps('ALL', document.querySelector('.tab-btn'));

  const feed = NEWS.live_headlines||[];
  document.getElementById('newsFeed').innerHTML = feed.length ? feed.map(n=>`<li><a href="`+n.link+`" target="_blank" rel="noopener">`+n.title+`</a><span class="badge `+(n.sentiment>0?'badge-long':n.sentiment<0?'badge-short':'badge-neutral')+`">`+n.source+` (`+(n.sentiment>0?'偏多':n.sentiment<0?'偏空':'中性')+`)</span></li>`).join('') : '<li style="color:#93a4c3;">等待下一次雲端新聞抓取...</li>';

  document.getElementById('tradesBody').innerHTML = TRADES.length ? [...TRADES].reverse().map(t=>`<tr><td>`+(t.timestamp||t.date).slice(0,16).replace('T',' ')+`</td><td><span class="badge `+(String(t.action).includes('LONG')?'badge-long':'badge-short')+`">`+t.action+`</span></td><td><strong>`+t.symbol+`</strong></td><td class="num">`+Number(t.shares).toFixed(4)+`</td><td class="num">$`+Number(t.price_usd).toFixed(2)+`</td><td class="num">`+fmtHkd(t.notional_hkd)+`</td><td class="num">$`+Number(t.fee_usd).toFixed(2)+`</td><td class="num `+clsPct(t.realized_hkd)+`">`+fmtHkd(t.realized_hkd)+`</td><td style="font-size:12px;">`+(t.note||'')+`</td></tr>`).join('') : '<tr><td colspan="9" style="text-align:center;color:#93a4c3;">尚無交易</td></tr>';
</script>
</body>
</html>"""
    (DOCS_DIR / "index.html").write_text(html, encoding="utf-8")
    (REPORTS_DIR / "dashboard.html").write_text(html, encoding="utf-8")


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_hkt = now_utc + datetime.timedelta(hours=8)
    now_iso = now_hkt.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    today_str = now_hkt.strftime("%Y-%m-%d")

    portfolio_path = DATA_DIR / "portfolio.json"
    pf = load_json(portfolio_path, None)
    held = [p["symbol"] for p in (pf["positions"] if pf else [])]

    sector_syms = [s[0] for s in SECTOR_ETFS]
    all_syms = list(dict.fromkeys(MACRO_TICKERS + sector_syms + DEFAULT_CANDIDATES + held))

    print(f"[CLOUD] Fetching {len(all_syms)} live tickers from Yahoo Finance...")
    records = {}
    for sym in all_syms:
        d = fetch_ticker(sym)
        if d:
            records[sym] = d

    spy = records.get("SPY", {})
    spy_1m = float(spy.get("ret_1m_pct", 0.0))
    spy_3m = float(spy.get("ret_3m_pct", 0.0))
    for r in records.values():
        r["rs_1m_vs_spy"] = round(r["ret_1m_pct"] - spy_1m, 2)
        r["rs_3m_vs_spy"] = round(r["ret_3m_pct"] - spy_3m, 2)
        sc = r["rs_1m_vs_spy"] * 0.45 + r["rs_3m_vs_spy"] * 0.25 + r["ret_1w_pct"] * 0.30
        if r["trend"] == "Bullish":
            sc += 4.0
        elif r["trend"] == "Rebound":
            sc += 1.5
        elif r["trend"] == "Bearish":
            sc -= 4.0
        if r["sma200"] is not None:
            sc += 2.0 if r["price"] > r["sma200"] else -2.0
        r["quant_score"] = round(sc, 2)

    usdhkd = float(records.get("USDHKD=X", {}).get("price", 7.80))

    sectors = []
    for sym, label in SECTOR_ETFS:
        if sym in records:
            item = dict(records[sym])
            item["sector_label"] = label
            sectors.append(item)
    sectors.sort(key=lambda x: x["rs_1m_vs_spy"], reverse=True)

    candidates = [records[s] for s in dict.fromkeys(DEFAULT_CANDIDATES + held) if s in records]
    candidates.sort(key=lambda x: x["quant_score"], reverse=True)

    snapshot = {
        "timestamp": now_iso,
        "date": today_str,
        "usdhkd": usdhkd,
        "macro": {
            "SPY": records.get("SPY"),
            "QQQ": records.get("QQQ"),
            "IWM": records.get("IWM"),
            "TNX": records.get("^TNX"),
            "DXY": records.get("DX-Y.NYB"),
            "VIX": records.get("^VIX"),
        },
        "sectors": sectors,
        "candidates": candidates,
        "all_tickers": records,
    }
    save_json(DATA_DIR / "market_snapshot.json", snapshot)
    save_json(SNAP_DIR / f"{today_str}.json", snapshot)

    # Fetch live RSS news
    headlines = fetch_news()

    # Initialize portfolio if missing
    if pf is None:
        init_usd = round(10000.0 / usdhkd, 2)
        pf = {
            "created_at": now_iso, "last_updated": now_iso,
            "initial_capital_hkd": 10000.0, "initial_capital_usd": init_usd,
            "initial_usdhkd": round(usdhkd, 4), "current_usdhkd": round(usdhkd, 4),
            "cash_usd": init_usd, "cash_hkd": 10000.0,
            "long_exposure_usd": 0.0, "short_exposure_usd": 0.0,
            "realized_pnl_usd": 0.0, "realized_pnl_hkd": 0.0,
            "unrealized_pnl_usd": 0.0, "unrealized_pnl_hkd": 0.0,
            "total_fees_usd": 0.0, "total_equity_usd": init_usd, "total_equity_hkd": 10000.0,
            "total_return_hkd_pct": 0.0, "total_return_usd_pct": 0.0,
            "closed_trades": 0, "winning_trades": 0, "alerts": [], "positions": [],
        }

    # 1) Mark-to-market & auto-execute Stop-Loss / Take-Profit
    alerts = recalc_portfolio(pf, records, usdhkd, now_iso)
    for kind, pos in alerts:
        close_position(pf, pos, f"Auto {kind} triggered @ ${pos['current_price']}", usdhkd, now_iso, today_str)

    # 2) Auto-rebalance if slots open (< MAX_POSITIONS) and cash >= ALLOC_PER_POS_HKD
    held_syms = {p["symbol"] for p in pf["positions"]}
    if len(pf["positions"]) < MAX_POSITIONS and float(pf["cash_usd"]) * usdhkd >= ALLOC_PER_POS_HKD + 500:
        long_cnt = sum(1 for p in pf["positions"] if p["side"] == "LONG")
        short_cnt = sum(1 for p in pf["positions"] if p["side"] == "SHORT")

        # Keep balanced Long/Short exposure in Risk-Off markets
        if short_cnt == 0:
            for c in reversed(candidates):
                if c["symbol"] not in held_syms and c["trend"] == "Bearish" and c["quant_score"] <= -10:
                    if open_position(
                        pf, c["symbol"], "SHORT", ALLOC_PER_POS_HKD, c, usdhkd, now_iso, today_str,
                        f"雲端量化自動放空 (Score {c['quant_score']}, 1M RS {c['rs_1m_vs_spy']}%)",
                        "空頭排列且相對大盤顯著轉弱", f"站回停損價上方"
                    ):
                        held_syms.add(c["symbol"])
                        break
        if len(pf["positions"]) < MAX_POSITIONS:
            for c in candidates:
                if c["symbol"] not in held_syms and c["trend"] in ("Bullish", "Pullback") and c["quant_score"] >= 8:
                    if open_position(
                        pf, c["symbol"], "LONG", ALLOC_PER_POS_HKD, c, usdhkd, now_iso, today_str,
                        f"雲端量化自動做多 (Score {c['quant_score']}, 1M RS +{c['rs_1m_vs_spy']}%)",
                        "強勢板塊輪動領漲股", f"跌破停損價"
                    ):
                        held_syms.add(c["symbol"])
                        if len(pf["positions"]) >= MAX_POSITIONS:
                            break

    recalc_portfolio(pf, records, usdhkd, now_iso)
    save_json(portfolio_path, pf)

    append_csv(DATA_DIR / "equity_curve.csv", {
        "timestamp": now_iso,
        "date": today_str,
        "usdhkd": pf["current_usdhkd"],
        "equity_hkd": pf["total_equity_hkd"],
        "equity_usd": pf["total_equity_usd"],
        "cash_hkd": pf["cash_hkd"],
        "return_hkd_pct": pf["total_return_hkd_pct"],
        "spy_price": spy.get("price", 0.0),
        "open_positions": len(pf["positions"]),
    })

    # Update news_analysis.json with live RSS headlines while preserving curated thesis
    news_analysis = load_json(DATA_DIR / "news_analysis.json", {})
    news_analysis["date"] = today_str
    news_analysis["live_headlines"] = headlines
    vix = float(records.get("^VIX", {}).get("price", 20.0))
    spy_trend = spy.get("trend", "Neutral")
    news_analysis["market_regime"] = (
        f"Risk-Off 防禦輪動 (VIX {vix:.1f}, SPY {spy_trend})"
        if (vix >= 20 or spy_trend == "Bearish")
        else f"Risk-On 多頭輪動 (VIX {vix:.1f}, SPY {spy_trend})"
    )
    save_json(DATA_DIR / "news_analysis.json", news_analysis)

    trades = read_csv(DATA_DIR / "trades.csv")
    equity = read_csv(DATA_DIR / "equity_curve.csv")
    build_html_dashboard(snapshot, pf, news_analysis, trades, equity)
    print(f"[DONE] Equity: HK${pf['total_equity_hkd']} ({pf['total_return_hkd_pct']}%) | Open: {len(pf['positions'])} | Headlines: {len(headlines)}")


if __name__ == "__main__":
    main()
