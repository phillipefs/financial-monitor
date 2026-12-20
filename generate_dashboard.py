"""
generate_dashboard.py — Generates dashboard.html (Financial Monitor Research)
Usage: py generate_dashboard.py
Output: dashboard.html (open in browser)
"""
from __future__ import annotations

import json
import math
import os
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import urllib3
import pandas as pd
import yfinance as yf
from ta.momentum import RSIIndicator

# Disable SSL warnings for corporate proxies.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
os.environ.setdefault("CURL_CA_BUNDLE", "")

# Reuse the existing data collection logic.
from finance_stocks import assets, collect_rsi_data, _download_batch, rebuilt_adjusted_history, fix_price_history
from onchain import (
    classify_mvrv_btc,
    classify_mvrv_eth,
    coinmetrics_price_realized_mvrv,
    coinmetrics_weekly_price_series,
    fear_greed_index,
)

OUTPUT_FILE = Path(__file__).parent / "dashboard.html"
SAO_PAULO_TZ = "America/Sao_Paulo"

# Display order for coverage groups.
GROUP_ORDER = ["Indices", "Cripto", "EUA", "ETF", "Commodities", "Brasil", "Moeda"]
GROUP_TITLES = {
    "Indices": "Global Indices",
    "Cripto": "Crypto Assets",
    "EUA": "U.S. Market",
    "ETF": "ETFs",
    "Commodities": "Commodities",
    "Brasil": "Brazilian Market",
    "Moeda": "Currency",
}
SIGNAL_ORDER = ["UltraBuy", "Buy", "Neutral", "Sell"]


def sao_paulo_now() -> datetime:
    """Return the current timestamp in Brasilia/Sao Paulo time."""
    try:
        tz = ZoneInfo(SAO_PAULO_TZ)
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=-3), name="BRT")
    return datetime.now(tz)

RESEARCH_V2_CSS = """
/* ===== RESEARCH THEME OVERRIDES ===== */
:root{
  --rm-bg:#07090b;
  --rm-bg-soft:#0d1116;
  --rm-surface:#111820;
  --rm-surface-2:#151e28;
  --rm-surface-3:#1a2531;
  --rm-line:#263241;
  --rm-line-soft:rgba(145,163,182,.16);
  --rm-text:#eef3f7;
  --rm-muted:#9cabb9;
  --rm-dim:#647181;
  --rm-cyan:#43d7e8;
  --rm-green:#35d08f;
  --rm-yellow:#f1bc4b;
  --rm-red:#f06f68;
  --rm-blue:#6fa8ff;
  --rm-shadow:0 24px 70px rgba(0,0,0,.35);
  --radius:8px;
  --radius-sm:6px;
  --radius-xs:4px;
}

body.research-v2,
.research-v2 *{
  letter-spacing:0;
}

body.research-v2{
  background:
    linear-gradient(180deg,rgba(67,215,232,.06),transparent 260px),
    linear-gradient(90deg,rgba(255,255,255,.025) 1px,transparent 1px),
    linear-gradient(180deg,rgba(255,255,255,.02) 1px,transparent 1px),
    var(--rm-bg);
  background-size:auto,48px 48px,48px 48px,auto;
  color:var(--rm-text);
  font-family:"Segoe UI",Inter,system-ui,-apple-system,BlinkMacSystemFont,sans-serif;
}

.research-v2 .topbar{
  min-height:72px;
  padding:14px clamp(16px,3vw,34px);
  background:rgba(7,9,11,.88);
  border-bottom:1px solid var(--rm-line);
  box-shadow:0 18px 50px rgba(0,0,0,.28);
  backdrop-filter:blur(18px);
}

.research-v2 .topbar-brand{
  min-width:260px;
  gap:12px;
}

.research-v2 .brand-dot{
  width:34px;
  height:34px;
  border-radius:8px;
  background:
    linear-gradient(135deg,rgba(67,215,232,.95),rgba(53,208,143,.78)),
    var(--rm-cyan);
  box-shadow:0 0 0 1px rgba(255,255,255,.14) inset,0 12px 28px rgba(67,215,232,.18);
  animation:none;
  position:relative;
}

.research-v2 .brand-dot::after{
  content:"FM";
  position:absolute;
  inset:0;
  display:grid;
  place-items:center;
  color:#051013;
  font-size:.68rem;
  font-weight:900;
  font-family:var(--mono);
}

.research-v2 .brand-name{
  display:block;
  color:var(--rm-text);
  font-size:1rem;
  font-weight:800;
}

.research-v2 .search-wrap{
  flex:1 1 340px;
  max-width:520px;
}

.research-v2 .search-input{
  height:42px;
  border-radius:8px;
  border-color:var(--rm-line);
  background:rgba(17,24,32,.92);
  color:var(--rm-text);
  font-size:.9rem;
  box-shadow:0 0 0 1px rgba(255,255,255,.02) inset;
}

.research-v2 .search-input::placeholder{color:var(--rm-dim)}
.research-v2 .search-input:focus{
  border-color:rgba(67,215,232,.7);
  box-shadow:0 0 0 3px rgba(67,215,232,.12);
}

.research-v2 .search-icon{
  color:var(--rm-cyan);
  font-size:1rem;
}

.research-v2 .topbar-meta{
  gap:8px;
  padding:8px 12px;
  margin-left:auto;
  border:1px solid var(--rm-line);
  border-radius:8px;
  background:rgba(17,24,32,.7);
  color:var(--rm-muted);
}

.research-v2 .topbar-meta time{
  color:var(--rm-text);
  font-size:.82rem;
}

.research-v2 .executive-board{
  max-width:1440px;
  margin:0 auto;
  padding:34px clamp(16px,3vw,34px) 22px;
  display:grid;
  grid-template-columns:minmax(0,1fr) minmax(300px,360px);
  gap:22px;
  align-items:stretch;
}

.research-v2 .brief-copy{
  min-height:190px;
  padding:28px 30px;
  border:1px solid var(--rm-line);
  border-radius:8px;
  background:
    linear-gradient(135deg,rgba(67,215,232,.13),transparent 36%),
    linear-gradient(180deg,rgba(255,255,255,.045),rgba(255,255,255,.012)),
    var(--rm-surface);
  box-shadow:var(--rm-shadow);
}

.research-v2 .eyebrow{
  color:var(--rm-cyan);
  font-size:.78rem;
  font-weight:800;
  text-transform:uppercase;
  margin-bottom:16px;
}

.research-v2 .brief-copy h1{
  max-width:none;
  margin:0 0 16px;
  color:var(--rm-text);
  font-size:clamp(1.2rem,1.5vw,1.55rem);
  line-height:1.08;
  font-weight:850;
  white-space:nowrap;
}

.research-v2 .brief-copy p{
  max-width:760px;
  color:var(--rm-muted);
  font-size:1.02rem;
}

.research-v2 .market-read{
  height:100%;
  padding:20px 22px;
  border:1px solid var(--rm-line);
  border-radius:8px;
  background:rgba(17,24,32,.86);
  box-shadow:var(--rm-shadow);
}

.research-v2 .market-read h2{
  margin:0 0 18px;
  color:var(--rm-cyan);
  font-size:.78rem;
  font-weight:800;
  text-transform:uppercase;
}

.research-v2 .mix-row{
  display:grid;
  grid-template-columns:82px 38px 1fr;
  align-items:center;
  gap:10px;
  min-height:34px;
  color:var(--rm-muted);
  font-size:.82rem;
}

.research-v2 .mix-row strong{
  color:var(--rm-text);
  font-family:var(--mono);
  text-align:right;
}

.research-v2 .mix-bar{
  height:8px;
  overflow:hidden;
  border-radius:999px;
  background:rgba(255,255,255,.07);
}

.research-v2 .mix-bar span{
  display:block;
  width:var(--w);
  height:100%;
  border-radius:inherit;
  background:var(--c);
}

.research-v2 .kpi-strip{
  max-width:1440px;
  margin:0 auto;
  padding:0 clamp(16px,3vw,34px) 28px;
  gap:12px;
  background:transparent;
  overflow:visible;
}

.research-v2 .kpi-cell{
  min-width:150px;
  padding:18px;
  text-align:left;
  border:1px solid var(--rm-line);
  border-radius:8px;
  background:linear-gradient(180deg,rgba(255,255,255,.04),rgba(255,255,255,.015)),var(--rm-surface);
  transition:border-color .18s ease,transform .18s ease,background .18s ease;
}

.research-v2 .kpi-cell:hover{
  border-color:rgba(67,215,232,.44);
  background:var(--rm-surface-2);
  transform:translateY(-2px);
}

.research-v2 .kpi-num{
  font-size:1.9rem;
  font-weight:850;
}

.research-v2 .kpi-label{
  margin-top:8px;
  color:var(--rm-muted);
  font-size:.76rem;
  text-transform:none;
  font-weight:700;
}

.research-v2 .main{
  max-width:1440px;
  padding:0 clamp(16px,3vw,34px) 42px;
}

.research-v2 .section-title{
  margin:12px 0 16px;
  color:var(--rm-text);
  font-size:1.08rem;
  font-weight:850;
}

.research-v2 .section-title::before{
  width:22px;
  height:2px;
  background:var(--rm-cyan);
}

.research-v2 .oc-grid{
  grid-template-columns:repeat(auto-fit,minmax(300px,1fr));
  gap:16px;
  margin-bottom:34px;
}

.research-v2 .oc-card{
  padding:22px;
  border-color:var(--rm-line);
  border-radius:8px;
  background:
    linear-gradient(120deg,rgba(67,215,232,.09),transparent 44%),
    var(--rm-surface);
  box-shadow:0 20px 45px rgba(0,0,0,.24);
}

.research-v2 .oc-card:hover{
  border-color:rgba(67,215,232,.48);
  box-shadow:0 24px 70px rgba(0,0,0,.36);
}

.research-v2 .oc-card-head{margin-bottom:18px}
.research-v2 .oc-icon{
  width:42px;
  height:42px;
  display:grid;
  place-items:center;
  border:1px solid var(--rm-line);
  border-radius:8px;
  background:rgba(7,9,11,.36);
  font-size:1.28rem;
}

.research-v2 .oc-title{font-size:1.24rem}
.research-v2 .badge-zone,
.research-v2 .signal-badge,
.research-v2 .oc-risk-pill,
.research-v2 .ps-item{border-radius:999px}

.research-v2 .oc-body{gap:24px}
.research-v2 .oc-gauge{flex-basis:150px}
.research-v2 .gauge-svg{filter:drop-shadow(0 16px 24px rgba(0,0,0,.26))}
.research-v2 .oc-row{padding:7px 0;border-color:var(--rm-line-soft)}
.research-v2 .oc-k{color:var(--rm-muted);font-size:.74rem;text-transform:none}
.research-v2 .oc-v{color:var(--rm-text)}
.research-v2 .oc-highlight{color:var(--rm-yellow)}
.research-v2 .pos{color:var(--rm-green)}
.research-v2 .neg{color:var(--rm-red)}

.research-v2 .filter-strip{
  position:sticky;
  top:72px;
  z-index:40;
  display:flex;
  flex-direction:column;
  padding:12px;
  margin-bottom:14px;
  border:1px solid var(--rm-line);
  border-radius:8px;
  background:rgba(13,17,22,.92);
  backdrop-filter:blur(16px);
  align-items:stretch;
  gap:10px;
}

.research-v2 .filter-group{
  display:flex;
  align-items:center;
  gap:8px;
  flex-wrap:wrap;
  width:100%;
}

.research-v2 .filter-group + .filter-group{
  padding-top:10px;
  border-top:1px solid var(--rm-line-soft);
}

.research-v2 .filter-group label{
  flex:0 0 104px;
  color:var(--rm-muted);
  text-transform:none;
  font-size:.78rem;
  font-weight:800;
}

.research-v2 .fbtn{
  min-height:34px;
  border-radius:6px;
  border-color:var(--rm-line);
  background:rgba(255,255,255,.03);
  color:var(--rm-muted);
  font-size:.72rem;
  font-weight:800;
  text-transform:none;
}

.research-v2 .fbtn:hover{
  color:var(--rm-text);
  border-color:rgba(67,215,232,.4);
}

.research-v2 .fbtn.active{
  box-shadow:0 0 0 2px rgba(255,255,255,.06) inset,0 0 0 1px currentColor;
}

.research-v2 .fbtn .fc{
  color:inherit;
  opacity:.78;
}

.research-v2 .fbtn[data-filter="UltraBuy"],
.research-v2 .fbtn[data-filter="Buy"]{
  color:var(--rm-green);
  background:rgba(53,208,143,.11);
  border-color:rgba(53,208,143,.38);
}

.research-v2 .fbtn[data-filter="Neutral"]{
  color:var(--rm-blue);
  background:rgba(111,168,255,.1);
  border-color:rgba(111,168,255,.28);
}

.research-v2 .fbtn[data-filter="Sell"]{
  color:var(--rm-red);
  background:rgba(240,111,104,.12);
  border-color:rgba(240,111,104,.34);
}

.research-v2 .fbtn[data-filter="all"],
.research-v2 .fbtn[data-market]{
  color:var(--rm-cyan);
  background:rgba(67,215,232,.09);
  border-color:rgba(67,215,232,.3);
}

.research-v2 .sector-nav{
  gap:8px;
  margin-bottom:14px;
  padding:0;
  border:0;
}

.research-v2 .sector-tab{
  min-height:38px;
  padding:8px 12px;
  border:1px solid var(--rm-line);
  border-radius:6px;
  background:rgba(17,24,32,.72);
  color:var(--rm-muted);
}

.research-v2 .sector-tab:hover{
  color:var(--rm-text);
  background:var(--rm-surface-2);
}

.research-v2 .sector-tab.active{
  color:var(--rm-text);
  border-color:rgba(67,215,232,.52);
  background:rgba(67,215,232,.11);
}

.research-v2 .tab-count{
  border-radius:999px;
  border-color:var(--rm-line);
  background:rgba(7,9,11,.36);
  color:var(--rm-text);
}

.research-v2 .panel-summary{gap:8px;margin-bottom:12px}
.research-v2 .ps-item{
  border-color:var(--rm-line);
  background:rgba(17,24,32,.74);
}
.research-v2 .ps-green{color:var(--rm-green)}
.research-v2 .ps-blue{color:var(--rm-blue)}
.research-v2 .ps-red{color:var(--rm-red)}

.research-v2 .table-wrap{
  border-color:var(--rm-line);
  border-radius:8px;
  overflow:auto;
  background:var(--rm-surface);
  box-shadow:0 18px 44px rgba(0,0,0,.22);
}

.research-v2 .t-assets{
  min-width:960px;
  font-size:.84rem;
}

.research-v2 .t-assets thead{background:#0b0f14}
.research-v2 .t-assets th{
  position:sticky;
  top:0;
  z-index:2;
  padding:12px 14px;
  border-color:var(--rm-line);
  background:#0b0f14;
  color:var(--rm-muted);
  font-size:.72rem;
  text-transform:none;
}

.research-v2 .th-sort::after{content:"↕";color:var(--rm-dim)}
.research-v2 .th-sort.asc::after{content:"↑";color:var(--rm-cyan)}
.research-v2 .th-sort.desc::after{content:"↓";color:var(--rm-cyan)}
.research-v2 .t-assets td{padding:11px 14px;border-color:var(--rm-line-soft)}
.research-v2 .t-assets tbody tr:hover td{background:rgba(67,215,232,.055)}
.research-v2 .tk-badge{
  border-color:var(--rm-line);
  border-radius:5px;
  background:#080b0f;
  color:var(--rm-text);
}
.research-v2 .col-name{color:var(--rm-muted)}
.research-v2 .th-r,
.research-v2 .t-assets th:nth-child(11),
.research-v2 .t-assets th:nth-child(12),
.research-v2 .t-assets th:nth-child(13),
.research-v2 .col-price,
.research-v2 .col-rsi,
.research-v2 .col-dd,
.research-v2 .col-zone,
.research-v2 .col-cagr,
.research-v2 .col-sig{
  text-align:center;
}
.research-v2 .t-assets th:nth-child(3),
.research-v2 .t-assets th:nth-child(4),
.research-v2 .t-assets th:nth-child(5),
.research-v2 .t-assets th:nth-child(6),
.research-v2 .t-assets th:nth-child(9),
.research-v2 .t-assets th:nth-child(10),
.research-v2 .t-assets th:nth-child(11),
.research-v2 .t-assets th:nth-child(12),
.research-v2 .t-assets th:nth-child(13),
.research-v2 .col-price,
.research-v2 .col-rsi,
.research-v2 .col-dd,
.research-v2 .col-cagr,
.research-v2 .col-sig{
  width:12%;
}
.research-v2 .col-zone{white-space:nowrap}
.research-v2 .zone-pill{
  display:inline-block;
  min-width:52px;
  padding:3px 10px;
  border-radius:5px;
  border:1px solid color-mix(in srgb,var(--zc) 42%,transparent);
  background:color-mix(in srgb,var(--zc) 12%,transparent);
  color:var(--zc);
  font-family:var(--mono);
  font-size:.76rem;
  font-weight:800;
  text-align:center;
}
.research-v2 .zone-p75{--zc:var(--rm-blue)}
.research-v2 .zone-p90{--zc:var(--rm-yellow)}
.research-v2 .zone-p95{--zc:var(--rm-red)}
.research-v2 .zone-p95{
  background:color-mix(in srgb,var(--zc) 26%,transparent);
  border-color:var(--zc);
}
.research-v2 .zone-none{color:var(--rm-dim)}
.research-v2 .col-price{
  color:var(--rm-text);
  font-variant-numeric:tabular-nums;
}
.research-v2 .col-rsi .rsi-pill,
.research-v2 .col-dd .dd-pill,
.research-v2 .col-sig .signal-badge{
  margin-inline:auto;
}
.research-v2 .col-cagr{font-variant-numeric:tabular-nums;white-space:nowrap}
.research-v2 .cagr-value{font-weight:800}
.research-v2 .cagr-pos{color:var(--rm-green)}
.research-v2 .cagr-neg{color:var(--rm-red)}
.research-v2 .cagr-flat{color:var(--rm-muted)}

.research-v2 .rsi-pill{
  border-radius:5px;
  color:var(--rm-muted);
  background:#080b0f;
  border:1px solid var(--rm-line);
}

.research-v2 .rsi-pill[data-zone="deep"],
.research-v2 .rsi-pill[data-zone="value"]{
  color:var(--rm-green);
  background:rgba(53,208,143,.12);
  border-color:rgba(53,208,143,.34);
}

.research-v2 .rsi-pill[data-zone="watch"]{
  color:var(--rm-cyan);
  background:rgba(67,215,232,.1);
  border-color:rgba(67,215,232,.28);
}

.research-v2 .rsi-pill[data-zone="warm"]{
  color:var(--rm-yellow);
  background:rgba(241,188,75,.12);
  border-color:rgba(241,188,75,.3);
}

.research-v2 .rsi-pill[data-zone="hot"]{
  color:var(--rm-red);
  background:rgba(240,111,104,.12);
  border-color:rgba(240,111,104,.34);
}

.research-v2 .dd-pill{
  display:inline-block;
  min-width:58px;
  padding:3px 10px;
  border-radius:5px;
  border:1px solid var(--rm-line);
  background:#080b0f;
  color:var(--rm-muted);
  font-family:var(--mono);
  font-size:.76rem;
  font-weight:800;
  font-variant-numeric:tabular-nums;
  text-align:center;
  white-space:nowrap;
}

.research-v2 .dd-flat{
  color:var(--rm-cyan);
  background:rgba(67,215,232,.1);
  border-color:rgba(67,215,232,.28);
}

.research-v2 .dd-mild{
  color:var(--rm-yellow);
  background:rgba(241,188,75,.12);
  border-color:rgba(241,188,75,.3);
}

.research-v2 .dd-deep{
  color:var(--rm-red);
  background:rgba(240,111,104,.12);
  border-color:rgba(240,111,104,.34);
}

.research-v2 .dd-stress{
  color:#ff8aa0;
  background:rgba(244,63,94,.14);
  border-color:rgba(244,63,94,.38);
}

.research-v2 .sig-ultrabuy,
.research-v2 .sig-buy{
  color:var(--rm-green);
  background:rgba(53,208,143,.11);
  border-color:rgba(53,208,143,.38);
}

.research-v2 .sig-neutral{
  color:var(--rm-blue);
  background:rgba(111,168,255,.1);
  border-color:rgba(111,168,255,.28);
}

.research-v2 .sig-sell{
  color:var(--rm-red);
  background:rgba(240,111,104,.12);
  border-color:rgba(240,111,104,.34);
}

.research-v2 .desk-highlights{
  max-width:1440px;
  margin:0 auto;
  padding:0 clamp(16px,3vw,34px) 24px;
  display:grid;
  grid-template-columns:repeat(2,minmax(0,1fr));
  gap:22px;
}

.research-v2 .highlight-card{
  min-height:252px;
  padding:18px 20px 16px;
  border:1px solid var(--rm-line);
  border-radius:8px;
  background:rgba(17,24,32,.86);
  box-shadow:0 18px 44px rgba(0,0,0,.22);
}

.research-v2 .highlight-head{
  display:flex;
  align-items:flex-start;
  justify-content:space-between;
  gap:14px;
  margin-bottom:12px;
}

.research-v2 .highlight-head h2{
  margin:0;
  color:var(--rm-text);
  font-size:.98rem;
  font-weight:850;
}

.research-v2 .highlight-head span{
  color:var(--rm-dim);
  font-size:.72rem;
  font-family:var(--mono);
  font-weight:800;
  white-space:nowrap;
}

.research-v2 .highlight-card.opportunities h2{color:var(--rm-green)}
.research-v2 .highlight-card.risks h2{color:var(--rm-red)}

.research-v2 .highlight-list{
  display:grid;
  gap:0;
}

.research-v2 .highlight-row{
  display:grid;
  grid-template-columns:30px minmax(0,1fr) minmax(108px,auto);
  align-items:center;
  gap:12px;
  min-height:42px;
  padding:10px 0;
  border-top:1px solid var(--rm-line-soft);
}

.research-v2 .highlight-rank{
  color:var(--rm-dim);
  font-family:var(--mono);
  font-size:.72rem;
  font-weight:900;
}

.research-v2 .highlight-main{
  min-width:0;
}

.research-v2 .highlight-title{
  display:flex;
  align-items:center;
  gap:8px;
  min-width:0;
}

.research-v2 .highlight-title .tk-badge{
  flex:0 0 auto;
}

.research-v2 .highlight-name{
  overflow:hidden;
  color:var(--rm-text);
  font-size:.84rem;
  font-weight:750;
  text-overflow:ellipsis;
  white-space:nowrap;
}

.research-v2 .highlight-meta{
  display:flex;
  flex-wrap:wrap;
  gap:6px;
  margin-top:6px;
}

.research-v2 .highlight-chip{
  color:var(--rm-muted);
  background:rgba(8,11,15,.72);
  border:1px solid var(--rm-line-soft);
  border-radius:5px;
  padding:2px 7px;
  font-family:var(--mono);
  font-size:.68rem;
  font-weight:800;
  white-space:nowrap;
}

.research-v2 .highlight-signal{
  display:flex;
  justify-content:flex-end;
}

.research-v2 .empty-state{
  display:none;
  padding:26px;
  border-top:1px solid var(--rm-line);
  color:var(--rm-muted);
  background:rgba(7,9,11,.2);
  font-size:.88rem;
}

.research-v2 .empty-state.is-visible{display:block}
.research-v2 .global-empty-state{
  display:none;
  margin-top:14px;
  padding:26px;
  border:1px solid var(--rm-line);
  border-radius:8px;
  color:var(--rm-muted);
  background:rgba(17,24,32,.74);
  font-size:.88rem;
}
.research-v2 .global-empty-state.is-visible{display:block}
.research-v2 .footer{
  max-width:1440px;
  margin:20px auto 0;
  padding:24px clamp(16px,3vw,34px) 36px;
  border-color:var(--rm-line);
  color:var(--rm-dim);
  text-align:left;
}
.research-v2 .footer a{color:var(--rm-cyan)}

@media(max-width:1100px){
  .research-v2 .brief-copy h1{
    white-space:normal;
    font-size:clamp(1.45rem,3vw,2.15rem);
  }
}

@media(max-width:980px){
  .research-v2 .executive-board{grid-template-columns:1fr}
  .research-v2 .desk-highlights{grid-template-columns:1fr}
  .research-v2 .oc-grid{grid-template-columns:1fr}
  .research-v2 .topbar-brand{min-width:auto}
}

@media(max-width:720px){
  .research-v2 .topbar{min-height:auto}
  .research-v2 .search-wrap{
    flex-basis:100%;
    max-width:none;
    order:3;
  }
  .research-v2 .topbar-meta{
    width:100%;
    justify-content:space-between;
  }
  .research-v2 .brief-copy{
    min-height:auto;
    padding:22px;
  }
  .research-v2 .filter-group label{
    flex-basis:100%;
  }
  .research-v2 .kpi-strip{
    display:grid;
    grid-template-columns:repeat(2,minmax(0,1fr));
  }
  .research-v2 .kpi-cell{min-width:0}
  .research-v2 .filter-strip{position:static}
}

@media(max-width:480px){
  .research-v2 .executive-board,
  .research-v2 .desk-highlights,
  .research-v2 .main,
  .research-v2 .kpi-strip{
    padding-left:12px;
    padding-right:12px;
  }
  .research-v2 .kpi-strip{grid-template-columns:1fr}
  .research-v2 .oc-body{flex-direction:column}
  .research-v2 .oc-gauge{
    width:150px;
    flex-basis:auto;
  }
}

/* ===== PROFILE-INSPIRED BACKGROUND ===== */
body.research-v2.profile-field-v2{
  position:relative;
  isolation:isolate;
  overflow-x:hidden;
  background:
    conic-gradient(from 218deg at 14% -12%, rgba(85,166,255,.36), transparent 22%, rgba(48,214,181,.16) 34%, transparent 50%),
    conic-gradient(from 36deg at 92% 6%, rgba(255,104,72,.24), transparent 27%, rgba(85,166,255,.15) 46%, transparent 66%),
    linear-gradient(132deg, rgba(85,166,255,.18), transparent 34rem),
    linear-gradient(228deg, rgba(255,104,72,.15), transparent 36rem),
    linear-gradient(180deg,#050607 0%,#081013 46%,#040506 100%);
  background-attachment:fixed;
  background-size:150% 150%,150% 150%,100% 100%,100% 100%,100% 100%;
  animation:profileAmbientField 16s ease-in-out infinite alternate;
}

body.research-v2.profile-field-v2::before,
body.research-v2.profile-field-v2::after{
  content:"";
  position:fixed;
  inset:0;
  pointer-events:none;
  z-index:0;
}

body.research-v2.profile-field-v2::before{
  background:
    radial-gradient(circle, rgba(85,166,255,.34) 0 1.15px, transparent 1.55px),
    radial-gradient(circle, rgba(48,214,181,.22) 0 1px, transparent 1.35px),
    linear-gradient(rgba(255,255,255,.046) 1px, transparent 1px),
    linear-gradient(90deg, rgba(255,255,255,.04) 1px, transparent 1px),
    linear-gradient(rgba(85,166,255,.09) 1px, transparent 1px),
    linear-gradient(90deg, rgba(255,104,72,.07) 1px, transparent 1px);
  background-size:42px 42px,84px 84px,126px 126px,126px 126px,28px 28px,28px 28px;
  -webkit-mask-image:linear-gradient(180deg, rgba(0,0,0,.76), rgba(0,0,0,.48) 58%, transparent 96%);
  mask-image:linear-gradient(180deg, rgba(0,0,0,.76), rgba(0,0,0,.48) 58%, transparent 96%);
  mix-blend-mode:screen;
  opacity:.58;
  animation:profileDataGrid 13s linear infinite;
}

body.research-v2.profile-field-v2::after{
  background:
    repeating-linear-gradient(116deg, transparent 0 4.2rem, rgba(85,166,255,.13) 4.2rem 4.28rem, transparent 4.28rem 8.4rem),
    repeating-linear-gradient(64deg, transparent 0 5.8rem, rgba(48,214,181,.09) 5.8rem 5.88rem, transparent 5.88rem 10.8rem),
    repeating-linear-gradient(180deg, transparent 0 8.75rem, rgba(255,255,255,.045) 8.75rem 8.82rem, transparent 8.82rem 11.5rem),
    linear-gradient(116deg, transparent 0 11%, rgba(85,166,255,.2) 11% 11.18%, transparent 11.18% 46%, rgba(255,104,72,.16) 46% 46.16%, transparent 46.16% 100%),
    linear-gradient(244deg, transparent 0 58%, rgba(48,214,181,.13) 58% 58.16%, transparent 58.16% 100%);
  background-size:220px 220px,300px 300px,100% 18rem,100% 100%,100% 100%;
  -webkit-mask-image:linear-gradient(180deg, rgba(0,0,0,.68), rgba(0,0,0,.42) 54%, transparent 94%);
  mask-image:linear-gradient(180deg, rgba(0,0,0,.68), rgba(0,0,0,.42) 54%, transparent 94%);
  mix-blend-mode:screen;
  opacity:.64;
  animation:profileDataStream 10s ease-in-out infinite alternate;
}

.research-v2.profile-field-v2 .topbar{
  z-index:100;
  background:
    linear-gradient(90deg, rgba(85,166,255,.1), transparent 28%, rgba(255,104,72,.07) 78%, transparent),
    rgba(5,8,12,.82);
  border-bottom-color:rgba(125,177,255,.22);
  box-shadow:0 18px 58px rgba(0,0,0,.36);
}

.research-v2.profile-field-v2 .executive-board,
.research-v2.profile-field-v2 .desk-highlights,
.research-v2.profile-field-v2 .kpi-strip,
.research-v2.profile-field-v2 .main,
.research-v2.profile-field-v2 .footer{
  position:relative;
  z-index:1;
}

.research-v2.profile-field-v2 .brief-copy,
.research-v2.profile-field-v2 .market-read,
.research-v2.profile-field-v2 .highlight-card,
.research-v2.profile-field-v2 .kpi-cell,
.research-v2.profile-field-v2 .oc-card,
.research-v2.profile-field-v2 .filter-strip,
.research-v2.profile-field-v2 .table-wrap,
.research-v2.profile-field-v2 .global-empty-state{
  border-color:rgba(125,177,255,.22);
  background:
    linear-gradient(145deg, rgba(85,166,255,.08), transparent 38%, rgba(255,104,72,.055)),
    rgba(9,15,23,.82);
  box-shadow:0 22px 54px rgba(0,0,0,.32);
  backdrop-filter:blur(18px) saturate(1.14);
}

.research-v2.profile-field-v2 .brief-copy{
  background:
    linear-gradient(125deg, rgba(85,166,255,.16), transparent 36%, rgba(255,104,72,.09)),
    rgba(9,15,23,.78);
}

.research-v2.profile-field-v2 .market-read h2,
.research-v2.profile-field-v2 .eyebrow,
.research-v2.profile-field-v2 .section-title::before{
  filter:drop-shadow(0 0 14px rgba(85,166,255,.28));
}

.research-v2.profile-field-v2 .filter-strip{
  background:
    linear-gradient(90deg, rgba(85,166,255,.07), transparent 38%, rgba(255,104,72,.045)),
    rgba(6,10,15,.86);
}

.research-v2.profile-field-v2 .t-assets thead,
.research-v2.profile-field-v2 .t-assets th{
  background:rgba(6,10,15,.92);
}

.research-v2.profile-field-v2 .t-assets td{
  background:rgba(9,15,23,.28);
}

.research-v2.profile-field-v2 .t-assets tbody tr:hover td{
  background:rgba(85,166,255,.075);
}

.research-v2.profile-field-v2 .footer{
  background:linear-gradient(90deg, transparent, rgba(85,166,255,.05), rgba(255,104,72,.035), transparent);
}

@keyframes profileAmbientField{
  from{background-position:0 0,100% 0,0 0,0 0,0 0}
  to{background-position:16% 7%,84% 10%,0 0,0 0,0 0}
}

@keyframes profileDataGrid{
  to{background-position:84px 42px,-84px 84px,126px 126px,126px 126px,28px 28px,28px 28px}
}

@keyframes profileDataStream{
  from{background-position:0 0,0 0,0 0,0 0,0 0;opacity:.52}
  to{background-position:120px -72px,-96px 84px,0 9rem,0 0,0 0;opacity:.72}
}

@media(prefers-reduced-motion:reduce){
  body.research-v2.profile-field-v2,
  body.research-v2.profile-field-v2::before,
  body.research-v2.profile-field-v2::after,
  body.research-v2.profile-field-v2 *{
    animation:none!important;
    transition:none!important;
    scroll-behavior:auto!important;
  }
}
"""

RESEARCH_V2_SCRIPT = r"""
(function(){
  "use strict";

  const panels = document.querySelectorAll('.sector-panel');
  const rows = document.querySelectorAll('.asset-row');
  const signalBtns = document.querySelectorAll('.fbtn[data-filter]');
  const marketBtns = document.querySelectorAll('.fbtn[data-market]');
  const signalGroup = document.querySelector('.signal-filter');
  const marketGroup = document.querySelector('.market-filter');
  const zoneGroup = document.querySelector('.zone-filter');
  const zoneBtns = document.querySelectorAll('.fbtn[data-ddzone]');
  const cagrGroup = document.querySelector('.cagr-set[data-cagr-set="hist"]');
  const cagrBtns = document.querySelectorAll('.fbtn[data-cagr]');
  const cagr10Group = document.querySelector('.cagr-set[data-cagr-set="10"]');
  const cagr10Btns = document.querySelectorAll('.fbtn[data-cagr10]');
  const setupGroup = document.querySelector('.setup-set');
  const setupBtns = document.querySelectorAll('.fbtn[data-setup]');
  const favoritesBtn = document.getElementById('favoritesOnly');
  // Original row order per table, restored when a setup is switched off.
  document.querySelectorAll('.t-assets tbody').forEach(tb => {
    tb.querySelectorAll('tr.asset-row').forEach((r, i) => { r.dataset.ord = i; });
  });
  const sectorGroup = document.querySelector('.sector-filter');
  const sectorChips = document.querySelectorAll('.sec-chip');
  const sectorCards = document.querySelectorAll('.sec-card');
  const searchInput = document.getElementById('globalSearch');
  const globalEmpty = document.getElementById('globalEmpty');

  const state = {
    signals: new Set(),
    markets: new Set(),
    sectors: new Set(),
    zones: new Set(),  // drawdown zones (p75/p90/p95), any combination
    cagr: new Set(),  // at most one minimum: the thresholds are nested
    cagr10: new Set(),  // same, for CAGR 10A; combines with cagr (both must hold)
    favoritesOnly: false,
    query: ''
  };

  panels.forEach(panel => {
    if(!panel.querySelector('.empty-state')) {
      const empty = document.createElement('div');
      empty.className = 'empty-state';
      empty.textContent = 'No assets match the current filters.';
      panel.appendChild(empty);
    }
  });

  function normalize(value) {
    return (value || '').toLowerCase().trim();
  }

  function selectedMatches(selected, value) {
    return selected.size === 0 || selected.has(value);
  }

  function toggleSelection(selected, value) {
    if(value === 'all') {
      selected.clear();
      return;
    }
    if(selected.has(value)) selected.delete(value);
    else selected.add(value);
  }

  function syncButtonGroup(group, buttons, selected, dataKey) {
    const focused = selected.size > 0;
    if(group) group.classList.toggle('has-selection', focused);
    buttons.forEach(btn => {
      const value = btn.dataset[dataKey];
      const active = value === 'all' ? !focused : selected.has(value);
      btn.classList.toggle('active', active);
      btn.classList.toggle('is-muted', focused && !active);
    });
  }

  function rowMatches(row) {
    if(state.favoritesOnly && row.dataset.premium !== 's') return false;
    const signalMatch = selectedMatches(state.signals, row.dataset.signal);
    const marketMatch = selectedMatches(state.markets, row.dataset.market);
    const sectorMatch = selectedMatches(state.sectors, row.dataset.sector);
    const zoneMatch = selectedMatches(state.zones, row.dataset.ddzone);
    const cagrMin = state.cagr.size ? parseFloat([...state.cagr][0]) : null;
    const cagrMatch = cagrMin === null ||
      (row.dataset.cagr !== '' && parseFloat(row.dataset.cagr) > cagrMin);
    const cagr10Min = state.cagr10.size ? parseFloat([...state.cagr10][0]) : null;
    const cagr10Match = cagr10Min === null ||
      (row.dataset.cagr10 !== '' && parseFloat(row.dataset.cagr10) > cagr10Min);
    const textMatch = !state.query ||
      normalize(row.dataset.ticker).includes(state.query) ||
      normalize(row.dataset.name).includes(state.query);
    return signalMatch && marketMatch && sectorMatch && zoneMatch && cagrMatch && cagr10Match && textMatch;
  }

  function syncSectorUI() {
    sectorCards.forEach(c => {
      const active = state.sectors.has(c.dataset.sectorCard);
      c.classList.toggle('active', active);
      c.classList.toggle('dimmed', state.sectors.size > 0 && !active);
    });
  }

  function setSummary(item, count, singular, plural) {
    if(!item) return;
    item.textContent = `${count} ${count === 1 ? singular : plural}`;
    item.hidden = state.signals.size > 0 && count === 0;
  }

  function updatePanelSummary(panel, counts) {
    setSummary(panel.querySelector('.ps-green'), counts.opportunities, 'opportunity', 'opportunities');
    setSummary(panel.querySelector('.ps-blue'), counts.neutral, 'neutral', 'neutral');
    setSummary(panel.querySelector('.ps-red'), counts.overbought, 'Overbought', 'Overbought');
  }

  function syncPanels() {
    let totalVisible = 0;

    panels.forEach(panel => {
      const panelName = panel.id.replace('panel-', '');
      const visibleCounts = {
        opportunities: 0,
        neutral: 0,
        overbought: 0
      };

      let visibleRows = 0;
      panel.querySelectorAll('.asset-row').forEach(row => {
        const isVisible = rowMatches(row);
        row.hidden = !isVisible;
        if(isVisible) {
          visibleRows += 1;
          if(row.dataset.signal === 'UltraBuy' || row.dataset.signal === 'Buy') visibleCounts.opportunities += 1;
          else if(row.dataset.signal === 'Neutral') visibleCounts.neutral += 1;
          else if(row.dataset.signal === 'Sell') visibleCounts.overbought += 1;
        }
      });

      totalVisible += visibleRows;
      const shouldShowPanel = state.markets.size === 0 ? visibleRows > 0 : state.markets.has(panelName);
      panel.classList.toggle('active', shouldShowPanel);
      updatePanelSummary(panel, visibleCounts);

      const empty = panel.querySelector('.empty-state');
      if(empty) empty.classList.toggle('is-visible', shouldShowPanel && visibleRows === 0);
    });

    if(globalEmpty) globalEmpty.classList.toggle('is-visible', totalVisible === 0);
  }

  // Setups are "on" while the filters are exactly the preset for the selected markets
  // (search and favorites independently narrow the results). Both markets can be on together.
  function activeSetups() {
    const none = new Set();
    if(state.signals.size || state.sectors.size || state.cagr10.size) return none;
    if(!state.markets.size || state.zones.size !== 2 || state.cagr.size !== 1) return none;
    if(!state.zones.has('p90') || !state.zones.has('p95') || !state.cagr.has('10')) return none;
    const keys = [...setupBtns].map(b => b.dataset.setup);
    return [...state.markets].every(m => keys.includes(m)) ? new Set(state.markets) : none;
  }

  function setupRank(market) {
    const panel = document.getElementById('panel-' + market);
    const tbody = panel && panel.querySelector('.t-assets tbody');
    if(!tbody) return;
    const num = (v, missing) => (v === undefined || v === '' ? missing : parseFloat(v));
    const ranked = [...tbody.querySelectorAll('tr.asset-row')].sort((a, b) =>
      (num(b.dataset.cagr10, -Infinity) - num(a.dataset.cagr10, -Infinity)) ||
      (num(b.dataset.cagr5, -Infinity) - num(a.dataset.cagr5, -Infinity)) ||
      (num(a.dataset.rsiw, Infinity) - num(b.dataset.rsiw, Infinity)) ||
      (num(a.dataset.ord, 0) - num(b.dataset.ord, 0)));
    ranked.forEach(r => tbody.appendChild(r));
    const head = tbody.closest('table').querySelector('thead');
    head.querySelectorAll('.th-sort').forEach(h => h.classList.remove('asc', 'desc'));
    const th10 = head.querySelector('.th-sort[data-col="11"]');
    if(th10) th10.classList.add('desc');
  }

  function restoreOrder(market) {
    const panel = document.getElementById('panel-' + market);
    const tbody = panel && panel.querySelector('.t-assets tbody');
    if(!tbody) return;
    [...tbody.querySelectorAll('tr.asset-row')]
      .sort((a, b) => parseFloat(a.dataset.ord) - parseFloat(b.dataset.ord))
      .forEach(r => tbody.appendChild(r));
    tbody.closest('table').querySelectorAll('.th-sort').forEach(h => h.classList.remove('asc', 'desc'));
  }

  function syncFilterButtons() {
    favoritesBtn.classList.toggle('active', state.favoritesOnly);
    favoritesBtn.setAttribute('aria-pressed', String(state.favoritesOnly));
    syncButtonGroup(setupGroup, setupBtns, activeSetups(), 'setup');
    syncButtonGroup(signalGroup, signalBtns, state.signals, 'filter');
    syncButtonGroup(marketGroup, marketBtns, state.markets, 'market');
    syncButtonGroup(zoneGroup, zoneBtns, state.zones, 'ddzone');
    syncButtonGroup(cagrGroup, cagrBtns, state.cagr, 'cagr');
    syncButtonGroup(cagr10Group, cagr10Btns, state.cagr10, 'cagr10');
    syncButtonGroup(sectorGroup, sectorChips, state.sectors, 'sector');
  }

  function applyViewState() {
    syncFilterButtons();
    syncSectorUI();
    syncPanels();
  }

  favoritesBtn.addEventListener('click', () => {
    state.favoritesOnly = !state.favoritesOnly;
    applyViewState();
  });

  signalBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      toggleSelection(state.signals, btn.dataset.filter);
      applyViewState();
    });
  });

  marketBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      toggleSelection(state.markets, btn.dataset.market);
      applyViewState();
    });
  });

  zoneBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      toggleSelection(state.zones, btn.dataset.ddzone);
      applyViewState();
    });
  });

  // Single choice per set: a new minimum replaces the old one; clicking the active one clears it.
  function bindMinimum(buttons, selected, dataKey) {
    buttons.forEach(btn => {
      btn.addEventListener('click', () => {
        const value = btn.dataset[dataKey];
        const wasActive = selected.has(value);
        selected.clear();
        if(value !== 'all' && !wasActive) selected.add(value);
        applyViewState();
      });
    });
  }
  bindMinimum(cagrBtns, state.cagr, 'cagr');
  bindMinimum(cagr10Btns, state.cagr10, 'cagr10');

  // Setup Buy: each button adds or removes its market from the preset; every selected
  // market's table is ranked on its own. Removing the last market clears the filters.
  setupBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      const market = btn.dataset.setup;
      const before = activeSetups();
      const after = new Set(before);
      if(after.has(market)) after.delete(market); else after.add(market);
      [state.signals, state.markets, state.sectors, state.zones, state.cagr, state.cagr10].forEach(set => set.clear());
      if(after.size) {
        after.forEach(m => state.markets.add(m));
        state.zones.add('p90');
        state.zones.add('p95');
        state.cagr.add('10');
      }
      applyViewState();
      setupBtns.forEach(b => {
        const m = b.dataset.setup;
        if(after.has(m)) setupRank(m);
        else if(before.has(m)) restoreOrder(m);
      });
    });
  });

  sectorChips.forEach(chip => {
    chip.addEventListener('click', () => {
      toggleSelection(state.sectors, chip.dataset.sector);
      applyViewState();
    });
  });

  sectorCards.forEach(card => {
    const go = () => {
      toggleSelection(state.sectors, card.dataset.sectorCard);
      applyViewState();
    };
    card.addEventListener('click', go);
    card.addEventListener('keydown', e => {
      if(e.key === 'Enter' || e.key === ' '){ e.preventDefault(); go(); }
    });
  });

  if(searchInput) {
    searchInput.addEventListener('input', () => {
      state.query = normalize(searchInput.value);
      applyViewState();
    });
  }

  document.querySelectorAll('.th-sort').forEach(th => {
    th.addEventListener('click', () => {
      const table = th.closest('table');
      const tbody = table.querySelector('tbody');
      const col = parseInt(th.dataset.col);
      const tableRows = Array.from(tbody.querySelectorAll('tr'));
      const descending = th.classList.contains('asc') ||
        (th.dataset.firstSort === 'desc' && !th.classList.contains('desc'));

      th.closest('thead').querySelectorAll('.th-sort').forEach(h => {
        h.classList.remove('asc','desc');
      });

      th.classList.add(descending ? 'desc' : 'asc');
      const dir = descending ? -1 : 1;

      tableRows.sort((a, b) => {
        let va = a.children[col]?.dataset.sort || a.children[col]?.textContent.trim() || '';
        let vb = b.children[col]?.dataset.sort || b.children[col]?.textContent.trim() || '';
        const na = parseFloat(va.replace(/[^0-9.\-]/g, ''));
        const nb = parseFloat(vb.replace(/[^0-9.\-]/g, ''));
        if(!isNaN(na) && !isNaN(nb)) return (na - nb) * dir;
        return va.localeCompare(vb, 'pt-BR') * dir;
      });

      tableRows.forEach(r => tbody.appendChild(r));
    });
  });

  document.addEventListener('keydown', (e) => {
    if(e.key === '/' && searchInput && document.activeElement !== searchInput) {
      e.preventDefault();
      searchInput.focus();
    }
    if(e.key === 'Escape' && searchInput) {
      searchInput.value = '';
      state.query = '';
      applyViewState();
      searchInput.blur();
    }
  });

  rows.forEach(row => row.hidden = false);
  applyViewState();
})();
"""


RESEARCH_V3_CSS = """
/* ===== V3 ENHANCEMENTS ===== */

/* Typography */
body.research-v2{font-family:Inter,"Segoe UI",system-ui,-apple-system,BlinkMacSystemFont,sans-serif}
.research-v2 .brief-copy h1,.research-v2 .brand-name,.research-v2 .section-title{letter-spacing:-.02em}
.research-v2 .col-price,.research-v2 .col-dd,.research-v2 .highlight-chip{font-variant-numeric:tabular-nums}

/* Radius unification */
.research-v2 .brief-copy,.research-v2 .market-read,.research-v2 .kpi-cell,.research-v2 .oc-card,
.research-v2 .highlight-card,.research-v2 .table-wrap,.research-v2 .filter-strip{border-radius:12px}

/* KPI deltas */
.research-v2 .kpi-delta{display:flex;align-items:baseline;gap:6px;margin-top:8px;font-family:var(--mono);font-size:.68rem;font-weight:700}
.research-v2 .kpi-delta .d-good{color:var(--rm-green)}
.research-v2 .kpi-delta .d-bad{color:var(--rm-red)}
.research-v2 .kpi-delta .d-flat{color:var(--rm-muted)}
.research-v2 .kpi-delta .d-ctx{color:var(--rm-dim);font-family:var(--font);font-weight:600}

/* Signal Allocation — reuse the signal-badge look, KPI-style count */
.research-v2 .market-read .mix-row{grid-template-columns:auto 1fr auto;gap:14px;min-height:40px}
.research-v2 .market-read .mix-row .signal-badge{min-width:84px;text-align:center;justify-self:start}
.research-v2 .market-read .mix-row .mix-bar{height:8px}
.research-v2 .market-read .mix-row strong{font-size:1.05rem;font-weight:850;color:var(--rm-text)}

/* RSI position meters */
.research-v2 .rsi-meter{display:inline-flex;flex-direction:column;align-items:center;gap:6px;min-width:64px}
.research-v2 .rsi-meter .rsi-pill{background:transparent;border:0;padding:0;min-width:0;font-size:.8rem}
.research-v2 .rsi-track{position:relative;width:64px;height:4px;border-radius:999px;background:rgba(148,163,184,.16)}
.research-v2 .rsi-track::before{content:"";position:absolute;inset:0;border-radius:inherit;opacity:.4;
  background:linear-gradient(90deg,rgba(53,208,143,.55) 0 30%,transparent 30% 70%,rgba(240,111,104,.55) 70% 100%)}
.research-v2 .rsi-tick{position:absolute;top:-2px;bottom:-2px;width:1px;background:rgba(148,163,184,.38)}
.research-v2 .rsi-dot{position:absolute;top:50%;width:9px;height:9px;border-radius:50%;transform:translate(-50%,-50%);
  background:var(--rm-muted);box-shadow:0 0 0 2px var(--rm-surface)}
.research-v2 .rsi-meter[data-zone="deep"] .rsi-dot,.research-v2 .rsi-meter[data-zone="value"] .rsi-dot{background:var(--rm-green)}
.research-v2 .rsi-meter[data-zone="watch"] .rsi-dot{background:var(--rm-cyan)}
.research-v2 .rsi-meter[data-zone="warm"] .rsi-dot{background:var(--rm-yellow)}
.research-v2 .rsi-meter[data-zone="hot"] .rsi-dot{background:var(--rm-red)}
.research-v2 .rsi-meter[data-zone="na"] .rsi-pill{color:var(--rm-muted);font-style:italic;opacity:.7}
.research-v2 .rsi-meter[data-zone="na"] .rsi-track{opacity:.4}

/* Gauges */
.research-v2 .gauge-svg{overflow:visible}
.research-v2 .gauge-svg .g-tick{stroke:var(--rm-surface)}
.research-v2 .gauge-svg .g-lab{fill:var(--rm-dim);font-weight:700;font-family:var(--mono)}
.research-v2 .gauge-svg .g-val{font-family:var(--mono)}
.research-v2 .g-arc{stroke-dasharray:var(--arc) 100}
@media (prefers-reduced-motion:no-preference){
  @keyframes gaugeGrow{from{stroke-dasharray:0 100}}
  .research-v2 .g-arc{animation:gaugeGrow 1.1s cubic-bezier(.25,.75,.3,1)}
}

/* Expandable rows */
.research-v2 .asset-row{cursor:pointer}
.research-v2 .asset-row .col-tk{white-space:nowrap}
.research-v2 .asset-row .col-tk::before{content:"\\203a";display:inline-block;margin-right:8px;color:var(--rm-dim);
  font-weight:800;transition:transform .2s ease,color .2s ease}
.research-v2 .asset-row.expanded .col-tk::before{transform:rotate(90deg);color:var(--rm-cyan)}
.research-v2 .asset-detail td{padding:0;border-bottom:1px solid var(--rm-line-soft);background:rgba(67,215,232,.035)}
.research-v2 .detail-inner{display:flex;flex-wrap:wrap;align-items:center;gap:22px;padding:14px 18px 14px 44px}
.research-v2 .detail-item{display:flex;flex-direction:column;gap:3px}
.research-v2 .detail-item .k{font-size:.6rem;font-weight:800;color:var(--rm-dim);text-transform:uppercase;letter-spacing:.5px}
.research-v2 .detail-item .v{font-family:var(--mono);font-size:.82rem;font-weight:700;color:var(--rm-text)}
.research-v2 .detail-links{margin-left:auto;display:flex;gap:10px;flex-wrap:wrap}
.research-v2 .detail-link{display:inline-flex;align-items:center;gap:6px;padding:7px 14px;border-radius:8px;
  border:1px solid rgba(67,215,232,.35);background:rgba(67,215,232,.08);color:var(--rm-cyan);
  font-size:.72rem;font-weight:800;text-decoration:none;transition:.2s;white-space:nowrap}
.research-v2 .detail-link:hover{background:rgba(67,215,232,.16)}

/* Entrance motion */
@media (prefers-reduced-motion:no-preference){
  @keyframes v3Up{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
  .research-v2 .brief-copy,.research-v2 .market-read,.research-v2 .kpi-cell,
  .research-v2 .oc-card,.research-v2 .highlight-card{animation:v3Up .6s cubic-bezier(.22,.7,.3,1) both}
  .research-v2 .market-read{animation-delay:.08s}
  .research-v2 .kpi-cell:nth-child(2){animation-delay:.05s}
  .research-v2 .kpi-cell:nth-child(3){animation-delay:.1s}
  .research-v2 .kpi-cell:nth-child(4){animation-delay:.15s}
  .research-v2 .kpi-cell:nth-child(5){animation-delay:.2s}
  .research-v2 .oc-card:nth-child(2){animation-delay:.08s}
  .research-v2 .oc-card:nth-child(3){animation-delay:.16s}
  .research-v2 .highlight-card:nth-child(2){animation-delay:.1s}
}

/* Focus visibility */
.research-v2 .fbtn:focus-visible,.research-v2 .sector-tab:focus-visible,.research-v2 .asset-row:focus-visible,
.research-v2 .theme-btn:focus-visible,.research-v2 .detail-link:focus-visible,.research-v2 .search-input:focus-visible{
  outline:2px solid var(--rm-cyan);outline-offset:2px}

/* Theme toggle button */
.research-v2 .theme-btn{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border-radius:8px;
  border:1px solid var(--rm-line);background:transparent;color:var(--rm-muted);cursor:pointer;font-size:.9rem;transition:.2s}
.research-v2 .theme-btn:hover{color:var(--rm-cyan);border-color:rgba(67,215,232,.5)}

/* ===== LIGHT THEME ===== */
body.research-v2.theme-light{
  --rm-bg:#eef2f6;--rm-bg-soft:#e9eef4;--rm-surface:#ffffff;--rm-surface-2:#f4f7fa;--rm-surface-3:#e9eef4;
  --rm-line:#d9e1e9;--rm-line-soft:rgba(22,32,42,.12);
  --rm-text:#16202a;--rm-muted:#48586a;--rm-dim:#7b8a99;
  --rm-cyan:#0e7490;--rm-green:#087f5b;--rm-yellow:#b45309;--rm-red:#c92a2a;--rm-blue:#1d4ed8;
  --rm-shadow:0 18px 44px rgba(15,30,45,.1);
  --teal:#0e7490;--green:#087f5b;--red:#c92a2a;--yellow:#b45309;--blue:#1d4ed8;--orange:#c2410c;
  --txt:#16202a;--muted:#48586a;--dim:#7b8a99;--line:#d9e1e9;--glow-teal:rgba(14,116,144,.14);
  color:var(--rm-text);
}
body.research-v2.profile-field-v2.theme-light{
  background:linear-gradient(160deg,#f7fafc 0%,#eef2f6 45%,#e7edf3 100%);
  background-attachment:fixed;animation:none;
}
body.research-v2.profile-field-v2.theme-light::before,
body.research-v2.profile-field-v2.theme-light::after{display:none}
.research-v2.theme-light .topbar{background:rgba(255,255,255,.88);border-bottom-color:var(--rm-line);box-shadow:0 10px 30px rgba(15,30,45,.06)}
.research-v2.theme-light .brief-copy,
.research-v2.theme-light .market-read,
.research-v2.theme-light .highlight-card,
.research-v2.theme-light .kpi-cell,
.research-v2.theme-light .oc-card,
.research-v2.theme-light .filter-strip,
.research-v2.theme-light .table-wrap,
.research-v2.theme-light .global-empty-state{
  border-color:var(--rm-line);background:#fff;box-shadow:0 14px 34px rgba(15,30,45,.08);backdrop-filter:none;
}
.research-v2.theme-light .brief-copy{background:linear-gradient(135deg,rgba(14,116,144,.06),transparent 40%),#fff}
.research-v2.theme-light .oc-card{background:linear-gradient(120deg,rgba(14,116,144,.04),transparent 44%),#fff}
.research-v2.theme-light .oc-card:hover{border-color:rgba(14,116,144,.4);box-shadow:0 18px 44px rgba(15,30,45,.12)}
.research-v2.theme-light .kpi-cell:hover{background:#f4f7fa;border-color:rgba(14,116,144,.4)}
.research-v2.theme-light .search-input,
.research-v2.theme-light .topbar-meta,
.research-v2.theme-light .sector-tab,
.research-v2.theme-light .ps-item,
.research-v2.theme-light .empty-state{background:#fff;border-color:var(--rm-line)}
.research-v2.theme-light .oc-icon{background:#f4f7fa;border-color:var(--rm-line)}
.research-v2.theme-light .t-assets thead,
.research-v2.theme-light .t-assets th{background:#f4f7fa;border-color:var(--rm-line)}
.research-v2.theme-light .t-assets td{background:transparent}
.research-v2.theme-light .t-assets tbody tr:hover td{background:rgba(14,116,144,.05)}
.research-v2.theme-light .tk-badge,
.research-v2.theme-light .dd-pill{background:#f2f5f8}
.research-v2.theme-light .rsi-meter .rsi-pill{background:transparent}
.research-v2.theme-light .fbtn{background:#fff}
.research-v2.theme-light .fbtn[data-filter="UltraBuy"],.research-v2.theme-light .fbtn[data-filter="Buy"]{background:rgba(8,127,91,.08)}
.research-v2.theme-light .fbtn[data-filter="Neutral"]{background:rgba(29,78,216,.07)}
.research-v2.theme-light .fbtn[data-filter="Sell"]{background:rgba(201,42,42,.07)}
.research-v2.theme-light .fbtn[data-filter="all"],.research-v2.theme-light .fbtn[data-market]{background:rgba(14,116,144,.07)}
.research-v2.theme-light .fbtn[data-ddzone="all"]{background:rgba(14,116,144,.07)}
.research-v2.theme-light .fbtn[data-ddzone="p75"]{background:rgba(29,78,216,.07)}
.research-v2.theme-light .fbtn[data-ddzone="p90"]{background:rgba(180,83,9,.07)}
.research-v2.theme-light .fbtn[data-ddzone="p95"]{background:rgba(201,42,42,.07)}
.research-v2.theme-light .fbtn[data-setup],
.research-v2.theme-light .fbtn[data-cagr],
.research-v2.theme-light .fbtn[data-cagr10]{background:rgba(8,127,91,.08)}
.research-v2.theme-light .fbtn[data-cagr="all"],
.research-v2.theme-light .fbtn[data-cagr10="all"]{background:rgba(14,116,144,.07)}
.research-v2.theme-light .highlight-chip{background:#f2f5f8;border-color:var(--rm-line);color:var(--rm-muted)}
.research-v2.theme-light .mix-bar{background:rgba(22,32,42,.1)}
.research-v2.theme-light .rsi-track{background:rgba(22,32,42,.1)}
.research-v2.theme-light .rsi-dot{box-shadow:0 0 0 2px #fff}
.research-v2.theme-light .asset-detail td{background:rgba(14,116,144,.04)}
.research-v2.theme-light .detail-link{background:rgba(14,116,144,.07);border-color:rgba(14,116,144,.3)}
.research-v2.theme-light .gauge-svg{filter:none}
.research-v2.theme-light .footer{background:none}
.research-v2.theme-light .market-read h2,
.research-v2.theme-light .eyebrow,
.research-v2.theme-light .section-title::before{filter:none}

/* ===== V3 OFFICIAL LAYOUT ===== */
body.research-v2.profile-field-v3{
  --rm-bg:#040507;
  --rm-bg-soft:#07090d;
  --rm-surface:#0a0d12;
  --rm-surface-2:#0e1219;
  --rm-surface-3:#131824;
  --rm-line:#1a2130;
  --rm-line-soft:rgba(148,170,200,.10);
  --rm-text:#e8edf5;
  --rm-muted:#94a2b8;
  --rm-dim:#5d6b80;
  --rm-green:#2ee6a6;
  --rm-red:#ff6472;
  --rm-blue:#7aa2ff;
  --rm-cyan:#26d0e8;
  --rm-yellow:#f5c34b;
  --rm-shadow:0 24px 70px rgba(0,0,0,.5);
  --bg:var(--rm-bg);
  --bg2:var(--rm-surface);
  --card:var(--rm-surface-2);
  --card2:var(--rm-surface-3);
  --txt:var(--rm-text);
  --muted:var(--rm-muted);
  --dim:var(--rm-dim);
  --line:var(--rm-line);
  --green:var(--rm-green);
  --red:var(--rm-red);
  --blue:var(--rm-blue);
  --teal:var(--rm-cyan);
  --yellow:var(--rm-yellow);
  --radius:14px;
  --radius-sm:10px;
  --radius-xs:7px;
  --spectrum:linear-gradient(90deg,var(--rm-cyan),var(--rm-green) 32%,var(--rm-yellow) 66%,var(--rm-red));
  position:relative;
  isolation:isolate;
  overflow-x:hidden;
  background:
    conic-gradient(from 218deg at 10% -14%,rgba(122,162,255,.24),transparent 22%,rgba(46,230,166,.12) 36%,transparent 58%),
    conic-gradient(from 42deg at 94% 2%,rgba(255,100,114,.15),transparent 24%,rgba(38,208,232,.12) 46%,transparent 68%),
    linear-gradient(132deg,rgba(122,162,255,.13),transparent 34rem),
    linear-gradient(228deg,rgba(255,100,114,.09),transparent 38rem),
    linear-gradient(180deg,#030506 0%,#071017 48%,#030506 100%);
  background-attachment:fixed;
  background-size:155% 155%,150% 150%,100% 100%,100% 100%,100% 100%;
  animation:v3AmbientField 18s ease-in-out infinite alternate;
}
body.research-v2.profile-field-v3::before,
body.research-v2.profile-field-v3::after{
  content:"";
  position:fixed;
  inset:0;
  z-index:0;
  pointer-events:none;
}
body.research-v2.profile-field-v3::before{
  background:
    linear-gradient(rgba(148,170,200,.052) 1px,transparent 1px),
    linear-gradient(90deg,rgba(148,170,200,.044) 1px,transparent 1px),
    radial-gradient(circle,rgba(122,162,255,.28) 0 1px,transparent 1.45px),
    radial-gradient(circle,rgba(46,230,166,.18) 0 .9px,transparent 1.3px);
  background-size:72px 72px,72px 72px,36px 36px,108px 108px;
  -webkit-mask-image:linear-gradient(180deg,rgba(0,0,0,.74),rgba(0,0,0,.48) 56%,transparent 94%);
          mask-image:linear-gradient(180deg,rgba(0,0,0,.74),rgba(0,0,0,.48) 56%,transparent 94%);
  mix-blend-mode:screen;
  opacity:.56;
  animation:v3DataGrid 16s linear infinite;
}
body.research-v2.profile-field-v3::after{
  background:
    repeating-linear-gradient(116deg,transparent 0 4.6rem,rgba(122,162,255,.12) 4.6rem 4.68rem,transparent 4.68rem 9.2rem),
    repeating-linear-gradient(64deg,transparent 0 6.4rem,rgba(46,230,166,.08) 6.4rem 6.48rem,transparent 6.48rem 12rem),
    linear-gradient(180deg,transparent 0%,rgba(3,5,6,.22) 72%,rgba(3,5,6,.62) 100%);
  -webkit-mask-image:linear-gradient(180deg,rgba(0,0,0,.62),rgba(0,0,0,.34) 52%,transparent 92%);
          mask-image:linear-gradient(180deg,rgba(0,0,0,.62),rgba(0,0,0,.34) 52%,transparent 92%);
  mix-blend-mode:screen;
  opacity:.48;
  animation:v3DataStream 12s ease-in-out infinite alternate;
}
.research-v2.profile-field-v3 .topbar,
.research-v2.profile-field-v3 .v2nav,
.research-v2.profile-field-v3 .executive-board,
.research-v2.profile-field-v3 .kpi-strip,
.research-v2.profile-field-v3 .desk-highlights,
.research-v2.profile-field-v3 .main,
.research-v2.profile-field-v3 .footer{
  position:relative;
  z-index:1;
}
.research-v2.profile-field-v3 .topbar{
  z-index:120;
  background:rgba(5,7,10,.92);
  border-bottom-color:rgba(125,177,255,.18);
}
.research-v2.profile-field-v3 .topbar.scrolled{
  background:rgba(5,7,10,.96);
  box-shadow:0 12px 34px rgba(0,0,0,.45);
}
.research-v2.profile-field-v3 .brand-dot{
  width:9px;
  height:9px;
  border-radius:50%;
  flex:0 0 auto;
  background:var(--rm-cyan);
  box-shadow:0 0 0 3px rgba(38,208,232,.16),0 0 14px rgba(38,208,232,.55);
  animation:pulseDot 2.6s var(--ease,cubic-bezier(.22,.61,.36,1)) infinite;
}
.research-v2.profile-field-v3 .brand-dot::after{
  content:none;
  display:none;
}
@keyframes pulseDot{
  0%,100%{box-shadow:0 0 0 3px rgba(38,208,232,.16),0 0 14px rgba(38,208,232,.55)}
  50%{box-shadow:0 0 0 5px rgba(38,208,232,.07),0 0 5px rgba(38,208,232,.25)}
}
.research-v2.profile-field-v3 .topbar-brand{
  min-width:auto;
  gap:11px;
}
.research-v2.profile-field-v3 .v2nav{
  position:relative;
  top:auto;
  z-index:110;
  display:flex;
  align-items:center;
  gap:8px;
  padding:10px clamp(16px,3vw,40px);
  overflow-x:auto;
  background:rgba(15,23,33,.62);
  border-bottom:1px solid rgba(148,170,200,.12);
  backdrop-filter:blur(16px) saturate(1.25);
  -webkit-backdrop-filter:blur(16px) saturate(1.25);
  transition:box-shadow .25s ease,background .25s ease;
}
.research-v2.profile-field-v3 .v2nav.scrolled{
  background:rgba(15,23,33,.76);
  box-shadow:0 10px 26px rgba(0,0,0,.24);
}
.research-v2.profile-field-v3 .v2nav-link{
  color:var(--rm-cyan);
  text-decoration:none;
  white-space:nowrap;
  padding:6px 13px;
  border:1px solid rgba(38,208,232,.24);
  border-radius:8px;
  background:rgba(38,208,232,.09);
  font-family:var(--font);
  font-size:.78rem;
  font-weight:750;
  line-height:1;
  letter-spacing:0;
  text-transform:none;
  transition:color .2s ease,background .2s ease,border-color .2s ease;
}
.research-v2.profile-field-v3 .v2nav-link:hover{
  color:var(--rm-text);
  background:rgba(38,208,232,.14);
  border-color:rgba(38,208,232,.34);
}
.research-v2.profile-field-v3 .v2nav-link.active{
  color:var(--rm-cyan);
  background:rgba(38,208,232,.12);
  border-color:rgba(38,208,232,.32);
  box-shadow:0 0 18px rgba(38,208,232,.08);
}
.research-v2.profile-field-v3 #overview,
.research-v2.profile-field-v3 #onchain,
.research-v2.profile-field-v3 #sectors,
.research-v2.profile-field-v3 #matrix{
  scroll-margin-top:calc(var(--chrome-h,120px) + 12px);
}
.research-v2.profile-field-v3 .executive-board,
.research-v2.profile-field-v3 .kpi-strip,
.research-v2.profile-field-v3 .desk-highlights,
.research-v2.profile-field-v3 .main,
.research-v2.profile-field-v3 .footer{
  max-width:1920px;
}
.research-v2.profile-field-v3 .executive-board{
  grid-template-columns:minmax(0,1.62fr) minmax(340px,420px);
  gap:30px;
  padding:42px clamp(22px,2.6vw,40px) 34px;
}
.research-v2.profile-field-v3 .kpi-strip,
.research-v2.profile-field-v3 .desk-highlights,
.research-v2.profile-field-v3 .main,
.research-v2.profile-field-v3 .footer{
  padding-left:clamp(22px,2.6vw,40px);
  padding-right:clamp(22px,2.6vw,40px);
}
.research-v2.profile-field-v3 .kpi-strip{gap:16px}
.research-v2.profile-field-v3 .desk-highlights{gap:18px;padding-top:24px}
.research-v2.profile-field-v3 .main{padding-top:34px}
.research-v2.profile-field-v3 .brief-copy{
  min-height:0;
  padding:0;
  border:0;
  border-radius:0;
  background:transparent;
  box-shadow:none;
}
.research-v2.profile-field-v3 .brief-copy h1{
  max-width:none;
  margin:0 0 14px;
  font-size:clamp(1.65rem,3.1vw,2.5rem);
  line-height:1.14;
  font-weight:900;
  letter-spacing:-1.1px;
  white-space:normal;
  color:#fff;
  background:linear-gradient(135deg,#fff 22%,#b9c7dd 78%);
  -webkit-background-clip:text;
  background-clip:text;
  -webkit-text-fill-color:transparent;
}
.research-v2.profile-field-v3 .brief-copy p{
  max-width:56ch;
  color:var(--rm-muted);
  font-size:.92rem;
}
.research-v2.profile-field-v3 .eyebrow{
  display:inline-flex;
  align-items:center;
  gap:10px;
  margin-bottom:16px;
  color:var(--rm-cyan);
  font-family:var(--mono);
  font-size:.64rem;
  font-weight:600;
  letter-spacing:2.2px;
  text-transform:uppercase;
}
.research-v2.profile-field-v3 .eyebrow::before{
  content:"";
  width:26px;
  height:1px;
  background:var(--rm-cyan);
  opacity:.7;
}
.research-v2.profile-field-v3 .market-read,
.research-v2.profile-field-v3 .kpi-cell,
.research-v2.profile-field-v3 .highlight-card,
.research-v2.profile-field-v3 .oc-card,
.research-v2.profile-field-v3 .filter-strip,
.research-v2.profile-field-v3 .table-wrap,
.research-v2.profile-field-v3 .global-empty-state{
  border-color:var(--rm-line);
  background:var(--rm-surface);
  box-shadow:none;
  backdrop-filter:none;
}
.research-v2.profile-field-v3 .market-read{
  height:auto;
  padding:20px 22px;
  border-radius:var(--radius);
  background:linear-gradient(160deg,var(--rm-surface) 0%,var(--rm-surface-2) 100%);
  box-shadow:0 18px 50px rgba(0,0,0,.35);
  position:relative;
  overflow:hidden;
}
.research-v2.profile-field-v3 .market-read::before{
  content:"";
  position:absolute;
  left:0;
  right:0;
  top:0;
  height:2px;
  background:var(--spectrum);
  opacity:.55;
}
.research-v2.profile-field-v3 .market-read h2{
  margin:0 0 15px;
  color:var(--rm-dim);
  font-family:var(--mono);
  font-size:.64rem;
  font-weight:700;
  letter-spacing:2px;
  text-transform:uppercase;
  filter:none;
}
.research-v2.profile-field-v3 .market-read .mix-row{
  display:flex;
  grid-template-columns:none;
  align-items:center;
  gap:12px;
  min-height:0;
  padding:6px 0;
  color:inherit;
  font-size:inherit;
}
.research-v2.profile-field-v3 .market-read .mix-row+.mix-row{
  border-top:1px solid var(--rm-line-soft);
}
.research-v2.profile-field-v3 .market-read .mix-row .signal-badge{
  flex:0 0 92px;
  min-width:0;
  justify-content:center;
  justify-self:auto;
  text-align:center;
}
.research-v2.profile-field-v3 .market-read .mix-row .mix-bar{
  flex:1;
  height:6px;
  border-radius:4px;
  background:var(--rm-surface-3);
}
.research-v2.profile-field-v3 .market-read .mix-row strong{
  flex:0 0 34px;
  color:var(--rm-text);
  font-family:var(--mono);
  font-size:.88rem;
  font-weight:700;
  text-align:right;
}
.research-v2.profile-field-v3 .kpi-cell{
  position:relative;
  overflow:hidden;
  border-radius:var(--radius-sm);
  background:var(--rm-surface);
  box-shadow:none;
  transition:transform .25s var(--ease),border-color .25s ease,box-shadow .25s ease,background .25s ease;
}
.research-v2.profile-field-v3 .kpi-cell:hover{
  transform:translateY(-3px);
  border-color:#243048;
  background:var(--rm-surface-2);
  box-shadow:0 14px 34px rgba(0,0,0,.40);
}
.research-v2.profile-field-v3 .highlight-card{
  position:relative;
  overflow:hidden;
  border-radius:var(--radius);
  background:var(--rm-surface);
  box-shadow:none;
  transition:transform .25s var(--ease),border-color .25s ease,box-shadow .25s ease,background .25s ease;
}
.research-v2.profile-field-v3 .highlight-card:hover{
  transform:translateY(-2px);
  border-color:#243048;
  box-shadow:0 18px 44px rgba(0,0,0,.42);
}
.research-v2.profile-field-v3 .highlight-card::before{
  content:"";
  position:absolute;
  left:0;
  right:0;
  top:0;
  height:2px;
}
.research-v2.profile-field-v3 .highlight-card.opportunities::before{
  background:linear-gradient(90deg,var(--rm-green),transparent 80%);
}
.research-v2.profile-field-v3 .highlight-card.risks::before{
  background:linear-gradient(90deg,var(--rm-red),transparent 80%);
}
.research-v2.profile-field-v3 .oc-card{
  position:relative;
  overflow:hidden;
  background:linear-gradient(165deg,var(--rm-surface) 0%,var(--rm-surface-2) 100%);
  box-shadow:none;
  transition:transform .28s var(--ease),border-color .28s ease,box-shadow .28s ease;
}
.research-v2.profile-field-v3 .oc-card::before{
  content:"";
  position:absolute;
  top:-60px;
  right:-60px;
  width:180px;
  height:180px;
  border-radius:50%;
  background:radial-gradient(closest-side,rgba(38,208,232,.09),transparent);
  pointer-events:none;
}
.research-v2.profile-field-v3 .oc-card:hover{
  transform:translateY(-3px);
  border-color:#243048;
  box-shadow:0 18px 48px rgba(0,0,0,.45);
}
.research-v2.profile-field-v3 .filter-strip{
  position:relative;
  top:auto;
  z-index:auto;
  background:var(--rm-surface);
  box-shadow:none;
}
.research-v2.profile-field-v3 .t-assets{
  width:100%;
  min-width:1610px;
  table-layout:fixed;
}
.research-v2.profile-field-v3 .t-assets th,
.research-v2.profile-field-v3 .t-assets td{
  box-sizing:border-box;
}
.research-v2.profile-field-v3 .t-assets th:nth-child(1),
.research-v2.profile-field-v3 .t-assets td:nth-child(1){width:88px}
.research-v2.profile-field-v3 .t-assets th:nth-child(2),
.research-v2.profile-field-v3 .t-assets td:nth-child(2){width:144px}
.research-v2.profile-field-v3 .t-assets th:nth-child(3),
.research-v2.profile-field-v3 .t-assets td:nth-child(3){width:140px}
.research-v2.profile-field-v3 .t-assets th:nth-child(4),
.research-v2.profile-field-v3 .t-assets td:nth-child(4){width:108px}
.research-v2.profile-field-v3 .t-assets th:nth-child(5),
.research-v2.profile-field-v3 .t-assets td:nth-child(5),
.research-v2.profile-field-v3 .t-assets th:nth-child(6),
.research-v2.profile-field-v3 .t-assets td:nth-child(6){width:105px}
.research-v2.profile-field-v3 .t-assets th:nth-child(7),
.research-v2.profile-field-v3 .t-assets td:nth-child(7){width:92px}
.research-v2.profile-field-v3 .t-assets th:nth-child(8),
.research-v2.profile-field-v3 .t-assets td:nth-child(8){width:84px}
.research-v2.profile-field-v3 .t-assets th:nth-child(9),
.research-v2.profile-field-v3 .t-assets td:nth-child(9){width:76px}
.research-v2.profile-field-v3 .t-assets th:nth-child(10),
.research-v2.profile-field-v3 .t-assets td:nth-child(10){width:88px}
.research-v2.profile-field-v3 .t-assets th:nth-child(11),
.research-v2.profile-field-v3 .t-assets td:nth-child(11),
.research-v2.profile-field-v3 .t-assets th:nth-child(12),
.research-v2.profile-field-v3 .t-assets td:nth-child(12){width:84px}
.research-v2.profile-field-v3 .t-assets th:nth-child(13),
.research-v2.profile-field-v3 .t-assets td:nth-child(13){width:92px}
.research-v2.profile-field-v3 .t-assets th:nth-child(14),
.research-v2.profile-field-v3 .t-assets td:nth-child(14){width:110px}
.research-v2.profile-field-v3 .t-assets th:nth-child(15),
.research-v2.profile-field-v3 .t-assets td:nth-child(15),
.research-v2.profile-field-v3 .t-assets th:nth-child(16),
.research-v2.profile-field-v3 .t-assets td:nth-child(16){width:105px}
/* Ticker column stays in view while the matrix scrolls sideways. */
.research-v2.profile-field-v3 .t-assets th:nth-child(1),
.research-v2.profile-field-v3 .t-assets .asset-row > td:nth-child(1){
  position:sticky;
  left:0;
  box-shadow:inset -1px 0 0 var(--rm-line-soft);
}
.research-v2.profile-field-v3 .t-assets th:nth-child(1){z-index:3}
.research-v2.profile-field-v3 .t-assets .asset-row > td:nth-child(1){z-index:1;background:var(--rm-surface)}
.research-v2.profile-field-v3 .t-assets tbody .asset-row:hover > td:nth-child(1){
  background:linear-gradient(rgba(67,215,232,.055),rgba(67,215,232,.055)),var(--rm-surface);
}
.research-v2.profile-field-v3 .t-assets th:nth-child(4),
.research-v2.profile-field-v3 .col-price{
  text-align:right;
}
.research-v2.profile-field-v3 .t-assets th:nth-child(5),
.research-v2.profile-field-v3 .t-assets th:nth-child(6),
.research-v2.profile-field-v3 .t-assets th:nth-child(7),
.research-v2.profile-field-v3 .t-assets th:nth-child(11),
.research-v2.profile-field-v3 .t-assets th:nth-child(12),
.research-v2.profile-field-v3 .t-assets th:nth-child(13),
.research-v2.profile-field-v3 .col-rsi,
.research-v2.profile-field-v3 .col-dd,
.research-v2.profile-field-v3 .col-cagr{
  text-align:right;
}
.research-v2.profile-field-v3 .t-assets th:nth-child(8),
.research-v2.profile-field-v3 .t-assets th:nth-child(9),
.research-v2.profile-field-v3 .t-assets th:nth-child(10),
.research-v2.profile-field-v3 .t-assets th:nth-child(14),
.research-v2.profile-field-v3 .t-assets th:nth-child(15),
.research-v2.profile-field-v3 .t-assets th:nth-child(16),
.research-v2.profile-field-v3 .col-priority,
.research-v2.profile-field-v3 .col-zone,
.research-v2.profile-field-v3 .col-backtest,
.research-v2.profile-field-v3 .col-chart,
.research-v2.profile-field-v3 .col-sig,
.research-v2.profile-field-v3 .col-vol{
  text-align:center;
}
.research-v2.profile-field-v3 .col-rsi .rsi-meter,
.research-v2.profile-field-v3 .col-dd .dd-pill{
  margin-left:auto;
  margin-right:0;
}
.research-v2.profile-field-v3 .col-chart .dd-ico,
.research-v2.profile-field-v3 .col-backtest .bt-ico,
.research-v2.profile-field-v3 .col-sig .signal-badge,
.research-v2.profile-field-v3 .col-vol .vol-badge{
  margin-left:auto;
  margin-right:auto;
}
.research-v2.profile-field-v3 .name-cell{
  display:flex;
  align-items:center;
  gap:5px;
  min-width:0;
}
.research-v2 .favorite-star,.research-v2 .priority-stars{color:var(--rm-yellow)}
.research-v2 .priority-stars{white-space:nowrap;letter-spacing:1px;font:14px "Segoe UI Symbol",sans-serif}
.research-v2 .priority-stars .unfilled{color:var(--rm-dim)}
.research-v2.profile-field-v3 .t-assets .col-priority{padding-inline:6px}
.research-v2.profile-field-v3 .name-cell .cn-txt{
  display:block;
  min-width:0;
}
.research-v2.profile-field-v3 .col-sector{
  color:var(--rm-muted);
}
.research-v2.profile-field-v3 .t-assets th:nth-child(10),
.research-v2.profile-field-v3 .col-backtest{
  padding-left:8px;
  padding-right:8px;
}
.research-v2.profile-field-v3 .t-assets th:nth-child(3),
.research-v2.profile-field-v3 .col-sector{
  padding-left:12px;
  padding-right:8px;
}
.research-v2.profile-field-v3 .col-sector .sec-tag{
  margin-left:0;
  max-width:100%;
}
.research-v2.profile-field-v3 .sec-na{
  color:var(--rm-dim);
  font-family:var(--mono);
  font-size:.72rem;
}
.research-v2.profile-field-v3 .fbtn{
  --btn-accent:var(--rm-cyan);
  color:var(--btn-accent);
  border-color:color-mix(in srgb,var(--btn-accent) 30%,transparent);
  background:color-mix(in srgb,var(--btn-accent) 7%,transparent);
  transition:opacity .18s ease,filter .18s ease,background .18s ease,border-color .18s ease,color .18s ease;
}
.research-v2.profile-field-v3 .fbtn:hover{
  color:var(--rm-text);
  border-color:color-mix(in srgb,var(--btn-accent) 50%,transparent);
  background:color-mix(in srgb,var(--btn-accent) 12%,transparent);
}
.research-v2.profile-field-v3 .fbtn.active{
  color:var(--btn-accent);
  border-color:color-mix(in srgb,var(--btn-accent) 58%,transparent);
  background:color-mix(in srgb,var(--btn-accent) 14%,transparent);
  box-shadow:0 0 18px color-mix(in srgb,var(--btn-accent) 10%,transparent);
}
.research-v2.profile-field-v3 .filter-group.has-selection .fbtn.is-muted{
  opacity:.34;
  filter:saturate(.55);
}
.research-v2.profile-field-v3 .filter-group.has-selection .fbtn.is-muted:hover{
  opacity:.72;
  filter:saturate(.9);
}
.research-v2.profile-field-v3 .fbtn[data-filter="all"],
.research-v2.profile-field-v3 .fbtn[data-market="all"]{--btn-accent:var(--rm-cyan)}
.research-v2.profile-field-v3 .fbtn[data-filter="UltraBuy"],
.research-v2.profile-field-v3 .fbtn[data-filter="Buy"]{--btn-accent:var(--rm-green)}
.research-v2.profile-field-v3 .fbtn[data-filter="Neutral"]{--btn-accent:var(--rm-blue)}
.research-v2.profile-field-v3 .fbtn[data-filter="Sell"]{--btn-accent:var(--rm-red)}
.research-v2.profile-field-v3 .fbtn[data-ddzone="all"]{--btn-accent:var(--rm-cyan)}
.research-v2.profile-field-v3 .fbtn[data-ddzone="p75"]{--btn-accent:var(--rm-blue)}
.research-v2.profile-field-v3 .fbtn[data-ddzone="p90"]{--btn-accent:var(--rm-yellow)}
.research-v2.profile-field-v3 .fbtn[data-ddzone="p95"]{--btn-accent:var(--rm-red)}
.research-v2.profile-field-v3 .fbtn[data-setup]{--btn-accent:var(--rm-green)}
.research-v2.profile-field-v3 #favoritesOnly{--btn-accent:var(--rm-yellow)}
.research-v2.profile-field-v3 #favoritesOnly.active{color:var(--rm-surface);background:var(--rm-yellow)}
.research-v2.profile-field-v3 #favoritesOnly.active .fc{color:inherit}
.research-v2.profile-field-v3 .fbtn[data-cagr],
.research-v2.profile-field-v3 .fbtn[data-cagr10]{--btn-accent:var(--rm-green)}
.research-v2.profile-field-v3 .fbtn[data-cagr="all"],
.research-v2.profile-field-v3 .fbtn[data-cagr10="all"]{--btn-accent:var(--rm-cyan)}
.research-v2 .cagr-set{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.research-v2 .cagr-sets{display:flex;flex-wrap:wrap;align-items:center;gap:10px 28px;flex:1 1 0;min-width:0}
.research-v2 .setup-set{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-left:20px}
.research-v2 .cagr-set-tag,
.research-v2 .setup-set-tag{
  font-family:var(--mono);
  font-size:.78rem;
  font-weight:800;
  color:var(--rm-muted);
  letter-spacing:.02em;
}
.research-v2.profile-field-v3 .setup-set.has-selection .fbtn.is-muted,
.research-v2.profile-field-v3 .cagr-set.has-selection .fbtn.is-muted{
  opacity:.34;
  filter:saturate(.55);
}
.research-v2.profile-field-v3 .setup-set.has-selection .fbtn.is-muted:hover,
.research-v2.profile-field-v3 .cagr-set.has-selection .fbtn.is-muted:hover{
  opacity:.72;
  filter:saturate(.9);
}
.research-v2.profile-field-v3 .fbtn[data-market="indices"]{--btn-accent:#7aa2ff}
.research-v2.profile-field-v3 .fbtn[data-market="cripto"]{--btn-accent:#f5c34b}
.research-v2.profile-field-v3 .fbtn[data-market="eua"]{--btn-accent:#26d0e8}
.research-v2.profile-field-v3 .fbtn[data-market="etf"]{--btn-accent:#a78bfa}
.research-v2.profile-field-v3 .fbtn[data-market="commodities"]{--btn-accent:#ff8a5c}
.research-v2.profile-field-v3 .fbtn[data-market="brasil"]{--btn-accent:#2ee6a6}
.research-v2.profile-field-v3 .fbtn[data-market="moeda"]{--btn-accent:#e879a0}
.research-v2.profile-field-v3 .fbtn.sec-chip{
  --btn-accent:var(--sc,var(--rm-cyan));
}
.research-v2.profile-field-v3 .vol-high{
  color:var(--rm-green);
  background:rgba(46,230,166,.11);
  border-color:rgba(46,230,166,.36);
}
.research-v2.profile-field-v3 .vol-low{
  color:var(--rm-red);
  background:rgba(255,100,114,.10);
  border-color:rgba(255,100,114,.34);
}
.research-v2.profile-field-v3 .oc-grid{
  grid-template-columns:repeat(3,minmax(0,1fr));
  gap:18px;
}
.research-v2.profile-field-v3 .oc-card{min-width:0}
.research-v2.profile-field-v3 .fg-card .oc-body{gap:18px}
.research-v2.profile-field-v3 .fg-card .oc-gauge{flex:0 0 136px}
.research-v2.profile-field-v3 .fg-card .oc-metrics{min-width:0;gap:4px}
.research-v2.profile-field-v3 .fg-card .oc-row{gap:14px}
.research-v2.profile-field-v3 .fg-card .oc-k{flex:0 0 auto}
.research-v2.profile-field-v3 .fg-card .oc-v{
  min-width:0;
  text-align:right;
  overflow-wrap:anywhere;
}
.research-v2.profile-field-v3 .fg-card .oc-footer{
  justify-content:space-between;
  gap:12px;
}
.research-v2.profile-field-v3 .fg-card .oc-action-val{
  text-align:right;
  overflow-wrap:anywhere;
}
.research-v2.profile-field-v3 .sig-neutral{
  color:#8eb6ff;
  background:rgba(111,168,255,.16);
  border-color:rgba(111,168,255,.46);
  box-shadow:0 0 12px rgba(111,168,255,.12);
}
.research-v2.profile-field-v3 .oc-risk-pill{
  font-family:var(--mono);
  color:var(--rm-muted);
  border:1px solid var(--rm-line-soft);
  background:rgba(148,170,200,.07);
}
.research-v2.profile-field-v3 .oc-risk-pill.risk-low{
  color:var(--rm-green);
  border-color:color-mix(in srgb,var(--rm-green) 40%,transparent);
  background:color-mix(in srgb,var(--rm-green) 10%,transparent);
}
.research-v2.profile-field-v3 .oc-risk-pill.risk-medium{
  color:var(--rm-yellow);
  border-color:color-mix(in srgb,var(--rm-yellow) 44%,transparent);
  background:color-mix(in srgb,var(--rm-yellow) 10%,transparent);
  box-shadow:0 0 16px color-mix(in srgb,var(--rm-yellow) 13%,transparent);
}
.research-v2.profile-field-v3 .oc-risk-pill.risk-medium-high{
  color:#ffb86c;
  border-color:rgba(255,184,108,.44);
  background:rgba(255,184,108,.10);
  box-shadow:0 0 16px rgba(255,184,108,.12);
}
.research-v2.profile-field-v3 .oc-risk-pill.risk-high{
  color:var(--rm-red);
  border-color:color-mix(in srgb,var(--rm-red) 42%,transparent);
  background:color-mix(in srgb,var(--rm-red) 10%,transparent);
}
.research-v2.profile-field-v3 .highlight-row{
  position:relative;
  gap:12px;
  transition:background .2s ease,transform .2s var(--ease);
}
.research-v2.profile-field-v3 .highlight-row::before{
  content:"";
  position:absolute;
  left:0;
  top:0;
  bottom:0;
  width:2px;
  background:transparent;
  transition:background .2s ease;
}
.research-v2.profile-field-v3 .highlight-row:hover{
  background:var(--rm-surface-2);
}
.research-v2.profile-field-v3 .opportunities .highlight-row:hover::before{
  background:var(--rm-green);
}
.research-v2.profile-field-v3 .risks .highlight-row:hover::before{
  background:var(--rm-red);
}
.research-v2.profile-field-v3 .highlight-rank{
  flex:0 0 30px;
  width:30px;
  height:24px;
  display:inline-grid;
  place-items:center;
  -webkit-text-stroke:0;
  border:1px solid var(--rm-line-soft);
  border-radius:999px;
  background:rgba(148,170,200,.055);
  font-family:var(--mono);
  font-size:.62rem;
  font-weight:850;
  line-height:1;
  letter-spacing:0;
  opacity:.9;
}
.research-v2.profile-field-v3 .opportunities .highlight-rank{
  color:var(--rm-green);
  border-color:color-mix(in srgb,var(--rm-green) 28%,transparent);
  background:color-mix(in srgb,var(--rm-green) 8%,transparent);
}
.research-v2.profile-field-v3 .risks .highlight-rank{
  color:var(--rm-red);
  border-color:color-mix(in srgb,var(--rm-red) 28%,transparent);
  background:color-mix(in srgb,var(--rm-red) 8%,transparent);
}
.research-v2.profile-field-v3 .highlight-chip.chip-market{
  color:var(--rm-cyan);
  border-color:rgba(67,215,232,.28);
  background:rgba(67,215,232,.08);
}
.research-v2.profile-field-v3 .highlight-chip.rz-green{color:var(--rm-green);border-color:color-mix(in srgb,var(--rm-green) 30%,transparent);background:color-mix(in srgb,var(--rm-green) 9%,transparent)}
.research-v2.profile-field-v3 .highlight-chip.rz-teal{color:var(--rm-cyan);border-color:color-mix(in srgb,var(--rm-cyan) 30%,transparent);background:color-mix(in srgb,var(--rm-cyan) 9%,transparent)}
.research-v2.profile-field-v3 .highlight-chip.rz-blue{color:var(--rm-blue);border-color:color-mix(in srgb,var(--rm-blue) 30%,transparent);background:color-mix(in srgb,var(--rm-blue) 9%,transparent)}
.research-v2.profile-field-v3 .highlight-chip.rz-yellow{color:var(--rm-yellow);border-color:color-mix(in srgb,var(--rm-yellow) 30%,transparent);background:color-mix(in srgb,var(--rm-yellow) 9%,transparent)}
.research-v2.profile-field-v3 .highlight-chip.rz-red{color:var(--rm-red);border-color:color-mix(in srgb,var(--rm-red) 30%,transparent);background:color-mix(in srgb,var(--rm-red) 9%,transparent)}
.research-v2.profile-field-v3 .highlight-chip.rz-na{color:var(--rm-dim);border-color:var(--rm-line-soft);background:rgba(148,170,200,.055)}
.research-v2.profile-field-v3 .highlight-chip.dd-flat{color:var(--rm-cyan);border-color:rgba(67,215,232,.28);background:rgba(67,215,232,.08)}
.research-v2.profile-field-v3 .highlight-chip.dd-mild{color:var(--rm-yellow);border-color:rgba(241,188,75,.32);background:rgba(241,188,75,.09)}
.research-v2.profile-field-v3 .highlight-chip.dd-deep,
.research-v2.profile-field-v3 .highlight-chip.dd-stress{color:var(--rm-red);border-color:rgba(240,111,104,.32);background:rgba(240,111,104,.09)}
.research-v2.profile-field-v3 .sector-grid{
  grid-template-columns:repeat(4,minmax(0,1fr));
  gap:16px;
}
.research-v2.profile-field-v3 .sec-card{padding:16px 18px}
.research-v2.profile-field-v3 .sc-name{font-size:.96rem}
.research-v2.profile-field-v3 .sc-n{font-size:.82rem}
.research-v2.profile-field-v3 .sc-stats{
  display:grid;
  grid-template-columns:repeat(2,minmax(0,1fr));
  gap:7px 10px;
  align-items:center;
  margin-bottom:10px;
  font-size:.78rem;
}
.research-v2.profile-field-v3 .sc-stats b{font-size:.95rem}
.research-v2.profile-field-v3 .rz-na{color:var(--rm-dim)}
.research-v2.profile-field-v3 .sc-stats span{min-width:0;white-space:nowrap}
.research-v2.profile-field-v3 .sc-flow{
  grid-column:1/-1;
  padding-top:2px;
  color:var(--rm-dim);
}
body.research-v2.profile-field-v3.theme-light{
  background:
    conic-gradient(from 218deg at 10% -14%,rgba(13,127,158,.12),transparent 24%,rgba(10,143,99,.08) 38%,transparent 60%),
    conic-gradient(from 42deg at 94% 2%,rgba(211,58,70,.08),transparent 25%,rgba(13,127,158,.08) 48%,transparent 68%),
    linear-gradient(180deg,#f5f7fb 0%,#eef2f7 52%,#e8edf4 100%);
}
body.research-v2.profile-field-v3.theme-light::before{
  background:
    linear-gradient(rgba(30,45,70,.05) 1px,transparent 1px),
    linear-gradient(90deg,rgba(30,45,70,.04) 1px,transparent 1px),
    radial-gradient(circle,rgba(13,127,158,.22) 0 1px,transparent 1.45px);
  background-size:72px 72px,72px 72px,42px 42px;
  mix-blend-mode:multiply;
  opacity:.34;
}
body.research-v2.profile-field-v3.theme-light::after{
  opacity:.16;
  mix-blend-mode:multiply;
}
.research-v2.profile-field-v3.theme-light .topbar{
  background:rgba(255,255,255,.9);
}
.research-v2.profile-field-v3.theme-light .v2nav{
  background:rgba(255,255,255,.72);
  border-bottom-color:var(--rm-line);
}
.research-v2.profile-field-v3.theme-light .v2nav.scrolled{
  background:rgba(255,255,255,.84);
  box-shadow:0 10px 24px rgba(15,30,45,.1);
}
.research-v2.profile-field-v3.theme-light .v2nav-link.active{
  background:rgba(14,116,144,.1);
  border-color:rgba(14,116,144,.3);
}
.research-v2.profile-field-v3.theme-light .sig-neutral{
  color:var(--rm-blue);
  background:rgba(29,78,216,.1);
  border-color:rgba(29,78,216,.28);
  box-shadow:none;
}
@keyframes v3AmbientField{
  from{background-position:0 0,100% 0,0 0,0 0,0 0}
  to{background-position:16% 8%,84% 9%,0 0,0 0,0 0}
}
@keyframes v3DataGrid{
  to{background-position:72px 72px,72px 72px,36px 36px,-108px 108px}
}
@keyframes v3DataStream{
  from{background-position:0 0,0 0,0 0;opacity:.42}
  to{background-position:130px -84px,-108px 96px,0 0;opacity:.58}
}
@media (max-width:1320px){
  .research-v2.profile-field-v3 .sector-grid{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media (max-width:1180px){
  .research-v2.profile-field-v3 .executive-board{grid-template-columns:1fr}
  .research-v2.profile-field-v3 .oc-grid{grid-template-columns:1fr}
  .research-v2.profile-field-v3 .fg-card .oc-gauge{flex-basis:150px}
}
@media (max-width:1000px){
  .research-v2.profile-field-v3 .sector-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:760px){
  .research-v2.profile-field-v3 .executive-board,
  .research-v2.profile-field-v3 .kpi-strip,
  .research-v2.profile-field-v3 .desk-highlights,
  .research-v2.profile-field-v3 .main,
  .research-v2.profile-field-v3 .footer{
    padding-left:16px;
    padding-right:16px;
  }
  .research-v2.profile-field-v3 .v2nav{padding-left:16px;padding-right:16px}
  .research-v2.profile-field-v3 .executive-board{padding-top:30px}
  .research-v2.profile-field-v3 .sector-grid{grid-template-columns:1fr}
  .research-v2.profile-field-v3 .sc-stats{grid-template-columns:repeat(2,minmax(0,1fr))}
  .research-v2.profile-field-v3 .highlight-rank{flex-basis:28px;width:28px}
}
@media (prefers-reduced-motion:reduce){
  body.research-v2.profile-field-v3,
  body.research-v2.profile-field-v3::before,
  body.research-v2.profile-field-v3::after{
    animation:none!important;
  }
}
"""


RESEARCH_V3_SCRIPT = r"""
(function(){
  "use strict";

  /* ---- Theme toggle (persisted in localStorage) ---- */
  const metaBox = document.querySelector('.topbar-meta');
  const themeBtn = document.createElement('button');
  themeBtn.className = 'theme-btn';
  themeBtn.type = 'button';
  themeBtn.title = 'Toggle light/dark theme';
  themeBtn.setAttribute('aria-label', 'Toggle light/dark theme');
  function applyTheme(t){
    document.body.classList.toggle('theme-light', t === 'light');
    themeBtn.textContent = t === 'light' ? '☾' : '☀';
  }
  const themeKey = 'fm-theme-official';
  let theme = 'dark';
  try { theme = localStorage.getItem(themeKey) || 'dark'; } catch(e){}
  applyTheme(theme);
  themeBtn.addEventListener('click', function(){
    theme = theme === 'light' ? 'dark' : 'light';
    try { localStorage.setItem(themeKey, theme); } catch(e){}
    applyTheme(theme);
  });
  if(metaBox) metaBox.appendChild(themeBtn);

  /* ---- topbar / quick-nav elevation and scrollspy ---- */
  const topbar = document.querySelector('.topbar');
  const nav = document.querySelector('.v2nav');
  function setChromeVars(){
    const topbarH = topbar ? topbar.offsetHeight : 72;
    const navH = nav ? nav.offsetHeight : 0;
    document.documentElement.style.setProperty('--topbar-h', topbarH + 'px');
    document.documentElement.style.setProperty('--chrome-h', (topbarH + navH) + 'px');
  }
  function onChromeScroll(){
    const scrolled = window.scrollY > 8;
    if(topbar) topbar.classList.toggle('scrolled', scrolled);
    if(nav) nav.classList.toggle('scrolled', scrolled);
  }
  window.addEventListener('resize', setChromeVars, {passive:true});
  window.addEventListener('scroll', onChromeScroll, {passive:true});
  setChromeVars();
  onChromeScroll();

  const navLinks = Array.prototype.slice.call(document.querySelectorAll('.v2nav-link'));
  const navTargets = navLinks
    .filter(function(link){ return !link.hasAttribute('data-contract-tab') && !link.hasAttribute('data-backtest-tab'); })
    .map(function(link){ return document.querySelector(link.getAttribute('href')); })
    .filter(Boolean);
  function targetTop(el){ return el.getBoundingClientRect().top + window.scrollY; }
  function updateNavSpy(){
    if(document.body.classList.contains('data-contract-open')){
      navLinks.forEach(function(link){
        link.classList.toggle('active', link.hasAttribute('data-contract-tab'));
      });
      return;
    }
    if(document.body.classList.contains('backtest-open')){
      navLinks.forEach(function(link){
        link.classList.toggle('active', link.hasAttribute('data-backtest-tab'));
      });
      return;
    }
    if(!navTargets.length) return;
    const marker = window.scrollY + 170;
    let current = navTargets[0];
    navTargets.forEach(function(target){
      if(targetTop(target) <= marker) current = target;
    });
    navLinks.forEach(function(link){
      link.classList.toggle('active', link.getAttribute('href') === '#' + current.id);
    });
  }
  window.addEventListener('scroll', updateNavSpy, {passive:true});
  updateNavSpy();

  /* ---- Expandable asset rows ---- */
  function closeDetail(row){
    row.classList.remove('expanded');
    row.setAttribute('aria-expanded', 'false');
    if(row._detail && row._detail.parentNode) row._detail.parentNode.removeChild(row._detail);
    row._detail = null;
  }
  function closeAllDetails(){
    document.querySelectorAll('.asset-row.expanded').forEach(closeDetail);
  }
  function openDetail(row){
    const d = row.dataset;
    const yahoo = d.yahoo ? '<a class="detail-link" target="_blank" rel="noopener" href="' + d.yahoo + '">Yahoo Finance ↗</a>' : '';
    const tv = d.tv ? '<a class="detail-link" target="_blank" rel="noopener" href="' + d.tv + '">TradingView ↗</a>' : '';
    const tr = document.createElement('tr');
    tr.className = 'asset-detail';
    tr.innerHTML = '<td colspan="' + row.children.length + '"><div class="detail-inner">'
      + '<span class="detail-item"><span class="k">Peak close</span><span class="v">' + (d.peakClose || '—') + '</span></span>'
      + '<span class="detail-item"><span class="k">Peak date</span><span class="v">' + (d.peakDate || '—') + '</span></span>'
      + '<span class="detail-item"><span class="k">From peak</span><span class="v">' + (d.dd || '—') + '</span></span>'
      + '<span class="detail-links">' + yahoo + tv + '</span>'
      + '</div></td>';
    row.after(tr);
    row._detail = tr;
    row.classList.add('expanded');
    row.setAttribute('aria-expanded', 'true');
  }
  document.querySelectorAll('.asset-row').forEach(function(row){
    row.tabIndex = 0;
    row.setAttribute('aria-expanded', 'false');
    row.addEventListener('click', function(e){
      if(e.target.closest('a')) return;
      if(row.classList.contains('expanded')) closeDetail(row); else openDetail(row);
    });
    row.addEventListener('keydown', function(e){
      if(e.key === 'Enter' || e.key === ' '){ e.preventDefault(); row.click(); }
    });
  });
  // Sorting re-appends every <tr>; close details first (capture runs before the sort handler).
  document.addEventListener('click', function(e){
    if(e.target.closest && e.target.closest('.th-sort, .fbtn[data-setup]')) closeAllDetails();
  }, true);
  // Filters toggle [hidden] on rows; close the detail of any row that disappears.
  const mo = new MutationObserver(function(muts){
    muts.forEach(function(m){
      const el = m.target;
      if(el.classList && el.classList.contains('asset-row') && el.hidden && el._detail) closeDetail(el);
    });
  });
  document.querySelectorAll('.t-assets tbody').forEach(function(tb){
    mo.observe(tb, {attributes: true, subtree: true, attributeFilter: ['hidden']});
  });
})();
"""


# ==============================================================
# DRAWDOWN MODAL — inline chart of historical drawdown per asset
# ==============================================================
DRAWDOWN_CSS = """
/* ===== DRAWDOWN ICON + MODAL ===== */
.research-v2 .cn-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.research-v2 .th-c{text-align:center}
.research-v2 .col-chart{text-align:center;white-space:nowrap}
.research-v2 .col-backtest{text-align:center;white-space:nowrap}
.research-v2 .dd-na{color:var(--rm-dim);opacity:.5}
/* ===== WEEKLY VOLUME BADGE ===== */
.research-v2 .col-vol{text-align:center;white-space:nowrap}
.research-v2 .vol-badge{display:inline-flex;align-items:center;gap:5px;font-weight:800;font-size:.72rem;
  font-variant-numeric:tabular-nums;padding:3px 9px;border-radius:5px;border:1px solid transparent}
.research-v2 .vol-badge small{font-weight:600;font-size:.68rem;opacity:.9}
.research-v2 .vol-high{color:var(--rm-cyan);background:rgba(67,215,232,.1);border-color:rgba(67,215,232,.28)}
.research-v2 .vol-low{color:var(--rm-muted);background:rgba(148,171,182,.08);border-color:var(--rm-line)}
.research-v2 .vol-na{color:var(--rm-dim);opacity:.5}
.research-v2 .dd-ico{width:26px;height:26px;display:inline-grid;place-items:center;cursor:pointer;
  border:1px solid color-mix(in srgb,var(--rm-red) 28%,var(--rm-line));border-radius:7px;
  background:color-mix(in srgb,var(--rm-red) 5%,transparent);color:var(--rm-red);padding:0;transition:.16s}
.research-v2 .dd-ico:hover{color:#fff;border-color:var(--rm-red);
  background:linear-gradient(150deg,var(--rm-red),var(--rm-yellow));transform:translateY(-1px)}
.research-v2.theme-light .dd-ico:hover{color:#fff}
.research-v2 .dd-ico svg{width:14px;height:14px}
.research-v2 .bt-ico{width:26px;height:26px;display:inline-grid;place-items:center;cursor:pointer;
  border:1px solid color-mix(in srgb,var(--rm-cyan) 30%,var(--rm-line));border-radius:7px;
  background:color-mix(in srgb,var(--rm-cyan) 5%,transparent);color:var(--rm-cyan);padding:0;transition:.16s}
.research-v2 .bt-ico:hover{color:#061013;border-color:var(--rm-cyan);
  background:linear-gradient(150deg,var(--rm-cyan),var(--rm-green));transform:translateY(-1px)}
.research-v2 .bt-ico:focus-visible{outline:2px solid var(--rm-cyan);outline-offset:2px}
.research-v2 .bt-ico svg{width:14px;height:14px}

.dd-modal{border:none;padding:0;background:transparent;max-width:min(940px,94vw);width:100%;color:var(--rm-text)}
.dd-modal::backdrop{background:rgba(4,7,11,.66);backdrop-filter:blur(4px)}
.dd-card{position:relative;border-radius:16px;overflow:hidden;background:var(--rm-surface);
  border:1px solid var(--rm-line);box-shadow:var(--rm-shadow);
  font-family:"Segoe UI",Inter,system-ui,-apple-system,sans-serif}
.dd-card::before{content:"";position:absolute;inset:0 0 auto 0;height:3px;
  background:linear-gradient(90deg,var(--rm-red),var(--rm-yellow))}
.dd-head{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:18px 22px 10px}
.dd-title{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;min-width:0}
.dd-title .nm{font-size:1.15rem;font-weight:800;letter-spacing:-.01em;color:#fff}
.dd-title .tk{font-size:.7rem;font-weight:700;color:var(--rm-muted);border:1px solid var(--rm-line);border-radius:6px;padding:3px 7px}
.dd-title .src{font-size:.7rem;color:var(--rm-dim)}
.research-v2.theme-light .dd-title .nm{color:var(--rm-text)}
.dd-head{flex-wrap:wrap}
.dd-win{display:flex;gap:6px;margin-left:auto}
.dd-wb{cursor:pointer;border:1px solid var(--rm-line);background:transparent;color:var(--rm-muted);
  border-radius:8px;padding:6px 12px;font-size:.78rem;font-weight:700;line-height:1.2;transition:.15s;font-family:inherit}
.dd-wb:hover:not(:disabled){color:var(--rm-text);border-color:var(--rm-cyan)}
.dd-wb.active{color:var(--rm-cyan);border-color:var(--rm-cyan);background:color-mix(in srgb,var(--rm-cyan) 12%,transparent)}
.dd-wb:disabled{opacity:.35;cursor:not-allowed}
.dd-x{flex:none;cursor:pointer;width:32px;height:32px;border-radius:8px;border:1px solid var(--rm-line);
  background:transparent;color:var(--rm-muted);font-size:1.2rem;line-height:1;display:grid;place-items:center;transition:.15s}
.dd-x:hover{color:var(--rm-text);border-color:var(--rm-red)}
.dd-chips{display:flex;flex-wrap:wrap;gap:8px;padding:2px 22px 4px}
.dd-chip{border:1px solid var(--rm-line);background:var(--rm-surface-2);border-radius:10px;padding:7px 11px;min-width:92px}
.dd-chip .k{display:block;font-size:.6rem;text-transform:uppercase;letter-spacing:.05em;color:var(--rm-dim);margin-bottom:2px}
.dd-chip .v{font-size:.95rem;font-weight:800;font-variant-numeric:tabular-nums}
.dd-chip .v small{font-size:.68rem;font-weight:600;color:var(--rm-muted);margin-left:3px}
.dd-chip .meta{display:block;font-size:.65rem;color:var(--rm-muted);margin-top:4px;font-weight:500}
.dd-chip .v.neg{color:var(--rm-red)} .dd-chip .v.pos{color:var(--rm-green)} .dd-chip .v.warn{color:var(--rm-yellow)}
.dd-plot{padding:4px 12px 6px}
.dd-plot h4{margin:12px 10px 0;font-size:.66rem;font-weight:700;color:var(--rm-muted);text-transform:uppercase;letter-spacing:.06em}
svg.dd-chart{display:block;width:100%;height:auto;overflow:visible}
.dd-gl{stroke:var(--rm-line-soft);stroke-width:1}
.dd-ax{fill:var(--rm-dim);font-size:11px}
.dd-ln{fill:none;stroke:var(--rm-red);stroke-width:2;stroke-linejoin:round}
.dd-zero{stroke:var(--rm-muted);stroke-width:1;opacity:.5}
.dd-pct{stroke-width:1;stroke-dasharray:5 4;opacity:.85}
.dd-pctx{font-size:10.5px;font-weight:700}
.dd-pl{fill:none;stroke:var(--rm-cyan);stroke-width:1.7}
.dd-al{fill:none;stroke:var(--rm-dim);stroke-width:1;stroke-dasharray:4 3;opacity:.7}
.dd-dot{stroke:#fff;stroke-width:1.4}
.dd-mklbl{font-size:10.5px;font-weight:800}
.dd-today{font-size:10.5px;font-weight:800;fill:var(--rm-green);
  paint-order:stroke;stroke:var(--rm-surface);stroke-width:3px;stroke-linejoin:round}
.dd-cross{stroke:var(--rm-muted);stroke-width:1;opacity:.55;stroke-dasharray:3 3}
.dd-hov{fill:var(--rm-red);stroke:#fff;stroke-width:1.5}
.dd-hov-date{fill:var(--rm-dim);font-family:var(--mono);font-size:10.5px;font-weight:800;
  paint-order:stroke;stroke:var(--rm-surface);stroke-width:4px;stroke-linejoin:round}
.dd-tip{position:fixed;pointer-events:none;z-index:99999;background:var(--rm-surface-3);color:var(--rm-text);
  border:1px solid var(--rm-line);border-radius:8px;padding:6px 10px;font-size:.74rem;
  box-shadow:var(--rm-shadow);opacity:0;transition:opacity .1s;white-space:nowrap;
  font-family:"Segoe UI",Inter,system-ui,sans-serif}
.dd-tip .td{display:block;color:var(--rm-dim);font-size:.66rem;margin-bottom:3px}
.dd-tip .tr{display:flex;justify-content:space-between;gap:14px;line-height:1.45}
.dd-tip .tr span{color:var(--rm-muted)}
.dd-tip b{font-variant-numeric:tabular-nums} .dd-tip b.neg{color:var(--rm-red)}
.dd-tip .tr-sep{border-top:1px solid var(--rm-line);margin-top:5px;padding-top:5px}
.dd-leg{display:flex;flex-wrap:wrap;justify-content:center;gap:4px 18px;padding:0 10px 8px;
  font-size:.72rem;font-variant-numeric:tabular-nums;color:var(--rm-muted)}
.dd-leg-it{display:inline-flex;align-items:baseline;gap:5px;white-space:nowrap}
.dd-leg-it .sw{align-self:center;width:12px;border-top:2px dashed var(--lc);opacity:.85}
.dd-leg-it .lb{font-weight:700;color:var(--lc)}
.dd-leg-it .px{font-weight:700;color:var(--rm-text)}
.dd-leg-it .ds{color:var(--rm-dim)}
@keyframes ddDraw{to{stroke-dashoffset:0}}

/* ===== SECTOR PULSE + SECTOR FILTER ===== */
.research-v2 .section-title .sp-hint{font-size:.68rem;font-weight:600;color:var(--rm-dim);
  text-transform:none;letter-spacing:0;margin-left:2px}
.research-v2 .sector-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(248px,1fr));
  gap:13px;margin-bottom:34px}
.research-v2 .sec-card{position:relative;overflow:hidden;cursor:pointer;padding:13px 15px;
  border:1px solid var(--rm-line);border-radius:11px;background:var(--rm-surface);transition:.16s}
.research-v2 .sec-card::before{content:"";position:absolute;inset:0 auto 0 0;width:3px;background:var(--sc)}
.research-v2 .sec-card:hover{transform:translateY(-2px);border-color:var(--sc);box-shadow:var(--rm-shadow)}
.research-v2 .sec-card.active{border-color:var(--sc);
  background:color-mix(in srgb,var(--sc) 10%,var(--rm-surface))}
.research-v2 .sec-card.dimmed{opacity:.38}
.research-v2 .sc-head{display:flex;align-items:center;gap:8px;margin-bottom:9px}
.research-v2 .sc-ico{font-size:1.02rem}
.research-v2 .sc-name{font-weight:800;font-size:.88rem}
.research-v2 .sc-n{margin-left:auto;font-family:var(--mono);font-size:.76rem;font-weight:800;
  color:var(--sc);border:1px solid var(--rm-line);border-radius:6px;padding:1px 8px}
.research-v2 .sc-bar{display:flex;height:6px;gap:2px;border-radius:4px;overflow:hidden;
  margin-bottom:9px;background:rgba(148,171,182,.08)}
.research-v2 .seg-g{background:var(--rm-green)}
.research-v2 .seg-b{background:#3f5b82}
.research-v2 .seg-r{background:var(--rm-red)}
.research-v2 .sc-stats{display:flex;justify-content:space-between;font-size:.7rem;
  color:var(--rm-muted);margin-bottom:8px}
.research-v2 .sc-stats b{font-family:var(--mono);font-size:.82rem}
.research-v2 .sc-foot{display:flex;justify-content:space-between;font-size:.68rem;color:var(--rm-dim);
  border-top:1px solid var(--rm-line);padding-top:8px}
.research-v2 .sc-best b{color:var(--rm-text);font-family:var(--mono)}
.research-v2 .sc-best i{font-style:normal;font-family:var(--mono);font-weight:800}
.research-v2 .rz-green{color:var(--rm-green)} .research-v2 .rz-teal{color:var(--rm-cyan)}
.research-v2 .rz-blue{color:var(--rm-blue)} .research-v2 .rz-yellow{color:var(--rm-yellow)}
.research-v2 .rz-red{color:var(--rm-red)}
/* sector filter chips (extend .fbtn accent) */
.research-v2 .sec-chip.active{color:var(--rm-text);border-color:var(--sc);
  background:color-mix(in srgb,var(--sc) 14%,transparent)}
.research-v2 .sec-chip.active .fc{color:var(--sc)}
/* inline sector tag in the Name cell */
.research-v2 .sec-tag{display:inline-flex;align-items:center;gap:4px;margin-left:8px;
  font-size:.62rem;font-weight:700;padding:2px 7px;border-radius:999px;white-space:nowrap;
  color:var(--sc);border:1px solid color-mix(in srgb,var(--sc) 34%,transparent);
  background:color-mix(in srgb,var(--sc) 9%,transparent)}
"""


DRAWDOWN_SCRIPT = r"""
(function(){
  "use strict";
  const DATA = window.DD_DATA || {};
  const fmtPct = (v,d)=> (d===undefined?(d=1):0, (v>0?"+":"")+Number(v).toFixed(d)+"%");
  const fmtNum = v => Number(v).toLocaleString("en-US",{maximumFractionDigits:2});
  const W=1000, PADL=52, PADR=58;
  const xOf=(i,n)=> PADL + (n<2?0:i/(n-1))*(W-PADL-PADR);

  function cummax(a){ let m=-Infinity, o=new Array(a.length); for(let i=0;i<a.length;i++){ if(a[i]>m)m=a[i]; o[i]=m; } return o; }
  function dateAt(baseMs,i){ return new Date(baseMs + i*7*86400000); }
  function monthYear(d){ return d.toLocaleDateString("en-US",{month:"short",year:"numeric"}).replace(" ","/"); }
  function yearTicks(baseMs,n){
    const out=[]; let last=null;
    for(let i=0;i<n;i++){ const y=dateAt(baseMs,i).getFullYear(); if(y!==last){ out.push({i,y}); last=y; } }
    const step=Math.ceil(out.length/9);
    return out.filter((_,k)=>k%step===0);
  }

  /* ---- analysis window: Histórico (whole series) or the last 20 / 15 years ----
     Inside a window the drawdown restarts from the window's own running high (like the
     table's DD 5A), so its worst drawdown, P75/P90/P95, underwater share and CAGR describe
     only those years. Historical keeps the generator's precomputed stats untouched. */
  const WK=7*86400000, WINDOWS=[[0,"Histórico"],[20,"20 anos"],[15,"15 anos"]];
  let ddWin=0, ddKey=null;
  function pad2(v){ return (v<10?"0":"")+v; }
  function isoDay(d){ return d.getFullYear()+"-"+pad2(d.getMonth()+1)+"-"+pad2(d.getDate()); }
  function windowStart(a,years){
    const baseMs=Date.parse(a.start+"T00:00:00"), n=a.p.length;
    const cut=new Date(baseMs+(n-1)*WK); cut.setFullYear(cut.getFullYear()-years);
    if(baseMs>cut.getTime()+14*86400000) return -1;  /* history shorter than the window */
    let i0=0; for(let i=0;i<n;i++){ if(baseMs+i*WK<=cut.getTime()) i0=i; else break; }
    return i0;
  }
  function quantile(sorted,f){
    const pos=f*(sorted.length-1), lo=Math.floor(pos), hi=Math.ceil(pos);
    return sorted[lo]+(sorted[hi]-sorted[lo])*(pos-lo);
  }
  function makeView(a,years){
    if(!years) return a;
    const i0=windowStart(a,years); if(i0<0) return null;
    const p=a.p.slice(i0), n=p.length, hi=cummax(p), dd=p.map((v,i)=>(v/hi[i]-1)*100);
    const baseMs=Date.parse(a.start+"T00:00:00")+i0*WK;
    let mi=0; for(let i=1;i<n;i++) if(dd[i]<dd[mi]) mi=i;
    const sorted=dd.slice().sort((x,y)=>x-y), r1=v=>Math.round(v*10)/10;
    const yrs=(n-1)*7/365.25;
    const st=Object.assign({},a.st,{
      cd:r1(dd[n-1]), md:r1(dd[mi]), mdd:monthYear(dateAt(baseMs,mi)),
      p75:r1(quantile(sorted,.25)), p90:r1(quantile(sorted,.10)), p95:r1(quantile(sorted,.05)),
      uw:Math.round(dd.filter(v=>v<-0.1).length/n*100),
      cagr:r1((Math.pow(p[n-1]/p[0],1/yrs)-1)*100)});
    return Object.assign({},a,{p:p,st:st,start:isoDay(new Date(baseMs)),years:r1(yrs),win:years});
  }

  /* ---- lazy modal + tooltip ---- */
  let modal, card, tip;
  function ensureUI(){
    if(modal) return;
    modal=document.createElement("dialog"); modal.className="dd-modal";
    card=document.createElement("div"); card.className="dd-card"; modal.appendChild(card);
    document.body.appendChild(modal);
    /* inside the dialog so it renders in the top layer, above the modal */
    tip=document.createElement("div"); tip.className="dd-tip"; modal.appendChild(tip);
    modal.addEventListener("click",e=>{ if(e.target===modal) modal.close(); });
    modal.addEventListener("close",()=>{ tip.style.opacity=0; });
  }

  function open(key){
    if(!DATA[key]) return;
    ensureUI();
    ddKey=key;
    if(!modal.open) modal.showModal();  /* open first: label layout measures rendered text */
    render();
  }
  function render(){
    const full=DATA[ddKey];
    const avail=WINDOWS.map(w=>[w[0],w[1],!w[0]||windowStart(full,w[0])>=0]);
    const win=avail.some(w=>w[0]===ddWin&&w[2])?ddWin:0;  /* too little history: fall back */
    const a=makeView(full,win);
    const tag=win?win+"Y":"Historical";
    const p=a.p, n=p.length, ath=cummax(p);
    const dd=p.map((v,i)=>(v/ath[i]-1)*100);
    const s=a.st, moeda=a.moeda||"";
    const priceDate=a.price_as_of
      ? new Date(a.price_as_of).toLocaleString("en-US",{month:"short",day:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit",hour12:false,timeZone:"UTC"})+" UTC"
      : "Week of "+a.as_of;
    const priceMeta=priceDate+" · "+(a.live_src?(a.fonte||"Yahoo")+" + "+a.live_src+" (last price)":(a.fonte||"Yahoo"));
    const baseMs=Date.parse(a.start+"T00:00:00");
    /* all-time high of the same weekly series the drawdown is measured against */
    const athNow=ath[n-1], athIdx=p.indexOf(athNow);
    const athMeta="Weekly close · week of "+dateAt(baseMs,athIdx).toLocaleDateString("en-US",{month:"short",day:"2-digit",year:"numeric"});
    const winBtns=avail.map(w=>'<button type="button" class="dd-wb'+(w[0]===win?' active':'')+'" data-win="'+w[0]+'"'+
        (w[2]?'':' disabled title="Less than '+w[0]+' years of history"')+'>'+w[1]+'</button>').join("");
    card.innerHTML =
      '<div class="dd-head"><div class="dd-title">'+
        '<span class="nm">'+a.name+'</span><span class="tk">'+a.tk+'</span>'+
        '<span class="src">'+(win?win+'y window':a.years+'y')+' · source '+(a.fonte||"Yahoo")+'</span>'+
      '</div><div class="dd-win" role="group" aria-label="Analysis window">'+winBtns+'</div>'+
      '<button class="dd-x" aria-label="Close">&times;</button></div>'+
      '<div class="dd-chips">'+
        chip("Last price", moeda+" "+fmtNum(s.pn), "pos", priceMeta)+
        chip(win?"High · "+tag:"All-time high", moeda+" "+fmtNum(athNow), "warn", athMeta)+
        chip("Current DD · 5Y", fmtPct(s.cd5), s.cd5<-15?"neg":"warn")+
        chip("Current DD · "+tag, fmtPct(s.cd), s.cd<-15?"neg":"warn")+
        chip("Worst drawdown", fmtPct(s.md)+'<small>'+s.mdd+'</small>', "neg")+
        chip("P95", fmtPct(s.p95), "")+
        chip("Underwater", Math.round(s.uw)+"%", "")+
        (s.c5!=null?chip("CAGR · 5Y", fmtPct(s.c5), s.c5>=0?"pos":"neg"):"")+
        (s.c10!=null?chip("CAGR · 10Y", fmtPct(s.c10), s.c10>=0?"pos":"neg"):"")+
        chip("CAGR · "+tag, fmtPct(s.cagr), s.cagr>=0?"pos":"neg")+
      '</div>'+
      '<div class="dd-plot">'+
        '<h4>Price and '+(win?win+'-year':'all-time')+' high (log scale)</h4><div id="ddSp"></div>'+
        '<h4>Drawdown — decline from '+(win?'the '+win+'-year':'all-time')+' high</h4><div id="ddMain"></div>'+
      '</div>';
    card.querySelector(".dd-x").onclick=()=>modal.close();
    card.querySelectorAll(".dd-wb").forEach(b=>{ b.onclick=()=>{ ddWin=+b.dataset.win; tip.style.opacity=0; render(); }; });
    drawSpark(card.querySelector("#ddSp"), p, ath, baseMs, n);
    drawDD(card.querySelector("#ddMain"), a, dd, baseMs, n);
  }
  function chip(k,v,cls,meta){ return '<div class="dd-chip"><span class="k">'+k+'</span><span class="v '+cls+'">'+v+'</span>'+(meta?'<span class="meta">'+meta+'</span>':"")+'</div>'; }

  /* ---- main underwater chart ---- */
  function drawDD(host,a,dd,baseMs,n){
    const s=a.st, H=330, PADT=14, PADB=40;
    const minv=Math.min.apply(null,dd), dHi=Math.max(Math.max.apply(null,dd),0);
    const domHi=dHi>0?dHi*1.15:0.6, domLo=minv*1.06;
    const yOf=v=> PADT + (domHi-v)/(domHi-domLo)*(H-PADT-PADB);
    const worst=dd.indexOf(minv), yZero=yOf(0).toFixed(2);
    let grid="";
    for(let g=0; g>=domLo; g-=20){ if(g>domHi) continue; const y=yOf(g).toFixed(1);
      grid+='<line class="dd-gl" x1="'+PADL+'" x2="'+(W-PADR)+'" y1="'+y+'" y2="'+y+'"/>'+
            '<text class="dd-ax" x="'+(PADL-8)+'" y="'+(+y+3.5)+'" text-anchor="end">'+g+'%</text>'; }
    let xl=""; yearTicks(baseMs,n).forEach(t=>{ const x=xOf(t.i,n).toFixed(1);
      xl+='<text class="dd-ax" x="'+x+'" y="'+(H-6)+'" text-anchor="middle">'+t.y+'</text>'; });
    let line=""; for(let i=0;i<n;i++){ line+=(i?"L":"M")+xOf(i,n).toFixed(1)+" "+yOf(dd[i]).toFixed(2)+" "; }
    const area="M"+PADL+" "+yZero+" "+dd.map((v,i)=>"L"+xOf(i,n).toFixed(1)+" "+yOf(v).toFixed(2)).join(" ")+" L"+(W-PADR)+" "+yZero+" Z";
    let pct="";
    [["P75","--rm-blue",s.p75],["P90","--rm-yellow",s.p90],["P95","--rm-red",s.p95]].forEach(x=>{
      const val=x[2]; if(val<domLo||val>domHi) return; const y=yOf(val).toFixed(1);
      pct+='<line class="dd-pct" x1="'+PADL+'" x2="'+(W-PADR)+'" y1="'+y+'" y2="'+y+'" stroke="var('+x[1]+')"/>'+
           '<text class="dd-pctx" x="'+(W-PADR+4)+'" y="'+(+y+3.5)+'" fill="var('+x[1]+')">'+x[0]+" "+fmtPct(val)+'</text>'; });
    const wx=xOf(worst,n).toFixed(1), wy=yOf(minv).toFixed(1);
    const cx=xOf(n-1,n).toFixed(1), cy=yOf(dd[n-1]).toFixed(1), L=2800;
    /* Past P95 episodes: from the week the drawdown reaches P95 until it climbs back above P75.
       When P90 sits less than 5 points above P95 the two lines are nearly the same level, so
       episodes that reached P90 count too (a near miss of P95 still gets its label).
       Each trough is labelled with today's price at the same drawdown from the current high
       (the tooltip's "Same DD today"). The ongoing episode is left out: it is not a past one. */
    const epThr=(s.p90-s.p95)<5?s.p90:s.p95;
    const athTop=Math.max.apply(null,a.p), moedaT=a.moeda||"";
    const troughs=[]; let inEp=false, tMin=-1;
    for(let i=0;i<n;i++){
      if(!inEp){ if(dd[i]<=epThr&&dd[i]<0){ inEp=true; tMin=i; } }
      else { if(dd[i]<dd[tMin]) tMin=i; if(dd[i]>s.p75){ troughs.push(tMin); inEp=false; } }
    }
    const worstAnchor=worst>n*0.7?"end":"middle";
    const fmtPx=v=>Number(v).toLocaleString("en-US",v>=1000?{maximumFractionDigits:0}:{minimumFractionDigits:2,maximumFractionDigits:2});
    let todayMarks="";
    troughs.forEach(t=>{
      const x=xOf(t,n).toFixed(1), ty=yOf(dd[t]), txt=moedaT+" "+fmtPx(athTop*(1+dd[t]/100));
      const isWorst=t===worst, anchor=isWorst?worstAnchor:(t>n*0.85?"end":t<n*0.08?"start":"middle");
      if(!isWorst) todayMarks+='<circle class="dd-dot" cx="'+x+'" cy="'+ty.toFixed(1)+'" r="3.5" fill="var(--rm-red)"/>';
      todayMarks+='<text class="dd-today" x="'+x+'" y="'+(ty+(isWorst?29:16)).toFixed(1)+'" data-ty="'+ty.toFixed(1)+'" text-anchor="'+anchor+'">'+txt+'</text>';
    });
    host.innerHTML=
      '<svg class="dd-chart" viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="none">'+
      '<defs><linearGradient id="ddg" x1="0" y1="'+yZero+'" x2="0" y2="'+yOf(domLo)+'" gradientUnits="userSpaceOnUse">'+
        '<stop offset="0" stop-color="var(--rm-red)" stop-opacity="0.05"/>'+
        '<stop offset="1" stop-color="var(--rm-red)" stop-opacity="0.45"/></linearGradient></defs>'+
      grid+xl+
      '<path d="'+area+'" fill="url(#ddg)"/>'+
      '<line class="dd-zero" x1="'+PADL+'" x2="'+(W-PADR)+'" y1="'+yZero+'" y2="'+yZero+'"/>'+pct+
      '<path class="dd-ln" d="'+line+'" style="stroke-dasharray:'+L+';stroke-dashoffset:'+L+';animation:ddDraw 1s ease-out forwards"/>'+
      '<circle class="dd-dot" cx="'+wx+'" cy="'+wy+'" r="4.5" fill="var(--rm-red)"/>'+
      '<text class="dd-mklbl" x="'+wx+'" y="'+(+wy+16)+'" fill="var(--rm-red)" text-anchor="'+worstAnchor+'">Worst '+fmtPct(minv)+' · '+s.mdd+'</text>'+
      todayMarks+
      '<circle class="dd-dot" cx="'+cx+'" cy="'+cy+'" r="4" fill="var(--rm-yellow)"/>'+
      '<line class="dd-cross" id="ddC" y1="'+PADT+'" y2="'+(H-PADB)+'" style="opacity:0"/>'+
      '<circle class="dd-hov" id="ddH" r="4.5" style="opacity:0"/>'+
      '<text class="dd-hov-date" id="ddD" y="'+(H-21)+'" text-anchor="middle" style="opacity:0"></text>'+
      '<rect id="ddHit" x="'+PADL+'" y="0" width="'+(W-PADL-PADR)+'" height="'+H+'" fill="transparent" style="cursor:crosshair"/>'+
      '</svg>'+ddLegend(a,s);
    layoutLabels(host, PADT+12, H-PADB+12);
    const svg=host.querySelector("svg"), hit=host.querySelector("#ddHit");
    const cross=host.querySelector("#ddC"), hov=host.querySelector("#ddH"), dateLabel=host.querySelector("#ddD");
    /* "same DD today": the hovered drawdown applied to the current ATH (as in the percentile legend) */
    const athNow=Math.max.apply(null,a.p), moeda=a.moeda||"";
    hit.addEventListener("pointermove",ev=>{
      const r=svg.getBoundingClientRect(); const vx=(ev.clientX-r.left)/r.width*W;
      let i=Math.round((vx-PADL)/(W-PADL-PADR)*(n-1)); i=Math.max(0,Math.min(n-1,i));
      const px=xOf(i,n), py=yOf(dd[i]);
      cross.setAttribute("x1",px); cross.setAttribute("x2",px); cross.style.opacity=1;
      hov.setAttribute("cx",px); hov.setAttribute("cy",py); hov.style.opacity=1;
      const d=dateAt(baseMs,i);
      dateLabel.textContent=monthYear(d);
      dateLabel.setAttribute("x",px);
      dateLabel.setAttribute("text-anchor",px<PADL+42?"start":px>W-PADR-42?"end":"middle");
      dateLabel.style.opacity=1;
      const eq=athNow*(1+dd[i]/100);
      tip.innerHTML='<span class="td">'+d.toLocaleDateString("en-GB")+'</span>'+
        '<div class="tr"><span>Price</span><b>'+moeda+' '+fmtNum(a.p[i])+'</b></div>'+
        '<div class="tr"><span>DD</span><b class="'+(dd[i]<0?"neg":"")+'">'+fmtPct(dd[i])+'</b></div>'+
        (athNow>0
          ? '<div class="tr tr-sep"><span>Same DD today</span><b>'+moeda+' '+fmtNum(eq)+'</b></div>'
          : '');
      /* anchor the mini card to the hover dot (viewBox -> screen; preserveAspectRatio=none) */
      const sx=r.left+px/W*r.width, sy=r.top+py/H*r.height;
      const tw=tip.offsetWidth||120, th=tip.offsetHeight||56;
      let tx=sx+12, ty=sy-th-10;
      if(tx+tw>window.innerWidth-8) tx=sx-tw-12;
      tx=Math.max(8,Math.min(tx,window.innerWidth-tw-8)); /* narrow screens: keep it fully visible */
      if(ty<8) ty=sy+12;
      tip.style.opacity=1; tip.style.left=tx+"px"; tip.style.top=ty+"px";
      if(window._ddSync) window._ddSync(i);
    });
    hit.addEventListener("pointerleave",()=>{ cross.style.opacity=0; hov.style.opacity=0; dateLabel.style.opacity=0; tip.style.opacity=0;
      if(window._ddSync) window._ddSync(-1); });
  }

  /* Worst + today's-price labels, in drawing order: each label takes the first spot where its real
     box clashes with no label already placed and stays inside the plot. It tries below its dot
     (stepping down), then above it (stepping up), each centred, then shifted right and left.
     If nothing fits it keeps its first spot. */
  function layoutLabels(host,yMin,yMax){
    const placed=[];
    const clash=b=>placed.some(p=>b.x<p.x+p.width+2&&p.x<b.x+b.width+2&&b.y<p.y+p.height&&p.y<b.y+b.height);
    const inside=b=>b.x>=PADL-2&&b.x+b.width<=W-PADR+2;
    host.querySelectorAll(".dd-mklbl, .dd-today").forEach(el=>{
      const x0=+el.getAttribute("x"), y0=+el.getAttribute("y"), a0=el.getAttribute("text-anchor");
      const ys=[y0,y0+13,y0+26,y0+39,y0+52];
      if(el.dataset.ty){ const ty=+el.dataset.ty; ys.push(ty-9,ty-22,ty-35,ty-48); }
      const spots=[];
      ys.forEach(y=>{ if(y>=yMin&&y<=yMax) spots.push([y,a0,x0],[y,"start",x0+6],[y,"end",x0-6]); });
      let done=false;
      for(const sp of spots){
        el.setAttribute("y",sp[0].toFixed(1)); el.setAttribute("text-anchor",sp[1]); el.setAttribute("x",sp[2].toFixed(1));
        const bb=el.getBBox();
        if(!clash(bb)&&inside(bb)){ placed.push(bb); done=true; break; }
      }
      if(!done){ el.setAttribute("y",y0.toFixed(1)); el.setAttribute("text-anchor",a0); el.setAttribute("x",x0.toFixed(1)); placed.push(el.getBBox()); }
    });
  }

  /* ---- percentile legend: drawdown level -> implied price from the current ATH ---- */
  function ddLegend(a,s){
    const p=a.p, athNow=Math.max.apply(null,p), last=p[p.length-1], moeda=a.moeda||"";
    if(!(athNow>0)||!(last>0)) return "";
    const items=[["P75","--rm-blue",s.p75],["P90","--rm-yellow",s.p90],["P95","--rm-red",s.p95]]
      .filter(x=>x[2]!=null&&isFinite(x[2])).map(x=>{
        const px=athNow*(1+x[2]/100), dist=(px/last-1)*100;
        return '<div class="dd-leg-it" style="--lc:var('+x[1]+')">'+
          '<span class="sw"></span><span class="lb">'+x[0]+' '+fmtPct(x[2])+'</span>'+
          '<span class="px">'+moeda+' '+fmtNum(px)+'</span>'+
          '<span class="ds">('+fmtPct(dist)+')</span></div>';
      }).join("");
    return items?'<div class="dd-leg">'+items+'</div>':"";
  }

  /* ---- price + ATH sparkline (log) ---- */
  function drawSpark(host,p,ath,baseMs,n){
    const H=124, PADT=10, PADB=18;
    const lp=p.map(Math.log), la=ath.map(Math.log);
    const lo=Math.min.apply(null,lp), hi=Math.max.apply(null,la), pad=(hi-lo)*0.06||0.1;
    const yOf=v=> PADT + (hi+pad-Math.log(v))/((hi+pad)-(lo-pad))*(H-PADT-PADB);
    const mk=arr=>arr.map((v,i)=>(i?"L":"M")+xOf(i,n).toFixed(1)+" "+yOf(v).toFixed(2)).join(" ");
    let xl=""; yearTicks(baseMs,n).forEach(t=>{ const x=xOf(t.i,n).toFixed(1);
      xl+='<text class="dd-ax" x="'+x+'" y="'+(H-4)+'" text-anchor="middle">'+t.y+'</text>'; });
    const fill="M"+ath.map((v,i)=>xOf(i,n).toFixed(1)+" "+yOf(v).toFixed(2)).join(" L")+
               " L"+p.map((v,i)=>xOf(i,n).toFixed(1)+" "+yOf(v).toFixed(2)).reverse().join(" L")+" Z";
    host.innerHTML=
      '<svg class="dd-chart" viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="none">'+
      '<defs><linearGradient id="ddsp" x1="0" y1="0" x2="0" y2="1">'+
        '<stop offset="0" stop-color="var(--rm-cyan)" stop-opacity=".14"/>'+
        '<stop offset="1" stop-color="var(--rm-cyan)" stop-opacity="0"/></linearGradient></defs>'+
      xl+'<path d="'+fill+'" fill="url(#ddsp)"/>'+
      '<path class="dd-al" d="'+mk(ath)+'"/><path class="dd-pl" d="'+mk(p)+'"/>'+
      '<line class="dd-cross" id="spC" y1="'+PADT+'" y2="'+(H-PADB)+'" style="opacity:0"/>'+
      '<circle class="dd-hov" id="spH" r="3.6" fill="var(--rm-cyan)" style="opacity:0"/>'+
      '</svg>';
    const cross=host.querySelector("#spC"), hov=host.querySelector("#spH");
    window._ddSync=i=>{ if(i<0){cross.style.opacity=0;hov.style.opacity=0;return;}
      const px=xOf(i,n); cross.setAttribute("x1",px);cross.setAttribute("x2",px);cross.style.opacity=1;
      hov.setAttribute("cx",px);hov.setAttribute("cy",yOf(p[i]));hov.style.opacity=1; };
  }

  /* ---- delegated icon click (capture: beat the row-expand handler) ---- */
  document.addEventListener("click",function(e){
    const b=e.target.closest && e.target.closest(".dd-ico");
    if(!b) return;
    e.stopPropagation(); e.preventDefault();
    open(b.getAttribute("data-dd"));
  }, true);
  document.addEventListener("keydown",function(e){
    if((e.key==="Enter"||e.key===" ") && document.activeElement && document.activeElement.classList.contains("dd-ico")){
      e.preventDefault(); e.stopPropagation(); open(document.activeElement.getAttribute("data-dd"));
    }
  }, true);
})();
"""


# ==============================================================
# SIGNAL CHANGES ("What changed") — daily per-asset signal history
# ==============================================================
SIGNAL_CHANGES_CSS = """
/* ===== SIGNAL CHANGES (What changed) + WATCH-ZONE + SIGNAL TIMELINE ===== */
.research-v2.profile-field-v3 #changes{scroll-margin-top:calc(var(--chrome-h,120px) + 12px)}
.research-v2 .wc-section{padding-top:24px;padding-bottom:0}
.research-v2 .wc-card{min-height:0}
/* three cards side by side on wide screens; Near Trigger drops full-width at the
   2-col breakpoint, everything stacks below 980px (inherits desk-highlights 1fr) */
@media(min-width:1301px){.research-v2 .wc-section{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(min-width:981px) and (max-width:1300px){
  .research-v2 .wc-section{grid-template-columns:repeat(2,minmax(0,1fr))}
  .research-v2 .wc-card.wc-neartrigger{grid-column:1/-1}
}
.research-v2 .wc-card.wc-today h2{color:var(--rm-cyan)}
.research-v2 .wc-card.wc-week h2{color:var(--rm-blue)}
.research-v2 .wc-card.wc-neartrigger h2{color:var(--rm-yellow)}
.research-v2.profile-field-v3 .wc-card.wc-today::before{background:linear-gradient(90deg,var(--rm-cyan),transparent 80%)}
.research-v2.profile-field-v3 .wc-card.wc-week::before{background:linear-gradient(90deg,var(--rm-blue),transparent 80%)}
.research-v2.profile-field-v3 .wc-card.wc-neartrigger::before{background:linear-gradient(90deg,var(--rm-yellow),transparent 80%)}
.research-v2 .wc-row{grid-template-columns:44px minmax(0,1fr) minmax(108px,auto)}
.research-v2 .wc-row .highlight-rank{width:auto;min-width:38px;padding:0 7px;justify-self:start}
.research-v2.profile-field-v3 .wc-today .highlight-rank{color:var(--rm-cyan);border-color:rgba(38,208,232,.28);background:rgba(38,208,232,.08)}
.research-v2.profile-field-v3 .wc-week .highlight-rank{color:var(--rm-blue);border-color:rgba(122,162,255,.28);background:rgba(122,162,255,.08)}
.research-v2.profile-field-v3 .wc-neartrigger .highlight-rank{color:var(--rm-yellow);border-color:rgba(245,195,75,.32);background:rgba(245,195,75,.09)}
.research-v2 .wc-transition{display:flex;align-items:center;gap:5px;justify-content:flex-end;flex-wrap:nowrap}
.research-v2 .wc-transition .signal-badge{font-size:.58rem;padding:3px 7px}
.research-v2 .wc-transition .signal-badge:first-child{opacity:.55;filter:saturate(.6)}
.research-v2 .wc-arr{color:var(--rm-dim);font-weight:800;font-family:var(--mono);margin:0 -1px}
.research-v2 .wc-since{color:var(--rm-dim)}
/* ticker + name mirror Top Opportunities; market stays in the metadata line */
.research-v2 .wc-row .highlight-title .tk-badge{flex:0 0 auto}
.research-v2 .wc-row .highlight-title .highlight-name{flex:1 1 auto;min-width:0}
.research-v2 .wc-row .highlight-meta{flex-wrap:wrap}
.research-v2 .nt-dist{font-weight:800;font-size:.76rem;white-space:nowrap}
.research-v2 .nt-dist.nt-buy{color:var(--rm-green)}
.research-v2 .nt-dist.nt-sell{color:var(--rm-red)}
.research-v2 .wc-empty{padding:16px 2px;color:var(--rm-muted);font-size:.85rem}
.research-v2 .wc-foot{margin-top:10px;padding-top:10px;border-top:1px solid var(--rm-line-soft);color:var(--rm-dim);font-size:.68rem;line-height:1.45}
/* fixed equal-height lists with internal scroll + bottom fade when more remains */
.research-v2 .wc-scrollwrap{position:relative}
.research-v2 .wc-scrollwrap .highlight-list{display:block;height:432px;overflow-y:auto;padding-right:8px;scrollbar-width:thin;scrollbar-color:var(--rm-line) transparent}
.research-v2 .wc-scrollwrap .highlight-list::-webkit-scrollbar{width:8px}
.research-v2 .wc-scrollwrap .highlight-list::-webkit-scrollbar-track{background:transparent}
.research-v2 .wc-scrollwrap .highlight-list::-webkit-scrollbar-thumb{background:var(--rm-line);border-radius:8px}
.research-v2 .wc-scrollwrap .highlight-list::-webkit-scrollbar-thumb:hover{background:var(--rm-dim)}
.research-v2 .wc-scrollwrap::after{content:"";position:absolute;left:0;right:8px;bottom:0;height:46px;border-radius:0 0 8px 8px;background:linear-gradient(180deg,transparent,var(--rm-surface) 86%);pointer-events:none;opacity:0;transition:opacity .2s}
.research-v2 .wc-scrollwrap.has-more::after{opacity:1}
/* clickable locate rows (Signal Changes + Watch-zone + Top Opportunities/Risks) */
.research-v2 .highlight-row[data-goto]{cursor:pointer}
.research-v2 .wc-flash td{background:rgba(38,208,232,.16)!important}
.research-v2.profile-field-v3 .wc-today .highlight-row:hover::before{background:var(--rm-cyan)}
.research-v2.profile-field-v3 .wc-week .highlight-row:hover::before{background:var(--rm-blue)}
.research-v2.profile-field-v3 .wc-neartrigger .highlight-row:hover::before{background:var(--rm-yellow)}
/* --- signal timeline inside the expanded asset row --- */
.research-v2 .wc-tl{display:inline-flex;align-items:center;gap:3px}
.research-v2 .wc-tl-cell{width:11px;height:11px;border-radius:3px;background:var(--rm-surface-3);border:1px solid var(--rm-line-soft)}
.research-v2 .wc-tl-cell.s-ub{background:var(--rm-green);border-color:var(--rm-green);box-shadow:0 0 6px rgba(46,230,166,.5)}
.research-v2 .wc-tl-cell.s-b{background:rgba(46,230,166,.55);border-color:rgba(46,230,166,.7)}
.research-v2 .wc-tl-cell.s-n{background:rgba(122,162,255,.28);border-color:rgba(122,162,255,.34)}
.research-v2 .wc-tl-cell.s-s{background:rgba(255,100,114,.6);border-color:rgba(255,100,114,.75)}
.research-v2 .wc-tl-cell:last-child{outline:1.5px solid var(--rm-text);outline-offset:1px}
@media (max-width:980px){.research-v2 .wc-transition{justify-content:flex-start}}
@media (max-width:560px){
  .research-v2 #changes .highlight-head{
    align-items:flex-start;
    flex-wrap:wrap;
    gap:7px 10px;
  }
  .research-v2 #changes .highlight-head h2{
    flex:1 1 100%;
    line-height:1.18;
  }
  .research-v2 #changes .highlight-head span{
    white-space:normal;
    text-align:left;
  }
  .research-v2 .wc-row{
    grid-template-columns:38px minmax(0,1fr);
    align-items:start;
    gap:8px 10px;
  }
  .research-v2 .wc-row .highlight-signal{
    grid-column:2;
    grid-row:2;
    justify-content:flex-start;
    min-width:0;
    margin-top:1px;
  }
  .research-v2 .wc-row .highlight-name{
    white-space:normal;
    display:-webkit-box;
    -webkit-line-clamp:2;
    -webkit-box-orient:vertical;
    line-height:1.25;
  }
  .research-v2 .wc-row .highlight-meta{gap:5px}
  .research-v2 .wc-transition{flex-wrap:wrap}
  .research-v2 .nt-dist{white-space:normal;line-height:1.25}
}
"""

SIGNAL_CHANGES_SCRIPT = r"""
(function(){
  "use strict";

  /* ---- click any [data-goto] row (Signal Changes, Top Opportunities,
     Top Risks) -> scroll to the asset in the RSI Matrix and flash it ---- */
  document.addEventListener('click', function(e){
    var el = e.target.closest && e.target.closest('[data-goto]');
    if(!el) return;
    if(e.target.closest('a')) return;
    var tk = (el.getAttribute('data-goto')||'').toLowerCase();
    var target = null, fallback = null;
    document.querySelectorAll('.asset-row').forEach(function(row){
      if((row.dataset.ticker||'') !== tk) return;
      if(!fallback) fallback = row;
      if(!target && !row.hidden) target = row;
    });
    target = target || fallback;
    if(!target) return;
    target.scrollIntoView({behavior:'smooth', block:'center'});
    target.classList.add('wc-flash');
    setTimeout(function(){ target.classList.remove('wc-flash'); }, 1800);
  });

  /* ---- daily signal timeline inside the expanded row detail ----
     window.SIGNAL_HISTORY = { TICKER: [["YYYY-MM-DD","Signal"], ...] } */
  var HIST = window.SIGNAL_HISTORY || {};
  var TL_DAYS = 14;
  var CLS = {UltraBuy:'s-ub', Buy:'s-b', Neutral:'s-n', Sell:'s-s'};
  function injectTimeline(row){
    var d = row._detail;
    if(!d || d.querySelector('.wc-detail')) return;
    var tkEl = row.querySelector('.tk-badge');
    var seq = HIST[tkEl ? tkEl.textContent.trim() : ''];
    if(!seq || !seq.length) return;
    var cells = '';
    var shown = seq.slice(-TL_DAYS);
    for(var i = shown.length; i < TL_DAYS; i++)
      cells += '<span class="wc-tl-cell" title="no data"></span>';
    shown.forEach(function(p){
      cells += '<span class="wc-tl-cell '+(CLS[p[1]]||'')+'" title="'+p[0]+' &middot; '+p[1]+'"></span>';
    });
    var wrap = document.createElement('span');
    wrap.className = 'detail-item wc-detail';
    wrap.innerHTML = '<span class="k">Signal &middot; last '+TL_DAYS+'d</span>'
                   + '<span class="v wc-tl">'+cells+'</span>';
    var inner = d.querySelector('.detail-inner');
    if(inner) inner.insertBefore(wrap, inner.querySelector('.detail-links'));
  }
  /* runs after the row's own expand handler (document bubble phase) */
  document.addEventListener('click', function(e){
    var row = e.target.closest && e.target.closest('.asset-row');
    if(row && row.classList.contains('expanded')) injectTimeline(row);
  });

  /* ---- fixed-height card lists: toggle the bottom fade while more remains ---- */
  document.querySelectorAll('#changes .wc-scrollwrap').forEach(function(wrap){
    var list = wrap.querySelector('.highlight-list');
    if(!list) return;
    function sync(){
      var more = list.scrollHeight - list.scrollTop - list.clientHeight > 4;
      wrap.classList.toggle('has-more', more);
    }
    list.addEventListener('scroll', sync, {passive:true});
    window.addEventListener('resize', sync, {passive:true});
    sync();
  });
})();
"""


DATA_CONTRACT_CSS = r"""
/* ===== DATA CONTRACT ===== */
.research-v2.profile-field-v3 .data-contract-board{
  max-width:1320px;margin:20px auto 0;padding:0 clamp(16px,3vw,34px);
}
.research-v2.profile-field-v3 .dq-shell{
  overflow:hidden;border:1px solid var(--rm-line);border-radius:var(--radius);
  background:linear-gradient(165deg,var(--rm-surface) 0%,var(--rm-surface-2) 100%);
}
.research-v2.profile-field-v3 .dq-head{
  display:grid;grid-template-columns:minmax(0,1fr) auto;gap:18px;align-items:start;
  padding:22px;border-bottom:1px solid var(--rm-line-soft);
}
.research-v2.profile-field-v3 .dq-head h2{margin:6px 0;font-size:1.05rem;line-height:1.2}
.research-v2.profile-field-v3 .dq-head p{max-width:790px;color:var(--rm-muted);font-size:.82rem}
.research-v2.profile-field-v3 .dq-verdict{
  min-width:210px;padding:12px 14px;border:1px solid rgba(53,208,143,.32);
  border-radius:var(--radius-sm);background:rgba(53,208,143,.07);text-align:right;
}
.research-v2.profile-field-v3 .dq-verdict.is-warn{
  border-color:rgba(241,188,75,.35);background:rgba(241,188,75,.08);
}
.research-v2.profile-field-v3 .dq-verdict.is-error{
  border-color:rgba(240,111,104,.38);background:rgba(240,111,104,.08);
}
.research-v2.profile-field-v3 .dq-verdict span{
  display:block;color:var(--rm-green);font-family:var(--mono);font-size:.64rem;
  font-weight:800;text-transform:uppercase;
}
.research-v2.profile-field-v3 .dq-verdict.is-warn span{color:var(--rm-yellow)}
.research-v2.profile-field-v3 .dq-verdict.is-error span{color:var(--rm-red)}
.research-v2.profile-field-v3 .dq-verdict strong{display:block;margin-top:4px;font-size:.9rem}
.research-v2.profile-field-v3 .dq-stats{
  display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:1px;background:var(--rm-line-soft);
}
.research-v2.profile-field-v3 .dq-stat{padding:14px 16px;background:rgba(7,9,11,.26)}
.research-v2.profile-field-v3 .dq-stat strong{
  display:block;color:var(--rm-text);font-family:var(--mono);font-size:1.25rem;line-height:1;
}
.research-v2.profile-field-v3 .dq-stat span{
  display:block;margin-top:6px;color:var(--rm-dim);font-size:.66rem;font-weight:800;text-transform:uppercase;
}
.research-v2.profile-field-v3 .dq-stat.is-ok strong{color:var(--rm-green)}
.research-v2.profile-field-v3 .dq-stat.is-info strong{color:var(--rm-cyan)}
.research-v2.profile-field-v3 .dq-stat.is-warn strong{color:var(--rm-yellow)}
.research-v2.profile-field-v3 .dq-stat.is-error strong{color:var(--rm-red)}
.research-v2.profile-field-v3 .dq-grid{
  display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;padding:18px 22px 8px;
}
.research-v2.profile-field-v3 .dq-card{
  padding:14px;border:1px solid var(--rm-line-soft);border-radius:var(--radius-sm);background:rgba(7,9,11,.22);
}
.research-v2.profile-field-v3 .dq-card.is-error{border-color:rgba(240,111,104,.42);background:rgba(240,111,104,.06)}
.research-v2.profile-field-v3 .dq-card.is-warn{border-color:rgba(241,188,75,.38);background:rgba(241,188,75,.055)}
.research-v2.profile-field-v3 .dq-card.is-info{border-color:rgba(67,215,232,.28);background:rgba(67,215,232,.045)}
.research-v2.profile-field-v3 .dq-card-top{
  display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px;
}
.research-v2.profile-field-v3 .dq-card h3{margin:0;font-size:.84rem}
.research-v2.profile-field-v3 .dq-card p{color:var(--rm-muted);font-size:.76rem;line-height:1.45}
.research-v2.profile-field-v3 .dq-card dl{
  display:grid;grid-template-columns:auto 1fr;gap:6px 12px;margin-top:12px;font-size:.72rem;
}
.research-v2.profile-field-v3 .dq-card dt{color:var(--rm-dim);font-weight:800;text-transform:uppercase}
.research-v2.profile-field-v3 .dq-card dd{color:var(--rm-text);font-family:var(--mono);text-align:right}
.research-v2.profile-field-v3 .dq-chip{
  display:inline-flex;align-items:center;justify-content:center;min-height:20px;padding:3px 8px;
  border-radius:999px;font-family:var(--mono);font-size:.58rem;font-weight:800;text-transform:uppercase;white-space:nowrap;
}
.research-v2.profile-field-v3 .dq-chip.ok{color:var(--rm-green);background:rgba(53,208,143,.12);border:1px solid rgba(53,208,143,.28)}
.research-v2.profile-field-v3 .dq-chip.info{color:var(--rm-cyan);background:rgba(67,215,232,.10);border:1px solid rgba(67,215,232,.25)}
.research-v2.profile-field-v3 .dq-chip.warn{color:var(--rm-yellow);background:rgba(241,188,75,.11);border:1px solid rgba(241,188,75,.32)}
.research-v2.profile-field-v3 .dq-chip.error{color:var(--rm-red);background:rgba(240,111,104,.11);border:1px solid rgba(240,111,104,.34)}
.research-v2.profile-field-v3 .dq-table-wrap{
  margin:12px 22px 22px;border:1px solid var(--rm-line-soft);border-radius:var(--radius-sm);overflow:auto;
}
.research-v2.profile-field-v3 .dq-table{width:100%;min-width:1160px;border-collapse:collapse;font-size:.74rem}
.research-v2.profile-field-v3 .dq-table th,.research-v2.profile-field-v3 .dq-table td{
  padding:10px 12px;border-bottom:1px solid var(--rm-line-soft);text-align:left;vertical-align:top;
}
.research-v2.profile-field-v3 .dq-table th{
  position:sticky;top:0;z-index:1;color:var(--rm-dim);background:var(--rm-surface-2);
  font-size:.62rem;font-weight:900;text-transform:uppercase;
}
.research-v2.profile-field-v3 .dq-table tr:last-child td{border-bottom:none}
.research-v2.profile-field-v3 .dq-table code{color:var(--rm-text);font-family:var(--mono);font-weight:800}
.research-v2.profile-field-v3 .dq-muted{color:var(--rm-muted)}
.research-v2.profile-field-v3 .dq-action{
  border:1px solid var(--rm-line);border-radius:999px;background:rgba(67,215,232,.06);
  color:var(--rm-cyan);cursor:pointer;font-size:.66rem;font-weight:800;padding:5px 9px;text-transform:uppercase;
}
.research-v2.profile-field-v3 .dq-action:hover{border-color:rgba(67,215,232,.5);background:rgba(67,215,232,.12)}
.research-v2.profile-field-v3 .asset-row.dq-focus td{animation:dqPulse 1.6s ease}
body.research-v2.profile-field-v3:not(.data-contract-open) .data-contract-board{display:none}
body.research-v2.profile-field-v3.data-contract-open .executive-board,
body.research-v2.profile-field-v3.data-contract-open .kpi-strip,
body.research-v2.profile-field-v3.data-contract-open .desk-highlights,
body.research-v2.profile-field-v3.data-contract-open .main,
body.research-v2.profile-field-v3.data-contract-open .footer{display:none!important}
body.research-v2.profile-field-v3.data-contract-open .data-contract-board{
  display:block;min-height:calc(100vh - var(--chrome-h,118px));padding-top:28px;padding-bottom:42px;
}
@keyframes dqPulse{
  0%,100%{box-shadow:none}25%{box-shadow:inset 0 0 0 999px rgba(67,215,232,.055)}
}
@media(max-width:960px){
  .research-v2.profile-field-v3 .dq-head{grid-template-columns:1fr}
  .research-v2.profile-field-v3 .dq-verdict{text-align:left}
  .research-v2.profile-field-v3 .dq-stats{grid-template-columns:repeat(3,minmax(0,1fr))}
  .research-v2.profile-field-v3 .dq-grid{grid-template-columns:1fr}
}
@media(max-width:560px){
  .research-v2.profile-field-v3 .dq-stats{grid-template-columns:repeat(2,minmax(0,1fr))}
  .research-v2.profile-field-v3 .dq-head,.research-v2.profile-field-v3 .dq-grid{padding-left:14px;padding-right:14px}
  .research-v2.profile-field-v3 .dq-table-wrap{margin-left:14px;margin-right:14px}
}
"""


DATA_CONTRACT_SCRIPT = r"""
(function(){
  "use strict";
  var contractTab = document.querySelector('[data-contract-tab]');
  var navLinks = Array.prototype.slice.call(document.querySelectorAll('.v2nav-link'));
  var mainLinks = navLinks.filter(function(link){ return !link.hasAttribute('data-contract-tab'); });
  var search = document.getElementById('globalSearch');
  var normalPlaceholder = search ? search.getAttribute('placeholder') : '';

  function setActive(link){
    navLinks.forEach(function(item){ item.classList.toggle('active', item === link); });
  }
  function filterContract(){
    if(!search || !document.body.classList.contains('data-contract-open')) return;
    var query = search.value.trim().toLowerCase();
    document.querySelectorAll('.dq-asset-row').forEach(function(row){
      row.hidden = Boolean(query) && (row.getAttribute('data-search') || '').indexOf(query) === -1;
    });
  }
  function openContract(){
    document.body.classList.add('data-contract-open');
    if(contractTab) setActive(contractTab);
    if(search) search.setAttribute('placeholder', 'Search ticker, source, or data alert');
    filterContract();
    window.scrollTo({top:0,behavior:'smooth'});
  }
  function closeContract(){
    document.body.classList.remove('data-contract-open');
    if(search) search.setAttribute('placeholder', normalPlaceholder);
  }
  if(contractTab){
    contractTab.addEventListener('click', function(event){ event.preventDefault();openContract(); });
  }
  mainLinks.forEach(function(link){ link.addEventListener('click', closeContract); });
  if(search) search.addEventListener('input', filterContract);

  document.querySelectorAll('[data-dq-goto]').forEach(function(button){
    button.addEventListener('click', function(){
      var ticker = (button.getAttribute('data-dq-goto') || '').toLowerCase();
      var row = Array.prototype.find.call(document.querySelectorAll('.asset-row'), function(item){
        return (item.getAttribute('data-ticker') || '').toLowerCase() === ticker;
      });
      if(!row) return;
      closeContract();
      var matrixLink = document.querySelector('.v2nav-link[href="#matrix"]');
      if(matrixLink) setActive(matrixLink);
      window.setTimeout(function(){
        row.scrollIntoView({behavior:'smooth',block:'center'});
        row.classList.add('dq-focus');
        window.setTimeout(function(){ row.classList.remove('dq-focus'); },1800);
      },80);
    });
  });
})();
"""


BACKTEST_RESULTS_CSS = r"""
/* ===== BACKTEST RESULTS (consolidated ranking board) ===== */
.research-v2.profile-field-v3 .backtest-board{
  max-width:1380px;margin:20px auto 0;padding:0 clamp(16px,3vw,34px);
}
body.research-v2.profile-field-v3:not(.backtest-open) .backtest-board{display:none}
body.research-v2.profile-field-v3.backtest-open .executive-board,
body.research-v2.profile-field-v3.backtest-open .kpi-strip,
body.research-v2.profile-field-v3.backtest-open .desk-highlights,
body.research-v2.profile-field-v3.backtest-open .main,
body.research-v2.profile-field-v3.backtest-open .footer{display:none!important}
body.research-v2.profile-field-v3.backtest-open .backtest-board{
  display:block;min-height:calc(100vh - var(--chrome-h,118px));padding-top:28px;padding-bottom:42px;
}
.research-v2.profile-field-v3 .btb-stats{grid-template-columns:repeat(5,minmax(0,1fr))}
.research-v2.profile-field-v3 .btb-stats .dq-stat strong{font-size:1.35rem}
@media(max-width:1200px){
  .research-v2.profile-field-v3 .btb-stats{grid-template-columns:repeat(4,minmax(0,1fr))}
}
@media(max-width:960px){
  .research-v2.profile-field-v3 .btb-stats{grid-template-columns:repeat(2,minmax(0,1fr))}
}
.research-v2.profile-field-v3 .btb-kpi-sub{display:block;margin-top:5px;color:var(--rm-dim);font-size:.66rem;font-weight:700;font-style:normal}
.research-v2.profile-field-v3 .btb-filters{display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:16px 22px 0}
.research-v2.profile-field-v3 .btb-fbtn{
  border:1px solid var(--rm-line);border-radius:999px;background:transparent;color:var(--rm-muted);
  cursor:pointer;font-size:.68rem;font-weight:800;padding:6px 12px;text-transform:uppercase;
}
.research-v2.profile-field-v3 .btb-fbtn .fc{color:var(--rm-dim);font-family:var(--mono);margin-left:4px}
.research-v2.profile-field-v3 .btb-fbtn:hover{border-color:rgba(67,215,232,.4)}
.research-v2.profile-field-v3 .btb-fbtn.active{border-color:rgba(67,215,232,.5);background:rgba(67,215,232,.10);color:var(--rm-cyan)}
.research-v2.profile-field-v3 .btb-fbtn.active .fc{color:var(--rm-cyan)}
.research-v2.profile-field-v3 .btb-evidence-wrap{display:flex;align-items:center;gap:8px;margin-left:auto;white-space:nowrap}
.research-v2.profile-field-v3 .btb-evidence-wrap label{color:var(--rm-dim);font-family:var(--mono);font-size:.62rem;font-weight:800;letter-spacing:.08em;text-transform:uppercase}
.research-v2.profile-field-v3 .btb-evidence{border:1px solid var(--rm-line);border-radius:8px;background:#0c151c;color:var(--rm-text);font-size:.7rem;font-weight:700;padding:7px 9px;cursor:pointer}
.research-v2.profile-field-v3 .btb-evidence:hover{border-color:rgba(67,215,232,.4)}
.research-v2.profile-field-v3 .btb-evidence option{background:#0c151c;color:#edf4f6;font-weight:700}
.research-v2.profile-field-v3 .btb-evidence option:checked{background:rgba(67,215,232,.16);color:#fff}
.research-v2.profile-field-v3 .btb-table{min-width:1160px}
.research-v2.profile-field-v3 .btb-table th,.research-v2.profile-field-v3 .btb-table td{padding-left:9px;padding-right:9px}
.research-v2.profile-field-v3 .btb-table th:last-child,.research-v2.profile-field-v3 .btb-table td:last-child{width:52px;text-align:center;padding-right:14px}
.research-v2.profile-field-v3 .btb-table th:nth-child(5),.research-v2.profile-field-v3 .btb-table td:nth-child(5),
.research-v2.profile-field-v3 .btb-table th:nth-child(10),.research-v2.profile-field-v3 .btb-table td:nth-child(10){border-left:1px solid var(--rm-line-soft)}
.research-v2.profile-field-v3 .btb-table th[data-sort]{cursor:pointer;user-select:none;white-space:nowrap}
.research-v2.profile-field-v3 .btb-table th[data-sort]:hover{color:var(--rm-text)}
.research-v2.profile-field-v3 .btb-table th[data-sort]::after{content:"\2195";margin-left:5px;opacity:.35}
.research-v2.profile-field-v3 .btb-table th.is-desc::after{content:"\2193";color:var(--rm-cyan);opacity:1}
.research-v2.profile-field-v3 .btb-table th.is-asc::after{content:"\2191";color:var(--rm-cyan);opacity:1}
.research-v2.profile-field-v3 .btb-table td{vertical-align:middle}
.research-v2.profile-field-v3 .btb-row{cursor:pointer}
.research-v2.profile-field-v3 .btb-row:hover td{background:rgba(67,215,232,.035)}
.research-v2.profile-field-v3 .btb-rank{font-family:var(--mono);font-size:.8rem;font-weight:800;color:var(--rm-dim);white-space:nowrap}
.research-v2.profile-field-v3 .btb-row.is-top .btb-rank{color:var(--rm-cyan)}
.research-v2.profile-field-v3 .btb-asset{min-width:170px}
.research-v2.profile-field-v3 .btb-asset b{display:block;color:var(--rm-text);font-size:.84rem;line-height:1.25}
.research-v2.profile-field-v3 .btb-num{
  font-family:var(--mono);font-size:.86rem;font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap;color:var(--rm-text);
}
.research-v2.profile-field-v3 .btb-num.pos{color:var(--rm-green)}
.research-v2.profile-field-v3 .btb-num.neg{color:var(--rm-red)}
.research-v2.profile-field-v3 .btb-num.warn{color:var(--rm-yellow)}
.research-v2.profile-field-v3 .btb-num.na{color:var(--rm-dim);font-weight:600}
.research-v2.profile-field-v3 .btb-sub{display:block;margin-top:3px;color:var(--rm-dim);font-size:.64rem;font-weight:700;white-space:nowrap}
.research-v2.profile-field-v3 .btb-fresh{display:inline-block;margin-left:7px;padding:2px 7px;border-radius:999px;background:rgba(67,215,232,.14);border:1px solid rgba(67,215,232,.3);color:var(--rm-cyan);font-family:var(--mono);font-size:.62rem;font-weight:800;text-transform:uppercase;vertical-align:middle}
.research-v2.profile-field-v3 .btb-open{
  display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;padding:0;
  border:1px solid var(--rm-line);border-radius:8px;background:rgba(67,215,232,.06);color:var(--rm-cyan);cursor:pointer;
}
.research-v2.profile-field-v3 .btb-open svg{width:16px;height:16px}
.research-v2.profile-field-v3 .btb-open:hover{border-color:rgba(67,215,232,.5);background:rgba(67,215,232,.14)}
.research-v2.profile-field-v3 .btb-empty{padding:30px;text-align:center;color:var(--rm-muted)}
@media(max-width:560px){
  .research-v2.profile-field-v3 .btb-filters{padding-left:14px;padding-right:14px}
  .research-v2.profile-field-v3 .btb-evidence-wrap{margin-left:0}
}
"""


BACKTEST_RESULTS_SCRIPT = r"""
(function(){
  "use strict";
  var board=document.getElementById('backtest-results');
  var tab=document.querySelector('[data-backtest-tab]');
  if(!board||!tab)return;
  var DATA=window.DD_DATA||{};
  var navLinks=Array.prototype.slice.call(document.querySelectorAll('.v2nav-link'));
  var mainLinks=navLinks.filter(function(link){ return !link.hasAttribute('data-backtest-tab'); });
  var search=document.getElementById('globalSearch');
  var normalPlaceholder=search?search.getAttribute('placeholder'):'';
  var ICON='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19V5"/><path d="M4 19h16"/><path d="m7 15 4-4 3 2 5-6"/><path d="M16 7h3v3"/></svg>';

  var esc=function(v){return String(v==null?'':v).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];});};
  var num=function(v){return (v==null||isNaN(v))?null:Number(v);};
  var fmtPct=function(v,d){return v==null?'&mdash;':((v>0?'+':'')+v.toFixed(d==null?1:d)+'%');};
  var tone=function(v){return v==null?'na':(v>0?'pos':(v<0?'neg':''));};
  var median=function(arr){
    if(!arr.length)return null;
    var s=arr.slice().sort(function(a,b){return a-b;});
    var mid=Math.floor(s.length/2);
    return s.length%2?s[mid]:(s[mid-1]+s[mid])/2;
  };
  /* 95% Wilson lower bound of the win rate: a 100% hit on 2 trades has a
     floor of ~34%, on 10 trades ~72% — sample size becomes visible. */
  var wilson=function(wins,n){
    if(!n)return null;
    var z=1.96,p=wins/n,den=1+z*z/n;
    return 100*(p+z*z/(2*n)-z*Math.sqrt(p*(1-p)/n+z*z/(4*n*n)))/den;
  };

  var NOW=Date.now();
  var MS_DAY=86400000;

  var records=Object.keys(DATA).map(function(key){
    var a=DATA[key],bt=a.bt||{};
    var base=bt.base_12m||null;
    var avg1=num(bt.avg_return_1y);
    var entries=bt.entries||[];
    var yearsV=num(a.years);
    var ret1list=[],ret2list=[],maeClosedList=[],closed1=[],recent12=0,lastMs=null;
    entries.forEach(function(e){
      var r=num(e.return_1y);
      if(r!=null)ret1list.push(r);
      var r2=num(e.return_2y);
      if(r2!=null)ret2list.push(r2);
      if(e.complete_1y){
        if(r!=null)closed1.push(r);
        var m=num(e.mae_1y);if(m!=null)maeClosedList.push(m);
      }
      var ms=Date.parse((e.entry_date||(e.entry+'-01'))+'T00:00:00');
      if(!isNaN(ms)){
        if(NOW-ms<=365*MS_DAY)recent12++;
        if(lastMs==null||ms>lastMs)lastMs=ms;
      }
    });
    var medClosed1=median(closed1);
    /* Median-based edge: robust to the hypergrowth outliers that made the
       average edge absurd for young crypto (SOL avg edge -830pp vs med +366pp). */
    var edge=(medClosed1!=null&&base&&base.med!=null)?Math.round((medClosed1-base.med)*10)/10:null;
    var hitN=bt.positive_count_1y||0,hitD=bt.completed_1y||0;
    return {
      key:key,name:String(a.name||key),tk:String(a.tk||key),grupo:String(a.grupo||''),
      years:yearsV,rate:(yearsV&&yearsV>0)?(bt.count||0)/yearsV:null,
      threshold:(bt.threshold==null?null:bt.threshold),
      mcap:(bt.monthly_cap==null?null:bt.monthly_cap),
      count:bt.count||0,ret1list:ret1list,ret2list:ret2list,maeClosedList:maeClosedList,recent12:recent12,
      fresh:(lastMs!=null&&(NOW-lastMs)<=183*MS_DAY),
      hit:num(bt.positive_rate_1y),hitN:hitN,hitD:hitD,
      hit2:num(bt.positive_rate_2y),hit2N:bt.positive_count_2y||0,hit2D:bt.completed_2y||0,
      conf:wilson(hitN,hitD),
      avg1:avg1,med1:num(bt.med_return_1y),
      avg2:num(bt.avg_return_2y),med2:num(bt.med_return_2y),avg3:num(bt.avg_return_3y),
      rc1:bt.return_count_1y||0,rc2:bt.return_count_2y||0,rc3:bt.return_count_3y||0,
      cd1:bt.completed_1y||0,cd2:bt.completed_2y||0,cd3:bt.completed_3y||0,
      mae:num(bt.avg_mae_1y),edge:edge,
      last:entries.length?String(entries[entries.length-1].entry):null
    };
  });

  /* Best asset first: win rate, then average return 1y -> 3y (user rule). Nulls last. */
  function cmpDesc(x,y){
    if(x==null&&y==null)return 0;
    if(x==null)return 1;
    if(y==null)return -1;
    return y-x;
  }
  function defaultCmp(a,b){
    return cmpDesc(a.hit,b.hit)||cmpDesc(a.avg1,b.avg1)||cmpDesc(a.avg2,b.avg2)||
      cmpDesc(a.avg3,b.avg3)||cmpDesc(a.count,b.count)||
      a.name.localeCompare(b.name);
  }
  records.sort(defaultCmp);

  var tbody=null,tableEl=null,statsEl=null,activeGroup='',minClosed=0;

  function universe(){
    return records.filter(function(r){
      if(activeGroup&&r.grupo!==activeGroup)return false;
      if(minClosed&&r.hitD<minClosed)return false;
      return true;
    });
  }
  /* Rank always restarts at 1 inside whatever market + evidence filters are
     active, so a filtered view reads 1..n. */
  var rankMap={};
  function refreshRanks(){
    rankMap={};
    universe().forEach(function(r,i){rankMap[r.key]=i+1;});
  }
  function rankOf(r){return rankMap[r.key]||null;}
  refreshRanks();

  var sortKey='rank',sortDir='asc';
  var ASC_DEFAULT={rank:true,name:true};
  function keyCmp(a,b){
    if(sortKey==='rank'){
      var ra=rankOf(a),rb=rankOf(b);
      if(ra==null&&rb==null)return defaultCmp(a,b);
      if(ra==null)return 1;
      if(rb==null)return -1;
      return sortDir==='asc'?ra-rb:rb-ra;
    }
    if(sortKey==='name')return sortDir==='asc'?a.name.localeCompare(b.name):b.name.localeCompare(a.name);
    var x=a[sortKey],y=b[sortKey];
    if(sortKey==='last'){
      if(!x&&!y)return defaultCmp(a,b);
      if(!x)return 1;
      if(!y)return -1;
      return (sortDir==='asc'?x.localeCompare(y):y.localeCompare(x))||defaultCmp(a,b);
    }
    if(x==null&&y==null)return defaultCmp(a,b);
    if(x==null)return 1;
    if(y==null)return -1;
    return (sortDir==='asc'?x-y:y-x)||defaultCmp(a,b);
  }

  function sample(total,completed){
    var live=Math.max(0,(total||0)-(completed||0));
    return live?(total+' entries incl. '+live+' ongoing'):(total+' entries');
  }
  function avgCell(v,total,completed,label,subHtml){
    return '<td><span class="btb-num '+tone(v)+'" title="'+esc('Average '+label+' return · '+sample(total,completed))+'">'+fmtPct(v)+'</span>'+(subHtml||'')+'</td>';
  }
  function rowHtml(r){
    var hitCls,hitSub;
    if(r.hitD>0){
      hitCls=r.hit>=60?'pos':(r.hit>=45?'warn':'neg');
      hitSub=r.hitN+' of '+r.hitD+' closed';
    }else{
      hitCls='na';
      hitSub=r.count>0?'no closed 1Y yet':'no entries';
    }
    var confTitle='95% Wilson lower bound of the 1Y win rate given '+r.hitD+' completed entries. A 100% win rate on 2 trades has a floor of ~34%; a large sample keeps the floor close to the observed rate.';
    var medSub=r.med1==null?'':'<span class="btb-sub" title="Median 1-year return of this asset&#39;s entries — robust to one lucky or unlucky entry">med '+fmtPct(r.med1)+'</span>';
    var searchText=(r.tk+' '+r.name+' '+r.grupo).toLowerCase();
    var rk=rankOf(r);
    return '<tr class="btb-row'+(rk!=null&&rk<=3?' is-top':'')+'" data-key="'+esc(r.key)+'" data-grupo="'+esc(r.grupo)+'" data-closed="'+r.hitD+'" data-search="'+esc(searchText)+'">'+
      '<td class="btb-rank">'+(rk==null?'&mdash;':rk)+'</td>'+
      '<td class="btb-asset"><b>'+esc(r.name)+'</b><span class="btb-sub">'+esc(r.tk)+(r.grupo?' &middot; '+esc(r.grupo):'')+'</span></td>'+
      '<td><span class="btb-num">'+(r.years==null?'&mdash;':r.years.toFixed(1)+'y')+'</span></td>'+
      '<td><span class="btb-num">'+r.count+'</span><span class="btb-sub"'+(r.mcap!=null?' title="Entry requires weekly RSI &le; '+r.threshold+' AND monthly RSI &le; '+r.mcap+' (buy_mensal filter)"':'')+'>RSI &le; '+(r.threshold==null?'&mdash;':r.threshold)+(r.mcap!=null?' &middot; M&le;'+r.mcap:'')+'</span></td>'+
      '<td><span class="btb-num '+hitCls+'">'+(r.hit==null?'&mdash;':r.hit.toFixed(0)+'%')+'</span><span class="btb-sub">'+hitSub+'</span></td>'+
      '<td title="'+esc(confTitle)+'"><span class="btb-num '+(r.conf==null?'na':(r.conf>=50?'pos':'warn'))+'">'+(r.conf==null?'&mdash;':r.conf.toFixed(0)+'%')+'</span><span class="btb-sub">95% floor</span></td>'+
      avgCell(r.avg1,r.rc1,r.cd1,'1-year',medSub)+
      avgCell(r.avg2,r.rc2,r.cd2,'2-year')+
      avgCell(r.avg3,r.rc3,r.cd3,'3-year')+
      '<td><span class="btb-num '+(r.mae==null?'na':(r.mae<0?'neg':''))+'" title="Average worst loss vs entry within the first year (completed entries)">'+fmtPct(r.mae)+'</span></td>'+
      '<td><span class="btb-num '+tone(r.edge)+'" title="Median completed 1Y return minus the median 12-month return of any week in the same history — robust to outliers">'+(r.edge==null?'&mdash;':(r.edge>0?'+':'')+r.edge.toFixed(1)+' pp')+'</span></td>'+
      '<td><span class="btb-num">'+(r.last?esc(r.last):'&mdash;')+'</span>'+(r.fresh?'<span class="btb-fresh" title="Most recent RSI entry happened within the last 6 months">new</span>':'')+'</td>'+
      '<td><button class="bt-ico btb-open" type="button" data-bt="'+esc(r.key)+'" title="Open the full RSI backtest report (keeps the full 5-year view)" aria-label="Open RSI backtest report for '+esc(r.name)+'">'+ICON+'</button></td>'+
      '</tr>';
  }

  var HEADERS=[
    ['rank','#','Rank inside the active filters: 1Y win rate, then average 1Y/2Y/3Y returns'],
    ['name','Asset',''],
    ['years','History','Weekly history used by the backtest'],
    ['count','Entries','Number of RSI buy-zone entries'],
    ['hit','Win rate 1Y','Share of completed entries that closed positive one year later'],
    ['conf','Confidence','95% Wilson lower bound of the 1Y win rate — punishes small samples'],
    ['avg1','Avg 1Y','Average 1-year return (in-progress entries at latest close); median below'],
    ['avg2','Avg 2Y',''],
    ['avg3','Avg 3Y',''],
    ['mae','Avg MAE 1Y','Average worst loss vs entry within the first year (across completed entries)'],
    ['edge','Med edge 1Y','Median completed 1Y return minus the median 12-month base rate of the same history'],
    ['last','Last entry','Most recent RSI entry; "new" = within the last 6 months'],
    ['','','']
  ];

  function chip(value,label,sub,cls,title){
    return '<div class="dq-stat '+(cls||'')+'"'+(title?' title="'+esc(title)+'"':'')+'><strong>'+value+'</strong><span>'+label+'</span>'+
      (sub?'<em class="btb-kpi-sub">'+sub+'</em>':'')+'</div>';
  }
  /* KPIs describe the visible universe: market filter AND evidence filter. */
  function statsChips(){
    var subset=universe();
    var scope=(activeGroup||'all markets')+(minClosed?(' &middot; '+minClosed+'+ closed'):'');
    var totalEntries=subset.reduce(function(acc,r){return acc+r.count;},0);
    var recent=subset.reduce(function(acc,r){return acc+r.recent12;},0);
    var rates=subset.map(function(r){return r.rate;}).filter(function(v){return v!=null;});
    var perYear=rates.length?rates.reduce(function(acc,v){return acc+v;},0):null;
    var perAsset=(perYear!=null&&rates.length)?perYear/rates.length:null;
    var hitNsum=subset.reduce(function(acc,r){return acc+(r.hitN||0);},0);
    var hitDsum=subset.reduce(function(acc,r){return acc+(r.hitD||0);},0);
    var winRate=hitDsum>0?(100*hitNsum/hitDsum):null;
    var hit2Nsum=subset.reduce(function(acc,r){return acc+(r.hit2N||0);},0);
    var hit2Dsum=subset.reduce(function(acc,r){return acc+(r.hit2D||0);},0);
    var winRate2=hit2Dsum>0?(100*hit2Nsum/hit2Dsum):null;
    var allRet=[];subset.forEach(function(r){allRet=allRet.concat(r.ret1list);});
    var avgRet1=allRet.length?allRet.reduce(function(a,b){return a+b;},0)/allRet.length:null;
    var medRet1=median(allRet);
    var allRet2=[];subset.forEach(function(r){allRet2=allRet2.concat(r.ret2list);});
    var avgRet2=allRet2.length?allRet2.reduce(function(a,b){return a+b;},0)/allRet2.length:null;
    var medRet2=median(allRet2);
    var allMae=[];subset.forEach(function(r){allMae=allMae.concat(r.maeClosedList);});
    var avgMae=allMae.length?allMae.reduce(function(a,b){return a+b;},0)/allMae.length:null;
    var reliableBase=subset.filter(function(r){return r.hitD>=5;});
    var reliable=reliableBase.filter(function(r){return r.hit>=80;}).length;
    var edges=subset.map(function(r){return r.edge;}).filter(function(v){return v!=null;});
    var edgePos=edges.filter(function(v){return v>0;}).length;
    return chip(subset.length,'Assets analyzed',scope,'is-info')+
      chip(totalEntries,'RSI entries',recent+' in the last 12 months','',
        'Total RSI buy-zone entries in the current filter; the sub-line counts entries that happened in the last 12 months.')+
      chip(perYear==null?'&mdash;':(perYear>=100?perYear.toFixed(0):perYear.toFixed(1)),'Avg entries / year',
        perAsset==null?'':('~'+perAsset.toFixed(1)+' per asset'),'',
        'Expected RSI entries per year across the current filter: sum of each asset&#39;s entries divided by its own history length.')+
      chip(winRate==null?'&mdash;':winRate.toFixed(0)+'%','Win rate 1Y',hitNsum+' of '+hitDsum+' closed entries',
        (winRate!=null&&winRate>=60?'is-ok':'is-warn'),
        'System win rate pooled across every completed 1Y entry (trade-weighted).')+
      chip(winRate2==null?'&mdash;':winRate2.toFixed(0)+'%','Win rate 2Y',hit2Nsum+' of '+hit2Dsum+' closed entries',
        (winRate2!=null&&winRate2>=60?'is-ok':'is-warn'),
        'System win rate pooled across every completed 2Y entry (trade-weighted).')+
      chip(fmtPct(avgRet1),'Average 1Y return','median '+fmtPct(medRet1),
        (avgRet1!=null&&avgRet1>0?'is-ok':'is-warn'),
        'Trade-weighted mean 1Y return across all entries (in-progress at latest close). A few crypto outliers can inflate the mean; the median below is robust to them.')+
      chip(fmtPct(avgRet2),'Average 2Y return','median '+fmtPct(medRet2),
        (avgRet2!=null&&avgRet2>0?'is-ok':'is-warn'),
        'Trade-weighted mean 2Y return across all entries with 2 years of history (in-progress at latest close). The median below is robust to outliers.')+
      chip(fmtPct(avgMae),'Avg MAE 1Y','avg worst dip inside year 1','',
        'Average maximum adverse excursion pooled across '+allMae.length+' completed 1Y entries: the typical worst paper loss during the first year of holding.')+
      chip(reliable+'/'+reliableBase.length,'Win rate &ge;80%','5+ closed &middot; robust sample','is-ok',
        'Assets with at least 5 completed 1Y entries AND a win rate of 80% or more.')+
      chip(edgePos+'/'+edges.length,'Positive edge 1Y','median edge &gt; 0','is-info',
        'Assets whose median completed 1Y return beats the median 12-month return of any week in their own history (robust to outliers).');
  }
  function updateStats(){if(statsEl)statsEl.innerHTML=statsChips();}

  function renderRows(){
    if(!tbody)return;
    var sorted=records.slice().sort(keyCmp);
    tbody.innerHTML=sorted.map(rowHtml).join('')||'<tr><td colspan="13" class="btb-empty">No backtest data available in this run.</td></tr>';
    if(tableEl){
      Array.prototype.forEach.call(tableEl.querySelectorAll('th[data-sort]'),function(th){
        var active=th.getAttribute('data-sort')===sortKey;
        th.classList.toggle('is-asc',active&&sortDir==='asc');
        th.classList.toggle('is-desc',active&&sortDir==='desc');
        if(active)th.setAttribute('aria-sort',sortDir==='asc'?'ascending':'descending');
        else th.removeAttribute('aria-sort');
      });
    }
    applyFilters();
  }
  function applyFilters(){
    if(!tbody)return;
    var query=search&&document.body.classList.contains('backtest-open')?search.value.trim().toLowerCase():'';
    Array.prototype.forEach.call(tbody.querySelectorAll('tr.btb-row'),function(row){
      var okGroup=!activeGroup||row.getAttribute('data-grupo')===activeGroup;
      var okClosed=!minClosed||parseInt(row.getAttribute('data-closed'),10)>=minClosed;
      var okQuery=!query||(row.getAttribute('data-search')||'').indexOf(query)!==-1;
      row.hidden=!(okGroup&&okClosed&&okQuery);
    });
  }
  function refreshView(){
    refreshRanks();
    renderRows();
    updateStats();
  }

  function renderBoard(){
    var groups={};
    records.forEach(function(r){if(r.grupo)groups[r.grupo]=(groups[r.grupo]||0)+1;});
    var groupNames=Object.keys(groups).sort(function(a,b){return groups[b]-groups[a]||a.localeCompare(b);});
    var filterHtml='<button class="btb-fbtn active" type="button" data-group="">All <span class="fc">'+records.length+'</span></button>'+
      groupNames.map(function(g){
        return '<button class="btb-fbtn" type="button" data-group="'+esc(g)+'">'+esc(g)+' <span class="fc">'+groups[g]+'</span></button>';
      }).join('')+
      '<div class="btb-evidence-wrap"><label for="btb-evidence">Evidence</label>'+
      '<select id="btb-evidence" class="btb-evidence" title="Keep only assets with at least this many completed 1Y entries. KPIs and rank recalculate.">'+
      '<option value="0">All samples</option><option value="3">3+ closed</option><option value="5">5+ closed</option><option value="10">10+ closed</option>'+
      '</select></div>';

    var headHtml=HEADERS.map(function(h){
      return h[0]
        ?'<th data-sort="'+h[0]+'"'+(h[2]?' title="'+esc(h[2])+'"':'')+'>'+h[1]+'</th>'
        :'<th>'+h[1]+'</th>';
    }).join('');

    board.innerHTML=
      '<div class="dq-shell">'+
        '<div class="dq-head">'+
          '<div>'+
            '<div class="eyebrow">RSI backtest &middot; consolidated</div>'+
            '<h2>Which assets historically rewarded buying their RSI zone.</h2>'+
            '<p>Every asset&#39;s weekly RSI(14) buy-zone entries measured over 1&ndash;3 year holding windows, from the same data behind each asset&#39;s backtest report (the per-asset report keeps the full 5-year view). Default ranking: 1Y win rate, then average 1Y&rarr;3Y returns; the rank and every KPI restart inside the active market and evidence filters. Click a column header to re-sort; click a row to open the per-entry report.</p>'+
          '</div>'+
        '</div>'+
        '<div class="dq-stats btb-stats" aria-label="Backtest summary">'+statsChips()+'</div>'+
        '<div class="btb-filters" role="group" aria-label="Filter by market and evidence">'+filterHtml+'</div>'+
        '<div class="dq-table-wrap"><table class="dq-table btb-table">'+
          '<thead><tr>'+headHtml+'</tr></thead><tbody></tbody>'+
        '</table></div>'+
      '</div>';

    tableEl=board.querySelector('.btb-table');
    tbody=tableEl.querySelector('tbody');
    statsEl=board.querySelector('.btb-stats');
    renderRows();

    board.addEventListener('change',function(ev){
      if(ev.target&&ev.target.id==='btb-evidence'){
        minClosed=parseInt(ev.target.value,10)||0;
        refreshView();
      }
    });
    board.addEventListener('click',function(ev){
      var fbtn=ev.target.closest&&ev.target.closest('.btb-fbtn');
      if(fbtn){
        var g=fbtn.getAttribute('data-group')||'';
        /* Clicking the already-active market clears the filter (back to All). */
        activeGroup=(g&&g===activeGroup)?'':g;
        Array.prototype.forEach.call(board.querySelectorAll('.btb-fbtn'),function(b){
          b.classList.toggle('active',(b.getAttribute('data-group')||'')===activeGroup);
        });
        refreshView();
        return;
      }
      var th=ev.target.closest&&ev.target.closest('th[data-sort]');
      if(th){
        var key=th.getAttribute('data-sort');
        if(key===sortKey)sortDir=sortDir==='asc'?'desc':'asc';
        else{sortKey=key;sortDir=ASC_DEFAULT[key]?'asc':'desc';}
        renderRows();
        return;
      }
      /* .bt-ico clicks are handled (and stopped) by the backtest modal's capture listener */
      var row=ev.target.closest&&ev.target.closest('tr.btb-row');
      if(row){
        var open=row.querySelector('.bt-ico');
        if(open)open.click();
      }
    });
  }

  function setActive(link){
    navLinks.forEach(function(item){item.classList.toggle('active',item===link);});
  }
  var rendered=false;
  function openBoard(){
    if(!rendered){renderBoard();rendered=true;}
    document.body.classList.remove('data-contract-open');
    document.body.classList.add('backtest-open');
    setActive(tab);
    if(search)search.setAttribute('placeholder','Search ticker, name, or market');
    applyFilters();
    window.scrollTo({top:0,behavior:'smooth'});
  }
  function closeBoard(){
    if(!document.body.classList.contains('backtest-open'))return;
    document.body.classList.remove('backtest-open');
    /* The Data Contract handler may already have claimed the search box. */
    if(search&&!document.body.classList.contains('data-contract-open')){
      search.setAttribute('placeholder',normalPlaceholder);
    }
  }
  tab.addEventListener('click',function(ev){ev.preventDefault();openBoard();});
  mainLinks.forEach(function(link){link.addEventListener('click',closeBoard);});
  if(search)search.addEventListener('input',function(){
    if(document.body.classList.contains('backtest-open'))applyFilters();
  });
})();
"""


BACKTEST_CSS = """
/* ===== BACKTEST (RSI backtest modal) ===== */
.btr-modal{border:none;padding:0;background:transparent;max-width:min(1300px,96vw);width:100%;color:var(--rm-text)}
.btr-modal::backdrop{background:rgba(4,7,11,.7);backdrop-filter:blur(4px)}
.btr-card{--btr-scale:#4da3ff;position:relative;border-radius:16px;background:var(--rm-surface);border:1px solid var(--rm-line);box-shadow:var(--rm-shadow);font-family:"Segoe UI",Inter,system-ui,-apple-system,sans-serif;max-height:92vh;overflow:auto}
.btr-accent{position:absolute;top:0;left:0;right:0;height:3px;background:linear-gradient(90deg,var(--rm-cyan),var(--rm-green) 55%,transparent)}
.btr-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:18px 20px 8px}
.btr-title{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;min-width:0}
.btr-title .nm{font-size:1.25rem;font-weight:800;letter-spacing:-.01em;color:#fff}
.btr-title .tk{font:700 .72rem ui-monospace,Consolas,monospace;color:var(--rm-muted);border:1px solid var(--rm-line);border-radius:6px;padding:3px 8px}
.btr-title .src{flex-basis:100%;font-size:.78rem;color:var(--rm-dim)}
.btr-x{flex:none;cursor:pointer;width:32px;height:32px;border-radius:8px;border:1px solid var(--rm-line);background:transparent;color:var(--rm-muted);font-size:1.2rem;line-height:1;display:grid;place-items:center}
.btr-x:hover{color:var(--rm-text);border-color:var(--rm-red)}
.btr-chips{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;padding:6px 20px 2px}
.btr-chip{min-width:0;border:1px solid var(--rm-line);background:rgba(255,255,255,.02);border-radius:10px;padding:10px 12px}
.btr-chip .k{display:block;min-height:2.45em;font-size:.64rem;line-height:1.25;text-transform:uppercase;letter-spacing:.06em;color:var(--rm-dim);margin-bottom:4px}
.btr-chip .v{display:block;font:800 1.16rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.btr-chip .s{display:block;font-size:.68rem;line-height:1.35;color:var(--rm-dim);margin-top:4px}
.btr-chip .v.pos{color:var(--rm-green)}.btr-chip .v.neg{color:var(--rm-red)}.btr-chip .v.warn{color:var(--rm-yellow)}
.btr-horizon{display:grid;grid-template-columns:minmax(180px,.32fr) minmax(0,1fr);gap:18px;align-items:center;margin:12px 20px 4px;padding:12px 14px;border:1px solid var(--rm-line);border-radius:10px;background:rgba(255,255,255,.015)}
.btr-horizon .eyebrow{display:block;font-size:.6rem;letter-spacing:.09em;text-transform:uppercase;color:var(--rm-cyan);font-weight:800;margin-bottom:3px}
.btr-horizon h3{margin:0;color:var(--rm-text);font-size:.92rem;letter-spacing:-.01em}
.btr-horizon p{margin:4px 0 0;color:var(--rm-dim);font-size:.68rem}
.btr-horizon-wrap{overflow-x:auto}
.btr-horizon table{width:100%;border-collapse:collapse;min-width:380px;font-variant-numeric:tabular-nums}
.btr-horizon th{padding:4px 10px 7px;color:var(--rm-dim);font-size:.61rem;text-transform:uppercase;letter-spacing:.055em;text-align:right;border-bottom:1px solid var(--rm-line)}
.btr-horizon th:first-child,.btr-horizon td:first-child{text-align:left}
.btr-horizon td{padding:8px 10px 4px;color:var(--rm-muted);font:700 .76rem ui-monospace,Consolas,monospace;text-align:right}
.btr-horizon td:first-child{color:var(--rm-text);font-weight:800}
.btr-horizon td.pos{color:var(--rm-green)}.btr-horizon td.neg{color:var(--rm-red)}
.btr-plot{padding:10px 20px 0}
.btr-plot h4{margin:6px 0;font-size:.66rem;letter-spacing:.07em;text-transform:uppercase;color:var(--rm-dim);font-weight:700}
.btr-chart{width:100%;height:auto;display:block}
.btr-chart .gl{stroke:var(--rm-line);stroke-width:1;opacity:.55}
.btr-chart .ax{fill:var(--rm-dim);font:600 11px ui-monospace,Consolas,monospace}
.btr-chart .pl{fill:none;stroke:var(--rm-cyan);stroke-width:1.6;opacity:.9}
.btr-chart .mk{stroke:#0b1016;stroke-width:1.4;cursor:pointer}
.btr-chart .mk-scale{fill:var(--btr-scale)}
.btr-chart .mk.on{stroke:#fff;stroke-width:2}
.btr-chart .mk.sel{stroke:#fff;stroke-width:2.4}
.btr-legend{display:flex;flex-wrap:wrap;gap:8px 16px;margin:2px 0 4px;font-size:.7rem;color:var(--rm-muted)}
.btr-legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}
.btr-twrap{margin:10px 20px;border:1px solid var(--rm-line);border-radius:10px;overflow:auto;background:rgba(255,255,255,.012)}
.btr-twrap table{width:100%;border-collapse:collapse;min-width:1080px}
.btr-twrap th{position:sticky;top:0;text-align:left;color:var(--rm-dim);font-size:.64rem;text-transform:uppercase;letter-spacing:.06em;background:#0c1219;padding:11px 12px;border-bottom:1px solid var(--rm-line);z-index:2}
.btr-twrap th em{font-style:normal;text-transform:none;letter-spacing:0;opacity:.8}
.btr-twrap td{padding:11px 12px;border-bottom:1px solid color-mix(in srgb,var(--rm-line) 70%,transparent);font-size:.86rem;vertical-align:top}
.btr-twrap tbody tr:last-child td{border-bottom:0}
.btr-twrap tbody tr{cursor:pointer}
.btr-twrap tbody tr:hover{background:rgba(38,208,232,.045)}
.btr-twrap tbody tr.sel{background:rgba(38,208,232,.10)}
.btr-twrap tbody tr.sel td:first-child{box-shadow:inset 3px 0 0 var(--rm-cyan)}
.btr-e b{font:700 .9rem ui-monospace,Consolas,monospace;color:var(--rm-text)}
.btr-scale-badge{display:inline-block;margin-left:7px;padding:2px 6px;border:1px solid color-mix(in srgb,var(--btr-scale) 65%,transparent);border-radius:999px;background:color-mix(in srgb,var(--btr-scale) 13%,transparent);color:var(--btr-scale);font:800 .6rem ui-monospace,Consolas,monospace;vertical-align:2px}
.btr-e small{display:block;margin-top:3px;font:700 .62rem ui-monospace,Consolas,monospace;text-transform:uppercase}
.btr-e small.done{color:var(--rm-green)}.btr-e small.live{color:var(--rm-yellow)}
.btr-buy{font:600 .8rem ui-monospace,Consolas,monospace;color:var(--rm-muted);white-space:nowrap}
.btr-buy .avg{display:block;color:var(--rm-text);font-weight:800}
.btr-buy small{display:block;margin-top:3px;color:var(--rm-dim);font-size:.62rem;font-weight:600}
.btr-scale-list{display:grid;gap:2px;margin-top:5px;color:var(--btr-scale);font-size:.64rem}
.btr-scale-list span{display:block}
.btr-h{min-width:132px}
.btr-mae .cl{display:block;font:800 .95rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.btr-mae .cl.neg{color:var(--rm-red)}
.btr-mae .cl.live{color:var(--rm-yellow)}
.btr-h .ln{display:flex;align-items:baseline;gap:6px;white-space:nowrap}
.btr-h .ln em{font:700 .62rem/1 "Segoe UI",Inter,system-ui,sans-serif;font-style:normal;text-transform:uppercase;letter-spacing:.05em;color:var(--rm-dim);min-width:40px}
.btr-h .ln i{font-style:normal;color:var(--rm-dim)}
.btr-h .ln1 b{font:800 1rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.btr-h .ln1 b.pos{color:var(--rm-green)}
.btr-h .ln1 b.neg{color:var(--rm-red)}
.btr-h .ln1 b.live{color:var(--rm-yellow)}
.btr-h .ln1 i{font-size:.72rem}
.btr-h .ln2{margin-top:3px}
.btr-h .ln2 b{font:700 .8rem ui-monospace,Consolas,monospace;color:var(--rm-green);font-variant-numeric:tabular-nums}
.btr-h .ln2 i{font-size:.7rem}
.btr-h .npk{font-size:.7rem;color:var(--rm-dim);font-style:italic}
.btr-skip{color:var(--rm-dim);text-align:center;font-size:.85rem}
.btr-bb{position:relative;display:block;height:7px;margin-top:6px;background:rgba(255,255,255,.055);border-radius:4px;overflow:hidden;min-width:100px}
.btr-bb i{position:absolute;top:0;bottom:0}
.btr-bb .bbk{background:color-mix(in srgb,var(--rm-green) 26%,transparent)}
.btr-bb .bcl.pos{background:var(--rm-green)}
.btr-bb .bcl.neg{background:var(--rm-red)}
.btr-bb .bcl.live{background:var(--rm-yellow)}
.btr-bb .bz{width:1px;background:rgba(255,255,255,.5)}
.btr-bb.mae{max-width:64px;margin-top:4px;min-width:0}
.btr-emptyrow{text-align:center;color:var(--rm-muted);padding:30px}
.btr-method{margin:6px 20px 18px;border:1px solid var(--rm-line);background:rgba(38,208,232,.025);border-radius:9px;color:var(--rm-muted);font-size:.76rem;line-height:1.55}
.btr-method summary{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 13px;color:var(--rm-muted);font-size:.7rem;font-weight:800;letter-spacing:.04em;text-transform:uppercase;cursor:pointer;list-style:none}
.btr-method summary::-webkit-details-marker{display:none}
.btr-method summary::after{content:"+";font:800 1rem ui-monospace,Consolas,monospace;color:var(--rm-cyan);transition:transform .18s}
.btr-method[open] summary{border-bottom:1px solid var(--rm-line);color:var(--rm-text)}
.btr-method[open] summary::after{transform:rotate(45deg)}
.btr-method-body{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px 18px;padding:12px 14px}
.btr-method-body p{margin:0}
.btr-method-body b{display:block;color:var(--rm-text);font-size:.67rem;text-transform:uppercase;letter-spacing:.04em;margin-bottom:2px}
.btr-method-note{grid-column:1/-1;padding-top:8px;border-top:1px solid color-mix(in srgb,var(--rm-line) 70%,transparent);color:var(--rm-dim)}
.btr-tip{position:fixed;z-index:4000;pointer-events:none;opacity:0;transition:opacity .12s;background:#0d141c;border:1px solid var(--rm-line);border-radius:8px;padding:9px 11px;font:600 .76rem/1.5 ui-monospace,Consolas,monospace;color:var(--rm-text);box-shadow:0 8px 24px rgba(0,0,0,.5);max-width:300px}
@media(max-width:1100px){
.btr-chips{grid-template-columns:repeat(3,minmax(0,1fr))}
}
@media(max-width:760px){
.btr-chips{grid-template-columns:repeat(2,minmax(0,1fr))}
.btr-head{flex-wrap:wrap;padding:14px 12px 6px}
.btr-modal{max-width:100vw}
.btr-card{max-height:94vh;max-height:94dvh}
.btr-chips{padding-left:12px;padding-right:12px}
.btr-horizon{grid-template-columns:1fr;margin:10px 12px 4px;gap:10px}
.btr-plot{padding:8px 12px 0}
.btr-twrap{margin:10px 12px}
.btr-method{margin:4px 12px 16px}
.btr-method-body{grid-template-columns:1fr}
.btr-chip .v{font-size:1.06rem}
.btr-twrap td{padding:10px}
.btr-title .nm{font-size:1.12rem}
}
"""


BACKTEST_SCRIPT = r"""
(function(){
  "use strict";
  const DATA=window.DD_DATA||{};
  if(!Object.keys(DATA).length)return;
  const HOR=[1,2,3,5];
  const esc=v=>String(v==null?"":v).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const pct=(v,d)=>(v==null||isNaN(v))?"&mdash;":((v>0?"+":"")+Number(v).toFixed(d==null?1:d)+"%");
  const pctT=(v,d)=>(v==null||isNaN(v))?"—":((v>0?"+":"")+Number(v).toFixed(d==null?1:d)+"%");
  const money=(v,cur)=>(cur?cur+" ":"")+Number(v).toLocaleString("pt-BR",{maximumFractionDigits:4});
  const tone=v=>v==null?"":(v>=0?"pos":"neg");
  const giveBack=(close,peak)=>((1+close/100)/(1+peak/100)-1)*100;
  const fmtPx=v=>{
    if(v>=1000)return (v/1000).toLocaleString("en-US",{maximumFractionDigits:1})+"k";
    if(v>=100)return v.toFixed(0);
    if(v>=1)return v.toFixed(1);
    return v.toFixed(3);
  };

  function bullet(close,peak,liveCls){
    const hi=Math.max(peak||0,close,0.0001),lo=Math.min(0,close);
    const span=(hi-lo)||1;
    const X=v=>(v-lo)/span*100;
    const z=X(0);
    let h="";
    if(peak>0)h+='<i class="bbk" style="left:'+z.toFixed(2)+'%;width:'+(X(peak)-z).toFixed(2)+'%"></i>';
    if(close>=0){const w=Math.max(X(Math.min(close,hi))-z,close>0?1:0);h+='<i class="bcl '+(liveCls||"pos")+'" style="left:'+z.toFixed(2)+'%;width:'+w.toFixed(2)+'%"></i>';}
    else h+='<i class="bcl '+(liveCls||"neg")+'" style="left:'+X(close).toFixed(2)+'%;width:'+(z-X(close)).toFixed(2)+'%"></i>';
    h+='<i class="bz" style="left:'+z.toFixed(2)+'%"></i>';
    return '<span class="btr-bb">'+h+'</span>';
  }

  function horizonCell(e,y,state){
    const complete=e["complete_"+y+"y"];
    if(!complete&&state.soFarShown)return '<td class="btr-h btr-skip" title="Horizon not completed yet — same value as shown to the left">·</td>';
    const close=e["return_"+y+"y"],peak=e["max_return_"+y+"y"],pm=e["peak_month_"+y+"y"];
    const cm=e["close_month_"+y+"y"]||"";
    const gb=giveBack(close,peak);
    const peakLn=peak>0
      ?'<span class="ln ln2"><em>peak</em><b>'+pct(peak)+'</b><i>· '+esc(pm)+'</i></span>'
      :'<span class="ln ln2"><em>peak</em><i class="npk">never above entry</i></span>';
    const ttl="Horizon "+y+"y — close "+pctT(close)+(cm?(" in "+cm):"")+
      (peak>0?(" · peak "+pctT(peak)+" in "+pm+" · gave back "+pctT(gb)+" from peak to close"):" · never traded above the entry price")+
      (complete?"":" · horizon still running (value so far)");
    if(!complete){
      state.soFarShown=true;
      return '<td class="btr-h" title="'+esc(ttl)+'"><span class="ln ln1"><em>so far</em><b class="live">'+pct(close)+'</b><i>· '+esc(cm)+' ('+e.weeks_observed+'w)</i></span>'+peakLn+bullet(close,peak,"live")+'</td>';
    }
    return '<td class="btr-h" title="'+esc(ttl)+'"><span class="ln ln1"><em>close</em><b class="'+tone(close)+'">'+pct(close)+'</b><i>· '+esc(cm)+'</i></span>'+peakLn+bullet(close,peak)+'</td>';
  }

  function entryRows(a){
    const bt=a.bt,list=(bt.entries||[]).map((e,i)=>Object.assign({_i:i},e));
    let maeMin=-1;
    list.forEach(e=>{if(typeof e.mae_1y==="number"&&e.mae_1y<maeMin)maeMin=e.mae_1y;});
    return list.slice().reverse().map(e=>{
      const state={soFarShown:false};
      const cells=HOR.map(y=>horizonCell(e,y,state)).join("");
      const ongoing=!e.complete_5y;
      const mae=e.mae_1y;
      const maeW=Math.max(0,Math.min(100,(mae||0)/maeMin*100));
      const maeCls=e.complete_1y?(mae<0?"neg":""):"live";
      const scales=e.scale_entries||[];
      const avgBuy=e.average_buy==null?e.buy:e.average_buy;
      const badge=scales.length?'<span class="btr-scale-badge" title="'+scales.length+' scaled entr'+(scales.length===1?'y':'ies')+' inside this operation">+'+scales.length+'x</span>':"";
      const scaleList=scales.length?'<span class="btr-scale-list">'+scales.map(s=>'<span>+'+s.sequence+' · '+esc(s.entry_date)+' · '+esc(money(s.buy,a.moeda))+'</span>').join("")+'</span>':"";
      const buyCell=scales.length
        ?'<span class="avg">avg '+esc(money(avgBuy,a.moeda))+'</span><small>initial '+esc(money(e.buy,a.moeda))+'</small>'+scaleList
        :'<span class="avg">'+esc(money(e.buy,a.moeda))+'</span>';
      const maeTitle="1-year maximum adverse excursion: worst weekly "+(bt.drawdown_basis==="Weekly low"?"low":"close")+" versus average fill price, measured from the last fill"+(e.complete_1y?"":" (so far; horizon still running)");
      return '<tr data-i="'+e._i+'">'+
        '<td class="btr-e"><b>'+esc(e.entry)+'</b>'+badge+'<small class="'+(ongoing?"live":"done")+'">'+(ongoing?("ongoing · "+e.weeks_observed+"w"):"5y complete")+'</small></td>'+
        '<td class="btr-buy">'+buyCell+'</td>'+
        '<td class="btr-mae" title="'+esc(maeTitle)+'"><span class="cl '+maeCls+'">'+pct(mae)+'</span><span class="btr-bb mae"><i class="bcl '+(e.complete_1y?"neg":"live")+'" style="left:'+(100-maeW).toFixed(2)+'%;width:'+maeW.toFixed(2)+'%"></i></span></td>'+
        cells+'</tr>';
    }).join("");
  }

  function chip(k,v,cls,sub,title){
    return '<div class="btr-chip"'+(title?' title="'+esc(title)+'"':'')+'><span class="k">'+k+'</span><span class="v '+(cls||"")+'">'+v+'</span>'+(sub?'<span class="s">'+sub+'</span>':'')+'</div>';
  }

  function kpis(a){
    const bt=a.bt,base=bt.base_12m||null;
    const edge=(bt.avg_return_1y!=null&&base&&base.avg!=null)?(bt.avg_return_1y-base.avg):null;
    const positive=bt.positive_rate_1y;
    const positiveCls=positive==null?"":(positive>=60?"pos":(positive>=45?"warn":"neg"));
    const peakSub=bt.med_months_to_peak_1y!=null
      ?("median time to peak ~"+Math.round(bt.med_months_to_peak_1y)+"m")
      :"completed 1Y entries";
    const edgeValue=edge==null?"&mdash;":((edge>0?"+":"")+edge.toFixed(1)+" pp");
    const edgeSub=base
      ?("signal avg "+pct(bt.avg_return_1y)+" vs baseline avg "+pct(base.avg))
      :"history too short";
    let h="";
    const scaleSub=(bt.scaled_entry_count||0)+" scaled fills across "+(bt.scaled_operation_count||0)+" operations";
    h+=chip("Entries","<b>"+bt.count+"</b>","","weekly RSI(14) &le; "+bt.threshold+(bt.monthly_cap!=null?" + monthly &le; "+bt.monthly_cap:"")+" · "+scaleSub);
    h+=chip("Positive at 1Y",pct(positive,0).replace("+",""),positiveCls,bt.completed_1y?(bt.positive_count_1y+" of "+bt.completed_1y+" completed entries"):"no completed 1Y entries");
    h+=chip("1Y Average Return",pct(bt.avg_return_1y),tone(bt.avg_return_1y),sampleLabel(bt,1),"Average 1-year return across RSI entries, using the latest available close for in-progress entries. Median is kept internally for distortion checks.");
    h+=chip("1Y Peak Return",pct(bt.avg_peak_1y),tone(bt.avg_peak_1y),peakSub,"Average best return reached inside the first year after each completed entry.");
    h+=chip("1Y MAE",pct(bt.avg_mae_1y),tone(bt.avg_mae_1y),"average worst loss vs entry within 1 year","Average maximum adverse excursion inside the first year after each completed entry.");
    h+=chip("1Y Avg Edge vs Any Week",edgeValue,tone(edge),edgeSub);
    return h;
  }
  function sampleLabel(bt,y){
    const total=bt["return_count_"+y+"y"]??bt.count??0;
    const completed=bt["completed_"+y+"y"]??0;
    const live=Math.max(0,total-completed);
    return live?(total+" entries incl. "+live+" ongoing"):(total+" entries");
  }
  function horizonComparison(bt){
    const rows=HOR.map(y=>{
      const avg=bt["avg_return_"+y+"y"];
      return '<tr><td>'+y+'Y</td><td title="'+esc(sampleLabel(bt,y))+'">'+(bt["return_count_"+y+"y"]??bt.count)+'</td><td class="'+tone(avg)+'">'+pct(avg)+'</td></tr>';
    }).join("");
    return '<section class="btr-horizon" aria-labelledby="btr-horizon-title">'+
      '<div><h3 id="btr-horizon-title">Average Return by Holding Period</h3><p>Includes in-progress entries at latest close</p></div>'+
      '<div class="btr-horizon-wrap"><table><thead><tr><th>Hold</th><th>Entries</th><th>Average Return</th></tr></thead><tbody>'+rows+'</tbody></table></div></section>';
  }

  function drawChart(host,a){
    const p=a.p||[],n=p.length;
    if(n<2){host.innerHTML="";return;}
    const W=1000,H=232,PADL=58,PADR=16,PADT=12,PADB=26;
    const wk=7*86400000,baseMs=Date.parse(a.start+"T00:00:00");
    const xOf=i=>PADL+i/(n-1)*(W-PADL-PADR);
    const entries=(a.bt&&a.bt.entries)||[];
    let lo=Infinity,hi=-Infinity;
    for(let i=0;i<n;i++){const l=Math.log(p[i]);if(l<lo)lo=l;if(l>hi)hi=l;}
    entries.forEach(e=>(e.scale_entries||[]).forEach(s=>{const l=Math.log(s.buy);if(l<lo)lo=l;if(l>hi)hi=l;}));
    const pad=(hi-lo)*0.08||0.1;
    const yOf=v=>PADT+((hi+pad)-Math.log(v))/((hi+pad)-(lo-pad))*(H-PADT-PADB);
    let grid="";
    for(let k=1;k<=4;k++){
      const lv=Math.exp(lo+k*(hi-lo)/4),gy=yOf(lv).toFixed(1);
      grid+='<line class="gl" x1="'+PADL+'" x2="'+(W-PADR)+'" y1="'+gy+'" y2="'+gy+'"/>'+
        '<text class="ax" x="'+(PADL-7)+'" y="'+(Number(gy)+3.5)+'" text-anchor="end">'+fmtPx(lv)+'</text>';
    }
    let ticks=[],lastY=null;
    for(let i=0;i<n;i++){const yr=new Date(baseMs+i*wk).getFullYear();if(yr!==lastY){ticks.push({i:i,y:yr});lastY=yr;}}
    const step=Math.ceil(ticks.length/9);ticks=ticks.filter((_,k)=>k%step===0);
    let xl="";ticks.forEach(t=>{xl+='<text class="ax" x="'+xOf(t.i).toFixed(1)+'" y="'+(H-8)+'" text-anchor="middle">'+t.y+'</text>';});
    let line="";for(let i=0;i<n;i++){line+=(i?"L":"M")+xOf(i).toFixed(1)+" "+yOf(p[i]).toFixed(2)+" ";}
    let mks="";
    entries.forEach((e,idx0)=>{
      let idx=Math.round((Date.parse(e.entry_date+"T00:00:00")-baseMs)/wk);
      idx=Math.max(0,Math.min(n-1,idx));
      const col=e.complete_1y?(e.return_1y>0?"var(--rm-green)":"var(--rm-red)"):"var(--rm-yellow)";
      mks+='<circle class="mk" data-i="'+idx0+'" cx="'+xOf(idx).toFixed(1)+'" cy="'+yOf(p[idx]).toFixed(2)+'" r="4.6" fill="'+col+'"/>';
      (e.scale_entries||[]).forEach((s,scaleIdx)=>{
        let si=Math.round((Date.parse(s.entry_date+"T00:00:00")-baseMs)/wk);
        si=Math.max(0,Math.min(n-1,si));
        mks+='<circle class="mk mk-scale" data-i="'+idx0+'" data-scale="'+scaleIdx+'" cx="'+xOf(si).toFixed(1)+'" cy="'+yOf(s.buy).toFixed(2)+'" r="3.8"/>';
      });
    });
    host.innerHTML='<svg class="btr-chart" viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="none">'+grid+xl+'<path class="pl" d="'+line+'"/>'+mks+'</svg>';
    const svg=host.querySelector("svg");
    svg.addEventListener("pointerover",ev=>{
      const c=ev.target.closest&&ev.target.closest(".mk");if(!c)return;
      const e=entries[Number(c.getAttribute("data-i"))];if(!e)return;
      const scaleAttr=c.getAttribute("data-scale");
      if(scaleAttr!==null){
        const s=(e.scale_entries||[])[Number(scaleAttr)];if(!s)return;
        tip.innerHTML='<b>Scaled entry +'+s.sequence+'</b> · '+esc(s.entry_date)+'<br>fill '+esc(money(s.buy,a.moeda))+' · '+pct(s.drop_from_previous)+' from previous fill<br><span style="color:var(--rm-dim)">part of the '+esc(e.entry)+' RSI operation · click to highlight it</span>';
        tip.style.opacity=1;
        return;
      }
      const one=e.complete_1y?("1y close <b>"+pct(e.return_1y)+"</b> · 1y peak "+pct(e.max_return_1y)):("so far "+pct(e.return_1y)+" ("+e.weeks_observed+"w)");
      const buyInfo=(e.scale_entries||[]).length?('initial '+esc(money(e.buy,a.moeda))+' · average '+esc(money(e.average_buy,a.moeda))):('buy '+esc(money(e.buy,a.moeda)));
      tip.innerHTML='<b>'+esc(e.entry)+'</b> · '+buyInfo+'<br>'+one+'<br>1Y MAE '+pct(e.mae_1y)+'<br><span style="color:var(--rm-dim)">click to highlight the entry row</span>';
      tip.style.opacity=1;
    });
    svg.addEventListener("pointermove",ev=>{tip.style.left=(ev.clientX+14)+"px";tip.style.top=(ev.clientY-12)+"px";});
    svg.addEventListener("pointerout",ev=>{const c=ev.target.closest&&ev.target.closest(".mk");if(c)tip.style.opacity=0;});
    svg.addEventListener("click",ev=>{
      const c=ev.target.closest&&ev.target.closest(".mk");if(!c)return;
      ev.stopPropagation();
      selectEntry(Number(c.getAttribute("data-i")),true);
    });
  }

  let modal,card,tip;
  function ensureUI(){
    if(modal)return;
    modal=document.createElement("dialog");modal.className="btr-modal";
    card=document.createElement("div");card.className="btr-card";modal.appendChild(card);
    document.body.appendChild(modal);
    tip=document.createElement("div");tip.className="btr-tip";document.body.appendChild(tip);
    modal.addEventListener("click",e=>{if(e.target===modal)modal.close();});
    modal.addEventListener("close",()=>{tip.style.opacity=0;});
  }

  function markerBaseR(m){return m.classList.contains("mk-scale")?"3.8":"4.6";}
  function markerActiveR(m,selected){return m.classList.contains("mk-scale")?(selected?"6":"5.4"):(selected?"8":"7");}
  function entryBody(){return card&&card.querySelector(".btr-entrybody");}
  function restoreEntryOrder(tb){
    Array.from(tb.querySelectorAll("tr[data-i]"))
      .sort((a,b)=>Number(b.getAttribute("data-i"))-Number(a.getAttribute("data-i")))
      .forEach(r=>tb.appendChild(r));
  }
  function selectEntry(i,scroll){
    const tb=entryBody();if(!tb)return;
    const tr=tb.querySelector('tr[data-i="'+i+'"]');
    const wasSel=tr&&tr.classList.contains("sel");
    tb.querySelectorAll("tr.sel").forEach(r=>r.classList.remove("sel"));
    card.querySelectorAll(".mk").forEach(m=>{m.classList.remove("sel");m.classList.remove("on");m.setAttribute("r",markerBaseR(m));});
    restoreEntryOrder(tb);
    if(wasSel)return;
    const row=tb.querySelector('tr[data-i="'+i+'"]');
    const markers=card.querySelectorAll('.mk[data-i="'+i+'"]');
    if(row){tb.prepend(row);row.classList.add("sel");}
    markers.forEach(m=>{m.classList.add("sel");m.setAttribute("r",markerActiveR(m,true));});
    if(row&&scroll)row.scrollIntoView({behavior:"smooth",block:"nearest"});
  }

  function methodText(a){
    const bt=a.bt;
    const scaleSource=bt.scale_ohlc_source?(" Scale OHLC source: "+bt.scale_ohlc_source+"."):"";
    return '<div class="btr-method-body">'+
      '<p><b>Entry rule</b>First week when rounded weekly RSI(14) is at or below '+bt.threshold+(bt.monthly_cap!=null?' AND the in-progress monthly RSI(14) is at or below '+bt.monthly_cap+' (per-asset buy_mensal filter)':'')+'; consecutive weeks inside the zone count as one entry.</p>'+
      '<p><b>Scaled entries</b>Up to two blue fills: the weekly low only needs to touch each price 10% below the previous fill. '+(bt.peak_basis==="Weekly high"?'A weekly high above the principal signal candle high':'A weekly close above the principal signal candle close')+' cancels the remaining plan.</p>'+
      '<p><b>Entry price</b>The principal uses adjusted weekly close; each scale executes at its exact -10% trigger. Returns use the arithmetic average of equally sized lots.</p>'+
      '<p><b>Holding clock</b>All horizons restart at the last fill in the operation; scaled fills remain inside the principal entry and do not increase Entries.</p>'+
      '<p><b>Average return</b>Mean return from average fill price to adjusted weekly close at the horizon end when completed; in-progress entries use the latest available close.</p>'+
      '<p><b>Peak return</b>'+(bt.peak_basis==="Weekly high"?"Highest adjusted weekly high":"Highest adjusted weekly close")+' inside the same horizon.</p>'+
      '<p><b>MAE</b>'+(bt.drawdown_basis==="Weekly low"?"Lowest adjusted weekly low":"Lowest adjusted weekly close")+' versus average fill price, starting after the last fill.</p>'+
      '<p><b>Average edge</b>Average 1Y return after RSI entries minus the average 12-month return from any week in the same history.</p>'+
      '<p class="btr-method-note">Average Return includes in-progress entries marked &quot;so far&quot;; Peak Return, MAE, Positive at 1Y and time-to-peak use completed 1Y entries only. Both scales can fill in the same weekly candle if its low crosses both levels. If that candle also breaks the principal high, invalidation wins because weekly OHLC cannot establish the intrabar order.'+scaleSource+' Median return is still calculated internally as a distortion check. Click any chart dot to move its principal operation row to the top; click again to restore it.</p></div>';
  }

  function openReport(key){
    const a=DATA[key];if(!a||!a.bt)return;
    ensureUI();
    const bt=a.bt;
    const rows=entryRows(a);
    card.innerHTML='<div class="btr-accent"></div>'+
      '<div class="btr-head"><div class="btr-title"><span class="nm">'+esc(a.name)+'</span><span class="tk">'+esc(a.tk)+'</span>'+
      '<span class="src">'+esc(a.years)+'y</span></div>'+
      '<button class="btr-x" aria-label="Close">&times;</button></div>'+
      '<div class="btr-chips">'+kpis(a)+'</div>'+
      horizonComparison(bt)+
      '<div class="btr-plot"><h4>Where the entries happened &mdash; weekly close, log scale</h4><div class="btr-chartbox"></div>'+
      '<div class="btr-legend"><span><i style="background:var(--rm-green)"></i>1y closed positive</span><span><i style="background:var(--rm-red)"></i>1y closed negative</span><span><i style="background:var(--rm-yellow)"></i>1y not completed yet</span><span><i style="background:var(--btr-scale)"></i>scaled entry</span><span>&mdash; hover a dot or a row · click a dot to highlight its operation</span></div></div>'+
      '<div class="btr-twrap"><table><thead><tr><th>Entry <em>(newest first)</em></th><th>Buy price</th><th title="Worst weekly low versus the average fill price during the first year after the last fill">1Y MAE</th><th>1y close &amp; peak</th><th>2y close &amp; peak</th><th>3y close &amp; peak</th><th>5y close &amp; peak</th></tr></thead><tbody class="btr-entrybody">'+
      (rows||('<tr><td colspan="7" class="btr-emptyrow">No RSI entries found in this history.</td></tr>'))+'</tbody></table></div>'+
      '<details class="btr-method"><summary><span>Methodology <span aria-hidden="true">&#9432;</span></span></summary>'+methodText(a)+'</details>';
    card.querySelector(".btr-x").onclick=()=>modal.close();
    drawChart(card.querySelector(".btr-chartbox"),a);
    const tb=entryBody();
    if(!tb)return;
    const clearHover=()=>{card.querySelectorAll(".mk.on").forEach(m=>{m.classList.remove("on");m.setAttribute("r",markerBaseR(m));});};
    tb.addEventListener("pointerover",ev=>{
      const tr=ev.target.closest&&ev.target.closest("tr[data-i]");if(!tr)return;
      clearHover();
      const markers=card.querySelectorAll('.mk[data-i="'+tr.getAttribute("data-i")+'"]');
      markers.forEach(m=>{if(!m.classList.contains("sel")){m.classList.add("on");m.setAttribute("r",markerActiveR(m,false));}});
    });
    tb.addEventListener("pointerleave",clearHover);
    tb.addEventListener("click",ev=>{
      const tr=ev.target.closest&&ev.target.closest("tr[data-i]");if(!tr)return;
      selectEntry(Number(tr.getAttribute("data-i")),false);
    });
    if(!modal.open)modal.showModal();
    card.scrollTop=0;
  }

  /* ---- delegated icon click (capture: beat the row-expand handler) ---- */
  document.addEventListener("click",function(e){
    const b=e.target.closest&&e.target.closest(".bt-ico");
    if(!b)return;
    e.preventDefault();e.stopPropagation();
    openReport(b.getAttribute("data-bt"));
  },true);
  document.addEventListener("keydown",function(e){
    if((e.key==="Enter"||e.key===" ")&&document.activeElement&&document.activeElement.classList.contains("bt-ico")){
      e.preventDefault();e.stopPropagation();
      openReport(document.activeElement.getAttribute("data-bt"));
    }
  },true);
})();
"""


# ==============================================================
# DATA FETCHING
# ==============================================================
def fetch_rsi_data() -> pd.DataFrame:
    """Fetch weekly/monthly RSI for all assets and return a DataFrame."""
    return collect_rsi_data(remove_crypto_suffix=True)


# ==============================================================
# DRAWDOWN HISTORY (per-asset) — powers the inline chart modal
# ==============================================================
_DD_ICON = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/>'
    '<path d="M7 14l3.5-4.5 3 2.5L20 7"/></svg>'
)
_BT_ICON = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M4 19V5"/>'
    '<path d="M4 19h16"/><path d="m7 15 4-4 3 2 5-6"/>'
    '<path d="M16 7h3v3"/></svg>'
)
_MONTH_ABBR = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _yahoo_symbol(ticker: str, setor: str) -> str:
    """Rebuild the raw Yahoo symbol from the normalized ticker + group.

    Mirrors :func:`_asset_links`; the DataFrame ticker is normalized
    (``.SA``/``^``/``-USD`` stripped), so the raw symbol is reconstructed here.
    """
    tk = str(ticker).upper()
    if setor == "Indices":
        return "^" + tk
    if setor == "Cripto":
        return tk + "-USD"
    if setor == "Brasil":
        return tk + ".SA"
    return tk  # EUA, ETF, Moeda (BRL=X) e afins usam o símbolo direto


def _dd_currency(setor: str) -> str:
    if setor in ("Brasil", "Moeda"):
        return "R$"
    if setor == "Indices":
        return "pts"
    return "US$"


def _round_px(v: float) -> float:
    v = float(v)
    a = abs(v)
    if a >= 1000:
        return round(v, 1)
    if a >= 10:
        return round(v, 2)
    return round(v, 4)


def _trim_brazilian_adjustment_breaks(close: pd.Series, key: str) -> pd.Series:
    """Trim pre-adjustment artifacts from older Brazilian equity histories."""
    if len(close) < 3:
        return close

    returns = close.pct_change()
    breaks = returns[(returns >= 3.0) | (returns <= -0.95)].dropna()
    if breaks.empty:
        return close

    start = breaks.index[-1]
    trimmed = close.loc[start:]
    if len(trimmed) >= 40:
        print(
            f"  [clean] {key}: trimmed history before "
            f"{pd.Timestamp(start).strftime('%Y-%m-%d')} "
            f"(adjustment break {float(breaks.iloc[-1]) * 100:.1f}%)"
        )
        return trimmed
    return close


_SCALED_ENTRY_DROP = 0.10
_MAX_SCALED_ENTRIES = 2


def _normalize_weekly_price_index(series: pd.Series) -> pd.Series:
    """Return a copy with a timezone-naive DatetimeIndex.

    Yahoo single-ticker history can carry a UTC-aware weekly index, while the
    compact backtest payload stores ISO calendar dates without timezone data.
    Normalizing before any signal or scale calculation keeps both paths
    comparable and prevents tz-aware/tz-naive lookups from dropping an asset.
    """
    normalized = series.copy()
    index = pd.DatetimeIndex(normalized.index)
    if index.tz is not None:
        index = index.tz_localize(None)
    normalized.index = index
    return normalized


def _find_scaled_entries(close: pd.Series, weekly_high: pd.Series,
                         weekly_low: pd.Series,
                         entry_date: pd.Timestamp, entry_price: float,
                         entry_candle_high: float,
                         next_entry_date: Optional[pd.Timestamp] = None) -> list:
    """Return the scaled entries that belong to one principal RSI operation.

    A scale is triggered as soon as the weekly low touches the price 10% below
    the previous fill, and executes at that trigger price.  Both permitted
    fills can occur in the same weekly candle when its low crosses both levels.
    The plan is permanently invalidated as soon as a later weekly high exceeds
    the high of the principal entry candle (or the later close exceeds the
    principal close when OHLC data is unavailable).  It also stops before the
    next principal RSI entry so separate operations cannot claim the same price
    movement.
    """
    scales = []
    previous_fill = float(entry_price)
    dates = close.index[close.index > entry_date]
    if next_entry_date is not None:
        dates = dates[dates < next_entry_date]

    for scale_date in dates:
        scale_date = pd.Timestamp(scale_date)
        candle_high = float(weekly_high.loc[scale_date])
        if candle_high > entry_candle_high:
            break

        candle_low = float(weekly_low.loc[scale_date])
        while len(scales) < _MAX_SCALED_ENTRIES:
            trigger_price = previous_fill * (1.0 - _SCALED_ENTRY_DROP)
            if candle_low > trigger_price:
                break

            sequence = len(scales) + 1
            scales.append({
                "sequence": sequence,
                "entry": scale_date.strftime("%Y-%m"),
                "entry_date": scale_date.strftime("%Y-%m-%d"),
                "buy": _round_px(trigger_price),
                "trigger_price": _round_px(trigger_price),
                "observed_low": _round_px(candle_low),
                "drop_from_previous": -10.0,
            })
            previous_fill = trigger_price

        if len(scales) >= _MAX_SCALED_ENTRIES:
            break

    return scales


def _monthly_rsi_at_week(close: pd.Series, window: int = 14) -> pd.Series:
    """In-progress monthly RSI evaluated at every weekly bar.

    For each weekly bar, the monthly series is [closes of all completed
    months] + [this week's close as the current month's provisional close],
    mirroring how the live signal computes monthly RSI on the in-progress
    monthly bar. Matches ta.RSIIndicator exactly (validated to ~1e-14 in the
    features/rsi_calibration.py study): ta turns the leading NaN diff into 0.0
    (seeding the ewm state with 0 at row 0), min_periods counts rows (first
    valid RSI once the series has `window` monthly bars), and a zero loss
    average yields RSI 100.
    """
    values = [float(v) for v in close.values]
    out = [math.nan] * len(values)
    if not values:
        return pd.Series(out, index=close.index, dtype=float)
    periods = pd.PeriodIndex(close.index, freq="M")
    alpha = 1.0 / float(window)
    avg_gain = None  # ewm state through the last completed monthly row
    avg_loss = None
    n_rows = 0  # completed monthly rows folded into the state
    prev_month_close = None
    for i, value in enumerate(values):
        if prev_month_close is not None:
            # provisional monthly row: series length = n_rows + 1
            delta = value - prev_month_close
            gain = delta if delta > 0 else 0.0
            loss = -delta if delta < 0 else 0.0
            cur_gain = avg_gain + alpha * (gain - avg_gain)
            cur_loss = avg_loss + alpha * (loss - avg_loss)
            if n_rows + 1 >= window:
                if cur_loss == 0.0:
                    out[i] = 100.0
                else:
                    out[i] = 100.0 - 100.0 / (1.0 + cur_gain / cur_loss)
        month_end = i == len(values) - 1 or periods[i + 1] != periods[i]
        if month_end:
            if prev_month_close is None:
                avg_gain = 0.0  # row 0: NaN diff replaced by 0.0 seeds the ewm
                avg_loss = 0.0
            else:
                delta = value - prev_month_close
                gain = delta if delta > 0 else 0.0
                loss = -delta if delta < 0 else 0.0
                avg_gain = avg_gain + alpha * (gain - avg_gain)
                avg_loss = avg_loss + alpha * (loss - avg_loss)
            n_rows += 1
            prev_month_close = value
    return pd.Series(out, index=close.index, dtype=float)


def _build_rsi_backtest(close: pd.Series, buy_threshold: int,
                        high: Optional[pd.Series] = None,
                        low: Optional[pd.Series] = None,
                        monthly_cap: Optional[int] = None) -> dict:
    """Backtest entries when weekly RSI first falls into the asset buy zone.

    Consecutive weeks inside the zone are one principal entry. Up to two scaled
    entries can be attached to it when the weekly low touches successive 10%
    trigger levels, provided no later weekly high has exceeded the principal
    candle's high.
    Scales do not increase the operation count. Metrics use the arithmetic
    average fill price (equal-sized lots), and every holding horizon starts at
    the last fill in the operation. MAE uses the lowest weekly low (or close
    when low is unavailable) inside the selected horizon. In-progress horizons
    use the latest available observations; Average Return includes those "so
    far" values, while completion-dependent stats remain limited to closed
    horizons.

    Each horizon also records the exact month of its terminal close, and the
    payload carries decision aggregates for the backtest modal: positive-close
    rate, median/average returns, horizon-consistent MAE, median 1y peak and
    time-to-peak, plus the unconditional 12-month base rate of the same series.
    """
    close = _normalize_weekly_price_index(close)
    if high is not None:
        high = _normalize_weekly_price_index(high)
    if low is not None:
        low = _normalize_weekly_price_index(low)

    rsi = RSIIndicator(close=close.astype(float), window=14).rsi()
    # The live signal rounds RSI to the nearest integer before comparing it with
    # the per-asset threshold. RSI is positive, so floor(x + .5) is equivalent.
    rounded = rsi.map(lambda value: math.floor(float(value) + 0.5) if pd.notna(value) else math.nan)
    in_buy_zone = rounded <= int(buy_threshold)
    if monthly_cap is not None:
        # Per-asset monthly gate (buy_mensal): the entry zone also requires the
        # in-progress monthly RSI (rounded like the weekly one) at or below the
        # cap — the same rule the live signal applies. NaN monthly (fewer than
        # `window` monthly bars) compares False, so no entry can happen there.
        monthly_rounded = _monthly_rsi_at_week(close).map(
            lambda value: math.floor(float(value) + 0.5) if pd.notna(value) else math.nan
        )
        in_buy_zone = in_buy_zone & (monthly_rounded <= int(monthly_cap))
    entries_mask = in_buy_zone & ~in_buy_zone.shift(1, fill_value=False) & rounded.shift(1).notna()

    peak_series = close
    peak_basis = "Weekly close"
    if high is not None:
        aligned_high = high.reindex(close.index).astype(float)
        aligned_high = aligned_high.where(aligned_high > 0)
        if aligned_high.notna().any():
            peak_series = aligned_high.fillna(close)
            peak_basis = "Weekly high"

    drawdown_series = close
    drawdown_basis = "Weekly close"
    if low is not None:
        aligned_low = low.reindex(close.index).astype(float)
        aligned_low = aligned_low.where(aligned_low > 0)
        if aligned_low.notna().any():
            drawdown_series = aligned_low.fillna(close)
            drawdown_basis = "Weekly low"

    observations = []
    last_date = pd.Timestamp(close.index[-1])
    entry_dates = [pd.Timestamp(value) for value in rounded.index[entries_mask]]
    for entry_index, entry_date in enumerate(entry_dates):
        entry_date = pd.Timestamp(entry_date)
        entry_price = float(close.loc[entry_date])
        next_entry_date = (
            entry_dates[entry_index + 1]
            if entry_index + 1 < len(entry_dates) else None
        )
        entry_candle_high = float(peak_series.loc[entry_date])
        scale_entries = _find_scaled_entries(
            close=close,
            weekly_high=peak_series,
            weekly_low=drawdown_series,
            entry_date=entry_date,
            entry_price=entry_price,
            entry_candle_high=entry_candle_high,
            next_entry_date=next_entry_date,
        )
        fills = [entry_price] + [float(item["buy"]) for item in scale_entries]
        average_buy = sum(fills) / len(fills)
        horizon_entry_date = (
            pd.Timestamp(scale_entries[-1]["entry_date"])
            if scale_entries else entry_date
        )
        observation = {
            "entry": entry_date.strftime("%Y-%m"),
            "entry_date": entry_date.strftime("%Y-%m-%d"),
            "buy": _round_px(entry_price),
            "average_buy": _round_px(average_buy),
            "scale_count": len(scale_entries),
            "scale_entries": scale_entries,
            "horizon_entry": horizon_entry_date.strftime("%Y-%m"),
            "horizon_entry_date": horizon_entry_date.strftime("%Y-%m-%d"),
            "weeks_observed": min(
                int((last_date - horizon_entry_date).days // 7), 260
            ),
        }
        for years in (1, 2, 3, 5):
            horizon_end = horizon_entry_date + pd.DateOffset(years=years)
            complete = bool(last_date >= horizon_end)
            path_close = close[
                (close.index > horizon_entry_date) & (close.index <= horizon_end)
            ]
            path_peak = peak_series[
                (peak_series.index > horizon_entry_date)
                & (peak_series.index <= horizon_end)
            ]
            path_drawdown = drawdown_series[
                (drawdown_series.index > horizon_entry_date)
                & (drawdown_series.index <= horizon_end)
            ]
            observed_peak = float(path_peak.max()) if not path_peak.empty else average_buy
            peak_price = max(average_buy, observed_peak)
            peak_date = (
                pd.Timestamp(path_peak.idxmax())
                if not path_peak.empty and observed_peak > average_buy
                else horizon_entry_date
            )
            observation[f"max_return_{years}y"] = round(
                (peak_price / average_buy - 1.0) * 100.0, 1
            )
            observation[f"peak_month_{years}y"] = peak_date.strftime("%Y-%m")
            trough_price = (
                min(average_buy, float(path_drawdown.min()))
                if not path_drawdown.empty else average_buy
            )
            observation[f"mae_{years}y"] = round(
                (trough_price / average_buy - 1.0) * 100.0, 1
            )
            if complete and not path_close.empty:
                terminal_price = float(path_close.iloc[-1])
                terminal_date = pd.Timestamp(path_close.index[-1])
            else:
                terminal_price = float(close.iloc[-1])
                terminal_date = last_date
            observation[f"return_{years}y"] = round(
                (terminal_price / average_buy - 1.0) * 100.0, 1
            )
            observation[f"close_month_{years}y"] = terminal_date.strftime("%Y-%m")
            observation[f"complete_{years}y"] = complete

        observations.append(observation)

    completed_counts = {}
    return_counts = {}
    average_returns = {}
    median_returns = {}
    average_maes = {}
    median_maes = {}
    for years in (1, 2, 3, 5):
        completed = [item for item in observations if item[f"complete_{years}y"]]
        completed_counts[years] = len(completed)
        return_sample = [
            item[f"return_{years}y"]
            for item in observations
            if item.get(f"return_{years}y") is not None
        ]
        return_counts[years] = len(return_sample)
        maes = [item[f"mae_{years}y"] for item in completed]
        average_returns[years] = (
            round(sum(return_sample) / len(return_sample), 1)
            if return_sample else None
        )
        median_returns[years] = (
            round(float(statistics.median(return_sample)), 1)
            if return_sample else None
        )
        average_maes[years] = round(sum(maes) / len(maes), 1) if maes else None
        median_maes[years] = round(float(statistics.median(maes)), 1) if maes else None

    # The headline decision stats all use completed 1y horizons only.
    completed_1y = [item for item in observations if item["complete_1y"]]
    closes_1y = [item["return_1y"] for item in completed_1y]
    peaks_1y = [item["max_return_1y"] for item in completed_1y]
    positive_count_1y = sum(1 for value in closes_1y if value > 0)
    positive_rate_1y = (
        round(100.0 * positive_count_1y / len(closes_1y), 1)
        if closes_1y else None
    )
    # 2Y win rate mirrors the 1Y logic, restricted to completed 2y horizons.
    closes_2y = [item["return_2y"] for item in observations if item["complete_2y"]]
    positive_count_2y = sum(1 for value in closes_2y if value > 0)
    positive_rate_2y = (
        round(100.0 * positive_count_2y / len(closes_2y), 1)
        if closes_2y else None
    )
    months_to_peak_1y = []
    for item in completed_1y:
        if item["max_return_1y"] <= 0:
            continue
        entry_year, entry_month = (
            int(part) for part in item["horizon_entry"].split("-")
        )
        peak_year, peak_month = (int(part) for part in item["peak_month_1y"].split("-"))
        months_to_peak_1y.append((peak_year - entry_year) * 12 + (peak_month - entry_month))

    # Unconditional 12-month forward return of every week in the same series:
    # the base rate the RSI entries must beat to show an edge.
    base_12m = None
    if len(close) >= 105:
        values = [float(v) for v in close.values]
        forward = [
            (values[i + 52] / values[i] - 1.0) * 100.0
            for i in range(len(values) - 52)
        ]
        base_12m = {
            "avg": round(sum(forward) / len(forward), 1),
            "med": round(float(statistics.median(forward)), 1),
            "n": len(forward),
        }

    return {
        "threshold": int(buy_threshold),
        "monthly_cap": None if monthly_cap is None else int(monthly_cap),
        "count": len(observations),
        "scaled_entry_count": sum(
            item["scale_count"] for item in observations
        ),
        "scaled_operation_count": sum(
            1 for item in observations if item["scale_count"] > 0
        ),
        "completed_1y": completed_counts[1],
        "completed_2y": completed_counts[2],
        "completed_3y": completed_counts[3],
        "completed_5y": completed_counts[5],
        "return_count_1y": return_counts[1],
        "return_count_2y": return_counts[2],
        "return_count_3y": return_counts[3],
        "return_count_5y": return_counts[5],
        "avg_return_1y": average_returns[1],
        "avg_return_2y": average_returns[2],
        "avg_return_3y": average_returns[3],
        "avg_return_5y": average_returns[5],
        "positive_count_1y": positive_count_1y,
        "positive_rate_1y": positive_rate_1y,
        "positive_count_2y": positive_count_2y,
        "positive_rate_2y": positive_rate_2y,
        "med_return_1y": median_returns[1],
        "med_return_2y": median_returns[2],
        "med_return_3y": median_returns[3],
        "med_return_5y": median_returns[5],
        "avg_mae_1y": average_maes[1],
        "avg_mae_2y": average_maes[2],
        "avg_mae_3y": average_maes[3],
        "avg_mae_5y": average_maes[5],
        "med_mae_1y": median_maes[1],
        "med_mae_2y": median_maes[2],
        "med_mae_3y": median_maes[3],
        "med_mae_5y": median_maes[5],
        "med_peak_1y": round(float(statistics.median(peaks_1y)), 1) if peaks_1y else None,
        "avg_peak_1y": round(sum(peaks_1y) / len(peaks_1y), 1) if peaks_1y else None,
        "med_months_to_peak_1y": (
            round(float(statistics.median(months_to_peak_1y)), 1)
            if months_to_peak_1y else None
        ),
        "base_12m": base_12m,
        "peak_basis": peak_basis,
        "drawdown_basis": drawdown_basis,
        "entries": observations,
    }


def _window_cagr(close: pd.Series, years_back: int) -> Optional[float]:
    """CAGR over the last ``years_back`` years of a weekly close series, in percent.

    ``None`` when the history does not reach back that far (two weeks of slack
    absorb weekly bar alignment), so a short-lived asset never shows a window
    CAGR computed over less time than its label says."""
    cut = close.index[-1] - pd.DateOffset(years=years_back)
    if close.index[0] > cut + pd.Timedelta(days=14):
        return None
    base = close[close.index <= cut]
    start_ts, start_px = (base.index[-1], float(base.iloc[-1])) if len(base) else (close.index[0], float(close.iloc[0]))
    span = (close.index[-1] - start_ts).days / 365.25
    if span <= 0 or start_px <= 0:
        return None
    return round(((float(close.iloc[-1]) / start_px) ** (1.0 / span) - 1.0) * 100, 1)


def _cagr_span(value: float, title: str) -> str:
    """Signed, colored CAGR value for the matrix cells."""
    cls = "cagr-pos" if value > 0 else "cagr-neg" if value < 0 else "cagr-flat"
    return (f'<span class="cagr-value {cls}" title="{escape(title, quote=True)}">'
            f'{"+" if value > 0 else ""}{_format_percent(value)}</span>')


def _build_dd_entry(close: pd.Series, key: str, name: str, setor: str,
                    anos: int, min_points: int, fonte: str = "Yahoo",
                    buy_threshold: int = 30,
                    high: Optional[pd.Series] = None,
                    low: Optional[pd.Series] = None,
                    monthly_cap: Optional[int] = None) -> Optional[dict]:
    """Build one drawdown payload entry from a raw weekly Close series.

    Returns ``None`` when the history is too short. Pure computation — shared by
    the batched and single-fetch paths so both yield identical entries."""
    close = close.dropna()
    close = close[close > 0]
    if len(close) < min_points:
        return None
    adjustment = "Native close" if fonte == "CoinMetrics" else "Auto-adjusted close"
    if setor == "Brasil":
        original_start = close.index[0]
        close = _trim_brazilian_adjustment_breaks(close, key)
        if close.index[0] != original_start:
            adjustment = "Auto-adjusted + break trim"
        if len(close) < min_points:
            return None
    # Limita à janela dos últimos `anos` (bounda o tamanho do payload).
    cutoff = close.index[-1] - pd.DateOffset(years=anos)
    trimmed = close[close.index >= cutoff]
    if len(trimmed) >= min_points:
        close = trimmed

    ath = close.cummax()
    dd = (close / ath - 1.0) * 100.0

    max_dd = float(dd.min())
    max_dd_ts = dd.idxmin()
    cur_dd = float(dd.iloc[-1])
    years = max((close.index[-1] - close.index[0]).days / 365.25, 0.01)
    cagr = (float(close.iloc[-1]) / float(close.iloc[0])) ** (1.0 / years) - 1.0
    as_of = pd.Timestamp(close.index[-1])

    return {
        "name": name,
        "tk": key,
        "moeda": _dd_currency(setor),
        "fonte": fonte,
        "grupo": setor,
        "years": round(years, 1),
        "start": close.index[0].strftime("%Y-%m-%d"),
        "as_of": as_of.strftime("%Y-%m-%d"),
        "price_as_of": close.attrs.get("price_as_of"),
        "bars": int(len(close)),
        "requested_years": int(anos),
        "adjustment": adjustment,
        "p": [_round_px(v) for v in close.values],
        "bt": _build_rsi_backtest(close, buy_threshold, high=high, low=low,
                                  monthly_cap=monthly_cap),
        "st": {
            "pn": round(float(close.iloc[-1]), 2),
            "cd": round(cur_dd, 1),
            "md": round(max_dd, 1),
            "mdd": f"{_MONTH_ABBR[max_dd_ts.month]}/{max_dd_ts.year}",
            "p75": round(float(dd.quantile(0.25)), 1),
            "p90": round(float(dd.quantile(0.10)), 1),
            "p95": round(float(dd.quantile(0.05)), 1),
            "uw": round(float((dd < -0.1).mean() * 100), 0),
            "cagr": round(cagr * 100, 1),
            "c5": _window_cagr(close, 5),
            "c10": _window_cagr(close, 10),
        },
    }


def _splice_live_price(close: pd.Series, live_price: float) -> pd.Series:
    """Use the table's live Yahoo price as the latest point of a CoinMetrics series.

    CoinMetrics PriceUSD only publishes completed UTC days, so its last point
    lags the live price shown in the table. The in-progress week (weekly labels
    mark the Monday the bucket starts) takes the live price: replaced when
    CoinMetrics already has that week, appended when the week just started.
    The history itself stays CoinMetrics."""
    now = pd.Timestamp.now(tz="UTC").tz_convert(None)
    week = now.normalize() - pd.Timedelta(days=now.weekday())
    out = close.copy()
    if not out.empty and out.index[-1] > week:
        return close
    out.loc[week] = float(live_price)
    out = out.sort_index()
    out.attrs = dict(close.attrs)
    out.attrs["price_as_of"] = now.isoformat(timespec="minutes") + "Z"
    return out


def build_drawdown_data(df: pd.DataFrame, anos: int = 30, min_points: int = 40) -> Dict[str, dict]:
    """Bulk-download long weekly history for every asset and build the drawdown payload.

    Returns a dict keyed by the normalized ticker (matching ``df['Ticker']``).
    Uses one batched download (a few HTTP calls) instead of one request per
    asset, with a single-fetch fallback for any symbol the batch misses. Only
    the price series + precomputed stats are stored; the browser derives the ATH
    (cummax) and drawdown curve from the prices to keep the payload small.
    """
    # (normalized_key, setor, yahoo_symbol, name, rolling_5y_drawdown,
    # buy_threshold, monthly_cap) for
    # each asset row. The rolling value is calculated with the RSI snapshot
    # series and remains intentionally distinct from the long-history DD.
    specs = []
    for _, r in df.iterrows():
        key = str(r["Ticker"])
        setor = str(r.get("Setor", ""))
        yahoo_symbol = str(r.get("Yahoo_Ticker") or _yahoo_symbol(key, setor))
        raw_dd_5y = r.get("Drawdown_Pct")
        dd_5y = None if raw_dd_5y is None or pd.isna(raw_dd_5y) else float(raw_dd_5y)
        raw_mcap = r.get("Buy_Mensal")
        monthly_cap = None if raw_mcap is None or pd.isna(raw_mcap) else int(raw_mcap)
        raw_live = r.get("Weekly_Close")
        live_price = (
            None if raw_live is None or pd.isna(raw_live) or float(raw_live) <= 0
            else float(raw_live)
        )
        specs.append((
            key, setor, yahoo_symbol, str(r["Name"]), dd_5y,
            int(r.get("Buy_Threshold", 30)), monthly_cap, live_price,
        ))

    # CoinMetrics remains the primary crypto close source. Yahoo is included in
    # the same batch so its weekly High/Low can supply the intraperiod scale
    # triggers that CoinMetrics PriceUSD does not expose.
    # Assets flagged rebuild_adjusted have broken Yahoo adjusted bars; their
    # weekly history is rebuilt from raw close + dividends instead.
    rebuilt = {str(a["ticker"]) for a in assets if a.get("rebuild_adjusted")}
    # Assets with ratio_breaks / history_start get their Yahoo bars rescaled or
    # cut before the drawdown (and the backtest built on it) is computed.
    fixed = {str(a["ticker"]): a for a in assets if a.get("ratio_breaks") or a.get("history_start")}
    batch = _download_batch([s[2] for s in specs if s[2] not in rebuilt], interval="1wk", period="max")

    data: Dict[str, dict] = {}
    total = len(specs)
    fallbacks = 0
    for pos, (key, setor, sym, name, dd_5y, buy_threshold, monthly_cap, live_price) in enumerate(specs, start=1):
        try:
            fonte = "Yahoo"
            live_src = None
            high = None
            low = None
            if setor == "Cripto":
                cm_asset = key.lower()
                yahoo_sub = batch.get(sym)
                try:
                    close = coinmetrics_weekly_price_series(cm_asset)
                    if len(close.dropna()) < min_points:
                        raise RuntimeError(
                            f"CoinMetrics returned only {len(close.dropna())} weekly points "
                            f"(need {min_points})"
                        )
                    if yahoo_sub is not None:
                        high = yahoo_sub.get("High")
                        low = yahoo_sub.get("Low")
                    fonte = "CoinMetrics"
                    # Keep the modal's last price in step with the table.
                    if live_price is not None:
                        close = _splice_live_price(close, live_price)
                        live_src = "Yahoo"
                except Exception as cm_exc:
                    print(f"  [WARN] drawdown CoinMetrics {cm_asset}: {cm_exc}")
                    if yahoo_sub is not None and "Close" in yahoo_sub.columns:
                        close = yahoo_sub["Close"]
                        high = yahoo_sub.get("High")
                        low = yahoo_sub.get("Low")
                    else:
                        history = yf.Ticker(sym).history(period="max", interval="1wk")
                        close = history["Close"]
                        high = history.get("High")
                        low = history.get("Low")
                    fonte = "Yahoo fallback"
                    fallbacks += 1
            elif sym in rebuilt:
                history = rebuilt_adjusted_history(sym, period="max")["1wk"]
                close = history["Close"]
                high = history["High"]
                low = history["Low"]
            else:
                sub = batch.get(sym)
                if sub is not None and "Close" in sub.columns:
                    close = sub["Close"]
                    high = sub.get("High")
                    low = sub.get("Low")
                else:
                    # Missing from the batch -> single-ticker retry.
                    history = yf.Ticker(sym).history(period="max", interval="1wk")
                    close = history["Close"]
                    high = history.get("High")
                    low = history.get("Low")
                    fonte = "Yahoo fallback"
                    fallbacks += 1
            if sym in fixed:
                bars = {"Close": close, "High": high, "Low": low}
                frame = fix_price_history(pd.DataFrame({k: v for k, v in bars.items() if v is not None}), fixed[sym])
                close, high, low = frame["Close"], frame.get("High"), frame.get("Low")

            entry = _build_dd_entry(
                close, key, name, setor, anos, min_points, fonte, buy_threshold,
                high=high, low=low, monthly_cap=monthly_cap,
            )
            if entry is None:
                print(f"  [skip] {sym}: histórico curto")
                continue
            if setor == "Cripto" and fonte == "CoinMetrics" and high is not None:
                entry["bt"]["scale_ohlc_source"] = "Yahoo"
            if sym in rebuilt:
                entry["adjustment"] = entry["adjustment"].replace("Auto-adjusted", "Rebuilt adjusted")
            if sym in fixed:
                entry["adjustment"] += " + ratio fix"
            if live_src:
                entry["live_src"] = live_src
            # The table's Drawdown_Pct is intentionally a rolling five-year
            # measure. Preserve it in the modal payload alongside the long
            # history drawdown so both perspectives remain visible.
            if dd_5y is not None and not pd.isna(dd_5y):
                entry["st"]["cd5"] = round(float(dd_5y), 1)
            data[key] = entry
            print(f"  [ok] ({pos}/{total}) {sym}: {len(entry['p'])} pts ({fonte})")
        except Exception as exc:
            print(f"  [WARN] drawdown {sym}: {exc}")

    if fallbacks:
        print(f"  [batch] drawdown: {fallbacks} via single-fetch fallback")
    return data


def fetch_onchain_data() -> Dict:
    """Fetch on-chain MVRV for BTC and ETH."""
    data = {}
    for coin, classifier in [("BTC", classify_mvrv_btc), ("ETH", classify_mvrv_eth)]:
        try:
            price, realized, mvrv, cap, sply = coinmetrics_price_realized_mvrv(
                coin.lower(),
                verify_ssl=False,
            )
            cls = classifier(mvrv)
            data[coin] = {
                "price": price,
                "realized": realized,
                "mvrv": mvrv,
                "cap": cap,
                "supply": sply,
                "pct_above": (mvrv - 1.0) * 100.0,
                "zone": cls["zone"],
                "opportunity": cls["opportunity"],
                "risk": cls["risk"],
                "action": cls["action"],
            }
        except Exception as e:
            print(f"  [WARN] On-chain {coin}: {e}")
            data[coin] = None

    # Fear & Greed Index (não bloqueia caso a API falhe → None).
    data["FNG"] = fear_greed_index(verify_ssl=False)

    return data


# ==============================================================
# HTML GENERATION — V2 Professional Financial Terminal
# ==============================================================
def _signal_class(signal: str) -> str:
    return {"UltraBuy": "sig-ultrabuy", "Buy": "sig-buy", "Neutral": "sig-neutral", "Sell": "sig-sell"}.get(signal, "sig-neutral")


def _signal_label(signal: str) -> str:
    return {"UltraBuy": "ULTRA BUY", "Buy": "BUY", "Neutral": "NEUTRAL", "Sell": "OVERBOUGHT"}.get(signal, signal)


def _zone_class(zone: str) -> str:
    z = zone.lower()
    if any(w in z for w in ("capitulation", "historic", "deep value", "buy")):
        return "zone-buy"
    if any(w in z for w in ("value", "fair", "neutral")):
        return "zone-neutral"
    if any(w in z for w in ("premium", "high risk", "overheated")):
        return "zone-warn"
    if any(w in z for w in ("euphoria", "top")):
        return "zone-danger"
    return "zone-neutral"


def _risk_class(risk: str) -> str:
    r = (risk or "").lower().replace(" ", "")
    if "medium/high" in r or ("medium" in r and "high" in r):
        return "risk-medium-high"
    if "high" in r:
        return "risk-high"
    if "medium" in r:
        return "risk-medium"
    if "low" in r:
        return "risk-low"
    return "risk-neutral"


def _format_price(val: float) -> str:
    if val >= 1000:
        return f"{val:,.0f}"
    if val >= 1:
        return f"{val:,.2f}"
    return f"{val:,.4f}"


def _format_percent(val: float) -> str:
    value = float(val)
    if abs(value) < 0.05:
        value = 0.0
    return f"{value:.1f}%"


def _format_peak_date(value: object) -> str:
    try:
        if pd.isna(value):
            return ""
        return pd.Timestamp(value).strftime("%d/%m/%Y")
    except Exception:
        return ""


def _drawdown_class(value: float) -> str:
    if value >= -10:
        return "dd-flat"
    if value >= -25:
        return "dd-mild"
    if value >= -50:
        return "dd-deep"
    return "dd-stress"


def _dd_zone(st: dict) -> Tuple[str, int]:
    """Percentile zone of the current historical drawdown: ("P95"|"P90"|"P75"|"", rank).

    Compares ``cd`` (current drawdown from the all-time high) with the P75/P90/P95
    lines of the same history, as drawn in the drawdown modal; mixing in the
    table's five-year DD would compare against a different peak. Rank sorts the
    deepest zone first, like the DD 5A column: P95=-3, P90=-2, P75=-1, none=0.
    """
    cd = st.get("cd")
    if cd is None:
        return "", 0
    for label, key, rank in (("P95", "p95", -3), ("P90", "p90", -2), ("P75", "p75", -1)):
        threshold = st.get(key)
        if threshold is not None and threshold < 0 and cd <= threshold:
            return label, rank
    return "", 0


# Monotonic id so each gauge's <linearGradient> gets a unique document id.
_gauge_gid = 0


def _gauge_svg(pct, value_text, color, grad_stops, ticks_pct, lab_min, lab_max, gid) -> str:
    """Semicircular gauge: gradient track, zone-threshold ticks, min/max labels,
    and a value arc that animates in via CSS (see ``.g-arc`` in RESEARCH_V3_CSS)."""
    pct = max(0.0, min(100.0, float(pct)))

    ticks = ""
    for tp in ticks_pct:
        a = math.pi * (1 + tp / 100.0)
        x1, y1 = 60 + 44 * math.cos(a), 60 + 44 * math.sin(a)
        x2, y2 = 60 + 56 * math.cos(a), 60 + 56 * math.sin(a)
        ticks += (f'<line class="g-tick" x1="{x1:.1f}" y1="{y1:.1f}" '
                  f'x2="{x2:.1f}" y2="{y2:.1f}" stroke-width="2.5"/>')

    last = len(grad_stops) - 1
    stops = "".join(
        f'<stop offset="{round(i / last * 100)}%" stop-color="{c}"/>'
        for i, c in enumerate(grad_stops)
    )

    return f'''<svg viewBox="0 0 120 80" class="gauge-svg" role="img">
      <defs><linearGradient id="{gid}" x1="0" y1="0" x2="1" y2="0">{stops}</linearGradient></defs>
      <path d="M 10 60 A 50 50 0 0 1 110 60" fill="none" stroke="url(#{gid})" stroke-opacity=".22" stroke-width="8" stroke-linecap="round"/>
      <path class="g-arc" style="--arc:{pct:.1f}" d="M 10 60 A 50 50 0 0 1 110 60" pathLength="100" fill="none" stroke="{color}" stroke-width="8" stroke-linecap="round"/>
      {ticks}
      <text x="60" y="54" text-anchor="middle" fill="{color}" font-size="15" font-weight="800" class="g-val">{value_text}</text>
      <text x="12" y="76" text-anchor="middle" class="g-lab" font-size="7">{lab_min}</text>
      <text x="108" y="76" text-anchor="middle" class="g-lab" font-size="7">{lab_max}</text>
    </svg>'''


def _mvrv_gauge_svg(mvrv: float, coin: str) -> str:
    """SVG semicircular gauge for MVRV (green = undervalued, red = overvalued)."""
    global _gauge_gid
    lo, hi = (0.5, 3.5) if coin == "BTC" else (0.4, 2.7)
    pct = max(0.0, min(100.0, (mvrv - lo) / (hi - lo) * 100))
    if pct < 25:
        color = "#35d08f"
    elif pct < 50:
        color = "#33c6b7"
    elif pct < 75:
        color = "#f1bc4b"
    else:
        color = "#f06f68"
    _gauge_gid += 1
    return _gauge_svg(
        pct, f"{mvrv:.3f}", color,
        ["#35d08f", "#33c6b7", "#f1bc4b", "#f06f68"],
        [25, 50, 75], f"{lo:g}", f"{hi:g}", f"g{_gauge_gid}",
    )


def _build_onchain_card(coin: str, data: Dict) -> str:
    if data is None:
        return f'''
        <div class="oc-card oc-unavailable">
          <div class="oc-card-head"><span class="oc-icon">{"₿" if coin == "BTC" else "Ξ"}</span><span class="oc-title">{coin}</span></div>
          <p class="oc-na">Data unavailable — retry outside the corporate network</p>
        </div>'''

    zone_cls = _zone_class(data["zone"])
    risk_cls = _risk_class(data["risk"])
    gauge = _mvrv_gauge_svg(data["mvrv"], coin)
    pct_sign = "+" if data["pct_above"] >= 0 else ""
    pct_cls = "pos" if data["pct_above"] >= 0 else "neg"

    return f'''
    <div class="oc-card">
      <div class="oc-card-head">
        <span class="oc-icon">{"₿" if coin == "BTC" else "Ξ"}</span>
        <span class="oc-title">{coin}</span>
        <span class="badge-zone {zone_cls}">{escape(data["zone"])}</span>
      </div>
      <div class="oc-body">
        <div class="oc-gauge">{gauge}</div>
        <div class="oc-metrics">
          <div class="oc-row"><span class="oc-k">Price</span><span class="oc-v">${_format_price(data["price"])}</span></div>
          <div class="oc-row"><span class="oc-k">Realized</span><span class="oc-v">${_format_price(data["realized"])}</span></div>
          <div class="oc-row"><span class="oc-k">MVRV</span><span class="oc-v oc-highlight">{data["mvrv"]:.4f}</span></div>
          <div class="oc-row"><span class="oc-k">vs Realized</span><span class="oc-v {pct_cls}">{pct_sign}{data["pct_above"]:.1f}%</span></div>
        </div>
      </div>
      <div class="oc-footer">
        <span class="oc-action-label">Action:</span>
        <span class="oc-action-val">{escape(data["action"])}</span>
        <span class="oc-risk-pill {risk_cls}">Risk: {escape(data["risk"])}</span>
      </div>
    </div>'''


def _fng_gauge_svg(value) -> str:
    """SVG semicircular gauge for the Fear & Greed Index (red = fear, green = greed)."""
    global _gauge_gid
    if value is None:
        return '''<svg viewBox="0 0 120 80" class="gauge-svg" role="img">
      <path d="M 10 60 A 50 50 0 0 1 110 60" fill="none" stroke="#2c3650" stroke-width="8" stroke-linecap="round"/>
      <text x="60" y="54" text-anchor="middle" fill="#64748b" font-size="15" font-weight="800" class="g-val">-</text>
    </svg>'''

    v = max(0, min(100, int(value)))
    if v < 25:
        color = "#f06f68"
    elif v < 46:
        color = "#ff7a45"
    elif v < 55:
        color = "#f1bc4b"
    elif v < 76:
        color = "#35d08f"
    else:
        color = "#4ade80"

    _gauge_gid += 1
    return _gauge_svg(
        float(v), str(v), color,
        ["#f06f68", "#ff7a45", "#f1bc4b", "#35d08f", "#4ade80"],
        [25, 46, 55, 76], "0", "100", f"g{_gauge_gid}",
    )


def _fng_class(value, classification: str) -> str:
    c = (classification or "").lower()
    if "extreme fear" in c:
        return "fg-extreme-fear"
    if "extreme greed" in c:
        return "fg-extreme-greed"
    if "fear" in c:
        return "fg-fear"
    if "greed" in c:
        return "fg-greed"
    if "neutral" in c:
        return "fg-neutral"
    # Fallback por valor caso a classificação venha vazia.
    if value is None:
        return "fg-neutral"
    v = int(value)
    if v < 25:
        return "fg-extreme-fear"
    if v < 46:
        return "fg-fear"
    if v < 55:
        return "fg-neutral"
    if v < 76:
        return "fg-greed"
    return "fg-extreme-greed"


def _fng_signal(value) -> str:
    if value is None:
        return "-"
    v = int(value)
    if v < 25:
        return "Contrarian accumulation zone"
    if v < 46:
        return "Cautious accumulation"
    if v < 55:
        return "Balanced sentiment"
    if v < 76:
        return "Momentum — stay alert"
    return "Distribution / take profit"


def _build_fng_card(data) -> str:
    """Fear & Greed card. Falls back to '-' placeholders when unavailable."""
    if not data:
        return f'''
    <div class="oc-card fg-card">
      <div class="oc-card-head">
        <span class="oc-icon">&#9878;</span>
        <span class="oc-title">Fear &amp; Greed</span>
        <span class="badge-zone fg-neutral">-</span>
      </div>
      <div class="oc-body">
        <div class="oc-gauge">{_fng_gauge_svg(None)}</div>
        <div class="oc-metrics">
          <div class="oc-row"><span class="oc-k">Index</span><span class="oc-v oc-highlight">-</span></div>
          <div class="oc-row"><span class="oc-k">Classification</span><span class="oc-v">-</span></div>
          <div class="oc-row"><span class="oc-k">7D Avg</span><span class="oc-v">-</span></div>
          <div class="oc-row"><span class="oc-k">Trend</span><span class="oc-v">-</span></div>
        </div>
      </div>
      <div class="oc-footer">
        <span class="oc-action-label">Signal:</span>
        <span class="oc-action-val">-</span>
      </div>
    </div>'''

    value = int(data["value"])
    classification = str(data.get("classification", ""))
    avg_7d = data.get("avg_7d", "-")
    delta = int(data.get("delta_7d", 0))
    fg_cls = _fng_class(value, classification)

    if delta > 0:
        trend_html = f'<span class="oc-v pos">&#9650; +{delta} vs last week</span>'
    elif delta < 0:
        trend_html = f'<span class="oc-v neg">&#9660; {delta} vs last week</span>'
    else:
        trend_html = '<span class="oc-v">&#8594; flat vs last week</span>'

    return f'''
    <div class="oc-card fg-card">
      <div class="oc-card-head">
        <span class="oc-icon">&#9878;</span>
        <span class="oc-title">Fear &amp; Greed</span>
        <span class="badge-zone {fg_cls}">{escape(classification.upper()) if classification else "-"}</span>
      </div>
      <div class="oc-body">
        <div class="oc-gauge">{_fng_gauge_svg(value)}</div>
        <div class="oc-metrics">
          <div class="oc-row"><span class="oc-k">Index</span><span class="oc-v oc-highlight">{value} / 100</span></div>
          <div class="oc-row"><span class="oc-k">Classification</span><span class="oc-v">{escape(classification) if classification else "-"}</span></div>
          <div class="oc-row"><span class="oc-k">7D Avg</span><span class="oc-v">{avg_7d}</span></div>
          <div class="oc-row"><span class="oc-k">Trend</span>{trend_html}</div>
        </div>
      </div>
      <div class="oc-footer">
        <span class="oc-action-label">Signal:</span>
        <span class="oc-action-val">{escape(_fng_signal(value))}</span>
      </div>
    </div>'''


def _market_title(market: object) -> str:
    return GROUP_TITLES.get(str(market), str(market))


def _opportunity_rank(row: pd.Series) -> tuple:
    signal_rank = {"UltraBuy": 0, "Buy": 1, "Neutral": 2, "Sell": 3}
    return (
        signal_rank.get(str(row.get("Signal", "")), 9),
        float(row.get("Weekly_RSI", 100)),
        100.0 if pd.isna(row.get("Monthly_RSI")) else float(row.get("Monthly_RSI", 100)),
        float(row.get("Drawdown_Pct", 0.0)),
    )


def _risk_rank(row: pd.Series) -> tuple:
    signal_rank = {"Sell": 0, "Neutral": 1, "Buy": 2, "UltraBuy": 3}
    return (
        signal_rank.get(str(row.get("Signal", "")), 9),
        -float(row.get("Weekly_RSI", 0)),
        -(0.0 if pd.isna(row.get("Monthly_RSI")) else float(row.get("Monthly_RSI", 0))),
        -float(row.get("Drawdown_Pct", -100.0)),
    )


def _highlight_rsi_chip(label: str, value) -> str:
    if value is None or pd.isna(value):
        return f'<span class="highlight-chip chip-rsi rz-na">{label} n/a</span>'
    v = int(value)
    return f'<span class="highlight-chip chip-rsi {_rsi_zone_cls(v)}">{label} {v}</span>'


def _build_highlight_rows(df_ranked: pd.DataFrame, rank_kind: str) -> str:
    rows_html = ""
    for index, (_, r) in enumerate(df_ranked.iterrows(), start=1):
        sig_cls = _signal_class(r["Signal"])
        sig_lbl = _signal_label(r["Signal"])
        drawdown = float(r.get("Drawdown_Pct", 0.0))
        rows_html += f'''
      <div class="highlight-row rank-{rank_kind}" data-goto="{escape(str(r["Ticker"]), quote=True)}" title="Click to locate in the RSI Matrix">
        <div class="highlight-rank">{index}</div>
        <div class="highlight-main">
          <div class="highlight-title">
            <span class="tk-badge">{escape(str(r["Ticker"]))}</span>
            <span class="highlight-name">{escape(str(r["Name"]))}</span>
          </div>
          <div class="highlight-meta">
            <span class="highlight-chip chip-market">{escape(_market_title(r.get("Setor", "")))}</span>
            {_highlight_rsi_chip("RSI W", r["Weekly_RSI"])}
            {_highlight_rsi_chip("RSI M", r["Monthly_RSI"])}
            <span class="highlight-chip chip-dd {_drawdown_class(drawdown)}">DD {_format_percent(drawdown)}</span>
          </div>
        </div>
        <div class="highlight-signal">
          <span class="signal-badge {sig_cls}">{sig_lbl}</span>
        </div>
      </div>'''
    return rows_html


def _build_executive_rankings(df: pd.DataFrame) -> str:
    opportunity = df.copy()
    opportunity["__rank"] = opportunity.apply(_opportunity_rank, axis=1)
    opportunity = opportunity.sort_values("__rank").head(5).drop(columns="__rank")

    risk = df.copy()
    risk["__rank"] = risk.apply(_risk_rank, axis=1)
    risk = risk.sort_values("__rank").head(5).drop(columns="__rank")

    return f'''
<section class="desk-highlights" aria-label="Executive rankings">
  <article class="highlight-card opportunities">
    <div class="highlight-head">
      <h2>Top Opportunities</h2>
      <span>TOP 5</span>
    </div>
    <div class="highlight-list">{_build_highlight_rows(opportunity, "opportunity")}
    </div>
  </article>
  <article class="highlight-card risks">
    <div class="highlight-head">
      <h2>Top Risks</h2>
      <span>TOP 5</span>
    </div>
    <div class="highlight-list">{_build_highlight_rows(risk, "risk")}
    </div>
  </article>
</section>'''


def _rsi_zone(v: int) -> str:
    """RSI zone bucket (mirrors the former client-side logic)."""
    if v <= 30:
        return "deep"
    if v <= 40:
        return "value"
    if v <= 50:
        return "watch"
    if v >= 70:
        return "hot"
    if v >= 60:
        return "warm"
    return "neutral"


def _rsi_meter(v) -> str:
    """RSI value + a 0-100 position track with 30/70 markers and a zone-colored dot.

    Renders a neutral 'n/a' pill when the RSI is missing (NaN) — e.g. a recently
    listed asset without enough months yet for the monthly reading."""
    if v is None or pd.isna(v):
        return (
            '<span class="rsi-meter" data-zone="na">'
            '<span class="rsi-pill" data-zone="na" title="Not enough history">n/a</span>'
            '<span class="rsi-track"><span class="rsi-tick" style="left:30%"></span>'
            '<span class="rsi-tick" style="left:70%"></span></span></span>'
        )
    v = int(v)
    zone = _rsi_zone(v)
    pos = max(3, min(97, v))
    return (
        f'<span class="rsi-meter" data-zone="{zone}">'
        f'<span class="rsi-pill" data-rsi="{v}" data-zone="{zone}">{v}</span>'
        f'<span class="rsi-track">'
        f'<span class="rsi-tick" style="left:30%"></span>'
        f'<span class="rsi-tick" style="left:70%"></span>'
        f'<span class="rsi-dot" style="left:{pos}%"></span>'
        f'</span></span>'
    )


# TradingView symbols for indices can't be reconstructed by rule — map the 5 covered.
_TV_INDEX_MAP = {
    "BVSP": "BMFBOVESPA:IBOV",
    "GSPC": "SP:SPX",
    "NDX": "NASDAQ:NDX",
    "DJI": "DJ:DJI",
    "GDAXI": "XETR:DAX",
    "SOX": "NASDAQ:SOX",
}


def _asset_links(ticker: str, setor: str, yahoo_symbol: object = None) -> tuple:
    """Build Yahoo Finance and TradingView URLs from display ticker + group.

    The DataFrame ticker is normalized for display, while ``Yahoo_Ticker`` keeps
    the raw symbol for special cases such as HYPE32196-USD.
    """
    tk = str(ticker).upper()
    raw_symbol = str(yahoo_symbol or "").strip()

    if setor == "Indices":
        yahoo_symbol_out = raw_symbol or ("^" + tk)
        tv_sym = _TV_INDEX_MAP.get(tk)
    elif setor == "Cripto":
        yahoo_symbol_out = raw_symbol or (tk + "-USD")
        tv_sym = f"{tk}USD"
    elif setor == "Brasil":
        yahoo_symbol_out = raw_symbol or (tk + ".SA")
        tv_sym = f"BMFBOVESPA:{tk}"
    elif setor == "Moeda":
        yahoo_symbol_out = raw_symbol or tk
        tv_sym = "FX_IDC:USDBRL" if tk == "BRL=X" else None
    else:  # EUA and anything else: plain symbol
        yahoo_symbol_out = raw_symbol or tk
        tv_sym = tk.replace("-", ".")

    yahoo = f"https://finance.yahoo.com/quote/{quote(yahoo_symbol_out, safe='')}"
    tv_url = None
    if tv_sym:
        tv_url = f"https://www.tradingview.com/chart/?symbol={quote(tv_sym, safe='')}"
    return yahoo, tv_url


def _volume_badge(vol_high: object, vol_ratio: object) -> str:
    """Weekly-volume confirmation badge: last closed week vs mean of prior 4 weeks."""
    if vol_ratio is None or pd.isna(vol_ratio):
        return '<span class="vol-na">—</span>'
    ratio_txt = f"{float(vol_ratio):.1f}×"
    if bool(vol_high):
        return f'<span class="vol-badge vol-high">▲ High <small>{ratio_txt}</small></span>'
    return f'<span class="vol-badge vol-low">▼ Low <small>{ratio_txt}</small></span>'


# Industry-sector presentation metadata: icon + accent color per sector.
SECTOR_META = {
    "Technology":      ("💻", "#43d7e8"),
    "Semiconductors":  ("🔬", "#6fa8ff"),
    "Financials":      ("🏦", "#35d08f"),
    "Healthcare":      ("🩺", "#f472b6"),
    "Consumer":        ("🛒", "#f1bc4b"),
    "Industrials":     ("⚙️", "#a78bfa"),
    "Energy":          ("🛢️", "#ff8a5c"),
    "Utilities":       ("⚡", "#facc15"),
    "Materials":       ("🪨", "#94a3b8"),
    "Telecom & Media": ("📡", "#22d3ee"),
    "Agribusiness":    ("🌾", "#84cc16"),
    "Real Estate":     ("🏢", "#e879a0"),
}


def _sector_badge(industria: str) -> str:
    """Compact inline sector pill for the Name cell (equities only)."""
    if not industria:
        return ""
    icon, color = SECTOR_META.get(industria, ("📦", "#94a3b8"))
    return (f'<span class="sec-tag" style="--sc:{color}">{icon} '
            f'{escape(industria)}</span>')


def _rsi_zone_cls(v: int) -> str:
    if v <= 30:
        return "rz-green"
    if v <= 45:
        return "rz-teal"
    if v < 65:
        return "rz-blue"
    if v < 70:
        return "rz-yellow"
    return "rz-red"


def _build_sector_pulse(df: pd.DataFrame) -> tuple:
    """Build the Sector Pulse card grid + sector filter chips for BR/US equities.

    Returns (pulse_section_html, sector_filter_html). Empty strings if there are
    no equities with sector metadata.
    """
    eq = df[df["Setor"].isin(["Brasil", "EUA"]) & (df.get("Industria", "") != "")].copy()
    if eq.empty:
        return "", ""

    order = eq.groupby("Industria").size().sort_values(ascending=False).index.tolist()

    cards = ""
    for sec in order:
        sub = eq[eq["Industria"] == sec]
        icon, color = SECTOR_META.get(sec, ("📦", "#94a3b8"))
        n = len(sub)
        counts = sub["Signal"].value_counts().to_dict()
        ops = counts.get("UltraBuy", 0) + counts.get("Buy", 0)
        neu = counts.get("Neutral", 0)
        sell = counts.get("Sell", 0)
        avg_rsi = int(round(sub["Weekly_RSI"].mean()))
        monthly_values = sub["Monthly_RSI"].dropna()
        avg_rsi_m = None if monthly_values.empty else int(round(monthly_values.mean()))
        avg_rsi_m_html = (
            '<b class="rz-na">n/a</b>'
            if avg_rsi_m is None
            else f'<b class="{_rsi_zone_cls(avg_rsi_m)}">{avg_rsi_m}</b>'
        )
        best = sub.sort_values("Weekly_RSI").iloc[0]
        n_br = int((sub["Setor"] == "Brasil").sum())
        n_us = n - n_br
        seg = ""
        for cnt, cls in ((ops, "seg-g"), (neu, "seg-b"), (sell, "seg-r")):
            if cnt:
                seg += f'<span class="{cls}" style="flex:{cnt}"></span>'
        mkt = ""
        if n_br:
            mkt += f'🇧🇷 {n_br} '
        if n_us:
            mkt += f'🇺🇸 {n_us}'
        cards += f'''
        <div class="sec-card" data-sector-card="{escape(sec)}" role="button" tabindex="0" style="--sc:{color}">
          <div class="sc-head"><span class="sc-ico">{icon}</span><span class="sc-name">{escape(sec)}</span><span class="sc-n">{n}</span></div>
          <div class="sc-bar">{seg}</div>
          <div class="sc-stats">
            <span><b class="{_rsi_zone_cls(avg_rsi)}">{avg_rsi}</b> avg RSI W</span>
            <span>{avg_rsi_m_html} avg RSI M</span>
            <span class="sc-flow"><b>{ops}</b> buy · <b>{sell}</b> OVERBOUGHT</span>
          </div>
          <div class="sc-foot">
            <span class="sc-mkt">{mkt.strip()}</span>
            <span class="sc-best">Lowest <b>{escape(str(best["Ticker"]))}</b> <i class="{_rsi_zone_cls(int(best["Weekly_RSI"]))}">{int(best["Weekly_RSI"])}</i></span>
          </div>
        </div>'''

    pulse = f'''
  <h2 class="section-title" id="sectors">Sector Pulse <span class="sp-hint">equities · click to filter</span></h2>
  <div class="sector-grid">{cards}</div>'''

    chips = ('<div class="filter-group sector-filter"><label>Filter Sector</label>'
             '<button class="fbtn sec-chip active" data-sector="all" style="--sc:var(--rm-cyan)">All Sectors</button>')
    for sec in order:
        icon, color = SECTOR_META.get(sec, ("📦", "#94a3b8"))
        chips += (f'<button class="fbtn sec-chip" data-sector="{escape(sec)}" style="--sc:{color}">'
                  f'{icon} {escape(sec)} <span class="fc">{len(eq[eq["Industria"]==sec])}</span></button>')
    chips += "</div>"

    return pulse, chips


def _build_sector_rows(df_sector: pd.DataFrame, market_key: str, dd_data: dict | None = None,
                       show_sector: bool = False) -> str:
    dd_data = dd_data or {}
    rows_html = ""
    for sig in SIGNAL_ORDER:
        sub = df_sector[df_sector["Signal"] == sig].copy()
        if sub.empty:
            continue
        if sig in ["UltraBuy", "Buy"]:
            sub = sub.sort_values(["Weekly_RSI", "Monthly_RSI"], ascending=[True, True])
        elif sig == "Sell":
            sub = sub.sort_values(["Weekly_RSI", "Monthly_RSI"], ascending=[False, False])
        else:
            sub = sub.sort_values(["Weekly_RSI", "Monthly_RSI"], ascending=[True, True])

        for _, r in sub.iterrows():
            sig_cls = _signal_class(r["Signal"])
            sig_lbl = _signal_label(r["Signal"])
            rsi_w = r["Weekly_RSI"]
            rsi_m = r["Monthly_RSI"]
            # Per-asset monthly gate (buy_mensal): keep the rule visible on the
            # signal badge, and call out explicitly when it is the gate (not the
            # weekly RSI) holding the entry back.
            gate_raw = r.get("Buy_Mensal")
            gate = None if gate_raw is None or pd.isna(gate_raw) else int(gate_raw)
            sig_title = ""
            gate_badge = ""
            if gate is not None:
                buy_thr = int(r.get("Buy_Threshold", 30))
                rsi_m_txt = "n/a" if pd.isna(rsi_m) else str(int(rsi_m))
                blocked = (
                    str(r["Signal"]) == "Neutral"
                    and not pd.isna(rsi_w) and int(rsi_w) <= buy_thr
                )
                if blocked:
                    title_txt = (
                        f"Buy blocked by the monthly filter: weekly RSI {int(rsi_w)} is inside "
                        f"the buy zone (≤ {buy_thr}) but monthly RSI {rsi_m_txt} > {gate} (buy_mensal)"
                    )
                else:
                    title_txt = (
                        f"Entry rule for this asset: weekly RSI ≤ {buy_thr} AND "
                        f"monthly RSI ≤ {gate} (buy_mensal filter)"
                    )
                sig_title = f' title="{escape(title_txt, quote=True)}"'
                gate_badge = f'<i class="mgate{" mgate-block" if blocked else ""}">M{gate}</i>'
            drawdown = float(r.get("Drawdown_Pct", 0.0))
            vol_ratio = r.get("Vol_Ratio")
            vol_sort = "-1" if vol_ratio is None or pd.isna(vol_ratio) else f"{float(vol_ratio):.6f}"
            dd_cls = _drawdown_class(drawdown)
            peak_date = _format_peak_date(r.get("Peak_Date"))
            peak_close = _format_price(float(r.get("Peak_Close", r["Weekly_Close"])))
            peak_meta = f"5Y peak close: {peak_close}"
            if peak_date:
                peak_meta += f" | Date: {peak_date}"
            yahoo_url, tv_url = _asset_links(
                r["Ticker"],
                str(r.get("Setor", "")),
                r.get("Yahoo_Ticker"),
            )
            tkey = str(r["Ticker"])
            dd_entry = dd_data.get(tkey)
            cagr_sort = "-999"  # no DD history: sinks to the bottom when sorted highest-first
            cagr_attr = ""  # no DD history: excluded whenever a CAGR filter is active
            cagr_cell = '<span class="dd-na">-</span>'
            window_cells = {5: ("-999", '<span class="dd-na">—</span>'), 10: ("-999", '<span class="dd-na">—</span>')}
            c10_attr = ""  # under 10 years of history: excluded whenever a CAGR 10A filter is active
            c5_attr = ""  # under 5 years of history: ranked last by Filter Setup Buy
            rsiw_attr = "" if pd.isna(rsi_w) else f"{float(rsi_w):.1f}"
            zone_sort = "1"  # no drawdown history: below "no zone" (0) when sorted deepest-first
            zone_attr = ""  # outside every zone: hidden whenever a Filter Zone choice is active
            zone_cell = '<span class="dd-na">—</span>'
            if dd_entry:
                cagr = float(dd_entry["st"]["cagr"])
                since = pd.Timestamp(dd_entry["start"]).strftime("%b %Y")
                cagr_title = (
                    f'CAGR since {since}: {float(dd_entry["years"]):.1f} years of history '
                    f'({dd_entry.get("fonte", "Yahoo")})'
                )
                cagr_cell = _cagr_span(cagr, cagr_title)
                cagr_sort = f"{cagr:.6f}"
                cagr_attr = f"{cagr:.1f}"
                for n in (5, 10):
                    value = dd_entry["st"].get(f"c{n}")
                    if value is None:
                        window_cells[n] = ("-999", f'<span class="dd-na" title="Less than {n} years of history">—</span>')
                    else:
                        window_cells[n] = (f"{value:.6f}", _cagr_span(float(value), f"CAGR over the last {n} years"))
                if dd_entry["st"].get("c10") is not None:
                    c10_attr = f'{float(dd_entry["st"]["c10"]):.1f}'
                if dd_entry["st"].get("c5") is not None:
                    c5_attr = f'{float(dd_entry["st"]["c5"]):.1f}'
                st = dd_entry["st"]
                zone_label, zone_rank = _dd_zone(st)
                zone_sort = str(zone_rank)
                zone_attr = zone_label.lower()
                zone_title = (
                    f'Historical DD {_format_percent(st["cd"])} vs its {float(dd_entry["years"]):.1f}-year '
                    f'history: P75 {_format_percent(st["p75"])} · P90 {_format_percent(st["p90"])} · '
                    f'P95 {_format_percent(st["p95"])}'
                )
                zone_cell = (
                    f'<span class="zone-pill zone-{zone_label.lower()}" title="{escape(zone_title, quote=True)}">{zone_label}</span>'
                    if zone_label
                    else f'<span class="zone-none" title="{escape(zone_title, quote=True)}">—</span>'
                )
                chart_cell = (
                    f'<button class="dd-ico" type="button" data-dd="{escape(tkey, quote=True)}" '
                    f'title="Historical drawdown" aria-label="Historical drawdown of {escape(str(r["Name"]), quote=True)}">'
                    f'{_DD_ICON}</button>'
                )
                backtest_cell = (
                    f'<button class="bt-ico" type="button" data-bt="{escape(tkey, quote=True)}" '
                    f'title="Open RSI backtest" aria-label="Open RSI backtest for {escape(str(r["Name"]), quote=True)} in a new window">'
                    f'{_BT_ICON}</button>'
                )
            else:
                chart_cell = '<span class="dd-na">—</span>'
                backtest_cell = '<span class="dd-na">—</span>'
            industria = str(r.get("Industria", "")) if show_sector else ""
            sector_attr = f' data-sector="{escape(industria, quote=True)}"' if show_sector else ""
            asset_name = str(r["Name"])
            premium = "s" if r.get("Premium", False) else "n"
            favorite_icon = (
                '<span class="favorite-star" role="img" aria-label="Favorita" title="Favorita">★</span>'
                if premium == "s" else ""
            )
            priority = _buy_priority(market_key, dd_entry, rsi_w)
            priority_cell = '<span class="dd-na">—</span>'
            if priority:
                priority_cell = (
                    f'<span class="priority-stars" role="img" aria-label="Prioridade {priority} de 5" '
                    f'title="{priority}/5 · {PRIORITY_HINT}">{"★" * priority}'
                    f'<span class="unfilled">{"☆" * (5 - priority)}</span></span>'
                )
            name_inner = (
                f'<span class="cn-txt" title="{escape(asset_name, quote=True)}">'
                f'{escape(asset_name)}</span>'
            )
            sector_html = _sector_badge(industria) if industria else '<span class="sec-na">-</span>'
            sector_sort = industria.lower() if industria else ""
            rows_html += f'''
            <tr class="asset-row" data-premium="{premium}" data-signal="{r['Signal']}" data-market="{escape(market_key)}"{sector_attr} data-ticker="{escape(str(r['Ticker']).lower())}" data-name="{escape(str(r['Name']).lower())}" data-peak-close="{escape(peak_close, quote=True)}" data-peak-date="{escape(peak_date, quote=True)}" data-dd="{escape(_format_percent(drawdown), quote=True)}" data-cagr="{cagr_attr}" data-cagr10="{c10_attr}" data-cagr5="{c5_attr}" data-rsiw="{rsiw_attr}" data-ddzone="{zone_attr}" data-yahoo="{escape(yahoo_url, quote=True)}" data-tv="{escape(tv_url or '', quote=True)}">
              <td class="col-tk"><span class="tk-badge">{escape(str(r['Ticker']))}</span></td>
              <td class="col-name" data-sort="{escape(asset_name, quote=True)}"><div class="name-cell">{favorite_icon}{name_inner}</div></td>
              <td class="col-sector" data-sort="{escape(sector_sort, quote=True)}">{sector_html}</td>
              <td class="col-price">{_format_price(r['Weekly_Close'])}</td>
              <td class="col-rsi">{_rsi_meter(rsi_w)}</td>
              <td class="col-rsi">{_rsi_meter(rsi_m)}</td>
              <td class="col-dd"><span class="dd-pill {dd_cls}" title="{escape(peak_meta, quote=True)}">{_format_percent(drawdown)}</span></td>
              <td class="col-zone" data-sort="{zone_sort}">{zone_cell}</td>
              <td class="col-chart">{chart_cell}</td>
              <td class="col-backtest">{backtest_cell}</td>
              <td class="col-cagr" data-sort="{window_cells[5][0]}">{window_cells[5][1]}</td>
              <td class="col-cagr" data-sort="{window_cells[10][0]}">{window_cells[10][1]}</td>
              <td class="col-cagr" data-sort="{cagr_sort}">{cagr_cell}</td>
              <td class="col-priority" data-sort="{priority}">{priority_cell}</td>
              <td class="col-sig"><span class="signal-badge {sig_cls}"{sig_title}>{sig_lbl}{gate_badge}</span></td>
              <td class="col-vol" data-sort="{vol_sort}">{_volume_badge(r.get("Vol_High"), vol_ratio)}</td>
            </tr>'''
    return rows_html


SNAPSHOT_FILE = Path(__file__).parent / "snapshot_history.json"
SNAPSHOT_KEYS = ["total", "UltraBuy", "Buy", "Neutral", "Sell"]


def _should_persist_history() -> bool:
    """Only CI should update versioned history files by default.

    Local dashboard runs still read the committed histories and include the
    current snapshot in memory, but they do not dirty the working tree unless
    explicitly requested with FM_PERSIST_HISTORY=1.
    """
    override = os.getenv("FM_PERSIST_HISTORY")
    if override is not None:
        return override.strip().lower() in {"1", "true", "yes", "on"}
    return os.getenv("GITHUB_ACTIONS", "").strip().lower() == "true"


def _load_snapshot_history() -> list:
    try:
        data = json.loads(SNAPSHOT_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (FileNotFoundError, ValueError, OSError):
        return []


def _count_signals(df: pd.DataFrame) -> dict:
    counts = df["Signal"].value_counts().to_dict()
    return {
        "total": int(len(df)),
        "UltraBuy": int(counts.get("UltraBuy", 0)),
        "Buy": int(counts.get("Buy", 0)),
        "Neutral": int(counts.get("Neutral", 0)),
        "Sell": int(counts.get("Sell", 0)),
    }


def _update_snapshot(df: pd.DataFrame, persist: bool = True) -> dict | None:
    """Append today's signal counts to a rolling history file and return day-over-day
    deltas vs the most recent snapshot from a *previous* calendar day (São Paulo tz).

    Returns None when there is no prior-day baseline yet (first run or same day).
    Writing/reading a small JSON is negligible next to the network fetches.
    """
    now = sao_paulo_now()
    today = now.strftime("%Y-%m-%d")
    counts = _count_signals(df)

    history = _load_snapshot_history()
    baseline = next(
        (s for s in reversed(history) if s.get("date") and s["date"] != today),
        None,
    )

    deltas = None
    if baseline:
        prev = baseline.get("counts", {})
        deltas = {k: counts[k] - int(prev.get(k, counts[k])) for k in SNAPSHOT_KEYS}

    history.append({"ts": now.isoformat(timespec="seconds"), "date": today, "counts": counts})
    history = history[-30:]
    if persist:
        try:
            SNAPSHOT_FILE.write_text(
                json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            print(f"  [WARN] Could not write snapshot history: {exc}")

    return deltas


def _kpi_delta_html(key: str, deltas) -> str:
    """One '▲ +N vs yesterday' line under a KPI number, colored by signal semantics."""
    if not deltas or key not in deltas:
        return ('<div class="kpi-delta"><span class="d-flat">—</span>'
                '<span class="d-ctx">vs yesterday</span></div>')
    d = deltas[key]
    if d == 0:
        cls, txt = "d-flat", "= 0"
    else:
        arrow = "▲" if d > 0 else "▼"
        txt = f"{arrow} {d:+d}"
        if key in ("UltraBuy", "Buy"):
            cls = "d-good" if d > 0 else "d-bad"
        elif key == "Sell":
            cls = "d-bad" if d > 0 else "d-good"
        else:
            cls = "d-flat"
    return (f'<div class="kpi-delta"><span class="{cls}">{txt}</span>'
            f'<span class="d-ctx">vs yesterday</span></div>')


SIGNAL_HISTORY_FILE = Path(__file__).parent / "signal_history.json"
SIGNAL_HISTORY_DAYS = 90    # daily entries kept in the rolling file
TIMELINE_DAYS = 14          # per-asset timeline embedded in the page
WEEK_WINDOW_DAYS = 7        # "This Week" bucket: transitions up to N calendar days back


def _load_signal_history() -> list:
    try:
        data = json.loads(SIGNAL_HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (FileNotFoundError, ValueError, OSError):
        return []


def _update_signal_history(df: pd.DataFrame, persist: bool = True) -> list:
    """Persist today's per-ticker signal/RSI snapshot and return the history.

    One entry per calendar day (São Paulo). Today's entry is OVERWRITTEN on
    every run so intraday runs always reflect the latest reading of the week
    in progress — signals are intentionally real-time, not close-confirmed.
    Past days keep the last state recorded for them.
    """
    today = sao_paulo_now().strftime("%Y-%m-%d")
    signals: Dict[str, str] = {}
    rsi_w: Dict[str, int] = {}
    for _, r in df.iterrows():
        tk = str(r["Ticker"])
        signals[tk] = str(r["Signal"])
        if not pd.isna(r["Weekly_RSI"]):
            rsi_w[tk] = int(r["Weekly_RSI"])

    history = [
        e for e in _load_signal_history()
        if isinstance(e, dict) and e.get("date") and e["date"] != today
    ]
    history.sort(key=lambda e: e["date"])
    history.append({"date": today, "signals": signals, "rsi_w": rsi_w})
    history = history[-SIGNAL_HISTORY_DAYS:]
    if persist:
        try:
            SIGNAL_HISTORY_FILE.write_text(
                json.dumps(history, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"  [WARN] Could not write signal history: {exc}")
    return history


def _compute_signal_changes(history: list, df: pd.DataFrame) -> dict:
    """Diff current signals against the persisted daily history.

    Returns {"today": [...], "week": [...]}. "today" = the signal differs from
    the last previous-day snapshot; "week" = the current streak started 1..
    WEEK_WINDOW_DAYS calendar days ago (stable since). Buckets are mutually
    exclusive and sorted by significance (UltraBuy/Buy first, then Sell).
    """
    today_str = sao_paulo_now().strftime("%Y-%m-%d")
    prev_entries = sorted(
        (e for e in history
         if isinstance(e, dict) and e.get("date") and e["date"] < today_str),
        key=lambda e: e["date"],
    )
    out: dict = {"today": [], "week": []}
    if not prev_entries:
        return out
    today_date = date.fromisoformat(today_str)

    for _, r in df.iterrows():
        tk = str(r["Ticker"])
        cur = str(r["Signal"])
        series = [
            (e["date"], e["signals"][tk], e.get("rsi_w", {}).get(tk))
            for e in prev_entries
            if tk in e.get("signals", {})
        ]
        if not series:
            continue  # asset without recorded history yet
        cur_rsi = None if pd.isna(r["Weekly_RSI"]) else int(r["Weekly_RSI"])
        series.append((today_str, cur, cur_rsi))

        # Walk back to where the current signal streak started.
        i = len(series) - 1
        while i > 0 and series[i - 1][1] == cur:
            i -= 1
        if i == 0:
            continue  # stable across the whole recorded window
        days_ago = (today_date - date.fromisoformat(series[i][0])).days
        item = {
            "ticker": tk,
            "name": str(r["Name"]),
            "market": str(r.get("Setor", "")),
            "signal": cur,
            "prev": series[i - 1][1],
            "rsi": cur_rsi,
            "rsi_prev": series[i - 1][2],
            "days_ago": days_ago,
        }
        if days_ago == 0:
            out["today"].append(item)
        elif days_ago <= WEEK_WINDOW_DAYS:
            out["week"].append(item)

    order = {"UltraBuy": 0, "Buy": 1, "Sell": 2, "Neutral": 3}
    def _key(c):
        return (order.get(c["signal"], 9), c["rsi"] if c["rsi"] is not None else 50)
    out["today"].sort(key=_key)
    out["week"].sort(key=lambda c: (c["days_ago"],) + _key(c))
    return out


def _build_change_row(c: dict) -> str:
    when = "today" if c["days_ago"] == 0 else f"{c['days_ago']}d ago"
    rank = "NEW" if c["days_ago"] == 0 else f"{c['days_ago']}d"
    rsi_chip = ""
    if c.get("rsi_prev") is not None and c.get("rsi") is not None:
        rsi_chip = (f'<span class="highlight-chip">RSI W {int(c["rsi_prev"])} '
                    f'&rarr; {int(c["rsi"])}</span>')
    return f'''
      <div class="highlight-row wc-row" data-goto="{escape(c["ticker"], quote=True)}" title="Click to locate in the RSI Matrix">
        <div class="highlight-rank">{rank}</div>
        <div class="highlight-main">
          <div class="highlight-title">
            <span class="tk-badge">{escape(c["ticker"])}</span>
            <span class="highlight-name">{escape(c["name"])}</span>
          </div>
          <div class="highlight-meta">
            <span class="highlight-chip chip-market">{escape(_market_title(c["market"]))}</span>
            {rsi_chip}
            <span class="highlight-chip wc-since">{when}</span>
          </div>
        </div>
        <div class="highlight-signal wc-transition">
          <span class="signal-badge {_signal_class(c["prev"])}">{_signal_label(c["prev"])}</span>
          <span class="wc-arr">&rarr;</span>
          <span class="signal-badge {_signal_class(c["signal"])}">{_signal_label(c["signal"])}</span>
        </div>
      </div>'''


NEAR_TRIGGER_MAX = 4  # max RSI-W points from a buy/sell threshold to flag as "near"


def _compute_near_triggers(df: pd.DataFrame) -> list:
    """Neutral assets within NEAR_TRIGGER_MAX RSI-W points of their OWN buy/sell
    threshold. Buy candidates first, then Overbought; closest first within each.

    Uses each asset's real per-asset thresholds (carried in the DataFrame), so
    e.g. MSTR (buy=25) and HD (buy=35) are measured against their own lines, not
    a generic 30/70.
    """
    out: list = []
    for _, r in df.iterrows():
        if str(r["Signal"]) != "Neutral":
            continue
        rsi = r.get("Weekly_RSI")
        buy = r.get("Buy_Threshold")
        sell = r.get("Sell_Threshold")
        if rsi is None or pd.isna(rsi) or pd.isna(buy) or pd.isna(sell):
            continue
        rsi, buy, sell = int(rsi), int(buy), int(sell)
        # buy_mensal gate: the weekly trigger already fired but the monthly RSI
        # has not confirmed — the asset is Neutral only because of the gate.
        # Surface it as "waiting monthly" instead of silently dropping it.
        gate_raw = r.get("Buy_Mensal")
        gate = None if gate_raw is None or pd.isna(gate_raw) else int(gate_raw)
        if gate is not None and rsi <= buy:
            rsi_m = r.get("Monthly_RSI")
            out.append({
                "ticker": str(r["Ticker"]),
                "name": str(r["Name"]),
                "market": str(r.get("Setor", "")),
                "rsi": rsi,
                "dist": 0,
                "direction": "Buy",
                "blocked": True,
                "monthly": None if rsi_m is None or pd.isna(rsi_m) else int(rsi_m),
                "cap": gate,
            })
            continue
        d_buy = rsi - buy      # points above the buy line
        d_sell = sell - rsi    # points below the sell line
        # A Neutral asset sits strictly between the two lines; the nearer wins.
        if d_buy <= d_sell:
            direction, dist = "Buy", d_buy
        else:
            direction, dist = "Sell", d_sell
        if dist < 0 or dist > NEAR_TRIGGER_MAX:
            continue
        out.append({
            "ticker": str(r["Ticker"]),
            "name": str(r["Name"]),
            "market": str(r.get("Setor", "")),
            "rsi": rsi,
            "dist": dist,
            "direction": direction,
        })

    dir_order = {"Buy": 0, "Sell": 1}
    out.sort(key=lambda c: (dir_order[c["direction"]], c["dist"], c["rsi"]))
    return out


def _build_near_trigger_row(c: dict, index: int) -> str:
    is_sell = c["direction"] == "Sell"
    cls = "nt-sell" if is_sell else "nt-buy"
    arrow = "&uarr;" if is_sell else "&darr;"
    to_label = "Overbought" if is_sell else "Buy"
    plural = "" if c["dist"] == 1 else "s"
    if c.get("blocked"):
        # Weekly trigger already hit; the buy_mensal gate holds the entry.
        m_txt = "n/a" if c.get("monthly") is None else c["monthly"]
        dist_html = f'waiting M &le; {c["cap"]} (M {m_txt})'
        return f'''
      <div class="highlight-row wc-row" data-goto="{escape(c["ticker"], quote=True)}" title="Weekly RSI {c["rsi"]} is inside the buy zone, but the entry requires monthly RSI &le; {c["cap"]} (buy_mensal filter). Click to locate in the RSI Matrix">
        <div class="highlight-rank">{index}</div>
        <div class="highlight-main">
          <div class="highlight-title">
            <span class="tk-badge">{escape(c["ticker"])}</span>
            <span class="highlight-name">{escape(c["name"])}</span>
          </div>
          <div class="highlight-meta">
            <span class="highlight-chip chip-market">{escape(_market_title(c["market"]))}</span>
            <span class="highlight-chip">RSI W {c["rsi"]}</span>
          </div>
        </div>
        <div class="highlight-signal">
          <span class="nt-dist nt-buy">{dist_html}</span>
        </div>
      </div>'''
    return f'''
      <div class="highlight-row wc-row" data-goto="{escape(c["ticker"], quote=True)}" title="Click to locate in the RSI Matrix">
        <div class="highlight-rank">{index}</div>
        <div class="highlight-main">
          <div class="highlight-title">
            <span class="tk-badge">{escape(c["ticker"])}</span>
            <span class="highlight-name">{escape(c["name"])}</span>
          </div>
          <div class="highlight-meta">
            <span class="highlight-chip chip-market">{escape(_market_title(c["market"]))}</span>
            <span class="highlight-chip">RSI W {c["rsi"]}</span>
          </div>
        </div>
        <div class="highlight-signal">
          <span class="nt-dist {cls}">{arrow} {c["dist"]} pt{plural} to {to_label}</span>
        </div>
      </div>'''


def _wc_card(kind: str, title: str, span: str, count: int, rows_html: str,
             empty_msg: str, foot: str) -> str:
    """One Signal-Changes/Watch-zone card. Non-empty lists go in a fixed-height
    scroller (equal card heights, internal scroll + bottom fade); empty lists
    show a placeholder and let the grid stretch the card to match its siblings."""
    if rows_html:
        body = (f'<div class="wc-scrollwrap"><div class="highlight-list">'
                f'{rows_html}</div></div>')
    else:
        body = f'<div class="wc-empty">{empty_msg}</div>'
    return f'''
  <article class="highlight-card wc-card wc-{kind}">
    <div class="highlight-head">
      <h2>{title} ({count})</h2>
      <span>{span}</span>
    </div>
    {body}
    <div class="wc-foot">{foot}</div>
  </article>'''


def _build_signal_changes_section(changes: dict, near_triggers: list) -> str:
    today_card = _wc_card(
        "today", "Signal Changes — Today", "VS LAST SESSION",
        len(changes["today"]),
        "".join(_build_change_row(c) for c in changes["today"]),
        "No signal changes vs the last session.",
        "Zone transitions vs the previous daily snapshot. Readings use the "
        "week in progress and refresh on every run.",
    )
    week_card = _wc_card(
        "week", "Signal Changes — This Week", f"LAST {WEEK_WINDOW_DAYS} DAYS",
        len(changes["week"]),
        "".join(_build_change_row(c) for c in changes["week"]),
        "No signal changes in the window. History builds up from daily runs.",
        "Click any row to locate the asset in the RSI Matrix. Expand a table "
        "row to see its signal timeline.",
    )
    nt_card = _wc_card(
        "neartrigger", "Watch-zone — Near Trigger", "&le;4 PTS · BUY FIRST",
        len(near_triggers),
        "".join(_build_near_trigger_row(c, i)
                for i, c in enumerate(near_triggers, start=1)),
        "No asset within 4 points of a buy/sell trigger.",
        f"Neutral assets within {NEAR_TRIGGER_MAX} RSI-W points of their own buy/"
        "sell threshold — buy candidates first, then Overbought, closest first.",
    )
    return f'''
<section class="desk-highlights wc-section" id="changes" aria-label="Signal changes and watch-zone">{today_card}{week_card}{nt_card}
</section>'''


def _build_signal_timeline_payload(history: list) -> Dict[str, list]:
    """Per-ticker [["YYYY-MM-DD", "Signal"], ...] for the last TIMELINE_DAYS
    daily entries — powers the mini timeline in the expanded asset row."""
    entries = sorted(
        (e for e in history if isinstance(e, dict) and e.get("date")),
        key=lambda e: e["date"],
    )[-TIMELINE_DAYS:]
    payload: Dict[str, list] = {}
    for e in entries:
        for tk, sig in e.get("signals", {}).items():
            payload.setdefault(tk, []).append([e["date"], sig])
    return payload


def _configured_ticker(asset: dict) -> str:
    """Return the configured asset key in the same format rendered by the dashboard."""
    if asset.get("display_ticker"):
        return str(asset["display_ticker"])
    ticker = str(asset["ticker"])
    setor = str(asset.get("setor", ""))
    if ticker.startswith("^"):
        ticker = ticker[1:]
    if setor == "Cripto" and ticker.endswith("-USD"):
        ticker = ticker[:-4]
    if setor == "Brasil" and ticker.endswith(".SA"):
        ticker = ticker[:-3]
    return ticker


def _build_data_contract(df: pd.DataFrame, dd_data: dict) -> str:
    """Build a per-asset, evidence-based data diagnostic for this exact run."""
    configured = [(_configured_ticker(asset), asset) for asset in assets]
    rendered = {str(row["Ticker"]): row for _, row in df.iterrows()}

    as_of_dates = []
    for entry in dd_data.values():
        try:
            as_of_dates.append(date.fromisoformat(str(entry.get("as_of", ""))))
        except ValueError:
            pass
    reference_date = max(as_of_dates) if as_of_dates else None

    diagnostics = []
    for ticker, asset in configured:
        row = rendered.get(ticker)
        entry = dd_data.get(ticker)
        alerts = []
        severity = "ok"
        status = "Ready"

        if row is None:
            alerts.append("MISSING_ASSET")
            severity, status = "error", "Missing"
        elif entry is None:
            alerts.append("MISSING_DD_HISTORY")
            severity, status = "warn", "Review"
        else:
            source = str(entry.get("fonte", "Yahoo"))
            if "fallback" in source.lower():
                alerts.append("FALLBACK_USED")
            if float(entry.get("years", 0.0) or 0.0) < 5.0:
                alerts.append("SHORT_HISTORY")
            try:
                asset_as_of = date.fromisoformat(str(entry.get("as_of", "")))
                if reference_date and (reference_date - asset_as_of).days > 14:
                    alerts.append("STALE_DATA")
            except ValueError:
                alerts.append("AS_OF_UNAVAILABLE")

            if "STALE_DATA" in alerts or "AS_OF_UNAVAILABLE" in alerts:
                severity, status = "warn", "Review"
            elif "FALLBACK_USED" in alerts:
                severity, status = "info", "Fallback"
            elif "SHORT_HISTORY" in alerts:
                severity, status = "info", "Limited"

        if row is None:
            source_text = "Yahoo RSI / no usable snapshot"
            as_of_text = "—"
            bars_text = "0"
            adjustment = "—"
            impact = "Excluded from breadth and signal counts."
        elif entry is None:
            source_text = "Yahoo RSI / DD unavailable"
            as_of_text = "—"
            bars_text = "—"
            adjustment = "—"
            impact = "RSI remains usable; historical risk metrics are unavailable."
        else:
            dd_source = str(entry.get("fonte", "Yahoo"))
            source_text = f"Yahoo RSI / {dd_source} DD"
            as_of_text = str(entry.get("as_of") or "—")
            bars = int(entry.get("bars", len(entry.get("p", []))) or 0)
            years = float(entry.get("years", 0.0) or 0.0)
            bars_text = f"{bars} weekly / {years:.1f}y"
            adjustment = str(entry.get("adjustment") or "Not reported")
            if "STALE_DATA" in alerts or "AS_OF_UNAVAILABLE" in alerts:
                impact = "Do not treat the latest signal as current without review."
            elif "FALLBACK_USED" in alerts:
                impact = "Usable with the fallback source disclosed."
            elif "SHORT_HISTORY" in alerts:
                impact = "Historical DD statistics cover less than the 5Y table horizon."
            else:
                impact = "Snapshot and historical risk series are available."

        diagnostics.append({
            "ticker": ticker,
            "name": str(asset.get("name", "")),
            "rendered": row is not None,
            "severity": severity,
            "status": status,
            "source": source_text,
            "as_of": as_of_text,
            "bars": bars_text,
            "adjustment": adjustment,
            "alerts": alerts,
            "impact": impact,
        })

    severity_order = {"error": 0, "warn": 1, "info": 2, "ok": 3}
    diagnostics.sort(key=lambda item: (severity_order[item["severity"]], item["ticker"]))
    expected_count = len(configured)
    rendered_count = len(rendered)
    missing_count = sum(not item["rendered"] for item in diagnostics)
    dd_ready_count = sum(ticker in dd_data for ticker, _ in configured)
    fallback_count = sum("FALLBACK_USED" in item["alerts"] for item in diagnostics)
    short_history_count = sum("SHORT_HISTORY" in item["alerts"] for item in diagnostics)
    inspection_count = sum(item["severity"] == "warn" for item in diagnostics)

    if missing_count:
        verdict_class = "is-error"
        verdict_label = "Publish with warning"
        verdict_detail = f"{missing_count} missing / {inspection_count} to review"
    elif inspection_count:
        verdict_class = "is-warn"
        verdict_label = "Review data quality"
        verdict_detail = f"{inspection_count} asset(s) need inspection"
    else:
        verdict_class = ""
        verdict_label = "Contract passed"
        verdict_detail = f"{rendered_count}/{expected_count} assets ready"

    adjusted_count = sum(
        bool(entry.get("adjustment")) and entry.get("adjustment") != "Native close"
        for entry in dd_data.values()
    )
    cleaned_count = sum("break trim" in str(entry.get("adjustment", "")) for entry in dd_data.values())
    latest_label = reference_date.isoformat() if reference_date else "unavailable"

    table_rows = []
    for item in diagnostics:
        alert_text = ", ".join(item["alerts"]) if item["alerts"] else "NONE"
        action = (
            f'<button class="dq-action" data-dq-goto="{escape(item["ticker"], quote=True)}">Find row</button>'
            if item["rendered"] else ""
        )
        search_text = " ".join([
            item["ticker"], item["name"], item["source"], item["adjustment"], alert_text
        ]).lower()
        table_rows.append(f'''
          <tr class="dq-asset-row" data-search="{escape(search_text, quote=True)}">
            <td><code>{escape(item["ticker"])}</code><br><span class="dq-muted">{escape(item["name"])}</span></td>
            <td><span class="dq-chip {item["severity"]}">{escape(item["status"])}</span></td>
            <td>{escape(item["source"])}</td>
            <td><code>{escape(item["as_of"])}</code></td>
            <td>{escape(item["bars"])}</td>
            <td>{escape(item["adjustment"])}</td>
            <td><code>{escape(alert_text)}</code></td>
            <td class="dq-muted">{escape(item["impact"])}</td>
            <td>{action}</td>
          </tr>''')

    return f'''
<section class="data-contract-board" id="data-contract" aria-label="Data contract diagnostics">
  <div class="dq-shell">
    <div class="dq-head">
      <div>
        <div class="eyebrow">Data contract · current run</div>
        <h2>Coverage, history, source, and adjustment diagnostics.</h2>
        <p>Calculated from the same inputs that generated this dashboard. Yahoo series are auto-adjusted; split events are not independently verified.</p>
      </div>
      <div class="dq-verdict {verdict_class}">
        <span>{escape(verdict_label)}</span>
        <strong>{escape(verdict_detail)}</strong>
      </div>
    </div>
    <div class="dq-stats" aria-label="Data quality summary">
      <div class="dq-stat"><strong>{expected_count}</strong><span>Configured</span></div>
      <div class="dq-stat is-ok"><strong>{rendered_count}</strong><span>Rendered</span></div>
      <div class="dq-stat {'is-error' if missing_count else 'is-ok'}"><strong>{missing_count}</strong><span>Missing</span></div>
      <div class="dq-stat {'is-ok' if dd_ready_count == rendered_count else 'is-warn'}"><strong>{dd_ready_count}</strong><span>DD histories</span></div>
      <div class="dq-stat {'is-info' if fallback_count else 'is-ok'}"><strong>{fallback_count}</strong><span>Fallback sources</span></div>
      <div class="dq-stat {'is-warn' if short_history_count else 'is-ok'}"><strong>{short_history_count}</strong><span>Short histories</span></div>
    </div>
    <div class="dq-grid">
      <article class="dq-card {'is-error' if missing_count else 'is-info'}">
        <div class="dq-card-top"><h3>Coverage contract</h3><span class="dq-chip {'error' if missing_count else 'ok'}">{'Gap' if missing_count else 'Complete'}</span></div>
        <p>The configured universe and rendered matrix are compared on every generation. Missing assets remain visible here instead of silently reducing breadth.</p>
        <dl><dt>Configured</dt><dd>{expected_count}</dd><dt>Rendered</dt><dd>{rendered_count}</dd></dl>
      </article>
      <article class="dq-card {'is-warn' if short_history_count else 'is-info'}">
        <div class="dq-card-top"><h3>History sufficiency</h3><span class="dq-chip {'warn' if short_history_count else 'ok'}">{short_history_count} short</span></div>
        <p>Assets with under five years of weekly history remain usable, but their historical drawdown distribution has less context than the 5Y table horizon.</p>
        <dl><dt>Latest as of</dt><dd>{escape(latest_label)}</dd><dt>Under 5 years</dt><dd>{short_history_count}</dd></dl>
      </article>
      <article class="dq-card is-info">
        <div class="dq-card-top"><h3>Source &amp; adjustment</h3><span class="dq-chip info">Traceable</span></div>
        <p>RSI snapshots come from Yahoo. Historical DD uses Yahoo or CoinMetrics, with fallback and Brazilian adjustment-break cleanup recorded per asset.</p>
        <dl><dt>Adjusted series</dt><dd>{adjusted_count}</dd><dt>Break trims</dt><dd>{cleaned_count}</dd></dl>
      </article>
    </div>
    <div class="dq-table-wrap">
      <table class="dq-table">
        <thead><tr><th>Asset</th><th>Status</th><th>Source / Series</th><th>As of</th><th>Bars / Horizon</th><th>Adjustment</th><th>Alerts</th><th>Decision impact</th><th></th></tr></thead>
        <tbody>{''.join(table_rows)}</tbody>
      </table>
    </div>
  </div>
</section>'''


CAGR_FILTER_STEPS = (0, 5, 10, 15, 20)


def _build_zone_filter(df: pd.DataFrame, dd_data: dict) -> str:
    """Filter Zone row: multi-select of the drawdown zones shown in the Zona column.

    Zones are exclusive (each asset sits in its deepest one), so picking P90 alone
    hides P95 assets; pick several to widen the view. Counted over the rendered rows."""
    counts = {"P75": 0, "P90": 0, "P95": 0}
    for t in df["Ticker"]:
        entry = dd_data.get(str(t))
        label = _dd_zone(entry["st"])[0] if entry else ""
        if label:
            counts[label] += 1
    buttons = f'<button class="fbtn active" data-ddzone="all">All <span class="fc">{len(df)}</span></button>'
    for label, pct in (("P75", 75), ("P90", 90), ("P95", 95)):
        buttons += (
            f'<button class="fbtn" data-ddzone="{label.lower()}" title="Current drawdown deeper than {pct}% '
            f'of the asset\'s past weeks (and not deeper zones)">{label} <span class="fc">{counts[label]}</span></button>'
        )
    return f'<div class="filter-group zone-filter"><label>Filter Zone</label>{buttons}</div>'


SETUP_BUY = (("eua", "EUA", "Buy EUA", "U.S. stocks"), ("brasil", "Brasil", "Buy BR", "Brazilian stocks"))
SETUP_ZONES = ("P90", "P95")
SETUP_MIN_CAGR = 10
PRIORITY_HINT = (
    "1 estrela pelo Buy EUA ou Buy BR e mais uma por critério atendido · "
    "P95 · RSI semanal ≤ 40 · CAGR 10A &gt; 10% · CAGR 5A &gt; 0%"
)


def _setup_zone(entry: dict | None) -> str:
    """Use the same one-decimal CAGR as the matrix's Buy filters."""
    if not entry or float(f'{entry["st"]["cagr"]:.1f}') <= SETUP_MIN_CAGR:
        return ""
    zone = _dd_zone(entry["st"])[0]
    return zone if zone in SETUP_ZONES else ""


def _buy_priority(market_key: str, entry: dict | None, weekly_rsi: float) -> int:
    """Score only setup matches. Missing windows contribute no extra stars."""
    if not any(key == market_key for key, *_ in SETUP_BUY):
        return 0
    zone = _setup_zone(entry)
    if not zone:
        return 0
    st = entry["st"]
    return 1 + sum((
        zone == "P95",
        pd.notna(weekly_rsi) and float(weekly_rsi) <= 40,
        st.get("c10") is not None and st["c10"] > 10,
        st.get("c5") is not None and st["c5"] > 0,
    ))


def _build_setup_filter(df: pd.DataFrame, dd_data: dict) -> str:
    """Setup Buy set, shown inline on the Filter Signal row: one preset per market.

    A preset clears the other filters, then applies the market, Filter Zone P90 + P95 and
    Filter CAGR Hist > 10%. It ranks the market's table by CAGR 10A (highest first), then CAGR 5A
    (highest first), then weekly RSI (lowest first). Counts use the same rounded values as
    the row attributes the filters read."""
    buttons = ""
    for key, setor, label, what in SETUP_BUY:
        count = sum(bool(_setup_zone(dd_data.get(str(t)))) for t in df.loc[df["Setor"] == setor, "Ticker"])
        title = (f"{what} in zone P90 or P95 with CAGR Hist above {SETUP_MIN_CAGR}%, ranked by CAGR 10A, "
                 f"then CAGR 5A, then lowest weekly RSI. Click again to clear.")
        buttons += (f'<button class="fbtn" data-setup="{key}" title="{escape(title, quote=True)}">'
                    f'{label} <span class="fc">{count}</span></button>')
    return f'<div class="setup-set"><span class="setup-set-tag">Setup Buy</span>{buttons}</div>'


def _build_cagr_filter(df: pd.DataFrame, dd_data: dict) -> str:
    """Filter CAGR row: two sets on one line, CAGR Hist (whole history) and CAGR 10A.

    Each set is a single-choice minimum (nested, so picking one replaces the
    other); the two sets combine, so both minimums must hold. Counted over the
    rendered rows with the same rounded values the table shows."""
    entries = [dd_data[str(t)]["st"] for t in df["Ticker"] if str(t) in dd_data]
    sets = (
        ("hist", "Hist", "cagr", [float(st["cagr"]) for st in entries], "over the whole DD Chart history"),
        ("10", "10A", "cagr10", [float(st["c10"]) for st in entries if st.get("c10") is not None], "over the last 10 years"),
    )
    html_sets = ""
    for key, tag, attr, values, span in sets:
        buttons = f'<button class="fbtn active" data-{attr}="all">All <span class="fc">{len(df)}</span></button>'
        for step in CAGR_FILTER_STEPS:
            count = sum(v > step for v in values)
            buttons += (
                f'<button class="fbtn" data-{attr}="{step}" title="CAGR above {step}% {span}">'
                f'&gt; {step}% <span class="fc">{count}</span></button>'
            )
        html_sets += f'<div class="cagr-set" data-cagr-set="{key}"><span class="cagr-set-tag">{tag}</span>{buttons}</div>'
    return f'<div class="filter-group cagr-filter"><label>Filter CAGR</label><div class="cagr-sets">{html_sets}</div></div>'


def generate_html(df: pd.DataFrame, onchain: Dict, deltas: dict | None = None,
                  dd_data: dict | None = None, with_sectors: bool = True,
                  signal_history: list | None = None) -> str:
    dd_data = dd_data or {}
    dd_data_json = json.dumps(dd_data, separators=(",", ":"), ensure_ascii=False)
    sector_pulse_html, sector_filter_html = (
        _build_sector_pulse(df) if with_sectors else ("", ""))
    now = sao_paulo_now().strftime("%d/%m/%Y %H:%M BRT")
    counts = df["Signal"].value_counts().to_dict()
    total = len(df)
    ub = counts.get("UltraBuy", 0)
    b = counts.get("Buy", 0)
    n = counts.get("Neutral", 0)
    s = counts.get("Sell", 0)
    ub_pct = (ub / total * 100) if total else 0
    b_pct = (b / total * 100) if total else 0
    n_pct = (n / total * 100) if total else 0
    s_pct = (s / total * 100) if total else 0

    # Build on-chain section
    btc_card = _build_onchain_card("BTC", onchain.get("BTC")) if onchain else ""
    eth_card = _build_onchain_card("ETH", onchain.get("ETH")) if onchain else ""
    fng_card = _build_fng_card(onchain.get("FNG") if onchain else None)
    executive_rankings = _build_executive_rankings(df)
    data_contract_html = _build_data_contract(df, dd_data)
    zone_filter_html = _build_zone_filter(df, dd_data)
    cagr_filter_html = _build_cagr_filter(df, dd_data)
    setup_filter_html = _build_setup_filter(df, dd_data)
    favorite_count = int(df["Premium"].sum()) if "Premium" in df else 0

    # Signal changes ("What changed") + Watch-zone + per-asset timeline payload
    signal_history = signal_history or []
    signal_changes_html = _build_signal_changes_section(
        _compute_signal_changes(signal_history, df),
        _compute_near_triggers(df))
    signal_hist_json = json.dumps(
        _build_signal_timeline_payload(signal_history),
        separators=(",", ":"), ensure_ascii=False)

    # Build market filter buttons + table content
    market_buttons = '''<button class="fbtn active" data-market="all">All</button>'''
    sector_panels = ""
    first = True
    for grupo in GROUP_ORDER:
        sub = df[df["Setor"] == grupo]
        if sub.empty:
            continue
        title = GROUP_TITLES.get(grupo, grupo)
        cnt = len(sub)

        s_counts = sub["Signal"].value_counts().to_dict()
        market_buttons += f'''<button class="fbtn" data-market="{grupo.lower()}">{title} <span class="fc">{cnt}</span></button>'''

        rows = _build_sector_rows(sub, grupo.lower(), dd_data, show_sector=with_sectors)
        sector_panels += f'''
      <div class="sector-panel {"active" if first else ""}" id="panel-{grupo.lower()}">
        <div class="panel-summary">
          <span class="ps-item ps-green">{s_counts.get("UltraBuy", 0) + s_counts.get("Buy", 0)} opportunities</span>
          <span class="ps-item ps-blue">{s_counts.get("Neutral", 0)} neutral</span>
          <span class="ps-item ps-red">{s_counts.get("Sell", 0)} Overbought</span>
        </div>
        <div class="table-wrap">
          <table class="t-assets">
            <thead>
              <tr>
                <th class="th-sort" data-col="0">Ticker</th>
                <th class="th-sort" data-col="1">Name</th>
                <th class="th-sort" data-col="2">Sector</th>
                <th class="th-sort th-r" data-col="3">Price</th>
                <th class="th-sort th-r" data-col="4">RSI W</th>
                <th class="th-sort th-r" data-col="5">RSI M</th>
                <th class="th-sort th-r" data-col="6">DD 5A</th>
                <th class="th-sort th-c" data-col="7" title="Current drawdown from the all-time high against the asset's own drawdown history: P75, P90 and P95 mean deeper than 75%, 90% and 95% of past weeks (the lines in the DD Chart)">Zona</th>
                <th class="th-c">DD Chart</th>
                <th class="th-c">Backtest</th>
                <th class="th-sort th-r" data-col="10" title="Compound annual growth rate over the last 5 years (— when the history is shorter)">CAGR 5A</th>
                <th class="th-sort th-r" data-col="11" title="Compound annual growth rate over the last 10 years (— when the history is shorter)">CAGR 10A</th>
                <th class="th-sort th-r" data-col="12" title="Compound annual growth rate over the whole DD Chart history (up to 30 years; hover a value for its start)">CAGR Hist</th>
                <th class="th-sort th-c" data-col="13" data-first-sort="desc" title="{PRIORITY_HINT}">Prioridade</th>
                <th>Signal</th>
                <th class="th-sort th-c" data-col="15">Volume</th>
              </tr>
            </thead>
            <tbody>{rows}
            </tbody>
          </table>
        </div>
      </div>'''
        first = False

    # Build full page
    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Financial Monitor Research — Dashboard</title>
<link rel="preconnect" href="https://fonts.googleapis.com"/>
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin/>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800;900&family=JetBrains+Mono:wght@400;600;700;800&display=swap" rel="stylesheet"/>
<style>
/* ===== DESIGN TOKENS ===== */
:root{{
  --bg:#0a0e14;--bg2:#111827;--card:#151d2e;--card2:#1e293b;
  --orange:#ff5f46;--teal:#22d3ee;--purple:#a78bfa;--yellow:#fbbf24;
  --green:#34d399;--red:#f87171;--blue:#60a5fa;--pink:#f472b6;
  --txt:#f1f5f9;--muted:#94a3b8;--dim:#64748b;--line:#1e293b;
  --glow-teal:rgba(34,211,238,.12);--glow-green:rgba(52,211,153,.1);
  --radius:12px;--radius-sm:8px;--radius-xs:6px;
  --font:'Inter','Segoe UI',system-ui,-apple-system,sans-serif;
  --mono:'JetBrains Mono','Cascadia Code','Fira Code',monospace;
}}
*{{box-sizing:border-box;margin:0;padding:0}}
html{{scroll-behavior:smooth}}
body{{font-family:var(--font);background:var(--bg);color:var(--txt);line-height:1.5;-webkit-font-smoothing:antialiased;min-height:100vh}}

/* ===== TOPBAR ===== */
.topbar{{display:flex;align-items:center;padding:14px 24px;background:var(--bg2);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:100;backdrop-filter:blur(12px);gap:16px;flex-wrap:wrap}}
.topbar-brand{{display:flex;align-items:center;gap:10px}}
.brand-dot{{width:10px;height:10px;border-radius:50%;background:var(--teal);animation:blink 2s infinite}}
@keyframes blink{{0%,100%{{opacity:1}}50%{{opacity:.4}}}}
.brand-name{{font-size:1.05rem;font-weight:800;letter-spacing:-.3px}}
.topbar-meta{{margin-left:auto;display:flex;align-items:center;gap:14px;font-size:.78rem;color:var(--muted)}}
.topbar-meta time{{color:var(--teal);font-weight:700;font-family:var(--mono)}}

/* ===== SEARCH ===== */
.search-wrap{{flex:0 0 260px;position:relative}}
.search-input{{width:100%;background:var(--bg);border:1px solid var(--line);border-radius:20px;padding:8px 14px 8px 36px;color:var(--txt);font-size:.82rem;outline:none;transition:.25s}}
.search-input:focus{{border-color:var(--teal);box-shadow:0 0 0 3px var(--glow-teal)}}
.search-icon{{position:absolute;left:12px;top:50%;transform:translateY(-50%);color:var(--dim);font-size:.85rem;pointer-events:none}}

/* ===== KPI STRIP ===== */
.kpi-strip{{display:flex;gap:1px;background:var(--line);margin:0;overflow-x:auto}}
.kpi-cell{{flex:1;min-width:120px;background:var(--bg2);padding:16px 20px;text-align:center;transition:.2s}}
.kpi-cell:hover{{background:var(--card)}}
.kpi-num{{font-size:1.7rem;font-weight:800;line-height:1;font-family:var(--mono)}}
.kpi-label{{font-size:.68rem;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;margin-top:5px;font-weight:600}}

/* ===== MAIN LAYOUT ===== */
.main{{max-width:1280px;margin:0 auto;padding:28px 24px}}
.section-title{{font-size:1.3rem;font-weight:800;margin-bottom:16px;display:flex;align-items:center;gap:10px}}
.section-title::before{{content:'';width:4px;height:22px;border-radius:4px;background:linear-gradient(180deg,var(--teal),var(--blue))}}

/* ===== ON-CHAIN GRID ===== */
.oc-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:20px;margin-bottom:40px}}
.oc-card{{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:24px;transition:.3s}}
.oc-card:hover{{border-color:var(--teal);box-shadow:0 8px 32px rgba(0,0,0,.4),0 0 0 1px var(--glow-teal)}}
.oc-unavailable{{opacity:.6}}
.oc-na{{color:var(--dim);font-size:.85rem;margin-top:12px}}
.oc-card-head{{display:flex;align-items:center;gap:10px;margin-bottom:16px}}
.oc-icon{{font-size:1.6rem}}
.oc-title{{font-size:1.15rem;font-weight:800}}
.oc-body{{display:flex;align-items:center;gap:20px}}
.oc-gauge{{flex:0 0 120px}}
.gauge-svg{{width:100%;height:auto}}
.oc-metrics{{flex:1;display:flex;flex-direction:column;gap:8px}}
.oc-row{{display:flex;justify-content:space-between;align-items:center;padding:4px 0;border-bottom:1px solid rgba(30,41,59,.6)}}
.oc-row:last-child{{border:none}}
.oc-k{{font-size:.75rem;color:var(--muted);text-transform:uppercase;letter-spacing:.4px;font-weight:600}}
.oc-v{{font-size:.95rem;font-weight:700;font-family:var(--mono)}}
.oc-highlight{{color:var(--yellow);font-size:1.05rem}}
.pos{{color:var(--green)}}
.neg{{color:var(--red)}}
.oc-footer{{display:flex;align-items:center;gap:12px;margin-top:16px;padding-top:14px;border-top:1px solid var(--line);flex-wrap:wrap}}
.oc-action-label{{font-size:.72rem;color:var(--muted);font-weight:700;text-transform:uppercase}}
.oc-action-val{{font-size:.92rem;font-weight:800;color:var(--txt)}}
.oc-risk-pill{{margin-left:auto;font-size:.68rem;font-weight:700;padding:4px 12px;border-radius:20px;background:rgba(148,163,184,.1);border:1px solid var(--line);color:var(--muted)}}

/* ZONE BADGES */
.badge-zone{{font-size:.65rem;font-weight:800;padding:4px 10px;border-radius:14px;letter-spacing:.3px;text-transform:uppercase}}
.zone-buy{{background:rgba(52,211,153,.12);color:var(--green);border:1px solid rgba(52,211,153,.35)}}
.zone-neutral{{background:rgba(96,165,250,.1);color:var(--blue);border:1px solid rgba(96,165,250,.3)}}
.zone-warn{{background:rgba(251,191,36,.1);color:var(--yellow);border:1px solid rgba(251,191,36,.3)}}
.zone-danger{{background:rgba(248,113,113,.1);color:var(--red);border:1px solid rgba(248,113,113,.35)}}

/* FEAR & GREED BADGES */
.fg-extreme-fear{{background:rgba(248,113,113,.12);color:var(--red);border:1px solid rgba(248,113,113,.35)}}
.fg-fear{{background:rgba(255,95,70,.12);color:var(--orange);border:1px solid rgba(255,95,70,.35)}}
.fg-neutral{{background:rgba(96,165,250,.1);color:var(--blue);border:1px solid rgba(96,165,250,.3)}}
.fg-greed{{background:rgba(52,211,153,.1);color:var(--green);border:1px solid rgba(52,211,153,.3)}}
.fg-extreme-greed{{background:rgba(52,211,153,.16);color:var(--green);border:1px solid rgba(52,211,153,.45);box-shadow:0 0 8px rgba(52,211,153,.15)}}

/* ===== SECTOR TABS ===== */
.sector-nav{{display:flex;gap:6px;overflow-x:auto;padding-bottom:2px;margin-bottom:20px;border-bottom:1px solid var(--line)}}
.sector-tab{{background:none;border:none;color:var(--muted);padding:10px 16px;font-size:.82rem;font-weight:600;cursor:pointer;border-bottom:2px solid transparent;transition:.25s;white-space:nowrap;display:flex;align-items:center;gap:6px}}
.sector-tab:hover{{color:var(--txt);background:var(--card)}}
.sector-tab.active{{color:var(--teal);border-bottom-color:var(--teal)}}
.tab-count{{font-size:.65rem;background:var(--card2);border:1px solid var(--line);padding:1px 7px;border-radius:10px;font-family:var(--mono);font-weight:700}}
.tab-dot{{width:6px;height:6px;border-radius:50%;display:inline-block}}
.dot-green{{background:var(--green)}}
.dot-red{{background:var(--red)}}

/* ===== SECTOR PANELS ===== */
.sector-panel{{display:none;animation:fadeUp .35s ease}}
.sector-panel.active{{display:block}}
@keyframes fadeUp{{from{{opacity:0;transform:translateY(12px)}}to{{opacity:1;transform:none}}}}
.panel-summary{{display:flex;gap:16px;margin-bottom:14px;flex-wrap:wrap}}
.ps-item{{font-size:.76rem;font-weight:700;padding:5px 14px;border-radius:20px;background:var(--card2);border:1px solid var(--line)}}
.ps-green{{color:var(--green)}}
.ps-blue{{color:var(--blue)}}
.ps-red{{color:var(--red)}}

/* ===== TABLE ===== */
.table-wrap{{border-radius:var(--radius);border:1px solid var(--line);overflow:hidden;background:var(--card)}}
.t-assets{{width:100%;border-collapse:collapse;font-size:.84rem}}
.t-assets thead{{background:var(--bg2)}}
.t-assets th{{padding:11px 14px;text-align:left;font-size:.68rem;letter-spacing:.6px;text-transform:uppercase;color:var(--dim);font-weight:700;border-bottom:1px solid var(--line);user-select:none;white-space:nowrap}}
.th-sort{{cursor:pointer;transition:.2s}}
.th-sort:hover{{color:var(--teal)}}
.th-sort::after{{content:'⇅';margin-left:4px;opacity:.4;font-size:.7rem}}
.th-sort.asc::after{{content:'↑';opacity:1;color:var(--teal)}}
.th-sort.desc::after{{content:'↓';opacity:1;color:var(--teal)}}
.th-r{{text-align:right}}
.t-assets td{{padding:10px 14px;border-bottom:1px solid rgba(30,41,59,.5);transition:.15s}}
.t-assets tbody tr{{transition:.15s}}
.t-assets tbody tr:hover td{{background:rgba(34,211,238,.04)}}
.t-assets tbody tr:last-child td{{border-bottom:none}}
.col-tk{{width:90px}}
.tk-badge{{font-family:var(--mono);font-size:.78rem;font-weight:700;background:var(--bg);padding:3px 8px;border-radius:var(--radius-xs);border:1px solid var(--line)}}
.col-name{{color:var(--muted);font-size:.82rem}}
.col-price{{text-align:right;font-family:var(--mono);font-weight:600}}
.col-rsi{{text-align:right}}
.col-dd{{text-align:right}}
.col-sig{{text-align:center}}

/* RSI PILLS */
.rsi-pill{{display:inline-block;font-family:var(--mono);font-size:.78rem;font-weight:700;padding:3px 10px;border-radius:var(--radius-xs);min-width:36px;text-align:center}}
.dd-pill{{display:inline-block;font-family:var(--mono);font-size:.76rem;font-weight:800;padding:3px 10px;border-radius:var(--radius-xs);min-width:58px;text-align:center;white-space:nowrap}}
.dd-flat{{color:var(--teal);background:rgba(34,211,238,.12);border:1px solid rgba(34,211,238,.3)}}
.dd-mild{{color:var(--yellow);background:rgba(251,191,36,.12);border:1px solid rgba(251,191,36,.3)}}
.dd-deep{{color:var(--red);background:rgba(248,113,113,.12);border:1px solid rgba(248,113,113,.3)}}
.dd-stress{{color:#ff8aa0;background:rgba(244,63,94,.14);border:1px solid rgba(244,63,94,.38)}}

/* SIGNAL BADGES */
.signal-badge{{display:inline-block;font-size:.64rem;font-weight:800;padding:4px 11px;border-radius:14px;letter-spacing:.4px;white-space:nowrap}}
.sig-ultrabuy{{background:rgba(52,211,153,.15);color:var(--green);border:1px solid rgba(52,211,153,.45);box-shadow:0 0 8px rgba(52,211,153,.15)}}
.sig-buy{{background:rgba(52,211,153,.08);color:var(--green);border:1px solid rgba(52,211,153,.3)}}
.sig-neutral{{background:rgba(96,165,250,.08);color:var(--blue);border:1px solid rgba(96,165,250,.25)}}
.sig-sell{{background:rgba(248,113,113,.1);color:var(--red);border:1px solid rgba(248,113,113,.35)}}
/* buy_mensal gate marker: the asset's entry also requires monthly RSI <= N */
.mgate{{display:inline-block;margin-left:6px;padding:1px 5px;border-radius:8px;font-style:normal;font-size:.56rem;font-weight:800;letter-spacing:.3px;background:rgba(96,165,250,.14);color:var(--blue);border:1px solid rgba(96,165,250,.3);vertical-align:1px}}
.mgate-block{{background:rgba(251,191,36,.16);color:var(--yellow);border-color:rgba(251,191,36,.4)}}

/* ===== SIGNAL FILTER BAR ===== */
.filter-strip{{display:flex;align-items:center;gap:8px;margin-bottom:20px;flex-wrap:wrap}}
.filter-strip label{{font-size:.72rem;color:var(--dim);font-weight:700;text-transform:uppercase;letter-spacing:.5px}}
.fbtn{{background:var(--bg2);border:1px solid var(--line);color:var(--muted);padding:6px 14px;border-radius:16px;cursor:pointer;font-size:.76rem;font-weight:700;transition:.2s;font-family:var(--font)}}
.fbtn:hover{{border-color:var(--teal);color:var(--txt)}}
.fbtn.active{{background:var(--glow-teal);border-color:var(--teal);color:var(--teal)}}
.fbtn .fc{{font-family:var(--mono);margin-left:4px;opacity:.7}}

/* ===== FOOTER ===== */
.footer{{text-align:center;padding:32px 20px;font-size:.72rem;color:var(--dim);border-top:1px solid var(--line);margin-top:48px}}
.footer a{{color:var(--teal);text-decoration:none}}

/* ===== RESPONSIVE ===== */
@media(max-width:768px){{
  .topbar{{padding:10px 14px}}
  .search-wrap{{flex:1 1 100%;order:10;margin-top:8px}}
  .kpi-cell{{min-width:90px;padding:12px 10px}}
  .kpi-num{{font-size:1.3rem}}
  .main{{padding:20px 14px}}
  .oc-grid{{grid-template-columns:1fr}}
  .oc-body{{flex-direction:column;align-items:stretch}}
  .oc-gauge{{flex:0;display:flex;justify-content:center}}
  .sector-nav{{gap:2px}}
  .sector-tab{{padding:8px 10px;font-size:.75rem}}
  .t-assets{{font-size:.76rem}}
  .t-assets th,.t-assets td{{padding:8px 10px}}
  .filter-strip{{gap:5px}}
}}
@media(max-width:480px){{
  .kpi-strip{{flex-wrap:wrap}}
  .kpi-cell{{min-width:48%;flex:1 1 48%}}
}}
{RESEARCH_V2_CSS}
{RESEARCH_V3_CSS}
{DRAWDOWN_CSS}
{BACKTEST_CSS}
{SIGNAL_CHANGES_CSS}
{DATA_CONTRACT_CSS}
{BACKTEST_RESULTS_CSS}
</style>
</head>
<body class="research-v2 profile-field-v3">

<!-- TOPBAR -->
<header class="topbar">
  <div class="topbar-brand">
    <span class="brand-dot" aria-hidden="true"></span>
    <span class="brand-name">Financial Monitor Research</span>
  </div>
  <div class="search-wrap" role="search">
    <span class="search-icon">&#8981;</span>
    <input type="text" class="search-input" id="globalSearch" placeholder="Search ticker, asset, or name" autocomplete="off"/>
  </div>
  <div class="topbar-meta">
    <span>Research snapshot</span>
    <time>{now}</time>
  </div>
</header>

<!-- QUICK NAV -->
<nav class="v2nav" aria-label="Sections">
  <a href="#overview" class="v2nav-link active">Overview</a>
  <a href="#changes" class="v2nav-link">Changes</a>
  <a href="#onchain" class="v2nav-link">On-Chain</a>
  <a href="#sectors" class="v2nav-link">Sector Pulse</a>
  <a href="#matrix" class="v2nav-link">RSI Matrix</a>
  <a href="#backtest-results" class="v2nav-link" data-backtest-tab="true">Backtest Results</a>
  <a href="#data-contract" class="v2nav-link" data-contract-tab="true">Data Contract</a>
</nav>

<!-- EXECUTIVE BRIEF -->
<section class="executive-board" id="overview" aria-label="Executive summary">
  <div class="brief-copy">
    <div class="eyebrow">Multi-asset research desk</div>
    <h1>Institutional dashboard for momentum, on-chain value, and risk zones.</h1>
    <p>Consolidated view of crypto, global indices, global equities, Brazilian equities, and currency markets focused on weekly RSI, monthly RSI, and MVRV.</p>
  </div>
  <aside class="market-read" aria-label="Signal distribution">
    <h2>Signal Allocation</h2>
    <div class="mix-row"><span class="signal-badge sig-ultrabuy">Ultra Buy</span><div class="mix-bar"><span style="--w:{ub_pct:.1f}%;--c:var(--rm-green)"></span></div><strong>{ub}</strong></div>
    <div class="mix-row"><span class="signal-badge sig-buy">Buy</span><div class="mix-bar"><span style="--w:{b_pct:.1f}%;--c:var(--rm-green)"></span></div><strong>{b}</strong></div>
    <div class="mix-row"><span class="signal-badge sig-neutral">Neutral</span><div class="mix-bar"><span style="--w:{n_pct:.1f}%;--c:var(--rm-blue)"></span></div><strong>{n}</strong></div>
    <div class="mix-row"><span class="signal-badge sig-sell">Overbought</span><div class="mix-bar"><span style="--w:{s_pct:.1f}%;--c:var(--rm-red)"></span></div><strong>{s}</strong></div>
  </aside>
</section>

{data_contract_html}

<!-- BACKTEST RESULTS (rendered client-side from DD_DATA on first open) -->
<section class="backtest-board" id="backtest-results" aria-label="Consolidated RSI backtest results"></section>

<!-- KPI STRIP -->
<div class="kpi-strip" aria-label="Key indicators">
  <div class="kpi-cell"><div class="kpi-num" style="color:var(--rm-cyan)">{total}</div><div class="kpi-label">Assets in coverage</div>{_kpi_delta_html("total", deltas)}</div>
  <div class="kpi-cell"><div class="kpi-num" style="color:var(--rm-green)">{ub}</div><div class="kpi-label">Extreme asymmetry</div>{_kpi_delta_html("UltraBuy", deltas)}</div>
  <div class="kpi-cell"><div class="kpi-num" style="color:var(--rm-green)">{b}</div><div class="kpi-label">Buy zone</div>{_kpi_delta_html("Buy", deltas)}</div>
  <div class="kpi-cell"><div class="kpi-num" style="color:var(--rm-blue)">{n}</div><div class="kpi-label">Neutral</div>{_kpi_delta_html("Neutral", deltas)}</div>
  <div class="kpi-cell"><div class="kpi-num" style="color:var(--rm-red)">{s}</div><div class="kpi-label">Overbought</div>{_kpi_delta_html("Sell", deltas)}</div>
</div>

{signal_changes_html}

{executive_rankings}

<div class="main">

  <!-- ON-CHAIN -->
  <h2 class="section-title" id="onchain">On-Chain Valuation Desk</h2>
  <div class="oc-grid">
    {btc_card}
    {eth_card}
    {fng_card}
  </div>

  {sector_pulse_html}

  <!-- RSI MONITOR -->
  <h2 class="section-title" id="matrix">RSI Opportunity Matrix</h2>

  <!-- Filter -->
  <div class="filter-strip">
    <div class="filter-group signal-filter">
      <label>Filter Signal</label>
      <button class="fbtn active" data-filter="all">All <span class="fc">{total}</span></button>
      <button class="fbtn" data-filter="UltraBuy">Ultra Buy <span class="fc">{ub}</span></button>
      <button class="fbtn" data-filter="Buy">Buy <span class="fc">{b}</span></button>
      <button class="fbtn" data-filter="Neutral">Neutral <span class="fc">{n}</span></button>
      <button class="fbtn" data-filter="Sell">Overbought <span class="fc">{s}</span></button>
      {setup_filter_html}
      <button type="button" class="fbtn" id="favoritesOnly" aria-pressed="false" title="Mostrar apenas favoritas nos filtros atuais">
        <span aria-hidden="true">★</span> Favoritos <span class="fc">{favorite_count}</span>
      </button>
    </div>
    {zone_filter_html}
    {cagr_filter_html}
    <div class="filter-group market-filter">
      <label>Filter Market</label>
      {market_buttons}
    </div>
    {sector_filter_html}
  </div>

  <!-- Panels -->
  {sector_panels}
  <div class="global-empty-state" id="globalEmpty">No assets match the current filters.</div>

</div>

<div class="footer">
  Financial Monitor Research · Updated <a>{now}</a> · Data: Yahoo Finance + CoinMetrics · Static research dashboard
</div>

<script>window.DD_DATA={dd_data_json};window.SIGNAL_HISTORY={signal_hist_json};</script>
<script>
{RESEARCH_V2_SCRIPT}
</script>
<script>
{RESEARCH_V3_SCRIPT}
</script>
<script>
{DRAWDOWN_SCRIPT}
</script>
<script>
{BACKTEST_SCRIPT}
</script>
<script>
{SIGNAL_CHANGES_SCRIPT}
</script>
<script>
{DATA_CONTRACT_SCRIPT}
</script>
<script>
{BACKTEST_RESULTS_SCRIPT}
</script>
</body>
</html>'''


# ==============================================================
# MAIN
# ==============================================================
def main():
    print("=" * 60)
    print("  FINANCIAL MONITOR RESEARCH — Dashboard Generator")
    print("=" * 60)

    print("\n[1/4] Fetching on-chain data (BTC + ETH)...")
    onchain = fetch_onchain_data()

    print("[2/4] Fetching RSI for all assets...")
    df = fetch_rsi_data()

    if df.empty:
        print("  [ERROR] No data returned. Check the connection or yfinance.")
        sys.exit(1)

    print(f"  [OK] {len(df)} assets processed")

    persist_history = _should_persist_history()
    deltas = _update_snapshot(df, persist=persist_history)
    signal_history = _update_signal_history(df, persist=persist_history)
    if not persist_history:
        print("  [info] History files not persisted locally (set FM_PERSIST_HISTORY=1 to write).")

    print("[3/4] Building drawdown history (long weekly series)...")
    dd_data = build_drawdown_data(df)
    print(f"  [OK] drawdown ready for {len(dd_data)}/{len(df)} assets")

    print("[4/4] Generating dashboard HTML...")
    html = generate_html(df, onchain, deltas, dd_data, signal_history=signal_history)
    OUTPUT_FILE.write_text(html, encoding="utf-8")
    print(f"  [OK] Saved to: {OUTPUT_FILE}")
    print(f"\n  Open in browser: file:///{OUTPUT_FILE.as_posix()}")
    print("=" * 60)


if __name__ == "__main__":
    main()
