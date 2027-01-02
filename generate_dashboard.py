"""
generate_dashboard.py — Generates dashboard.html (Financial Monitor Research)
Usage: py generate_dashboard.py
Output: dashboard.html (open in browser)
"""
from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import math
import os
import statistics
import sys
from time import perf_counter, sleep
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import urllib3
import numpy as np
import pandas as pd
import yfinance as yf
from ta.momentum import RSIIndicator

# Disable SSL warnings for corporate proxies.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
os.environ.setdefault("CURL_CA_BUNDLE", "")

# Reuse the existing data collection logic.
from finance_stocks import (
    assets, collect_rsi_data, _download_batch, rebuilt_adjusted_history, fix_price_history,
    cmc_global_history, cmc_global_source, yahoo_raw_daily, clean_raw_daily,
)
from onchain import coinmetrics_daily_price_series, coinmetrics_weekly_from_daily
from risk.metric import RISK_BANDS, RISK_HIGH, RISK_LOW, RISK_MA, risk_band, risk_metric, risk_path, risk_zone
from br_history.archive import cached_public_archive, read_only
from br_history import funds as fund_history
from br_history.history import (
    COMPANY_CASH_MARKS, FUND_CASH_MARKS, MAX_UNMATCHED, HistoricalPrices, ledger_coverage, nominal_close,
    traded_bars, yahoo_daily, yahoo_traded_close,
)
import profitability
from profitability.cdi import fetch_cdi
from profitability.series import Weekly, minus_years, weekly
from profitability.walkforward import chart_window_cagr, js_round1, wf_lines

OUTPUT_FILE = Path(os.environ.get("FM_DASHBOARD_OUTPUT") or Path(__file__).with_name("dashboard.html"))
# The report Filter's entry-rule re-runs: one file per asset beside the HTML, loaded when its report opens. Not
# versioned (.gitignore); the Pages artifact copies the folder.
BACKTEST_RUNS_DIR = OUTPUT_FILE.with_name("backtest_runs")
DD_ANCHORS_FILE = Path(__file__).with_name("drawdown_anchors.json")
# Stored Yahoo bars of indices whose registered start must not depend on Yahoo still serving their oldest years.
INDEX_HISTORY_DIR = Path(__file__).with_name("index_history")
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
    "Moeda": "Currencies",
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





.research-v2 .signal-badge,
.research-v2 .ps-item{border-radius:999px}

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
.research-v2 .t-assets th:nth-child(13),
.research-v2 .t-assets th:nth-child(14),
.research-v2 .t-assets th:nth-child(15),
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
.research-v2 .t-assets th:nth-child(11),
.research-v2 .t-assets th:nth-child(12),
.research-v2 .t-assets th:nth-child(13),
.research-v2 .t-assets th:nth-child(14),
.research-v2 .t-assets th:nth-child(15),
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
.research-v2 .zone-none{--zc:var(--rm-muted)}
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
  .research-v2 .filter-strip{position:static}
}

@media(max-width:480px){
  .research-v2 .executive-board,
  .research-v2 .desk-highlights,
  .research-v2 .main{
    padding-left:12px;
    padding-right:12px;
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
.research-v2.profile-field-v2 .main,
.research-v2.profile-field-v2 .footer{
  position:relative;
  z-index:1;
}

.research-v2.profile-field-v2 .brief-copy,
.research-v2.profile-field-v2 .highlight-card,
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
  let rankedSetups = new Set();
  const fundGroup = document.querySelector('.fund-filter');
  const fundBtns = document.querySelectorAll('.fbtn[data-fund]');
  const riskGroup = document.querySelector('.risk-set[data-risk-set="d1"]');
  const riskBtns = document.querySelectorAll('.fbtn[data-riskband]');
  const riskwGroup = document.querySelector('.risk-set[data-risk-set="w1"]');
  const riskwBtns = document.querySelectorAll('.fbtn[data-riskwband]');
  const favoritesBtn = document.getElementById('favoritesOnly');
  const holdBtn = document.getElementById('holdOnly');
  const beatIndexBtn = document.getElementById('beatIndexOnly');
  // Original row order per table, restored when a setup is switched off.
  document.querySelectorAll('.t-assets tbody').forEach(tb => {
    tb.querySelectorAll('tr.asset-row').forEach((r, i) => { r.dataset.ord = i; });
  });
  const sectorCards = document.querySelectorAll('.radar-sector-chip');
  const searchInput = document.getElementById('globalSearch');
  const globalEmpty = document.getElementById('globalEmpty');

  const state = {
    signals: new Set(),
    markets: new Set(),
    sectors: new Set(),
    zones: new Set(),  // drawdown zones (p75/p90/p95), any combination
    cagr: new Set(),  // at most one minimum: the thresholds are nested
    cagr10: new Set(),  // same, for CAGR 10Y; combines with cagr (both must hold)
    fund: new Set(),  // Fundamentals conservative rating ('5'..'1') or 'na'; any combination
    risk: new Set(),  // RiskD1 groups (low/mid/high, from the two-decimal score); any combination
    riskw: new Set(),  // same, for RiskW1; combines with risk (both must hold)
    favoritesOnly: false,
    holdOnly: false,  // long-term holds: profitable, perennial companies (hold="s")
    beatIndexOnly: false,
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
    if(state.favoritesOnly && row.dataset.favorite !== 's') return false;
    if(state.holdOnly && row.dataset.hold !== 's') return false;
    if(state.beatIndexOnly && row.dataset.beatIndex !== 's') return false;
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
    const fundMatch = selectedMatches(state.fund, row.dataset.fund);
    const riskMatch = selectedMatches(state.risk, row.dataset.riskband) && selectedMatches(state.riskw, row.dataset.riskwband);
    const textMatch = !state.query ||
      normalize(row.dataset.ticker).includes(state.query) ||
      normalize(row.dataset.name).includes(state.query);
    return signalMatch && marketMatch && sectorMatch && zoneMatch && cagrMatch && cagr10Match && fundMatch && riskMatch && textMatch;
  }


  const equityRows=[...rows].filter(r=>r.dataset.sector && ['eua','brasil'].includes(r.dataset.market));
  const byId=id=>document.getElementById(id);
  const val=(id,v)=>byId(id).textContent=v;
  function syncSectorUI(){
    let title='All sectors',color='#43d7e8';
    sectorCards.forEach(c=>{
      const k=c.dataset.sectorCard;
      const on=k==='all'?!state.sectors.size:state.sectors.has(k);
      c.classList.toggle('active',on);
      c.setAttribute('aria-pressed',String(on));
      if(on&&state.sectors.size===1){title=c.title;color=c.style.getPropertyValue('--sc');}
    });
    if(state.sectors.size>1)title=state.sectors.size+' sectors selected';
    const group=equityRows.filter(r=>selectedMatches(state.sectors,r.dataset.sector));
    const avg=col=>{
      const vs=group.map(r=>parseFloat(r.children[col].querySelector('[data-rsi]')?.dataset.rsi)).filter(Number.isFinite);
      return vs.length?Math.round(vs.reduce((a,v)=>a+v,0)/vs.length):'—';
    };
    const counts=['UltraBuy','Buy','Neutral','Sell'].map(k=>group.filter(r=>r.dataset.signal===k).length);
    const br=group.filter(r=>r.dataset.market==='brasil').length;
    const low=group.filter(r=>r.dataset.rsiw!=='').sort((a,b)=>+a.dataset.rsiw- +b.dataset.rsiw)[0];
    const detail=br+' Brazil · '+(group.length-br)+' U.S.'+(low?' · Lowest weekly RSI · '+low.dataset.ticker.toUpperCase()+' ('+(+low.dataset.rsiw)+')':'');
    val('radarSectorName',title); val('matrixSectorName',title);
    val('radarSectorDescription',detail);
    val('radarAssetCount',group.length+' assets');val('radarDistributionContext',group.length+' assets');
    val('radarWeeklyAvg',avg(4));val('radarMonthlyAvg',avg(5));
    val('radarLowerCount',counts[0]+counts[1]);val('radarUpperCount',counts[3]);
    const bar=byId('radarZoneBar');bar.replaceChildren();
    ['Ultra','Buy','Neutral','Sell'].forEach((k,i)=>{
      val('radar'+k+'Count',counts[i]);
      if(counts[i]){const seg=document.createElement('span');seg.style.flex=counts[i];seg.style.background=['#35d08f','#67d8b0','#7ba5ff','#ff707e'][i];bar.append(seg);}
    });
    byId('radarDetail').style.setProperty('--active-sector',color);
    ['sectorRadarAmbient','matrixSectorContext'].forEach(id=>byId(id).style.setProperty('--context-color',color));
  }
  byId('mxFilterReset').addEventListener('click',()=>{
    [state.signals,state.markets,state.sectors,state.zones,state.cagr,state.cagr10,state.fund,state.risk,state.riskw].forEach(v=>v.clear());
    state.favoritesOnly=false;state.holdOnly=false;state.beatIndexOnly=false;state.query='';searchInput.value='';
    document.querySelectorAll('.asset-row.expanded').forEach(r=>r.click());
    panels.forEach(p=>restoreOrder(p.id.slice(6)));
    rankedSetups.clear();
    applyViewState();
  });
  document.querySelectorAll('.th-sort').forEach(th=>{
    th.tabIndex=0;
    th.addEventListener('keydown',e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();th.click();}});
  });
  searchInput.addEventListener('keydown',e=>{if(e.key==='Enter'&&!document.body.matches('.backtest-open,.data-contract-open,.profit-open')){document.querySelector('a[href="#matrix"]').click();searchInput.blur();}});
  function setSummary(item, count, singular, plural) {
    if(!item) return;
    item.textContent = `${count} ${count === 1 ? singular : plural}`;
    item.hidden = state.signals.size > 0 && count === 0;
  }

  function updatePanelSummary(panel, counts) {
    setSummary(panel.querySelector('.ps-green'), counts.opportunities, 'opportunity', 'opportunities');
    setSummary(panel.querySelector('.ps-blue'), counts.neutral, 'neutral', 'neutral');
    setSummary(panel.querySelector('.ps-red'), counts.overbought, 'overbought', 'overbought');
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
      panel.querySelector('.market-n').textContent=visibleRows;
      const shouldShowPanel = state.markets.size === 0 ? visibleRows > 0 : state.markets.has(panelName);
      panel.classList.toggle('active', shouldShowPanel);
      updatePanelSummary(panel, visibleCounts);

      const empty = panel.querySelector('.empty-state');
      if(empty) empty.classList.toggle('is-visible', shouldShowPanel && visibleRows === 0);
    });

    document.getElementById('mxFilterCount').textContent=totalVisible+' of '+rows.length+' assets';
    document.getElementById('matrixResultCount').textContent=totalVisible+' assets found';
    syncResetButton();
    if(globalEmpty) globalEmpty.classList.toggle('is-visible', totalVisible === 0);
  }

  function syncResetButton() {
    document.getElementById('mxFilterReset').hidden=!(state.favoritesOnly||state.holdOnly||state.beatIndexOnly||state.query||
      [state.signals,state.markets,state.zones,state.sectors,state.cagr,state.cagr10,state.fund,state.risk,state.riskw].some(v=>v.size)||
      document.querySelector('.t-assets .th-sort.asc, .t-assets .th-sort.desc'));
  }

  // Setups are "on" while the filters are exactly the preset for the selected markets
  // Search and quick filters independently narrow the results. Both markets can be on together.
  function activeSetups() {
    const none = new Set();
    if(state.signals.size || state.sectors.size || state.cagr10.size || state.fund.size || state.risk.size || state.riskw.size) return none;
    if(!state.markets.size || state.zones.size !== 2 || state.cagr.size !== 1) return none;
    if(!state.zones.has('p90') || !state.zones.has('p95') || !state.cagr.has('10')) return none;
    const keys = [...setupBtns].map(b => b.dataset.setup);
    return [...state.markets].every(m => keys.includes(m)) ? new Set(state.markets) : none;
  }

  function setupRank(market) {
    const panel = document.getElementById('panel-' + market);
    const tbody = panel && panel.querySelector('.t-assets tbody');
    if(!tbody) return;
    tbody.querySelectorAll('.asset-row.expanded').forEach(r => r.click());
    const num = (v, missing) => (v === undefined || v === '' ? missing : parseFloat(v));
    const ranked = [...tbody.querySelectorAll('tr.asset-row')].sort((a, b) =>
      (num(b.dataset.cagr10, -Infinity) - num(a.dataset.cagr10, -Infinity)) ||
      (num(b.dataset.cagr5, -Infinity) - num(a.dataset.cagr5, -Infinity)) ||
      (num(a.dataset.rsiw, Infinity) - num(b.dataset.rsiw, Infinity)) ||
      (num(a.dataset.ord, 0) - num(b.dataset.ord, 0)));
    ranked.forEach(r => tbody.appendChild(r));
    const head = tbody.closest('table').querySelector('thead');
    head.querySelectorAll('.th-sort').forEach(h => h.classList.remove('asc', 'desc'));
    const th10 = head.querySelector('.th-sort[data-col="13"]');
    if(th10) th10.classList.add('desc');
  }

  function restoreOrder(market) {
    const panel = document.getElementById('panel-' + market);
    const tbody = panel && panel.querySelector('.t-assets tbody');
    if(!tbody) return;
    tbody.querySelectorAll('.asset-row.expanded').forEach(r => r.click());
    [...tbody.querySelectorAll('tr.asset-row')]
      .sort((a, b) => parseFloat(a.dataset.ord) - parseFloat(b.dataset.ord))
      .forEach(r => tbody.appendChild(r));
    tbody.closest('table').querySelectorAll('.th-sort').forEach(h => h.classList.remove('asc', 'desc'));
  }

  function syncFilterButtons(setups) {
    favoritesBtn.classList.toggle('active', state.favoritesOnly);
    favoritesBtn.setAttribute('aria-pressed', String(state.favoritesOnly));
    holdBtn.classList.toggle('active', state.holdOnly);
    holdBtn.setAttribute('aria-pressed', String(state.holdOnly));
    beatIndexBtn.classList.toggle('active', state.beatIndexOnly);
    beatIndexBtn.setAttribute('aria-pressed', String(state.beatIndexOnly));
    syncButtonGroup(setupGroup, setupBtns, setups, 'setup');
    syncButtonGroup(signalGroup, signalBtns, state.signals, 'filter');
    syncButtonGroup(marketGroup, marketBtns, state.markets, 'market');
    syncButtonGroup(zoneGroup, zoneBtns, state.zones, 'ddzone');
    syncButtonGroup(cagrGroup, cagrBtns, state.cagr, 'cagr');
    syncButtonGroup(cagr10Group, cagr10Btns, state.cagr10, 'cagr10');
    syncButtonGroup(fundGroup, fundBtns, state.fund, 'fund');
    syncButtonGroup(riskGroup, riskBtns, state.risk, 'riskband');
    syncButtonGroup(riskwGroup, riskwBtns, state.riskw, 'riskwband');
  }

  function applyViewState(rankSelected=false) {
    const setups = activeSetups();
    // Restore on the transition out of the preset, even when another filter caused it.
    rankedSetups.forEach(m => { if(!setups.has(m)) restoreOrder(m); });
    setups.forEach(m => { if(rankSelected || !rankedSetups.has(m)) setupRank(m); });
    rankedSetups = setups;
    syncFilterButtons(setups);
    syncSectorUI();
    syncPanels();
  }

  favoritesBtn.addEventListener('click', () => {
    state.favoritesOnly = !state.favoritesOnly;
    applyViewState();
  });

  holdBtn.addEventListener('click', () => {
    state.holdOnly = !state.holdOnly;
    applyViewState();
  });

  beatIndexBtn.addEventListener('click', () => {
    state.beatIndexOnly = !state.beatIndexOnly;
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

  fundBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      toggleSelection(state.fund, btn.dataset.fund);
      applyViewState();
    });
  });

  riskBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      toggleSelection(state.risk, btn.dataset.riskband);
      applyViewState();
    });
  });
  riskwBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      toggleSelection(state.riskw, btn.dataset.riskwband);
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
      [state.signals, state.markets, state.sectors, state.zones, state.cagr, state.cagr10, state.fund, state.risk, state.riskw].forEach(set => set.clear());
      if(after.size) {
        after.forEach(m => state.markets.add(m));
        state.zones.add('p90');
        state.zones.add('p95');
        state.cagr.add('10');
      }
      applyViewState(true);
    });
  });

  sectorCards.forEach(card => {
    const go = () => {
      toggleSelection(state.sectors, card.dataset.sectorCard);
      applyViewState();
    };
    card.addEventListener('click', go);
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
      const tableRows = Array.from(tbody.querySelectorAll('tr.asset-row'));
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
        return va.localeCompare(vb, 'en-US') * dir;
      });

      tableRows.forEach(r => tbody.appendChild(r));
      syncResetButton();
    });
  });

  document.addEventListener('keydown', (e) => {
    if(e.key === '/' && searchInput && document.activeElement !== searchInput) {
      e.preventDefault();
      searchInput.focus();
    }
    if(e.key === 'Escape' && searchInput && !document.querySelector('dialog[open]')) {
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
.research-v2 .brief-copy,.research-v2 .highlight-card,.research-v2 .table-wrap,.research-v2 .filter-strip{border-radius:12px}

/* KPI deltas */
.research-v2 .kpi-delta{display:flex;align-items:baseline;gap:6px;margin-top:8px;font-family:var(--mono);font-size:.68rem;font-weight:700}
.research-v2 .kpi-delta .d-good{color:var(--rm-green)}
.research-v2 .kpi-delta .d-bad{color:var(--rm-red)}
.research-v2 .kpi-delta .d-flat{color:var(--rm-muted)}
.research-v2 .kpi-delta .d-ctx{color:var(--rm-dim);font-family:var(--font);font-weight:600}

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
  .research-v2 .brief-copy,.research-v2 .highlight-card{animation:v3Up .6s cubic-bezier(.22,.7,.3,1) both}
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
.research-v2.theme-light .highlight-card,
.research-v2.theme-light .filter-strip,
.research-v2.theme-light .table-wrap,
.research-v2.theme-light .global-empty-state{
  border-color:var(--rm-line);background:#fff;box-shadow:0 14px 34px rgba(15,30,45,.08);backdrop-filter:none;
}
.research-v2.theme-light .brief-copy{background:linear-gradient(135deg,rgba(14,116,144,.06),transparent 40%),#fff}
.research-v2.theme-light .search-input,
.research-v2.theme-light .topbar-meta,
.research-v2.theme-light .sector-tab,
.research-v2.theme-light .ps-item,
.research-v2.theme-light .empty-state{background:#fff;border-color:var(--rm-line)}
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
.research-v2.theme-light .rsi-track{background:rgba(22,32,42,.1)}
.research-v2.theme-light .rsi-dot{box-shadow:0 0 0 2px #fff}
.research-v2.theme-light .asset-detail td{background:rgba(14,116,144,.04)}
.research-v2.theme-light .detail-link{background:rgba(14,116,144,.07);border-color:rgba(14,116,144,.3)}
.research-v2.theme-light .footer{background:none}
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
.research-v2.profile-field-v3 #sectors,
.research-v2.profile-field-v3 #matrix{
  scroll-margin-top:calc(var(--chrome-h,120px) + 12px);
}
.research-v2.profile-field-v3 .executive-board,
.research-v2.profile-field-v3 .desk-highlights,
.research-v2.profile-field-v3 .main,
.research-v2.profile-field-v3 .footer{
  max-width:none;
}
.research-v2.profile-field-v3 .executive-board{
  grid-template-columns:minmax(0,1.62fr) minmax(340px,420px);
  gap:30px;
  padding:42px clamp(22px,2.6vw,40px) 34px;
}
.research-v2.profile-field-v3 .desk-highlights,
.research-v2.profile-field-v3 .main,
.research-v2.profile-field-v3 .footer{
  padding-left:clamp(22px,2.6vw,40px);
  padding-right:clamp(22px,2.6vw,40px);
}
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
.research-v2.profile-field-v3 .highlight-card,
.research-v2.profile-field-v3 .filter-strip,
.research-v2.profile-field-v3 .table-wrap,
.research-v2.profile-field-v3 .global-empty-state{
  border-color:var(--rm-line);
  background:var(--rm-surface);
  box-shadow:none;
  backdrop-filter:none;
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
.research-v2.profile-field-v3 .t-assets th:nth-child(11),
.research-v2.profile-field-v3 .t-assets td:nth-child(11){width:76px}
.research-v2.profile-field-v3 .t-assets th:nth-child(12),
.research-v2.profile-field-v3 .t-assets td:nth-child(12){width:88px}
.research-v2.profile-field-v3 .t-assets th:nth-child(13),
.research-v2.profile-field-v3 .t-assets td:nth-child(13),
.research-v2.profile-field-v3 .t-assets th:nth-child(14),
.research-v2.profile-field-v3 .t-assets td:nth-child(14){width:84px}
.research-v2.profile-field-v3 .t-assets th:nth-child(15),
.research-v2.profile-field-v3 .t-assets td:nth-child(15){width:92px}
.research-v2.profile-field-v3 .t-assets th:nth-child(16),
.research-v2.profile-field-v3 .t-assets td:nth-child(16){width:110px}
.research-v2.profile-field-v3 .t-assets th:nth-child(17),
.research-v2.profile-field-v3 .t-assets td:nth-child(17),
.research-v2.profile-field-v3 .t-assets th:nth-child(18),
.research-v2.profile-field-v3 .t-assets td:nth-child(18){width:105px}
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
.research-v2.profile-field-v3 .t-assets th:nth-child(13),
.research-v2.profile-field-v3 .t-assets th:nth-child(14),
.research-v2.profile-field-v3 .t-assets th:nth-child(15),
.research-v2.profile-field-v3 .col-rsi,
.research-v2.profile-field-v3 .col-dd,
.research-v2.profile-field-v3 .col-cagr{
  text-align:right;
}
.research-v2.profile-field-v3 .t-assets th:nth-child(8),
.research-v2.profile-field-v3 .t-assets th:nth-child(11),
.research-v2.profile-field-v3 .t-assets th:nth-child(12),
.research-v2.profile-field-v3 .t-assets th:nth-child(16),
.research-v2.profile-field-v3 .t-assets th:nth-child(17),
.research-v2.profile-field-v3 .t-assets th:nth-child(18),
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
.research-v2.profile-field-v3 .t-assets th:nth-child(12),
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
.research-v2.profile-field-v3 #holdOnly{--btn-accent:var(--rm-cyan)}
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
.research-v2.profile-field-v3 .sig-neutral{
  color:#8eb6ff;
  background:rgba(111,168,255,.16);
  border-color:rgba(111,168,255,.46);
  box-shadow:0 0 12px rgba(111,168,255,.12);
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
@media (max-width:1180px){
  .research-v2.profile-field-v3 .executive-board{grid-template-columns:1fr}
}
@media (max-width:760px){
  .research-v2.profile-field-v3 .executive-board,
  .research-v2.profile-field-v3 .desk-highlights,
  .research-v2.profile-field-v3 .main,
  .research-v2.profile-field-v3 .footer{
    padding-left:16px;
    padding-right:16px;
  }
  .research-v2.profile-field-v3 .v2nav{padding-left:16px;padding-right:16px}
  .research-v2.profile-field-v3 .executive-board{padding-top:30px}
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
  themeBtn.title = 'Toggle light or dark theme';
  themeBtn.setAttribute('aria-label', 'Toggle light or dark theme');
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
    const docked = topbar && topbar.classList.contains('fm-dock');
    const topbarH = topbar ? topbar.offsetHeight + (docked ? 10 : 0) : 72;
    const navH = nav && !(topbar && topbar.contains(nav)) ? nav.offsetHeight : 0;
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
    .filter(function(link){ return !link.hasAttribute('data-contract-tab') && !link.hasAttribute('data-backtest-tab') && !link.hasAttribute('data-profit-tab'); })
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
    if(document.body.classList.contains('profit-open')){
      navLinks.forEach(function(link){
        link.classList.toggle('active', link.hasAttribute('data-profit-tab'));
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
      + '<span class="detail-item"><span class="k">5Y peak close</span><span class="v">' + (d.peakClose || '—') + '</span></span>'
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

.dd-modal{
  --dd-border:rgba(155,187,216,.13);
  --rm-text:#e8edf5;--rm-muted:#a1b1c6;--rm-dim:#8294ae;--rm-surface:#080e15;
  --rm-red:#ff6472;--rm-green:#2ee6a6;--rm-cyan:#26d0e8;--rm-blue:#7aa2ff;--rm-yellow:#ffca46;
  margin:auto;inset:0;position:fixed;width:min(1280px,96vw);max-width:none;max-height:95vh;max-height:95dvh;
  padding:0;border:0;border-radius:17px;background:var(--rm-surface);color:var(--rm-text);
  overflow:auto;overscroll-behavior:contain;scrollbar-width:thin;scrollbar-color:#32414d transparent
}
body:has(.dd-modal[open]){overflow:hidden}
.dd-modal::backdrop{background:rgba(4,7,11,.66);backdrop-filter:blur(4px)}
.dd-card{
  border-radius:16px;overflow:hidden;border:1px solid #94a3b82b;font-family:Inter,"Segoe UI",sans-serif;
  background:radial-gradient(ellipse at top left,color-mix(in srgb,var(--dq-accent) 5%,transparent),transparent 50%),#070d14
}
.dd-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:15px 19px;border-bottom:1px solid var(--dd-border);background:#080e16}
.dd-title{display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap;min-width:0;flex:1}
.dd-kicker,.map-top h5{font:800 .67rem/1.3 var(--mono);color:var(--dq-accent);text-transform:uppercase;letter-spacing:.13em}
.dd-kicker{flex-basis:100%}
.dd-title .nm{font-size:1.36rem;line-height:1.25;letter-spacing:-.04em;font-weight:800;color:#fff}
.dd-title .tk{font:700 .7rem var(--mono);border-radius:6px;padding:4px 8px;color:var(--dq-accent);background:color-mix(in srgb,var(--dq-accent) 10%,transparent)}
.dd-title .src{font-size:.79rem;color:var(--rm-muted);font-variant-numeric:tabular-nums}
.dd-win{display:flex;gap:6px;margin-left:auto}
.dd-wb,.dd-x{cursor:pointer;min-height:34px;border:1px solid var(--dd-border);background:transparent;color:var(--rm-muted);border-radius:9px;font-family:inherit;transition:.15s}
.dd-wb{padding:6px 12px;font-size:.78rem;font-weight:700;line-height:1.2}
.dd-wb:hover:not(:disabled){color:var(--rm-text);border-color:var(--rm-cyan)}
.dd-wb.active{color:var(--rm-cyan);border-color:var(--rm-cyan);background:color-mix(in srgb,var(--rm-cyan) 12%,transparent)}
.dd-wb:disabled{opacity:.35;cursor:not-allowed}
.dd-x{flex:none;width:34px;font-size:1.2rem;line-height:1;display:grid;place-items:center}
.dd-x:hover{color:var(--rm-text);border-color:var(--rm-red)}
.map-body{display:grid;gap:10px;padding:12px 18px 16px;grid-template-columns:minmax(0,1fr)}
.map-top{display:grid;grid-template-columns:clamp(172px,15vw,206px) minmax(0,1fr);gap:10px}
.map-position,.map-plot{border-radius:13px;border:1px solid var(--dd-border);min-width:0}
.map-position{
  display:flex;flex-direction:column;justify-content:center;align-items:flex-start;gap:6px;padding:12px 15px;
  background:linear-gradient(145deg,color-mix(in srgb,var(--dq-accent) 7%,transparent),#ffffff03)
}
.map-top h5{color:#889ab0}
.map-position strong{font:800 clamp(1.8rem,2.7vw,2.3rem)/1.15 var(--mono);letter-spacing:-.055em;color:var(--dq-accent)}
.map-position span,.map-label p{font-size:.76rem;line-height:1.45;color:#afbed1}
/* Five price and drawdown metrics above six risk and return metrics. */
.dd-chips{display:grid;grid-template-columns:repeat(60,minmax(0,1fr));gap:6px}
.dd-chip{grid-column:span 10;display:flex;flex-direction:column;gap:3px;border:1px solid var(--dd-border);background:#ffffff03;border-radius:9px;padding:8px 11px;min-width:0}
.dd-chip:nth-child(-n+5){grid-column:span 12}
.dd-chip .k{font-size:11px;color:#b0bdd0;font-weight:600}
.dd-chip .meta{font-size:.64rem;line-height:1.23;color:#90a0b7;font-weight:500}
.dd-chip .v{font-family:var(--mono);font-size:.94rem;font-weight:800;letter-spacing:-.04em;overflow-wrap:anywhere}
.dd-chip .v.neg{color:var(--rm-red)} .dd-chip .v.pos{color:var(--rm-green)} .dd-chip .v.warn{color:var(--rm-yellow)}
.map-plot{background:#ffffff02;padding:12px 15px 10px}
.map-label{display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;gap:5px 14px;margin-bottom:5px}
.map-label h4{font-size:.94rem;letter-spacing:-.015em}
.map-label p{font-size:.72rem}
.map-note{border-radius:9px;padding:8px 11px;font-size:.715rem;line-height:1.5;color:#bac5d3;border:1px solid #fbc55233;background:#fbc55208}
.map-note b{color:#ffcd62}
svg.dd-chart{display:block;width:100%;overflow:visible}
.dd-gl{stroke:rgba(148,163,184,.10);stroke-width:1}
.dd-ax{fill:var(--rm-dim);font-size:11px}
.dd-gap{fill:var(--rm-dim);opacity:.13}
.dd-ln{fill:none;stroke:var(--rm-red);stroke-width:2;stroke-linejoin:round}
.dd-zero{stroke:var(--rm-muted);stroke-width:1;opacity:.5}
.dd-pct{stroke-width:1;stroke-dasharray:5 4;opacity:.72}
.dd-pctx{font-family:var(--mono);font-size:11px;font-weight:700}
.dd-dot{stroke:#fff;stroke-width:1}
.dd-mklbl{font-size:10.5px;font-weight:800}
.dd-today{font-size:10.5px;font-weight:800;fill:var(--rm-green);
  paint-order:stroke;stroke:var(--rm-surface);stroke-width:3px;stroke-linejoin:round}
.dd-cross{stroke:var(--rm-muted);stroke-width:1;opacity:.55;stroke-dasharray:3 3}
.dd-hov{fill:var(--rm-red);stroke:#fff;stroke-width:1.5}
.dd-hov-date{fill:var(--rm-dim);font-family:var(--mono);font-size:10.5px;font-weight:800;
  paint-order:stroke;stroke:var(--rm-surface);stroke-width:4px;stroke-linejoin:round}
.dd-tip{position:fixed;pointer-events:none;z-index:99999;background:#111b29;color:var(--rm-text);
  border:1px solid var(--dd-border);border-radius:8px;padding:6px 10px;font-size:.74rem;
  box-shadow:var(--rm-shadow);opacity:0;transition:opacity .1s;white-space:nowrap;
  font-family:"Segoe UI",Inter,system-ui,sans-serif}
.dd-tip .td{display:block;color:var(--rm-dim);font-size:.66rem;margin-bottom:3px}
.dd-tip .tr{display:flex;justify-content:space-between;gap:14px;line-height:1.45}
.dd-tip .tr span{color:var(--rm-muted)}
.dd-tip b{font-variant-numeric:tabular-nums} .dd-tip b.neg{color:var(--rm-red)}
.dd-tip .tr-sep{border-top:1px solid var(--dd-border);margin-top:5px;padding-top:5px}
.dd-ent{stroke:var(--rm-surface);stroke-width:1.8}
.dd-ent.on{stroke:#fff;stroke-width:2.2}
.dd-enthit{fill:transparent;cursor:pointer}
.dd-ec{min-width:250px;padding:3px 1px 2px;font-size:.8rem;font-variant-numeric:tabular-nums}
.dd-ec .eh{display:flex;align-items:center;gap:9px}
.dd-ec .zp{font:800 .72rem/1 var(--mono);padding:4px 7px;border-radius:5px;background:var(--zc);color:#0a1018}
.dd-ec .ed{font-weight:600;color:var(--rm-text)}
.dd-ec .ep{margin-left:auto;font-size:.92rem;font-weight:800;color:var(--rm-yellow)}
.dd-ec .wc{display:flex;align-items:baseline;gap:10px;margin-top:7px;padding-bottom:7px;border-bottom:1px solid var(--dd-border);color:var(--rm-muted)}
.dd-ec .wc i{margin-left:auto;font-style:normal;font-weight:700;color:var(--rm-red)}
.dd-ec table{width:100%;border-collapse:collapse;margin-top:4px}
.dd-ec th{padding:3px 0;font-weight:500;color:var(--rm-muted);text-align:left}
.dd-ec td{padding:3px 0;font-weight:600;color:var(--rm-text)}
.dd-ec th+th,.dd-ec td+td{text-align:right;padding-left:12px}
.dd-ec td:first-child{color:var(--rm-muted);font-weight:500}
.dd-ec td.pos{color:var(--rm-green);font-weight:700}.dd-ec td.neg{color:var(--rm-red);font-weight:700}
.dd-ec td.mu{color:var(--rm-muted);font-weight:500}.dd-ec td.na{color:var(--rm-dim);font-weight:500}
.dd-leg{display:flex;flex-wrap:wrap;gap:6px 12px;padding:7px 0;
  font-size:.72rem;font-variant-numeric:tabular-nums;color:var(--rm-muted)}
.dd-leg-it{border:1px solid var(--dd-border);border-radius:24px;padding:6px 10px;font-size:11px;display:inline-flex;align-items:baseline;gap:5px;white-space:nowrap}
.dd-leg-it .sw{align-self:center;width:12px;border-top:2px dashed var(--lc);opacity:.85}
.dd-leg-it .lb{font-weight:700;color:var(--lc)}
.dd-leg-it .px{font-weight:700;color:var(--rm-text)}
.dd-leg-it .ds{color:var(--rm-dim)}
@media(max-height:840px) and (min-width:701px){
  .dd-chip{padding:5px 9px;gap:2px}
  .map-body{padding:9px 13px;gap:7px}
  .map-plot{padding:9px 12px}
  .dd-head{padding:10px 16px}
}
@media(max-width:960px){
  .map-top{grid-template-columns:minmax(0,1fr);gap:6px}
  .map-position{flex-direction:row;align-items:center;justify-content:flex-start;gap:12px;padding:9px 12px}
  .map-position strong{font-size:1.65rem}
}
@media(max-width:700px){
  .dd-head{padding:12px;gap:9px}
  .dd-win{order:3;flex:1 0 100%;margin:0}
  .dd-wb{flex:1;padding:6px 2px;min-height:38px}
  .dd-title{gap:4px 8px}
  .dd-title .nm{font-size:1.05rem}
  .dd-title .src{font-size:.69rem}
  .map-body{padding:8px;gap:7px}
  .map-position{justify-content:space-between;gap:6px}
  .map-plot{padding:10px}
  .map-top h5{font-size:.62rem;letter-spacing:.07em;max-width:10ch}
  .map-position span,.map-label p{font-size:11px}
  .map-position span{max-width:15ch;text-align:right}
  .dd-chips{grid-template-columns:repeat(3,minmax(0,1fr))}
  .dd-chips .dd-chip{grid-column:auto;padding:7px 6px}
  .dd-chip .k,.dd-leg .dd-leg-it{font-size:max(.62rem,10px)}
  .dd-chip .v{font-size:12px}
  .dd-chip .meta{font-size:.62rem}
  .dd-pctx{display:none}
  .dd-chart text{font-size:12px}
  #ddHit{touch-action:pan-y}
  .dd-leg{gap:4px}
}

/* ===== DRAWDOWN MAP · RESULTS (entry study after touching P90 / P95) ===== */
.dd-sep{width:1px;align-self:stretch;margin:4px 4px;background:var(--dd-border)}
.dd-wb.dd-res{display:inline-flex;align-items:center;justify-content:center;gap:6px}
.dd-wb.dd-res svg{width:14px;height:14px}
.dd-wb.dd-res.active{color:#061013;border-color:var(--rm-cyan);background:var(--rm-cyan)}
.ddr{--ddr-line:rgba(148,163,184,.12);--ddr-mu:#8a9ab0;
  display:flex;flex-direction:column;min-width:0;border-radius:13px;border:1px solid rgba(148,163,184,.2);background:#0a1018;overflow:hidden}
.ddr-grid{flex:1;min-height:0;display:grid;grid-template-columns:200px repeat(3,minmax(0,1fr));grid-template-rows:auto repeat(3,1fr)}
.ddr-ch{padding:8px 16px 7px;border-bottom:1px solid var(--ddr-line);font-size:.66rem;font-weight:600;letter-spacing:.09em;text-transform:uppercase;color:var(--ddr-mu)}
.ddr-ch+.ddr-ch{border-left:1px solid var(--ddr-line)}
.ddr-z75{--zc:var(--rm-blue)}.ddr-z90{--zc:var(--rm-yellow)}.ddr-z95{--zc:var(--rm-red)}
.ddr-zone{position:relative;display:flex;flex-direction:column;justify-content:center;gap:6px;padding:6px 16px;border-top:1px solid var(--ddr-line);
  background:linear-gradient(90deg,color-mix(in srgb,var(--zc) 8%,transparent),transparent 85%)}
.ddr-zone::before{content:"";position:absolute;left:0;top:8px;bottom:8px;width:3px;border-radius:0 3px 3px 0;background:var(--zc)}
.ddr-zone h5{display:flex;align-items:baseline;gap:8px;font-size:1.05rem;font-weight:700;letter-spacing:-.01em}
.ddr-zone h5 b{color:var(--zc)}
.ddr-zone h5 small{font-size:.72rem;font-weight:500;color:var(--ddr-mu)}
.ddr-open{margin-top:2px;font-size:.68rem;color:var(--rm-yellow)}
.ddr-risk{display:grid;gap:3px}
.ddr-kv{display:flex;justify-content:space-between;align-items:baseline;gap:10px}
.ddr-kv span{font-size:.72rem;color:var(--ddr-mu)}
.ddr-kv b{font-size:.86rem;font-weight:600;font-variant-numeric:tabular-nums}
.ddr-kv b.neg{color:var(--rm-red)}.ddr-kv b.up{color:#8ff0cb}.ddr-kv b.win{color:var(--rm-green)}
.ddr-hc{display:flex;flex-direction:column;justify-content:center;gap:4px;padding:6px 16px;border-top:1px solid var(--ddr-line);border-left:1px solid var(--ddr-line);
  background:linear-gradient(180deg,rgba(46,230,166,var(--tint,0)),rgba(46,230,166,0) 75%)}
.ddr-top{display:flex;align-items:center;gap:14px;min-width:0}
.ddr-hero{flex:none;display:flex;align-items:baseline;gap:7px}
.ddr-hero strong{font-size:1.35rem;font-weight:700;line-height:1;letter-spacing:-.035em;color:var(--rm-green)}
.ddr-hero strong.neg{color:var(--rm-red)}.ddr-hero strong.na{color:var(--ddr-mu)}
.ddr-hero span{font-size:.72rem;color:var(--ddr-mu)}
.ddr-kvs{display:grid;gap:1px}
svg.ddr-spk{display:block;flex:1;min-width:0;width:100%;height:28px;overflow:visible}
.ddr-spk .l{fill:none;stroke:var(--zc);stroke-width:1.6;vector-effect:non-scaling-stroke;stroke-linejoin:round}
.ddr-spk .z{stroke:rgba(148,163,184,.28);stroke-dasharray:3 3;vector-effect:non-scaling-stroke}
.ddr-meter{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:10px}
.ddr-meter span{font-size:.72rem;color:var(--ddr-mu)}
.ddr-meter b{font-size:.86rem;font-weight:600;font-variant-numeric:tabular-nums;color:var(--rm-green)}
.ddr-meter.lo b{color:var(--rm-red)}.ddr-meter.lo .ddr-bar i{background:var(--rm-red)}
.ddr-bar{height:4px;border-radius:4px;background:#ffffff12;overflow:hidden}
.ddr-bar i{display:block;height:100%;border-radius:4px;background:var(--rm-green)}
.ddr-foot{display:flex;align-items:center;gap:8px;padding:8px 16px;border-top:1px solid var(--ddr-line);font-size:.7rem;line-height:1.5;color:#6f7f96;
  white-space:nowrap;overflow:hidden}
.ddr-foot svg{flex:none;width:14px;height:14px;color:var(--ddr-mu);cursor:help}
.ddr-foot div{overflow:hidden;text-overflow:ellipsis}
.ddr-foot b{color:#b4c1d2;font-weight:600}
@media(max-width:700px){
  .dd-sep{margin:4px 1px}
  .ddr-grid{grid-template-columns:repeat(3,minmax(0,1fr));grid-template-rows:none}
  .ddr-ch{padding:9px 10px 7px}
  .ddr-ch.lead{display:none}
  .ddr-ch:nth-child(2){border-left:0}
  .ddr-zone{grid-column:1/-1;flex-direction:row;flex-wrap:wrap;justify-content:space-between;gap:6px 16px;padding:13px 14px}
  .ddr-risk{grid-template-columns:auto auto;gap:4px 14px;flex-basis:100%}
  .ddr-hc{padding:12px 10px;gap:8px}
  .ddr-top{flex-direction:column;align-items:stretch;gap:6px}
  .ddr-hero{flex-direction:column;align-items:flex-start;gap:2px}
  .ddr-meter{grid-template-columns:minmax(0,1fr) auto;gap:4px 8px}
  .ddr-meter span{grid-row:1}.ddr-meter b{grid-row:1;grid-column:2}.ddr-meter .ddr-bar{grid-row:2;grid-column:1/-1}
  .ddr-hero strong{font-size:1.25rem}
  .ddr-hc .ddr-kv{flex-direction:column;align-items:flex-start;gap:0}
  .ddr-foot{white-space:normal;padding:8px 12px}
}

/* ===== DRAWDOWN MAP · Lines (Walk-Forward / In-Sample), Entry (Close Below / Line Price), Line history ===== */
.dd-win{flex-wrap:wrap}
.pm-ctl{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px}
.map-label{align-items:center}
.map-label .pm-ctl{margin:0}
.pm-seg .pm-k{cursor:help}
.pm-tip{white-space:normal;width:max-content;max-width:280px;font-size:.76rem;line-height:1.45;color:var(--rm-text)}
.pm-seg{display:inline-flex;align-items:stretch;border:1px solid var(--dd-border);border-radius:9px;overflow:hidden}
.pm-seg .pm-k{display:flex;align-items:center;padding:0 9px;font:700 .66rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:#8294ae}
.pm-seg button{font:inherit;font-size:.74rem;font-weight:700;color:var(--rm-muted);background:transparent;border:0;border-left:1px solid var(--dd-border);
  padding:5px 11px;min-height:30px;cursor:pointer;transition:.15s;white-space:nowrap}
.pm-seg button:hover{color:var(--rm-text)}
.pm-seg button.on{color:var(--rm-cyan);background:color-mix(in srgb,var(--rm-cyan) 12%,transparent)}
/* Walk-Forward line history: a small toggle next to Lines, and thin step lines under the drawdown */
.pm-hist{font:inherit;font-size:.72rem;font-weight:600;color:var(--rm-dim);background:transparent;border:1px dashed var(--dd-border);border-radius:9px;
  padding:5px 10px;min-height:30px;cursor:pointer;white-space:nowrap}
.pm-hist:hover{color:var(--rm-text)}
.pm-hist.on{color:var(--rm-cyan);border-style:solid;border-color:color-mix(in srgb,var(--rm-cyan) 45%,var(--dd-border));background:color-mix(in srgb,var(--rm-cyan) 8%,transparent)}
.dd-hist{fill:none;stroke-width:1.3;stroke-opacity:.62;stroke-linejoin:round;pointer-events:none}
/* known data problems of the asset's history */
.dd-dq{border-radius:9px;padding:8px 11px;font-size:.74rem;line-height:1.5;color:#f3c2c7;border:1px solid color-mix(in srgb,var(--rm-red) 40%,transparent);
  background:color-mix(in srgb,var(--rm-red) 8%,transparent)}
.dd-dq b{color:var(--rm-red)}
/* Results */
.ddr-head{padding:10px 16px;border-bottom:1px solid var(--ddr-line)}
@media(min-width:701px){
  .ddr-grid.pm-grid{grid-template-rows:min-content repeat(4,auto)}
  .ddr-zone,.ddr-hc{padding-block:5px;gap:3px;line-height:1.25}
  .ddr-head{padding-block:8px}
  .ddr-foot{padding-block:6px}
  .ddr-spk{height:24px}
}
.pm-freq{margin-top:2px;font-size:.7rem;color:var(--ddr-mu)}
.pm-fills{margin:2px 0 0;padding:0;border:0;background:transparent;font:inherit;font-size:.7rem;
  color:#b4c1d2;text-decoration:underline dotted;text-underline-offset:3px;cursor:help}
.pm-sub{display:flex;justify-content:space-between;gap:8px;font-size:.68rem;color:var(--ddr-mu)}
.pm-sub .pos{color:var(--rm-green)}.pm-sub .neg{color:var(--rm-red)}
.ddr-zbm{--zc:#8a9ab0}
.ddr-zone.ddr-zbm{background:linear-gradient(90deg,rgba(138,154,176,.07),transparent 85%)}
.ddr-zone.ddr-zbm h5 b{color:#b4c1d2}
/* entry card */
.pm-ecr{margin-top:7px;padding-bottom:6px;border-bottom:1px solid var(--dd-border)}
.dd-ec .er{display:flex;justify-content:space-between;gap:16px;line-height:1.55;color:var(--rm-muted)}
.dd-ec .er b{color:var(--rm-text);font-weight:600}
.dd-ec .er i.neg{font-style:normal;color:var(--rm-red)}
.dd-ec .er b small.tpx{display:block;text-align:right;font-size:.7rem;font-weight:500;color:var(--rm-muted)}
.pm-init{margin-top:7px;display:inline-block;padding:2px 8px;border-radius:999px;font-size:.68rem;font-weight:700;letter-spacing:.01em;
  color:var(--rm-yellow);border:1px solid color-mix(in srgb,var(--rm-yellow) 45%,transparent);background:color-mix(in srgb,var(--rm-yellow) 8%,transparent)}
.pm-initn,.pm-adj{margin-top:4px;font-size:.66rem;line-height:1.4;color:var(--rm-dim);white-space:normal;max-width:300px}
.pm-adj{margin-top:6px}
@media(max-width:700px){
  .dd-wb{padding:6px 1px;font-size:.72rem}
  .pm-seg button{padding:5px 8px;font-size:.72rem}
  .pm-seg .pm-k{padding:0 7px}
  .ddr-head{padding:9px 10px}
  .pm-sub{flex-wrap:wrap}
  .dd-dq{font-size:.7rem}
}

/* ===== RSI ZONE TEXT COLORS (overview highlight chips) ===== */
.research-v2 .rz-green{color:var(--rm-green)} .research-v2 .rz-teal{color:var(--rm-cyan)}
.research-v2 .rz-blue{color:var(--rm-blue)} .research-v2 .rz-yellow{color:var(--rm-yellow)}
.research-v2 .rz-red{color:var(--rm-red)}
/* inline sector tag in the Sector cell */
.research-v2 .sec-tag{display:inline-flex;align-items:center;gap:4px;margin-left:8px;
  font-size:.62rem;font-weight:700;padding:2px 7px;border-radius:999px;white-space:nowrap;
  color:var(--sc);border:1px solid color-mix(in srgb,var(--sc) 34%,transparent);
  background:color-mix(in srgb,var(--sc) 9%,transparent)}
"""


DD_RESULTS_FORMAT = r"""
  function erPct(v){ const r=Math.round(v); return (r>0?"+":r<0?"−":"")+Math.abs(r)+"%"; }
  const erEdge=v=>(v>=0.05?"+":v<=-0.05?"−":"")+Math.abs(v).toFixed(1)+" pp";
  const chartCagrText=v=>v==null?"—":(v>0?"+":"")+v.toFixed(1)+"%";
"""

DRAWDOWN_SCRIPT = r"""
(function(){
  "use strict";
  /* Drawdown Map + Results, with Walk-Forward (default) or In-Sample lines and Close Below (default) or
     Line Price entries. Everything is computed here from DD_DATA: adjusted weekly closes (p), each week's
     tradable open (o: null when Yahoo's open is missing or outside the week's range) and the number of
     complete weeks (nc). Week i is start + 7 days * i (the generator keeps a regular Monday grid).
     open(key) makes an asset the active one (A) and clears its caches. */
  const DATA=window.DD_DATA||{}; let KEY=null, A, N, T0, NC=0, OBS=[];
  const fmtPct=(v,d)=>(d===undefined?(d=1):0,(v>0?"+":"")+Number(v).toFixed(d)+"%");
  const fmtNum=v=>Number(v).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
  let W=1000, PADR=82; const PADL=52;
  const xOf=(i,n)=>PADL+(n<2?0:i/(n-1))*(W-PADL-PADR);
  const DAY=86400000, WK=7*DAY;

  /* ---- dates: week i = start + 7i, kept in UTC; display at local noon ---- */
  const tOf=i=>T0+i*WK;
  const iso=i=>new Date(tOf(i)).toISOString().slice(0,10);
  function dateAt(i){ const d=new Date(tOf(i)); return new Date(d.getUTCFullYear(),d.getUTCMonth(),d.getUTCDate(),12); }
  /* complete weeks (nc, from the generator): a week counts once it has closed when the data was collected.
     The Results use complete weeks only; the chart and the current position keep the latest quote. */
  function setAsset(k){
    KEY=k; A=DATA[k]; N=A.p.length;
    T0=Date.parse(A.start+"T00:00:00Z");
    NC=Math.max(0,Math.min(N,A.nc==null?N:A.nc));
    OBS=A.obs?Array.from(A.obs,v=>v==="1"):new Array(N).fill(true);
    WFL=null; WFT=null; Object.keys(CACHE).forEach(x=>delete CACHE[x]); Object.keys(RL).forEach(x=>delete RL[x]);
  }
  const esc=v=>String(v).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]);
  const longDate=i=>dateAt(i).toLocaleDateString("en-US",{month:"short",day:"2-digit",year:"numeric"});
  const weekOf=i=>"Week of "+longDate(i);
  function sessionDate(i,offsets){
    const day=offsets?.[i];
    if(day==null||day==="-") return weekOf(i);
    return new Date(tOf(i)+Number(day)*DAY).toLocaleDateString("en-US",{month:"short",day:"2-digit",year:"numeric",timeZone:"UTC"});
  }
  function monthYear(d){ return d.toLocaleDateString("en-US",{month:"short",year:"numeric"}).replace(" ","/"); }
  // Price traded at the time: an adjusted price times the traded/adjusted ratio (A.tf) of its session.
  function tradedRatio(A,off){
    const t=A.tf; if(!t||!t.length) return null;
    let lo=0,hi=t.length-1,k=0;
    while(lo<=hi){ const m=(lo+hi)>>1; if(t[m][0]<=off){ k=m; lo=m+1; } else hi=m-1; }
    return t[k][1];
  }
  function tradedAt(A,v,i,at){
    if(v==null) return null;
    const offs=at==="open"?A.od:A.sd, d=offs?.[i];
    const r=tradedRatio(A,7*i+(d==null||d==="-"?(at==="open"?0:4):Number(d)));
    return r==null?null:v*r;
  }
  function cummax(a){ let m=-Infinity,o=new Array(a.length); for(let i=0;i<a.length;i++){ if(a[i]>m)m=a[i]; o[i]=m; } return o; }
  const ddOf=p=>{ const hi=cummax(p); return p.map((v,i)=>(v/hi[i]-1)*100); };
  function yearTicks(i0,n){
    const out=[]; let last=null;
    for(let i=0;i<n;i++){ const y=dateAt(i0+i).getFullYear(); if(y!==last){ out.push({i,y}); last=y; } }
    const step=Math.ceil(out.length/(W<750?6:9));
    return out.filter((_,k)=>k%step===0);
  }

  /* ---- windows: Historical or the last 20/15/10/5 years (view) ---- */
  const WINDOWS=[[0,"Historical"],[20,"20Y"],[15,"15Y"],[10,"10Y"],[5,"5Y"]];
  function windowStart(years){
    if(!years) return 0;
    const cut=minusYears(tOf(N-1),years);
    if(T0>cut+14*DAY) return -1;
    let i0=0; for(let i=0;i<N;i++){ if(tOf(i)<=cut) i0=i; else break; }
    while(i0>0&&!OBS[i0]) i0--;
    return i0;
  }
  /* pandas DateOffset(years=-y): same day, clipped to the month's last day */
  function minusYears(ms,y){ const d=new Date(ms), yy=d.getUTCFullYear()-y, m=d.getUTCMonth();
    const dim=new Date(Date.UTC(yy,m+1,0)).getUTCDate(); return Date.UTC(yy,m,Math.min(d.getUTCDate(),dim)); }

  /* ---- quantiles and rounding ---- */
  function dashQ(s,f){ const pos=f*(s.length-1),lo=Math.floor(pos),hi=Math.ceil(pos); return s[lo]+(s[hi]-s[lo])*(pos-lo); }
  /* numpy.quantile, method "linear" (the same lerp, so the expanding lines match the generator's numpy rule bit for bit) */
  function npQ(s,q){ const v=(s.length-1)*q, lo=Math.floor(v), hi=Math.min(lo+1,s.length-1), t=v-lo, a=s[lo], d=s[hi]-a;
    return t>=0.5? s[hi]-d*(1-t) : a+d*t; }
  const jsRound1=v=>Math.round(v*10)/10;
  /* Python round(v, 1): exact value, ties (only .x25/.x75 are exact in binary) to even */
  function pyRound1(v){ if(Number.isInteger(v*4)&&!Number.isInteger(v*2)){ const k=Math.floor(v*10); return (k%2===0?k:k+1)/10; }
    return Number(v.toFixed(1)); }

  /* ---- walk-forward lines: expanding, from the weeks before each week, 5 years minimum ---- */
  let WFL=null;
  function wfLines(){
    if(WFL) return WFL;
    const dd=ddOf(A.p), el=new Array(N).fill(false), l75=new Array(N).fill(null), l90=l75.slice(), l95=l75.slice(), p50=l75.slice(), srt=[];
    for(let i=0;i<N;i++){
      if(i>=1&&OBS[i-1]){ const v=dd[i-1]; let lo=0,hi=srt.length; while(lo<hi){ const m=(lo+hi)>>1; if(srt[m]<v) lo=m+1; else hi=m; } srt.splice(lo,0,v); }
      if(OBS[i]&&i>=1&&T0<=minusYears(tOf(i),5)&&srt.length){
        el[i]=true; l75[i]=pyRound1(npQ(srt,.25)); l90[i]=pyRound1(npQ(srt,.10)); l95[i]=pyRound1(npQ(srt,.05)); p50[i]=jsRound1(npQ(srt,.5));
      }
    }
    WFL={el,l75,l90,l95,p50,first:el.indexOf(true),dd};
    return WFL;
  }

  /* today's walk-forward lines: expanding percentiles of every complete week (what a signal this week uses) */
  let WFT=null;
  function wfToday(){ if(WFT) return WFT;
    const p=A.p.slice(0,NC).filter((_,i)=>OBS[i]);
    if(!p.length||T0>minusYears(tOf(NC),5)) return (WFT={status:"insufficient"});
    const s=ddOf(p).sort((x,y)=>x-y);
    return (WFT={status:"ready",start:0,end:NC-1,high:Math.max(...p),applies:NC,
      p75:pyRound1(npQ(s,.25)),p90:pyRound1(npQ(s,.10)),p95:pyRound1(npQ(s,.05)),p50:jsRound1(npQ(s,.5))});
  }

  /* ---- Walk-Forward in an N-year window (Rolling N): each week sees the N-year view as it looked at the
     previous week's close. Its lines are that view's percentiles (the last N years before the week, drawdown
     restarted at the window's high), so they are known before the week; the week's own drawdown is measured
     from the same window's high. No later week is used. Until N full years of history exist before the week there
     are no lines: the dashboard's 14-day tolerance only enables the window button, it never lets a shorter window signal. ---- */
  const RL={};
  function viewLevels(w){ const s=ddOf(w).sort((x,y)=>x-y), q=f=>jsRound1(dashQ(s,f)); return {p75:q(.25),p90:q(.10),p95:q(.05),p50:q(.5)}; }
  /* windowStart of a view whose last week is `last` (same rule; -1 when the history is shorter than the window;
     strict: the full N years, without the 14-day tolerance) */
  function wsAt(last,years){
    while(last>=0&&!OBS[last]) last--;
    if(last<0) return -1;
    const cut=minusYears(tOf(last),years);
    if(T0>cut) return -1;
    let base=Math.min(last,Math.floor((cut-T0)/WK));
    while(base>=0&&!OBS[base]) base--;
    return base;
  }
  /* pure in the prices: a prefix of the series gives the same earlier weeks as the full series (the page checks it) */
  function rollCalc(p,years){
    const n=p.length, el=new Array(n).fill(false), l75=new Array(n).fill(null), l90=l75.slice(), l95=l75.slice(), p50=l75.slice(), dd=new Array(n), base=new Array(n).fill(-1);
    let hi0=-Infinity;
    for(let i=0;i<n;i++){
      if(p[i]>hi0) hi0=p[i];
      const b=wsAt(i-1,years);
      if(b<0){ dd[i]=(p[i]/hi0-1)*100; continue; }
      const sample=p.slice(b,i).filter((_,k)=>OBS[b+k]), v=viewLevels(sample);
      const hi=Math.max(p[i],...sample);
      dd[i]=(p[i]/hi-1)*100; el[i]=OBS[i]; base[i]=b; l75[i]=v.p75; l90[i]=v.p90; l95[i]=v.p95; p50[i]=v.p50;
    }
    return {el,l75,l90,l95,p50,first:el.indexOf(true),dd,base};
  }
  function rollLines(y){ return RL[y]||(RL[y]=rollCalc(A.p,y)); }
  /* today's Rolling N lines: the N-year view of the complete weeks (what a signal this week uses) */
  function rollToday(y){
    const key="t"+y; if(RL[key]) return RL[key];
    const b=wsAt(NC-1,y);
    if(b<0) return (RL[key]={status:"insufficient"});
    const p=A.p.slice(b,NC).filter((_,i)=>OBS[b+i]);
    return (RL[key]={status:"ready",start:b,end:OBS.lastIndexOf(true,NC-1),high:Math.max(...p),applies:NC,...viewLevels(p)});
  }
  /* the N-year high the latest quote is measured from */
  const rollBase=y=>rollToday(y).start??-1;
  /* Walk-Forward by window: Historical = expanding, an N-year window = Rolling N */
  const wfL=win=>win?rollLines(win):wfLines(), wfT=win=>win?rollToday(win):wfToday(), wfTag=win=>win?"rolling "+win+"Y":"expanding";

  /* ---- the dashboard's episode machine, with each week's own lines ---- */
  function detect(p,dd,L){
    const n=p.length, ent=[]; let ep=null, in75=false;
    for(let i=0;i<n;i++){
      if(!L.el[i]) continue;
      const l75=L.l75[i], l90=L.l90[i], l95=L.l95[i], p50=L.p50[i], peak=p[i]/(1+dd[i]/100);
      const mk=(z,l)=>({i,z,line:l,peak,close:p[i],dd:dd[i],theo:Math.max(p[i],peak*(1+l/100)),first:i===L.first&&i>0});
      if(!in75&&dd[i]<=l75){ in75=true; ent.push(mk("P75",l75)); }
      else if(in75&&dd[i]>p50) in75=false;
      if(!ep){ if(dd[i]<=l90) ep={P90:0,P95:0}; else continue; }
      if(dd[i]<=l90&&!ep.P90){ ep.P90=1; ent.push(mk("P90",l90)); }
      if(dd[i]<=l95&&!ep.P95){ ep.P95=1; ent.push(mk("P95",l95)); }
      if(dd[i]>l75) ep=null;
    }
    return ent;
  }
  const FILL_LABELS={O:"Observed session open",W:"Weekly open fallback",C:"Weekly close fallback",
    P:"Previous close proxy",I:"Index opening value"};
  function realFill(i,p,o,obs,types){
    const j=i+1;
    if(j>=p.length) return {j:null,px:null,status:"pending"};
    if(!obs[j]) return {j,px:null,status:"gap"};
    return {j,px:o[j]??p[j],type:types[j]||(o[j]==null?"C":"O"),status:"filled"};
  }
  function outcome(p,obs,px,k0,i,w,y){
    if(px==null||i+w>=p.length||!obs[i+w]) return null;
    let hi=-Infinity, lo=Infinity;
    for(let k=k0;k<=i+w;k++) if(obs[k]){ if(p[k]>hi) hi=p[k]; if(p[k]<lo) lo=p[k]; }
    const end=(p[i+w]/px-1)*100;
    return {end,up:Math.max(0,(hi/px-1)*100),down:Math.min(0,(lo/px-1)*100),ann:(Math.pow(1+end/100,1/y)-1)*100};
  }
  const ER_H=[[1,52],[3,156],[5,260]], ER_Z=["P75","P90","P95"];
  const emean=a=>{ let t=0; for(const v of a) t+=v; return a.length?t/a.length:null; };
  function aggr(list,p,obs,w){
    if(!list.length) return null;
    const r=list.map(x=>x.o), path=[];
    const k0=list[0].k0-list[0].i;
    for(let k=k0;k<=w;k++){
      let total=0,count=0;
      for(const x of list) if(obs[x.i+k]){ total+=(p[x.i+k]/x.px-1)*100; count++; }
      path.push(count?total/count:null);
    }
    return {n:r.length, ann:emean(r.map(x=>x.ann)), end:emean(r.map(x=>x.end)), up:emean(r.map(x=>x.up)),
            win:r.filter(x=>x.end>0).length/r.length*100, path};
  }

  /* ---- the study for one methodology x window x execution ---- */
  const CACHE={};
  function executionCounts(entries){
    const out={filled:0,pending:0,gap:0,types:{}};
    for(const e of entries){
      out[e.status]++;
      if(e.type) out.types[e.type]=(out.types[e.type]||0)+1;
    }
    return out;
  }
  function study(meth,win,ex,full){
    const key=meth+"|"+win+"|"+ex+(full?"|full":""); if(CACHE[key]) return CACHE[key];
    const i0=windowStart(win); if(i0<0) return null;
    const M=full?N:NC;
    let p,dd,L,s0,off,lines=null; const offset=meth==="IS"?i0:0;
    const o=(A.o||[]).slice(offset,M), obs=OBS.slice(offset,M), types=(A.ot||"").slice(offset,M);
    if(meth==="IS"){
      p=A.p.slice(i0,M); dd=ddOf(p);
      const srt=dd.filter((_,i)=>obs[i]).sort((x,y)=>x-y), n=p.length;
      /* Historical: the generator's rule (linear quantile, Python round); windows: the browser's makeView rule */
      const q=f=>!srt.length?null:win?jsRound1(dashQ(srt,f)):pyRound1(npQ(srt,f));
      const l75=q(.25), l90=q(.10), l95=q(.05), p50=srt.length?jsRound1(dashQ(srt,.5)):null, f=v=>new Array(n).fill(v);
      L={el:obs,l75:f(l75),l90:f(l90),l95:f(l95),p50:f(p50),first:0};
      lines=srt.length?{p75:l75,p90:l90,p95:l95,p50,status:"ready"}:{status:"insufficient"};
      s0=0; off=0;
    } else {
      p=A.p.slice(0,M); L=wfL(win); dd=L.dd.slice(0,M); s0=L.first<0?M:Math.max(L.first,i0); off=i0;
    }
    const n=p.length, gi=i=>i+offset;
    const eligible=i=>obs[i]&&L.el[i];
    while(s0<n&&!eligible(s0)) s0++;
    const signalWeeks=[];
    for(let i=s0;i<n;i++) if(eligible(i)) signalWeeks.push(i);
    const lastSignal=signalWeeks.at(-1);
    const fill=(i,px)=>ex==="line"?{j:i,px,type:"L",status:"filled"}:realFill(i,p,o,obs,types);
    const execute=(e,r)=>Object.assign(e,{px:r.px,k0:r.j,xi:r.j,type:r.type,status:r.status});
    const ents=detect(p,dd,L).filter(e=>e.i>=s0);
    ents.forEach(e=>{
      execute(e,fill(e.i,e.theo));
      e.h={}; ER_H.forEach(([y,w])=>{ e.h[y]=outcome(p,obs,e.px,e.k0,e.i,w,y); });
      e.g=gi(e.i);
    });
    const years=lastSignal==null?0:(lastSignal-s0)*7/365.25;
    const zones={};
    ER_Z.forEach(z=>{
      const ze=ents.filter(e=>e.z===z), d5=ze.filter(e=>e.h[5]).map(e=>e.h[5].down);
      const gaps=[]; for(let k=1;k<ze.length;k++) gaps.push((ze[k].i-ze[k-1].i)*7/30.4375);
      const cells={};
      ER_H.forEach(([y,w])=>{ cells[y]=aggr(ze.filter(e=>e.h[y]).map(e=>({i:e.i,k0:e.k0,px:e.px,o:e.h[y]})),p,obs,w); });
      zones[z]={total:ze.length, open:ze.filter(e=>e.status==="filled"&&e.i+52>=n).length, execution:executionCounts(ze),
                 missing:Object.fromEntries(ER_H.map(([y,w])=>[y,ze.filter(e=>e.status==="filled"&&e.i+w<n&&!obs[e.i+w]).length])),
                 freq:years>0?ze.length/years*10:null,
                gap:gaps.length?emean(gaps):null, downAvg:d5.length?emean(d5):null, downWorst:d5.length?Math.min.apply(null,d5):null, cells};
    });
    /* benchmark: buy in any week of the same period, with the same execution */
    const bench={}, benchmark=signalWeeks.map(i=>execute({i},fill(i,p[i]))), benchMissing={};
    ER_H.forEach(([y,w])=>{ const list=[];
      benchMissing[y]=benchmark.filter(e=>e.status==="filled"&&e.i+w<n&&!obs[e.i+w]).length;
      for(const {i,k0,px} of benchmark){
        const oc=outcome(p,obs,px,k0,i,w,y); if(oc) list.push({i,k0,px,o:oc});
      }
      bench[y]=aggr(list,p,obs,w); });
    const R={meth,win,ex,i0,s0,off,p,obs,dd,L,lines,ents,zones,bench,benchMissing,benchmark:executionCounts(benchmark),
      years,start:lastSignal==null?null:iso(gi(s0)),end:lastSignal==null?null:iso(gi(lastSignal)),last:gi(n-1),first:meth!=="IS"?L.first:0};
    CACHE[key]=R; return R;
  }

  /* ---- the dashboard's window view (chips, KPIs and In-Sample chart) ---- */
  function makeView(years){
    if(!years) return Object.assign({},A,{i0:0});
    const i0=windowStart(years); if(i0<0) return null;
    const p=A.p.slice(i0), n=p.length, dd=ddOf(p);
    let mi=0; for(let i=1;i<n;i++) if(dd[i]<dd[mi]) mi=i;
    const sorted=dd.slice().sort((x,y)=>x-y), yrs=(n-1)*7/365.25;
    const rawCagr=(Math.pow(p[n-1]/p[0],1/yrs)-1)*100;
    const st=Object.assign({},A.st,{cd:jsRound1(dd[n-1]),md:jsRound1(dd[mi]),mdd:monthYear(dateAt(i0+mi)),
      p75:jsRound1(dashQ(sorted,.25)),p90:jsRound1(dashQ(sorted,.10)),p95:jsRound1(dashQ(sorted,.05)),
      uw:Math.round(dd.filter(v=>v<-0.1).length/n*100),cagr:jsRound1(rawCagr)});
    return Object.assign({},A,{p,st,years:jsRound1(yrs),win:years,i0,rawCagr});
  }

  /* ---- state ---- */
  /* defaults: Historical; the chart opens with In-Sample lines, the Results with Walk-Forward lines and Close Below entries.
     Each view keeps its own Lines choice (mc: chart, mr: Results); Entry is shared. meth = the active view's.
     hist: Walk-Forward chart only, draws the lines each week used at the time (off by default).
     The choices persist while the page is open. */
  const S={win:0,view:"chart",meth:"IS",ex:"open",mc:"IS",mr:"WF",hist:false};
  function setView(v){ if(v===S.view) return; if(v==="results"){ S.mc=S.meth; S.meth=S.mr; } else { S.mr=S.meth; S.meth=S.mc; } S.view=v; }
  const MLAB={WF:"Walk-Forward",IS:"In-Sample"}, XLAB={open:"Close Below",line:"Line Price"};
  /* hover help for the Lines and Entry controls */
  const TIPS={
    lines:"Which P75 / P90 / P95 lines define the entries.",
    WF:"Each week's lines use earlier observations only. Historical expands after five years. The year windows roll forward from their own high. Source revisions can change past lines and entries.",
    IS:"The lines come from the whole selected period, including weeks after each entry (look-ahead), so the results are in-sample.",
    hist:"Shows how P75, P90 and P95 moved over time: each step is the line that week's signal used, known before the week. The dashed lines are today's.",
    entry:"How each entry is priced.",
    open:"Uses the next week's observed opening price when available. Fallback prices and proxies are labeled.",
    line:"Theoretical execution: pays the line's price (running high × line), as a limit order resting on the line would. Not guaranteed, because the signal waits for the weekly close."};

""" + DD_RESULTS_FORMAT + r"""
  const gapTxt=m=>m==null?"—":m<24?m.toFixed(1)+" mo":(m/12).toFixed(1)+" yr";
  function erSpark(path,id){
    const valid=path.filter(v=>v!=null), W=200,H=38,w=path.length-1,lo=Math.min(0,...valid),hi=Math.max(0,...valid);
    const X=k=>(w?k/w*W:0).toFixed(1), Y=v=>(2+(hi-v)/((hi-lo)||1)*(H-4)).toFixed(1);
    let d="",area="",segment="",start=0;
    for(let k=0;k<=path.length;k++){
      if(path[k]!=null){
        if(!segment) start=k;
        segment+=(segment?"L":"M")+X(k)+" "+Y(path[k]);
      } else if(segment){
        d+=segment; area+=segment+"L"+X(k-1)+" "+H+"L"+X(start)+" "+H+"Z";
        segment="";
      }
    }
    return '<svg class="ddr-spk" viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="none" aria-hidden="true"><defs><linearGradient id="'+id+'" x1="0" y1="0" x2="0" y2="1">'+
      '<stop offset="0" stop-color="var(--rm-green)" stop-opacity=".26"/><stop offset="1" stop-color="var(--rm-green)" stop-opacity="0"/></linearGradient></defs>'+
      '<line class="z" x1="0" x2="'+W+'" y1="'+Y(0)+'" y2="'+Y(0)+'"/><path d="'+area+'" fill="url(#'+id+')"/><path class="l" d="'+d+'"/></svg>';
  }

  /* control bar shared by the chart and Results views */
  /* Entry only changes the Results (and the entry card), so the chart shows Lines only */
  function ctlBar(view){
    const b=(attr,k,on)=>'<button type="button" data-'+attr+'="'+k+'" data-tip="'+TIPS[k]+'" class="'+(on?'on':'')+'" aria-pressed="'+on+'">'+(attr==="meth"?MLAB[k]:XLAB[k])+'</button>';
    return '<div class="pm-ctl">'+
      '<div class="pm-seg" role="group" aria-label="Lines"><span class="pm-k" tabindex="0" data-tip="'+TIPS.lines+'">Lines</span>'+
        b("meth","WF",S.meth==="WF")+b("meth","IS",S.meth==="IS")+'</div>'+
      (view==="results"||S.meth!=="WF"?'':'<button type="button" class="pm-hist'+(S.hist?' on':'')+'" data-hist="1" data-tip="'+TIPS.hist+'" aria-pressed="'+S.hist+'">Line history</button>')+
      (view!=="results"?'':'<div class="pm-seg" role="group" aria-label="Entry"><span class="pm-k" tabindex="0" data-tip="'+TIPS.entry+'">Entry</span>'+
        b("ex","open",S.ex==="open")+b("ex","line",S.ex==="line")+'</div>')+
      '</div>';
  }
  function resultsHTML(R){
    function fillButton(counts){
      const entries=Object.entries(FILL_LABELS).filter(([key])=>counts.types[key])
        .map(([key,label])=>label+" "+counts.types[key]);
      if(counts.types.L) entries.push("Line price "+counts.types.L);
      if(counts.pending) entries.push("Pending "+counts.pending);
      if(counts.gap) entries.push("Excluded (missing execution week) "+counts.gap);
      const label=counts.filled+" fill"+(counts.filled===1?"":"s");
      const detail=entries.join(" · ")||"No executions";
      return '<button class="pm-fills" type="button" data-tip="'+esc(detail)+'" aria-label="'+esc(label+". "+detail)+'">'+label+'</button>';
    }
    const anns=[]; ER_Z.forEach(z=>ER_H.forEach(([y])=>{ const c=R.zones[z].cells[y]; if(c) anns.push(c.ann); }));
    const aMin=Math.min.apply(null,anns.concat([0])), aMax=Math.max.apply(null,anns.concat([0]));
    const tint=v=>(0.04+0.12*(v-aMin)/((aMax-aMin)||1)).toFixed(3);
    const kv=(k,v,c)=>'<div class="ddr-kv"><span>'+k+'</span><b class="'+c+'">'+v+'</b></div>';
    let g='<div class="ddr-ch lead">Zone</div>'+ER_H.map(([y])=>'<div class="ddr-ch">'+y+' year'+(y>1?'s':'')+' after the signal</div>').join("");
    const cell=(c,zc,id,y,isB,tot,missing)=>{
      const excluded=missing?'<span>'+missing+' missing exit</span>':'';
      if(!c) return '<div class="ddr-hc '+zc+'"><div class="ddr-hero"><strong class="na">—</strong><span>No complete '+(isB?'weeks':'entries')+'</span></div><div class="pm-sub">'+excluded+'</div></div>';
      const b=R.bench[y], ex=!isB&&b?c.ann-b.ann:null;
      return '<div class="ddr-hc '+zc+'" style="--tint:'+(isB?'0.03':tint(c.ann))+'"><div class="ddr-top"><div class="ddr-hero"><strong class="'+(c.ann<0?'neg':'')+'">'+erPct(c.ann)+'</strong><span>avg per year</span></div>'+
        erSpark(c.path,id)+'</div>'+
        '<div class="ddr-kvs">'+kv("Avg total return",erPct(c.end),c.end<0?"neg":"up")+kv("Avg peak gain",erPct(c.up),"up")+'</div>'+
        '<div class="ddr-meter'+(c.win<50?' lo':'')+'"><span>Win rate</span><div class="ddr-bar"><i style="width:'+c.win.toFixed(1)+'%"></i></div><b>'+Math.round(c.win)+'%</b></div>'+
        '<div class="pm-sub"><span>'+(isB?c.n+' weeks':c.n+' of '+tot+' fills completed')+'</span>'+excluded+
        (ex==null?'':'<span class="'+(ex>=0?'pos':'neg')+'" title="Avg per-year return minus buying in any week of the same period">'+erEdge(ex)+'/yr vs any week</span>')+'</div></div>';
    };
    ER_Z.forEach(z=>{ const q=R.zones[z], zc='ddr-z'+z.slice(1);
      g+='<div class="ddr-zone '+zc+'"><div><h5><b>'+z+'</b><small>'+q.total+' signal'+(q.total===1?'':'s')+'</small></h5>'+
        '<div class="pm-freq">'+(q.freq==null?'—':q.freq.toFixed(1))+' per decade · every '+gapTxt(q.gap)+'</div>'+
        fillButton(q.execution)+
        (q.open?'<div class="ddr-open">'+q.open+' open (under 1 year)</div>':'')+'</div>'+
        '<div class="ddr-risk" title="Lowest weekly close within 5 years after the entry, versus the entry price (entries with 5 complete years). It is a loss from the entry price, not a peak-to-trough drawdown.">'+
        kv("Avg max loss · 5Y",q.downAvg==null?"—":erPct(q.downAvg),"neg")+kv("Worst max loss · 5Y",q.downWorst==null?"—":erPct(q.downWorst),"neg")+'</div></div>';
      ER_H.forEach(([y])=>{ g+=cell(q.cells[y],zc,'ddrg'+z+y,y,false,q.execution.filled,q.missing[y]); });
    });
    g+='<div class="ddr-zone ddr-zbm"><div><h5><b>Any week</b></h5><div class="pm-freq">Benchmark · same period and horizons</div>'+
      fillButton(R.benchmark)+'</div></div>';
    ER_H.forEach(([y])=>{ g+=cell(R.bench[y],'ddr-zbm','ddrgB'+y,y,true,R.benchmark.filled,R.benchMissing[y]); });
    const isWF=R.meth==="WF";
    const note=(isWF&&!R.win?'Walk-forward: each week\'s P50/P75/P90/P95 come only from the weeks before it (expanding, 5 years minimum), so no entry uses future prices. ':
      isWF?'Walk-forward: each week\'s P50/P75/P90/P95 come only from the '+R.win+' years before it, and the drawdown from those years\' high, as the '+R.win+'Y view looked that week, so no entry uses future prices. Signals start once '+R.win+' years of history exist. ':
      'In-sample: the lines come from '+(R.win?'these '+R.win+' years':'the full history')+', including weeks after each entry, so they use information that was not available at the time. This look-ahead can push the results up or down. ')+
      'A P75 episode ends when the drawdown climbs back above its median; a P90/P95 episode ends above P75. '+
      (R.ex==="open"?'Close Below uses the observed next-week open when available. Fallback prices and proxies are labeled. ':
      'Theoretical execution: each entry fills at the line\'s price, as a limit order resting on the line would. That price is not guaranteed, because the signal waits for the weekly close. ')+
      'Any week buys in every eligible week with the same horizon rules: '+(R.ex==="open"?'using the same next-week execution prices. ':'at the observed weekly close. ')+
      'Only complete, observed weeks are eligible. Missing execution weeks exclude the operation; missing exits exclude that horizon. 1, 3 and 5 years = 52, 156 and 260 weeks after the signal week, the exit at that week\'s close; '+
      'with Close Below the position is held from the next week\'s open, so each horizon holds a little under 52, 156 or 260 weeks. '+
      'Returns are annualized over 1, 3 and 5 years. Avg per year = the average of each entry\'s annualized return. '+
      'Prices are adjusted for dividends and splits. The source is shown in the Drawdown Map header. '+
      'Past adjusted prices differ from the prices traded at the time; the chart and entry cards also show that traded Price. '+
      'Each horizon counts only the entries that completed it; open entries are not counted. Max loss = the lowest weekly close within 5 years after the entry versus the entry price, not a peak-to-trough drawdown.';
    return '<section class="ddr" aria-label="Entry study results"><div class="ddr-head">'+ctlBar("results")+'</div><div class="ddr-grid pm-grid">'+g+'</div>'+
      '<div class="ddr-foot" title="'+note.replace(/"/g,"&quot;")+'"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="6.5"/><path d="M8 7.2v4M8 4.8v.1" stroke-linecap="round"/></svg>'+
      '<div><b>'+MLAB[R.meth]+'</b> · '+(R.end?R.years.toFixed(1)+' years through Week of '+R.end:'Insufficient calibration history')+
      ' · '+(R.ex==="line"?'theoretical line price':'Close Below')+' · adjusted prices · observed, complete weeks · max loss vs entry within 5 years</div></div></section>';
  }

  /* ---- modal ---- */
  let modal, card, tip;
  function ensureUI(){
    if(modal) return;
    modal=document.createElement("dialog"); modal.className="dd-modal";
    card=document.createElement("div"); card.className="dd-card"; modal.appendChild(card); modal.setAttribute("aria-label","Drawdown map");
    document.body.appendChild(modal);
    tip=document.createElement("div"); tip.className="dd-tip"; modal.appendChild(tip);
    modal.addEventListener("click",e=>{ if(e.target===modal) modal.close(); });
    modal.addEventListener("scroll",()=>{tip.style.opacity=0;}); modal.addEventListener("close",()=>{ tip.style.opacity=0; });
  }
  let resizeTimer;
  window.addEventListener("resize",()=>{ if(!modal||!modal.open) return; clearTimeout(resizeTimer);
    resizeTimer=setTimeout(()=>{ if(modal.open){ tip.style.opacity=0; render(); } },120); });
  function open(key){
    if(!DATA[key]) return;
    ensureUI();
    if(key!==KEY){ setAsset(key); tip.style.opacity=0; }
    if(!modal.open) modal.showModal(); modal.scrollTop=0;  /* open first: label layout measures rendered text */
    render();
  }

  function chartLines(R){ return R.meth==="IS"?R.lines:wfT(R.win); }
  function render(){
    const avail=WINDOWS.map(w=>[w[0],w[1],!w[0]||windowStart(w[0])>=0]);
    const win=avail.some(w=>w[0]===S.win&&w[2])?S.win:0;
    const a=makeView(win), s=a.st, moeda=A.moeda||"", tag=win?win+"Y":"Historical";
    const R=study(S.meth,win,S.ex), i0=R.i0, pit=S.meth==="WF", roll=pit&&win>0;
    /* the chart keeps the latest quote. Walk-Forward measures every drawdown and reference price from the
       all-time high in Historical and from each week's N-year high in a window (Rolling N); In-Sample from the
       view's own high, as the dashboard does today. */
    const allDD=pit?wfL(win).dd:null;
    const cp=pit?A.p.slice(i0):a.p, cdd=pit?allDD.slice(i0):ddOf(a.p), n=cp.length;
    const lines=chartLines(R);
    const ready=lines.status==="ready";
    const refI0=pit&&ready?lines.start:a.i0;
    const refEnd=pit&&ready?lines.end:N-1;
    const refP=A.p.slice(refI0,refEnd+1);
    let cd=s.cd, md=s.md, mdd=s.mdd, uw=s.uw;
    if(pit){ let mi=0; for(let i=1;i<n;i++) if(cdd[i]<cdd[mi]) mi=i;
      cd=jsRound1(allDD[N-1]); md=jsRound1(cdd[mi]); mdd=monthYear(dateAt(i0+mi)); uw=Math.round(cdd.filter(v=>v<-0.1).length/n*100); }
    const pctTag=pit?wfTag(win):(win?win+"Y window":"full history");
    const priceDate=A.price_as_of
      ? new Date(A.price_as_of).toLocaleString("en-US",{month:"short",day:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit",hour12:false,timeZone:"UTC"})+" UTC"
      : sessionDate(N-1,A.sd);
    const priceMeta=priceDate+" · "+(A.live_src?(A.fonte||"Yahoo")+" + "+A.live_src+" (last price)":(A.fonte||"Yahoo"));
    /* known data problems that distort this history's percentiles and Results */
    const crit=(A.dq||[]).filter(d=>d.level==="critical");
    const dqNote=crit.length?'<div class="dd-dq" role="note"><b>Data quality</b> · '+crit.map(d=>esc(d.text)).join(" ")+'</div>':'';
    const athNow=pit&&ready?lines.high:Math.max(...refP), athIdx=refP.indexOf(athNow);
    const athMeta=(pit&&ready?"Complete weeks · ":"Adjusted weekly close · ")+sessionDate(refI0+athIdx,A.sd);
    const winBtns=avail.map(w=>'<button type="button" class="dd-wb'+(w[0]===win?' active':'')+'" data-win="'+w[0]+'"'+
        (w[2]?'':' disabled title="Less than '+w[0]+' years of history"')+'>'+w[1]+'</button>').join("")+
      '<span class="dd-sep" aria-hidden="true"></span><button type="button" class="dd-wb dd-res'+(S.view==="results"?' active':'')+'" aria-pressed="'+(S.view==="results")+'" title="What happened after the price touched P75, P90 and P95">'+
      '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M2.5 13.5h11M4.5 11V8M8 11V4.5M11.5 11V6.5" stroke-linecap="round"/></svg>Results</button>';
    const refDD=(Math.min(1,cp[n-1]/athNow)-1)*100;
    const at=ready?(refDD<=lines.p95?3:refDD<=lines.p90?2:refDD<=lines.p75?1:0):0;
    const focus=win?'the '+win+'-year high':'the all-time high', pos=cd<0?'below '+focus:'at '+focus;
    card.style.setProperty('--dq-accent',['var(--rm-cyan)','var(--rm-blue)','var(--rm-yellow)','var(--rm-red)'][at]);
    card.innerHTML=
      '<header class="dd-head"><div class="dd-title"><div class="dd-kicker">Drawdown map</div>'+
        '<span class="nm">'+A.name+'</span><span class="tk">'+A.tk+'</span>'+
        '<span class="src">'+String(win||A.years)+' years · '+(A.fonte||'Yahoo')+'</span></div>'+
      '<div class="dd-win" role="group" aria-label="Analysis window">'+winBtns+'</div>'+
      '<button class="dd-x" aria-label="Close">&times;</button></header>'+
      '<div class="map-body">'+dqNote+'<div class="map-top">'+
      '<section class="map-position"><h5>Current position</h5><strong>'+fmtPct(cd)+'</strong><span>'+pos+'</span></section>'+
      '<div class="dd-chips">'+
        chip("Last price",moeda+" "+fmtNum(s.pn),"pos",priceMeta)+
        chip(win?"High · "+tag:"All-time high",moeda+" "+fmtNum(athNow),"warn",athMeta)+
        chip("Current DD · 5Y",s.cd5==null?"—":fmtPct(s.cd5),s.cd5<-15?"neg":"warn")+
        chip("Worst drawdown",fmtPct(md),"neg",mdd)+
        uwNowChip(A.uw)+
        chip("P95 · "+pctTag,ready?fmtPct(lines.p95):"—","",!ready?"Insufficient calibration history":pit?weekOf(lines.applies):"")+
        chip("Time underwater",Math.round(uw)+"%","")+
        uwLongestChip(A.uw)+
        chip("CAGR · 5Y",chartCagrText(s.c5),s.c5==null?"":s.c5>=0?"pos":"neg")+
        chip("CAGR · 10Y",chartCagrText(s.c10),s.c10==null?"":s.c10>=0?"pos":"neg")+
        chip("CAGR · "+tag,chartCagrText(s.cagr),s.cagr>=0?"pos":"neg")+
      '</div></div>'+
      '<section class="map-plot"><div class="map-label"><h4>Drawdown from the peak</h4>'+ctlBar("chart")+'</div>'+
      '<div id="ddMain"></div>'+ddLegend(athNow,cp[n-1],lines,pctTag)+
      '<div class="map-note"><b>Reading the chart</b> · Green labels show the price implied by past troughs at the reference high. Shaded gaps mark missing weekly closes. '+
      (roll?'Dashed lines are today\'s rolling '+win+'-year percentiles, from the '+win+'-year high (complete weeks only); each dot sits on the line of its own signal week, as the '+win+'Y view looked that week.':
       pit?'Dashed lines are today\'s expanding percentiles (complete weeks only); each dot sits on the line of its own signal week.':'Percentages in parentheses show the change from the current price to each reference level.')+
      (pit&&S.hist?' Solid steps show the lines each week used at the time.':'')+
      ' Prices are adjusted for dividends and splits; past prices are not the prices traded at the time, which the tooltip shows as Price.</div></section></div>';
    bind();
    PADR=innerWidth<=700?24:82;
    const host=card.querySelector("#ddMain");
    W=Math.max(410,host.clientWidth);
    const available=parseFloat(getComputedStyle(modal).maxHeight)-card.offsetHeight-2;
    const height=Math.max(innerWidth<=700?240:260,Math.min(500,Math.floor(available)));
    drawDD(host,cp,cdd,i0,n,height,lines,R,athNow);
    if(S.view==="results"){
      const plot=card.querySelector(".map-plot"), h=plot.offsetHeight, box=document.createElement("div");
      box.innerHTML=resultsHTML(R);
      const res=box.firstElementChild; plot.replaceWith(res);
      if(innerWidth>700) res.style.minHeight=h+"px";
      bind();
    }
  }
  function bind(){
    card.querySelector(".dd-x").onclick=()=>modal.close();
    card.querySelectorAll(".dd-wb[data-win]").forEach(b=>{ b.onclick=()=>{ S.win=+b.dataset.win; tip.style.opacity=0; render(); }; });
    card.querySelector(".dd-res").onclick=()=>{ setView(S.view==="results"?"chart":"results"); tip.style.opacity=0; render(); };
    card.querySelectorAll("[data-meth]").forEach(b=>{ b.onclick=()=>{ S.meth=b.dataset.meth; tip.style.opacity=0; render(); }; });
    card.querySelectorAll("[data-ex]").forEach(b=>{ b.onclick=()=>{ S.ex=b.dataset.ex; tip.style.opacity=0; render(); }; });
    card.querySelectorAll("[data-hist]").forEach(b=>{ b.onclick=()=>{ S.hist=!S.hist; tip.style.opacity=0; render(); }; });
    /* Hover/focus help for chart controls and fill counts. */
    card.querySelectorAll("[data-tip]").forEach(el=>{
      const show=()=>{ tip.innerHTML='<div class="pm-tip">'+el.dataset.tip+'</div>'; tip.style.opacity=1;
        const r=el.getBoundingClientRect(), tw=tip.offsetWidth, th=tip.offsetHeight;
        let x=r.left+r.width/2-tw/2; x=Math.max(8,Math.min(x,innerWidth-tw-8));
        let y=r.top-th-8; if(y<8) y=r.bottom+8;
        tip.style.left=x+"px"; tip.style.top=y+"px"; };
      const hide=()=>{ tip.style.opacity=0; };
      el.addEventListener("pointerenter",show); el.addEventListener("focus",show);
      el.addEventListener("pointerleave",hide); el.addEventListener("blur",hide);
      if(el.classList.contains("pm-fills")) el.addEventListener("click",show);
    });
  }
  function chip(k,v,cls,meta,title){ return '<div class="dd-chip"'+(title?' title="'+title+'"':'')+'><span class="k">'+k+'</span><span class="v '+cls+'">'+v+'</span>'+(meta?'<span class="meta">'+meta+'</span>':"")+'</div>'; }
  /* Underwater durations: the Long Recovery reading (true peak, whole history), fixed whatever the window */
  const UW_TIP="Measured from the true peak over the whole history, whatever the window. Longest: the longest stretch below a previous high that recovered within the last 20 years or is still open (the Long Recovery badge marks 9 years or more).";
  function uwDate(iso){ return monthYear(new Date(iso+"T12:00:00Z")); }
  function uwYears(v){ return Number(v).toFixed(1)+" years"; }
  function uwNowChip(U){
    return U&&U.cur>0?chip("Underwater now",uwYears(U.cur),"","below the "+uwDate(U.cf)+" peak",UW_TIP)
                     :chip("Underwater now","At peak","pos","at the all-time high",UW_TIP);
  }
  function uwLongestChip(U){
    return U&&U.y!=null?chip("Longest underwater",uwYears(U.y),"",uwDate(U.from)+" → "+(U.to?uwDate(U.to):"Ongoing")+" · max "+fmtPct(U.dd),UW_TIP)
                       :chip("Longest underwater","—","","none in the last 20 years",UW_TIP);
  }
  function ddLegend(athNow,last,s,tag){
    if(s.status!=="ready") return '<div class="dd-leg">Insufficient calibration history</div>';
    const moeda=A.moeda||"";
    const items=[["P75","--rm-blue",s.p75],["P90","--rm-yellow",s.p90],["P95","--rm-red",s.p95]].map(x=>{
      const px=athNow*(1+x[2]/100), dist=(px/last-1)*100;
      return '<div class="dd-leg-it" style="--lc:var('+x[1]+')"><span class="sw"></span><span class="lb">'+x[0]+' '+fmtPct(x[2])+' · '+tag+'</span>'+
        '<span class="px">'+moeda+' '+fmtNum(px)+'</span><span class="ds">('+fmtPct(dist)+')</span></div>'; }).join("");
    return '<div class="dd-leg">'+items+'</div>';
  }

  /* ---- main underwater chart ---- */
  const ZC={P75:"--rm-blue",P90:"--rm-yellow",P95:"--rm-red"};
  function drawDD(host,p,dd,i0,n,H,s,R,athRef){
    const PADT=14, PADB=40;
    let minv=Math.min.apply(null,dd); const dHi=Math.max(Math.max.apply(null,dd),0);
    const domHi=dHi>0?dHi*1.15:0.6, domLo=minv*1.06;
    const yOf=v=>PADT+(domHi-v)/(domHi-domLo)*(H-PADT-PADB);
    const worst=dd.indexOf(minv), yZero=yOf(0).toFixed(2);
    let grid="";
    for(let g=0;g>=domLo;g-=20){ if(g>domHi) continue; const y=yOf(g).toFixed(1);
      grid+='<line class="dd-gl" x1="'+PADL+'" x2="'+(W-PADR)+'" y1="'+y+'" y2="'+y+'"/><text class="dd-ax" x="'+(PADL-8)+'" y="'+(+y+3.5)+'" text-anchor="end">'+g+'%</text>'; }
    let xl=""; yearTicks(i0,n).forEach(t=>{ xl+='<text class="dd-ax" x="'+xOf(t.i,n).toFixed(1)+'" y="'+(H-6)+'" text-anchor="middle">'+t.y+'</text>'; });
    let line="",area="",gaps="",segment="",start=0;
    for(let i=0;i<=n;i++){
      if(i<n&&OBS[i0+i]){
        const x=xOf(i,n).toFixed(1), y=yOf(dd[i]).toFixed(2);
        if(!segment) start=i;
        segment+=(segment?"L":"M")+x+" "+y;
      } else {
        if(segment){
          line+=segment;
          area+=segment+"L"+xOf(i-1,n).toFixed(1)+" "+yZero+"L"+xOf(start,n).toFixed(1)+" "+yZero+"Z";
          segment="";
        }
        if(i<n){
          const left=xOf(Math.max(0,i-.5),n), right=xOf(Math.min(n-1,i+.5),n);
          gaps+='<rect x="'+left.toFixed(2)+'" y="'+PADT+'" width="'+(right-left).toFixed(2)+'" height="'+(H-PADT-PADB)+'" class="dd-gap"/>';
        }
      }
    }
    let pct="";
    [["P75","--rm-blue",s.p75],["P90","--rm-yellow",s.p90],["P95","--rm-red",s.p95]].forEach(x=>{
      const val=x[2]; if(!Number.isFinite(val)||val<domLo||val>domHi) return; const y=yOf(val).toFixed(1);
      pct+='<line class="dd-pct" x1="'+PADL+'" x2="'+(W-PADR)+'" y1="'+y+'" y2="'+y+'" stroke="var('+x[1]+')"/>'+
           '<text class="dd-pctx" x="'+(W-PADR+9)+'" y="'+(+y+3.5)+'" fill="var('+x[1]+')">'+x[0]+" "+fmtPct(val)+'</text>'; });
    const wx=xOf(worst,n).toFixed(1), wy=yOf(minv).toFixed(1), cx=xOf(n-1,n).toFixed(1), cy=yOf(dd[n-1]).toFixed(1);
    const epThr=(s.p90-s.p95)<5?s.p90:s.p95, athTop=athRef, moedaT=A.moeda||"";
    const troughs=[]; let inEp=false, tMin=-1;
    for(let i=0;s.status==="ready"&&i<n;i++){
      if(!OBS[i0+i]) continue;
      if(!inEp){ if(dd[i]<=epThr&&dd[i]<0){ inEp=true; tMin=i; } }
      else { if(dd[i]<dd[tMin]) tMin=i; if(dd[i]>s.p75){ troughs.push(tMin); inEp=false; } }
    }
    const worstAnchor=worst>n*0.75?"end":worst<n*0.2?"start":"middle";
    const fmtPx=v=>Number(v).toLocaleString("en-US",v>=1000?{maximumFractionDigits:0}:{minimumFractionDigits:2,maximumFractionDigits:2});
    let todayMarks="";
    troughs.forEach(t=>{ const x=xOf(t,n).toFixed(1), ty=yOf(dd[t]), txt=moedaT+" "+fmtPx(athTop*(1+dd[t]/100));
      const isWorst=t===worst, anchor=isWorst?worstAnchor:(t>n*0.85?"end":t<n*0.08?"start":"middle");
      todayMarks+='<text class="dd-today" x="'+x+'" y="'+(ty+(isWorst?29:16)).toFixed(1)+'" data-ty="'+ty.toFixed(1)+'" text-anchor="'+anchor+'">'+txt+'</text>'; });
    /* entries of the selected methodology: each dot on its own signal week's line */
    const ents=R.ents;
    let entMarks="", entHits="";
    ents.forEach((e,k)=>{ const ci=e.i-R.off, x=xOf(ci,n).toFixed(1), y=yOf(e.line).toFixed(1);
      entMarks+='<circle class="dd-ent" data-k="'+k+'" cx="'+x+'" cy="'+y+'" r="4.5" fill="var('+ZC[e.z]+')"/>';
      entHits+='<circle class="dd-enthit" data-k="'+k+'" cx="'+x+'" cy="'+y+'" r="10"/>'; });
    /* Walk-Forward line history: each week's P75/P90/P95 as a step, from the week it applies to */
    let hist="";
    if(R.meth==="WF"&&S.hist) [["l75","--rm-blue"],["l90","--rm-yellow"],["l95","--rm-red"]].forEach(([k,col])=>{
      let d="", on=false, cnt=0;
      for(let ci=0;ci<n;ci++){ const v=R.L[k][ci+R.off]; if(v==null){ on=false; continue; }
        const x=xOf(ci,n).toFixed(1), y=yOf(v).toFixed(1); d+=on?"H"+x+"V"+y:"M"+x+" "+y; on=true; cnt++; }
      if(d) hist+='<path class="dd-hist" data-z="'+k+'" data-n="'+cnt+'" d="'+d+'" stroke="var('+col+')" clip-path="url(#ddClip)"/>'; });
    host.innerHTML='<svg class="dd-chart" height="'+H+'" viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="none">'+
      '<defs><clipPath id="ddClip"><rect x="'+PADL+'" y="'+PADT+'" width="'+(W-PADL-PADR)+'" height="'+(H-PADT-PADB)+'"/></clipPath><linearGradient id="ddg" x1="0" y1="'+yZero+'" x2="0" y2="'+yOf(domLo)+'" gradientUnits="userSpaceOnUse">'+
        '<stop offset="0" stop-color="var(--rm-red)" stop-opacity="0.08"/><stop offset="1" stop-color="var(--rm-red)" stop-opacity="0.56"/></linearGradient></defs>'+
      grid+xl+gaps+'<path d="'+area+'" fill="url(#ddg)"/>'+
      '<line class="dd-zero" x1="'+PADL+'" x2="'+(W-PADR)+'" y1="'+yZero+'" y2="'+yZero+'"/>'+pct+hist+
      '<path class="dd-ln" d="'+line+'"/>'+
      '<text class="dd-mklbl" x="'+wx+'" y="'+(+wy+16)+'" fill="var(--rm-red)" text-anchor="'+worstAnchor+'">Worst '+fmtPct(minv)+' · '+monthYear(dateAt(i0+worst))+'</text>'+
      todayMarks+entMarks+'<circle class="dd-dot" cx="'+cx+'" cy="'+cy+'" r="4" fill="var(--rm-yellow)"/>'+
      '<line class="dd-cross" id="ddC" y1="'+PADT+'" y2="'+(H-PADB)+'" style="opacity:0"/><circle class="dd-hov" id="ddH" r="4.5" style="opacity:0"/>'+
      '<text class="dd-hov-date" id="ddD" y="'+(H-21)+'" text-anchor="middle" style="opacity:0"></text>'+
      '<rect id="ddHit" x="'+PADL+'" y="0" width="'+(W-PADL-PADR)+'" height="'+H+'" fill="transparent" style="cursor:crosshair"/>'+entHits+'</svg>';
    layoutLabels(host,PADT+12,H-PADB+12);
    const svg=host.querySelector("svg"), hit=host.querySelector("#ddHit");
    const cross=host.querySelector("#ddC"), hov=host.querySelector("#ddH"), dateLabel=host.querySelector("#ddD");
    const athNow=athTop, moeda=A.moeda||"";
    const place=(sx,sy)=>{ const tw=tip.offsetWidth||220, th=tip.offsetHeight||120; let tx=sx+14, ty=sy-th-12;
      if(tx+tw>window.innerWidth-8) tx=sx-tw-14; tx=Math.max(8,Math.min(tx,window.innerWidth-tw-8));
      if(ty<8) ty=sy+14; ty=Math.min(ty,innerHeight-th-8); tip.style.opacity=1; tip.style.left=tx+"px"; tip.style.top=ty+"px"; };
    const inspectPoint=ev=>{
      const r=svg.getBoundingClientRect(), vx=(ev.clientX-r.left)/r.width*W;
      let i=Math.round((vx-PADL)/(W-PADL-PADR)*(n-1)); i=Math.max(0,Math.min(n-1,i));
      const px=xOf(i,n), py=yOf(dd[i]);
      cross.setAttribute("x1",px); cross.setAttribute("x2",px); cross.style.opacity=1;
      hov.setAttribute("cx",px); hov.setAttribute("cy",py); hov.style.opacity=OBS[i0+i]?1:0;
      const d=dateAt(i0+i); dateLabel.textContent=monthYear(d); dateLabel.setAttribute("x",px);
      dateLabel.setAttribute("text-anchor",px<PADL+42?"start":px>W-PADR-42?"end":"middle"); dateLabel.style.opacity=1;
      const traded=OBS[i0+i]?tradedAt(A,p[i],i0+i,"close"):null;
      tip.innerHTML='<span class="td">'+sessionDate(i0+i,A.sd)+'</span>'+(OBS[i0+i]?
        (traded!=null?'<div class="tr"><span>Price</span><b>'+moeda+' '+fmtNum(traded)+'</b></div>':'')+
        '<div class="tr"><span>Adj. close</span><b>'+moeda+' '+fmtNum(p[i])+'</b></div>'+
        '<div class="tr"><span>DD</span><b class="'+(dd[i]<0?"neg":"")+'">'+fmtPct(dd[i])+'</b></div>'+
        (s.status==="ready"?'<div class="tr tr-sep"><span>Same DD today</span><b>'+moeda+' '+fmtNum(athNow*(1+dd[i]/100))+'</b></div>':'')+
        (R.meth==="WF"&&S.hist?'<div class="tr"><span>P75 / P90 / P95 then</span><b>'+(R.L.l95[i+R.off]==null?'no lines yet':[R.L.l75,R.L.l90,R.L.l95].map(a=>a[i+R.off].toFixed(1)).join(" / "))+'</b></div>':'')
        :'<div class="tr"><span>Missing weekly close</span></div>');
      place(r.left+px/W*r.width-2, r.top+py/H*r.height+2);
    };
    hit.addEventListener("pointermove",inspectPoint); hit.addEventListener("pointerdown",inspectPoint);
    const pxf=v=>moeda+" "+Number(v).toLocaleString("en-US",{minimumFractionDigits:v<1?3:2,maximumFractionDigits:v<1?3:2});
    const showEnt=ev=>{
      const k=+ev.currentTarget.dataset.k, e=ents[k]; if(!e) return;
      host.querySelectorAll(".dd-ent.on").forEach(c=>c.classList.remove("on"));
      const dot=host.querySelector('.dd-ent[data-k="'+k+'"]'); if(dot) dot.classList.add("on");
      cross.style.opacity=0; hov.style.opacity=0; dateLabel.style.opacity=0;
      const gi=e.g, z1=v=>Math.abs(v).toFixed(1)==="0.0";
      const sp=v=>(z1(v)?"":v>0?"+":"−")+Math.abs(v).toFixed(1)+"%", cl=v=>z1(v)?"mu":v>0?"pos":"neg";
      const lineLab=R.meth==="WF"?e.z+" at signal ("+wfTag(R.win)+")":e.z+" ("+(R.win?R.win+"Y window":"full history")+")";
      const execution=R.ex==="line"?"Line price (theoretical)":e.status==="pending"?"Pending · awaiting next completed week":
        e.status==="gap"?"Excluded · missing execution week":FILL_LABELS[e.type]+" · "+sessionDate(gi+1,e.type==="C"?A.sd:A.od);
      const xr='<div class="er"><span>Execution</span><b>'+execution+'</b></div>';
      // The price traded at the time, under each adjusted price (session of each price).
      const tp=v=>v==null?'':'<small class="tpx">Price '+pxf(v)+'</small>';
      const fillAt=e.px==null?null:R.ex==="line"?tradedAt(A,e.px,gi,"close"):e.type==="C"?tradedAt(A,e.px,gi+1,"close"):
        e.type==="P"?tradedAt(A,e.px,gi,"close"):tradedAt(A,e.px,gi+1,"open");
      let h='<div class="dd-ec" style="--zc:var('+ZC[e.z]+')"><div class="eh"><span class="zp">'+e.z+'</span>'+
        '<span class="ed">'+sessionDate(gi,A.sd)+'</span><b class="ep">'+(e.px==null?'—':pxf(e.px))+'</b></div>'+
        (e.first?'<div class="pm-init">Initial Entry — Already Below Zone</div><div class="pm-initn">The first eligible weekly close was already below the zone.</div>':'')+
        '<div class="pm-ecr">'+(fillAt!=null?'<div class="er"><span>Price at fill</span><b>'+pxf(fillAt)+'</b></div>':'')+
        '<div class="er"><span>'+lineLab+'</span><b>'+fmtPct(e.line)+'</b></div>'+
        '<div class="er"><span>Line price</span><b>'+pxf(e.theo)+tp(tradedAt(A,e.theo,gi,"close"))+'</b></div>'+
        '<div class="er"><span>Weekly close · DD</span><b>'+pxf(e.close)+' · <i class="neg">'+sp(e.dd)+'</i>'+tp(tradedAt(A,e.close,gi,"close"))+'</b></div>'+xr+'</div>'+
        '<table><thead><tr><th>After signal</th><th>Price</th><th>Adj.</th><th>Total</th><th>Per year</th></tr></thead><tbody>';
      ER_H.forEach(([y,w])=>{ const r=e.h[y];
        const status=e.status==="gap"?"excluded":e.status==="pending"?"pending":e.i+w>=R.p.length?"open":"missing exit";
        const at=r?tradedAt(A,R.p[e.i+w],gi+w,"close"):null;
        h+=r?'<tr><td>'+y+'Y<br>'+sessionDate(gi+w,A.sd)+'</td><td>'+(at==null?'—':pxf(at))+'</td><td>'+pxf(R.p[e.i+w])+'</td><td class="'+cl(r.end)+'">'+sp(r.end)+'</td><td class="'+cl(r.ann)+'">'+sp(r.ann)+'</td></tr>'
            :'<tr><td>'+y+'Y</td><td class="na">—</td><td class="na">—</td><td class="na">'+status+'</td><td class="na">—</td></tr>'; });
      tip.innerHTML=h+'</tbody></table><div class="pm-adj">Horizons count from the signal week\'s close. Price: traded at the time. Adj.: adjusted for dividends and splits; returns use adjusted prices.</div></div>';
      const r=svg.getBoundingClientRect();
      place(r.left+(+ev.currentTarget.getAttribute("cx"))/W*r.width, r.top+(+ev.currentTarget.getAttribute("cy"))/H*r.height);
    };
    host.querySelectorAll(".dd-enthit").forEach(c=>{
      c.addEventListener("pointerenter",showEnt); c.addEventListener("pointerdown",showEnt);
      c.addEventListener("pointerleave",e=>{ if(e.pointerType==="touch") return; tip.style.opacity=0;
        host.querySelectorAll(".dd-ent.on").forEach(x=>x.classList.remove("on")); });
    });
    hit.addEventListener("pointerleave",e=>{ if(e.pointerType==="touch") return; cross.style.opacity=0; hov.style.opacity=0; dateLabel.style.opacity=0; tip.style.opacity=0; });
  }
  function layoutLabels(host,yMin,yMax){
    const placed=[];
    const clash=b=>placed.some(p=>b.x<p.x+p.width+2&&p.x<b.x+b.width+2&&b.y<p.y+p.height&&p.y<b.y+b.height);
    const inside=b=>b.x>=PADL-2&&b.x+b.width<=W-PADR+2;
    host.querySelectorAll(".dd-mklbl, .dd-today").forEach(el=>{
      const x0=+el.getAttribute("x"), y0=+el.getAttribute("y"), a0=el.getAttribute("text-anchor");
      const ys=[y0,y0+13,y0+26,y0+39,y0+52];
      if(el.dataset.ty){ const ty=+el.dataset.ty; ys.push(ty-9,ty-22,ty-35,ty-48); }
      const spots=[]; ys.forEach(y=>{ if(y>=yMin&&y<=yMax) spots.push([y,a0,x0],[y,"start",x0+6],[y,"end",x0-6]); });
      let done=false;
      for(const sp of spots){ el.setAttribute("y",sp[0].toFixed(1)); el.setAttribute("text-anchor",sp[1]); el.setAttribute("x",sp[2].toFixed(1));
        const bb=el.getBBox(); if(!clash(bb)&&inside(bb)){ placed.push(bb); done=true; break; } }
      if(!done){ el.setAttribute("y",y0.toFixed(1)); el.setAttribute("text-anchor",a0); el.setAttribute("x",x0.toFixed(1)); placed.push(el.getBBox()); }
    });
  }

  /* ---- delegated icon click (capture: beat the row-expand handler) ---- */
  document.addEventListener("fm:entry-results",e=>{
    const key=e.detail;
    if(!DATA[key]) return;
    setView("results"); S.win=0; S.meth=S.mr="WF"; S.ex="open";
    open(key);
  });
  document.addEventListener("fm:cagr-window",e=>{
    const {key,years}=e.detail;
    if(!DATA[key]||!WINDOWS.some(w=>w[0]===years)) return;
    setView("chart"); S.win=years; open(key);
  });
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
  /* test hooks: only when a validation page sets window.DD_TEST=true before this script */
  if(window.DD_TEST===true) window.DD_TEST={setAsset,open,render,setView,study,wfLines,wfToday,rollLines,rollToday,rollCalc,rollBase,
    detect,windowStart,makeView,wfL,wfT,wfTag,S,MLAB,XLAB,TIPS,ER_H,ER_Z,WINDOWS,iso,longDate,fmtPct,fmtNum,tOf,PADL,
    get A(){return A;}, get KEY(){return KEY;}, get N(){return N;}, get NC(){return NC;}, get T0(){return T0;},
    get W(){return W;}, get PADR(){return PADR;}, get card(){return card;}, get tip(){return tip;}, get modal(){return modal;}};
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
.research-v2 .wc-tl-cell.w-buy{background:var(--rm-green);border-color:var(--rm-green)}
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
    if(!target && fallback) document.getElementById('mxFilterReset').click(); target=target||fallback;
    if(!target) return;
    target.scrollIntoView({behavior:'smooth', block:'center'});
    target.classList.add('wc-flash');
    setTimeout(function(){ target.classList.remove('wc-flash'); }, 1800);
  });

  /* ---- daily signal timeline inside the expanded row detail ----
     window.SIGNAL_HISTORY = { TICKER: [["YYYY-MM-DD","Signal"], ...] } */
  var HIST = window.SIGNAL_HISTORY || {};
  var TL_DAYS = 14;
  var TL_WEEKS = 12;
  var CLS = {UltraBuy:'s-ub', Buy:'s-b', Neutral:'s-n', Sell:'s-s'};
  function dailyStrip(seq){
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
    return wrap;
  }
  /* Weekly buy zone over the last 12 weeks: the RSI backtest's rule (weekly RSI at the
     week's close <= buy threshold, with the monthly and RiskD1 gates) on the drawdown series; the
     week in progress takes the row's live signal, so the strip never contradicts it. */
  function weeklyStrip(row, dd){
    var rec = dd && dd.bt && dd.bt.recent_weeks;
    if(!rec || !rec.length) return null;
    var live = row.dataset.signal || '';
    var inProgress = dd.nc != null && dd.nc < (dd.p || []).length;
    var shown = rec.slice(-TL_WEEKS), cells = '';
    for(var i = shown.length; i < TL_WEEKS; i++)
      cells += '<span class="wc-tl-cell" title="no data"></span>';
    shown.forEach(function(w, k){
      var current = inProgress && k === shown.length - 1;
      var buy = current ? (live === 'Buy' || live === 'UltraBuy') : w[3] === 1;
      var rsi = (w[1] == null ? 'no RSI' : 'RSIW ' + w[1] + (w[2] == null ? '' : ' &middot; RSIM ' + w[2]))
              + (w.length > 4 ? ' &middot; ' + (w[4] == null ? 'no RiskD1' : 'RiskD1 ' + w[4].toFixed(2)) : '');
      var title = 'Week of ' + w[0] + (current ? ' (in progress) &middot; live signal ' + (live || 'n/a')
                                               : ' &middot; ' + rsi + ' at the close &middot; ' + (buy ? 'buy' : 'no buy'));
      cells += '<span class="wc-tl-cell' + (buy ? ' w-buy' : '') + '" title="' + title + '"></span>';
    });
    var wrap = document.createElement('span');
    wrap.className = 'detail-item wc-weeks';
    wrap.innerHTML = '<span class="k">Signal &middot; last '+TL_WEEKS+'w</span>'
                   + '<span class="v wc-tl">'+cells+'</span>';
    return wrap;
  }
  function injectTimeline(row){
    var d = row._detail;
    if(!d) return;
    var inner = d.querySelector('.detail-inner');
    if(!inner) return;
    var tkEl = row.querySelector('.tk-badge');
    var tk = tkEl ? tkEl.textContent.trim() : '';
    var links = inner.querySelector('.detail-links');
    if(!inner.querySelector('.wc-detail')){
      var seq = HIST[tk];
      if(seq && seq.length) inner.insertBefore(dailyStrip(seq), links);
    }
    if(!inner.querySelector('.wc-weeks')){
      var weeks = weeklyStrip(row, (window.DD_DATA || {})[tk]);
      if(weeks) inner.insertBefore(weeks, links);
    }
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
  border-radius:999px;font-family:var(--mono);font-size:.62rem;font-weight:800;text-transform:uppercase;white-space:nowrap;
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
body.research-v2.profile-field-v3.data-contract-open .desk-highlights,
body.research-v2.profile-field-v3.data-contract-open .main,
body.research-v2.profile-field-v3.data-contract-open .footer{display:none!important}
body.research-v2.profile-field-v3.data-contract-open .data-contract-board{
  display:block;min-height:calc(100vh - var(--chrome-h,118px));padding-top:28px;padding-bottom:42px;
}
@keyframes dqPulse{
  0%,100%{box-shadow:none}25%{box-shadow:inset 0 0 0 999px rgba(67,215,232,.055)}
}
@media(min-width:961px){.research-v2.profile-field-v3 .dq-stats.dq-stats7{grid-template-columns:repeat(7,minmax(0,1fr))}}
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
      closeContract(); if(row.hidden)document.getElementById('mxFilterReset').click();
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
/* ===== BACKTEST RESULTS (consolidated RSI backtest with the Setup builder filters) ===== */
$B{
  max-width:1380px;margin:20px auto 0;padding:0 clamp(16px,3vw,34px);
  --btb-med-pos:color-mix(in srgb,var(--rm-green) 45%,#fff);
  --btb-med-neg:color-mix(in srgb,var(--rm-red) 45%,#fff);
  --btb-sans:Inter,"Segoe UI",system-ui,-apple-system,sans-serif;
}
body.research-v2.profile-field-v3:not(.backtest-open) .backtest-board{display:none}
body.research-v2.profile-field-v3.backtest-open .executive-board,
body.research-v2.profile-field-v3.backtest-open .desk-highlights,
body.research-v2.profile-field-v3.backtest-open .main,
body.research-v2.profile-field-v3.backtest-open .footer{display:none!important}
body.research-v2.profile-field-v3.backtest-open .backtest-board{
  display:block;min-height:calc(100vh - var(--chrome-h,118px));padding-top:28px;padding-bottom:42px;
}
$B button,$B select,$B input{font-family:inherit}
$B button:disabled{opacity:.45;cursor:default!important}
$B .btb-shell{
  position:relative;border:1px solid var(--rm-line);border-radius:var(--radius);
  background:linear-gradient(165deg,var(--rm-surface) 0%,var(--rm-surface-2) 100%);
}
$B .btb-shell::before{content:"";position:absolute;top:0;left:0;right:0;height:2px;border-radius:14px 14px 0 0;background:linear-gradient(90deg,var(--rm-cyan),color-mix(in srgb,var(--rm-cyan) 30%,transparent) 60%,transparent)}

/* hero banner: layered tints, a dot grid on the right, the 3-step flow and the universe */
$B .btb-head{
  position:relative;overflow:hidden;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:20px 34px;align-items:center;
  padding:26px 24px 22px;border-bottom:1px solid var(--rm-line-soft);border-radius:var(--radius) var(--radius) 0 0;
  background:
    radial-gradient(560px 240px at 0% 0%,rgba(38,208,232,.13),transparent 70%),
    radial-gradient(460px 260px at 100% 0%,rgba(179,150,255,.11),transparent 72%),
    radial-gradient(420px 220px at 62% 135%,rgba(46,230,166,.09),transparent 72%);
}
$B .btb-head::after{
  content:"";position:absolute;inset:0;pointer-events:none;
  background-image:radial-gradient(rgba(148,170,200,.16) 1px,transparent 1.2px);background-size:16px 16px;
  -webkit-mask-image:linear-gradient(90deg,transparent 35%,#000 85%);mask-image:linear-gradient(90deg,transparent 35%,#000 85%);opacity:.55;
}
$B .btb-head>*{position:relative;z-index:1}
$B .btb-eyebrow{display:inline-flex;align-items:center;gap:10px;color:var(--rm-cyan);font:700 .66rem var(--mono);letter-spacing:2.2px;text-transform:uppercase}
$B .btb-eyebrow::before{content:"";width:28px;height:2px;border-radius:2px;background:linear-gradient(90deg,var(--rm-cyan),#b396ff)}
$B .btb-eyebrow i{font-style:normal;color:#b396ff}
$B .btb-head h2{margin:10px 0 8px;font-size:1.42rem;font-weight:800;line-height:1.22;letter-spacing:-.02em;color:var(--rm-text)}
$B .btb-head h2 .btb-grad{background:linear-gradient(90deg,#26d0e8,#2ee6a6 55%,#b8f36b);-webkit-background-clip:text;background-clip:text;color:transparent}
$B .btb-head p{margin:0;max-width:640px;color:var(--rm-muted);font-size:.86rem;line-height:1.55}
$B .btb-head p b{color:var(--rm-text);font-weight:700}
$B .btb-uni{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}
$B .btb-uchip{
  --uc:var(--rm-cyan);display:inline-flex;align-items:center;gap:8px;padding:6px 11px 6px 8px;border-radius:999px;
  border:1px solid color-mix(in srgb,var(--uc) 34%,transparent);background:color-mix(in srgb,var(--uc) 9%,rgba(10,13,18,.6));
  color:var(--rm-muted);font-size:.72rem;font-weight:700;white-space:nowrap;
}
$B .btb-uchip .btb-ui{display:grid;place-items:center;width:20px;height:20px;border-radius:6px;background:color-mix(in srgb,var(--uc) 20%,transparent);color:var(--uc)}
$B .btb-uchip .btb-ui svg{width:12px;height:12px}
$B .btb-uchip b{color:var(--rm-text);font:800 .82rem var(--mono);font-variant-numeric:tabular-nums}
$B .btb-mdots{display:inline-flex;gap:3px}
$B .btb-mdots i{width:7px;height:7px;border-radius:50%;background:var(--c)}
$B .btb-flow-wrap{display:flex;flex-direction:column;align-items:flex-end;gap:12px}
$B .btb-flow{display:flex;align-items:stretch}
$B .btb-step{
  --sc:var(--rm-cyan);display:flex;gap:10px;align-items:flex-start;width:234px;padding:12px 13px;border-radius:12px;
  border:1px solid color-mix(in srgb,var(--sc) 32%,transparent);
  background:linear-gradient(160deg,color-mix(in srgb,var(--sc) 15%,rgba(10,13,18,.75)),color-mix(in srgb,var(--sc) 4%,rgba(10,13,18,.75)));
  box-shadow:0 10px 26px -18px var(--sc);
}
$B .btb-step .btb-si{flex:none;display:grid;place-items:center;width:32px;height:32px;border-radius:9px;background:color-mix(in srgb,var(--sc) 20%,transparent);color:var(--sc)}
$B .btb-step .btb-si svg{width:17px;height:17px}
$B .btb-step em{display:block;font:800 .62rem var(--mono);font-style:normal;letter-spacing:.12em;text-transform:uppercase;color:var(--sc)}
$B .btb-step b{display:block;margin-top:3px;font-size:.8rem;font-weight:800;line-height:1.25;color:var(--rm-text);white-space:nowrap}
$B .btb-step span{display:block;margin-top:3px;color:var(--rm-muted);font-size:.68rem;font-weight:600;line-height:1.35}
$B .btb-link{align-self:center;flex:none;width:26px;height:2px;margin:0 -1px;position:relative;background:linear-gradient(90deg,var(--a),var(--b));opacity:.8}
$B .btb-link::after{content:"";position:absolute;right:-1px;top:-4px;border:5px solid transparent;border-left:6px solid var(--b);border-right:0}
$B .btb-hints{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:6px 14px;color:var(--rm-dim);font-size:.7rem;font-weight:700}
$B .btb-hints span{display:inline-flex;align-items:center;gap:6px}
$B .btb-hints kbd{display:inline-grid;place-items:center;min-width:20px;height:20px;padding:0 5px;border:1px solid var(--rm-line);border-radius:6px;background:var(--rm-surface-3);color:var(--rm-muted);font:800 .66rem var(--mono)}

/* shared numbers */
$B .btb-n{font-family:var(--mono);font-weight:800;font-size:.88rem;font-variant-numeric:tabular-nums;white-space:nowrap;color:var(--rm-text)}
$B .pos{color:var(--rm-green)}$B .neg{color:var(--rm-red)}$B .warn{color:var(--rm-yellow)}
$B .btb-n.na{color:var(--rm-dim);font-weight:600}
$B .btb-md{display:block;margin-top:3px;font:700 .76rem var(--mono);font-variant-numeric:tabular-nums;white-space:nowrap;color:var(--rm-muted)}
$B .btb-md.pos{color:var(--btb-med-pos)}$B .btb-md.neg{color:var(--btb-med-neg)}$B .btb-md.na{color:var(--rm-dim)}
$B .btb-sub{display:block;margin-top:3px;color:var(--rm-dim);font-size:.66rem;font-weight:700;white-space:nowrap}
$B .btb-dl{font:800 .72rem var(--mono);white-space:nowrap}
$B .btb-dl.up{color:var(--rm-green)}$B .btb-dl.down{color:var(--rm-red)}$B .btb-dl.flat{color:var(--rm-muted)}
$B .btb-vs{display:block;margin-top:6px;color:var(--rm-dim);font-size:.68rem;font-weight:700;line-height:1.5;white-space:normal}
$B .btb-vs em{display:block;font-style:normal;font-size:.62rem;letter-spacing:.06em;text-transform:uppercase}

/* Setup builder: the matrix command bar's tiles, one accent per control */
$B .btb-setup{
  position:relative;margin:16px 22px 0;padding:10px;border:1px solid rgba(148,170,200,.14);border-radius:14px;
  background:linear-gradient(180deg,#0b1620,#08111a);
}
$B .btb-setup::before{content:"";position:absolute;left:16px;right:16px;top:-1px;height:2px;border-radius:2px;background:linear-gradient(90deg,#26d0e8,#fc8786 22%,#ff9d5c 44%,#6ea2ff 64%,#f1bc4b 82%,#b396ff)}
$B .btb-sbar{--mk:var(--rm-cyan);display:flex;flex-wrap:wrap;align-items:stretch;gap:8px}
$B .btb-ctl{position:relative;display:flex;min-width:0}
$B .btb-ctl.grow{flex:1 1 160px}
$B .btb-ctl>.btb-stile{flex:1;min-width:0}
$B .btb-stile{
  position:relative;display:flex;align-items:center;gap:11px;min-width:0;padding:8px 12px 8px 8px;border-radius:12px;
  border:1px solid rgba(148,170,200,.15);color:var(--rm-text);text-align:left;
  background:radial-gradient(150px 70px at 0% 0%,color-mix(in srgb,var(--mk) 14%,transparent),transparent 75%),linear-gradient(180deg,#101b26,#0b131c);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.04);
  transition:border-color .16s,box-shadow .16s,transform .16s;
}
/* a set filter: its accent underlines the tile, rims it and lights a dot on its icon */
$B .btb-stile::before{content:"";position:absolute;left:14px;right:14px;bottom:-1px;height:2px;border-radius:2px;background:var(--mk);opacity:0;transition:opacity .16s}
$B button.btb-stile{padding-right:32px;cursor:pointer}
$B button.btb-stile::after{content:"";position:absolute;right:13px;top:50%;width:6px;height:6px;border-right:2px solid var(--rm-dim);border-bottom:2px solid var(--rm-dim);transform:translateY(-70%) rotate(45deg);transition:transform .16s,border-color .16s}
$B button.btb-stile:hover::after,$B button.btb-stile[aria-expanded="true"]::after,$B .btb-stile.is-set::after{border-color:var(--mk)}
$B button.btb-stile[aria-expanded="true"]::after{transform:translateY(-20%) rotate(225deg)}
$B button.btb-stile:hover{border-color:color-mix(in srgb,var(--mk) 48%,transparent);transform:translateY(-1px)}
$B .btb-stile.is-set,$B button.btb-stile[aria-expanded="true"]{
  border-color:color-mix(in srgb,var(--mk) 70%,transparent);
  background:radial-gradient(190px 90px at 0% 0%,color-mix(in srgb,var(--mk) 24%,transparent),transparent 78%),linear-gradient(180deg,color-mix(in srgb,var(--mk) 7%,#101b26),#0b131c);
  box-shadow:0 0 0 1px color-mix(in srgb,var(--mk) 18%,transparent),0 12px 26px -18px var(--mk);
}
$B .btb-stile.is-set::before{opacity:.95}
$B .btb-stile .btb-ic{position:relative;flex:none;display:grid;place-items:center;width:32px;height:32px;border-radius:9px;color:var(--mk);
  background:linear-gradient(160deg,color-mix(in srgb,var(--mk) 26%,transparent),color-mix(in srgb,var(--mk) 8%,transparent));box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--mk) 32%,transparent)}
$B .btb-stile .btb-ic svg{width:17px;height:17px}
$B .btb-stile.is-set .btb-ic::after{content:"";position:absolute;top:-3px;right:-3px;width:8px;height:8px;border-radius:50%;background:var(--mk);box-shadow:0 0 0 2px #0b131c}
$B .btb-stile .btb-tx{display:grid;gap:2px;min-width:0}
$B .btb-stile .btb-tx small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:color-mix(in srgb,var(--mk) 82%,#fff);font:800 .64rem var(--mono);letter-spacing:.12em;text-transform:uppercase}
$B .btb-stile .btb-val{display:flex;align-items:center;gap:6px;overflow:hidden;white-space:nowrap;color:#dbe4ec;font-size:.86rem;font-weight:700}
$B .btb-stile.is-set .btb-val{color:#fff}
$B .btb-stile.base{cursor:help}
$B .btb-stile.zt{flex:none;gap:8px;padding-right:8px}
$B .btb-stile.zt .btb-tx{min-width:76px;margin-right:2px}
$B .btb-sw{flex:none;width:9px;height:9px;border-radius:50%}
$B .btb-dots{display:inline-flex}
$B .btb-mdot{width:10px;height:10px;margin-left:-3px;border-radius:50%;background:var(--c);border:1.5px solid #0d1823}
$B .btb-dots .btb-mdot:first-child{margin-left:0}
$B .btb-plus{align-self:center;color:var(--rm-dim);font-weight:900}
$B .btb-ztog{
  --c:var(--rm-yellow);display:inline-flex;align-items:center;gap:7px;padding:6px 9px;border-radius:9px;cursor:pointer;white-space:nowrap;
  border:1px solid color-mix(in srgb,var(--c) 40%,transparent);color:color-mix(in srgb,var(--c) 75%,#fff);font:800 .8rem var(--mono);
  background:linear-gradient(160deg,color-mix(in srgb,var(--c) 14%,#0d1823),color-mix(in srgb,var(--c) 4%,#0b141d));transition:transform .16s,border-color .16s;
}
$B .btb-ztog.p95{--c:var(--rm-red)}
$B .btb-ztog .btb-ck{display:grid;place-items:center;width:16px;height:16px;border-radius:50%;border:1.5px solid color-mix(in srgb,var(--c) 60%,transparent);font-size:.62rem;line-height:1}
$B .btb-ztog b{padding:1px 6px;border-radius:6px;background:color-mix(in srgb,var(--c) 15%,transparent);color:var(--c);font:800 .68rem var(--mono)}
$B .btb-ztog:hover{border-color:color-mix(in srgb,var(--c) 75%,transparent);transform:translateY(-1px)}
$B .btb-ztog.on{color:#061016;border-color:var(--c);background:linear-gradient(160deg,color-mix(in srgb,var(--c) 88%,#fff),var(--c));box-shadow:0 6px 20px color-mix(in srgb,var(--c) 28%,transparent)}
$B .btb-ztog.on .btb-ck{background:#061016;border-color:#061016;color:var(--c)}
$B .btb-ztog.on .btb-ck::before{content:"\2713"}
$B .btb-ztog.on b{color:#061016;background:rgba(6,16,22,.16)}
$B .btb-reset{flex:none;display:inline-flex;align-items:center;gap:7px;padding:0 13px;border:1px solid rgba(148,170,200,.18);border-radius:10px;background:none;color:var(--rm-muted);font-size:.78rem;font-weight:800;cursor:pointer}
$B .btb-reset svg{width:15px;height:15px}
$B .btb-reset:not(:disabled){border-color:color-mix(in srgb,var(--rm-red) 45%,transparent);color:#ffb7be;background:linear-gradient(160deg,rgba(255,100,114,.15),rgba(255,100,114,.04))}
$B .btb-reset:not(:disabled):hover{border-color:var(--rm-red);color:#fff}
$B .btb-sum{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;margin:10px 4px 0;padding-top:10px;border-top:1px solid var(--rm-line-soft);color:var(--rm-muted);font-size:.76rem;font-weight:700}
$B .btb-sum .btb-cnt b{color:var(--rm-cyan);font:800 1.05rem var(--mono)}
$B .btb-sum .btb-nt{color:var(--rm-dim);font-weight:600}
$B .btb-achips{display:inline-flex;flex-wrap:wrap;gap:6px;margin-left:auto}
$B .btb-achip{--c:var(--rm-cyan);display:inline-flex;align-items:center;gap:6px;padding:3px 4px 3px 10px;border:1px solid color-mix(in srgb,var(--c) 45%,transparent);border-radius:999px;background:color-mix(in srgb,var(--c) 12%,transparent);color:color-mix(in srgb,var(--c) 50%,#fff);font-size:.72rem;font-weight:800;white-space:nowrap}
$B .btb-achip button{display:grid;place-items:center;width:18px;height:18px;padding:0;border:0;border-radius:50%;background:rgba(255,255,255,.1);color:inherit;font-size:.8rem;line-height:1;cursor:pointer}
$B .btb-achip button:hover{background:rgba(255,100,114,.35);color:#fff}
$B .btb-notes{margin:6px 4px 0;color:var(--rm-dim);font-size:.72rem;font-weight:600;line-height:1.5}

/* popovers: the accent of their control */
$B .btb-pop{
  position:absolute;z-index:40;top:calc(100% + 8px);left:0;min-width:230px;padding:8px;border-radius:13px;
  border:1px solid color-mix(in srgb,var(--mk,#26d0e8) 38%,transparent);background:#0c1620;box-shadow:0 24px 60px rgba(0,0,0,.6),0 0 0 1px rgba(0,0,0,.4);
}
$B .btb-pop.right,$B .btb-pop.flip{left:auto;right:0}
$B .btb-pop{max-width:calc(100vw - 24px)}
$B .btb-pop[hidden]{display:none}
$B .btb-pop-h{margin:2px 2px 10px;color:var(--mk,var(--rm-muted));font:800 .66rem var(--mono);letter-spacing:.1em;text-transform:uppercase}
$B .btb-pop.rk{width:420px;padding:12px}
$B .btb-rk-h{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin:0 2px 10px}
$B .btb-rk-h b{color:var(--mk);font:800 .8rem var(--mono);letter-spacing:.1em;text-transform:uppercase}
$B .btb-rk-h span{color:var(--rm-dim);font-size:.7rem;font-weight:700}
$B .btb-rk-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px}
$B .btb-rk-opt{
  --rc:#94a2b8;position:relative;overflow:hidden;display:flex;flex-direction:column;align-items:flex-start;gap:5px;padding:11px 9px 9px;
  border:1px solid color-mix(in srgb,var(--rc) 30%,transparent);border-radius:9px;background:color-mix(in srgb,var(--rc) 8%,#0d1823);
  color:var(--rm-text);cursor:pointer;text-align:left;transition:border-color .15s,transform .15s;
}
$B .btb-rk-opt::before{content:"";position:absolute;top:0;left:0;right:0;height:3px;background:var(--rc)}
$B .btb-rk-opt .v{font:800 .86rem var(--mono);white-space:nowrap}
$B .btb-rk-opt .c{color:var(--rm-dim);font:700 .66rem var(--mono);white-space:nowrap}
$B .btb-rk-opt:hover{border-color:color-mix(in srgb,var(--rc) 70%,transparent);transform:translateY(-1px)}
$B .btb-rk-opt.on{border-color:var(--rc);background:color-mix(in srgb,var(--rc) 22%,#0d1823);box-shadow:0 0 0 1px color-mix(in srgb,var(--rc) 30%,transparent)}
$B .btb-rk-opt.on .v{color:#fff}
$B .btb-rk-opt.on .c{color:color-mix(in srgb,var(--rc) 55%,#fff)}
$B .btb-rk-scale{position:relative;height:8px;margin:14px 2px 0;border-radius:999px;background:var(--grad)}
$B .btb-rk-scale::after{content:"";position:absolute;top:0;bottom:0;left:var(--cut);right:0;border-radius:0 999px 999px 0;background:rgba(6,10,15,.74)}
$B .btb-rk-scale i{display:none;position:absolute;top:-4px;bottom:-4px;left:var(--cut);width:3px;margin-left:-1.5px;border-radius:2px;background:#fff;box-shadow:0 0 8px rgba(255,255,255,.6)}
$B .btb-rk-scale.has-cut i{display:block}
$B .btb-rk-ax{display:flex;justify-content:space-between;margin:6px 2px 0;color:var(--rm-dim);font:700 .64rem var(--mono)}
$B .btb-pop.hzp{width:548px}
$B .btb-rk-grid.hz{grid-template-columns:repeat(6,minmax(0,1fr))}
$B .btb-hb{display:grid;grid-template-columns:repeat(6,1fr);gap:6px;align-items:end;margin:14px 2px 0}
$B .btb-hb-col{display:flex;flex-direction:column;align-items:center;justify-content:flex-end;gap:4px}
$B .btb-hb-col b{color:var(--rm-dim);font:700 .66rem var(--mono)}
$B .btb-hb-col i{display:block;width:100%;border-radius:4px 4px 0 0;background:rgba(148,170,200,.16)}
$B .btb-hb-col span{color:var(--rm-dim);font:700 .64rem var(--mono);white-space:nowrap}
$B .btb-hb-col.in i{background:linear-gradient(180deg,var(--mk),color-mix(in srgb,var(--mk) 35%,transparent))}
$B .btb-hb-col.in b{color:color-mix(in srgb,var(--mk) 60%,#fff)}
$B .btb-hb-col.in span{color:var(--rm-muted)}
$B .btb-hb-cap{margin:6px 2px 0;color:var(--rm-dim);font-size:.66rem;font-weight:700;text-align:center}
$B .btb-pop.period{width:400px;padding:12px}
$B .btb-pop-hrow{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:2px 2px 10px}
$B .btb-pop-hrow .btb-pop-h{margin:0}
$B .btb-pclear{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border:1px solid color-mix(in srgb,var(--rm-red) 45%,transparent);border-radius:999px;background:color-mix(in srgb,var(--rm-red) 12%,transparent);color:#ffb7be;font-size:.68rem;font-weight:800;cursor:pointer}
$B .btb-pclear:not(:disabled):hover{background:color-mix(in srgb,var(--rm-red) 24%,transparent);color:#fff}
$B .btb-hist{display:flex;align-items:flex-end;gap:2px;height:76px;padding:6px 6px 0;border-radius:9px 9px 0 0;background:linear-gradient(180deg,rgba(255,255,255,.035),rgba(255,255,255,.008))}
$B .btb-hbar{flex:1;min-width:4px;height:100%;display:flex;align-items:flex-end;padding:0;border:0;background:none;cursor:pointer}
$B .btb-hbar i{display:block;width:100%;border-radius:3px 3px 1px 1px;background:color-mix(in srgb,var(--bc) 24%,#141c27);transition:background .12s,box-shadow .12s,filter .12s}
$B .btb-hbar:hover i{background:color-mix(in srgb,var(--bc) 50%,#141c27)}
$B .btb-hbar.in i{background:linear-gradient(180deg,color-mix(in srgb,var(--bc) 55%,#fff) 0%,var(--bc) 55%,color-mix(in srgb,var(--bc) 70%,#000) 100%)}
$B .btb-hbar.in:hover i{filter:brightness(1.18)}
$B .btb-hbar.picked i{box-shadow:0 0 0 1px color-mix(in srgb,var(--bc) 65%,transparent),0 0 12px color-mix(in srgb,var(--bc) 50%,transparent)}
$B .btb-hbar:focus-visible{outline:2px solid #fff;outline-offset:1px}
$B .btb-hist-ax{display:flex;gap:2px;padding:5px 6px 0;border-top:1px solid rgba(148,170,200,.2)}
$B .btb-hist-ax span{flex:1;min-width:4px;color:var(--rm-muted);font:700 .62rem var(--mono);text-align:center;white-space:nowrap}
$B .btb-hist-legend{display:flex;flex-wrap:wrap;gap:4px 12px;margin:8px 2px 0;color:var(--rm-muted);font-size:.66rem;font-weight:700}
$B .btb-hist-legend i{display:inline-block;width:9px;height:9px;margin-right:5px;border-radius:2px;background:var(--bc);vertical-align:-1px}
$B .btb-hist-tip{margin:7px 2px 0;color:var(--rm-dim);font-size:.68rem;font-weight:600}
$B .btb-yr{display:flex;flex-wrap:wrap;gap:8px 14px;margin:12px 0 10px}
$B .btb-yr label{display:flex;align-items:center;gap:7px;color:var(--rm-dim);font-size:.68rem;font-weight:800;letter-spacing:.06em;text-transform:uppercase}
$B .btb-ysel{
  -webkit-appearance:none;appearance:none;padding:6px 28px 6px 10px;border:1px solid var(--rm-line);border-radius:8px;color:var(--rm-text);
  background:#0c151c url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 12'%3E%3Cpath d='M3 4.5l3 3 3-3' fill='none' stroke='%2393a7bb' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") no-repeat right 9px center/11px 11px;
  font:700 .78rem var(--mono);cursor:pointer;
}
$B .btb-ysel option{background:#0c151c;color:#edf4f6}
$B .btb-pop.period .btb-ysel{border-color:color-mix(in srgb,var(--mk) 38%,transparent);background-color:color-mix(in srgb,var(--mk) 9%,#0c151c)}
$B .btb-presets{display:flex;flex-wrap:wrap;gap:6px}
$B .btb-presets button{padding:5px 10px;border:1px solid var(--rm-line);border-radius:999px;background:none;color:var(--rm-muted);font-size:.72rem;font-weight:800;cursor:pointer}
$B .btb-presets button b{margin-left:5px;color:var(--rm-dim);font:700 .64rem var(--mono)}
$B .btb-presets button:hover{color:var(--rm-text)}
$B .btb-presets button.on{border-color:var(--mk,var(--rm-cyan));background:linear-gradient(160deg,color-mix(in srgb,var(--mk,var(--rm-cyan)) 85%,#fff),var(--mk,var(--rm-cyan)));color:#061016}
$B .btb-presets button.on b{color:#061016;opacity:.75}
$B .btb-pop.assets{width:372px;padding:10px}
$B .btb-qsel{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:0 0 10px;padding-bottom:10px;border-bottom:1px solid var(--rm-line-soft)}
$B .btb-qlbl{width:100%;color:var(--mk,var(--rm-dim));font:800 .64rem var(--mono);letter-spacing:.1em;text-transform:uppercase}
$B .btb-qtog{
  --c:#f1bc4b;display:inline-flex;align-items:center;gap:6px;padding:6px 9px;border:1px solid color-mix(in srgb,var(--c) 40%,transparent);border-radius:9px;
  background:linear-gradient(160deg,color-mix(in srgb,var(--c) 14%,#0d1823),color-mix(in srgb,var(--c) 4%,#0b141d));
  color:color-mix(in srgb,var(--c) 75%,#fff);font-size:.76rem;font-weight:800;white-space:nowrap;cursor:pointer;transition:transform .15s,border-color .15s;
}
$B .btb-qtog .btb-star{color:var(--c)}
$B .btb-qtog .btb-ck{display:grid;place-items:center;width:15px;height:15px;border:1.5px solid color-mix(in srgb,var(--c) 60%,transparent);border-radius:50%;font-size:.62rem;line-height:1}
$B .btb-qtog b{padding:1px 6px;border-radius:6px;background:color-mix(in srgb,var(--c) 15%,transparent);color:var(--c);font:800 .66rem var(--mono)}
$B .btb-qtog:hover{border-color:color-mix(in srgb,var(--c) 75%,transparent);transform:translateY(-1px)}
$B .btb-qtog.on{color:#061016;border-color:var(--c);background:linear-gradient(160deg,color-mix(in srgb,var(--c) 88%,#fff),var(--c));box-shadow:0 6px 18px color-mix(in srgb,var(--c) 28%,transparent)}
$B .btb-qtog.on .btb-star{color:#061016}
$B .btb-qtog.on .btb-ck{background:#061016;border-color:#061016;color:var(--c)}
$B .btb-qtog.on .btb-ck::before{content:"\2713"}
$B .btb-qtog.on b{color:#061016;background:rgba(6,16,22,.16)}
$B .btb-qhint{width:100%;color:var(--rm-dim);font-size:.66rem;font-weight:600}
$B .btb-bic{display:inline-grid;place-items:center;color:var(--c)}
$B .btb-bic svg{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
$B .btb-qtog.on .btb-bic{color:#061016}
$B .btb-qrow{display:flex;align-items:center;justify-content:space-between;gap:8px}
$B .btb-bmode{display:inline-flex;gap:2px;padding:2px;border:1px solid var(--rm-line);border-radius:999px}
$B .btb-bmode button{padding:2px 10px;border:0;border-radius:999px;background:none;color:var(--rm-muted);font:800 .64rem var(--mono);letter-spacing:.06em;text-transform:uppercase;cursor:pointer}
$B .btb-bmode button:hover{color:var(--rm-text)}
$B .btb-bmode button.on{background:var(--mk,#b396ff);color:#061016}
$B .btb-asearch{width:100%;padding:8px 10px;border:1px solid var(--rm-line);border-radius:8px;background:#0c151c;color:var(--rm-text);font-size:.8rem;outline:none}
$B .btb-asearch:focus{border-color:color-mix(in srgb,var(--mk,var(--rm-cyan)) 60%,transparent)}
$B .btb-aact{display:flex;align-items:center;gap:6px;margin-top:8px}
$B .btb-aact button{padding:4px 9px;border:1px solid var(--rm-line);border-radius:7px;background:none;color:var(--rm-muted);font-size:.68rem;font-weight:800;cursor:pointer}
$B .btb-aact button:hover{color:var(--rm-text);border-color:color-mix(in srgb,var(--mk,var(--rm-cyan)) 50%,transparent)}
$B .btb-aact span{margin-left:auto;color:var(--rm-dim);font-size:.68rem;font-weight:700}
$B .btb-alist{max-height:270px;overflow:auto;margin-top:8px;scrollbar-width:thin}
$B .btb-arow{display:flex;align-items:center;gap:9px;padding:6px 6px;border-radius:7px;color:var(--rm-muted);font-size:.78rem;cursor:pointer}
$B .btb-arow[hidden]{display:none}
$B .btb-arow:hover{background:rgba(255,255,255,.05)}
$B .btb-arow input{flex:none;width:15px;height:15px;margin:0;accent-color:var(--mk,var(--rm-cyan))}
$B .btb-arow b{color:var(--rm-text);font:800 .76rem var(--mono)}
$B .btb-arow span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
$B .btb-arow small{margin-left:auto;padding-left:8px;color:var(--rm-dim);font:700 .68rem var(--mono)}
$B .btb-arow .btb-fl{margin-left:4px;font-style:normal;color:var(--c);font-size:.74rem}

/* market pills and evidence */
$B .btb-filters{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:16px 22px 4px}
$B .btb-mkt{
  --c:var(--rm-cyan);display:inline-flex;align-items:center;gap:8px;padding:7px 13px 7px 10px;
  border:1px solid var(--rm-line);border-radius:999px;background:rgba(255,255,255,.02);color:var(--rm-muted);
  font-size:.72rem;font-weight:800;letter-spacing:.03em;text-transform:uppercase;cursor:pointer;
  transition:border-color .15s,background .15s,color .15s;
}
$B .btb-mkt i{flex:none;width:9px;height:9px;border-radius:50%;background:var(--c);box-shadow:0 0 0 3px color-mix(in srgb,var(--c) 20%,transparent)}
$B .btb-mkt.all i{background:var(--allg);box-shadow:none}
$B .btb-mkt .fc{font-family:var(--mono);color:var(--rm-dim);font-weight:700}
$B .btb-mkt:hover{border-color:color-mix(in srgb,var(--c) 60%,var(--rm-line));color:var(--rm-text)}
$B .btb-mkt.on{border-color:var(--c);background:color-mix(in srgb,var(--c) 17%,transparent);color:#fff}
$B .btb-mkt.on .fc{color:color-mix(in srgb,var(--c) 35%,#fff)}
/* Average return (ledger): fixed slots, so every cell and the row's labels line up */
$B .btb-led{display:flex;flex-direction:column;align-items:flex-end}
$B .btb-led>span{display:block;height:19px;line-height:19px;white-space:nowrap;font-variant-numeric:tabular-nums}
$B .btb-led>span:first-child{height:24px;line-height:22px;margin-bottom:2px;border-bottom:1px dashed rgba(148,170,200,.13)}
$B .btb-led .btb-led-avg{font-size:.86rem}
$B .btb-led-med{color:#b4c1ce;font:700 .74rem var(--mono)}
$B .btb-led-med.pos{color:var(--btb-med-pos)}$B .btb-led-med.neg{color:var(--btb-med-neg)}
$B .btb-led-py{color:#9cc0ff;font:800 .74rem var(--mono)}
$B .btb-led-py.neg{color:#ffb0b8}
$B .btb-led-py.na{color:var(--rm-dim);font:700 .66rem var(--btb-sans);font-style:italic}
$B .btb-table td.btb-lg,$B .btb-table th.btb-lg{width:1px;padding-left:6px;padding-right:0}
$B .btb-led-l{align-items:flex-start}
$B .btb-led-l>span{color:var(--rm-dim);font:800 .62rem var(--mono);letter-spacing:.02em;text-transform:uppercase}
$B .btb-led-l>span:nth-child(3){color:#7f9bd6}

/* Evidence and Confidence: segmented controls; All reads neutral, a set level fills with the gate's color */
$B .btb-gates{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-left:auto}
$B .btb-seg{
  --c:var(--rm-green);display:inline-flex;align-items:center;gap:2px;padding:3px;border:1px solid rgba(148,170,200,.15);border-radius:12px;
  background:radial-gradient(120px 50px at 0% 0%,color-mix(in srgb,var(--c) 11%,transparent),transparent 75%),linear-gradient(180deg,#101b26,#0b131c);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.04);transition:border-color .16s,box-shadow .16s;
}
$B .btb-seg.is-set{border-color:color-mix(in srgb,var(--c) 55%,transparent);box-shadow:0 0 0 1px color-mix(in srgb,var(--c) 14%,transparent),0 10px 24px -18px var(--c)}
$B .btb-seg-l{display:inline-flex;align-items:center;gap:7px;padding:0 7px 0 2px;color:color-mix(in srgb,var(--c) 80%,#fff);font:800 .64rem var(--mono);letter-spacing:.09em;text-transform:uppercase;white-space:nowrap;cursor:help}
$B .btb-seg-ic{display:grid;place-items:center;width:24px;height:24px;border-radius:8px;color:var(--c);
  background:linear-gradient(160deg,color-mix(in srgb,var(--c) 26%,transparent),color-mix(in srgb,var(--c) 8%,transparent));box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--c) 30%,transparent)}
$B .btb-seg-ic svg{width:14px;height:14px}
$B .btb-seg button{min-width:0;padding:6px 9px;border:0;border-radius:9px;background:none;color:var(--rm-muted);font:800 .76rem var(--mono);white-space:nowrap;cursor:pointer;transition:background .14s,color .14s}
$B .btb-seg button:hover{color:#fff;background:rgba(255,255,255,.06)}
$B .btb-seg button.on{color:#061016;background:linear-gradient(160deg,color-mix(in srgb,var(--c) 82%,#fff),var(--c));box-shadow:0 4px 14px -4px color-mix(in srgb,var(--c) 60%,transparent)}
$B .btb-seg button.on.all{color:#fff;background:rgba(255,255,255,.1);box-shadow:inset 0 0 0 1px rgba(255,255,255,.08)}
$B .btb-seg button:focus-visible{outline:2px solid var(--c);outline-offset:1px}

/* tinted KPI panels */
$B .btb-kpis{display:grid;grid-template-columns:minmax(190px,.8fr) minmax(0,2.7fr) minmax(220px,1fr);gap:14px;padding:18px 22px 6px}
$B .btb-panel{position:relative;overflow:hidden;min-width:0;padding:14px 16px;border:1px solid var(--rm-line);border-radius:12px;background:rgba(255,255,255,.016)}
$B .btb-panel::before{content:"";position:absolute;top:0;left:0;right:0;height:3px;background:linear-gradient(90deg,var(--pc),transparent 85%)}
$B .btb-panel h3{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:4px 10px;margin:0 0 10px;color:var(--pc);font:800 .66rem var(--mono);letter-spacing:.12em;text-transform:uppercase}
$B .btb-panel h3 em{font:600 .7rem var(--btb-sans);font-style:normal;letter-spacing:0;text-transform:none;color:var(--rm-dim)}
$B .btb-p-sample{
  --pc:var(--rm-cyan);border-color:rgba(38,208,232,.3);
  background:radial-gradient(130% 100% at 0% 0%,rgba(38,208,232,.2),transparent 58%),linear-gradient(165deg,rgba(38,208,232,.07),rgba(255,255,255,.012));
}
$B .btb-p-hz{
  --pc:var(--rm-green);display:flex;flex-direction:column;border-color:rgba(46,230,166,.26);
  background:radial-gradient(90% 130% at 50% -25%,rgba(46,230,166,.15),transparent 62%),linear-gradient(165deg,rgba(46,230,166,.05),rgba(255,255,255,.012));
}
$B .btb-p-rob{
  --pc:var(--rm-yellow);border-color:rgba(245,195,75,.26);
  background:radial-gradient(130% 100% at 100% 0%,rgba(255,100,114,.16),transparent 58%),linear-gradient(165deg,rgba(245,195,75,.07),rgba(255,255,255,.012));
}
$B .btb-sstat{padding:9px 0}
$B .btb-sstat+.btb-sstat{border-top:1px solid var(--rm-line-soft)}
$B .btb-sstat strong{display:block;font:800 1.4rem var(--mono);line-height:1.05;font-variant-numeric:tabular-nums;color:var(--rm-text)}
$B .btb-sstat strong small{font-size:.9rem;color:var(--rm-dim)}
$B .btb-sstat strong.pos{color:var(--rm-green)}$B .btb-sstat strong.neg{color:var(--rm-red)}
$B .btb-sstat span{display:block;margin-top:5px;color:var(--rm-muted);font-size:.7rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase}
$B .btb-sstat em{display:block;margin-top:2px;color:var(--rm-dim);font-size:.7rem;font-style:normal;font-weight:600}
$B .btb-p-rob h3{margin-bottom:4px}
$B .btb-p-rob .btb-sstat{padding:6px 0}
$B .btb-p-rob .btb-sstat strong{font-size:1.2rem}
$B .btb-p-rob .btb-sstat span{margin-top:3px}
$B .btb-p-rob .btb-sstat em{margin-top:1px}
$B .btb-p-rob .btb-ratio{margin-top:5px}
$B .btb-ratio{display:block;height:5px;margin-top:7px;border-radius:999px;background:rgba(255,255,255,.07);overflow:hidden}
$B .btb-ratio i{display:block;height:100%;width:var(--w);border-radius:999px;background:var(--wc,var(--rm-cyan))}
$B .btb-tile-wrap{flex:1;display:flex;align-items:center;overflow-x:auto}
$B .btb-tiles{flex:1;display:grid;grid-template-columns:repeat(5,minmax(118px,1fr));gap:9px}
$B .btb-tile{
  min-width:0;padding:12px 13px 11px;border:1px solid color-mix(in srgb,var(--wc) 34%,transparent);border-radius:11px;
  background:linear-gradient(180deg,color-mix(in srgb,var(--wc) 19%,transparent),color-mix(in srgb,var(--wc) 4%,transparent));
}
$B .btb-tile .btb-hz{display:flex;justify-content:space-between;align-items:baseline;color:var(--rm-text);font:800 .84rem var(--mono)}
$B .btb-tile .btb-hz small{color:var(--rm-dim);font:700 .64rem var(--btb-sans);letter-spacing:.06em;text-transform:uppercase}
$B .btb-tile .btb-avg{display:block;margin-top:10px;font:800 1.34rem var(--mono);letter-spacing:-.01em;white-space:nowrap}
$B .btb-tile .btb-avg.na{color:var(--rm-dim)}
$B .btb-tile .btb-md{font-size:.9rem}
$B .btb-tile .btb-wrow{display:flex;justify-content:space-between;align-items:baseline;margin-top:11px;font:800 .95rem var(--mono)}
$B .btb-tile .btb-wrow .na{color:var(--rm-dim)}
$B .btb-tile .btb-wrow small{color:var(--rm-dim);font:700 .64rem var(--btb-sans);letter-spacing:.06em;text-transform:uppercase}
$B .btb-tile .btb-ratio{margin-top:5px}
$B .btb-tile .btb-cl{display:block;margin-top:7px;color:var(--rm-dim);font-size:.66rem;font-weight:700}

/* table: each column group wears its accent; horizons are pills that fill in when they sort the table */
$B .btb-twrap{margin:14px 22px 6px;border:1px solid rgba(148,170,200,.16);border-radius:var(--radius-sm);overflow:auto;background:var(--rm-surface)}
$B table.btb-table{width:100%;min-width:1500px;border-collapse:separate;border-spacing:0;font-size:.8rem}
$B .btb-table th,$B .btb-table td{padding:10px 5px;border-bottom:1px solid var(--rm-line-soft);text-align:left;vertical-align:middle;background:var(--rm-surface)}
$B .btb-table thead th{background:#0d141d;border-bottom-color:rgba(148,170,200,.14);color:var(--rm-dim);font-size:.64rem;font-weight:900;letter-spacing:.05em;text-transform:uppercase;white-space:nowrap}
$B .btb-table thead th.grp{padding:9px 10px 7px;text-align:center;font-size:.7rem;letter-spacing:.08em;border-bottom:1px solid color-mix(in srgb,var(--gc) 32%,transparent)}
$B .btb-table thead th.grp small{margin-left:6px;color:color-mix(in srgb,var(--gc) 35%,var(--rm-dim));font-weight:700;letter-spacing:0;text-transform:none}
$B .btb-table .gl{border-left:1px solid rgba(148,170,200,.16)}
$B .btb-table tbody tr:last-child td{border-bottom:0}
$B .btb-table [data-sort]{cursor:pointer;user-select:none}
$B .btb-table [data-sort]:hover{color:var(--rm-text)}
$B .btb-table th[data-sort]::after{content:"\2195";margin-left:5px;opacity:.35;color:var(--gc,var(--rm-muted))}
$B .btb-table th.is-desc::after{content:"\2193"!important;color:var(--gc,var(--rm-cyan))!important;opacity:1!important}
$B .btb-table th.is-asc::after{content:"\2191"!important;color:var(--gc,var(--rm-cyan))!important;opacity:1!important}
$B .btb-table .st{position:sticky;left:0;z-index:2;box-shadow:1px 0 0 var(--rm-line)}
$B .btb-table thead .st{z-index:3}
$B .btb-table tbody tr{cursor:pointer}
$B .btb-table .g-id{--gc:#5ed6e8}
$B .btb-table .g-win{--gc:#2ee6a6}
$B .btb-table .g-conf{--gc:#f5c34b}
$B .btb-table .g-ret{--gc:#7aa2ff}
$B .btb-table .g-mae{--gc:#ff6472}
$B .btb-table .g-edge{--gc:#ff9d5c}
$B .btb-table .g-last{--gc:#b396ff}
$B .btb-table thead th:is(.g-id,.g-win,.g-conf,.g-ret,.g-mae,.g-edge,.g-last){
  color:color-mix(in srgb,var(--gc) 62%,#fff);
  background:linear-gradient(180deg,color-mix(in srgb,var(--gc) 16%,#0d141d),color-mix(in srgb,var(--gc) 5%,#0d141d));
}
$B .btb-table thead tr:first-child th:is(.g-id,.g-win,.g-conf,.g-ret,.g-mae,.g-edge,.g-last){box-shadow:inset 0 2px 0 var(--gc)}
$B .btb-table thead th.st.g-id{box-shadow:inset 0 2px 0 var(--gc),1px 0 0 var(--rm-line)}
$B .btb-table .btb-gd{display:inline-block;width:8px;height:8px;margin-right:8px;border-radius:50%;background:var(--gc);box-shadow:0 0 0 3px color-mix(in srgb,var(--gc) 22%,transparent);vertical-align:1px}
$B .btb-table .btb-hp{display:inline-block;min-width:36px;padding:3px 8px;border:1px solid color-mix(in srgb,var(--gc) 38%,transparent);border-radius:999px;background:color-mix(in srgb,var(--gc) 12%,transparent);color:color-mix(in srgb,var(--gc) 55%,#fff);font:800 .7rem var(--mono);text-align:center;letter-spacing:.02em}
$B .btb-table th.is-asc .btb-hp,$B .btb-table th.is-desc .btb-hp{border-color:var(--gc);background:var(--gc);color:#061016}
$B .btb-table :is(th,td).gl:is(.g-win,.g-conf,.g-ret,.g-mae){border-left:1px solid color-mix(in srgb,var(--gc) 40%,transparent)}
$B .btb-table tbody td:is(.g-id,.g-win,.g-conf,.g-ret,.g-mae,.g-edge,.g-last){background:color-mix(in srgb,var(--gc) 4%,var(--rm-surface))}
$B .btb-table tbody tr:hover td{background:color-mix(in srgb,var(--gc,var(--rm-cyan)) 8%,#0e151e)}
$B .btb-rank{width:44px;color:var(--rm-dim);font:800 .82rem var(--mono)}
$B .btb-top .btb-rank{color:var(--rm-cyan)}
$B .btb-asset{min-width:150px}
$B .btb-aw{display:flex;align-items:center;gap:9px}
$B .btb-dot{flex:none;width:9px;height:9px;border-radius:50%;background:var(--c);box-shadow:0 0 0 3px color-mix(in srgb,var(--c) 20%,transparent)}
$B .btb-asset b{display:block;color:var(--rm-text);font-size:.85rem;line-height:1.25;white-space:nowrap}
/* the matrix badges under the asset (MATRIX_BADGES_CSS); the cell's b rule must not reach the trophy's rank */
$B .btb-bdgs{display:flex;align-items:center;gap:4px;margin-top:4px}
$B .btb-asset .btb-bdgs .bdg b{display:inline;font:800 .66rem/1 var(--mono);color:var(--c)}
$B .btb-table .r{text-align:right}
$B .btb-fresh{display:inline-block;margin-left:7px;padding:2px 7px;border:1px solid rgba(38,208,232,.3);border-radius:999px;background:rgba(38,208,232,.14);color:var(--rm-cyan);font:800 .62rem var(--mono);text-transform:uppercase;vertical-align:middle}
$B .btb-open{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;padding:0;border:1px solid var(--rm-line);border-radius:8px;background:rgba(38,208,232,.06);color:var(--rm-cyan);cursor:pointer}
$B .btb-open svg{width:16px;height:16px}
$B .btb-open:hover{border-color:rgba(38,208,232,.5);background:rgba(38,208,232,.14)}
$B .btb-table td.btb-empty{padding:30px;text-align:center;color:var(--rm-muted);cursor:default}
$B .btb-foot{padding:6px 22px 20px;color:var(--rm-dim);font-size:.72rem;line-height:1.5}

/* responsive */
@media(max-width:1520px){
  $B .btb-head{grid-template-columns:1fr}
  $B .btb-head p{max-width:900px}
  $B .btb-flow-wrap{align-items:stretch}
  $B .btb-flow .btb-step{flex:1;width:auto}
  $B .btb-hints{justify-content:flex-start}
}
@media(max-width:1180px){
  $B .btb-kpis{grid-template-columns:1fr 1fr}
  $B .btb-kpis .btb-p-hz{grid-column:1/-1;order:-1}
}
@media(max-width:760px){
  $B .btb-head{padding:20px 14px 16px;gap:16px}
  $B .btb-head h2{font-size:1.2rem}
  $B .btb-head p{font-size:.82rem}
  $B .btb-uni{gap:6px;margin-top:13px}
  $B .btb-uchip{padding:5px 9px 5px 6px;font-size:.68rem}
  $B .btb-flow{flex-direction:column}
  $B .btb-step{width:auto;padding:9px 12px;align-items:center}
  $B .btb-step .btb-si{width:28px;height:28px}
  $B .btb-step span{display:none}
  $B .btb-step b{margin-top:2px}
  $B .btb-link{width:2px;height:12px;margin:-1px 0 -1px 25px;background:linear-gradient(180deg,var(--a),var(--b))}
  $B .btb-link::after{display:none}
  $B .btb-hints{display:none}
  $B .btb-setup{margin:14px 14px 0}
  $B .btb-plus{display:none}
  $B .btb-stile.base,$B .btb-stile.zt{flex:1 1 100%}
  $B .btb-stile.zt{flex-wrap:wrap}
  $B .btb-stile.zt .btb-tx{flex:1 1 calc(100% - 48px)}
  $B .btb-stile.zt .btb-ztog{flex:1 1 40%;justify-content:center}
  $B .btb-ctl.grow{flex:1 1 calc(50% - 4px)}
  $B .btb-stile{gap:8px;padding-left:7px}
  $B .btb-stile .btb-ic{width:26px;height:26px}
  $B button.btb-stile{padding-right:24px}
  $B button.btb-stile::after{right:10px}
  $B .btb-reset{flex:1 1 100%;justify-content:center;padding:9px}
  $B .btb-achips{margin-left:0}
  $B .btb-rk-grid.hz{grid-template-columns:repeat(3,minmax(0,1fr))}
  /* bottom sheets, above the dashboard's fixed bottom navigation (84px reserved on the body) */
  $B .btb-pop,$B .btb-pop.period,$B .btb-pop.assets,$B .btb-pop.rk{position:fixed;top:auto;left:10px;right:10px;bottom:calc(84px + env(safe-area-inset-bottom));width:auto;min-width:0;max-height:min(72vh,calc(100vh - 180px));overflow:auto;z-index:130}
  $B .btb-filters{padding-left:14px;padding-right:14px}
  $B .btb-gates{margin-left:0;width:100%}
  $B .btb-seg{flex:1 1 100%}
  $B .btb-seg button{flex:1;min-width:0;padding:7px 4px}
  $B .btb-kpis{grid-template-columns:1fr;padding-left:14px;padding-right:14px}
  $B .btb-twrap{margin-left:14px;margin-right:14px}
  $B .btb-asset{min-width:150px}
  $B .btb-foot{padding-left:14px;padding-right:14px}
}

/* per-year return (the report's Avg / Year): a blue pill under average and median in each horizon tile */
$B .btb-py{display:inline-flex;align-items:baseline;gap:3px;margin-top:6px;padding:2px 8px;border-radius:999px;font:800 .82rem var(--mono);font-variant-numeric:tabular-nums;white-space:nowrap;
  color:#9cc0ff;background:rgba(122,162,255,.12);border:1px solid rgba(122,162,255,.28)}
$B .btb-py small{color:#7f9bd6;font:700 .64rem var(--btb-sans)}
$B .btb-py.neg{color:#ffb0b8;background:rgba(255,100,114,.12);border-color:rgba(255,100,114,.3)}
$B .btb-py.na{color:var(--rm-dim);background:none;border-color:var(--rm-line)}
$B .btb-tile .btb-py{display:flex;width:max-content}
/* losing operations: entry points */
$B .btb-lose-btn{display:inline-flex;align-items:center;gap:4px;margin-top:7px;padding:3px 9px;border:1px solid rgba(255,100,114,.4);border-radius:999px;
  background:rgba(255,100,114,.1);color:#ffb0b8;font:800 .68rem var(--btb-sans);cursor:pointer}
$B .btb-lose-btn:hover{background:rgba(255,100,114,.22);color:#fff;border-color:var(--rm-red)}
$B .btb-lose-none{display:block;margin-top:7px;color:var(--rm-dim);font-size:.64rem;font-weight:700}
$B .btb-lose-link{display:inline-block;margin-top:3px;padding:0 5px;border:1px solid rgba(255,100,114,.35);border-radius:999px;background:rgba(255,100,114,.08);
  color:#ff9aa4;font:800 .62rem var(--mono);letter-spacing:-.02em;cursor:pointer;white-space:nowrap}
$B .btb-lose-link:hover{background:rgba(255,100,114,.22);color:#fff}
/* Average return: Total / Per yr decides what the horizon pills sort by */
$B .btb-rmode{display:inline-flex;margin-left:10px;padding:2px;border:1px solid color-mix(in srgb,var(--gc) 35%,transparent);border-radius:999px;vertical-align:middle}
$B .btb-rmode button{padding:2px 8px;border:0;border-radius:999px;background:none;color:color-mix(in srgb,var(--gc) 55%,#fff);font:800 .62rem var(--btb-sans);letter-spacing:.04em;text-transform:uppercase;cursor:pointer}
$B .btb-rmode button.on{background:var(--gc);color:#061016}

/* the losing-operations dialog */
$B dialog.btb-lose{position:fixed;inset:0;margin:auto;width:min(1240px,95vw);height:fit-content;max-height:90vh;padding:0;border:1px solid rgba(255,100,114,.35);border-radius:16px;color:var(--rm-text);overflow:auto;
  background:radial-gradient(700px 260px at 0% 0%,rgba(255,100,114,.12),transparent 70%),radial-gradient(600px 240px at 100% 0%,rgba(245,195,75,.08),transparent 70%),linear-gradient(165deg,#0c1118,#090d13);
  box-shadow:0 30px 80px rgba(0,0,0,.65)}
$B dialog.btb-lose::backdrop{background:rgba(2,4,7,.72);backdrop-filter:blur(3px)}
$B .btb-lhead{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;padding:20px 22px 8px}
$B .btb-lhead .btb-eyebrow{color:#ff8a95}
$B .btb-lhead .btb-eyebrow::before{background:linear-gradient(90deg,#ff6472,#f5c34b)}
$B .btb-lhead h3{margin:8px 0 4px;font-size:1.2rem;font-weight:800;letter-spacing:-.01em}
$B .btb-lhead p{margin:0;color:var(--rm-muted);font-size:.8rem;line-height:1.5}
$B .btb-lclose{flex:none;width:34px;height:34px;border:1px solid var(--rm-line);border-radius:10px;background:rgba(255,255,255,.03);color:var(--rm-muted);font-size:1.3rem;line-height:1;cursor:pointer}
$B .btb-lclose:hover{color:#fff;border-color:rgba(255,100,114,.5)}
$B .btb-lscope{display:flex;align-items:center;gap:10px;padding:4px 22px 0;color:var(--rm-dim);font-size:.72rem;font-weight:700}
$B .btb-ltabs{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;padding:14px 22px 4px}
$B .btb-ltab{position:relative;overflow:hidden;display:flex;flex-direction:column;align-items:flex-start;gap:3px;padding:9px 12px 12px;border:1px solid var(--rm-line);border-radius:10px;
  background:rgba(255,255,255,.02);color:var(--rm-muted);cursor:pointer;text-align:left}
$B .btb-ltab b{color:var(--rm-text);font:800 .9rem var(--mono)}
$B .btb-ltab span{font:700 .68rem var(--mono)}
$B .btb-ltab i{position:absolute;left:0;bottom:0;height:3px;width:var(--w);background:linear-gradient(90deg,#ff6472,#ff9d5c)}
$B .btb-ltab:hover{border-color:rgba(255,100,114,.45)}
$B .btb-ltab.on{border-color:#ff6472;background:linear-gradient(160deg,rgba(255,100,114,.2),rgba(255,100,114,.05));color:#ffc2c8}
$B .btb-lstats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;padding:12px 22px 4px}
$B .btb-lstat{padding:11px 13px;border:1px solid var(--rm-line);border-radius:11px;background:rgba(255,255,255,.02)}
$B .btb-lstat strong{display:block;font:800 1.2rem var(--mono);color:var(--rm-text)}
$B .btb-lstat strong small{font-size:.8rem;color:var(--rm-dim)}
$B .btb-lstat strong.neg{color:var(--rm-red)}$B .btb-lstat strong.pos{color:var(--rm-green)}
$B .btb-lstat span{display:block;margin-top:4px;color:var(--rm-muted);font-size:.68rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase}
$B .btb-lstat em{display:block;margin-top:2px;color:var(--rm-dim);font-size:.7rem;font-style:normal;font-weight:600}
$B .btb-lchart{margin:12px 22px 0;padding:10px 12px;border:1px solid var(--rm-line);border-radius:11px;background:rgba(255,255,255,.015)}
$B .btb-lchart-h{display:flex;justify-content:space-between;gap:10px;margin-bottom:8px;font-size:.7rem}
$B .btb-lchart-h b{color:var(--rm-muted);font:800 .66rem var(--mono);letter-spacing:.1em;text-transform:uppercase}
$B .btb-lchart-h span{color:var(--rm-dim);font-weight:700}
$B .btb-lbars{display:flex;align-items:flex-end;justify-content:center;gap:3px;height:74px}
$B .btb-lbars>span{flex:1;min-width:5px;max-width:34px;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:stretch}
$B .btb-lbars i{position:relative;display:flex;flex-direction:column;justify-content:flex-end;border-radius:3px 3px 1px 1px;background:rgba(148,170,200,.18);overflow:hidden}
$B .btb-lbars i b{display:block;width:100%;background:linear-gradient(180deg,#ff8a95,#ff6472)}
$B .btb-lbars em{height:14px;margin-top:3px;color:var(--rm-dim);font:700 .62rem var(--mono);font-style:normal;text-align:center;white-space:nowrap}
$B .btb-lsort{display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:14px 22px 0;color:var(--rm-dim);font-size:.7rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase}
$B .btb-lsort button{padding:4px 10px;border:1px solid var(--rm-line);border-radius:999px;background:none;color:var(--rm-muted);font-size:.7rem;font-weight:800;letter-spacing:0;text-transform:none;cursor:pointer}
$B .btb-lsort button.on{border-color:#ff6472;background:rgba(255,100,114,.16);color:#fff}
$B .btb-ltwrap{margin:10px 22px 4px;border:1px solid var(--rm-line-soft);border-radius:var(--radius-sm);overflow:auto}
$B table.btb-ltable{width:100%;min-width:1040px;border-collapse:separate;border-spacing:0;font-size:.8rem}
$B .btb-ltable th,$B .btb-ltable td{padding:9px 10px;border-bottom:1px solid var(--rm-line-soft);text-align:left;vertical-align:middle}
$B .btb-ltable thead th{position:sticky;top:0;z-index:1;background:#121a24;color:#ffb0b8;font-size:.64rem;font-weight:900;letter-spacing:.05em;text-transform:uppercase;white-space:nowrap}
$B .btb-ltable .r{text-align:right}
$B .btb-ltable tbody tr{cursor:pointer}
$B .btb-ltable tbody tr:hover td{background:rgba(255,100,114,.05)}
$B .btb-ltable .btb-aw b{display:block;color:var(--rm-text);font-size:.84rem;white-space:nowrap}
$B .btb-lchip{display:inline-block;padding:2px 8px;border:1px solid color-mix(in srgb,var(--c) 45%,transparent);border-radius:999px;background:color-mix(in srgb,var(--c) 14%,transparent);
  color:color-mix(in srgb,var(--c) 60%,#fff);font:800 .68rem var(--mono);white-space:nowrap}
$B .btb-lrisk{display:flex;gap:5px;margin-top:5px}
$B .btb-lrisk i{padding:1px 6px;border-radius:6px;background:color-mix(in srgb,var(--c) 16%,transparent);color:color-mix(in srgb,var(--c) 65%,#fff);font:700 .64rem var(--mono);font-style:normal;white-space:nowrap}
$B .btb-lrisk.out i{opacity:.45;text-decoration:line-through}
$B .btb-lpath{max-width:230px}
$B .btb-lpath span{display:inline-block;margin:2px 4px 2px 0;padding:1px 6px;border-radius:6px;background:rgba(255,255,255,.04);font:700 .66rem var(--mono);white-space:nowrap}
$B .btb-lempty{margin:16px 22px;padding:26px;border:1px dashed var(--rm-line);border-radius:12px;color:var(--rm-muted);text-align:center}
@media(max-width:760px){
  $B dialog.btb-lose{width:100vw;max-width:100vw;max-height:92vh;margin:auto 0 0;inset:auto 0 0 0;border-radius:16px 16px 0 0}
  $B .btb-lhead,$B .btb-ltabs,$B .btb-lstats,$B .btb-lsort,$B .btb-lscope{padding-left:14px;padding-right:14px}
  $B .btb-ltabs{grid-template-columns:repeat(5,minmax(58px,1fr));overflow-x:auto}
  $B .btb-lstats{grid-template-columns:1fr 1fr}
  $B .btb-lchart,$B .btb-ltwrap{margin-left:14px;margin-right:14px}
}
""".replace("$B", ".research-v2.profile-field-v3 .backtest-board")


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

  var HOR=[1,2,3,5,10];
  /* RISK_CUTS = RISK_FILTER_CUTS in the generator; colors: the RISK_PALETTE band of each level */
  var RISK_CUTS=[0.9,0.8,0.7,0.6,0.5,0.4,0.3,0.2,0.1];
  var PAL=['#00e676','#1fd17a','#3ec98a','#6dca9f','#97d2b8','#6fa8ff','#f2d24b','#f7a531','#fb7a2c','#f24a4a'];
  var RISK_COL={};RISK_CUTS.forEach(function(c){RISK_COL[String(c)]=PAL[Math.round(c*10)-1];});
  var PAL_GRAD='linear-gradient(90deg,'+PAL.map(function(c,i){return c+' '+(i*10)+'% '+((i+1)*10)+'%';}).join(',')+')';
  var NOW=Date.now(),MS_DAY=86400000,YMS=365.25*MS_DAY;
  /* Market colors: the dataviz dark categorical slots, validated on the board's surfaces. The color follows the
     market, never its rank or the active filter; a market without a color reads gray with its own name. */
  var MARKETS={
    EUA:{name:'U.S.',c:'#338ced'},Brasil:{name:'Brazil',c:'#e76624'},Cripto:{name:'Crypto',c:'#00a888'},
    ETF:{name:'ETFs',c:'#d28e05'},Commodities:{name:'Commodities',c:'#e24d8b'},Indices:{name:'Indices',c:'#0aac23'},
    Moeda:{name:'Currency',c:'#9887ef'}
  };
  var mk=function(g){return MARKETS[g]||{name:g,c:'#94a2b8'};};
  /* The matrix's toggle colors */
  var GROUPS=[
    {k:'fav',label:'Favorites',short:'&#9733; Fav',c:'#f1bc4b',tip:'Assets flagged favorite: good companies you monitor closely'},
    {k:'hold',label:'Hold',short:'Hold',c:'#48c8dc',tip:'Assets flagged hold: profitable, perennial companies to buy and keep for the long term'}
  ];
  /* The matrix badges (MATRIX_BADGES, computed in Python); MATRIX_BADGES_SCRIPT draws their cards in this tab too */
  var BD=window.MATRIX_BADGES||{},BROWS=BD.rows||{},BNAMES=BD.names||{},BRULES=BD.rules||{},BICONS=BD.icons||{};
  var BKINDS=(BD.order||[]).filter(function(k){return BNAMES[k];});
  var ACC={base:'#26d0e8',zone:'#fc8786',risk:'#ff9d5c',period:'#6ea2ff',hist:'#f1bc4b',assets:'#b396ff'};
  /* Evidence and Confidence wear the colors of the table columns they gate: Win rate (green) and Confidence (gold) */
  var GATE={ev:'#2ee6a6',cf:'#f5c34b'};
  var EV_OPTS=[[0,'All','Every asset'],[3,'3+','3 or more completed 1Y operations'],[5,'5+','5 or more completed 1Y operations'],[10,'10+','10 or more completed 1Y operations']];
  var CF_OPTS=[[0,'All','Any confidence'],[40,'&ge;40%','Confidence of 40% or more'],[50,'&ge;50%','Confidence of 50% or more'],[60,'&ge;60%','Confidence of 60% or more']];
  var HB={good:'#2ee6a6',mid:'#f5c34b',bad:'#ff6472',open:'#6ea2ff'};
  var HIST_CUTS=[5,10,15,20,25];
  var SVG='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">';
  var IC={
    base:SVG+'<path d="M2 12h4l3-7 4 14 3-7h6"/></svg>',
    zone:SVG+'<path d="M3 6l6 6 4-4 8 8"/><path d="M15 16h6v-6"/></svg>',
    risk:SVG+'<path d="M4 17a8 8 0 0 1 16 0"/><path d="M12 17l4-5"/></svg>',
    period:SVG+'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/></svg>',
    assets:SVG+'<path d="M9 6h12M9 12h12M9 18h12"/><circle cx="4.5" cy="6" r="1.4"/><circle cx="4.5" cy="12" r="1.4"/><circle cx="4.5" cy="18" r="1.4"/></svg>',
    hist:SVG+'<path d="M6 2h12M6 22h12"/><path d="M7 2v4a5 5 0 0 0 10 0V2"/><path d="M7 22v-4a5 5 0 0 1 10 0v4"/></svg>',
    reset:SVG+'<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>',
    funnel:SVG+'<path d="M3 4h18l-7 8.5V19l-4 2v-8.5z"/></svg>',
    bars:SVG+'<path d="M3 21h18"/><path d="M6 17v-5M11 17V6M16 17v-8M21 17V9"/></svg>',
    dot:SVG+'<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3" fill="currentColor"/></svg>',
    ev:SVG+'<path d="M12 3 2 8l10 5 10-5z"/><path d="m2 13 10 5 10-5"/></svg>',
    cf:SVG+'<path d="M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z"/><path d="m9 12 2 2 4-4"/></svg>'
  };
  var ICON='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19V5"/><path d="M4 19h16"/><path d="m7 15 4-4 3 2 5-6"/><path d="M16 7h3v3"/></svg>';

  var esc=function(v){return String(v==null?'':v).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];});};
  var num=function(v){return (v==null||isNaN(v))?null:Number(v);};
  var nKeys=function(o){return Object.keys(o).length;};
  /* Python's round(x, 1), as the generator and the backtest report round: toFixed rounds the exact binary value,
     except that an exact tie (4x an odd integer: .25 or .75) goes to the even digit. */
  function pyRound1(x){
    if(x==null||!isFinite(x))return null;
    if(Number.isInteger(4*x)&&Math.abs(4*x)%2===1){var n=Math.floor(x*10);return (n%2===0?n:n+1)/10;}
    return Number(x.toFixed(1));
  }
  var mean=function(v){return v.reduce(function(s,x){return s+x;},0)/v.length;};
  function median(arr){
    if(!arr.length)return null;
    var s=arr.slice().sort(function(a,b){return a-b;}),m=Math.floor(s.length/2);
    return s.length%2?s[m]:(s[m-1]+s[m])/2;
  }
  /* 95% Wilson lower bound of the win rate: a 100% hit on 2 trades has a floor of ~34%, on 10 trades ~72%. */
  function wilson(w,n){
    if(!n)return null;
    var z=1.96,p=w/n,den=1+z*z/n;
    return 100*(p+z*z/(2*n)-z*Math.sqrt(p*(1-p)/n+z*z/(4*n*n)))/den;
  }
  var fmtPct=function(v){if(v==null)return '&mdash;';var r=pyRound1(v);return (r>0?'+':'')+r.toFixed(1)+'%';};
  var tone=function(v){if(v==null)return 'na';var r=pyRound1(v);return r>0?'pos':(r<0?'neg':'');};
  /* Win rates read as in the backtest report (round to one decimal like the generator, then to an integer). */
  var winR=function(w){return w==null?null:pyRound1(w);};
  var wcls=function(w){w=winR(w);return w==null?'na':(w>=60?'pos':(w>=45?'warn':'neg'));};
  var wcol=function(w){w=winR(w);return w==null?'var(--rm-dim)':(w>=60?'var(--rm-green)':(w>=45?'var(--rm-yellow)':'var(--rm-red)'));};
  var fmtWin=function(w){return w==null?'&mdash;':winR(w).toFixed(0)+'%';};
  var fmtRate=function(v){return v==null?'&mdash;':(v>=100?v.toFixed(0):v.toFixed(1));};

  /* ================= data: every asset of the drawdown payload, with its RSI backtest entries ================= */
  var THIS_YEAR=new Date(NOW).getUTCFullYear();
  var ASSETS=Object.keys(DATA).map(function(key){
    var a=DATA[key]||{},bt=a.bt||{};
    var start=Date.parse(String(a.start)+'T00:00:00Z'),end=Date.parse(String(a.as_of||a.start)+'T00:00:00Z');
    var rows=(bt.entries||[]).map(function(e){return {e:e,y:Number(String(e.entry_date||e.entry).slice(0,4))};});
    var base=bt.base_12m||null;
    return {key:key,tk:String(a.tk||key),name:String(a.name||key),grupo:String(a.grupo||''),years:num(a.years),
      start:start,end:isNaN(end)?NOW:end,threshold:(bt.threshold==null?null:bt.threshold),mcap:(bt.monthly_cap==null?null:bt.monthly_cap),rcap:(bt.risk_cap==null?null:bt.risk_cap),
      rows:rows,baseMed:(base&&base.med!=null)?Number(base.med):null,fav:false,hold:false,bdg:BROWS[key]||null};
  });
  var BY_KEY={};ASSETS.forEach(function(a){BY_KEY[a.key]=a;});
  var MINY=THIS_YEAR,MAXY=THIS_YEAR,TOTAL_OPS=0;
  ASSETS.forEach(function(a){a.rows.forEach(function(r){if(r.y<MINY)MINY=r.y;if(r.y>MAXY)MAXY=r.y;TOTAL_OPS++;});});
  var TOTAL_ASSETS=ASSETS.length;
  var PRESETS=[['All',MINY,MAXY],['Since 2010',2010,MAXY],['Last 10Y',MAXY-9,MAXY],['Last 5Y',MAXY-4,MAXY]];
  /* favorite / hold flags, as the matrix rows carry them */
  function readFlags(){
    var rows=document.querySelectorAll('tr.asset-row[data-ticker]'),byTk={};
    Array.prototype.forEach.call(rows,function(row){byTk[row.getAttribute('data-ticker')]=row;});
    ASSETS.forEach(function(a){
      var row=byTk[a.key.toLowerCase()];
      a.fav=!!row&&row.getAttribute('data-favorite')==='s';
      a.hold=!!row&&row.getAttribute('data-hold')==='s';
    });
  }

  /* ================= the setup filters, operation by operation ================= */
  /* RiskD1/RiskW1 keep the fills (entry and scaled fills) at or below the level, on two decimals, as the backtest
     report's cards (riskView): an operation with no kept fill leaves; one with only some is measured from those (rv). */
  function passes(fill,key,cut){return cut==null||(fill[key]!=null&&Number(fill[key].toFixed(2))<=cut);}
  /* DD zone: the drawdown at the signal week's close against that week's Walk-Forward lines (zone, set by the
     generator): P95 = at or below P95, P90 = between P90 and P95, both = at or below P90. No line: no zone. */
  function zoneOK(e,zones){if(!nKeys(zones))return true;return e.zone!=null&&!!zones[e.zone];}
  /* elig (the "vs RSI only" baseline): only the entries the active filter can judge, i.e. with a Walk-Forward line
     for a zone and with a RiskD1 / RiskW1 score on some fill for a Risk level. */
  function judged(e,el){
    if(el.zone&&e.zone==null)return false;
    if(!el.rd&&!el.rw)return true;
    var fills=[e].concat(e.scale_entries||[]);
    return (!el.rd||fills.some(function(x){return x.risk!=null;}))&&(!el.rw||fills.some(function(x){return x.risk_w!=null;}));
  }
  function opsOf(a,f){
    var out=[];
    a.rows.forEach(function(r){
      var e=r.e;
      if(f.years&&!f.years[r.y])return;
      if(f.elig&&!judged(e,f.elig))return;
      if(!zoneOK(e,f.zones))return;
      if(f.rd==null&&f.rw==null){out.push(e);return;}
      var fills=[e].concat(e.scale_entries||[]);
      var keep=fills.map(function(x){return passes(x,'risk',f.rd)&&passes(x,'risk_w',f.rw);});
      if(!keep.some(Boolean))return;
      if(keep.every(Boolean)){out.push(e);return;}
      var part=(e.rv||{})[keep.map(function(k){return k?1:0;}).join('')];
      if(part)out.push(Object.assign({},e,part,{_kept:keep}));
    });
    return out;
  }
  /* Years of the selected period inside the asset's history (the whole history when no period is set). */
  function yearsOverlap(a,ys){
    if(!ys)return Math.max(0,a.end-a.start)/YMS;
    var t=0;
    Object.keys(ys).forEach(function(k){
      var y=+k,s0=Math.max(Date.UTC(y,0,1),a.start),e0=Math.min(Date.UTC(y+1,0,1),a.end);
      if(e0>s0)t+=e0-s0;
    });
    return t/YMS;
  }
  /* The tab's aggregates for one asset: _build_rsi_backtest's formulas on the operations that remain. Average and
     median include in-progress operations at their latest close; win rate and the Wilson floor count completed holds. */
  function statsOf(a,ops,f){
    var rec={key:a.key,tk:a.tk,name:a.name,grupo:a.grupo,years:a.years,threshold:a.threshold,mcap:a.mcap,rcap:a.rcap,bdg:a.bdg,
      count:ops.length,total:a.rows.length,h:{}};
    HOR.forEach(function(y){
      var list=[],closed=[],ann=[];
      ops.forEach(function(x){
        var v=x['return_'+y+'y'];if(v==null)return;
        list.push(v);
        if(x['complete_'+y+'y']){closed.push(v);ann.push(Math.pow(1+v/100,1/y)-1);}
      });
      var wn=closed.filter(function(v){return v>0;}).length;
      rec.h[y]={list:list,wn:wn,wd:closed.length,closed:closed,ann:ann};
      /* Avg / Year of the backtest report: the mean of each completed operation's annualised return */
      rec['py'+y]=ann.length?ann.reduce(function(s,v){return s+v;},0)/ann.length*100:null;
      rec['avg'+y]=list.length?pyRound1(mean(list)):null;
      rec['med'+y]=list.length?pyRound1(median(list)):null;
      rec['win'+y]=closed.length?100*wn/closed.length:null;
      rec['wn'+y]=wn;rec['wd'+y]=closed.length;rec['rc'+y]=list.length;
    });
    rec.hitD=rec.wd1;
    rec.conf=wilson(rec.wn1,rec.wd1);
    var maes=ops.filter(function(x){return x.complete_1y&&x.mae_1y!=null;}).map(function(x){return x.mae_1y;});
    rec.maeList=maes;rec.mae=maes.length?pyRound1(mean(maes)):null;
    var mc=median(rec.h[1].closed);
    /* Any week stays the asset's whole history, as in the report */
    rec.edge=(mc==null||a.baseMed==null)?null:pyRound1(mc-a.baseMed);
    var ov=yearsOverlap(a,f.years);
    rec.rate=ov>0.25?ops.length/ov:null;
    var lastMs=null,recent=0;
    ops.forEach(function(x){
      var ms=Date.parse(String(x.entry_date)+'T00:00:00Z');if(isNaN(ms))return;
      if(NOW-ms<=365*MS_DAY)recent++;
      if(lastMs==null||ms>lastMs)lastMs=ms;
    });
    rec.recent12=recent;rec.last=ops.length?String(ops[ops.length-1].entry):null;
    rec.fresh=lastMs!=null&&(NOW-lastMs)<=183*MS_DAY;
    rec.partial=ops.filter(function(x){return x._kept;}).length;
    rec.ops=ops;
    return rec;
  }
  function cmpDesc(x,y){if(x==null&&y==null)return 0;if(x==null)return 1;if(y==null)return -1;return y-x;}
  /* Best asset first: win rate 1Y, then average return 1Y -> 3Y. Nulls last. */
  function defaultCmp(a,b){
    return cmpDesc(a.win1,b.win1)||cmpDesc(a.avg1,b.avg1)||cmpDesc(a.avg2,b.avg2)||cmpDesc(a.avg3,b.avg3)||
      cmpDesc(a.count,b.count)||a.name.localeCompare(b.name);
  }
  /* Pooled KPIs: trade-weighted across every operation of the assets shown. */
  function pooled(s){
    var o={assets:s.length,entries:0,recent:0,hz:{}};
    s.forEach(function(r){o.entries+=r.count;o.recent+=r.recent12;});
    var rates=s.map(function(r){return r.rate;}).filter(function(v){return v!=null;});
    o.perYear=rates.length?rates.reduce(function(a,b){return a+b;},0):null;
    o.perAsset=rates.length?o.perYear/rates.length:null;
    HOR.forEach(function(y){
      var all=[],ann=[],wn=0,wd=0;
      s.forEach(function(r){all=all.concat(r.h[y].list);ann=ann.concat(r.h[y].ann);wn+=r.h[y].wn;wd+=r.h[y].wd;});
      o.hz[y]={avg:all.length?mean(all):null,med:median(all),win:wd?100*wn/wd:null,wn:wn,wd:wd,n:all.length,
        py:ann.length?ann.reduce(function(a,v){return a+v;},0)/ann.length*100:null};
    });
    var maes=[];s.forEach(function(r){maes=maes.concat(r.maeList);});
    o.mae=maes.length?mean(maes):null;o.maeN=maes.length;
    var rb=s.filter(function(r){return r.hitD>=5;});
    o.relBase=rb.length;o.rel=rb.filter(function(r){return r.win1>=80;}).length;
    var edges=s.map(function(r){return r.edge;}).filter(function(v){return v!=null;});
    o.edgeN=edges.length;o.edgePos=edges.filter(function(v){return v>0;}).length;
    return o;
  }

  /* ================= state ================= */
  var F={zones:{},rd:null,rw:null,years:null,minHist:0,assets:{},groups:{},badges:{},bmode:'any',aq:''};
  var lastYear=null,markets={},minClosed=0,minConf=0,sortKey='rank',sortDir='asc',openMenu=null,RANK={},CTX=null;
  var retMode='avg';                      /* the Average return pills sort by the total (avg) or the per-year return (py) */
  var LOSE={y:null,key:null,sort:'ret'};  /* the losing-operations dialog: horizon, one asset or all, sort */
  /* Confidence: the Wilson floor as the column shows it (an integer) */
  function confOK(c){return !minConf||(c!=null&&Number(c.toFixed(0))>=minConf);}
  /* Evidence and Confidence gate an asset on its completed 1Y operations */
  function gateOps(ops){
    if(!minClosed&&!minConf)return true;
    var wd=0,wn=0;
    ops.forEach(function(x){if(x.complete_1y&&x.return_1y!=null){wd++;if(x.return_1y>0)wn++;}});
    return (!minClosed||wd>=minClosed)&&confOK(wilson(wn,wd));
  }
  var ASC_DEFAULT={rank:true,name:true};
  function coreOn(){return nKeys(F.zones)>0||F.rd!=null||F.rw!=null;}
  /* Period: a set of signal years (null = every year). Bars toggle years; From/To and presets set a range. */
  function rangeSet(y0,y1){if(y0<=MINY&&y1>=MAXY)return null;var o={};for(var y=y0;y<=y1;y++)o[y]=true;return o;}
  function normYears(o){var n=nKeys(o);return (!n||n>=MAXY-MINY+1)?null:o;}
  function inYears(ys,y){return !ys||!!ys[y];}
  function yearList(){return F.years?Object.keys(F.years).map(Number).sort(function(a,b){return a-b;}):null;}
  function sameYears(a,b){if(!a||!b)return !a&&!b;var ka=Object.keys(a);return ka.length===nKeys(b)&&ka.every(function(k){return b[k];});}
  function yearsLabel(short){
    var l=yearList();if(!l)return MINY+'&ndash;'+MAXY;
    var runs=[],st=l[0],pv=l[0];
    for(var i=1;i<=l.length;i++){var y=l[i];if(y===pv+1){pv=y;continue;}runs.push(st===pv?String(st):st+'-'+pv);st=pv=y;}
    if(short&&runs.length>1)return l.length+' years';
    var txt=runs.join(', ');
    return (txt.length>22?l.length+' years &middot; '+l[0]+'-'+l[l.length-1]:txt).replace(/-/g,'&ndash;');
  }
  function periodOn(){return !!F.years;}
  function setupOn(){return coreOn()||periodOn();}
  /* Quick select (Favorites, Hold) and the badges tick their assets. Quick select groups intersect, as in the matrix;
     the badges match Any (at least one selected badge, the default) or All (every one); both parts must hold. */
  function groupOK(a){return Object.keys(F.groups).every(function(k){return a[k];});}
  function badgeOK(a){
    var ks=Object.keys(F.badges),has=function(k){return !!(a.bdg&&a.bdg[k]);};
    return !ks.length||(F.bmode==='all'?ks.every(has):ks.some(has));
  }
  function picks(){return nKeys(F.groups)+nKeys(F.badges);}
  function pickOK(a){return groupOK(a)&&badgeOK(a);}
  function groupsLabel(short){
    var l=GROUPS.filter(function(g){return F.groups[g.k];}).map(function(g){return short?g.short:g.label;});
    var b=BKINDS.filter(function(k){return F.badges[k];});
    var all=F.bmode==='all';
    if(short&&b.length>1)l.push((all?'all ':'any of ')+b.length+' badges');
    else if(b.length)l.push(b.map(function(k){return esc(BNAMES[k]);}).join(all?' + ':' or '));
    return l.join(' + ');
  }
  /* a badge's color: its matrix legend icon's, so it follows the theme */
  function badgeColor(k){
    var el=document.querySelector('#matrix .bdg-lg[data-badge="'+k+'"] .bdg');
    return (el&&getComputedStyle(el).getPropertyValue('--c').trim())||'#94a2b8';
  }
  function applyGroups(){
    F.assets={};
    if(picks())ASSETS.forEach(function(a){if(pickOK(a))F.assets[a.key]=true;});
  }
  function assetSelOK(a){return (!nKeys(F.assets)||!!F.assets[a.key])&&(!picks()||pickOK(a));}
  function marketOK(a){return !nKeys(markets)||!!markets[a.grupo];}
  function histOK(a,c){return !c||(a.years!=null&&a.years>=c);}
  function inScope(a){return marketOK(a)&&assetSelOK(a)&&histOK(a,F.minHist);}

  function compute(){
    var f={zones:F.zones,rd:F.rd,rw:F.rw,years:F.years};
    var fb={zones:{},rd:null,rw:null,years:F.years,elig:{zone:nKeys(F.zones)>0,rd:F.rd!=null,rw:F.rw!=null}};
    var so=setupOn(),co=coreOn();
    var scope=ASSETS.filter(inScope);
    var all=scope.map(function(a){
      var r=statsOf(a,opsOf(a,f),f);
      r.base=co?statsOf(a,opsOf(a,fb),fb):r;     /* the pure RSI setup on the same asset, period and judgeable entries */
      return r;
    });
    var noEntry=so?all.filter(function(r){return !r.count;}).length:0;
    var uni=all.filter(function(r){return (!so||r.count>0)&&(!minClosed||r.hitD>=minClosed)&&confOK(r.conf);});
    uni.sort(defaultCmp);
    var rank={};uni.forEach(function(r,i){rank[r.key]=i+1;});
    var ctx={f:f,scope:scope,uni:uni,rank:rank,noEntry:noEntry,so:so,co:co};
    ctx.s=pooled(uni);
    ctx.b=co?pooled(uni.map(function(r){return r.base;})):null;
    ctx.ops=uni.reduce(function(s,r){return s+r.count;},0);
    ctx.partial=uni.reduce(function(s,r){return s+r.partial;},0);
    ctx.noLine=nKeys(F.zones)?scope.reduce(function(s,a){return s+a.rows.filter(function(r){return inYears(F.years,r.y)&&r.e.zone==null;}).length;},0):0;
    /* each option counts the operations it would keep together with the other active filters, Evidence and Confidence included */
    var kept=function(ops){return gateOps(ops)?ops.length:0;};
    var cnt=function(g){return scope.reduce(function(s,a){return s+kept(opsOf(a,g));},0);};
    var w=function(o){return Object.assign({},f,o);};
    ctx.cZone={0:cnt(w({zones:{}})),90:cnt(w({zones:{90:1}})),95:cnt(w({zones:{95:1}}))};
    ctx.cRd={};ctx.cRw={};
    [null].concat(RISK_CUTS).forEach(function(c){ctx.cRd[c]=cnt(w({rd:c}));ctx.cRw[c]=cnt(w({rw:c}));});
    ctx.cPreset=PRESETS.map(function(p){return cnt(w({years:rangeSet(p[1],p[2])}));});
    var noHist=ASSETS.filter(function(a){return marketOK(a)&&assetSelOK(a);});
    ctx.cHist={};
    /* each History option counts the assets the table would show with it */
    var shown=noHist.map(function(a){var ops=opsOf(a,f);return (!so||ops.length>0)&&gateOps(ops);});
    [0].concat(HIST_CUTS).forEach(function(c){
      ctx.cHist[c]=noHist.filter(function(a,i){return shown[i]&&histOK(a,c);}).length;
    });
    ctx.hBuckets=[0,0,0,0,0,0];
    noHist.forEach(function(a){if(a.years!=null)ctx.hBuckets[Math.min(5,Math.floor(a.years/5))]++;});
    var hist={},hw={};
    scope.forEach(function(a){opsOf(a,w({years:null})).forEach(function(e){
      var y=Number(String(e.entry_date).slice(0,4));
      hist[y]=(hist[y]||0)+1;
      var o=hw[y]||(hw[y]={wn:0,wd:0});
      if(e.complete_1y){o.wd++;if(e.return_1y>0)o.wn++;}
    });});
    ctx.hist=hist;ctx.histW=hw;
    ctx.aCount={};ASSETS.forEach(function(a){ctx.aCount[a.key]=opsOf(a,f).length;});
    var gBase=all.filter(function(r){return !so||r.count>0;});
    var confAt=function(r,c){return !c||(r.conf!=null&&Number(r.conf.toFixed(0))>=c);};
    ctx.cEv={};EV_OPTS.forEach(function(o){ctx.cEv[o[0]]=gBase.filter(function(r){return (!o[0]||r.hitD>=o[0])&&confAt(r,minConf);}).length;});
    ctx.cCf={};CF_OPTS.forEach(function(o){ctx.cCf[o[0]]=gBase.filter(function(r){return (!minClosed||r.hitD>=minClosed)&&confAt(r,o[0]);}).length;});
    return ctx;
  }
  function rankOf(r){return RANK[r.key]||null;}
  function keyCmp(a,b){
    if(sortKey==='rank'){var ra=rankOf(a),rb=rankOf(b);if(ra==null&&rb==null)return defaultCmp(a,b);if(ra==null)return 1;if(rb==null)return -1;return sortDir==='asc'?ra-rb:rb-ra;}
    if(sortKey==='name')return sortDir==='asc'?a.name.localeCompare(b.name):b.name.localeCompare(a.name);
    var x=a[sortKey],y=b[sortKey];
    if(sortKey==='last'){if(!x&&!y)return defaultCmp(a,b);if(!x)return 1;if(!y)return -1;return (sortDir==='asc'?x.localeCompare(y):y.localeCompare(x))||defaultCmp(a,b);}
    if(x==null&&y==null)return defaultCmp(a,b);if(x==null)return 1;if(y==null)return -1;
    return (sortDir==='asc'?x-y:y-x)||defaultCmp(a,b);
  }

  /* ================= render pieces ================= */
  function med(v){return '<span class="btb-md '+tone(v)+'" title="Median">'+fmtPct(v)+'</span>';}
  /* per-year values print like the report's Avg / Year (toFixed on the unrounded mean) */
  var fmtPY=function(v){return v==null?'&mdash;':(v>0?'+':'')+v.toFixed(1)+'%';};
  var tonePY=function(v){if(v==null)return 'na';var r=Number(v.toFixed(1));return r>0?'pos':(r<0?'neg':'');};
  function pyLine(v,n,y){
    return '<span class="btb-py '+tonePY(v)+'" title="Per year: the mean of each completed '+y+'Y operation&#39;s annualised return ('+n+' completed); in-progress operations are left out, as in the report&#39;s Avg / Year">'+fmtPY(v)+'<small>/yr</small></span>';
  }
  function sample(total,completed){var live=Math.max(0,total-completed);return live?(total+' entries incl. '+live+' ongoing'):(total+' entries');}
  function dl(cur,base,dec){
    if(cur==null||base==null)return '<span class="btb-dl flat">&mdash;</span>';
    var d=cur-base,t=Math.abs(d).toFixed(dec);
    if(Number(t)===0)return '<span class="btb-dl flat">'+t+' pp</span>';
    return '<span class="btb-dl '+(d>0?'up':'down')+'">'+(d>0?'+':'-')+t+' pp</span>';
  }
  function vsLine(ctx,y){
    if(!ctx.co)return '';
    var a=ctx.s.hz[y],b=ctx.b.hz[y];
    return '<span class="btb-vs" title="Against the pure RSI setup on the same assets and period, among the entries the active zone and Risk filters can judge (with a Walk-Forward line; with a Risk score)"><em>vs RSI only</em>win '+dl(a.win,b.win,0)+'<br>avg '+dl(a.avg,b.avg,1)+'<br>per yr '+dl(a.py,b.py,1)+'</span>';
  }
  function groupCounts(){
    var g={};ASSETS.forEach(function(a){g[a.grupo]=(g[a.grupo]||0)+1;});
    return Object.keys(g).sort(function(a,b){return g[b]-g[a]||a.localeCompare(b);}).map(function(k){return {k:k,n:g[k]};});
  }
  function scopeLabel(){
    var m=Object.keys(markets).map(function(k){return mk(k).name;});
    return (m.length?m.join(' + '):'All markets')+(nKeys(F.assets)?' · '+nKeys(F.assets)+' assets':'')+(minClosed?' · '+minClosed+'+ closed':'')+(minConf?' · confidence ≥ '+minConf+'%':'');
  }
  var STEPS=[
    {c:'#26d0e8',n:'01 &middot; Signal',t:'Weekly RSI(14) buy zone',d:'every entry of the pure RSI setup',ic:'base'},
    {c:'#ff9d5c',n:'02 &middot; Narrow',t:'Setup builder',d:'zone &middot; Risk &middot; period &middot; history &middot; assets',ic:'funnel'},
    {c:'#2ee6a6',n:'03 &middot; Measure',t:'Hold 1 to 10 years',d:'average, median and win rate',ic:'bars'}
  ];
  function uchip(c,icon,val,label){
    return '<span class="btb-uchip" style="--uc:'+c+'"><span class="btb-ui">'+icon+'</span><b>'+val+'</b>'+label+'</span>';
  }
  function headHtml(){
    var mks=groupCounts();
    var uni='<div class="btb-uni" aria-label="Universe">'+
      uchip('#26d0e8',IC.assets,TOTAL_ASSETS,'assets')+
      '<span class="btb-uchip" style="--uc:#94a2b8" title="'+esc(mks.map(function(g){return mk(g.k).name;}).join(', '))+'"><span class="btb-mdots">'+
        mks.map(function(g){return '<i style="--c:'+mk(g.k).c+'"></i>';}).join('')+'</span><b>'+mks.length+'</b>markets</span>'+
      uchip('#6ea2ff',IC.dot,TOTAL_OPS,'RSI entries')+
      uchip('#b396ff',IC.period,MINY+'&ndash;'+MAXY,'')+
    '</div>';
    var flow='<div class="btb-flow">'+STEPS.map(function(s,i){
      return (i?'<i class="btb-link" style="--a:'+STEPS[i-1].c+';--b:'+s.c+'"></i>':'')+
        '<div class="btb-step" style="--sc:'+s.c+'"><span class="btb-si">'+IC[s.ic]+'</span><div><em>'+s.n+'</em><b>'+s.t+'</b><span>'+s.d+'</span></div></div>';
    }).join('')+'</div>';
    var hints='<div class="btb-hints"><span><kbd>&#8645;</kbd>Click a header to re-sort</span><span><kbd>&#8599;</kbd>Click a row for its per-entry report</span></div>';
    return '<div class="btb-head"><div><div class="btb-eyebrow">RSI backtest <i>&middot;</i> consolidated</div>'+
      '<h2>Which assets historically rewarded buying their <span class="btb-grad">RSI zone</span>.</h2>'+
      '<p>Every buy-zone entry of every asset, held for <b>1, 2, 3, 5 and 10 years</b>, from the same data behind each asset&#39;s backtest report. The rank and every KPI restart inside the active setup.</p>'+
      uni+'</div><div class="btb-flow-wrap">'+flow+hints+'</div></div>';
  }
  function pillsHtml(){
    var gc=groupCounts(),tot=gc.reduce(function(s,g){return s+g.n;},0),acc=0;
    var allg='conic-gradient('+gc.map(function(g){var a=acc;acc+=g.n;return mk(g.k).c+' '+(100*a/tot).toFixed(1)+'% '+(100*acc/tot).toFixed(1)+'%';}).join(',')+')';
    return '<button class="btb-mkt all'+(nKeys(markets)?'':' on')+'" type="button" data-group="" style="--allg:'+allg+'"><i></i>All <span class="fc">'+TOTAL_ASSETS+'</span></button>'+
      gc.map(function(g){var m=mk(g.k);
        return '<button class="btb-mkt'+(markets[g.k]?' on':'')+'" type="button" data-group="'+esc(g.k)+'" style="--c:'+m.c+'" aria-pressed="'+(!!markets[g.k])+'"><i></i>'+esc(m.name)+' <span class="fc">'+g.n+'</span></button>';
      }).join('');
  }
  function segHtml(k,label,icon,c,opts,cur,counts,tip){
    return '<div class="btb-seg'+(cur?' is-set':'')+'" style="--c:'+c+'" role="radiogroup" aria-label="'+label+'">'+
      '<span class="btb-seg-l" title="'+tip+'"><span class="btb-seg-ic">'+icon+'</span>'+label+'</span>'+
      opts.map(function(o){
        var on=o[0]===cur,n=counts[o[0]];
        return '<button type="button" role="radio" aria-checked="'+on+'" class="'+(on?'on':'')+(o[0]?'':' all')+'" data-'+k+'="'+o[0]+'" title="'+o[2]+' &middot; '+n+' asset'+(n===1?'':'s')+' with the other filters">'+o[1]+'</button>';
      }).join('')+'</div>';
  }
  function gatesHtml(ctx){
    return '<div class="btb-gates">'+
      segHtml('ev','Evidence',IC.ev,GATE.ev,EV_OPTS,minClosed,ctx.cEv,'Keep only assets with at least this many completed 1Y operations. KPIs and rank recalculate.')+
      segHtml('cf','Confidence',IC.cf,GATE.cf,CF_OPTS,minConf,ctx.cCf,'Keep only assets whose Confidence (the 95% Wilson floor of the 1Y win rate, as the column shows it) is at least this. KPIs and rank recalculate.')+
      '</div>';
  }
  function zoneTitle(z){
    return z===95?'Signal week&#39;s close at or below that week&#39;s Walk-Forward P95 line (no look-ahead)':
      'Signal week&#39;s close between that week&#39;s Walk-Forward P90 and P95 lines (no look-ahead). With P95 also on: at or below P90';
  }
  function zoneLabel(){var a=F.zones[90],b=F.zones[95];return a&&b?'P90 + P95':(a?'P90':(b?'P95':'Any'));}
  function stileBtn(id,icon,label,val,isSet){
    return '<button type="button" class="btb-stile'+(isSet?' is-set':'')+'" data-pop-toggle="'+id+'" aria-haspopup="dialog" aria-expanded="false"><span class="btb-ic">'+icon+'</span><span class="btb-tx"><small>'+label+'</small><span class="btb-val">'+val+'</span></span></button>';
  }
  function zoneTile(ctx){
    return '<div class="btb-stile zt'+(nKeys(F.zones)?' is-set':'')+'" style="--mk:'+ACC.zone+'" role="group" aria-label="Drawdown zone at the signal week (Walk-Forward lines)">'+
      '<span class="btb-ic">'+IC.zone+'</span><span class="btb-tx"><small>DD zone</small><span class="btb-val">'+zoneLabel()+'</span></span>'+
      [90,95].map(function(z){
        return '<button type="button" class="btb-ztog p'+z+(F.zones[z]?' on':'')+'" data-zone="'+z+'" aria-pressed="'+(!!F.zones[z])+'" title="'+zoneTitle(z)+'"><span class="btb-ck"></span>P'+z+'<b>'+ctx.cZone[z]+'</b></button>';
      }).join('')+'</div>';
  }
  function riskCtl(k,name,sub,counts,cur){
    var id='btb-pop-'+k;
    var opts=[null].concat(RISK_CUTS).map(function(c){
      return '<button type="button" role="menuitemradio" aria-checked="'+(c===cur)+'" class="btb-rk-opt'+(c===cur?' on':'')+'" data-'+k+'="'+(c==null?'':c)+'" style="--rc:'+(c==null?'#94a2b8':RISK_COL[String(c)])+'"><span class="v">'+(c==null?'All':'&le; '+c.toFixed(2))+'</span><span class="c">'+counts[c]+' ops</span></button>';
    }).join('');
    var val=cur==null?'All levels':'<i class="btb-sw" style="background:'+RISK_COL[String(cur)]+'"></i>&le; '+cur.toFixed(2);
    return '<div class="btb-ctl grow" style="--mk:'+ACC.risk+'">'+stileBtn(id,IC.risk,name,val,cur!=null)+
      '<div class="btb-pop rk" data-pop="'+id+'" role="menu" hidden><div class="btb-rk-h"><b>'+name+'</b><span>'+sub+'</span></div>'+
      '<div class="btb-rk-grid">'+opts+'</div>'+
      '<div class="btb-rk-scale'+(cur==null?'':' has-cut')+'" style="--grad:'+PAL_GRAD+';--cut:'+(cur==null?100:cur*100)+'%"><i></i></div>'+
      '<div class="btb-rk-ax"><span>0 low</span><span>0.5</span><span>high 1</span></div></div></div>';
  }
  function histHtml(ctx){
    var max=0,ys=[];
    for(var y=MINY;y<=MAXY;y++){var c=ctx.hist[y]||0;ys.push([y,c]);if(c>max)max=c;}
    var tick=function(y){return y===MINY||y===MAXY||(y%5===0&&y-MINY>=3&&MAXY-y>=3);};
    /* bar height = operations of the year; color = their 1Y win rate (blue: none closed yet) */
    var col=function(y){var o=ctx.histW[y];if(!o||!o.wd)return HB.open;var w=winR(100*o.wn/o.wd);return w>=60?HB.good:(w>=45?HB.mid:HB.bad);};
    var tip=function(p){var o=ctx.histW[p[0]];return p[0]+': '+p[1]+' operation'+(p[1]===1?'':'s')+(o&&o.wd?' · win 1Y '+fmtWin(100*o.wn/o.wd)+' ('+o.wn+'/'+o.wd+' closed)':' · 1Y not closed yet');};
    return '<div class="btb-hist" role="group" aria-label="Signal years: click to pick, Shift-click for a range">'+ys.map(function(p){
      var on=inYears(F.years,p[0]),picked=!!F.years&&on;
      return '<button type="button" class="btb-hbar'+(on?' in':'')+(picked?' picked':'')+'" data-year="'+p[0]+'" aria-pressed="'+picked+'" style="--bc:'+col(p[0])+'" title="'+tip(p)+'"><i style="height:'+(max?Math.max(4,Math.round(100*p[1]/max)):4)+'%"></i></button>';
    }).join('')+'</div><div class="btb-hist-ax">'+ys.map(function(p){return '<span>'+(tick(p[0])?'&#39;'+String(p[0]).slice(2):'')+'</span>';}).join('')+'</div>'+
    '<div class="btb-hist-legend"><span style="--bc:'+HB.good+'"><i></i>win 1Y &ge; 60%</span><span style="--bc:'+HB.mid+'"><i></i>45&ndash;60%</span><span style="--bc:'+HB.bad+'"><i></i>&lt; 45%</span><span style="--bc:'+HB.open+'"><i></i>not closed yet</span></div>';
  }
  function yearSel(id,val){var h='<select id="'+id+'" class="btb-ysel">';for(var y=MINY;y<=MAXY;y++)h+='<option value="'+y+'"'+(y===val?' selected':'')+'>'+y+'</option>';return h+'</select>';}
  function periodCtl(ctx){
    var l=yearList(),a=l?l[0]:MINY,b=l?l[l.length-1]:MAXY;
    var inner=histHtml(ctx)+'<div class="btb-hist-tip">Click bars to pick years &middot; Shift-click selects a range</div>'+
      '<div class="btb-yr"><label>From '+yearSel('btb-y0',a)+'</label><label>To '+yearSel('btb-y1',b)+'</label></div>'+
      '<div class="btb-presets">'+PRESETS.map(function(p,i){var on=sameYears(F.years,rangeSet(p[1],p[2]));return '<button type="button" data-preset="'+i+'" class="'+(on?'on':'')+'">'+p[0]+'<b>'+ctx.cPreset[i]+'</b></button>';}).join('')+'</div>';
    return '<div class="btb-ctl grow" style="--mk:'+ACC.period+'">'+stileBtn('btb-pop-period',IC.period,'Period',yearsLabel(true),periodOn())+
      '<div class="btb-pop period" data-pop="btb-pop-period" hidden><div class="btb-pop-hrow"><span class="btb-pop-h">Operations by signal year</span>'+
      '<button type="button" class="btb-pclear" data-clear="period"'+(periodOn()?'':' disabled')+'>&times; Clear</button></div>'+inner+'</div></div>';
  }
  function histCtl(ctx){
    var cur=F.minHist;
    var opts=[0].concat(HIST_CUTS).map(function(c){
      return '<button type="button" role="menuitemradio" aria-checked="'+(c===cur)+'" class="btb-rk-opt'+(c===cur?' on':'')+'" data-hist="'+c+'" style="--rc:'+(c?ACC.hist:'#94a2b8')+'"><span class="v">'+(c?'&ge; '+c+'y':'All')+'</span><span class="c">'+ctx.cHist[c]+' assets</span></button>';
    }).join('');
    var max=Math.max.apply(null,ctx.hBuckets)||1,labels=['0&ndash;5','5&ndash;10','10&ndash;15','15&ndash;20','20&ndash;25','25+'];
    var bars='<div class="btb-hb">'+ctx.hBuckets.map(function(n,i){
      return '<div class="btb-hb-col'+(!cur||i*5>=cur?' in':'')+'"><b>'+n+'</b><i style="height:'+Math.max(4,Math.round(52*n/max))+'px"></i><span>'+labels[i]+'</span></div>';
    }).join('')+'</div><div class="btb-hb-cap">assets by years of history</div>';
    return '<div class="btb-ctl grow" style="--mk:'+ACC.hist+'">'+stileBtn('btb-pop-hist',IC.hist,'History',cur?'&ge; '+cur+' years':'All',!!cur)+
      '<div class="btb-pop rk hzp" data-pop="btb-pop-hist" role="menu" hidden><div class="btb-rk-h"><b>Min history</b><span>years of price history per asset</span></div>'+
      '<div class="btb-rk-grid hz">'+opts+'</div>'+bars+'</div></div>';
  }
  function assetListHtml(ctx){
    var q=F.aq.trim().toLowerCase();
    var inView=function(a){return marketOK(a)&&histOK(a,F.minHist);};
    var list=ASSETS.filter(inView).slice().sort(function(x,y){return x.name.localeCompare(y.name);});
    var gn=picks(),ng=nKeys(F.groups),nb=nKeys(F.badges),all=F.bmode==='all';
    var qhint=ng>1?'<span class="btb-qhint">Assets in every selected group</span>':'';
    var bhint=nb>1||(nb&&ng)?'<span class="btb-qhint">'+(nb>1?(all?'Assets with every selected badge':'Assets with at least one selected badge'):'Assets with the selected badge')+
      (ng?', inside the Quick select groups':'')+'</span>':'';
    var quick='<div class="btb-qsel"><span class="btb-qlbl">Quick select</span>'+GROUPS.map(function(g){
      var n=ASSETS.filter(function(a){return a[g.k]&&inView(a);}).length,on=!!F.groups[g.k];
      return '<button type="button" class="btb-qtog'+(on?' on':'')+'" data-group-sel="'+g.k+'" style="--c:'+g.c+'" aria-pressed="'+on+'" title="'+g.tip+'">'+
        (g.k==='fav'?'<span class="btb-star" aria-hidden="true">&#9733;</span>':'<span class="btb-ck" aria-hidden="true"></span>')+g.label+'<b>'+n+'</b></button>';
    }).join('')+qhint+'</div>';
    /* the matrix badges: each toggle counts the assets holding it in the markets and history shown */
    var bmode='<span class="btb-bmode" role="group" aria-label="Badges match">'+[['any','Any','Assets with at least one selected badge'],['all','All','Assets with every selected badge']].map(function(o){
      return '<button type="button" data-bmode="'+o[0]+'" class="'+(F.bmode===o[0]?'on':'')+'" aria-pressed="'+(F.bmode===o[0])+'" title="'+o[2]+'">'+o[1]+'</button>';}).join('')+'</span>';
    if(BKINDS.length)quick+='<div class="btb-qsel btb-bsel"><span class="btb-qlbl btb-qrow">Badges'+bmode+'</span>'+BKINDS.map(function(k){
      var n=ASSETS.filter(function(a){return a.bdg&&a.bdg[k]&&inView(a);}).length,on=!!F.badges[k];
      return '<button type="button" class="btb-qtog'+(on?' on':'')+'" data-badge-sel="'+k+'" style="--c:'+badgeColor(k)+'" aria-pressed="'+on+'" title="'+esc(BRULES[k]||'')+'">'+
        '<span class="btb-bic" aria-hidden="true">'+(BICONS[k]||'')+'</span>'+esc(BNAMES[k])+'<b>'+n+'</b></button>';
    }).join('')+bhint+'</div>';
    var status=gn?groupsLabel()+' &middot; '+ctx.scope.length+' assets':(nKeys(F.assets)?nKeys(F.assets)+' selected':'all assets');
    return quick+'<input type="search" class="btb-asearch" data-asset-q placeholder="Search assets" value="'+esc(F.aq)+'" autocomplete="off" aria-label="Search assets">'+
      '<div class="btb-aact"><button type="button" data-asset-all>Select visible</button><button type="button" data-asset-clear>Clear</button><span>'+status+'</span></div>'+
      '<div class="btb-alist" data-alist>'+list.map(function(a){
        var m=mk(a.grupo),hay=(a.tk+' '+a.name+' '+m.name).toLowerCase();
        return '<label class="btb-arow" data-hay="'+esc(hay)+'"'+(q&&hay.indexOf(q)===-1?' hidden':'')+'><input type="checkbox" data-asset="'+esc(a.key)+'"'+(F.assets[a.key]?' checked':'')+'>'+
          '<i class="btb-dot" style="--c:'+m.c+'"></i><b>'+esc(a.tk)+'</b><span>'+esc(a.name)+'</span>'+
          (a.fav?'<em class="btb-fl" style="--c:#f1bc4b" title="Favorite">&#9733;</em>':'')+
          '<small title="operations under the current setup">'+ctx.aCount[a.key]+'</small></label>';
      }).join('')+'</div>';
  }
  function assetsCtl(ctx){
    var keys=Object.keys(F.assets),n=keys.length,gn=picks();
    var dots=keys.slice(0,5).map(function(k){var a=BY_KEY[k];return a?'<i class="btb-mdot" style="--c:'+mk(a.grupo).c+'"></i>':'';}).join('');
    var val=gn?groupsLabel(true)+' &middot; '+ctx.scope.length:(n?'<span class="btb-dots">'+dots+'</span>'+n+' selected':'All '+TOTAL_ASSETS);
    /* 5. the asset list is built only while its popover is open */
    return '<div class="btb-ctl grow" style="--mk:'+ACC.assets+'">'+stileBtn('btb-pop-assets',IC.assets,'Assets',val,n>0||gn>0)+
      '<div class="btb-pop assets right" data-pop="btb-pop-assets" hidden>'+(openMenu==='btb-pop-assets'?assetListHtml(ctx):'')+'</div></div>';
  }
  function notesList(ctx){
    var notes=[];
    if(ctx.noEntry)notes.push(ctx.noEntry+' asset'+(ctx.noEntry>1?'s':'')+' with no entry under these filters');
    if(ctx.noLine)notes.push(ctx.noLine+' entr'+(ctx.noLine>1?'ies':'y')+' without a Walk-Forward line at the signal week (the first 5 years of history or a week without a trade) left');
    if(ctx.partial)notes.push(ctx.partial+' operation'+(ctx.partial>1?'s':'')+' measured from part of their fills');
    return notes;
  }
  function achip(t,c,k){return '<span class="btb-achip" style="--c:'+c+'">'+t+'<button type="button" data-clear="'+k+'" aria-label="Remove this filter">&times;</button></span>';}
  function activeChips(ctx){
    var ch=[];
    if(nKeys(F.zones))ch.push(achip(zoneLabel()+' zone',F.zones[95]&&!F.zones[90]?'#ff6472':(F.zones[90]&&!F.zones[95]?'#f5c34b':ACC.zone),'zone'));
    if(F.rd!=null)ch.push(achip('RiskD1 &le; '+F.rd.toFixed(2),RISK_COL[String(F.rd)],'rd'));
    if(F.rw!=null)ch.push(achip('RiskW1 &le; '+F.rw.toFixed(2),RISK_COL[String(F.rw)],'rw'));
    if(periodOn())ch.push(achip(yearsLabel(),ACC.period,'period'));
    if(F.minHist)ch.push(achip('History &ge; '+F.minHist+'y',ACC.hist,'hist'));
    if(picks()){
      var g0=GROUPS.filter(function(g){return F.groups[g.k];})[0],b0=BKINDS.filter(function(k){return F.badges[k];})[0];
      ch.push(achip(groupsLabel()+' &middot; '+ctx.scope.length+' assets',g0?g0.c:badgeColor(b0),'assets'));
    }
    else if(nKeys(F.assets))ch.push(achip(nKeys(F.assets)+' assets',ACC.assets,'assets'));
    if(minClosed)ch.push(achip('Evidence '+minClosed+'+ closed',GATE.ev,'ev'));
    if(minConf)ch.push(achip('Confidence &ge; '+minConf+'%',GATE.cf,'cf'));
    return ch.length?'<span class="btb-achips">'+ch.join('')+'</span>':'';
  }
  function anyFilter(){return setupOn()||nKeys(F.assets)>0||picks()>0||!!F.minHist||!!minClosed||!!minConf;}
  function setupBar(ctx){
    var notes=notesList(ctx);
    return '<section class="btb-setup" aria-label="Setup builder"><div class="btb-sbar">'+
      '<div class="btb-stile base" style="--mk:'+ACC.base+'" title="Weekly RSI(14) at or below each asset&#39;s buy threshold (plus the monthly cap or the RiskD1 gate where set): the entries of the RSI backtest"><span class="btb-ic">'+IC.base+'</span><span class="btb-tx"><small>Base setup</small><span class="btb-val">RSI buy zone</span></span></div>'+
      '<span class="btb-plus" aria-hidden="true">+</span>'+
      zoneTile(ctx)+
      riskCtl('rd','RiskD1','daily &middot; fills at or below',ctx.cRd,F.rd)+
      riskCtl('rw','RiskW1','weekly &middot; fills at or below',ctx.cRw,F.rw)+
      periodCtl(ctx)+histCtl(ctx)+assetsCtl(ctx)+
      '<button type="button" class="btb-reset" data-reset="setup"'+(anyFilter()?'':' disabled')+' title="Back to the pure RSI setup: clears the Setup builder, Evidence and Confidence (the market pills stay)">'+IC.reset+'<span>Clear filters</span></button>'+
      '</div><div class="btb-sum"><span class="btb-cnt"><b>'+ctx.ops+'</b> operations</span><span class="btb-cnt"><b>'+ctx.uni.length+'</b> assets</span>'+
      '<span class="btb-nt">of '+TOTAL_OPS+' RSI entries in '+TOTAL_ASSETS+' assets</span>'+activeChips(ctx)+'</div>'+
      (notes.length?'<div class="btb-notes">'+notes.join(' &middot; ')+'</div>':'')+'</section>';
  }
  function hzTiles(ctx){
    return '<div class="btb-tile-wrap"><div class="btb-tiles">'+HOR.map(function(y){
      var h=ctx.s.hz[y];
      return '<div class="btb-tile" data-hz="'+y+'" style="--wc:'+wcol(h.win)+'"><span class="btb-hz">'+y+'Y<small>hold</small></span>'+
        '<span class="btb-avg '+tone(h.avg)+'" title="Mean '+y+'Y return across '+h.n+' operations">'+fmtPct(h.avg)+'</span>'+med(h.med)+
        pyLine(h.py,h.wd,y)+
        '<div class="btb-wrow"><span class="'+wcls(h.win)+'" title="'+h.wn+' positive of '+h.wd+' completed '+y+'Y holds">'+fmtWin(h.win)+'</span><small>win rate</small></div>'+
        '<span class="btb-ratio" style="--w:'+(h.win||0)+'%;--wc:'+wcol(h.win)+'"><i></i></span>'+
        '<span class="btb-cl">'+h.wd+' closed of '+h.n+' operations</span>'+
        (h.wd>h.wn?'<button type="button" class="btb-lose-btn" data-losers="'+y+'" title="See the '+(h.wd-h.wn)+' completed '+y+'Y operations that closed at or below zero">'+(h.wd-h.wn)+' losing &rsaquo;</button>':'<span class="btb-lose-none">'+(h.wd?'no losing '+y+'Y operation':'no completed '+y+'Y hold yet')+'</span>')+
        vsLine(ctx,y)+'</div>';
    }).join('')+'</div></div>';
  }
  function kpisHtml(ctx){
    var s=ctx.s,pct=function(a,b){return b?(100*a/b):0;};
    return '<div class="btb-kpis">'+
      '<section class="btb-panel btb-p-sample"><h3>Sample <em>'+esc(scopeLabel())+'</em></h3>'+
        '<div class="btb-sstat" data-k="assets"><strong style="color:var(--rm-cyan)">'+s.assets+'<small> / '+TOTAL_ASSETS+'</small></strong><span>Assets analyzed</span></div>'+
        '<div class="btb-sstat" data-k="ops"><strong>'+s.entries+'</strong><span>Operations</span><em>'+s.recent+' in the last 12 months'+(ctx.so?' &middot; of '+TOTAL_OPS+' RSI entries':'')+'</em></div>'+
        '<div class="btb-sstat" data-k="rate" title="Operations kept per year of each asset&#39;s history inside the selected period, summed over the assets shown; the years before a Walk-Forward line or a Risk score count too"><strong>'+fmtRate(s.perYear)+'</strong><span>Operations / year</span><em>'+(s.perAsset==null?'':'~'+s.perAsset.toFixed(1)+' per asset')+'</em></div>'+
      '</section>'+
      '<section class="btb-panel btb-p-hz"><h3>Returns &amp; win rate by holding period <em>bold = average &middot; light = median &middot; blue = per year</em></h3>'+hzTiles(ctx)+'</section>'+
      '<section class="btb-panel btb-p-rob"><h3>Robustness</h3>'+
        '<div class="btb-sstat" data-k="mae"><strong class="'+(s.mae!=null&&pyRound1(s.mae)<0?'neg':'')+'">'+fmtPct(s.mae)+'</strong><span>Avg MAE 1Y</span><em>avg worst dip inside year 1 &middot; '+s.maeN+' holds</em></div>'+
        '<div class="btb-sstat" data-k="rel"><strong class="pos">'+s.rel+'<small> / '+s.relBase+'</small></strong><span>Win rate &ge; 80%</span><em>assets with 5+ closed 1Y</em><span class="btb-ratio" style="--w:'+pct(s.rel,s.relBase)+'%;--wc:var(--rm-green)"><i></i></span></div>'+
        '<div class="btb-sstat" data-k="edge"><strong style="color:var(--rm-cyan)">'+s.edgePos+'<small> / '+s.edgeN+'</small></strong><span>Positive edge 1Y</span><em>median edge &gt; 0</em><span class="btb-ratio" style="--w:'+pct(s.edgePos,s.edgeN)+'%;--wc:var(--rm-cyan)"><i></i></span></div>'+
      '</section></div>';
  }
  function sortCls(key){return key===sortKey?(sortDir==='asc'?' is-asc':' is-desc'):'';}
  function th(key,label,extra,title,attrs){
    var on=key===sortKey;
    return '<th data-sort="'+key+'" class="'+(extra||'')+sortCls(key)+'"'+(title?' title="'+esc(title)+'"':'')+(attrs||'')+(on?' aria-sort="'+(sortDir==='asc'?'ascending':'descending')+'"':'')+'>'+label+'</th>';
  }
  function visibleRows(ctx){
    var q=search&&document.body.classList.contains('backtest-open')?search.value.trim().toLowerCase():'';
    return ctx.uni.slice().sort(keyCmp).filter(function(r){
      return !q||(r.tk+' '+r.name+' '+mk(r.grupo).name+' '+r.grupo).toLowerCase().indexOf(q)!==-1;
    });
  }
  /* the asset's matrix badges, as the matrix draws them (_badge_button); hover or tap opens the card, never the report */
  function badgeLine(r){
    var e=r.bdg;if(!e)return '';
    var h=BKINDS.filter(function(k){return e[k];}).map(function(k){
      var d=e[k],top=k==='top',tier=/^safe\d$/.test(k)?d.y+'Y':'';
      return '<button type="button" class="bdg bdg-'+k+(top?' r'+d.rank+' rn':tier?' rn':'')+'" data-badge="'+k+'" data-tk="'+esc(r.key)+'" aria-label="'+
        esc(top?'Top '+d.of+' in sector, #'+d.rank:BNAMES[k])+'">'+(BICONS[k]||'')+(top?'<b>'+d.rank+'</b>':tier?'<b>'+tier+'</b>':'')+'</button>';
    }).join('');
    return h?'<span class="btb-bdgs">'+h+'</span>':'';
  }
  function rowHtml(r,ctx){
    var rk=rankOf(r),m=mk(r.grupo);
    return '<tr class="btb-row'+(rk&&rk<=3?' btb-top':'')+'" data-key="'+esc(r.key)+'">'+
      '<td class="btb-rank g-id">'+(rk==null?'&mdash;':rk)+'</td>'+
      '<td class="btb-asset st g-id"><div class="btb-aw"><i class="btb-dot" style="--c:'+m.c+'" title="'+esc(m.name)+'"></i><div><b class="bdg-nm">'+esc(r.name)+'</b><span class="btb-sub">'+esc(r.tk)+' &middot; '+esc(m.name)+'</span>'+badgeLine(r)+'</div></div></td>'+
      '<td class="r g-id"><span class="btb-n">'+(r.years==null?'&mdash;':r.years.toFixed(1)+'y')+'</span></td>'+
      '<td class="r g-id" data-c="count"><span class="btb-n">'+r.count+'</span><span class="btb-sub"'+(r.mcap!=null||r.rcap!=null?' title="Entry requires weekly RSI &le; '+r.threshold+(r.mcap!=null?' AND monthly RSI &le; '+r.mcap:'')+(r.rcap!=null?' AND RiskD1 &le; '+r.rcap.toFixed(2):'')+'"':'')+'>'+(ctx.so?'of '+r.total+' &middot; ':'')+'RSI &le; '+(r.threshold==null?'&mdash;':r.threshold)+(r.mcap!=null?' &middot; M&le;'+r.mcap:'')+(r.rcap!=null?' &middot; D1&le;'+r.rcap.toFixed(2):'')+'</span></td>'+
      HOR.map(function(y,i){var w=r['win'+y],wd=r['wd'+y];
        var lost=wd-r['wn'+y];
        return '<td class="r g-win'+(i===0?' gl':'')+'" data-c="win'+y+'" title="'+r['wn'+y]+' of '+wd+' completed '+y+'Y holds positive"><span class="btb-n '+wcls(w)+'">'+fmtWin(w)+'</span><span class="btb-sub">'+(wd?r['wn'+y]+'/'+wd:'0 closed')+'</span>'+
          (lost>0?'<button type="button" class="btb-lose-link" data-losers="'+y+'" data-lose-key="'+esc(r.key)+'" title="See this asset&#39;s '+lost+' losing '+y+'Y operation'+(lost>1?'s':'')+'">'+lost+' lost</button>':'')+'</td>';
      }).join('')+
      '<td class="g-ret gl btb-lg" aria-hidden="true"><div class="btb-led btb-led-l"><span>avg</span><span>med</span><span>/yr</span></div></td>'+
      HOR.map(function(y){return retCell(r,y);}).join('')+
      '<td class="r gl g-mae" data-c="mae"><span class="btb-n '+(r.mae==null?'na':(r.mae<0?'neg':''))+'" title="Average worst loss vs entry within the first year (completed operations)">'+fmtPct(r.mae)+'</span></td>'+
      '<td class="r g-edge" data-c="edge"><span class="btb-n '+tone(r.edge)+'" title="Median completed 1Y return minus the median 12-month return of any week in the same history">'+(r.edge==null?'&mdash;':(r.edge>0?'+':'')+r.edge.toFixed(1)+' pp')+'</span></td>'+
      '<td class="r gl g-conf" data-c="conf" title="95% Wilson lower bound of the 1Y win rate given '+r.hitD+' completed operations"><span class="btb-n '+(r.conf==null?'na':(r.conf>=50?'pos':'warn'))+'">'+(r.conf==null?'&mdash;':r.conf.toFixed(0)+'%')+'</span><span class="btb-sub">95% floor</span></td>'+
      '<td class="g-last" data-c="last"><span class="btb-n">'+(r.last?esc(r.last):'&mdash;')+'</span>'+(r.fresh?'<span class="btb-fresh" title="Most recent kept entry happened within the last 6 months">new</span>':'')+'</td>'+
      '<td class="g-last"><button class="bt-ico btb-open" type="button" data-bt="'+esc(r.key)+'"'+riskAttrs()+' title="Open the full RSI backtest report'+riskNote()+'" aria-label="Open RSI backtest report for '+esc(r.name)+'">'+ICON+'</button></td></tr>';
  }
  function retTitle(r,y){
    return 'Average '+y+'-year return '+fmtPct(r['avg'+y])+' &middot; median '+fmtPct(r['med'+y])+' &middot; per year '+
      (r['wd'+y]?fmtPY(r['py'+y])+' (mean of each completed operation&#39;s annualised return)':(r['rc'+y]?'open: no completed '+y+'Y hold yet':'no operation'))+' &middot; '+sample(r['rc'+y],r['wd'+y]);
  }
  /* Average return cell (ledger): three fixed slots, average, median and per year, labelled once per row by the
     gutter before 1Y; an open horizon (no completed hold) says so, so every cell keeps the same height */
  function retCell(r,y){
    var v=r['avg'+y],open=!r['wd'+y];
    return '<td class="r g-ret" data-c="avg'+y+'" title="'+retTitle(r,y)+'"><div class="btb-led"><span class="btb-led-avg btb-n '+tone(v)+'">'+fmtPct(v)+'</span>'+
      '<span class="btb-led-med '+tone(r['med'+y])+'">'+fmtPct(r['med'+y])+'</span>'+
      (open?'<span class="btb-led-py na">'+(r['rc'+y]?'open':'&mdash;')+'</span>':'<span class="btb-led-py '+tonePY(r['py'+y])+'">'+fmtPY(r['py'+y])+'</span>')+'</div></td>';
  }
  function retHeader(){
    var tog=[['avg','Total','The pills sort by the average total return'],['py','Per yr','The pills sort by the per-year return']].map(function(o){
      return '<button type="button" data-retmode="'+o[0]+'" class="'+(retMode===o[0]?'on':'')+'" title="'+o[2]+'">'+o[1]+'</button>';}).join('');
    return '<th colspan="6" class="grp gl g-ret"><i class="btb-gd"></i>Average return <small>avg &middot; median &middot; per year</small>'+
      '<span class="btb-rmode" role="group" aria-label="The horizon pills sort by">'+tog+'</span></th>';
  }
  function tableHtml(ctx){
    var RS=' rowspan="2"';
    var hp=function(y){return '<span class="btb-hp">'+y+'Y</span>';};
    var gh=function(cls,label,sub){return '<th colspan="5" class="grp gl '+cls+'"><i class="btb-gd"></i>'+label+' <small>'+sub+'</small></th>';};
    var head='<thead><tr>'+
        th('rank','#','g-id','Rank inside the active filters: 1Y win rate, then average 1Y/2Y/3Y returns',RS)+th('name','Asset','st g-id','',RS)+
        th('years','History','r g-id','Weekly history used by the backtest',RS)+th('count','Operations','r g-id','RSI buy-zone operations kept by the active setup',RS)+
        gh('g-win','Win rate','completed holds')+
        retHeader()+
        th('mae','Avg MAE 1Y','r gl g-mae','Average worst loss vs entry within the first year (completed operations)',RS)+
        th('edge','Med edge 1Y','r g-edge','Median completed 1Y return minus the median 12-month return of any week in the same history',RS)+
        th('conf','Confidence','r gl g-conf','95% Wilson lower bound of the 1Y win rate: punishes small samples',RS)+
        th('last','Last entry','g-last','Most recent kept entry; "new" = within the last 6 months',RS)+'<th class="g-last"'+RS+'></th>'+
      '</tr><tr>'+
        HOR.map(function(y,i){return th('win'+y,hp(y),'r g-win'+(i===0?' gl':''),'Sort by '+y+'Y win rate');}).join('')+
        '<th class="g-ret gl btb-lg" aria-hidden="true"></th>'+
        HOR.map(function(y){return th(retMode+y,hp(y),'r g-ret','Sort by the '+(retMode==='py'?'per-year':'average')+' '+y+'Y return');}).join('')+
      '</tr></thead>';
    var rows=visibleRows(ctx).map(function(r){return rowHtml(r,ctx);}).join('')||
      '<tr><td colspan="22" class="btb-empty">'+(ASSETS.length?'No asset matches the active filters.':'No backtest data available in this run.')+'</td></tr>';
    return '<div class="btb-twrap"><table class="btb-table">'+head+'<tbody>'+rows+'</tbody></table></div>';
  }
  /* ===== losing operations: the completed holds that closed at or below zero, under the active setup ===== */
  var ZCHIP={95:['P95','#ff6472'],90:['P90','#f5c34b'],0:['above P90','#94a2b8']};
  var riskCol=function(v){return v==null?'#5d6b80':PAL[Math.min(9,Math.max(0,Math.floor(Number(v.toFixed(2))*10)))];};
  /* The report opens with the tab's RiskD1 / RiskW1 levels in its Filter (zone, period and the rest stay in the tab) */
  function riskAttrs(){return (F.rd!=null?' data-bt-rd="'+F.rd+'"':'')+(F.rw!=null?' data-bt-rw="'+F.rw+'"':'');}
  function riskNote(){
    var l=[];if(F.rd!=null)l.push('RiskD1 &le; '+F.rd.toFixed(2));if(F.rw!=null)l.push('RiskW1 &le; '+F.rw.toFixed(2));
    return l.length?' with '+l.join(' and '):'';
  }
  function entryIndex(key,x){
    var es=((DATA[key]||{}).bt||{}).entries||[],i=es.indexOf(x);
    if(i<0)for(var k=0;k<es.length;k++){if(es[k].entry_date===x.entry_date){i=k;break;}}
    return i;
  }
  function loseSet(ctx,y,key){
    var out=[],closed=0;
    ctx.uni.forEach(function(r){
      if(key&&r.key!==key)return;
      r.ops.forEach(function(x){
        var v=x['return_'+y+'y'];
        if(!x['complete_'+y+'y']||v==null)return;
        closed++;
        if(v<=0)out.push({r:r,x:x,v:v});
      });
    });
    return {rows:out,closed:closed};
  }
  function loseSorted(rows,y){
    var k=LOSE.sort,c;
    if(k==='date')c=function(a,b){return String(b.x.entry_date).localeCompare(String(a.x.entry_date));};
    else if(k==='peak')c=function(a,b){return (b.x['max_return_'+y+'y']||0)-(a.x['max_return_'+y+'y']||0);};
    else if(k==='dip')c=function(a,b){return (a.x['mae_'+y+'y']||0)-(b.x['mae_'+y+'y']||0);};
    else c=function(a,b){return a.v-b.v;};
    return rows.slice().sort(function(a,b){return c(a,b)||a.r.name.localeCompare(b.r.name);});
  }
  function losersHtml(ctx){
    var y=LOSE.y,key=LOSE.key,asset=key?BY_KEY[key]:null;
    var data=loseSet(ctx,y,key),rows=data.rows,n=rows.length;
    var tabs=HOR.map(function(h){
      var d=loseSet(ctx,h,key),share=d.closed?100*d.rows.length/d.closed:null;
      return '<button type="button" class="btb-ltab'+(h===y?' on':'')+'" data-lose-y="'+h+'"'+(d.closed?'':' disabled')+'><b>'+h+'Y</b><span>'+d.rows.length+' of '+d.closed+'</span>'+
        (share==null?'':'<i style="--w:'+share.toFixed(1)+'%"></i>')+'</button>';
    }).join('');
    var mean=function(a){return a.length?a.reduce(function(s,v){return s+v;},0)/a.length:null;};
    var peaks=rows.map(function(o){return o.x['max_return_'+y+'y']||0;}),dips=rows.map(function(o){return o.x['mae_'+y+'y']||0;});
    var upFirst=peaks.filter(function(v){return v>=20;}).length;
    var ann=rows.map(function(o){return Math.pow(1+o.v/100,1/y)-1;});
    var stat=function(v,l,sub,cls){return '<div class="btb-lstat"><strong class="'+(cls||'')+'">'+v+'</strong><span>'+l+'</span>'+(sub?'<em>'+sub+'</em>':'')+'</div>';};
    var stats=n?(stat(n+'<small> / '+data.closed+'</small>','Losing operations',fmtPct(100*n/data.closed).replace('+','')+' of the completed '+y+'Y holds','neg')+
      stat(fmtPct(mean(rows.map(function(o){return o.v;}))),'Average close','median '+fmtPct(median(rows.map(function(o){return o.v;})))+' &middot; '+fmtPY(mean(ann)==null?null:mean(ann)*100)+'/yr','neg')+
      stat(fmtPct(mean(peaks)),'Average peak first','best point inside the '+y+'Y window &middot; '+upFirst+' were up &ge; 20%','pos')+
      stat(fmtPct(mean(dips)),'Average worst dip','lowest weekly low vs the average fill','neg')):'';
    /* losers by signal year, against the completed holds of each year */
    var byY={},cl={};
    ctx.uni.forEach(function(r){if(key&&r.key!==key)return;r.ops.forEach(function(x){
      if(!x['complete_'+y+'y']||x['return_'+y+'y']==null)return;
      var yr=Number(String(x.entry_date).slice(0,4));cl[yr]=(cl[yr]||0)+1;if(x['return_'+y+'y']<=0)byY[yr]=(byY[yr]||0)+1;});});
    var yrs=Object.keys(cl).map(Number).sort(function(a,b){return a-b;}),maxC=0;
    yrs.forEach(function(v){if(cl[v]>maxC)maxC=cl[v];});
    var chart=yrs.length>1?'<div class="btb-lchart"><div class="btb-lchart-h"><b>Losing share by signal year</b><span>bar = completed '+y+'Y holds &middot; red = losing</span></div><div class="btb-lbars">'+
      yrs.map(function(v){var c=cl[v],l=byY[v]||0;
        return '<span title="'+v+': '+l+' of '+c+' completed '+y+'Y holds closed at or below zero"><i style="height:'+Math.max(6,Math.round(100*c/maxC))+'%"><b style="height:'+(c?(100*l/c).toFixed(1):0)+'%"></b></i><em>'+(v%5===0||v===yrs[0]||v===yrs[yrs.length-1]?"&#39;"+String(v).slice(2):'')+'</em></span>';
      }).join('')+'</div></div>':'';
    var sortBtn=function(k,l){return '<button type="button" data-lsort="'+k+'" class="'+(LOSE.sort===k?'on':'')+'">'+l+'</button>';};
    var body=loseSorted(rows,y).map(function(o){
      var x=o.x,r=o.r,m=mk(r.grupo),z=x.zone==null?['no line','#5d6b80']:ZCHIP[x.zone];
      var path=HOR.filter(function(h){return h<y&&x['return_'+h+'y']!=null;}).map(function(h){
        var v=x['return_'+h+'y'];return '<span class="'+tone(v)+'">'+h+'Y '+fmtPct(v)+'</span>';}).join('');
      var nf=x._kept?x._kept.length:(x.scale_count||0)+1;
      var scaled=x._kept?x._kept.filter(Boolean).length+' of '+nf+' fills kept':nf+' fill'+(nf>1?'s':'');
      var sigOut=!!x._kept&&!x._kept[0];      /* the signal fill itself is outside the Risk level */
      return '<tr class="btb-lrow" data-key="'+esc(r.key)+'">'+
        '<td><div class="btb-aw"><i class="btb-dot" style="--c:'+m.c+'"></i><div><b>'+esc(r.name)+'</b><span class="btb-sub">'+esc(r.tk)+' &middot; '+esc(m.name)+'</span></div></div></td>'+
        '<td><span class="btb-n">'+esc(x.entry)+'</span><span class="btb-sub">RSI '+(x.rsi_w==null?'&mdash;':x.rsi_w)+(x.rsi_m!=null?' &middot; M '+x.rsi_m:'')+' &middot; '+scaled+'</span></td>'+
        '<td><span class="btb-lchip" style="--c:'+z[1]+'">'+z[0]+'</span><span class="btb-lrisk'+(sigOut?' out" title="The signal fill is outside the Risk level: this operation is measured from its later fills':'')+'"><i style="--c:'+riskCol(x.risk)+'">D1 '+(x.risk==null?'&mdash;':x.risk.toFixed(2))+'</i><i style="--c:'+riskCol(x.risk_w)+'">W1 '+(x.risk_w==null?'&mdash;':x.risk_w.toFixed(2))+'</i></span></td>'+
        '<td class="btb-lpath">'+(path||'<span class="na">&mdash;</span>')+'</td>'+
        '<td class="r"><span class="btb-n pos">'+fmtPct(x['max_return_'+y+'y'])+'</span><span class="btb-sub">'+esc(x['peak_month_'+y+'y']||'')+'</span></td>'+
        '<td class="r"><span class="btb-n neg">'+fmtPct(x['mae_'+y+'y'])+'</span><span class="btb-sub">worst dip</span></td>'+
        '<td class="r"><span class="btb-n '+tone(o.v)+'">'+fmtPct(o.v)+'</span><span class="btb-sub">'+esc(x['close_month_'+y+'y']||'')+' &middot; '+fmtPY((Math.pow(1+o.v/100,1/y)-1)*100)+'/yr</span></td>'+
        '<td><button class="bt-ico btb-open" type="button" data-bt="'+esc(r.key)+'" data-bt-entry="'+entryIndex(r.key,x)+'"'+riskAttrs()+' title="Open the RSI backtest report at this operation'+riskNote()+'" aria-label="Open the RSI backtest report of '+esc(r.name)+' at the '+esc(x.entry)+' operation">'+ICON+'</button></td></tr>';
    }).join('');
    return '<div class="btb-lhead"><div><div class="btb-eyebrow">Losing operations</div><h3>'+y+'-year holds that closed at or below zero</h3>'+
      '<p>Completed operations of the assets shown, under the active setup'+(asset?'':' &middot; '+(ctx.uni.length)+' assets')+'. Each row: where it started, how it went before the close and how it closed.</p></div>'+
      '<button type="button" class="btb-lclose" data-lose-close aria-label="Close">&times;</button></div>'+
      (asset?'<div class="btb-lscope"><span class="btb-achip" style="--c:'+mk(asset.grupo).c+'">'+esc(asset.name)+' &middot; '+esc(asset.tk)+'<button type="button" data-lose-all aria-label="Show every asset">&times;</button></span><span>one asset &middot; remove to see every asset shown</span></div>':'')+
      '<div class="btb-ltabs" role="tablist" aria-label="Holding period">'+tabs+'</div>'+
      (n?'<div class="btb-lstats">'+stats+'</div>'+chart+
        '<div class="btb-lsort">Sort by '+sortBtn('ret','worst close')+sortBtn('dip','worst dip')+sortBtn('peak','highest peak first')+sortBtn('date','newest')+'</div>'+
        '<div class="btb-ltwrap"><table class="btb-ltable"><thead><tr><th>Asset</th><th>Signal</th><th>Setup at the signal</th><th>Earlier holds</th><th class="r">Peak in '+y+'Y</th><th class="r">Worst dip</th><th class="r">Close at '+y+'Y</th><th></th></tr></thead><tbody>'+body+'</tbody></table></div>'
        :'<div class="btb-lempty">No completed '+y+'Y operation closed at or below zero under these filters.</div>')+
      '<div class="btb-foot">Peak and worst dip are measured inside the '+y+'-year window from the average fill (weekly highs and lows); the close is the weekly close '+y+' years after the last fill. Earlier holds are the same operation&#39;s shorter horizons. Prices are adjusted for dividends and splits.</div>';
  }
  function openLosers(y,key){
    LOSE.y=y;LOSE.key=key||null;LOSE.sort='ret';
    var dlg=board.querySelector('dialog.btb-lose');
    dlg.innerHTML=losersHtml(CTX);
    if(!dlg.open)dlg.showModal();
    dlg.scrollTop=0;
  }
  function refreshLosers(){var dlg=board.querySelector('dialog.btb-lose');if(dlg&&dlg.open)dlg.innerHTML=losersHtml(CTX);}
  var FOOT='<div class="btb-foot">Average and median include in-progress operations at their latest close, like the per-asset report&#39;s holding-period tiles; win rate and the 95% floor count completed holds only. DD zone looks at the signal week (Walk-Forward Historical lines, earlier weeks only); Risk looks at each fill, as the report&#39;s Filter; the period at the signal year. A row opens its asset&#39;s report with the same RiskD1 and RiskW1 levels. Prices are adjusted for dividends and splits.</div>';

  /* ================= render + events ================= */
  function syncPops(){
    Array.prototype.forEach.call(board.querySelectorAll('[data-pop]'),function(p){p.hidden=p.getAttribute('data-pop')!==openMenu;});
    Array.prototype.forEach.call(board.querySelectorAll('[data-pop-toggle]'),function(b){b.setAttribute('aria-expanded',String(b.getAttribute('data-pop-toggle')===openMenu));});
    var p=openMenu&&board.querySelector('[data-pop="'+openMenu+'"]');
    if(!p)return;
    if(openMenu==='btb-pop-assets'&&!p.firstChild&&CTX)p.innerHTML=assetListHtml(CTX);
    p.classList.remove('flip');
    if(window.innerWidth>760&&p.getBoundingClientRect().right>document.documentElement.clientWidth-8)p.classList.add('flip');
  }
  function filterAssetList(){
    var q=F.aq.trim().toLowerCase();
    Array.prototype.forEach.call(board.querySelectorAll('.btb-arow'),function(row){row.hidden=!!q&&(row.getAttribute('data-hay')||'').indexOf(q)===-1;});
  }
  /* recompute: false re-renders from the last computation (sorting, search) */
  function render(recompute){
    if(recompute!==false||!CTX){CTX=compute();RANK=CTX.rank;}
    var ctx=CTX;
    var al=board.querySelector('[data-alist]'),alTop=al?al.scrollTop:0;
    var host=board.querySelector('.btb-host');
    if(!host){board.innerHTML='<div class="btb-host"></div><dialog class="btb-lose" aria-label="Losing operations"></dialog>';host=board.querySelector('.btb-host');}
    host.innerHTML='<div class="btb-shell">'+headHtml()+setupBar(ctx)+kpisHtml(ctx)+
      '<div class="btb-filters" role="group" aria-label="Filter by market, evidence and confidence">'+pillsHtml()+gatesHtml(ctx)+'</div>'+
      tableHtml(ctx)+FOOT+'</div>';
    al=board.querySelector('[data-alist]');if(al)al.scrollTop=alTop;
    syncPops();
  }
  function renderTable(){
    var w=board.querySelector('.btb-twrap');
    if(!w||!CTX){render();return;}
    var x=w.scrollLeft;
    w.outerHTML=tableHtml(CTX);
    if(x){w=board.querySelector('.btb-twrap');if(w)w.scrollLeft=x;}
  }
  function renderRows(){
    var tb=board.querySelector('.btb-table tbody');
    if(!tb||!CTX){render();return;}
    tb.innerHTML=visibleRows(CTX).map(function(r){return rowHtml(r,CTX);}).join('')||
      '<tr><td colspan="22" class="btb-empty">No asset matches the active filters.</td></tr>';
  }
  function resetSetup(){F.zones={};F.rd=null;F.rw=null;F.years=null;F.minHist=0;F.assets={};F.groups={};F.badges={};F.bmode='any';F.aq='';lastYear=null;minClosed=0;minConf=0;}
  function clearOne(k){
    if(k==='zone')F.zones={};else if(k==='rd')F.rd=null;else if(k==='rw')F.rw=null;
    else if(k==='period'){F.years=null;lastYear=null;}else if(k==='hist')F.minHist=0;else if(k==='assets'){F.assets={};F.groups={};F.badges={};}
    else if(k==='ev')minClosed=0;else if(k==='cf')minConf=0;
  }
  function bind(){
    board.addEventListener('change',function(ev){
      var t=ev.target;
      if(t.id==='btb-y0'||t.id==='btb-y1'){
        var y0=+board.querySelector('#btb-y0').value,y1=+board.querySelector('#btb-y1').value;
        if(y0>y1){var tmp=y0;y0=y1;y1=tmp;}
        F.years=rangeSet(y0,y1);lastYear=null;render();
      }else if(t.hasAttribute('data-asset')){
        var k=t.getAttribute('data-asset');F.groups={};F.badges={};if(t.checked)F.assets[k]=true;else delete F.assets[k];render();
      }
    });
    board.addEventListener('input',function(ev){
      if(ev.target.hasAttribute('data-asset-q')){F.aq=ev.target.value;filterAssetList();}
    });
    board.addEventListener('click',function(ev){
      var t=ev.target,x;
      if(!t.closest)return;
      /* the losing-operations dialog */
      if(t.matches&&t.matches('dialog.btb-lose')){
        var bx=t.getBoundingClientRect();
        if(ev.clientX<bx.left||ev.clientX>bx.right||ev.clientY<bx.top||ev.clientY>bx.bottom)t.close();
        return;
      }
      if((x=t.closest('[data-losers]'))){openLosers(+x.getAttribute('data-losers'),x.getAttribute('data-lose-key'));return;}
      if((x=t.closest('[data-lose-y]'))){LOSE.y=+x.getAttribute('data-lose-y');refreshLosers();return;}
      if((x=t.closest('[data-lsort]'))){LOSE.sort=x.getAttribute('data-lsort');refreshLosers();return;}
      if(t.closest('[data-lose-all]')){LOSE.key=null;refreshLosers();return;}
      if(t.closest('[data-lose-close]')){board.querySelector('dialog.btb-lose').close();return;}
      if((x=t.closest('tr.btb-lrow'))){var o2=x.querySelector('.bt-ico');if(o2)o2.click();return;}
      if((x=t.closest('[data-retmode]'))){
        var m=x.getAttribute('data-retmode');
        if(m!==retMode){var hz=sortKey.replace(/^(avg|py)/,'');if(/^(avg|py)\d+$/.test(sortKey))sortKey=m+hz;retMode=m;}
        renderTable();return;
      }
      if((x=t.closest('[data-pop-toggle]'))){var id=x.getAttribute('data-pop-toggle');openMenu=openMenu===id?null:id;syncPops();return;}
      if((x=t.closest('[data-zone]'))){var z=+x.getAttribute('data-zone');if(F.zones[z])delete F.zones[z];else F.zones[z]=true;render();return;}
      if((x=t.closest('[data-rd]'))){var vd=x.getAttribute('data-rd');F.rd=vd===''?null:+vd;openMenu=null;render();return;}
      if((x=t.closest('[data-rw]'))){var vw=x.getAttribute('data-rw');F.rw=vw===''?null:+vw;openMenu=null;render();return;}
      if((x=t.closest('[data-hist]'))){F.minHist=+x.getAttribute('data-hist');openMenu=null;render();return;}
      if((x=t.closest('[data-ev]'))){minClosed=+x.getAttribute('data-ev')||0;render();return;}
      if((x=t.closest('[data-cf]'))){minConf=+x.getAttribute('data-cf')||0;render();return;}
      if((x=t.closest('[data-year]'))){
        var yy=+x.getAttribute('data-year'),set;
        if(ev.shiftKey&&lastYear!=null){                       /* Shift-click: the range from the last year clicked */
          set=F.years?Object.assign({},F.years):{};
          for(var k=Math.min(lastYear,yy);k<=Math.max(lastYear,yy);k++)set[k]=true;
        }else if(!F.years){set={};set[yy]=true;}                 /* from All: this year only */
        else{set=Object.assign({},F.years);if(set[yy])delete set[yy];else set[yy]=true;}
        F.years=normYears(set);lastYear=yy;render();return;
      }
      if((x=t.closest('[data-preset]'))){var p=PRESETS[+x.getAttribute('data-preset')];F.years=rangeSet(p[1],p[2]);lastYear=null;render();return;}
      if((x=t.closest('[data-group-sel]'))){var gk=x.getAttribute('data-group-sel');if(F.groups[gk])delete F.groups[gk];else F.groups[gk]=true;applyGroups();render();return;}
      if((x=t.closest('[data-badge-sel]'))){var bk=x.getAttribute('data-badge-sel');if(F.badges[bk])delete F.badges[bk];else F.badges[bk]=true;applyGroups();render();return;}
      if((x=t.closest('[data-bmode]'))){F.bmode=x.getAttribute('data-bmode');applyGroups();render();return;}
      if(t.closest('[data-asset-all]')){
        F.groups={};F.badges={};
        Array.prototype.forEach.call(board.querySelectorAll('.btb-arow:not([hidden]) input[data-asset]'),function(i){F.assets[i.getAttribute('data-asset')]=true;});
        render();return;
      }
      if(t.closest('[data-asset-clear]')){F.assets={};F.groups={};F.badges={};render();return;}
      if(t.closest('[data-reset]')){resetSetup();openMenu=null;render();return;}
      if((x=t.closest('[data-clear]'))){clearOne(x.getAttribute('data-clear'));render();return;}
      if((x=t.closest('[data-group]'))){
        var g=x.getAttribute('data-group')||'';
        if(!g)markets={};else if(markets[g])delete markets[g];else markets[g]=true;
        render();return;
      }
      if((x=t.closest('th[data-sort]'))){
        var key=x.getAttribute('data-sort');
        if(key===sortKey)sortDir=sortDir==='asc'?'desc':'asc';else{sortKey=key;sortDir=ASC_DEFAULT[key]?'asc':'desc';}
        renderTable();return;
      }
      if(t.closest('.btb-pop,.btb-ctl'))return;
      /* .bt-ico clicks are handled (and stopped) by the backtest modal's capture listener */
      var row=t.closest('tr.btb-row');
      if(row){var open=row.querySelector('.bt-ico');if(open)open.click();}
    });
    /* capture: the report's own capture listener stops the click on its icon, and the menu must close first */
    document.addEventListener('click',function(ev){
      if(openMenu&&!(ev.target.closest&&ev.target.closest('.btb-ctl'))){openMenu=null;syncPops();}
    },true);
    document.addEventListener('keydown',function(ev){if(ev.key==='Escape'&&openMenu){openMenu=null;syncPops();}});
  }

  function setActive(link){
    navLinks.forEach(function(item){item.classList.toggle('active',item===link);});
  }
  var rendered=false;
  function openBoard(){
    if(!rendered){readFlags();bind();render();rendered=true;}
    document.body.classList.remove('data-contract-open');
    document.body.classList.add('backtest-open');
    setActive(tab);
    if(search)search.setAttribute('placeholder','Search ticker, name, or market');
    renderRows();
    window.scrollTo({top:0,behavior:'smooth'});
  }
  function closeBoard(){
    if(!document.body.classList.contains('backtest-open'))return;
    document.body.classList.remove('backtest-open');
    if(openMenu){openMenu=null;syncPops();}
    /* The Data Contract handler may already have claimed the search box. */
    if(search&&!document.body.classList.contains('data-contract-open')){
      search.setAttribute('placeholder',normalPlaceholder);
    }
  }
  tab.addEventListener('click',function(ev){ev.preventDefault();openBoard();});
  mainLinks.forEach(function(link){link.addEventListener('click',closeBoard);});
  if(search)search.addEventListener('input',function(){
    if(rendered&&document.body.classList.contains('backtest-open'))renderRows();
  });
})();
"""


PROFITABILITY_CSS = r"""
/* ===== PROFITABILITY SCORE (Any week + Walk-Forward P90/P95 rankings; rendered from PROF_DATA) ===== */
.research-v2.profile-field-v3 .profit-board{max-width:1420px;margin:20px auto 0;padding:0 clamp(16px,3vw,34px)}
body.research-v2.profile-field-v3:not(.profit-open) .profit-board{display:none}
body.research-v2.profile-field-v3.profit-open .executive-board,
body.research-v2.profile-field-v3.profit-open .desk-highlights,
body.research-v2.profile-field-v3.profit-open .main,
body.research-v2.profile-field-v3.profit-open .footer{display:none!important}
body.research-v2.profile-field-v3.profit-open .profit-board{
  display:block;min-height:calc(100vh - var(--chrome-h,118px));padding-top:28px;padding-bottom:42px;
}
/* header: title, view description, the not-a-forecast notice, compact indicators and the methodology button */
.research-v2.profile-field-v3 .pfs-hero{position:relative;display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:14px 20px;padding:16px 22px 14px;border-bottom:1px solid var(--rm-line-soft)}
.research-v2.profile-field-v3 .pfs-hero h2{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin:0;color:var(--rm-text);font-size:1.6rem;font-weight:800;letter-spacing:-.01em;line-height:1.1}
.research-v2.profile-field-v3 .pfs-ver{padding:2px 7px;border:1px solid var(--rm-line);border-radius:6px;color:var(--rm-dim);font-family:var(--mono);font-size:.66rem;font-weight:700;letter-spacing:.03em;cursor:help}
.research-v2.profile-field-v3 .pfs-lede{max-width:660px;margin:6px 0 0;color:var(--rm-muted);font-size:.84rem;line-height:1.45}
.research-v2.profile-field-v3 .pfs-nf{display:inline-flex;align-items:center;gap:6px;margin:9px 0 0;padding:3px 10px;border:1px solid rgba(240,160,75,.38);border-radius:999px;background:rgba(240,160,75,.07);color:#f4b673;font-size:.7rem;font-weight:700;line-height:1.4;cursor:help}
.research-v2.profile-field-v3 .pfs-kpis{display:flex;gap:1px;overflow:hidden;border:1px solid var(--rm-line-soft);border-radius:10px;background:var(--rm-line-soft)}
.research-v2.profile-field-v3 .pfs-kpi{min-width:128px;max-width:200px;padding:9px 14px;background:#0d151d;cursor:help}
.research-v2.profile-field-v3 .pfs-kpi strong{display:block;color:var(--rm-text);font-family:var(--mono);font-size:1.3rem;font-weight:800;line-height:1}
.research-v2.profile-field-v3 .pfs-kpi.is-info strong{color:var(--rm-cyan)}
.research-v2.profile-field-v3 .pfs-kpi.is-ok strong{color:var(--rm-green)}
.research-v2.profile-field-v3 .pfs-kpi span{display:block;margin-top:6px;color:var(--rm-muted);font-size:.64rem;font-weight:800;letter-spacing:.04em;line-height:1.3;text-transform:uppercase}
.research-v2.profile-field-v3 .pfs-kpi em{display:block;margin-top:3px;color:var(--rm-dim);font-size:.66rem;font-style:normal;font-weight:700;line-height:1.3}
.research-v2.profile-field-v3 .pfs-info{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--rm-line);border-radius:9px;background:rgba(67,215,232,.06);color:var(--rm-cyan);cursor:pointer;font-size:.74rem;font-weight:800;padding:8px 12px;white-space:nowrap}
.research-v2.profile-field-v3 .pfs-info:hover{border-color:rgba(67,215,232,.5);background:rgba(67,215,232,.13)}
.research-v2.profile-field-v3 .pfs-info b{display:inline-grid;place-items:center;width:16px;height:16px;border:1.5px solid currentColor;border-radius:50%;font-family:Georgia,serif;font-size:.66rem;font-style:italic;line-height:1}
.research-v2.profile-field-v3 .pfs-meta{display:flex;flex-wrap:wrap;align-items:center;gap:4px 20px;padding:8px 22px;border-bottom:1px solid var(--rm-line-soft);background:rgba(7,9,11,.2);color:var(--rm-muted);font-size:.72rem}
.research-v2.profile-field-v3 .pfs-meta>span{cursor:help}
.research-v2.profile-field-v3 .pfs-meta i{margin-right:7px;color:var(--rm-dim);font-family:var(--mono);font-size:.62rem;font-style:normal;font-weight:800;letter-spacing:.06em;text-transform:uppercase}
.research-v2.profile-field-v3 .pfs-meta b{color:var(--rm-text);font-family:var(--mono);font-size:.72rem}
/* controls: one row of labelled segments of the same height */
.research-v2.profile-field-v3 .pfs-bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;padding:10px 22px}
.research-v2.profile-field-v3 .pfs-seg{display:inline-flex;align-items:center;gap:2px;height:36px;padding:3px;border:1px solid var(--rm-line);border-radius:10px;background:#0b131a;box-sizing:border-box}
.research-v2.profile-field-v3 .pfs-seg>span{padding:0 6px 0 5px;color:var(--rm-dim);font-family:var(--mono);font-size:.64rem;font-weight:800;letter-spacing:.06em;text-transform:uppercase}
.research-v2.profile-field-v3 .pfs-seg button{height:100%;border:0;border-radius:7px;background:transparent;color:var(--rm-muted);cursor:pointer;font-size:.74rem;font-weight:800;padding:0 9px}
.research-v2.profile-field-v3 .pfs-seg button:hover{color:var(--rm-text)}
.research-v2.profile-field-v3 .pfs-seg button.on{background:rgba(67,215,232,.15);color:var(--rm-cyan);box-shadow:inset 0 0 0 1px rgba(67,215,232,.3)}
.research-v2.profile-field-v3 .pfs-sector{height:100%;max-width:190px;border:0;border-radius:7px;background:transparent;color:var(--rm-text);font-size:.74rem;font-weight:700;padding:0 6px;cursor:pointer}
.research-v2.profile-field-v3 .pfs-sector option{background:#0c151c;color:#edf4f6}
/* filters: aligned rows (label, chips, action) */
.research-v2.profile-field-v3 .pfs-filters{display:grid;gap:8px;padding:10px 22px 0;border-top:1px solid var(--rm-line-soft)}
.research-v2.profile-field-v3 .pfs-chips{display:grid;grid-template-columns:168px minmax(0,1fr) auto;grid-template-areas:"l c m";align-items:start;gap:6px 10px}
.research-v2.profile-field-v3 .pfs-chips>b{grid-area:l;padding-top:8px;color:var(--rm-dim);font-family:var(--mono);font-size:.64rem;font-weight:800;letter-spacing:.06em;text-transform:uppercase}
.research-v2.profile-field-v3 .pfs-chips>b small{display:block;margin-top:2px;color:var(--rm-cyan);font-size:.62rem;letter-spacing:.04em;text-transform:none}
.research-v2.profile-field-v3 .pfs-cl{grid-area:c;display:flex;flex-wrap:wrap;gap:6px}
.research-v2.profile-field-v3 .pfs-fbtn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--rm-line);border-radius:999px;background:transparent;color:var(--rm-muted);cursor:pointer;font-size:.7rem;font-weight:800;padding:6px 12px;line-height:1.2}
.research-v2.profile-field-v3 .pfs-fbtn .fc{color:var(--rm-dim);font-family:var(--mono)}
.research-v2.profile-field-v3 .pfs-fbtn:hover{border-color:rgba(67,215,232,.45);color:var(--rm-text)}
.research-v2.profile-field-v3 .pfs-fbtn.on{border-color:rgba(67,215,232,.75);background:rgba(67,215,232,.16);color:var(--rm-cyan)}
.research-v2.profile-field-v3 .pfs-fbtn.on .fc{color:var(--rm-cyan)}
.research-v2.profile-field-v3 .pfs-fbtn[disabled]{opacity:.45;cursor:default}
/* badge chips take their badge's color; the state shows in the background, the border and a glyph (not color alone) */
.research-v2.profile-field-v3 .pfs-bchip{--c:156,171,185;border-color:rgba(var(--c),.34);background:rgba(var(--c),.045);color:rgb(var(--c))}
.research-v2.profile-field-v3 .pfs-bchip .fc{color:rgba(var(--c),.78)}
.research-v2.profile-field-v3 .pfs-bchip:hover{border-color:rgba(var(--c),.62);color:rgb(var(--c))}
.research-v2.profile-field-v3 .pfs-gl{display:inline-grid;place-items:center;width:12px;font-size:.72rem;font-style:normal;line-height:1}
.research-v2.profile-field-v3 .pfs-gl:empty::before{content:"";width:7px;height:7px;border-radius:50%;background:rgb(var(--c))}
.research-v2.profile-field-v3 .pfs-bchip.req{border-color:rgba(var(--c),.8);background:rgba(var(--c),.18);color:#f4f8fb}
.research-v2.profile-field-v3 .pfs-bchip.req .pfs-gl{color:rgb(var(--c))}
.research-v2.profile-field-v3 .pfs-bchip.req .fc{color:rgba(244,248,251,.78)}
.research-v2.profile-field-v3 .pfs-bchip.exc{border-style:dashed;border-color:rgba(var(--c),.62);background:#0b1117;color:rgba(var(--c),.82);text-decoration:line-through}
.research-v2.profile-field-v3 .pfs-bchip.c-elite{--c:255,213,107}
.research-v2.profile-field-v3 .pfs-bchip.c-highly_profitable,.research-v2.profile-field-v3 .pfs-bchip.c-low_risk{--c:53,208,143}
.research-v2.profile-field-v3 .pfs-bchip.c-highly_consistent{--c:111,168,255}
.research-v2.profile-field-v3 .pfs-bchip.c-low_profitability,.research-v2.profile-field-v3 .pfs-bchip.c-high_risk{--c:240,111,104}
.research-v2.profile-field-v3 .pfs-bchip.c-xloss,.research-v2.profile-field-v3 .pfs-bchip.c-prolonged_p95{--c:255,100,114}
.research-v2.profile-field-v3 .pfs-bchip.c-fast_recovery,.research-v2.profile-field-v3 .pfs-bchip.c-fast_exit{--c:180,154,250}
.research-v2.profile-field-v3 .pfs-bchip.c-efficient_timing{--c:241,188,75}
.research-v2.profile-field-v3 .pfs-bchip.c-dq{--c:240,160,75}
.research-v2.profile-field-v3 .pfs-morebtn{grid-area:m;display:inline-flex;align-items:center;gap:6px;border:1px solid var(--rm-line);border-radius:9px;background:#0b131a;color:var(--rm-muted);cursor:pointer;font-size:.72rem;font-weight:800;padding:6px 11px;white-space:nowrap}
.research-v2.profile-field-v3 .pfs-morebtn:hover,.research-v2.profile-field-v3 .pfs-morebtn[aria-expanded="true"]{border-color:rgba(67,215,232,.5);color:var(--rm-text)}
.research-v2.profile-field-v3 .pfs-morebtn b{color:var(--rm-cyan);font-family:var(--mono)}
.research-v2.profile-field-v3 .pfs-morebtn b:empty{display:none}
.research-v2.profile-field-v3 .pfs-morebtn::after{content:"\25be";color:var(--rm-dim)}
.research-v2.profile-field-v3 .pfs-morebtn[aria-expanded="true"]::after{content:"\25b4"}
.research-v2.profile-field-v3 .pfs-more{border:1px solid var(--rm-line-soft);border-radius:var(--radius-sm);background:rgba(7,9,11,.22)}
.research-v2.profile-field-v3 .pfs-more[hidden]{display:none}
.research-v2.profile-field-v3 .pfs-mins{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:10px 14px;padding:12px}
.research-v2.profile-field-v3 .pfs-mins label{display:grid;gap:4px;color:var(--rm-dim);font-size:.68rem;font-weight:800}
.research-v2.profile-field-v3 .pfs-mins input,.research-v2.profile-field-v3 .pfs-mins select{width:100%;border:1px solid var(--rm-line);border-radius:8px;background:#0c151c;color:var(--rm-text);font-family:var(--mono);font-size:.76rem;padding:6px 8px}
.research-v2.profile-field-v3 .pfs-readout{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:10px 22px 0;color:var(--rm-muted);font-size:.74rem}
.research-v2.profile-field-v3 .pfs-readout b{color:var(--rm-text)}
.research-v2.profile-field-v3 .pfs-clear{border:1px solid var(--rm-line);border-radius:999px;background:transparent;color:var(--rm-muted);cursor:pointer;font-size:.68rem;font-weight:800;padding:4px 10px}
.research-v2.profile-field-v3 .pfs-clear:hover{color:var(--rm-text);border-color:rgba(67,215,232,.45)}
.research-v2.profile-field-v3 .pfs-table.is-hist{min-width:640px}
.research-v2.profile-field-v3 .pfs-table.is-entry{min-width:740px}
.research-v2.profile-field-v3 .pfs-table.is-entry.is-cmp{min-width:700px}
.research-v2.profile-field-v3 .pfs-clear:disabled{opacity:.48;cursor:default}
.research-v2.profile-field-v3 .pfs-table.is-entry .pfs-unmeasured{font-size:.75rem;font-weight:600;line-height:1.35;color:var(--rm-muted);white-space:normal}
.research-v2.profile-field-v3 .pfs-readout{padding-bottom:10px}
.research-v2.profile-field-v3 .pfs-market th{padding:10px;text-align:left;color:var(--rm-text);background:var(--rm-surface-2)}
.research-v2.profile-field-v3 .pfs-market small{margin-left:8px;color:var(--rm-muted);font-weight:500}
.pfs-sector-wrap,.pfs-profile-list{display:flex;gap:7px;flex-wrap:wrap}
.pfs-extra{padding:2px 4px;border:0;background:transparent;color:var(--rm-muted);font:inherit;cursor:pointer}
/* Both Markets: the asset's market and local currency */
.research-v2.profile-field-v3 .pfs-asset .pfs-mkt{display:inline-block;max-width:none;margin-left:6px;padding:0 5px;border:1px solid var(--rm-line);border-radius:5px;color:var(--rm-muted);font-family:var(--mono);font-size:.62rem;font-weight:800;letter-spacing:.03em;line-height:1.5;vertical-align:middle;cursor:help}
/* Entry Performance: one value per column, as in Historical Profitability */
.research-v2.profile-field-v3 .pfs-of{color:var(--rm-dim);font-size:.74rem;font-weight:600}
.research-v2.profile-field-v3 .pfs-meter{display:inline-flex;align-items:center;gap:2px;margin-left:7px;vertical-align:-1px;cursor:help}
.research-v2.profile-field-v3 .pfs-meter i{display:block;width:5px;height:11px;border:1px solid currentColor;border-radius:2px;opacity:.85}
.research-v2.profile-field-v3 .pfs-meter.l1{color:#e0905a}
.research-v2.profile-field-v3 .pfs-meter.l2{color:var(--rm-yellow)}
.research-v2.profile-field-v3 .pfs-meter.l3{color:var(--rm-cyan)}
.research-v2.profile-field-v3 .pfs-meter.l1 i:nth-child(-n+1),.research-v2.profile-field-v3 .pfs-meter.l2 i:nth-child(-n+2),.research-v2.profile-field-v3 .pfs-meter.l3 i{background:currentColor}
.research-v2.profile-field-v3 .pfs-mk{display:inline-block;margin-left:6px;padding:0 5px;border:1px dashed;border-radius:5px;font-family:var(--mono);font-size:.62rem;font-weight:800;line-height:1.5;vertical-align:1px;white-space:nowrap;cursor:help}
.research-v2.profile-field-v3 .pfs-mk.xl{color:var(--rm-red);border-color:rgba(240,111,104,.55)}
.research-v2.profile-field-v3 .pfs-mk.path{color:var(--rm-yellow);border-color:rgba(241,188,75,.45)}
.research-v2.profile-field-v3 .pfs-table.is-entry .btb-sub .pfs-meter{margin-left:4px;vertical-align:-2px}
.research-v2.profile-field-v3 .pfs-table.is-entry .btb-sub .pfs-tag{display:inline-block;margin:0 0 0 5px}
.research-v2.profile-field-v3 .pfs-table .pfs-badge{padding:0 7px;line-height:1.3}
/* 1.2.0: provisional badges (Prov.), Eligible only, and why a zone has no badge */
.pfs-badge .pfs-prov{margin-left:3px;padding-left:5px;border-left:1px solid currentColor;font-family:var(--mono);font-size:.62rem;font-weight:800;letter-spacing:.02em;opacity:.9}
.research-v2.profile-field-v3 .pfs-legend .pfs-prov-key{display:inline-block;margin:0 4px 0 0;padding:0 6px;border:1px solid var(--rm-line);border-left-width:1px;border-radius:999px;color:var(--rm-muted);font-family:var(--mono);font-size:.62rem;font-weight:800}
.research-v2.profile-field-v3 .pfs-table .pfs-badge.is-dim{opacity:.38}
.research-v2.profile-field-v3 .pfs-cls{display:inline-block;padding:1px 8px;border-radius:999px;font-size:.66rem;font-weight:700;line-height:1.35;white-space:nowrap;cursor:help}
.research-v2.profile-field-v3 .pfs-cls.nm{border:1px dashed rgba(156,171,185,.45);color:var(--rm-muted)}
.research-v2.profile-field-v3 .pfs-cls.dq{border:1px solid rgba(240,160,75,.55);background:rgba(240,160,75,.08);color:#f0a04b}
.research-v2.profile-field-v3 .pfs-cls.ins{border:1px dotted rgba(156,171,185,.4);color:var(--rm-dim)}
.research-v2.profile-field-v3 .pfs-cls.out{border:1px solid rgba(240,111,104,.35);color:var(--rm-red)}
.research-v2.profile-field-v3 .pfs-bchip .fp{color:rgba(var(--c),.62);font-family:var(--mono);font-size:.64rem;font-weight:700}
.research-v2.profile-field-v3 .pfs-bchip.req .fp{color:rgba(244,248,251,.62)}
.research-v2.profile-field-v3 .pfs-eonly{border-style:dashed}
.research-v2.profile-field-v3 .pfs-eonly.on{border-style:solid;border-color:rgba(67,215,232,.75);background:rgba(67,215,232,.16);color:var(--rm-cyan)}
.research-v2.profile-field-v3 .pfs-eonly .pfs-gl:empty::before{background:transparent;border:1px solid currentColor;width:8px;height:8px;border-radius:2px}
.pfs-tierlbl{display:inline-block;margin-right:6px;padding:0 6px;border:1px solid var(--fd-line,#263241);border-radius:5px;color:var(--fd-muted,#9cabb9);font:700 .66rem var(--mono)}
.pfs-tierlbl.prov{border-style:dashed}
.pfs-state.dq{color:#f0a04b;border-color:#f0a04b66}
.research-v2.profile-field-v3 .pfs-table.is-entry .btb-num.warn{font-family:inherit;font-size:.72rem}
.research-v2.profile-field-v3 .pfs-table.is-entry td.pfs-nw{white-space:nowrap}
.research-v2.profile-field-v3 .pfs-table.is-entry td.pfs-asset{min-width:150px}
.research-v2.profile-field-v3 .pfs-table.is-entry.is-cmp .btb-sub,.research-v2.profile-field-v3 .pfs-table.is-entry.is-cmp .pfs-why .pfs-reason{white-space:normal}
.research-v2.profile-field-v3 .pfs-legend{display:flex;flex-wrap:wrap;align-items:center;gap:6px 18px;padding:7px 22px 0;color:var(--rm-dim);font-size:.68rem;font-weight:700}
.research-v2.profile-field-v3 .pfs-legend:empty{display:none}
.research-v2.profile-field-v3 .pfs-legend b{margin-right:6px;color:var(--rm-muted);font-family:var(--mono);font-size:.64rem;letter-spacing:.06em;text-transform:uppercase}
.research-v2.profile-field-v3 .pfs-legend .pfs-meter{margin:0 6px 0 0}
.research-v2.profile-field-v3 .pfs-legend .pfs-mk{margin:0 4px 0 0}
.research-v2.profile-field-v3 .pfs-legend .pfs-tag{margin-right:4px}
.research-v2.profile-field-v3 .pfs-table tr.pfs-band td{padding:5px 12px;background:rgba(255,255,255,.025);color:var(--rm-muted);font-family:var(--mono);font-size:.62rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase}
.research-v2.profile-field-v3 .pfs-table tr.pfs-band td em{margin-left:8px;color:var(--rm-dim);font-style:normal}
.research-v2.profile-field-v3 .pfs-table tr.pfs-band[data-band="2"] td{color:#f4bd85}
.research-v2.profile-field-v3 .pfs-table thead th.pfs-zh{text-align:center;color:var(--rm-text);letter-spacing:.04em}
.research-v2.profile-field-v3 .pfs-table th,.research-v2.profile-field-v3 .pfs-table td{padding-left:9px;padding-right:9px;vertical-align:middle}
.research-v2.profile-field-v3 .pfs-table th[data-sort]{cursor:pointer;user-select:none;white-space:nowrap}
.research-v2.profile-field-v3 .pfs-table th[data-sort]:hover{color:var(--rm-text)}
.research-v2.profile-field-v3 .pfs-table th.is-desc::after{content:" \2193";color:var(--rm-cyan)}
.research-v2.profile-field-v3 .pfs-table th.is-asc::after{content:" \2191";color:var(--rm-cyan)}
.research-v2.profile-field-v3 .pfs-table th.grp{border-left:1px solid var(--rm-line-soft)}
.research-v2.profile-field-v3 .pfs-table td.grp{border-left:1px solid var(--rm-line-soft)}
.research-v2.profile-field-v3 .pfs-row{cursor:pointer}
.research-v2.profile-field-v3 .pfs-row:hover td{background:rgba(67,215,232,.035)}
.research-v2.profile-field-v3 .pfs-row.is-out td{opacity:.72}
.research-v2.profile-field-v3 .pfs-rank{font-family:var(--mono);font-size:.82rem;font-weight:800;color:var(--rm-dim);white-space:nowrap}
.research-v2.profile-field-v3 .pfs-asset{min-width:170px}
.research-v2.profile-field-v3 .pfs-asset b{display:block;color:var(--rm-text);font-family:var(--mono);font-size:.84rem}
.research-v2.profile-field-v3 .pfs-asset span{display:block;max-width:200px;overflow:hidden;color:var(--rm-muted);font-size:.72rem;text-overflow:ellipsis;white-space:nowrap}
.research-v2.profile-field-v3 .pfs-score{display:grid;gap:4px;min-width:84px}
.research-v2.profile-field-v3 .pfs-score strong{font-family:var(--mono);font-size:1rem;font-weight:800;color:var(--rm-text)}
.research-v2.profile-field-v3 .pfs-score.hi strong{color:var(--rm-green)}
.research-v2.profile-field-v3 .pfs-score.lo strong{color:var(--rm-red)}
.research-v2.profile-field-v3 .pfs-score i{display:block;height:4px;border-radius:3px;background:rgba(255,255,255,.07);overflow:hidden}
.research-v2.profile-field-v3 .pfs-score i::before{content:"";display:block;height:100%;width:var(--w,0%);background:var(--c,var(--rm-cyan));border-radius:3px}
.research-v2.profile-field-v3 .pfs-score.na strong{color:var(--rm-dim);font-weight:600}
.research-v2.profile-field-v3 .pfs-tag{display:inline-block;width:max-content;padding:1px 6px;border-radius:5px;border:1px solid var(--rm-line);color:var(--rm-dim);font-family:var(--mono);font-size:.62rem;font-weight:800;white-space:nowrap}
.research-v2.profile-field-v3 .pfs-tag.prov{color:var(--rm-yellow);border-color:rgba(241,188,75,.4)}
.research-v2.profile-field-v3 .pfs-tag.part{color:var(--rm-blue);border-color:rgba(111,168,255,.4)}
.research-v2.profile-field-v3 .pfs-tag.info{color:var(--rm-cyan);border-color:rgba(67,215,232,.35)}
.research-v2.profile-field-v3 .pfs-tag.out{color:var(--rm-red);border-color:rgba(240,111,104,.4)}
/* Classification: one badge under the other, no minimum width */
.research-v2.profile-field-v3 .pfs-badges{display:flex;flex-direction:column;align-items:flex-start;gap:2px}
.pfs-badge{display:inline-flex;align-items:center;gap:4px;padding:3px 8px;border-radius:999px;border:1px solid;font-size:.66rem;font-weight:800;white-space:nowrap;line-height:1.3}
.pfs-badge small{font-family:var(--mono);font-size:.62rem;opacity:.85}
.pfs-badge.elite{color:#ffd56b;border-color:rgba(255,213,107,.5);background:linear-gradient(90deg,rgba(255,213,107,.16),rgba(67,215,232,.10))}
.pfs-badge.highly_profitable{color:#35d08f;border-color:rgba(53,208,143,.45);background:rgba(53,208,143,.10)}
.pfs-badge.highly_consistent{color:#6fa8ff;border-color:rgba(111,168,255,.45);background:rgba(111,168,255,.10)}
.pfs-badge.low_risk{color:#35d08f;border-color:rgba(53,208,143,.45);background:rgba(53,208,143,.10)}
.pfs-badge.fast_recovery,.pfs-badge.fast_exit{color:#b49afa;border-color:rgba(180,154,250,.45);background:rgba(180,154,250,.10)}
.pfs-badge.efficient_timing{color:#f1bc4b;border-color:rgba(241,188,75,.45);background:rgba(241,188,75,.10)}
.pfs-badge.high_risk,.pfs-badge.prolonged_p95{color:#f06f68;border-color:rgba(240,111,104,.5);background:rgba(240,111,104,.10)}
.pfs-badge.low_profitability{color:#f06f68;border-color:rgba(240,111,104,.5);background:rgba(240,111,104,.10)}
.pfs-badge.alert{color:#f06f68;border-color:rgba(240,111,104,.5);border-style:dashed;background:transparent}
.research-v2.profile-field-v3 .pfs-open{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;padding:0;border:1px solid var(--rm-line);border-radius:8px;background:rgba(67,215,232,.06);color:var(--rm-cyan);cursor:pointer}
.research-v2.profile-field-v3 .pfs-open svg{width:16px;height:16px}
.research-v2.profile-field-v3 .pfs-open:hover{border-color:rgba(67,215,232,.5);background:rgba(67,215,232,.14)}
.research-v2.profile-field-v3 .pfs-empty{padding:30px;text-align:center;color:var(--rm-muted)}
/* methodology dialog (header button) */
.pfs-modal.pfs-mmodal{width:min(640px,94vw)}
.pfs-mmodal .fd-title .nm{font-size:1.05rem}
.research-v2.profile-field-v3 .pfs-method-body{display:grid;gap:14px;padding:16px 20px 18px;color:var(--rm-muted);font-size:.85rem;line-height:1.5}
.pfs-rules{margin:0}.pfs-rules dt{margin-top:8px;color:var(--fd-text);font-weight:700}.pfs-rules dd{margin:0}
.pfs-modal summary{color:var(--fd-cyan);cursor:pointer;font-size:.82rem;font-weight:700}
.pfs-summary,.pfs-technical{grid-column:1/-1;min-width:0;padding:12px}
.pfs-summary h3{margin:0;font-size:1.15rem}.pfs-summary p,.pfs-summary small{color:var(--fd-muted)}
.pfs-summary dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:12px;margin:14px 0;padding:12px 0;border-block:1px solid var(--fd-line)}
.pfs-summary dt{color:var(--fd-muted);font-size:.8rem}.pfs-summary dd{margin:4px 0;color:var(--fd-text);font:700 1.35rem var(--mono);font-variant-numeric:tabular-nums}
.pfs-summary .pfs-profile-list{margin-top:8px}.pfs-technical .fd-box{margin-top:12px}
.research-v2.profile-field-v3 .pfs-method-body h4{margin:6px 0 4px;color:var(--rm-text);font-size:.76rem}
.research-v2.profile-field-v3 .pfs-method-body code{color:var(--rm-text);font-family:var(--mono);font-size:.74rem}
.research-v2.profile-field-v3 .pfs-method-body ul{margin:0;padding-left:18px}
.research-v2.profile-field-v3 .pfs-why{color:var(--rm-dim)}
.research-v2.profile-field-v3 .pfs-reason{display:inline-block;padding:3px 9px;border:1px dashed var(--rm-line);border-radius:7px;color:var(--rm-muted);font-size:.7rem;font-weight:700;white-space:nowrap;cursor:help}
.research-v2.profile-field-v3 .pfs-reason.info{color:var(--rm-cyan);border-color:rgba(67,215,232,.35)}
.research-v2.profile-field-v3 .pfs-reason.data{color:#f0a04b;border-color:rgba(240,160,75,.55)}
.research-v2.profile-field-v3 .pfs-reason.crit{color:var(--rm-red);border-color:rgba(240,111,104,.5)}
.research-v2.profile-field-v3 .pfs-reason.out{color:var(--rm-red);border-color:rgba(240,111,104,.35);border-style:solid}
.research-v2.profile-field-v3 .pfs-tag.elig{color:var(--rm-cyan);border-color:rgba(67,215,232,.35)}
.research-v2.profile-field-v3 .pfs-tag.small{color:#e0905a;border-color:rgba(224,144,90,.4)}
/* data-quality flags are amber; critical data stays red */
.research-v2.profile-field-v3 .pfs-tag.data{color:#f0a04b;border-color:rgba(240,160,75,.55);background:rgba(240,160,75,.08)}
.research-v2.profile-field-v3 .pfs-tag.crit{color:var(--rm-red);border-color:rgba(240,111,104,.55);background:rgba(240,111,104,.08)}
.research-v2.profile-field-v3 .pfs-tag.warn{color:var(--rm-yellow);border-color:rgba(241,188,75,.4)}
.research-v2.profile-field-v3 td>.pfs-tag{display:block;margin-top:3px}
.research-v2.profile-field-v3 .pfs-asset .pfs-tag{display:inline-block;max-width:none;margin:3px 4px 0 0;font-size:.62rem}
.research-v2.profile-field-v3 .btb-num.flag{opacity:.62;text-decoration:underline dotted rgba(240,160,75,.85);text-underline-offset:3px}
.research-v2.profile-field-v3 .pfs-risk{margin-left:5px;color:var(--rm-red);cursor:help;font-size:.8rem}
.research-v2.profile-field-v3 .pfs-note{color:var(--rm-dim);font-size:.7rem;border:1px dashed var(--rm-line);border-radius:999px;padding:3px 9px;cursor:help}
.research-v2.profile-field-v3 .pfs-error{margin:22px;padding:14px;border:1px solid rgba(240,111,104,.4);border-radius:var(--radius-sm);color:#ffd0d5;background:rgba(240,111,104,.07)}
/* details dialog: the Fundamentals dialog's look (fd-* classes are shared) */
.pfs-modal{
  --fd-line:rgba(155,187,216,.13);--fd-text:#e8edf5;--fd-muted:#a8b7ca;--fd-dim:#8597b0;--fd-gold:#e9b949;
  --fd-red:#ff6472;--fd-green:#2ee6a6;--fd-cyan:#26d0e8;--fd-blue:#7aa2ff;--fd-yellow:#ffca46;
  margin:auto;inset:0;position:fixed;width:min(820px,96vw);max-width:none;max-height:94vh;max-height:94dvh;padding:0;
  border:0;border-radius:17px;background:#070d14;color:var(--fd-text);overflow:auto;overscroll-behavior:contain;
  font-family:Inter,"Segoe UI",sans-serif;scrollbar-width:thin;scrollbar-color:#32414d transparent
}
body:has(.pfs-modal[open]){overflow:hidden}
.pfs-modal::backdrop{background:rgba(4,7,11,.66);backdrop-filter:blur(4px)}
.pfs-modal .fd-kicker{color:var(--fd-cyan)}
.pfs-modal .fd-title .tk{color:var(--fd-cyan);background:#26d0e818}
.pfs-acts{display:flex;flex-wrap:wrap;gap:6px}
.pfs-act{border:1px solid var(--fd-line);border-radius:8px;background:#26d0e80d;color:var(--fd-cyan);cursor:pointer;font-size:.74rem;font-weight:800;padding:6px 10px}
.pfs-act:hover{border-color:#26d0e866}
.pfs-big{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.pfs-big strong{font:800 2rem/1 var(--mono);color:#fff}
.pfs-big span{color:var(--fd-muted);font-size:.8rem}
.pfs-modal .fd-table{min-width:680px}
.pfs-modal .fd-table td.v{text-align:right}
.pfs-modal .fd-table th.r{text-align:right}
.pfs-modal .fd-table tr.tot td{border-top:1px solid var(--fd-line);color:#fff;font-weight:800}
.pfs-modal .pos{color:var(--fd-green)}
.pfs-modal .neg{color:var(--fd-red)}
.pfs-state{display:inline-block;min-width:92px;padding:2px 7px;border-radius:6px;border:1px solid;font:800 .66rem var(--mono);text-align:center;text-transform:uppercase}
.pfs-state.pass{color:var(--fd-green);border-color:#2ee6a655;background:#2ee6a610}
.pfs-state.fail{color:var(--fd-muted);border-color:#8597b055}
.pfs-state.na{color:var(--fd-dim);border-color:#8597b033;border-style:dashed}
.pfs-checks{margin:4px 0 0;padding:0;list-style:none;display:grid;gap:3px;font-size:.76rem;color:#c9d4e2}
.pfs-checks li b{font-family:var(--mono)}
.pfs-checks li.ok::before{content:"\2713  ";color:var(--fd-green)}
.pfs-checks li.no::before{content:"\2717  ";color:var(--fd-red)}
.pfs-bgroups{display:grid;gap:6px;margin-bottom:4px}
.pfs-bgroup{display:flex;flex-wrap:wrap;align-items:center;gap:5px}
.pfs-bgroup>span{min-width:130px;color:var(--fd-dim);font:800 .66rem var(--mono);text-transform:uppercase;letter-spacing:.05em}
.pfs-bgroup em{color:var(--fd-dim);font-size:.72rem}
.pfs-modal .fd-table tr.pfs-subhead td{color:var(--fd-cyan);font:800 .68rem var(--mono);text-transform:uppercase;letter-spacing:.05em;padding-top:12px}
.pfs-signals{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px}
.pfs-signals span{padding:2px 6px;border:1px solid var(--fd-line);border-radius:5px;font:700 .66rem var(--mono);color:var(--fd-muted)}
@media(max-width:1100px){
  .research-v2.profile-field-v3 .pfs-table th[data-sort]{white-space:normal}
  .research-v2.profile-field-v3 .pfs-table .pfs-badge{white-space:normal;flex-wrap:wrap}
  .research-v2.profile-field-v3 .pfs-table.is-entry .pfs-reason{white-space:normal}
  .research-v2.profile-field-v3 .pfs-hero{grid-template-columns:minmax(0,1fr) auto}
  .research-v2.profile-field-v3 .pfs-kpis{grid-column:1/-1;grid-row:2}
  .research-v2.profile-field-v3 .pfs-kpi{flex:1 1 0;max-width:none}
}
@media(max-width:760px){
  /* phone: the methodology button sits in the title row; one column below it */
  .research-v2.profile-field-v3 .pfs-hero{grid-template-columns:1fr;gap:12px;padding:14px 14px 12px}
  .research-v2.profile-field-v3 .pfs-hero h2{min-height:32px;padding-right:128px;font-size:1.35rem}
  .research-v2.profile-field-v3 .pfs-info{position:absolute;top:14px;right:14px;padding:6px 9px}
  .research-v2.profile-field-v3 .pfs-kpis{grid-row:auto}
  .research-v2.profile-field-v3 .pfs-lede{font-size:.8rem}
  .research-v2.profile-field-v3 .pfs-nf{margin-top:7px}
  .research-v2.profile-field-v3 .pfs-bar{gap:8px}
  .research-v2.profile-field-v3 .pfs-seg{height:auto;min-height:36px}
  .research-v2.profile-field-v3 .pfs-seg>span{padding:0 5px 0 4px}
  .research-v2.profile-field-v3 .pfs-seg button{min-height:28px;padding:4px 6px;font-size:.72rem;line-height:1.2}
  .research-v2.profile-field-v3 .pfs-seg>span{padding:0 4px 0 3px}
  /* chips, metadata and legend: one row each that scrolls sideways (the fade shows there is more) */
  .research-v2.profile-field-v3 .pfs-cl,.research-v2.profile-field-v3 .pfs-meta,.research-v2.profile-field-v3 .pfs-legend{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;-webkit-mask-image:linear-gradient(90deg,#000 88%,transparent);mask-image:linear-gradient(90deg,#000 88%,transparent)}
  .research-v2.profile-field-v3 .pfs-cl{padding-right:28px}
  .research-v2.profile-field-v3 .pfs-meta>span,.research-v2.profile-field-v3 .pfs-legend>span,.research-v2.profile-field-v3 .pfs-cl>button{flex:none;white-space:nowrap}
  .research-v2.profile-field-v3 .pfs-meta::-webkit-scrollbar,.research-v2.profile-field-v3 .pfs-cl::-webkit-scrollbar,.research-v2.profile-field-v3 .pfs-legend::-webkit-scrollbar{display:none}
  .research-v2.profile-field-v3 .pfs-meta>span:last-child,.research-v2.profile-field-v3 .pfs-legend>span:last-child{padding-right:28px}
  .research-v2.profile-field-v3 .pfs-kpi{min-width:0;padding:9px 10px}
  .research-v2.profile-field-v3 .pfs-kpi strong{font-size:1.15rem}
  .research-v2.profile-field-v3 .pfs-meta{padding:8px 14px}
  .research-v2.profile-field-v3 .pfs-filters{padding:12px 14px 0}
  .research-v2.profile-field-v3 .pfs-chips{grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"l m" "c c"}
  .research-v2.profile-field-v3 .pfs-chips>b{padding-top:6px}
  .research-v2.profile-field-v3 .pfs-sector{max-width:150px}
  /* Entry Performance: the table scrolls inside its frame, as Historical Profitability; Asset stays in view */
  .research-v2.profile-field-v3 .pfs-table.is-entry td.pfs-asset,.research-v2.profile-field-v3 .pfs-table.is-entry thead th:first-child{position:sticky;left:0;z-index:2;background:var(--rm-surface-2);box-shadow:1px 0 0 var(--rm-line-soft)}
  .research-v2.profile-field-v3 .pfs-table.is-entry thead th:first-child{z-index:3}
  .research-v2.profile-field-v3 .pfs-table.is-entry td.pfs-asset{min-width:118px;max-width:132px}
  .research-v2.profile-field-v3 .pfs-table.is-entry td.pfs-asset span{max-width:118px}
  .research-v2.profile-field-v3 .pfs-legend{padding-left:14px;padding-right:14px}
  .research-v2.profile-field-v3 .pfs-table.is-entry tr.pfs-band td>span{position:sticky;left:12px}
  .research-v2.profile-field-v3 .pfs-bar,.research-v2.profile-field-v3 .pfs-readout{padding-left:14px;padding-right:14px}
  .research-v2.profile-field-v3 .pfs-method-body{grid-template-columns:1fr;padding:12px 13px 14px}
  .pfs-modal .fd-table{min-width:0}
  .pfs-modal .fd-table th,.pfs-modal .fd-table td{padding:7px 5px}
}
"""


PROFITABILITY_SCRIPT = r"""
(function(){
  "use strict";
  /* Profitability board, two views of PROF_DATA (generator, profitability/engine.py): Historical Profitability
     (buy-and-hold ranking inside a history group) and Entry Performance (Walk-Forward P90/P95 Results means
     per horizon). This script only renders, filters and sorts: filters hide rows and never change a score, a rank
     or a normalization group. Market, universe (history group), sector and search are shared by both views; badge
     and value filters belong to one view and never apply to the other. */
  const board=document.getElementById("profitability"), tab=document.querySelector("[data-profit-tab]");
  if(!board||!tab) return;
  const D=window.PROF_DATA||{}, A=D.assets||{}, CFG=D.cfg||{}, MK=D.markets||{};
  const navLinks=Array.prototype.slice.call(document.querySelectorAll(".v2nav-link"));
  const search=document.getElementById("globalSearch");
  const normalPlaceholder=search?search.getAttribute("placeholder"):"";
  const DASH="\u2014", MINUS="\u2212";
  const esc=v=>String(v==null?"":v).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const isNum=v=>typeof v==="number"&&isFinite(v);
  const sgn=(v,d)=>{ const t=Math.abs(v).toFixed(d); return (Number(t)===0?"":v>0?"+":MINUS)+t; };
  const pct=(v,d=1)=>isNum(v)?sgn(v,d)+"%":DASH;
""" + DD_RESULTS_FORMAT + r"""
  const rate=(v,d=0)=>isNum(v)?v.toFixed(d)+"%":DASH;
  const pp=(v,d=1)=>isNum(v)?sgn(v,d)+" pp":DASH;
  const num=(v,d=1)=>isNum(v)?v.toFixed(d):DASH;
  const loss=v=>!isNum(v)?DASH:v<0.05?"0.0%":MINUS+v.toFixed(1)+"%";
  const tone=v=>!isNum(v)?"":v>0?"pos":v<0?"neg":"";
  const month=s=>s?s.slice(0,7):DASH;
  const GROUPS=["consolidated","established","provisional","emerging","insufficient"];
  const RG=CFG.ranking_groups||{};
  const OVERALL_YEARS=(CFG.overall_windows||[]).map(String);
  const GL=g=>(RG[g]&&RG[g].label)||g;
  const H_OF={consolidated:"5",established:"5",provisional:"3",emerging:"1",insufficient:"1"};
  const HZ=["1","3","5"], ZONES=["P90","P95"];
  const STAT=(CFG.strategy||{}).status||{provisional_min:5,eligible_min:10};
  const DATA=(CFG.strategy||{}).data||{min_signal_coverage:.9,min_path_share:.9};
  const B=CFG.badges||{}, REC=CFG.recovery||{target:.1};
  const FX=B.fast_exit||{}, PD=B.prolonged_p95||{}, followWeeks=(CFG.horizons||{})["1"];
  const ZW=(CFG.strategy||{}).zones||{P90:.6,P95:.4};
  const PW=(CFG.profitability||{}).pillars||{}, SW=(CFG.strategy||{}).pillars||{};
  const BADGES={
    elite:["Elite (balanced)","Any week",()=>"Consolidated or Established only: balanced-score percentile \u2265 "+B.elite.min_percentile+" within the stock's own market and history group, AND median 5Y lead over the local index > "+B.elite.min_excess_5y+" pp/yr on matched purchases. Not the buy-and-hold return rank."],
    highly_profitable:["Highly Profitable","Any week",()=>"Top "+(100-B.highly_profitable.min_median_score)+"% by typical annual return among comparable stocks, and ahead of the local index."],
    highly_consistent:["Highly Consistent","Any week",()=>"At least "+B.highly_consistent.min_win_rate+"% of purchases made money and "+B.highly_consistent.min_outperformance+"% beat the index."],
    low_profitability:["Low Profitability","Any week",()=>"Bottom "+B.low_profitability.max_median_score+"% by typical annual return, and behind the local index."],
    low_risk:["Limited post-entry loss","5Y after buying",()=>"Loss from entry: median \u2264 "+B.low_risk.max_median_mae+"%, 90th percentile \u2264 "+B.low_risk.max_p90_mae+"%, worst \u2264 "+B.low_risk.max_worst_mae+"%."],
    fast_recovery:["Quick gain to +"+Math.round(REC.target*100)+"%","12 months after buying",()=>"Median time to the gain \u2264 "+B.fast_recovery.max_median_weeks+" weeks; at least "+B.fast_recovery.min_hit_12m+"% reached it in one year. Not time to leave the zone."],
    efficient_timing:["Beat buying any week","3Y and 5Y",()=>"Score-set medians (not the Results means): at least +"+B.efficient_timing.min_uplift_3y+" pp/yr versus any week at 3Y and +"+B.efficient_timing.min_uplift_5y+" at 5Y; also ahead of the index at both."],
    high_risk:["Large post-entry loss","5Y after buying",()=>"Loss from entry: 90th percentile \u2265 "+B.high_risk.min_p90_mae+"% or worst \u2265 "+B.high_risk.min_worst_mae+"%."],
    fast_exit:["Fast Zone Exit","Fixed signal line",()=>"Typically exited in "+FX.max_median_weeks+" weeks or less, and at least "+FX.min_exit_pct+"% of entries exited within "+FX.within_weeks+" weeks."],
    prolonged_p95:["Prolonged P95 Drop","Fixed P95 line",()=>"Stayed below for "+PD.min_weeks+"+ weeks and fell "+PD.min_depth_pp+"+ drawdown points beyond P95 in the same spell, in at least "+PD.min_events+" episodes and "+PD.min_share_pct+"% of the sample."]
  };
  /* Walk-Forward badges in evidence tiers (1.2.0): eligible, provisional (same criteria, marked Prov.), insufficient */
  const HIST_B=["elite","highly_profitable","highly_consistent","low_profitability"];
  const ENTRY_B=["prolonged_p95","fast_exit","high_risk","efficient_timing","low_risk","fast_recovery"];
  const XLOSS="xloss";
  const CHECKS={
    exit_med:()=>["Typical weeks to exit","\u2264 "+FX.max_median_weeks," wk"],
    exit_quick:()=>["Exited within "+FX.within_weeks+" weeks","\u2265 "+FX.min_exit_pct+"%","%"],
    deep_n:()=>["Prolonged and deep P95 episodes","\u2265 "+PD.min_events,""],
    deep_share:()=>["Share both prolonged and deep","\u2265 "+PD.min_share_pct+"%","%"],
    med_score:h=>["Median CAGR "+h+"Y score","\u2265 "+B.highly_profitable.min_median_score,""],
    excess:h=>["Median excess return "+h+"Y","> "+B.highly_profitable.min_excess+" pp/yr"," pp/yr"],
    win:h=>["Win rate "+h+"Y","\u2265 "+B.highly_consistent.min_win_rate+"%","%"],
    hc_out:h=>["Beat the benchmark "+h+"Y","\u2265 "+B.highly_consistent.min_outperformance+"%","%"],
    med_score_low:h=>["Median CAGR "+h+"Y score","\u2264 "+B.low_profitability.max_median_score,""],
    excess_neg:h=>["Median excess return "+h+"Y","< "+B.low_profitability.max_excess+" pp/yr"," pp/yr"],
    elite_pct:()=>["Balanced-score percentile in its market and history group","\u2265 "+B.elite.min_percentile,""],
    excess_5y:()=>["Median 5Y lead over the local index (matched purchases)","> "+B.elite.min_excess_5y+" pp/yr"," pp/yr"],
    lr_med:()=>["Median MAE 5Y","\u2264 "+B.low_risk.max_median_mae+"%","%"],
    lr_p90:()=>["P90 MAE 5Y","\u2264 "+B.low_risk.max_p90_mae+"%","%"],
    lr_worst:()=>["Worst MAE 5Y","\u2264 "+B.low_risk.max_worst_mae+"%","%"],
    hr_p90:()=>["P90 MAE 5Y","\u2265 "+B.high_risk.min_p90_mae+"% (or worst \u2265 "+B.high_risk.min_worst_mae+"%)","%"],
    hr_worst:()=>["Worst MAE 5Y","\u2265 "+B.high_risk.min_worst_mae+"% (or P90 \u2265 "+B.high_risk.min_p90_mae+"%)","%"],
    fr_med:()=>["Median weeks to +"+Math.round(REC.target*100)+"%","\u2264 "+B.fast_recovery.max_median_weeks+" weeks"," wk"],
    fr_hit:()=>["Reached +"+Math.round(REC.target*100)+"% within 12 months","\u2265 "+B.fast_recovery.min_hit_12m+"%","%"],
    et_up3:()=>["Uplift 3Y vs any week","\u2265 "+B.efficient_timing.min_uplift_3y+" pp/yr"," pp/yr"],
    et_up5:()=>["Uplift 5Y vs any week","\u2265 "+B.efficient_timing.min_uplift_5y+" pp/yr"," pp/yr"],
    et_ex3:()=>["Median excess 3Y over the benchmark","> "+B.efficient_timing.min_excess+" pp/yr"," pp/yr"],
    et_ex5:()=>["Median excess 5Y over the benchmark","> "+B.efficient_timing.min_excess+" pp/yr"," pp/yr"]
  };
  const ICON='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5M11 8v6M8 11h6"/></svg>';
  const NOT_FORECAST="Historical description in a common window, not a forecast: the ranking has no demonstrated ability to predict later returns.";
  const NF_CHECK="A December 2026 rebuild at each year-end from 2003 to 2021, with only the weeks known then, found no relation between the Profitability Score and the next 3 or 5 years' returns in the U.S., and an inverse one in Brazil.";
  const ELIG_TIP=STAT.eligible_min+" or more completed entries: the eligible tier of the Walk-Forward badges ("+STAT.provisional_min+"\u2013"+(STAT.eligible_min-1)+" give provisional badges, same criteria). Still few market episodes, often shared across assets: not evidence of statistical robustness.";

  /* ---- records ---- */
  const R=Object.keys(A).map(k=>{ const a=A[k];
    return {k,a,out:!!(a.x||a.dq.crit.length),text:(k+" "+a.name+" "+(a.sec||"")).toLowerCase()}; });
  const st=(a,h)=>(a.prof.h&&a.prof.h[h])||(a.prof.g==="insufficient"?(a.prof.full||{})[h]:null)||null;
  const zone=(a,z)=>a.strat.z[z]||{};
  const zd=(a,z,h)=>((zone(a,z).d||{})[h])||{n:0};
  const zh=(a,z,h)=>(zone(a,z).h||{})[h]||{};
  const mat=(a,z,h)=>(zone(a,z).mat||{})[h]||[0,null,0];

  /* data-quality issues that stay visible even when values exist */
  function histIssues(a){
    const out=[];
    if(a.dq.crit.length) out.push("Critical data: "+a.dq.crit.join(", ")+" (see Data Quality).");
    if(a.prof.code==="data"&&a.prof.why) out.push(a.prof.why.replace(/^\dY not eligible: /,"")+". The values may be biased.");
    return out;
  }
  function refIssues(a){
    const out=[], s=a.strat;
    if(a.dq.crit.length) out.push("Critical data: "+a.dq.crit.join(", ")+".");
    if(s.wf_start&&s.dq&&!s.dq.ok&&isNum(s.dq.cov)) out.push("Only "+s.dq.cov.toFixed(1)+"% of the Walk-Forward signal-period weeks are observed (minimum "+Math.round(DATA.min_signal_coverage*100)+"%): episodes can be hidden or shifted.");
    return out;
  }
  function zoneIssues(a,z,h){
    const out=refIssues(a), q=zd(a,z,h);
    if(q.n&&isNum(q.pth)&&q.pth<DATA.min_path_share*100) out.push("Only "+q.pth.toFixed(0)+"% of these entries have "+Math.round((CFG.path_coverage||.9)*100)+"% of their path observed (minimum "+Math.round(DATA.min_path_share*100)+"%).");
    return out;
  }

  /* ---- state: shared filters + per-view filters (never applied across views) ---- */
  const markets=Object.keys(MK);
  /* Entry Performance keeps one filter set and one sort per zone mode (P90, P95, Compare); only the active mode's
     filters apply. Zone, horizon and each mode's sort are saved in this browser (localStorage); filters are not. */
  const EMODES=["P90","P95","cmp"];
  const S={view:"hist",mk:markets[0]||"Brasil",grp:null,sec:"",hz:"5",more:false,
    hist:{bdg:{},min:{},sort:"rank",dir:"asc",overall:false,years:OVERALL_YEARS[0],bothHalves:false},
    entry:{zone:"P90",m:{P90:{bdg:{},min:{},elig:false,sort:"P90.ann",dir:"desc"},P95:{bdg:{},min:{},elig:false,sort:"P95.ann",dir:"desc"},
      cmp:{bdg:{},min:{},elig:false,sort:"P90.ann",dir:"desc"}}}};
  const V=()=>S.view==="hist"?S.hist:S.entry.m[S.entry.zone];
  const SORT_KEYS={cmp:["asset","ref.ann","P90.ann","P95.ann"]};
  ["P90","P95"].forEach(z=>{ SORT_KEYS[z]=["asset","ref.ann"].concat(["ann","edge","win","maew","n","exit","freq"].map(f=>z+"."+f)); });
  const PREF_KEY="fm-profit-entry";
  function loadPrefs(){
    try{
      const p=JSON.parse(localStorage.getItem(PREF_KEY)||"null"); if(!p) return;
      if(EMODES.indexOf(p.zone)>=0) S.entry.zone=p.zone;
      if(["1","3","5"].indexOf(p.hz)>=0) S.hz=p.hz;
      EMODES.forEach(m=>{ const s=(p.sort||{})[m];
        const k=s&&typeof s.sort==="string"?s.sort.replace(/\.med$/,".ann").replace(/\.up$/,".edge"):"";
        if(SORT_KEYS[m].includes(k)&&(s.dir==="asc"||s.dir==="desc")){ S.entry.m[m].sort=k; S.entry.m[m].dir=s.dir; } });
    }catch(e){}
  }
  function savePrefs(){
    try{ localStorage.setItem(PREF_KEY,JSON.stringify({zone:S.entry.zone,hz:S.hz,
      sort:Object.fromEntries(EMODES.map(m=>[m,{sort:S.entry.m[m].sort,dir:S.entry.m[m].dir}]))})); }catch(e){}
  }
  loadPrefs();
  /* Both Markets displays two local blocks. Returns in different currencies never compete for a rank. */
  const ALL="all", both=()=>S.mk===ALL;
  const ISO={"R$":"BRL","US$":"USD"};
  const cur=mk=>{ const c=(MK[mk]||{}).currency||""; return ISO[c]||c; };
  const mkLabel=()=>both()?"Both markets":(MK[S.mk]||{}).label||S.mk;
  const inMarket=()=>both()?R:R.filter(r=>r.a.mk===S.mk);
  function defaults(){
    const rows=inMarket();
    if(!S.grp||!rows.some(r=>r.a.prof.g===S.grp)) S.grp=GROUPS.find(g=>rows.some(r=>r.a.prof.g===g))||"consolidated";
  }
  const overall=()=>S.view==="hist"&&S.hist.overall;
  const view=()=>overall()?inMarket():inMarket().filter(r=>r.a.prof.g===S.grp);
  const weeklyH=a=>H_OF[a.prof.g]||"5";

  /* ---- reliability and reasons ---- */
  /* reliability of a completed-entry count: filled bars carry the level (not color alone) */
  const relLevel=n=>n>=STAT.eligible_min?3:n>=STAT.provisional_min?2:n>0?1:0;
  const REL=[["",""],["Small sample","1\u2013"+(STAT.provisional_min-1)+" completed entries: an illustration, not a classification."],
    ["Provisional",STAT.provisional_min+"\u2013"+(STAT.eligible_min-1)+" completed entries: provisional."],["Eligible sample",ELIG_TIP]];
  function meter(n){
    const lv=relLevel(n);
    return lv?'<span class="pfs-meter l'+lv+'" role="img" aria-label="'+REL[lv][0]+'" title="'+esc(REL[lv][0]+": "+REL[lv][1])+'"><i></i><i></i><i></i></span>':"";
  }
  function reason(a,z,h){
    const s=a.strat, q=zone(a,z), code=(q.why||{})[h], m=mat(a,z,h);
    if(a.x) return ["Not ranked",a.x,"out"];
    if(a.dq.crit.length) return ["Critical data",a.dq.crit.join(", ")+" (see Data Quality).","crit"];
    if(code==="short") return ["History under 5 years \u00b7 no Walk-Forward lines yet","The Walk-Forward lines need 5 years of history before the first signal.","info"];
    if(code==="none") return ["No signal","No "+z+" signal in the Walk-Forward period ("+month(s.wf_start)+" \u2192 today).",""];
    if(code==="maturing") return ["Maturing \u00b7 "+m[0]+" signal"+(m[0]===1?"":"s")+" \u00b7 first completes "+month(m[1]),"Signals exist, but none has completed "+h+" year"+(h==="1"?"":"s")+" yet.","info"];
    if(code==="data"){
      const iss=zoneIssues(a,z,h);
      return iss.length?["Data quality \u00b7 "+(isNum(s.dq.cov)?s.dq.cov.toFixed(0)+"% of signal-period weeks observed":"see details"),iss.join(" "),"data"]:
        ["No measurable entry",(q.gap?q.gap+" execution week"+(q.gap===1?"":"s")+" unobserved. ":"")+(m[2]?m[2]+" exit week"+(m[2]===1?"":"s")+" unobserved.":""),"data"];
    }
    return ["No completed entry","","info"];
  }
  const tag=(text,cls,title)=>'<span class="pfs-tag '+(cls||"")+'"'+(title?' title="'+esc(title)+'"':'')+'>'+esc(text)+'</span>';
  const dataTag=issues=>issues.length?tag("data","data",issues.join(" ")):"";

  /* ---- columns ---- */
  const indexName=mk=>mk==="Brasil"?"Ibovespa":"S&P 500 (SPY)";
  const halvesReason={short:"Under 10Y",benchmark:"No matched index quotes",data:"Data quality",excluded:"Excluded",not_ranked:"Not ranked"};
  const halvesTip="How many of the two consecutive five-year periods in the last decade beat the local total-return index? The comparison uses matched weeks, not overlapping purchases. It does not change the rank.";
  const holdYears=()=>overall()?Number(S.hist.years):(RG[S.grp]||{}).window_years;
  const activeHold=a=>overall()?a.prof.overall[S.hist.years]:a.prof.hold;
  const holdAnnual=a=>activeHold(a)?.annual;
  const histRank=a=>overall()?activeHold(a)?.rank:a.prof.return_rank;
  const shortOverall=a=>overall()&&!activeHold(a)&&!a.x&&a.prof.code!=="data";
  const missingWindow=()=>"No "+S.hist.years+"Y window";
  const recentTip=h=>"Buy-and-hold annual return over the latest "+h+" years, as on the Drawdown Map, including the latest quote. Missing when the history is shorter.";
  const HIST_COLS=[
    {k:"rank",l:()=>overall()?"Overall "+S.hist.years+"Y rank":"Return rank",t:"Rank by growth of one investment held throughout the common window in this market. Ties share rank; filters do not renumber.",v:r=>histRank(r.a)},
    {k:"asset",l:()=>"Asset",v:r=>r.k},
    {k:"hold",l:()=>"Buy & hold"+(holdYears()?" \u00b7 "+holdYears()+"Y":""),t:"Same CAGR as the Drawdown Map window: the observed week at or before the anniversary through the latest chart price. Ranks use unrounded returns.",v:r=>holdAnnual(r.a)},
    ...OVERALL_YEARS.map(y=>({k:"last"+y,l:()=>y+"Y CAGR",t:recentTip(y),v:r=>r.a.prof.overall[y]?.annual})),
    {k:"halves",l:()=>"Beat index \u00b7 2 \u00d7 5Y",t:halvesTip,v:r=>r.a.prof.halves.wins},
    {k:"",l:()=>"Profile",t:"Historical classifications describe the stock. They do not change its return rank."},
    {k:"",l:()=>""}
  ];
  const histCols=()=>overall()?HIST_COLS.filter(c=>c.k!=="hold"):HIST_COLS;
  /* Entry Performance: zone selector (P90, P95, Compare); one value per column; reliability bands */
  const ZVAL={n:q=>q.n||0,ann:q=>q.map?.ann,edge:q=>q.map?.edge,win:q=>q.map?.win,maew:q=>q.map?-q.map.worst:null};
  const rd=(a,h)=>((a.strat.ref||{}).d||{})[h]||{n:0};
  const DQF="dq";
  const BH={low_risk:"5Y",high_risk:"5Y",efficient_timing:"3Y+5Y",fast_recovery:"12M",fast_exit:"1Y",prolonged_p95:"1Y"};
  const PATHMIN=Math.round((CFG.path_coverage||.9)*100);
  const MAXLOSS_TIP="Worst observed loss from the entry price within the selected holding period, based on observed weekly closing prices. Not a peak-to-trough maximum drawdown: it is measured from the entry price only (the badge criteria call it MAE). Weekly closes understate intraweek losses.";
  /* the zone the Entry view shows alone (null in Compare and in Historical Profitability) */
  const curZone=()=>S.view==="entry"&&S.entry.zone!=="cmp"?S.entry.zone:null;
  /* a row's data-quality flag at the selected horizon: the reference, or the zone shown (both zones in Compare) */
  const rowFlag=a=>{ const z=curZone(); return refIssues(a).length>0||(z?[z]:ZONES).some(x=>zoneIssues(a,x,S.hz).length>0); };
  /* Bands never depend on the sort direction. A zone metric uses that zone's own quality and count; Any week uses
     only its own reference; Asset is alphabetical, without bands. */
  function zTier(a,z,h,count){
    if(a.x) return 4;
    const n=zd(a,z,h).n||0;
    if(!n) return 3;
    if(zoneIssues(a,z,h).length) return 2;
    return count||n>=STAT.provisional_min?0:1;
  }
  function refTier(a,h){
    if(a.x) return 4;
    if(!a.strat.wf_start||!rd(a,h).n) return 3;
    return refIssues(a).length?2:0;
  }
  function bandOf(a,key){
    if(key==="asset") return 0;
    const [z,fld]=key.split(".");
    if(fld==="exit"){
      const x=zone(a,z).exit;
      return a.x?4:refIssues(a).length||x.data?2:!x.n?3:x.n<STAT.provisional_min?1:0;
    }
    return z==="ref"?refTier(a,S.hz):zTier(a,z,S.hz,fld==="n");
  }
  function bandLabel(key,b){
    const h=S.hz, [z,fld]=key.split(".");
    if(b===4) return ["Not ranked","Excluded from the rankings: shown for reference."];
    if(fld==="exit") return [[z+" \u00b7 "+STAT.provisional_min+"+ measured spells",z+" \u00b7 small exit sample","Data quality","No measured spell"][b],""];
    if(fld==="n") return [[z+" \u00b7 completed entries, clean data","",z+" \u00b7 data-quality flags: values may be biased","No "+z+" entry completed at "+h+"Y"][b]||"",""];
    return [[z+" \u00b7 "+STAT.provisional_min+"+ completed entries",z+" \u00b7 1\u2013"+(STAT.provisional_min-1)+" completed entries (small sample)",
      z+" \u00b7 data-quality flags: values may be biased","No "+z+" entry completed at "+h+"Y"][b]||"",
      b===2?"Raw values with a data-quality issue: shown below the clean samples, whatever their size.":""];
  }
  /* zone metrics only: Asset and Any week sorts show no band dividers */
  const bandDividers=key=>key!=="asset"&&key.indexOf("ref.")!==0;
  function sortVal(a,key){
    const [z,fld]=key.split(".");
    if(z==="ref") return rd(a,S.hz).map?.ann;
    if(fld==="exit") return zone(a,z).exit.med;
    if(fld==="freq") return zone(a,z).per_decade;
    return ZVAL[fld](zd(a,z,S.hz));
  }
  /* missing values (no entry, loss not measured) are never zero: they follow the measured ones in both directions */
  function entrySorted(rows,key,dir){
    if(key==="asset") return rows.slice().sort((x,y)=>dir*x.k.localeCompare(y.k));
    return rows.map(r=>({r,b:bandOf(r.a,key),v:sortVal(r.a,key)})).sort((x,y)=>{
      if(x.b!==y.b) return x.b-y.b;
      if(!isNum(x.v)&&!isNum(y.v)) return x.r.k.localeCompare(y.r.k);
      if(!isNum(x.v)) return 1; if(!isNum(y.v)) return -1;
      return dir*(x.v-y.v)||x.r.k.localeCompare(y.r.k);
    }).map(o=>o.r);
  }

  const PROF_REASON={excluded:["Not ranked","out"],data:["Data quality","data"],short:["History < 3 years","info"],
    group:["No peer group",""],sample:["Too few entries",""]};
  function assetCell(r){
    const a=r.a, warn=a.dq.warn.length?tag("data warning","warn",a.dq.warn.join(", ")+": see Data Quality."):"";
    const crit=a.dq.crit.length?tag("critical data","crit",a.dq.crit.join(", ")+": see Data Quality."):"";
    return '<td class="pfs-asset"><b>'+esc(r.k)+'</b><span title="'+esc(a.name)+'">'+esc(a.name)+'</span>'+crit+warn+'</td>';
  }
  function badgeHtml(b,long){
    const d=BADGES[b.id]; if(!d) return "";
    const extra=(b.h&&b.h!=="5"?" "+b.h+"Y":"")+(b.zones?" "+b.zones.join("/"):"");
    const name=long?d[0]:d[0].replace("Historical ","");
    return '<span class="pfs-badge '+b.id+(b.prov?' is-prov':'')+'" title="'+esc((b.prov?"Provisional badge: "+PROV_RANGE(b.id)+". Same criteria as the eligible badge. ":"")+d[0]+" \u00b7 "+d[1]+": "+d[2]())+'">'+esc(name)+(extra?'<small>'+esc(extra.trim())+'</small>':'')+(b.prov?'<span class="pfs-prov">Prov.</span>':'')+'</span>';
  }
  const alertText=al=>"Extreme loss alert ("+al.zone+", 5Y horizon): "+loss(al.worst)+" below a "+al.zone+" entry within 5 years, on only "+al.n+" episode"+(al.n===1?"":"s")+" with the 5Y exit observed \u2014 too few to classify the risk. Whatever horizon the table shows, this alert is a 5-year reading.";
  function alertHtml(al){ return '<span class="pfs-badge alert" title="'+esc(alertText(al))+'">\u26a0 Extreme loss<small>'+esc(al.zone)+'</small></span>'; }
  const numCell=(text,cls,extra,flag)=>'<td><span class="btb-num '+(cls||"")+(flag?" flag":"")+'">'+text+'</span>'+(extra||"")+'</td>';
  function histRow(r){
    const a=r.a, iss=histIssues(a), f=iss.length>0, rk=histRank(a), recent=a.prof.recent, annual=activeHold(a)?.display;
    const badges=a.badges.filter(b=>HIST_B.includes(b.id)), missing=shortOverall(a)?[missingWindow(),"info"]:PROF_REASON[a.prof.code];
    const halves=a.prof.halves;
    return '<tr class="pfs-row'+(r.out?' is-out':'')+'" data-key="'+esc(r.k)+'">'+
      '<td class="pfs-rank">'+(rk==null?tag(missing?missing[0]:"Not ranked",missing?missing[1]:"",shortOverall(a)?missingWindow():a.prof.why||""):rk)+'</td>'+assetCell(r)+
      (overall()?"":numCell(chartCagrText(annual),tone(annual),dataTag(iss),f))+
      OVERALL_YEARS.map(y=>numCell(chartCagrText(recent[y]),tone(recent[y]),overall()&&S.hist.years===y?dataTag(iss):"",f)).join("")+
      (halves.why?'<td>'+tag(halvesReason[halves.why],"",halvesTip)+'</td>':numCell(halves.wins+'/2',halves.wins===2?"pos":"","",false))+
      '<td>'+compactBadges(badges,b=>badgeHtml(b,false),r.k)+'</td>'+openBtn(r.k)+'</tr>';
  }
  function compactBadges(bs,paint,key){
    const severe=bs.filter(b=>["prolonged_p95","high_risk"].includes(b.id));
    const first=severe.length?severe:bs.slice(0,1), more=bs.length-first.length;
    return first.map(paint).join(" ")+(more?' <button class="pfs-extra" type="button" data-pfs="'+esc(key)+'" aria-label="Show all profiles for '+esc(key)+'">+'+more+'</button>':"");
  }
  const reasonPill=r=>'<span class="pfs-reason '+r[2]+'" title="'+esc(r[1]||r[0])+'">'+esc(r[0])+'</span>';
  const openBtn=k=>'<td><button class="pfs-open" type="button" data-pfs="'+esc(k)+'" title="Formulas, raw values, entry statistics and badge criteria" aria-label="Details for '+esc(k)+'">'+ICON+'</button></td>';
  function refCell(a,h){
    const s=a.strat, q=rd(a,h);
    if(a.x||!s.wf_start||!q.n){
      const why=a.x?"Not ranked.":!s.wf_start?"No Walk-Forward lines: under 5 years of history.":"No week of the Walk-Forward period has completed "+h+" years yet.";
      return '<td class="grp"><span class="btb-num na" title="'+esc(why)+'">'+DASH+'</span></td>';
    }
    const iss=refIssues(a);
    const tip="Drawdown Map Any week: average per year from the same Walk-Forward period, fill and "+h+"Y horizon. "+q.n.toLocaleString("en-US")+" completed weeks."+(iss.length?" "+iss.join(" "):"");
    return '<td class="grp"><span class="btb-num '+tone(q.map.ann)+(iss.length?" flag":"")+'" title="'+esc(tip)+'">'+erPct(q.map.ann)+'</span><span class="btb-sub">'+erPct(q.map.end)+' total</span></td>';
  }
  const alertOf=(a,z)=>(a.alerts||[]).find(x=>x.zone===z);
  const alertMark=al=>al?'<span class="pfs-mk xl" title="'+esc(alertText(al))+'">\u26a0 5Y loss</span>':'';
  function lossText(q){ return q.map?erPct(q.map.worst):"not measured"; }
  function lossTip(q,z,h){
    return q.map?MAXLOSS_TIP+" Worst of the "+q.n+" completed "+z+" entr"+(q.n===1?"y":"ies")+" at "+h+"Y.":
      "No completed entry with an observed exit.";
  }
  const pathMark=q=>isNum(q.pth)&&q.pth<DATA.min_path_share*100?'<span class="pfs-mk path" title="'+esc("Only "+q.pth.toFixed(0)+"% of these entries have "+PATHMIN+"% of their path observed (minimum "+Math.round(DATA.min_path_share*100)+"%): the worst loss may be missed.")+'">path '+q.pth.toFixed(0)+'%</span>':'';
  function countTip(a,z,h){
    const q=zd(a,z,h), zz=zone(a,z), m=mat(a,z,h), lv=relLevel(q.n);
    return q.n+" completed at "+h+"Y of "+zz.fill+" fills ("+zz.tot+" signals in the Walk-Forward period)"+(m[0]?"; "+m[0]+" maturing":"")+
      (m[2]?"; "+m[2]+" with an unobserved exit week":"")+(zz.gap?"; "+zz.gap+" without an observed execution week":"")+". Reliability: "+REL[lv][0]+" \u2014 "+REL[lv][1];
  }
  /* P90 or P95 alone: one value per column */
  function exitText(x){
    return isNum(x.med)?x.med+" wk":x.n?"Median not reached":x.lost?"Missing prices":x.young?"Maturing":x.initial?"Already below at start":"No measured spell";
  }
  function exitSample(a,z){
    const x=zone(a,z).exit, issues=refIssues(a);
    if(x.data) issues.push("Too few mature spells have an observable exit path.");
    return '<span class="'+(isNum(x.med)?'btb-num':'pfs-unmeasured')+(issues.length?' flag':'')+'">'+esc(exitText(x))+'</span>'+
      (x.n?'<span class="btb-sub">'+x.n+' measured</span>':'')+dataTag(issues);
  }
  function zoneRow(r){
    const a=r.a, h=S.hz, z=S.entry.zone, q=zd(a,z,h), zz=zone(a,z);
    const cells=HZ.map(y=>returnCell(a,z,y)).join("");
    const bs=entryProfiles(a,z), fq=isNum(zz.per_decade)?num(zz.per_decade,1)+" / decade":"No signal period";
    return '<tr class="pfs-row'+(r.out?' is-out':'')+'" data-key="'+esc(r.k)+'">'+assetCell(r)+cells+
      numCell(!a.x&&q.map?erEdge(q.map.edge)+"/yr":DASH,"","",zoneIssues(a,z,h).length>0)+
      '<td title="'+esc(q.n?countTip(a,z,h):reason(a,z,h)[0])+'">'+(a.x?DASH:(q.n||0)+' / '+zz.fill+meter(q.n)+'<span class="btb-sub">'+fq+'</span>')+'</td>'+
      '<td>'+(a.x?DASH:exitSample(a,z))+'</td><td><div class="pfs-badges">'+(bs.length?compactBadges(bs,b=>entryBadge(b,z,a),r.k):clsPill(zoneClass(a,z)))+
      alertMark(alertOf(a,z))+'</div></td>'+openBtn(r.k)+'</tr>';
  }
  const entryProfiles=(a,z)=>ENTRY_B.flatMap(id=>a.badges.filter(b=>b.id===id&&(!z||b.zones.includes(z))));
  function returnCell(a,z,h,compare=false){
    const q=zd(a,z,h), al=compare?alertMark(alertOf(a,z)):"";
    if(a.x||!q.n) return '<td class="grp pfs-why">'+reasonPill(reason(a,z,h))+al+'</td>';
    const iss=zoneIssues(a,z,h), f=iss.length>0;
    return '<td class="grp"><span class="btb-num '+tone(q.map.ann)+(f?" flag":"")+'" title="Mean annualized return of completed holdings, as in Drawdown Map Results.">'+erPct(q.map.ann)+'</span>'+
      '<span class="btb-sub">'+erPct(q.map.end)+' total \u00b7 <span title="'+esc(countTip(a,z,h))+'">'+(q.n===1?"1 episode \u00b7 insufficient evidence":"n="+q.n)+'</span></span>'+
      (q.map.ann>0&&q.map.without_best<0?tag("Best entry drives gain","warn","Without the best completed entry: "+pct(q.map.without_best,2)+"/yr. The Results average above includes every entry."):"")+
      (compare?'<span class="btb-sub" title="'+esc(lossTip(q,z,h))+'">Worst loss '+lossText(q)+meter(q.n)+'</span>':'')+al+dataTag(iss)+'</td>';
  }
  function cmpRow(r){
    const a=r.a, h=S.hz, bs=entryProfiles(a,null), ids=[...new Set(bs.map(b=>b.id))];
    return '<tr class="pfs-row'+(r.out?' is-out':'')+'" data-key="'+esc(r.k)+'">'+assetCell(r)+refCell(a,h)+returnCell(a,"P90",h,true)+returnCell(a,"P95",h,true)+
      '<td class="grp"><div class="pfs-badges">'+(bs.length?compactBadges(ids.map(id=>({id})),b=>cmpBadges(a,bs.filter(p=>p.id===b.id)),r.k):ZONES.map(z=>clsPill(zoneClass(a,z),z)).join(""))+'</div></td>'+openBtn(r.k)+'</tr>';
  }
  /* Compare: one badge per id; eligible in one zone and provisional in the other reads "P90/P95 · P95 Prov." */
  function cmpBadges(a,bs){
    const ids=[];
    bs.forEach(b=>{ if(ids.indexOf(b.id)<0) ids.push(b.id); });
    return ids.map(id=>{ const g=bs.filter(b=>b.id===id);
      if(g.length===1) return entryBadge(g[0],null,a);
      const d=BADGES[id], el=g.find(b=>!b.prov), pv=g.find(b=>b.prov), zs=el.zones.concat(pv.zones).sort();
      const n=z=>((((a.eval||{})[id]||{}).zones||{})[z]||{}).n;
      const tip="Eligible in "+el.zones.map(z=>z+" ("+n(z)+" episodes)").join(", ")+"; provisional in "+pv.zones.map(z=>z+" ("+n(z)+" episodes; "+PROV_RANGE(id)+")").join(", ")+". Same criteria. "+d[0]+" \u00b7 "+d[1]+": "+d[2]();
      return '<span class="pfs-badge '+id+' is-mixed" title="'+esc(tip)+'">'+esc(d[0].replace("Historical ",""))+'<small>'+esc(zs.join("/")+"\u00b7"+(BH[id]||""))+'</small><span class="pfs-prov">'+esc(pv.zones.join("/"))+' Prov.</span></span>';
    }).join("");
  }
  const PROV_RANGE=id=>B[id].provisional_min_episodes+"\u2013"+(B[id].min_episodes-1)+" episodes (eligible needs "+B[id].min_episodes+")";
  /* a Walk-Forward badge with its zone and horizon; Prov. marks the provisional tier (dimmed under Eligible only) */
  function entryBadge(b,only,a){
    const d=BADGES[b.id]; if(!d) return "";
    const zs=only?[only]:(b.zones||[]);
    const ns=zs.map(z=>z+" "+((((a&&a.eval[b.id])||{}).zones||{})[z]||{}).n).join(", ");
    const tip=(b.prov?"Provisional badge ("+ns+" episodes; "+PROV_RANGE(b.id)+"). Same criteria as the eligible badge. ":"Eligible badge ("+ns+" episodes). ")+d[0]+" \u00b7 "+d[1]+": "+d[2]();
    const dim=b.prov&&S.view==="entry"&&V().elig;
    return '<span class="pfs-badge '+b.id+(b.prov?' is-prov':'')+(dim?' is-dim':'')+'" title="'+esc(tip)+'">'+esc(d[0])+'<small>'+esc((only?"":zs.join("/")+"\u00b7")+(BH[b.id]||""))+'</small>'+(b.prov?'<span class="pfs-prov">Prov.</span>':'')+'</span>';
  }
  /* why a zone has no Walk-Forward badge (1.2.0): criteria not met, data quality (the data prevented an evaluation)
     or insufficient evidence; the tooltip reads every badge's tier, sample and state */
  const BSHORT=Object.fromEntries(ENTRY_B.map(id=>[id,BADGES[id][0]]));
  function zoneClass(a,z){
    if(a.x) return ["Not evaluated","out",a.x];
    const evs=ENTRY_B.map(id=>[id,(((a.eval||{})[id]||{}).zones||{})[z]||{}]);
    const lines=evs.map(([id,e])=>{
      const ep=e.n+" episode"+(e.n===1?"":"s");
      if(e.state==="pass") return BSHORT[id]+": withheld, High Risk in "+((a.eval[id].conflict||[]).join("/")||"the other zone")+" ("+e.tier+", "+ep+")";
      if(e.state==="fail") return BSHORT[id]+": criteria not met ("+e.tier+", "+ep+")";
      if(e.tier==="insufficient") return BSHORT[id]+": "+(e.data?"data quality prevented the evaluation":"insufficient evidence")+" ("+e.n+" of "+e.min+" episodes)";
      return BSHORT[id]+": not evaluated, "+(e.why||"no observed path").replace(/\.$/,"")+(e.data?" (data quality)":"");
    });
    const kind=evs.some(([,e])=>e.state==="pass"||e.state==="fail")?["Criteria not met","nm"]:
      evs.some(([,e])=>e.data)?["Data quality","dq"]:["Insufficient evidence","ins"];
    return [kind[0],kind[1],z+": "+lines.join("; ")+"."];
  }
  const clsPill=(c,prefix)=>'<span class="pfs-cls '+c[1]+'" title="'+esc(c[2])+'">'+esc((prefix?prefix+" \u00b7 ":"")+c[0])+'</span>';
  function ecols(){
    const h=S.hz, z=S.entry.zone;
    const anyTip="The Results average per year of buying every eligible week, same fills and "+h+"Y horizon. Below: average total return.";
    const clsTip="Walk-Forward badges with their zone and horizon; Prov. marks a provisional badge ("+STAT.provisional_min+"\u2013"+(STAT.eligible_min-1)+" episodes, same criteria). Without a badge the cell says why: criteria not met, data quality or insufficient evidence. Badges never add or remove points.";
    if(z==="cmp") return [["asset","Asset","",""],["ref.ann","Any week avg/yr \u00b7 "+h+"Y","grp",anyTip],
      ["P90.ann","P90 avg/yr \u00b7 "+h+"Y","grp","Results average per year after P90. Below: average total return, sample and worst loss."],
      ["P95.ann","P95 avg/yr \u00b7 "+h+"Y","grp","Results average per year after P95. Below: average total return, sample and worst loss."],
      ["","Profile / risk","",clsTip],["","","",""]];
    return [["asset","Asset","",""],
      ...HZ.map(y=>[z+".ann",y+"Y avg/yr","grp","Drawdown Map Results: mean annual return for "+y+"Y. Below: average total return and completed holdings. Select to sort at this horizon.",y]),
      [z+".edge","vs any week \u00b7 "+h+"Y","","Difference between the two average annual returns in Results, in pp/year. Same period, execution and horizon."],
      [z+".n","Entries \u00b7 "+h+"Y","","Completed holdings at the focus horizon / filled entries, as in Results. Below: signals per decade."],
      [z+".exit","Weeks to exit","","Median weeks from signal to first weekly close above its fixed price line. One-year follow-up; measured spell count below."],
      ["","Profile / risk","",clsTip],["","","",""]];
  }
  const XM_TEXT="Brazil and the U.S. are listed in separate blocks.";
  const XM_TIP="Annual returns in percent, measured in each market's own currency. No FX conversion.";

  /* ---- filters ---- */
  const MINS={
    hist:[["hold","Buy & hold CAGR \u2265 (%)",holdAnnual],["prof","Balanced score \u2265",a=>a.prof.score],["med","Median weekly purchase CAGR \u2265 (%)",a=>(st(a,weeklyH(a))||{}).med],
      ["ex","Weekly purchases vs index \u2265 (pp/yr)",a=>(st(a,weeklyH(a))||{}).ex],["win","Positive weekly holdings \u2265 (%)",a=>(st(a,weeklyH(a))||{}).win],
      ["mae","Median MAE \u2264 (%)",a=>(st(a,weeklyH(a))||{}).mae,1],["years","History \u2265 (years)",a=>a.years]],
    entry:[]   /* built per zone mode: entryMins() */
  };
  /* Any week plus the zone shown (both zones in Compare) */
  function entryMins(mode){
    const zm=z=>[[z+"n",z+" entries \u2265",a=>zd(a,z,S.hz).n||0],[z+"ann",z+" average per year \u2265 (%)",a=>ZVAL.ann(zd(a,z,S.hz))],
      [z+"edge",z+" vs any week \u2265 (pp/yr)",a=>ZVAL.edge(zd(a,z,S.hz))],[z+"win",z+" win rate \u2265 (%)",a=>ZVAL.win(zd(a,z,S.hz))],
      [z+"mae",z+" max loss \u2264 (%)",a=>ZVAL.maew(zd(a,z,S.hz)),1]];
    return [["refann","Any week average per year \u2265 (%)",a=>rd(a,S.hz).map?.ann]].concat(...(mode==="cmp"?ZONES:[mode]).map(zm));
  }
  const minsOf=(name,mode)=>name==="hist"?MINS.hist:entryMins(mode||S.entry.zone);
  /* in a single-zone mode the entry chips read that zone only; in Compare, either zone */
  /* eligOnly (Entry's Eligible only switch): provisional badges do not count */
  const hasBadge=(a,id,eligOnly)=>{
    const z=curZone();
    if(id===XLOSS) return (a.alerts||[]).some(x=>!z||x.zone===z);
    if(id===DQF) return rowFlag(a);
    return a.badges.some(b=>b.id===id&&!(eligOnly&&b.prov)&&(!z||!b.zones||b.zones.indexOf(z)>=0));
  };
  const eligOnly=()=>S.view==="entry"&&!!V().elig;
  function matches(r){
    const a=r.a, f=V(), eo=eligOnly();
    if(S.sec&&a.sec!==S.sec) return false;
    if(S.view==="hist"&&f.bothHalves&&a.prof.halves.wins!==2) return false;
    for(const id in f.bdg){ const has=hasBadge(a,id,eo); if(f.bdg[id]===1&&!has) return false; if(f.bdg[id]===-1&&has) return false; }
    for(const m of minsOf(S.view)){ const lim=f.min[m[0]]; if(lim==null) continue; const v=m[2](a); if(!isNum(v)) return false; if(m[3]?v>lim:v<lim) return false; }
    const q=search&&document.body.classList.contains("profit-open")?search.value.trim().toLowerCase():"";
    return !q||r.text.indexOf(q)!==-1;
  }
  const BLAB=id=>id===XLOSS?"Extreme loss alert":id===DQF?"Data-quality flag":BADGES[id][0];
  function viewFilters(name,mode){
    const f=name==="hist"?S.hist:S.entry.m[mode||S.entry.zone], out=[];
    if(name==="hist"&&f.bothHalves) out.push("beat the index in both 5Y periods");
    for(const id in f.bdg) out.push((f.bdg[id]===1?"":"no ")+BLAB(id));
    if(f.elig) out.push("eligible badges only");
    for(const m of minsOf(name,mode)) if(f.min[m[0]]!=null) out.push(m[1].replace(/ \(.*\)/,"")+" "+f.min[m[0]]);
    return out;
  }
  const modeLabel=m=>m==="cmp"?"Compare":m;

  /* ---- render ---- */
  let tbody=null, table=null, minsView=null;
  function sorted(rows){
    const f=V(), dir=f.dir==="asc"?1:-1, key=f.sort;
    if(key==="asset") return rows.slice().sort((x,y)=>dir*x.k.localeCompare(y.k));
    if(S.view!=="hist") return entrySorted(rows,key,dir);
    const col=HIST_COLS.find(c=>c.k===key)||HIST_COLS[0], val=col.v;
    return rows.slice().sort((x,y)=>{
      const rx=histRank(x.a), ry=histRank(y.a);
      if((rx==null)!==(ry==null)) return rx==null?1:-1;
      if(key==="hold"&&rx!=null&&ry!=null) return dir*(ry-rx)||x.k.localeCompare(y.k);
      const a=val(x), b=val(y);
      if(!isNum(a)&&!isNum(b)) return x.k.localeCompare(y.k);
      if(!isNum(a)) return 1; if(!isNum(b)) return -1;
      if(key==="halves"&&a===b&&rx!=null&&ry!=null) return rx-ry||x.k.localeCompare(y.k);
      return dir*(a-b)||x.k.localeCompare(y.k);
    });
  }
  function headHtml(){
    const sortAttr=k=>' data-sort="'+k+'" tabindex="0"';
    if(S.view==="hist") return '<tr>'+histCols().map(c=>{ const t=typeof c.t==="function"?c.t():c.t;
      return '<th'+(c.k?sortAttr(c.k):'')+(c.c?' class="'+c.c+'"':'')+(t?' title="'+esc(t)+'"':'')+'>'+esc(c.l())+'</th>'; }).join("")+'</tr>';
    return '<tr>'+ecols().map(([k,l,c,t,h])=>'<th'+(k?sortAttr(k):'')+(h?' data-return-h="'+h+'"':'')+(c?' class="'+c+'"':'')+(t?' title="'+esc(t)+'"':'')+'>'+esc(l)+'</th>').join("")+'</tr>';
  }
  /* ---- header: view description, compact indicators and metadata ---- */
  function kpi(value,label,sub,cls,title){
    return '<div class="pfs-kpi '+(cls||"")+'"'+(title?' title="'+esc(title)+'"':'')+'><strong>'+value+'</strong><span>'+label+'</span>'+(sub?'<em>'+sub+'</em>':'')+'</div>';
  }
  const meta=(label,html,title)=>'<span'+(title?' title="'+esc(title)+'"':'')+'><i>'+esc(label)+'</i>'+html+'</span>';
  function ledeText(){
    if(S.view==="entry") return "Average returns after P90 or P95 signals. Same as Drawdown Map Results: Historical \u00b7 Walk-Forward \u00b7 Close Below.";
    return "Which stocks grew one buy-and-hold investment the most over the same period?";
  }
  function kpisHtml(){
    const grp=view(), where=GL(S.grp)+" \u00b7 "+mkLabel();
    if(S.view==="hist"){
      const scored=grp.filter(r=>isNum(r.a.prof.score)).length, notRanked=grp.filter(r=>r.out).length;
      return kpi(grp.length,"Assets",esc(where),"is-info","Assets of the "+GL(S.grp)+" history group"+(both()?" of both markets":" of "+mkLabel())+(notRanked?"; "+notRanked+" not ranked (excluded or critical data)":"")+".")+
        kpi(scored,"Ranked assets",esc((RG[S.grp]||{}).basis||""),"is-ok",both()?"Assets with a Profitability Score, each ranked inside its own market and history group; Both Markets lists the two rankings together by those market-relative scores.":"Assets with a Profitability Score, ranked inside the "+GL(S.grp)+" group of "+mkLabel()+". Each group is a separate ranking.");
    }
    const h=S.hz, cnt=(z,min)=>grp.filter(r=>!r.a.x&&(zd(r.a,z,h).n||0)>=min).length;
    const zk=z=>kpi(cnt(z,1),"Assets with completed "+z+" entries",h+"Y \u00b7 "+cnt(z,STAT.provisional_min)+" with "+STAT.provisional_min+"+ \u00b7 "+cnt(z,STAT.eligible_min)+" with "+STAT.eligible_min+"+","is-info",
      "Assets of this universe with at least one "+z+" entry completed at "+h+"Y: a count of assets, not of entries or episodes. "+STAT.provisional_min+"+ and "+STAT.eligible_min+"+ count the assets with that many completed entries.");
    const maturing=grp.filter(r=>!r.a.x&&ZONES.some(z=>mat(r.a,z,h)[0]>0)).length;
    return zk("P90")+zk("P95")+kpi(maturing,"Assets with maturing signals","not yet "+h+"Y old","","Assets with P90 or P95 signals whose "+h+"-year horizon has not ended: not counted yet.");
  }
  function metaHtml(){
    const benchOf=mk=>{ const b=(MK[mk]||{}).bench||{}; return b; };
    const benchSpan=mk=>{ const b=benchOf(mk);
      return '<b>'+esc(b.key||DASH)+'</b>'+(both()?" "+esc((MK[mk]||{}).label||mk):"")+(b.ok?(both()?"":" \u00b7 total return \u00b7 "+esc(month(b.from))+" \u2192 "+esc(month(b.to))):" \u00b7 unavailable"); };
    const ccy=both()?"local currency ("+markets.map(cur).join(" / ")+")":cur(S.mk);
    const basis=meta("Returns","nominal "+esc(ccy),"Nominal returns in local currency"+(both()?": BRL and USD values are never converted or normalized together":"")+". Real (CPI-deflated) CAGR and, for Brazil, the CDI are in the details for information only.");
    if(S.view==="hist"){
      const bt=(both()?markets:[S.mk]).map(m=>(MK[m].label+": "+(benchOf(m).label||""))).join(" \u00b7 ");
      return meta(both()?"Benchmarks":"Benchmark",(both()?markets:[S.mk]).map(benchSpan).join(" \u00b7 "),bt+(both()?"":" (total return)"))+basis+
        (both()?meta("Ranking","cross-market \u00b7 market-relative scores",XM_TEXT+" "+XM_TIP):"");
    }
    return meta("Execution","Close Below \u00b7 next week's open","The Drawdown Map's Walk-Forward Historical P90/P95 signals, executed at the first open of the next week.")+
      meta("Lines","Walk-Forward Historical \u00b7 expanding, 5 years minimum","Each week's P90/P95 lines come from earlier weeks only (no look-ahead).")+basis;
  }
  function groupChips(){
    const rows=inMarket();
    return GROUPS.map(g=>{ const n=rows.filter(r=>r.a.prof.g===g).length, w=(RG[g]||{}).window_years;
      return '<button type="button" class="pfs-fbtn'+(S.grp===g?' on':'')+'" data-grp="'+g+'"'+(n?'':' disabled')+' title="'+esc(GL(g)+" history"+(w?": common "+w+"-year window, "+RG[g].basis+" score":": raw statistics only")+". Shared by both views.")+'">'+esc(GL(g))+'<span class="fc">'+n+'</span></button>'; }).join("");
  }
  /* badge chips in their badge's color; the glyph shows the state: dot (any), check (require), cross (exclude) */
  function badgeChips(){
    const rows=view(), ids=S.view==="hist"?HIST_B:ENTRY_B.filter(id=>id!=="prolonged_p95"||curZone()!=="P90").concat([XLOSS,DQF]);
    const eo=eligOnly();
    const chips=ids.map(id=>{ const tiered=ENTRY_B.indexOf(id)>=0, s=V().bdg[id]||0;
      /* Walk-Forward badges: eligible assets, plus those with only a provisional badge (unless Eligible only) */
      const n=rows.filter(r=>hasBadge(r.a,id,tiered)).length, prov=tiered?rows.filter(r=>hasBadge(r.a,id,false)).length-n:0;
      const counts=tiered?n+" eligible"+(prov?" and "+prov+" provisional only":"")+(eo?" (Eligible only: provisional badges not counted)":"")+". ":"";
      const tip=counts+(id===XLOSS?"Assets with an Extreme loss alert: a worst loss of "+B.extreme_loss_alert.min_worst_mae+"%+ within 5 years after a P90/P95 entry, on fewer than "+B.high_risk.min_episodes+" episodes. A risk alert, not a badge.":
        id===DQF?"Rows with a data-quality flag at the selected horizon: critical data, Walk-Forward signal-period coverage under "+Math.round(DATA.min_signal_coverage*100)+"% or entry path coverage under "+Math.round(DATA.min_path_share*100)+"%. Exclude to keep only clean data.":BADGES[id][0]+": "+BADGES[id][2]());
      const state=s===1?"Required. ":s===-1?"Excluded. ":"";
      return '<button type="button" class="pfs-fbtn pfs-bchip c-'+id+(s===1?' req':s===-1?' exc':'')+'" data-bdg="'+id+'" aria-pressed="'+(s!==0)+'" title="'+esc(state+tip+(curZone()?" Counts "+curZone()+" only.":"")+" Click: require \u2192 exclude \u2192 any. This filter applies to this "+(S.view==="hist"?"view":"zone mode")+" only.")+'">'+
        '<i class="pfs-gl" aria-hidden="true">'+(s===1?"\u2713":s===-1?"\u2715":"")+'</i>'+esc(id===XLOSS?"\u26a0 Extreme loss":id===DQF?"\u26a0 Data quality":BADGES[id][0].replace("Historical ",""))+'<span class="fc">'+n+'</span>'+(prov&&!eo?'<span class="fp">+'+prov+' prov</span>':'')+'</button>'; }).join("");
    if(S.view!=="entry") return chips+'<button type="button" data-both-halves class="pfs-fbtn'+(S.hist.bothHalves?' on':'')+'" aria-pressed="'+S.hist.bothHalves+'" title="'+esc(halvesTip)+'">Beat index 2/2 <span class="fc">'+rows.filter(r=>r.a.prof.halves.wins===2).length+'</span></button>';
    return chips+'<button type="button" class="pfs-fbtn pfs-eonly'+(eo?' on':'')+'" data-elig="1" aria-pressed="'+eo+'" title="'+esc("Count and filter eligible badges only ("+STAT.eligible_min+"+ episodes); provisional badges stay visible, dimmed. This switch belongs to this zone mode.")+'"><i class="pfs-gl" aria-hidden="true">'+(eo?"\u2713":"")+'</i>Eligible only</button>';
  }
  function minsHtml(){
    const f=V();
    return minsOf(S.view).map(m=>'<label>'+esc(m[1])+'<input type="number" step="any" inputmode="decimal" data-min="'+m[0]+'" value="'+(f.min[m[0]]==null?"":f.min[m[0]])+'"></label>').join("");
  }
  function controls(){
    const rows=inMarket(), sectors=Array.from(new Set(rows.map(r=>r.a.sec).filter(Boolean))).sort();
    if(S.sec&&sectors.indexOf(S.sec)<0) S.sec="";
    const seg=(label,attr,items,sel)=>'<div class="pfs-seg" role="group" aria-label="'+label+'"><span>'+label+'</span>'+items.map(([v,t,tip])=>'<button type="button" data-'+attr+'="'+v+'" class="'+(sel===v?'on':'')+'" aria-pressed="'+(sel===v)+'"'+(tip?' title="'+esc(tip)+'"':'')+'>'+esc(t)+'</button>').join("")+'</div>';
    board.querySelector(".pfs-bar").innerHTML=
      seg("View","view",[["hist","Historical Profitability","Buy-and-hold CAGR within each market and history group"],["entry","Entry Performance","Historical Walk-Forward results after P90/P95 entries"]],S.view)+
      seg("Market","mk",markets.map(m=>[m,MK[m].label,MK[m].label+": ranked against "+((MK[m].bench||{}).key||DASH)+", nominal "+cur(m)+" returns"]).concat([[ALL,"Both Markets",XM_TEXT+" "+XM_TIP]]),S.mk)+
      '<label class="pfs-seg"><span>History</span><select class="pfs-sector" data-group-select aria-label="History group">'+
      (S.view==="hist"?'<option value="overall"'+(overall()?' selected':'')+'>Overall</option>':'')+
      GROUPS.map(g=>'<option value="'+g+'"'+(!overall()&&S.grp===g?' selected':'')+(rows.some(r=>r.a.prof.g===g)?'':' disabled')+'>'+esc(GL(g))+' \u00b7 '+({consolidated:"20+ years",established:"10\u201320 years",provisional:"5\u201310 years",emerging:"3\u20135 years",insufficient:"under 3 years"})[g]+'</option>').join("")+'</select></label>'+
      (overall()?seg("Rank by","overall-h",OVERALL_YEARS.map(y=>[y,y+"Y CAGR","Compare all eligible stocks in this market over "+y+" years"]),S.hist.years):"")+
      (S.view==="entry"?seg("Zone","zone",[["P90","P90"],["P95","P95"],["cmp","Compare","Show both zones without adding overlapping episodes"]],S.entry.zone)+
        seg("Focus","hz",HZ.map(h=>[h,h+"Y","Holding period for sorting, filters, sample and comparison to any week"]),S.hz):"")+
      '<button type="button" class="pfs-morebtn" data-more="1" aria-expanded="'+S.more+'" aria-controls="pfs-more">Filters <b></b></button>'+
      '<button type="button" class="pfs-clear" data-clear="1">Clear filters</button>';
    board.querySelector(".pfs-sector-wrap").innerHTML='<label class="pfs-seg"><span>Sector</span><select class="pfs-sector" data-sector aria-label="Sector"><option value="">All sectors</option>'+sectors.map(s=>'<option'+(S.sec===s?' selected':'')+'>'+esc(s)+'</option>').join("")+'</select></label>';
    if(S.view==="entry"){
      const names={asset:"Asset",ann:"Average per year",edge:"vs any week",win:"Positive entries",maew:"Worst loss",n:"Completed entries",exit:"Weeks to exit",freq:"Signals per decade"};
      board.querySelector(".pfs-sector-wrap").insertAdjacentHTML("beforeend",'<label class="pfs-seg"><span>Order</span><select class="pfs-sector" data-order aria-label="Entry order">'+SORT_KEYS[S.entry.zone].map(k=>{
        const [z,field]=k.split("."), label=k==="asset"?"Asset":z==="ref"?"Any-week return":(curZone()?"":z+" ")+names[field];
        return '<option value="'+esc(k)+'"'+(V().sort===k?' selected':'')+'>'+esc(label)+'</option>'; }).join("")+'</select></label>');
    }
    board.querySelector(".pfs-bdgs").innerHTML='<b>Profile</b><div class="pfs-cl">'+badgeChips()+'</div>';
    board.querySelector(".pfs-lede").textContent=ledeText();
    board.querySelector(".pfs-more").hidden=!S.more;
    const mk=S.view==="hist"?"hist":"entry:"+S.entry.zone;
    if(minsView!==mk){ board.querySelector(".pfs-mins").innerHTML=minsHtml(); minsView=mk; }
  }
  function renderRows(){
    defaults();
    const rows=view(), shown=rows.filter(matches);
    table.className="dq-table pfs-table "+(S.view==="hist"?"is-hist":"is-entry"+(S.entry.zone==="cmp"?" is-cmp":""));
    table.querySelector("thead").innerHTML=headHtml();
    const f=V();
    table.querySelectorAll("th[data-sort]").forEach(th=>{ const on=th.getAttribute("data-sort")===f.sort&&(!th.dataset.returnH||th.dataset.returnH===S.hz);
      th.classList.toggle("is-asc",on&&f.dir==="asc"); th.classList.toggle("is-desc",on&&f.dir==="desc");
      if(on) th.setAttribute("aria-sort",f.dir==="asc"?"ascending":"descending"); else th.removeAttribute("aria-sort"); });
    const cols=S.view==="hist"?histCols().length:ecols().length;
    function renderBlock(group){
      const ordered=sorted(group);
      if(S.view==="hist") return ordered.map(histRow).join("");
      const row=S.entry.zone==="cmp"?cmpRow:zoneRow;
      const bands=ordered.map(r=>bandOf(r.a,f.sort)), many=bandDividers(f.sort)&&new Set(bands).size>1;
      return ordered.map((r,i)=>{ let sep="";
        if(many&&(i===0||bands[i]!==bands[i-1])){ const n=bands.filter(b=>b===bands[i]).length, l=bandLabel(f.sort,bands[i]);
          sep='<tr class="pfs-band" data-band="'+bands[i]+'"><td colspan="'+cols+'"'+(l[1]?' title="'+esc(l[1])+'"':'')+'><span>'+esc(l[0])+'</span><em>'+n+'</em></td></tr>'; }
        return sep+row(r); }).join("");
    }
    const body=both()?markets.map(m=>{
      const group=shown.filter(r=>r.a.mk===m);
      return group.length?'<tr class="pfs-market"><th scope="rowgroup" colspan="'+cols+'">'+esc(MK[m].label)+' <small>'+esc(indexName(m))+' \u00b7 '+group.length+' stocks</small></th></tr>'+renderBlock(group):"";
    }).join(""):renderBlock(shown);
    tbody.innerHTML=body||'<tr><td colspan="'+cols+'" class="pfs-empty">'+(rows.length?"No asset of this universe matches the filters.":"No asset in this group.")+'</td></tr>';
    const own=viewFilters(S.view);
    const shared=[S.sec].filter(Boolean);
    const q=search&&search.value.trim()?['search "'+search.value.trim()+'"']:[];
    const all=shared.concat(q,own);
    /* filters kept by the other view, or by another zone mode, are listed and never applied here */
    const notes=S.view==="hist"?[["Entry Performance",[].concat(...EMODES.map(m=>viewFilters("entry",m)))]]:
      [["Historical Profitability",viewFilters("hist")]].concat(EMODES.filter(m=>m!==S.entry.zone).map(m=>[modeLabel(m),viewFilters("entry",m)]));
    const kept=notes.reduce((n,item)=>n+item[1].length,0);
    board.querySelector(".pfs-readout").innerHTML='<span><b>'+shown.length+'</b> of '+rows.length+' stocks \u00b7 '+esc(both()?"Local market rankings":mkLabel())+
      (overall()?' \u00b7 Overall '+S.hist.years+'Y \u00b7 '+rows.filter(r=>histRank(r.a)!=null).length+' ranked before filters':'')+
      ' \u00b7 % per year, no currency conversion'+(all.length?' \u00b7 '+esc(all.join(", ")):'')+'</span>'+
      (kept?'<span class="pfs-note">'+kept+' saved filter'+(kept===1?'':'s')+' in other views (not applied)</span>':'');
    board.querySelector("[data-clear]").disabled=!all.length&&!kept;
    board.querySelector(".pfs-morebtn b").textContent=all.length||"";
  }
  function refresh(){ defaults(); controls(); renderRows(); }
  function methodHtml(){
    const historical=S.view==="hist", ids=historical?HIST_B:ENTRY_B.filter(id=>id!=="prolonged_p95"||curZone()!=="P90");
    const group=RG[S.grp], rules=CFG.profitability;
    const how=historical?(overall()?"Overall compares all eligible stocks in each market on the same "+S.hist.years+"-year buy-and-hold CAGR, regardless of history group. Without this chart window a stock has no position. Profiles still use the stock's original group.":group.window_years?"Buy once and hold over the Drawdown Map's "+group.window_years+"-year window. Start at the last observed week on or before the anniversary and value the holding at the latest chart price. Annualize over the elapsed weeks.":"This history group has no comparable buy-and-hold window."):
      "Historical, Walk-Forward, Close Below: buy after the first P90 or P95 close in each episode, at the next week's open or its documented fallback. At 52, 156 and 260 weeks, average the completed entries just as in Results.";
    const example=historical?"Beat index 2/2 means the stock beat its local index in both halves of the last decade. Open the stock to see both annual returns and the weaker margin. A tie is not a win; missing prices are not a loss. Filters never renumber the CAGR ranking.":
      "Avg/yr is the mean of each completed entry's annualized return over 1, 3 or 5 nominal years. The details also show the mean without the best entry; a single episode leaves no sample for this test. P90 and P95 can be the same purchase.";
    const eligible=historical?"At least "+rules.min_entries+" valid purchases, "+Math.round(rules.min_coverage*100)+"% observation, "+Math.round(rules.min_benchmark_coverage*100)+"% index coverage, "+Math.round(rules.min_mae_coverage*100)+"% measured paths and "+CFG.normalization.min_assets+" comparable stocks. Excluded funds and critical data are not ranked.":
      "Each badge uses its own measured episodes: "+STAT.eligible_min+"+ eligible, "+STAT.provisional_min+"\u2013"+(STAT.eligible_min-1)+" provisional, fewer than "+STAT.provisional_min+" not evaluated. For zone exits, all signals need "+followWeeks+" weeks of follow-up; non-exits stay in the sample. Missing closes before exit are not filled.";
    return '<div class="pfs-method-body"><section><h4>How to read this list</h4><p>'+esc(how)+'</p><p>'+esc(example)+'</p></section>'+
      '<section><h4>Profiles</h4><dl class="pfs-rules">'+ids.map(id=>'<dt>'+esc(BADGES[id][0])+'</dt><dd>'+esc(BADGES[id][2]())+'</dd>').join("")+'</dl></section>'+
      '<details><summary>Eligibility and limits</summary><p>'+esc(eligible)+' Returns include dividends and splits. Holdings overlap and the watchlist excludes delisted companies. No demonstrated predictive power.</p></details></div>';
  }
  function renderBoard(){
    if(D.error||!R.length){
      board.innerHTML='<div class="dq-shell"><div class="pfs-error">Profitability data is unavailable in this run'+(D.error?': '+esc(D.error):'.')+'</div></div>';
      return false;
    }
    board.innerHTML='<div class="dq-shell"><header class="pfs-hero"><div class="pfs-id">'+
      '<h2>Profitability<span class="pfs-ver" title="'+esc("Methodology v"+D.v+" \u00b7 generated "+D.generated)+'">v'+esc(D.v)+'</span></h2>'+
      '<p class="pfs-lede"></p>'+
      '<p class="pfs-nf" title="'+esc(NOT_FORECAST+" "+NF_CHECK)+'">\u26a0 Historical description, no demonstrated predictive power</p></div>'+
      '<button type="button" class="pfs-info" data-method="1" title="Formulas, groups, normalization, data rules, limits and revisions"><b>i</b>Methodology</button></header>'+
      '<div class="pfs-bar"></div>'+
      '<div class="pfs-filters pfs-more" id="pfs-more" hidden><div class="pfs-sector-wrap"></div>'+
      '<div class="pfs-chips pfs-bdgs" role="group" aria-label="Classification"></div>'+
      '<div class="pfs-mins"></div></div><div class="pfs-readout" aria-live="polite"></div>'+
      '<div class="dq-table-wrap"><table class="dq-table pfs-table"><thead></thead><tbody></tbody></table></div></div>';
    table=board.querySelector(".pfs-table"); tbody=table.querySelector("tbody");
    refresh();
    board.addEventListener("click",e=>{
      const t=e.target.closest&&e.target.closest("button,th[data-sort],tr.pfs-row");
      if(!t) return;
      if(t.dataset.view){ if(S.view!==t.dataset.view){ S.view=t.dataset.view; } refresh(); return; }
      if(t.dataset.mk){ S.mk=t.dataset.mk; refresh(); return; }
      if(t.dataset.overallH){ S.hist.years=t.dataset.overallH; S.hist.sort="rank"; S.hist.dir="asc"; refresh(); board.querySelector('[data-overall-h="'+S.hist.years+'"]').focus(); return; }
      if(t.dataset.hz){ S.hz=t.dataset.hz; savePrefs(); refresh(); return; }
      if(t.dataset.zone){ S.entry.zone=t.dataset.zone; savePrefs(); refresh(); return; }
      if(t.dataset.grp){ S.grp=t.dataset.grp; refresh(); return; }
      if(t.dataset.bdg){ const f=V(), id=t.dataset.bdg, s=f.bdg[id]||0, n=s===0?1:s===1?-1:0; if(n) f.bdg[id]=n; else delete f.bdg[id]; controls(); renderRows(); return; }
      if(t.dataset.elig){ const f=V(); f.elig=!f.elig; controls(); renderRows(); return; }
      if(t.hasAttribute("data-both-halves")){ S.hist.bothHalves=!S.hist.bothHalves; refresh(); board.querySelector("[data-both-halves]").focus(); return; }
      if(t.dataset.clear){
        S.sec=""; S.hist.bothHalves=false; for(const f of [S.hist,...Object.values(S.entry.m)]){ f.bdg={}; f.min={}; if("elig" in f) f.elig=false; }
        if(search&&search.value){ search.value=""; search.dispatchEvent(new Event("input",{bubbles:true})); }
        minsView=null; refresh(); return;
      }
      if(t.dataset.pfs){ openDetail(t.dataset.pfs); return; }
      if(t.dataset.method){ openMethod(); return; }
      if(t.dataset.more){ S.more=!S.more; t.setAttribute("aria-expanded",String(S.more)); board.querySelector(".pfs-more").hidden=!S.more; return; }
      if(t.matches("th[data-sort]")){ const f=V(), k=t.getAttribute("data-sort"), h=t.dataset.returnH;
        if(overall()&&k.startsWith("last")) S.hist.years=k.slice(4);
        if(k===f.sort&&(!h||h===S.hz)) f.dir=f.dir==="asc"?"desc":"asc"; else { f.sort=k; f.dir=(k==="rank"||k==="asset"||/\.(maew|exit)$/.test(k))?"asc":"desc"; }
        if(h) S.hz=h;
        if(S.view!=="hist") savePrefs();
        refresh(); table.querySelector('th[data-sort="'+k+'"]'+(h?'[data-return-h="'+h+'"]':'')).focus(); return; }
      if(t.matches("tr.pfs-row")) openDetail(t.getAttribute("data-key"));
    });
    board.addEventListener("keydown",e=>{ if(e.target.matches("th[data-sort]")&&(e.key==="Enter"||e.key===" ")){ e.preventDefault(); e.target.click(); } });
    board.addEventListener("change",e=>{ const t=e.target;
      if(t.hasAttribute("data-group-select")){
        if(S.view==="hist"){
          const next=t.value==="overall";
          if(next!==S.hist.overall){ S.hist.sort="rank"; S.hist.dir="asc"; }
          S.hist.overall=next;
        }
        if(t.value!=="overall") S.grp=t.value;
      }
      else if(t.hasAttribute("data-sector")) S.sec=t.value;
      else if(t.hasAttribute("data-order")){ V().sort=t.value; V().dir=t.value==="asset"||/\.(maew|exit)$/.test(t.value)?"asc":"desc"; savePrefs(); }
      else return;
      refresh(); board.querySelector(t.hasAttribute("data-group-select")?"[data-group-select]":t.hasAttribute("data-sector")?"[data-sector]":"[data-order]").focus();
    });
    board.addEventListener("input",e=>{
      const t=e.target; if(!t.dataset.min) return;
      const v=t.value.trim()===""?null:Number(t.value);
      V().min[t.dataset.min]=isNum(v)?v:null; renderRows();
    });
    return true;
  }

  /* ---- details dialog ---- */
  let modal=null;
  const td=(v,cls)=>'<td class="v '+(cls||"")+'">'+v+'</td>';
  function tableHtml(head,rows){
    return '<div class="fd-table-wrap"><table class="fd-table"><thead><tr>'+head.map((h,i)=>'<th'+(i?' class="r"':'')+'>'+h+'</th>').join("")+'</tr></thead><tbody>'+rows.join("")+'</tbody></table></div>';
  }
  const trow=(label,cells,tip)=>'<tr><td'+(tip?' title="'+esc(tip)+'"':'')+'>'+label+'</td>'+cells.join("")+'</tr>';
  const noteHtml=(cls,title,text)=>'<div class="fd-note '+cls+'"><b>'+esc(title)+'</b>'+esc(text)+'</div>';
  function profBox(a){
    const p=a.prof, g=RG[p.g]||{}, m=MK[a.mk]||{}, br=!!m.cdi;
    const hs=Object.keys(p.h||{}).sort(), iss=histIssues(a);
    let html='<div class="fd-box"><h4>Balanced score \u00b7 not the return rank</h4><div class="pfs-big"><strong>'+num(p.score,1)+'</strong><span>'+
      (isNum(p.score)?'rank '+p.rank+' of '+p.rank_n+' in the '+esc(GL(p.g))+' ranking ('+esc(m.label)+')'+(isNum(p.pct)?' \u00b7 percentile '+p.pct.toFixed(1):'')+
        (p.xrank!=null?' \u00b7 combined balanced-score position '+p.xrank+' of '+p.xrank_n:''):esc(p.why||"No comparable score"))+'</span></div>'+
      '<p>'+(p.win?'Common '+p.win.y+'-year window: entries from '+esc(p.win.from)+' to the last complete week '+esc(p.win.to)+'. ':'')+'Score basis: '+esc(g.basis||"")+'. Benchmark: '+esc(m.bench?m.bench.label:"")+'. Nominal '+esc(m.currency||"")+' returns. '+esc(NOT_FORECAST)+'</p>'+
      (iss.length?'<div class="fd-notes">'+noteHtml("gap","Data quality",iss.join(" "))+'</div>':'');
    if(hs.length){
      const R_=(label,f,tip)=>trow(label,hs.map(h=>td(f(p.h[h]||{}))),tip);
      html+=tableHtml(["Any week"].concat(hs.map(h=>h+"Y"+(h==="1"?" (info)":""))),[
        R_("Valid / expected entries",s=>s.n+" / "+s.exp),
        R_("Coverage",s=>isNum(s.cov)?(s.cov*100).toFixed(1)+"%":DASH),
        R_("Non-overlapping holding periods",s=>s.nonov==null?DASH:s.nonov,"Holding periods that do not overlap. They still share market regimes and crises, so they are not independent observations."),
        R_("Entry period",s=>s.from?month(s.from)+" \u2192 "+month(s.to):DASH),
        R_("Median CAGR",s=>'<span class="'+tone(s.med)+'">'+pct(s.med)+'</span>'),
        R_("Mean CAGR",s=>pct(s.mean)),
        R_("P25 CAGR (downside)",s=>pct(s.p25)),
        R_("Worst CAGR",s=>pct(s.worst)),
        R_("Worst total return",s=>pct(s.wtr)),
        R_("Win rate (total return > 0)",s=>rate(s.win,1)),
        R_("Beat the benchmark",s=>rate(s.out,1)+(s.cmp!=null?' <small>('+s.cmp+')</small>':'')),
        R_("Median excess return (paired)",s=>'<span class="'+tone(s.ex)+'">'+pp(s.ex)+'/yr</span>',"Median of each entry's CAGR minus the benchmark's CAGR over the same weeks."),
        R_("Median MAE",s=>loss(s.mae),"Deepest weekly close below the entry price during the holding period."),
        R_("P90 MAE",s=>loss(s.mae90)),
        R_("Worst MAE",s=>loss(s.maew)),
        R_("Losses deeper than 20% / 30%",s=>rate(s.m20,1)+" / "+rate(s.m30,1)),
        br?R_("CDI median CAGR \u00b7 beat CDI",s=>s.cdi_n?pct(s.cdi)+" \u00b7 "+rate(s.cdi_beat,0):DASH,"Information only: the CDI accrued over each entry's own sessions."):"",
        R_("Real median CAGR (info)",s=>s.real_n?pct(s.real)+' <small>('+s.real_n+')</small>':DASH,"Deflated by the monthly CPI where it covers both months. Information only."),
        R_("Eligibility",s=>s.ok?'<span class="pos">eligible</span>':'<span title="'+esc(s.why||"")+'">'+esc(s.why||"not eligible")+'</span>')
      ]);
      const scored=Object.keys(g.score_horizons||{}).filter(h=>p.h[h]&&p.h[h].s);
      if(scored.length){
        const PL=[["med","median_cagr","Median CAGR","med"],["p25","downside_p25","P25 CAGR","p25"],["out","outperformance","Outperformance rate","out"],["mae","resilience_mae","Median MAE (lower is better)","mae"]];
        const rows=[];
        scored.forEach(h=>{ const s=p.h[h];
          PL.forEach(([sk,wk,label,raw])=>{ const sc=s.s[sk], w=PW[wk];
            rows.push(trow(h+"Y \u00b7 "+label,[td(raw==="out"?rate(s[raw],1):raw==="mae"?loss(s[raw]):pct(s[raw])),td(num(sc,1)),td(w.toFixed(2)),td(isNum(sc)?(sc*w).toFixed(1):DASH)])); });
          rows.push('<tr class="tot"><td>P'+h+'Y</td>'+td("")+td("")+td("")+td(num(s.sc,1))+'</tr>'); });
        rows.push('<tr class="tot"><td>Profitability Score = '+esc(Object.entries(g.score_horizons).map(([h,w])=>w+" \u00d7 P"+h+"Y").join(" + "))+'</td>'+td("")+td("")+td("")+td(num(p.score,1))+'</tr>');
        html+='<h4 style="margin-top:12px">Score build-up</h4>'+tableHtml(["Pillar","Raw","Score 0\u2013100","Weight","Contribution"],rows)+
          '<p>Each score is the percentile position among the '+scored.map(h=>(D.pop.prof[a.mk][p.g][h]||[]).length+" assets of the "+GL(p.g)+" "+h+"Y ranking").join(" and ")+'.</p>';
      }
    }
    return html+'</div>';
  }
  function entryBox(a){
    const s=a.strat, ref=(s.ref||{}).d||{}, cols=[];
    ZONES.forEach(z=>HZ.forEach(h=>cols.push([z,h])));
    const c=f=>cols.map(([z,h])=>{ const q=zd(a,z,h); return td(q.n?f(q,z,h):DASH); });
    let html='<div class="fd-box"><h4>Entry performance \u00b7 P90/P95 Walk-Forward</h4>'+
      '<p>Historical Walk-Forward from '+esc(s.wf_start||DASH)+'. The return rows below use the same completed holdings, nominal years and averages as Drawdown Map Results (Close Below). '+
      (s.dq&&isNum(s.dq.cov)?'Signal-period weeks observed: '+s.dq.cov.toFixed(1)+'%. ':'')+'</p>';
    const notes=[];
    ZONES.forEach(z=>{ const iss=Array.from(new Set(HZ.flatMap(h=>zoneIssues(a,z,h)))); if(iss.length) notes.push(noteHtml("gap",z+" data quality",iss.join(" "))); });
    if(a.prof.code==="data"&&s.dq&&s.dq.ok&&s.wf_start) notes.push(noteHtml("proxy","Different samples","The entry statistics use the Walk-Forward signal period, which passes its data rule; the Historical Profitability window does not ("+(a.prof.why||"")+")."));
    if(notes.length) html+='<div class="fd-notes">'+notes.join("")+'</div>';
    html+=tableHtml(["Entries"].concat(cols.map(([z,h])=>z+" \u00b7 "+h+"Y")),[
      trow("Signals \u00b7 completed \u00b7 maturing",cols.map(([z,h])=>td(zone(a,z).tot+" \u00b7 "+(zd(a,z,h).n||0)+" \u00b7 "+mat(a,z,h)[0]))),
      trow("Reliability",cols.map(([z,h])=>{ const q=zd(a,z,h); return td(q.n?meter(q.n)+'<small>'+esc(REL[relLevel(q.n)][0])+'</small>':'<small>'+esc(reason(a,z,h)[0])+'</small>'); })),
      trow("Avg per year",c(q=>'<span class="'+tone(q.map.ann)+'">'+erPct(q.map.ann)+'</span>')),
      trow("Avg total return",c(q=>erPct(q.map.end))),
      trow("Any week, same period (avg/yr)",cols.map(([z,h])=>td(ref[h]?.map?erPct(ref[h].map.ann):DASH))),
      trow("vs any week",c(q=>'<span class="'+tone(q.map.edge)+'">'+erEdge(q.map.edge)+'/yr</span>'),"Zone average per year minus the Any week average per year."),
      trow("Median excess over the local index (actual days, paired)",c(q=>pp(q.ex)+'/yr')),
      trow("Beat the benchmark",c(q=>rate(q.out,0))),
      trow("Win rate",c(q=>Math.round(q.map.win)+"%")),
      trow("Median max loss (covered paths)",c(q=>loss(q.mae)),MAXLOSS_TIP),
      trow("Worst observed loss after buying",c(q=>lossText(q)),MAXLOSS_TIP),
      trow("Entries with their path observed",c(q=>rate(q.pth,0)),"Share of the entries with "+Math.round((CFG.path_coverage||.9)*100)+"% or more of their holding path observed.")
    ]);
    const fr=z=>zone(a,z).fr||{};
    html+='<h4 style="margin-top:12px">Recovery after the entry (entries with 12 months complete)</h4>'+tableHtml(["Zone","Entries","Median weeks to +"+Math.round(REC.target*100)+"%","Within 13 \u00b7 26 \u00b7 52 weeks","Median MAE before the target"],
      ZONES.map(z=>{ const q=fr(z); return trow(z,[td(q.n+(q.excl?' <small>('+q.excl+' excl.)</small>':'')),td(q.n?(isNum(q.med)?q.med.toFixed(1):"not reached"):DASH),
        td(q.n?rate(q.hit13,0)+" \u00b7 "+rate(q.hit26,0)+" \u00b7 "+rate(q.hit52,0):DASH),td(loss(q.mae_before))]); }));
    ZONES.forEach(z=>{ const zz=zone(a,z), sig=zz.signals||[], drop=zz.drop||[];
      if(sig.length) html+='<p><b>'+z+'</b> signals in the score set, with 3Y and 5Y exits observed (week \u00b7 line \u00b7 adjusted fill price):</p><div class="pfs-signals">'+sig.map(x=>'<span>'+esc(x[0])+' \u00b7 '+x[1]+'% \u00b7 '+num(x[2],2)+'</span>').join("")+'</div>';
      if(drop.length) html+='<p><b>'+z+'</b> entries kept out of the scores (an exit week was not observed; the carried previous close is never used as an exit). They stay in every horizon whose exit was observed:</p><div class="pfs-signals">'+drop.map(x=>'<span>'+esc(x[0])+' \u00b7 '+esc(x[1].map(h=>h+"Y").join(" + "))+' exit unobserved</span>').join("")+'</div>'; });
    return html+'</div>';
  }
  function scoreBox(a){
    const s=a.strat, cols=[];
    ZONES.forEach(z=>["3","5"].forEach(h=>cols.push([z,h])));
    const c=(f)=>cols.map(([z,h])=>td(f(zh(a,z,h),zone(a,z),z,h)));
    const combined=isNum(s.score)?(s.kind==="combined"?"Combined":"Partial \u00b7 "+s.kind+" only")+" \u00b7 "+s.status+" \u00b7 rank "+s.rank+" of "+s.rank_n:(s.why||"No comparable score");
    let html='<div class="fd-box"><h4>Entry scores \u00b7 relative position, informational</h4>'+
      '<p>Relative positions among the assets of '+esc((MK[a.mk]||{}).label||a.mk)+' with '+STAT.provisional_min+'+ episodes in the score set and a peer group of '+CFG.normalization.min_assets+'. Score set: episodes with a valid execution and both 3Y and 5Y exits observed. They describe past entries; they are not evidence that future entries will outperform. Strategy ('+ZW.P90+' \u00d7 P90 + '+ZW.P95+' \u00d7 P95): '+(isNum(s.score)?'<b>'+num(s.score,1)+'</b> \u2014 ':'no score \u2014 ')+esc(combined.replace(/\.\s*$/,""))+'.</p>';
    html+=tableHtml(["Score set: 3Y and 5Y exits observed"].concat(cols.map(([z,h])=>z+" \u00b7 "+h+"Y")),[
      trow("Signals \u00b7 executed \u00b7 score set",cols.map(([z,h])=>td(h==="3"?zone(a,z).tot+" \u00b7 "+zone(a,z).fill+" \u00b7 "+zone(a,z).ns:""))),
      trow("Kept out: an exit week unobserved",cols.map(([z,h])=>td(h==="3"?String((zone(a,z).drop||[]).length):"")),"Executed entries whose 3Y or 5Y exit week was not observed. They stay in the descriptive statistics of every horizon whose exit was observed, and in the 5Y risk readings when the 5Y exit was."),
      trow("5Y risk set (Low/High Risk, Extreme loss)",cols.map(([z,h])=>td(h==="5"?String(zone(a,z).n5):"")),"Every episode with its 5Y exit observed, whatever its 3Y exit."),
      trow("Zone score status",cols.map(([z,h])=>td(h==="3"?esc((ZCODE[zone(a,z).code]||zone(a,z).code||"")):""))),
      trow("Entries with their path observed",cols.map(([z,h])=>{ const p=((zone(a,z).dq||{}).path||{})[h]; return td(isNum(p)?p.toFixed(0)+"%":DASH); }),"Share of the score-set episodes with "+PATHMIN+"% or more of their holding path observed at that horizon; the zone needs "+Math.round(DATA.min_path_share*100)+"% at 3Y and at 5Y."),
      trow("Median CAGR",c(q=>'<span class="'+tone(q.med)+'">'+pct(q.med)+'</span>')),
      trow("Any-week median CAGR (score set)",cols.map(([z,h])=>td(pct(((s.ref||{})[h]||{}).med))),"Every eligible week of the same Walk-Forward period with both 3Y and 5Y exits observed: "+((s.ref||{}).n||0)+" weeks"+((s.ref||{}).miss?" ("+s.ref.miss+" kept out for an unobserved exit)":"")+"."),
      trow("Uplift vs any week",c(q=>'<span class="'+tone(q.up)+'">'+pp(q.up)+'/yr</span>')),
      trow("Win rate",c(q=>rate(q.win,0))),
      trow("Median MAE",c(q=>loss(q.mae))),
      trow("Pillar scores (CAGR \u00b7 uplift \u00b7 win \u00b7 MAE)",c(q=>q.s&&[q.s.med,q.s.up,q.s.win,q.s.mae].some(isNum)?[q.s.med,q.s.up,q.s.win,q.s.mae].map(v=>num(v,0)).join(" \u00b7 "):DASH)),
      '<tr class="tot"><td>Zone<sub>H</sub> score</td>'+c(q=>num(q.sc,1)).join("")+'</tr>',
      '<tr class="tot"><td>Zone score (0.4 \u00d7 3Y + 0.6 \u00d7 5Y)</td>'+cols.map(([z,h])=>td(h==="5"?num(zone(a,z).s,1):"")).join("")+'</tr>'
    ]);
    return html+'<p>Zone<sub>H</sub> = '+esc(Object.entries(SW).map(([k,v])=>v.toFixed(2)+" \u00d7 "+({median_cagr:"S(median CAGR)",uplift:"S(uplift)",win_rate:"S(win rate)",risk_mae:"S\u2193(median MAE)"})[k]).join(" + "))+'. The 3Y and 5Y indicators use the same score-set episodes.</p></div>';
  }
  const ZCODE={excluded:"not ranked",data:"data quality",short:"history under 5 years",none:"no signal",maturing:"maturing",sample:"under "+STAT.provisional_min+" episodes",group:"no peer group of "+(CFG.normalization||{}).min_assets,scored:"scored"};
  function checksHtml(list,h){
    return '<ul class="pfs-checks">'+(list||[]).map(c=>{ const f=CHECKS[c[0]], d=f?f(h):[c[0],"",""];
      return '<li class="'+(c[2]?'ok':'no')+'">'+esc(d[0])+': <b>'+(c[1]==null?"not reached":esc(c[1])+d[2])+'</b> (rule '+esc(d[1])+')</li>'; }).join("")+'</ul>';
  }
  function badgeBox(a){
    const row=id=>{ const e=(a.eval||{})[id]||{state:"na"}, d=BADGES[id];
      let body='';
      if(e.zones){
        /* 1.2.0: each zone's evidence tier (eligible, provisional, insufficient) and what kept it from a badge */
        body=ZONES.map(z=>{ const q=e.zones[z]||{state:"na"};
          const tier=q.tier==="insufficient"?(q.data?"data quality \u00b7 ":"")+"insufficient evidence ("+q.n+" of "+q.min+" episodes)":
            q.tier?q.tier+" \u00b7 "+q.n+" episode"+(q.n===1?"":"s"):"";
          const label=q.state==="na"?(q.tier==="insufficient"?(q.data?"data quality":"insufficient"):"not evaluated"):q.state;
          return '<div><b>'+z+'</b> <span class="pfs-state '+q.state+(q.data&&q.state==="na"?' dq':'')+'">'+label+'</span> '+(tier?'<span class="pfs-tierlbl'+(q.tier==="provisional"?' prov':'')+'">'+esc(tier)+'</span> ':'')+
            (q.checks?checksHtml(q.checks,"5"):'<small>'+esc(q.why?q.why+(q.data?" Data quality prevented the evaluation.":""):"")+'</small>')+'</div>'; }).join("");
        if(e.conflict) body+='<p class="neg">Withheld: contradicted by High Historical Risk in '+esc(e.conflict.join(", "))+'.</p>';
      } else body=e.checks?checksHtml(e.checks,e.h):'<small>'+esc(e.why||"")+'</small>';
      const won=(a.badges||[]).filter(x=>x.id===id), provOnly=won.length&&won.every(x=>x.prov);
      return trow('<b>'+esc(d[0])+'</b><br><small>'+esc(d[1])+(e.h?" \u00b7 "+e.h+"Y":"")+'</small>',['<td><span class="pfs-state '+e.state+'">'+(e.state==="na"?"not evaluated":e.state+(provOnly?" \u00b7 prov.":""))+'</span></td>','<td class="b">'+body+'<div><small>'+esc(d[2]())+'</small></div></td>']);
    };
    const alerts=(a.alerts||[]).map(al=>noteHtml("gap","\u26a0 Extreme loss \u00b7 "+al.zone,alertText(al))).join("");
    return '<div class="fd-box"><h4>Profile criteria</h4>'+tableHtml(["Profile","State","Criteria and values"],(S.view==="hist"?HIST_B:ENTRY_B).map(row))+
      (S.view!=="hist"&&alerts?'<div class="fd-notes">'+alerts+'</div>':'')+'</div>';
  }
  function fullBox(a){
    const f=a.prof.full||{}, hs=Object.keys(f).sort(), br=!!(MK[a.mk]||{}).cdi;
    const R_=(label,fn,tip)=>trow(label,hs.map(h=>td(fn(f[h]||{}))),tip);
    return '<div class="fd-box"><h4>Full history \u00b7 for consultation (not scored)</h4>'+tableHtml(["Any week"].concat(hs.map(h=>h+"Y")),[
      R_("Valid / expected entries",s=>s.n+" / "+s.exp),R_("Entry period",s=>s.from?month(s.from)+" \u2192 "+month(s.to):DASH),
      R_("Non-overlapping holding periods",s=>s.nonov==null?DASH:s.nonov,"They still share market regimes and crises: not independent observations."),R_("Median CAGR",s=>pct(s.med)),R_("P25 CAGR",s=>pct(s.p25)),
      R_("Win rate",s=>rate(s.win,1)),R_("Beat the benchmark",s=>rate(s.out,1)),R_("Median excess return (paired)",s=>pp(s.ex)+"/yr"),
      R_("Median MAE",s=>loss(s.mae)),br?R_("CDI median CAGR",s=>pct(s.cdi)):"",R_("Real median CAGR (info)",s=>pct(s.real))])+
      '<p>Assets with different histories are not comparable here: the scores use only the common windows.</p></div>';
  }
  function dataBox(a){
    const notes=[], s=a.strat;
    if(a.x) notes.push(noteHtml("gap","Not ranked",a.x));
    if(a.dq.crit.length) notes.push(noteHtml("gap","Critical data",a.dq.crit.join(", ")+": not scored; see Data Quality."));
    if(a.dq.warn.length) notes.push(noteHtml("proxy","Data warnings",a.dq.warn.join(", ")+" (see Data Quality)."));
    if(a.div===0) notes.push(noteHtml("proxy","Dividends","No dividend or split adjustment in the window: right for a non-payer; otherwise total return may be understated."));
    return '<div class="fd-box"><h4>Data</h4><dl class="fd-kv"><dt>Source</dt><dd>'+esc(a.fonte||DASH)+'</dd><dt>Adjustment</dt><dd>'+esc(a.adj||DASH)+'</dd>'+
      '<dt>History</dt><dd>'+esc(a.start)+' \u2192 '+esc(a.end)+' ('+num(a.years,1)+' years, '+esc(GL(a.hs))+')</dd>'+
      (a.div!=null?'<dt>Ex-date adjustments in the window</dt><dd>'+a.div+'</dd>':'')+
      '<dt>Walk-Forward signal period</dt><dd>'+(s.wf_start?esc(s.wf_start)+' \u2192 '+esc(a.end)+(s.dq&&isNum(s.dq.cov)?' \u00b7 '+s.dq.cov.toFixed(1)+'% of the weeks observed (minimum '+Math.round(DATA.min_signal_coverage*100)+'%)':''):'none (under 5 years of history)')+'</dd>'+
      ZONES.map(z=>{ const p=(zone(a,z).dq||{}).path||{}; return ["3","5"].some(h=>isNum(p[h]))?'<dt>'+z+' score-set entries with their path observed</dt><dd>'+["3","5"].map(h=>h+"Y "+(isNum(p[h])?p[h].toFixed(0)+"%":DASH)).join(" \u00b7 ")+' (minimum '+Math.round(DATA.min_path_share*100)+'% at each)</dd>':''; }).join("")+
      '</dl>'+(notes.length?'<div class="fd-notes" style="margin-top:10px">'+notes.join("")+'</div>':'')+'</div>';
  }
  /* methodology: the header button opens it in a dialog */
  let mmodal=null;
  function openMethod(){
    if(!mmodal){
      mmodal=document.createElement("dialog"); mmodal.className="pfs-modal pfs-mmodal"; mmodal.setAttribute("aria-label","Profitability methodology");
      document.body.appendChild(mmodal);
      mmodal.addEventListener("click",e=>{ if(e.target===mmodal||e.target.closest(".fd-x")) mmodal.close(); });
    }
    mmodal.innerHTML='<div class="fd-card"><div class="fd-head"><div class="fd-title"><span class="fd-kicker">Profitability \u00b7 methodology v'+esc(D.v)+' \u00b7 generated '+esc(D.generated)+'</span>'+
      '<span class="nm">'+(S.view==="hist"?"How historical returns are ranked":"How entries are compared")+'</span></div><button type="button" class="fd-x" aria-label="Close">\u00d7</button></div>'+methodHtml()+'</div>';
    if(!mmodal.open) mmodal.showModal();
    mmodal.scrollTop=0;
  }
  function rowFor(k){ return Array.prototype.find.call(document.querySelectorAll(".asset-row"),r=>(r.getAttribute("data-ticker")||"").toLowerCase()===k.toLowerCase()); }
  const metric=(label,value,sub)=>'<div><dt>'+esc(label)+'</dt><dd>'+esc(value)+'</dd>'+(sub?'<small>'+esc(sub)+'</small>':'')+'</div>';
  function halvesDetail(a){
    const c=a.prof.halves, index=indexName(a.mk);
    if(c.why) return '<p><b>Beat '+esc(index)+' in two periods:</b> '+esc(halvesReason[c.why])+'.</p>';
    return '<details><summary>Beat '+esc(index)+': '+c.wins+'/2 \u00b7 weakest margin '+esc(pp(c.worst_edge,2))+'/yr</summary>'+
      tableHtml(["Chart weeks","Stock / yr",esc(index)+" / yr","Lead / yr"],c.periods.map((v,i)=>
        trow(esc(c.weeks[i])+" \u2192 "+esc(c.weeks[i+1]),[td(pct(v.asset,2)),td(pct(v.index,2)),td(pp(v.edge,2))])))+
      '<p>Two historical periods, not a forecast or a measure of business solvency.</p></details>';
  }
  function historicalSummary(a){
    const p=a.prof,h=weeklyH(a),s=st(a,h)||{},hold=activeHold(a),rank=histRank(a),issues=histIssues(a);
    const rankText=rank!=null?(overall()?"Overall "+S.hist.years+"Y rank ":"Return rank ")+rank+" of "+
      (overall()?hold.rank_n:p.rank_n)+" in "+MK[a.mk].label+(overall()?"":" \u00b7 "+GL(p.g)):
      shortOverall(a)?missingWindow():p.why||"Not ranked";
    const period=q=>"Weeks of "+q.from+" to "+q.to+(q.carried?" (carried close at window edge)":"");
    const profiles=a.badges.filter(b=>HIST_B.includes(b.id));
    return '<section class="pfs-summary"><h3>Long-term shareholder return</h3><p>'+
      esc(rankText)+'</p><dl>'+
      (overall()?"":metric("Buy and hold"+(p.win?" \u00b7 "+p.win.y+"Y":""),hold?chartCagrText(hold.display)+"/yr":"Not measured",hold?period(hold):"No comparable window"))+
      OVERALL_YEARS.map(y=>metric(y+"Y CAGR",isNum(p.recent[y])?chartCagrText(p.recent[y])+"/yr":"Not available",
        overall()&&S.hist.years===y&&hold?"Rank window \u00b7 "+period(hold):"Through the latest Drawdown Map quote")).join("")+'</dl>'+
      (isNum(s.med)?'<p>Separately, the median '+h+'Y weekly purchase earned <b>'+pct(s.med)+'/yr</b>. It does not set the rank.</p>':'')+
      halvesDetail(a)+
      (profiles.length?'<div class="pfs-profile-list">'+profiles.map(b=>badgeHtml(b,true)).join(" ")+'</div>':'')+
      (issues.length?noteHtml("gap","Data quality",issues.join(" ")):'')+'</section>';
  }
  function entrySummary(a,z){
    const h=S.hz,q=zd(a,z,h),zz=zone(a,z),x=zz.exit,b=rd(a,h),al=alertOf(a,z),issues=zoneIssues(a,z,h);
    const fraction=x.n?x.deep+" of "+x.n+" prolonged and deep P95 spells":"";
    const sole=zone(a,"P90").only_signal, shared=sole&&sole===zone(a,"P95").only_signal;
    const sensitivity=HZ.map(y=>{const r=zd(a,z,y);return trow(y+"Y",[td(r.n||0),td(!r.map?"No completed entry":r.n===1?"No remaining entry":pct(r.map.without_best,2)+"/yr")]);});
    return '<section class="pfs-summary"><h3>'+z+' \u00b7 Historical entry returns</h3><p>'+
      esc(a.x?"Not ranked: "+a.x:"Walk-Forward \u00b7 Close Below \u00b7 "+zz.tot+" signals, "+zz.fill+" fills")+'</p>'+
      (!a.x?'<dl>'+HZ.map(y=>{const r=zd(a,z,y); return metric(y+"Y avg per year",r.map?erPct(r.map.ann):"Not measured",
        r.map?erPct(r.map.end)+" total \u00b7 "+r.n+" of "+zz.fill+" fills completed":reason(a,z,y)[0]);}).join("")+'</dl>'+
        (shared?'<p><b>One shared signal:</b> P90 and P95 both triggered in the week of '+esc(sole)+'. These are not two separate episodes.</p>':'')+
        (q.n===1?'<p><b>One completed episode at '+h+'Y:</b> insufficient evidence of repeatability.</p>':'')+
        '<details><summary>Without the best entry</summary>'+tableHtml(["Horizon","Completed","Average / yr after removing one best entry"],sensitivity)+
        '<p>Sensitivity only. The Drawdown Map averages above still include all completed entries.</p></details>'+
        (q.map?'<p><b>'+h+'Y:</b> '+erEdge(q.map.edge)+'/yr vs any week ('+erPct(b.map.ann)+'/yr) \u00b7 '+Math.round(q.map.win)+'% wins \u00b7 worst loss '+lossText(q)+' \u00b7 '+esc(REL[relLevel(q.n)][0])+'</p>':'')+
        '<p><b>Exit from the signal line:</b> '+esc(exitText(x))+(x.n?' \u00b7 '+(x.n-x.no_exit)+'/'+x.n+' exited within '+followWeeks+' weeks; deepest move '+num(x.depth_pp)+' pp beyond the line.':'')+
        (z==="P95"&&fraction?' '+esc(fraction)+'.':'')+'</p><small>'+esc([isNum(zz.per_decade)?num(zz.per_decade)+" signals per decade":null,x.young?x.young+" still maturing":null,x.lost?x.lost+" missing paths":null,x.initial?x.initial+" already below at start":null].filter(Boolean).join(" \u00b7 "))+'</small>':'')+
      '<div class="pfs-profile-list">'+entryProfiles(a,z).map(p=>entryBadge(p,z,a)).join(" ")+(al?alertHtml(al):"")+'</div>'+
      (issues.length||x.data?noteHtml("gap","Data quality",issues.concat(x.data?["Too few mature spells have observable paths."]:[]).join(" ")):'')+'</section>';
  }
  function openDetail(k){
    const a=A[k]; if(!a) return;
    if(!modal){
      modal=document.createElement("dialog"); modal.className="pfs-modal"; document.body.appendChild(modal);
      modal.addEventListener("click",e=>{
        if(e.target===modal||e.target.closest(".fd-x")){ modal.close(); return; }
        const act=e.target.closest("[data-pfs-act]"); if(!act) return;
        if(act.dataset.pfsAct==="results"){ modal.close(); document.dispatchEvent(new CustomEvent("fm:entry-results",{detail:act.dataset.k})); return; }
        if(act.dataset.pfsAct==="cagr"){ modal.close(); document.dispatchEvent(new CustomEvent("fm:cagr-window",{detail:{key:act.dataset.k,years:Number(act.dataset.years)}})); return; }
        const row=rowFor(act.getAttribute("data-k")), btn=row&&row.querySelector(act.getAttribute("data-pfs-act")==="dd"?".dd-ico":".bt-ico");
        if(btn){ modal.close(); btn.click(); }
      });
    }
    const row=rowFor(k), hasDD=row&&row.querySelector(".dd-ico"), hasBT=row&&row.querySelector(".bt-ico");
    const historical=S.view==="hist";
    const chartYears=historical&&activeHold(a)&&[5,10,20].includes(holdYears())?holdYears():null;
    modal.setAttribute("aria-label","Profitability details of "+k);
    modal.innerHTML='<div class="fd-card"><div class="fd-head"><div class="fd-title"><span class="fd-kicker">Profitability \u00b7 '+esc((MK[a.mk]||{}).label||a.mk)+(a.sec?' \u00b7 '+esc(a.sec):'')+'</span>'+
      '<span class="nm">'+esc(a.name)+'</span><span class="tk">'+esc(k)+'</span>'+
      '<span class="pfs-acts">'+(hasDD?'<button type="button" class="pfs-act" data-pfs-act="'+(chartYears?"cagr":historical?"dd":"results")+'"'+(chartYears?' data-years="'+chartYears+'"':'')+' data-k="'+esc(k)+'">'+(chartYears?"Open "+chartYears+"Y Drawdown Map":historical?"Open Drawdown Map":"Open matching Results")+'</button>':'')+
      (hasBT?'<button type="button" class="pfs-act" data-pfs-act="bt" data-k="'+esc(k)+'">Open RSI backtest</button>':'')+'</span></div>'+
      '<button type="button" class="fd-x" aria-label="Close">\u00d7</button></div><div class="fd-body">'+
      (historical?historicalSummary(a):(curZone()?[curZone()]:ZONES).map(z=>entrySummary(a,z)).join(""))+
      '<details class="pfs-technical"><summary>Supporting numbers and profile criteria</summary>'+
      (historical?profBox(a)+fullBox(a):entryBox(a)+scoreBox(a))+badgeBox(a)+dataBox(a)+'</details></div>'+
      '<div class="fd-foot">Dividend- and split-adjusted, in local currency. Historical results; no demonstrated predictive power.</div></div>';
    const opener=tbody.querySelector('[data-pfs="'+CSS.escape(k)+'"]');
    if(opener&&document.activeElement.getAttribute("data-pfs")!==k) opener.focus({preventScroll:true});
    if(!modal.open) modal.showModal();
    modal.scrollTop=0;
  }

  /* ---- tab ---- */
  function setActive(link){ navLinks.forEach(item=>item.classList.toggle("active",item===link)); }
  let rendered=false;
  function openBoard(){
    if(!rendered){ renderBoard(); rendered=true; }
    document.body.classList.remove("data-contract-open","backtest-open");
    document.body.classList.add("profit-open");
    setActive(tab);
    if(search) search.setAttribute("placeholder","Search ticker, name, or sector");
    if(tbody) renderRows();
    window.scrollTo({top:0,behavior:"smooth"});
  }
  function closeBoard(){
    if(!document.body.classList.contains("profit-open")) return;
    document.body.classList.remove("profit-open");
    if(search&&!document.body.matches(".data-contract-open,.backtest-open")) search.setAttribute("placeholder",normalPlaceholder);
  }
  tab.addEventListener("click",e=>{ e.preventDefault(); openBoard(); });
  navLinks.filter(l=>l!==tab).forEach(l=>l.addEventListener("click",closeBoard));
  if(search) search.addEventListener("input",()=>{ if(document.body.classList.contains("profit-open")&&tbody) renderRows(); });
  /* test hooks: only when a validation page sets window.PFS_TEST=true before this script */
  if(window.PFS_TEST===true) window.PFS_TEST={S,R,view,matches,sorted,openBoard,openDetail,renderRows,refresh,zd,reason,
    rd,bandOf,sortVal,rowFlag,zoneIssues,refIssues,curZone,ecols,entryMins,hasBadge,relLevel,bandDividers,SORT_KEYS,PREF_KEY,
    inMarket,both,cur,openMethod,ALL,zoneClass,eligOnly,
    setView:v=>{ S.view=v; refresh(); }, setZone:z=>{ S.entry.zone=z; savePrefs(); refresh(); }, setMarket:m=>{ S.mk=m; refresh(); }};
})();
"""


BACKTEST_CSS = """
/* ===== BACKTEST (RSI backtest modal) ===== */
.btr-modal{border:none;padding:0;background:transparent;max-width:min(1440px,96vw);width:100%;color:var(--rm-text)}
.btr-modal::backdrop{background:rgba(4,7,11,.7);backdrop-filter:blur(4px)}
.btr-card{--btr-scale:#4da3ff;position:relative;border-radius:16px;background:var(--rm-surface);border:1px solid var(--rm-line);box-shadow:var(--rm-shadow);font-family:"Segoe UI",Inter,system-ui,-apple-system,sans-serif;max-height:92vh;overflow:auto}
.btr-accent{position:absolute;top:0;left:0;right:0;height:3px;background:linear-gradient(90deg,var(--rm-cyan),var(--rm-green) 55%,transparent)}
.btr-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:18px 20px 8px}
.btr-title{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;min-width:0}
.btr-title .nm{font-size:1.25rem;font-weight:800;letter-spacing:-.01em;color:#fff}
.btr-title .tk{font:700 .72rem ui-monospace,Consolas,monospace;color:var(--rm-muted);border:1px solid var(--rm-line);border-radius:6px;padding:3px 8px}
.btr-title .src{flex-basis:100%;font-size:.78rem;color:var(--rm-muted)}
/* the asset's entry setup: weekly RSI (cyan), monthly RSI (blue), RiskD1 gate (green) */
.btr-setup{display:inline-flex;flex-wrap:wrap;align-items:center;gap:6px}
.btr-setup em{font:800 .68rem ui-monospace,Consolas,monospace;font-style:normal;letter-spacing:.1em;text-transform:uppercase;color:var(--rm-muted)}
.btr-setup span{--sc:#26d0e8;padding:3px 10px;border-radius:999px;font:800 .76rem ui-monospace,Consolas,monospace;white-space:nowrap;border:1px solid color-mix(in srgb,var(--sc) 50%,transparent);background:color-mix(in srgb,var(--sc) 13%,transparent);color:color-mix(in srgb,var(--sc) 40%,var(--rm-text))}
.btr-setup .m{--sc:#7aa7ff}.btr-setup .r{--sc:#3ec98a}
.btr-setup i{font-style:normal;font-weight:800;color:var(--rm-dim)}
.btr-x{flex:none;cursor:pointer;width:32px;height:32px;border-radius:8px;border:1px solid var(--rm-line);background:transparent;color:var(--rm-muted);font-size:1.2rem;line-height:1;display:grid;place-items:center}
.btr-x:hover{color:var(--rm-text);border-color:var(--rm-red)}
/* top section: the 1Y statistics and the Filter, then a tile per holding period */
.btr-top{padding:6px 20px 2px}
.btr-top .pos{color:var(--rm-green)}.btr-top .neg{color:var(--rm-red)}.btr-top .warn{color:var(--rm-yellow)}.btr-top .na{color:var(--rm-dim)}
.btr-top em{font-style:normal}
.btr-strip{display:grid;grid-template-columns:repeat(5,minmax(0,1fr)) auto;border:1px solid var(--rm-line);border-radius:12px;background:rgba(255,255,255,.02)}
.btr-stat{min-width:0;padding:11px 14px 12px;border-right:1px solid var(--rm-line)}
.btr-stat .k{display:block;font-size:.8rem;font-weight:700;color:color-mix(in srgb,var(--rm-text) 82%,var(--rm-muted))}
.btr-stat b{display:block;margin-top:5px;font:800 1.2rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums;color:var(--rm-text)}
.btr-stat b.pos{color:var(--rm-green)}.btr-stat b.neg{color:var(--rm-red)}.btr-stat b.warn{color:var(--rm-yellow)}
.btr-stat small{display:block;margin-top:3px;font-size:.68rem;line-height:1.35;color:var(--rm-muted)}
.btr-bar{display:block;height:4px;margin-top:7px;border-radius:2px;background:linear-gradient(90deg,var(--rm-green) var(--w),rgba(255,255,255,.08) var(--w))}
.btr-bar.c{background:linear-gradient(90deg,var(--rm-cyan) var(--w),rgba(255,255,255,.08) var(--w))}
.btr-fcell{display:flex;align-items:flex-start;justify-content:flex-end;padding:11px 12px}
.btr-hzh{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px;margin:14px 0 8px}
.btr-hzh b{font-size:.86rem;font-weight:800;color:var(--rm-text)}
.btr-hzh span{font-size:.7rem;color:var(--rm-muted)}
.btr-tiles{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px}
.btr-tile{--tc:var(--rm-green);display:flex;flex-direction:column;gap:3px;min-width:0;padding:11px 13px 12px;border:1px solid color-mix(in srgb,var(--tc) 26%,var(--rm-line));border-radius:12px;
  background:linear-gradient(160deg,color-mix(in srgb,var(--tc) 10%,transparent),transparent 72%)}
.btr-tile.neg{--tc:var(--rm-red)}
.btr-tile.na{--tc:var(--rm-dim)}
.btr-tile .h{display:flex;justify-content:space-between;align-items:baseline;font:800 .82rem ui-monospace,Consolas,monospace;color:var(--rm-text)}
.btr-tile .h small{font:700 .64rem "Segoe UI",Inter,system-ui,sans-serif;letter-spacing:.06em;text-transform:uppercase;color:var(--rm-muted)}
.btr-tile .avg{margin-top:4px;font:800 1.38rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.btr-tile .md{font-size:.74rem;color:var(--rm-muted)}
.btr-tile .md em{font:700 .76rem ui-monospace,Consolas,monospace}
.btr-tile .py{align-self:flex-start;margin-top:3px;padding:2px 8px;border:1px solid rgba(122,162,255,.3);border-radius:999px;background:rgba(122,162,255,.12);color:#9cc0ff;font:800 .76rem ui-monospace,Consolas,monospace}
.btr-tile .py small{margin-left:2px;font-size:.64rem;opacity:.8}
.btr-tile .wr{display:flex;align-items:baseline;gap:6px;margin-top:6px}
.btr-tile .wr b{font:800 .92rem ui-monospace,Consolas,monospace}
.btr-tile .wr small,.btr-tile .cl{font-size:.68rem;color:var(--rm-muted)}
/* Filter: entry rule and Risk at each fill */
.btr-filter{position:relative;display:flex;flex-direction:column;align-items:flex-end;gap:5px}
.btr-filterbtn{display:flex;align-items:center;gap:9px;margin:0;padding:6px 11px 6px 7px;border:1px solid var(--rm-line);border-radius:10px;background:rgba(255,255,255,.03);color:inherit;font:inherit;text-align:left;cursor:pointer}
.btr-filterbtn:hover,.btr-filter.open .btr-filterbtn{border-color:color-mix(in srgb,var(--rm-cyan) 55%,var(--rm-line))}
.btr-filterbtn:focus-visible{outline:2px solid var(--rm-cyan);outline-offset:2px}
.btr-filter.on .btr-filterbtn{border-color:var(--rm-cyan);background:rgba(38,208,232,.1)}
.btr-filterbtn .fi{display:grid;place-items:center;width:28px;height:28px;border-radius:8px;background:rgba(38,208,232,.12);color:var(--rm-cyan)}
.btr-filterbtn .fi svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:2;stroke-linejoin:round}
.btr-filterbtn .ft{display:flex;flex-direction:column;line-height:1.2}
.btr-filterbtn .ft b{font-size:.8rem;font-weight:800;color:var(--rm-text)}
.btr-filterbtn .ft em{font:700 .7rem ui-monospace,Consolas,monospace;color:var(--rm-dim)}
.btr-filter.on .ft em{color:var(--rm-cyan)}
.btr-filterbtn .fv{font-size:.72rem;color:var(--rm-dim)}
.btr-factive{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:4px;max-width:300px}
.btr-factive span{padding:2px 7px;border:1px solid color-mix(in srgb,var(--rm-cyan) 35%,var(--rm-line));border-radius:999px;font:700 .66rem ui-monospace,Consolas,monospace;color:var(--rm-text);white-space:nowrap}
.btr-factive small{width:100%;text-align:right;font-size:.66rem;color:var(--rm-dim)}
/* The Filter panel opens in the page under the statistics and pushes the tiles down, so the statistics stay in view. */
.btr-filtermenu{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.45fr);gap:0 22px;margin-top:10px;padding:14px;border:1px solid color-mix(in srgb,var(--rm-cyan) 40%,var(--rm-line));border-radius:12px;background:#0d141c;cursor:default;text-align:left}
.btr-filtermenu[hidden]{display:none}
.btr-filtermenu .bf-col{min-width:0}
.btr-filtermenu>.bf-col+.bf-sec{padding-left:20px;border-left:1px solid var(--rm-line)}
.btr-filtermenu .bf-col>.bf-sec+.bf-sec{margin-top:14px;padding-top:12px;border-top:1px solid var(--rm-line)}
.btr-filtermenu .bf-foot{grid-column:1/-1}
.btr-filtermenu header{display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 10px;margin-bottom:6px}
.btr-filtermenu header b{font:800 .7rem ui-monospace,Consolas,monospace;letter-spacing:.1em;text-transform:uppercase;color:var(--rm-text)}
.btr-filtermenu header span{font-size:.7rem;line-height:1.35;color:var(--rm-dim)}
.btr-filtermenu header .bf-note{color:var(--rm-yellow)}
.btr-filtermenu .bf-row{display:grid;grid-template-columns:96px minmax(0,1fr);align-items:start;gap:8px;margin-top:8px}
.btr-filtermenu .bf-l{padding-top:8px;font:700 .72rem ui-monospace,Consolas,monospace;color:var(--rm-muted);white-space:nowrap}
.btr-filtermenu .bf-opts{display:flex;flex-wrap:wrap;gap:5px}
.btr-filtermenu .bf-opts button{display:inline-flex;align-items:center;gap:7px;min-height:32px;margin:0;padding:5px 10px;border:1px solid var(--rm-line);border-radius:8px;background:rgba(255,255,255,.02);color:var(--rm-text);font:700 .78rem ui-monospace,Consolas,monospace;cursor:pointer}
.btr-filtermenu .bf-opts button span{display:inline-flex;align-items:baseline;gap:5px;white-space:nowrap}
.btr-filtermenu .bf-opts button b{margin-left:auto;color:var(--rm-dim);font-size:.72rem;font-weight:700}
.btr-filtermenu .bf-def{font:800 .62rem "Segoe UI",Inter,system-ui,sans-serif;letter-spacing:.04em;text-transform:uppercase;color:var(--rm-cyan)}
.btr-filtermenu .bf-opts button:hover{border-color:color-mix(in srgb,var(--rm-cyan) 45%,var(--rm-line));background:rgba(255,255,255,.05)}
.btr-filtermenu .bf-opts button:focus-visible{outline:2px solid var(--rm-cyan);outline-offset:1px}
.btr-filtermenu .bf-opts button.on{border-color:var(--rm-cyan);background:rgba(38,208,232,.14)}
.btr-filtermenu .bf-opts button.on b{color:var(--rm-text)}
.btr-filtermenu .bf-opts button:disabled{opacity:.45;cursor:default}
.btr-filtermenu .bf-risk{display:grid;grid-template-columns:repeat(5,minmax(0,1fr))}
.btr-filtermenu .bf-risk button i{flex:none;width:8px;height:8px;border-radius:50%;background:var(--rc,var(--rm-muted))}
.btr-filtermenu .bf-risk button.on{border-color:var(--rc,var(--rm-cyan));background:color-mix(in srgb,var(--rc,var(--rm-cyan)) 15%,transparent)}
.btr-filtermenu .bf-none{padding-top:7px;font-size:.74rem;color:var(--rm-dim)}
.btr-filtermenu .bf-foot{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:14px;padding-top:11px;border-top:1px solid var(--rm-line);font-size:.68rem;color:var(--rm-dim)}
.btr-filtermenu .bf-foot button{flex:none;padding:6px 12px;border:1px solid var(--rm-line);border-radius:8px;background:none;color:var(--rm-text);font:700 .74rem "Segoe UI",Inter,system-ui,sans-serif;cursor:pointer}
.btr-filtermenu .bf-foot button:hover:not(:disabled){border-color:var(--rm-cyan)}
.btr-filtermenu .bf-foot button:disabled{opacity:.4;cursor:default}
.btr-filtermenu .bf-foot .bf-close{margin-left:auto;border-color:color-mix(in srgb,var(--rm-cyan) 45%,var(--rm-line))}
.btr-plot{padding:10px 20px 0}
.btr-plot h4{margin:8px 0;font-size:.86rem;font-weight:700;color:color-mix(in srgb,var(--rm-text) 82%,var(--rm-muted))}
.btr-chart{width:100%;height:auto;display:block}
.btr-chart .gl{stroke:var(--rm-line);stroke-width:1;opacity:.55}
.btr-chart .ax{fill:var(--rm-dim);font:600 11px ui-monospace,Consolas,monospace}
.btr-chart .pl{fill:none;stroke:var(--rm-cyan);stroke-width:1.6;opacity:.9}
.btr-chart .mk{stroke:#0b1016;stroke-width:1.4;cursor:pointer}
.btr-chart .mk-scale{fill:var(--btr-scale)}
.btr-chart .mk.on{stroke:#fff;stroke-width:2}
.btr-chart .mk.sel{stroke:#fff;stroke-width:2.4}
.btr-chart .mk.off{opacity:.14;pointer-events:none}
.btr-legend{display:flex;flex-wrap:wrap;gap:8px 16px;margin:2px 0 4px;font-size:.7rem;color:var(--rm-muted)}
.btr-legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}
.btr-twrap{margin:10px 20px;border:1px solid var(--rm-line);border-radius:10px;overflow:auto;background:rgba(255,255,255,.012)}
.btr-twrap table{width:100%;border-collapse:collapse;min-width:1290px}
.btr-twrap th{position:sticky;top:0;text-align:left;color:#dde6ef;font-size:.72rem;font-weight:800;text-transform:uppercase;letter-spacing:.05em;background:#0c1219;padding:11px 8px;border-bottom:1px solid var(--rm-line);z-index:2}
.btr-twrap th em{font-style:normal;font-weight:600;text-transform:none;letter-spacing:0;color:#aebccb}
.btr-twrap td{padding:11px 8px;border-bottom:1px solid color-mix(in srgb,var(--rm-line) 70%,transparent);font-size:.86rem;vertical-align:top}
.btr-twrap tbody tr:last-child td{border-bottom:0}
.btr-twrap tbody tr{cursor:pointer}
.btr-twrap tbody tr:hover{background:rgba(38,208,232,.045)}
.btr-twrap tbody tr.sel{background:rgba(38,208,232,.10)}
.btr-twrap tbody tr.sel td:first-child{box-shadow:inset 3px 0 0 var(--rm-cyan)}
.btr-twrap tbody tr.btr-flash td{animation:btrFlash 1.8s ease-out}
@keyframes btrFlash{0%,30%{background:rgba(38,208,232,.28)}100%{background:transparent}}
/* Entry cell: the operation (month, status, fills, average price) over a card per fill with its RSI and Risk;
   the result cells sit in the middle of its height. Risk pills take their band's color (.rz-N). */
.btr-twrap tbody td:not(.btr-ent){vertical-align:middle}
.btr-twrap th .btr-thn{margin-left:8px;font-size:.7rem;font-weight:600;letter-spacing:.02em;text-transform:none;color:#aebccb}
.btr-ent{font:600 .8rem ui-monospace,Consolas,monospace;color:var(--rm-muted)}
.btr-ent-top{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px}
.btr-ent-date{font:800 1.02rem ui-monospace,Consolas,monospace;color:var(--rm-text);letter-spacing:-.01em;white-space:nowrap}
.btr-st,.btr-nf{padding:2px 8px;border-radius:999px;font:800 .66rem ui-monospace,Consolas,monospace;text-transform:uppercase;letter-spacing:.03em;white-space:nowrap}
.btr-st.live{color:var(--rm-yellow);background:color-mix(in srgb,var(--rm-yellow) 12%,transparent);border:1px solid color-mix(in srgb,var(--rm-yellow) 35%,transparent)}
.btr-st.done{color:var(--rm-green);background:color-mix(in srgb,var(--rm-green) 11%,transparent);border:1px solid color-mix(in srgb,var(--rm-green) 32%,transparent)}
.btr-nf{color:var(--btr-scale);background:color-mix(in srgb,var(--btr-scale) 12%,transparent);border:1px solid color-mix(in srgb,var(--btr-scale) 55%,transparent)}
.btr-ent-px{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px;margin:7px 0 8px}
.btr-avg,.btr-traded{display:inline-flex;align-items:baseline;white-space:nowrap}
.btr-avg{gap:8px}
.btr-traded{gap:5px;font:700 .74rem ui-monospace,Consolas,monospace;color:var(--rm-green)}
.btr-avg em,.btr-traded em{font:700 .66rem "Segoe UI",Inter,system-ui,sans-serif;font-style:normal;text-transform:uppercase;letter-spacing:.05em;color:var(--rm-text)}
.btr-traded em{font-size:.64rem}
.btr-avg b{font:800 1.2rem ui-monospace,Consolas,monospace;color:var(--rm-green);letter-spacing:-.01em;font-variant-numeric:tabular-nums}
.btr-fills{display:grid;gap:5px;max-width:370px}
.btr-fill{display:grid;gap:5px;padding:6px 8px 7px;border-radius:8px;background:rgba(255,255,255,.025);border:1px solid color-mix(in srgb,var(--rm-line) 80%,transparent);border-left:3px solid color-mix(in srgb,var(--rm-text) 45%,transparent)}
.btr-fill.sc{border-left-color:var(--btr-scale)}
.btr-fill.btr-out{opacity:.4}
.btr-fill.btr-out .btr-fp{text-decoration:line-through}
.btr-fill-h{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px}
.btr-fd{color:var(--rm-muted);font-size:.76rem}
.btr-fp{color:var(--rm-text);font-size:.84rem;font-weight:800}
.btr-fn{display:inline-grid;place-items:center;width:18px;height:18px;border-radius:50%;font:800 .66rem ui-monospace,Consolas,monospace;color:var(--rm-text);border:1.5px solid color-mix(in srgb,var(--rm-text) 55%,transparent)}
.btr-fn.sc{color:#071019;background:var(--btr-scale);border-color:var(--btr-scale)}
.btr-fskip{padding:1px 6px;border:1px solid var(--rm-line);border-radius:5px;font:700 .62rem "Segoe UI",Inter,system-ui,sans-serif;text-transform:uppercase;letter-spacing:.04em;color:var(--rm-dim)}
.btr-chips{display:flex;flex-wrap:wrap;align-items:center;gap:5px}
.btr-pk{display:inline-flex;align-items:baseline;justify-content:center;gap:5px;padding:2px 7px;border-radius:6px;white-space:nowrap;
  color:var(--rc,var(--rm-muted));background:color-mix(in srgb,var(--rc,#94a2b8) var(--rf,8%),transparent);border:1px solid color-mix(in srgb,var(--rc,#94a2b8) var(--rb,24%),transparent)}
.btr-pk b{font:800 .78rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.btr-pk i{font:700 .64rem "Segoe UI",Inter,system-ui,sans-serif;font-style:normal;letter-spacing:.03em;color:var(--rm-muted)}
.btr-pk u{margin:0 3px;text-decoration:none;opacity:.6}
.btr-pk.na{--rc:#7d8ca0;--rf:6%;--rb:22%}
.btr-pk.rsi{--rc:#36dca0;--rf:8%;--rb:26%}
.btr-pk.ib{border-style:dashed}
.btr-sep{width:1px;align-self:stretch;margin:1px 2px;background:var(--rm-line)}
.btr-h{min-width:132px}
.btr-mae .cl{display:block;font:800 .95rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.btr-mae .cl.neg{color:var(--rm-red)}
.btr-mae .cl.live{color:var(--rm-yellow)}
.btr-h .ln{display:flex;align-items:baseline;gap:4px;white-space:nowrap}
.btr-h .ln em{font:700 .64rem/1 "Segoe UI",Inter,system-ui,sans-serif;font-style:normal;text-transform:uppercase;letter-spacing:.05em;color:color-mix(in srgb,var(--rm-text) 45%,var(--rm-muted));min-width:36px}
.btr-h .ln i{font-style:normal;color:var(--rm-muted)}
.btr-h .ln1 b{font:800 1rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.btr-h .ln1 b.pos{color:var(--rm-green)}
.btr-h .ln1 b.neg{color:var(--rm-red)}
.btr-h .ln1 b.live{color:var(--rm-yellow)}
.btr-h .ln1 i{font-size:.72rem}
.btr-h .ln2,.btr-h .ln3{margin-top:3px}
.btr-h .ln3 b{font:700 .8rem ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.btr-h .ln3 b.pos{color:var(--rm-green)}.btr-h .ln3 b.neg{color:var(--rm-red)}.btr-h .ln3 b.live{color:var(--rm-yellow)}
.btr-h .ln2 b{font:700 .8rem ui-monospace,Consolas,monospace;color:var(--rm-green);font-variant-numeric:tabular-nums}
.btr-h .ln2 i{font-size:.7rem}
.btr-h .npk{font-size:.7rem;color:var(--rm-muted);font-style:italic}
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
@media(max-width:1280px){
.btr-strip{grid-template-columns:repeat(3,minmax(0,1fr))}
/* one column: two would squeeze the Risk levels until their labels overlap */
.btr-filtermenu{grid-template-columns:1fr}
.btr-filtermenu>.bf-col+.bf-sec{margin-top:14px;padding-top:12px;padding-left:0;border-left:0;border-top:1px solid var(--rm-line)}
.btr-stat{border-bottom:1px solid var(--rm-line)}
.btr-fcell{justify-content:flex-start}
}
@media(max-width:760px){
.btr-head{padding:14px 12px 6px}
.btr-modal{max-width:100vw}
.btr-card{max-height:94vh;max-height:94dvh}
.btr-top{padding-left:12px;padding-right:12px}
.btr-strip{grid-template-columns:repeat(2,minmax(0,1fr))}
.btr-tiles{grid-template-columns:repeat(2,minmax(0,1fr))}
.btr-filter{align-items:flex-start}
.btr-factive{justify-content:flex-start}
.btr-factive small{text-align:left}
.btr-filtermenu .bf-row{grid-template-columns:1fr;gap:5px}
.btr-filtermenu .bf-l{padding-top:0}
.btr-filtermenu .bf-risk{grid-template-columns:repeat(3,minmax(0,1fr))}
.btr-plot{padding:8px 12px 0}
.btr-twrap{margin:10px 12px}
.btr-method{margin:4px 12px 16px}
.btr-method-body{grid-template-columns:1fr}
.btr-twrap td{padding:10px}
.btr-title .nm{font-size:1.12rem}
}
"""


BACKTEST_SCRIPT = r"""
(function(){
  "use strict";
  const DATA=window.DD_DATA||{};
  if(!Object.keys(DATA).length)return;
  const HOR=[1,2,3,5,10];
  const esc=v=>String(v==null?"":v).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const pct=(v,d)=>(v==null||isNaN(v))?"&mdash;":((v>0?"+":"")+Number(v).toFixed(d==null?1:d)+"%");
  const money=(v,cur)=>(cur?cur+" ":"")+Number(v).toLocaleString("en-US",{maximumFractionDigits:4});
  const _round2=v=>v<1?Math.round(v*1e4)/1e4:Math.round(v*100)/100;
  const tone=v=>v==null?"":(v>=0?"pos":"neg");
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

  function horizonCell(e,y,state,a){
    const complete=e["complete_"+y+"y"];
    if(!complete&&state.soFarShown)return '<td class="btr-h btr-skip" title="Horizon not completed yet — same value as shown to the left">·</td>';
    const close=e["return_"+y+"y"],peak=e["max_return_"+y+"y"],pm=e["peak_month_"+y+"y"];
    const cm=e["close_month_"+y+"y"]||"";
    const peakLn=peak>0
      ?'<span class="ln ln2"><em>peak</em><b>'+pct(peak)+'</b><i>· '+esc(pm)+'</i></span>'
      :'<span class="ln ln2"><em>peak</em><i class="npk">never above entry</i></span>';
    // The close as a yearly rate: over the horizon, or over the time elapsed while it runs.
    // Under a year it would extrapolate a few weeks, so it shows a dash.
    const years=complete?y:e.weeks_observed*7/365.25;
    const cagr=(years>=1&&close!=null)?(Math.pow(1+close/100,1/years)-1)*100:null;
    const cagrLn='<span class="ln ln3" title="'+(cagr==null?'Under a year elapsed: not annualised':'Close as a yearly rate (compounded)')+'"><em>cagr</em><b class="'+(cagr==null?'':(complete?tone(cagr):"live"))+'">'+pct(cagr)+'</b></span>';
    // Tooltip: the adjusted prices behind the percentages, nothing the cell already shows.
    const entry=e.average_buy==null?e.buy:e.average_buy;
    const px=r=>money(_round2(entry*(1+r/100)),a.moeda);
    const soFar=complete?"":" (so far)";
    const ttl="Entry: "+money(entry,a.moeda)+"\nClose"+soFar+": "+px(close)+"\nPeak"+soFar+": "+(peak>0?px(peak):"never above entry");
    if(!complete){
      state.soFarShown=true;
      return '<td class="btr-h" title="'+esc(ttl)+'"><span class="ln ln1"><em>so far</em><b class="live">'+pct(close)+'</b><i>· '+esc(cm)+' ('+e.weeks_observed+'w)</i></span>'+cagrLn+peakLn+bullet(close,peak,"live")+'</td>';
    }
    return '<td class="btr-h" title="'+esc(ttl)+'"><span class="ln ln1"><em>close</em><b class="'+tone(close)+'">'+pct(close)+'</b><i>· '+esc(cm)+'</i></span>'+cagrLn+peakLn+bullet(close,peak)+'</td>';
  }

  // Price traded at the time: an adjusted fill times the traded/adjusted ratio of its week's close.
  // The traded/adjusted ratio in force on a fill's session (a.tf change points), or null.
  function tradedRatio(a,date){
    const t=a.tf; if(!t||!t.length||!date||!a.start) return null;
    const i=Math.round((Date.parse(date)-Date.parse(a.start))/(7*864e5)), d=a.sd?.[i];
    const off=7*i+(d==null||d==="-"?4:Number(d));
    let lo=0,hi=t.length-1,k=0;
    while(lo<=hi){const m=(lo+hi)>>1; if(t[m][0]<=off){k=m;lo=m+1;}else hi=m-1;}
    return t[k][1];
  }
  function tradedOn(a,price,date){const r=tradedRatio(a,date);return r==null||price==null?null:price*r;}
  // Later dividends or splits moved the adjusted price: the ratio is off 1 by more than _traded_points' tolerance.
  const wasAdjusted=r=>r!=null&&Math.abs(r-1)>2e-4;
  // Ibovespa RiskD1 at the close of each grid week (DD_DATA.BVSP.rks, aligned with its weeks): each fill of a
  // Brazilian stock shows the value the index's RiskD1 column showed then, and the Filter's Ibov RiskD1 level reads it.
  const IBOV=DATA.BVSP&&DATA.BVSP.rks?{s:DATA.BVSP.start,v:DATA.BVSP.rks}:null;
  const hasIbov=a=>!!IBOV&&a.grupo==="Brasil";
  function ibovAt(date){
    const i=Math.round((Date.parse(date+"T00:00:00Z")-Date.parse(IBOV.s+"T00:00:00Z"))/(7*864e5));
    const x=i>=0?IBOV.v[i]:null;return x?{v:x[0],z:x[1]}:null;
  }
  // Prices with at least two decimals, up to the payload's four (_round_px): R$ 13.00, R$ 1.2968.
  const num2=v=>Number(v).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:4});
  const px2=(v,cur)=>(cur?cur+" ":"")+num2(v);
  const TIP_D="RiskD1 at the close of the fill's week (daily closes, 374-day SMA): the value the RiskD1 column showed then";
  const TIP_W="RiskW1 at the close of the fill's week (weekly closes, 374-week SMA): the value the RiskW1 column showed then";
  const TIP_I="Ibovespa RiskD1 at the close of the fill's week (daily closes, 374-day SMA): the market's Risk when this fill happened";
  const TIP_D0="No RiskD1: fewer than 374 daily closes behind this fill";
  const TIP_W0="No RiskW1: fewer than 374 weekly closes behind this fill";
  const TIP_I0="No Ibovespa RiskD1 for this week";
  // One row per fill of an operation: the entry, then its scaled fills; kept marks the fills the Risk levels kept.
  function fillRows(a,e,kept){
    const sc=e.scale_entries||[],ib=hasIbov(a);
    return [e].concat(sc).map((f,k)=>({k:k,date:f.entry_date,buy:f.buy,rw:f.rsi_w,rm:f.rsi_m,
      d:f.risk==null?null:{v:f.risk,z:f.risk_z},w:f.risk_w==null?null:{v:f.risk_w,z:f.risk_wz},
      ib:ib?ibovAt(f.entry_date):undefined,kept:kept(k),rt:tradedRatio(a,f.entry_date),tr:tradedOn(a,f.buy,f.entry_date)}));
  }
  const riskPill=(x,lab,tip,cls)=>'<span class="btr-pk '+(x==null?'na':'rz-'+x.z)+(cls||'')+'" title="'+esc(tip)+'"><i>'+lab+'</i><b>'+(x==null?'&mdash;':x.v.toFixed(2))+'</b></span>';
  const rsiPill=f=>'<span class="btr-pk rsi" title="Weekly RSI · in-progress monthly RSI at the close of the fill&#39;s week"><i>RSI</i><b>'+(f.rw==null?'&mdash;':f.rw)+(f.rm==null?'':'<u>·</u>'+f.rm)+'</b></span>';
  const fillNum=f=>'<span class="btr-fn'+(f.k?' sc':'')+'" title="'+(f.k?'Scaled fill +'+f.k:'First fill')+'">'+(f.k+1)+'</span>';
  function entryStatus(e){
    const ongoing=!e.complete_5y;
    return '<span class="btr-st '+(ongoing?'live':'done')+'">'+(ongoing?('ongoing · '+e.weeks_observed+'w'):(e.complete_10y?'10y complete':'5y complete'))+'</span>';
  }
  // Price traded at the time (tradedOn) of the kept fills, averaged; null when a fill has none.
  function tradedAvg(F){
    const trs=F.filter(f=>f.kept).map(f=>f.tr);
    return trs.length&&trs.every(v=>v!=null)?_round2(trs.reduce((x,y)=>x+y,0)/trs.length):null;
  }
  function fillTip(a,f){
    const tr=f.tr==null?null:_round2(f.tr);
    return 'Fill price, adjusted for dividends and splits'+(tr!=null&&wasAdjusted(f.rt)?'; traded '+px2(tr,a.moeda)+' at the time':'');
  }
  // The operation's average price, the base of its returns; the traded price only where later dividends or
  // splits adjusted a kept fill (its ratio, not the rounded prices, decides).
  function avgPrice(a,e,F){
    const avg=e.average_buy==null?e.buy:e.average_buy,tr=tradedAvg(F);
    const showTr=tr!=null&&F.some(f=>f.kept&&wasAdjusted(f.rt));
    return '<span class="btr-avg" title="Average price of the position'+(F.length>1?' (its kept fills)':'')+', adjusted for dividends and splits: the returns are measured from it">'+
      '<em>Avg price</em><b>'+esc(px2(avg,a.moeda))+'</b></span>'+
      (showTr?'<span class="btr-traded" title="Average price traded at the time. It differs from the average price because dividends and splits since then adjust past prices"><em>traded</em>'+esc(px2(tr,a.moeda))+'</span>':'');
  }
  function entryCell(a,e,F){
    const cards=F.map(f=>'<span class="btr-fill'+(f.k?' sc':'')+(f.kept?'':' btr-out')+'">'+
      '<span class="btr-fill-h">'+fillNum(f)+'<span class="btr-fd">'+esc(f.date)+'</span><b class="btr-fp" title="'+esc(fillTip(a,f))+'">'+esc(px2(f.buy,a.moeda))+'</b>'+
      (f.kept?'':'<span class="btr-fskip" title="Left out by the Risk level">skipped</span>')+'</span>'+
      '<span class="btr-chips">'+rsiPill(f)+riskPill(f.d,'D1',f.d?TIP_D:TIP_D0)+riskPill(f.w,'W1',f.w?TIP_W:TIP_W0)+
      (f.ib===undefined?'':'<span class="btr-sep"></span>'+riskPill(f.ib,'Ibov',f.ib?TIP_I:TIP_I0,' ib'))+'</span></span>').join("");
    return '<td class="btr-ent"><span class="btr-ent-top"><b class="btr-ent-date">'+esc(e.entry)+'</b>'+entryStatus(e)+
      (F.length>1?'<span class="btr-nf" title="'+(F.length-1)+' scaled fill'+(F.length>2?'s':'')+' inside this operation">'+F.length+' fills</span>':'')+'</span>'+
      '<span class="btr-ent-px">'+avgPrice(a,e,F)+'</span><span class="btr-fills">'+cards+'</span></td>';
  }
  function maeCell(e,maeMin,bt){
    const mae=e.mae_1y,maeW=Math.max(0,Math.min(100,(mae||0)/maeMin*100));
    const maeCls=e.complete_1y?(mae<0?"neg":""):"live";
    const maeTitle="1-year maximum adverse excursion: worst weekly "+(bt.drawdown_basis==="Weekly low"?"low":"close")+" versus average fill price, measured from the last fill"+(e.complete_1y?"":" (so far; horizon still running)");
    return '<td class="btr-mae" title="'+esc(maeTitle)+'"><span class="cl '+maeCls+'">'+pct(mae)+'</span><span class="btr-bb mae"><i class="bcl '+(e.complete_1y?"neg":"live")+'" style="left:'+(100-maeW).toFixed(2)+'%;width:'+maeW.toFixed(2)+'%"></i></span></td>';
  }
  function entryHead(a){
    return '<th>Entry &amp; fills <em>(newest first)</em>'+(hasIbov(a)?'<span class="btr-thn">Ibov = Ibovespa RiskD1 at the fill</span>':'')+'</th>';
  }
  // rows: one {e, i, keep} per operation shown; keep marks the fills the RiskD1/RiskW1 levels kept (null: all).
  function entryRows(a,rows){
    const bt=a.bt;
    rows=rows||(bt.entries||[]).map((e,i)=>({e:e,i:i,keep:null}));
    let maeMin=-1;
    rows.forEach(r=>{if(typeof r.e.mae_1y==="number"&&r.e.mae_1y<maeMin)maeMin=r.e.mae_1y;});
    return rows.slice().reverse().map(r=>{
      const e=r.e,kept=k=>!r.keep||r.keep[k];
      const state={soFarShown:false};
      const cells=HOR.map(y=>horizonCell(e,y,state,a)).join("");
      return '<tr data-i="'+r.i+'">'+entryCell(a,e,fillRows(a,e,kept))+maeCell(e,maeMin,bt)+cells+'</tr>';
    }).join("");
  }

  // Filter, Risk at each fill: a RiskD1 / RiskW1 level (and, for a Brazilian stock, an Ibovespa RiskD1 level) keeps the
  // fills (entries and scaled fills) whose week closed at or below it, on the two decimals the Risk line shows; the
  // levels combine. The top section is recomputed with the
  // generator's formulas. An operation with no kept fill leaves; one with only some takes the generator's results for
  // those fills (rv). It never waits for the Risk to fall, which would create other entries at other prices.
  // RISK_CUTS = RISK_FILTER_CUTS in the generator.
  const RISK_CUTS=[0.9,0.8,0.7,0.6,0.5,0.4,0.3,0.2,0.1];
  const RISK_KEY={d:"risk",w:"risk_w"},RISK_NAME={d:"RiskD1",w:"RiskW1",i:"Ibovespa RiskD1"};
  const riskVal=(f,key)=>f[key]==null?null:Number(f[key].toFixed(2));
  const riskIn=(f,key,cut)=>{const v=riskVal(f,key);return v!=null&&v<=cut;};
  // i: the Ibovespa's RiskD1 at the fill's week (Brazilian stocks), on the same two decimals.
  const ibovIn=(f,cut)=>{if(!IBOV)return false;const x=ibovAt(f.entry_date);return !!x&&Number(x.v.toFixed(2))<=cut;};
  const passes=(f,cuts)=>(cuts.d==null||riskIn(f,"risk",cuts.d))&&(cuts.w==null||riskIn(f,"risk_w",cuts.w))&&(cuts.i==null||ibovIn(f,cuts.i));
  const cutBand=cut=>Math.round(cut*10)-1;
  // Volume at entry (v): the operation's entry week beat every one of the previous 4 weekly candles per month
  // (vol_m, from the generator: 0 to 3; absent without its volume). VOL_MONTHS = 1..VOLUME_MONTHS in the generator.
  const VOL_MONTHS=[1,2,3];
  const volIn=(e,c)=>c.v==null||(e.vol_m!=null&&e.vol_m>=c.v);
  const volTxt=m=>m+(m>1?" months":" month");
  // Python's round(x, 1): toFixed rounds the exact binary value, except that an exact tie
  // (4x an odd integer: .25 or .75) goes to the even digit.
  function pyRound1(x){
    if(x==null||!isFinite(x))return null;
    if(Number.isInteger(4*x)&&Math.abs(4*x)%2===1){const n=Math.floor(x*10);return (n%2===0?n:n+1)/10;}
    return Number(x.toFixed(1));
  }
  function median(v){
    if(!v.length)return null;
    const s=v.slice().sort((x,y)=>x-y),m=s.length>>1;
    return s.length%2?s[m]:(s[m-1]+s[m])/2;
  }
  const mean=v=>v.reduce((s,x)=>s+x,0)/v.length;
  // The aggregates of _build_rsi_backtest over a subset of its entries (each already rounded there).
  function subsetStats(bt,list){
    const o={entries:list,count:list.length,
      scaled_entry_count:list.reduce((s,e)=>s+(e.scale_count||0),0),
      scaled_operation_count:list.filter(e=>(e.scale_count||0)>0).length};
    HOR.forEach(y=>{
      const rs=list.map(e=>e["return_"+y+"y"]).filter(v=>v!=null);
      o["completed_"+y+"y"]=list.filter(e=>e["complete_"+y+"y"]).length;
      o["return_count_"+y+"y"]=rs.length;
      o["avg_return_"+y+"y"]=rs.length?pyRound1(mean(rs)):null;
      o["med_return_"+y+"y"]=rs.length?pyRound1(median(rs)):null;
    });
    const done=list.filter(e=>e.complete_1y);
    const closes=done.map(e=>e.return_1y),peaks=done.map(e=>e.max_return_1y),maes=done.map(e=>e.mae_1y);
    o.positive_count_1y=closes.filter(v=>v>0).length;
    o.positive_rate_1y=closes.length?pyRound1(100*o.positive_count_1y/closes.length):null;
    o.avg_peak_1y=peaks.length?pyRound1(mean(peaks)):null;
    o.avg_mae_1y=maes.length?pyRound1(mean(maes)):null;
    const months=done.filter(e=>e.max_return_1y>0).map(e=>{
      const s=e.horizon_entry.split("-").map(Number),p=e.peak_month_1y.split("-").map(Number);
      return (p[0]-s[0])*12+(p[1]-s[1]);
    });
    o.med_months_to_peak_1y=months.length?pyRound1(median(months)):null;
    return Object.assign({},bt,o);
  }
  const fillsOf=e=>[e].concat(e.scale_entries||[]);
  function riskView(a,cuts){
    const bt=a.bt;
    if(cuts.d==null&&cuts.w==null&&cuts.i==null&&cuts.v==null)return {bt:bt,rows:null};
    const rows=[];
    (bt.entries||[]).forEach((e,i)=>{
      if(!volIn(e,cuts))return;
      const keep=fillsOf(e).map(f=>passes(f,cuts));
      if(!keep.some(Boolean))return;
      if(keep.every(Boolean)){rows.push({e:e,i:i,keep:keep});return;}
      // The generator stores the results of every partial set a combination of the menus can keep.
      const part=(e.rv||{})[keep.map(k=>k?1:0).join("")];
      if(part)rows.push({e:Object.assign({},e,part),i:i,keep:keep});
    });
    return {bt:subsetStats(bt,rows.map(r=>r.e)),rows:rows};
  }
  function perYear(bt,y){
    // Mean of each completed entry's annualised return at this horizon.
    const done=(bt.entries||[]).filter(e=>e["complete_"+y+"y"]&&typeof e["return_"+y+"y"]==="number");
    if(!done.length) return {v:null,n:0};
    const sum=done.reduce((acc,e)=>acc+(Math.pow(1+e["return_"+y+"y"]/100,1/y)-1),0);
    return {v:sum/done.length*100,n:done.length};
  }
  const dotColor=e=>e.complete_2y?(e.return_2y>0?"var(--rm-green)":"var(--rm-red)"):"var(--rm-yellow)";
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
      const col=dotColor(e);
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
      const i0=Number(c.getAttribute("data-i")),e=viewRows&&viewRows.get(i0)?viewRows.get(i0).e:entries[i0];if(!e)return;
      const scaleAttr=c.getAttribute("data-scale");
      if(scaleAttr!==null){
        const s=(e.scale_entries||[])[Number(scaleAttr)];if(!s)return;
        tip.innerHTML='<b>Scaled entry +'+s.sequence+'</b> · '+esc(s.entry_date)+'<br>fill '+esc(money(s.buy,a.moeda))+' · '+pct(s.drop_from_previous)+' from previous fill<br><span style="color:var(--rm-dim)">part of the '+esc(e.entry)+' RSI operation · click to highlight it</span>';
        tip.style.opacity=1;
        return;
      }
      const two=e.complete_2y?("2y close <b>"+pct(e.return_2y)+"</b> · 2y peak "+pct(e.max_return_2y)):("so far "+pct(e.return_2y)+" ("+e.weeks_observed+"w)");
      const buyInfo=(e.scale_entries||[]).length?('initial '+esc(money(e.buy,a.moeda))+' · average '+esc(money(e.average_buy,a.moeda))):('buy '+esc(money(e.buy,a.moeda)));
      tip.innerHTML='<b>'+esc(e.entry)+'</b> · '+buyInfo+'<br>'+two+'<br>1Y MAE '+pct(e.mae_1y)+'<br><span style="color:var(--rm-dim)">click to highlight the entry row</span>';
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

  let modal,card,tip,curA=null,viewRows=null,cuts={d:null,w:null,i:null,v:null};
  function ensureUI(){
    if(modal)return;
    modal=document.createElement("dialog");modal.className="btr-modal";
    card=document.createElement("div");card.className="btr-card";modal.appendChild(card);
    document.body.appendChild(modal);
    tip=document.createElement("div");tip.className="btr-tip";document.body.appendChild(tip);
    modal.addEventListener("click",e=>{if(e.target===modal)modal.close();});
    modal.addEventListener("close",()=>{tip.style.opacity=0;});
    // Filter: its menu is rebuilt on each choice, so its events are delegated here; the chosen option keeps the focus.
    card.addEventListener("click",e=>{
      const t=e.target,o=t.closest(".btr-filtermenu button");
      if(o){
        if(o.disabled)return;
        const attr=["fsw","fsm","fsr","frd","frw","fri","fv"].find(k=>o.hasAttribute("data-"+k)),v=attr?o.getAttribute("data-"+attr):null;
        if(attr==="fsw"){sig=Object.assign({},sig,{w:Number(v)});renderCard();}
        else if(attr==="fsm"){sig=Object.assign({},sig,{m:v===""?null:Number(v)});renderCard();}
        else if(attr==="fsr"){sig=Object.assign({},sig,{r:v===""?null:Number(v)});renderCard();}
        else if(attr==="frd")applyRisk("d",v===""?null:Number(v));
        else if(attr==="frw")applyRisk("w",v===""?null:Number(v));
        else if(attr==="fri")applyRisk("i",v===""?null:Number(v));
        else if(attr==="fv")applyRisk("v",v===""?null:Number(v));
        else if(o.hasAttribute("data-fclose")){fmOpen=false;syncMenu();const b=card.querySelector(".btr-filterbtn");if(b)b.focus();return;}
        else if(o.hasAttribute("data-freset")){sig=defOf(curKey);cuts={d:null,w:null,i:null,v:null};renderCard();}
        const f=attr&&card.querySelector('.btr-filtermenu [data-'+attr+'="'+v+'"]');
        (f||card.querySelector(".btr-filterbtn")).focus();
        return;
      }
      if(t.closest(".btr-filterbtn")){fmOpen=!fmOpen;syncMenu();}
    });
    // Escape closes the open Filter panel, not the report.
    modal.addEventListener("cancel",e=>{
      if(!fmOpen)return;
      e.preventDefault();fmOpen=false;syncMenu();
      const b=card.querySelector(".btr-filterbtn");if(b)b.focus();
    });
  }
  // ===== Filter: the entry rule (re-runs), the volume at entry and RiskD1 / RiskW1 at each fill =====
  // Entry rule: another weekly RSI level or a monthly RSI cap re-runs _build_rsi_backtest in Python (other weeks, other
  // prices). Each asset's re-runs are one file of backtest_runs/ (window.BACKTEST_RUNS), loaded when its report opens.
  // W_SET / M_SET = ENTRY_RULE_WEEKLY / ENTRY_RULE_MONTHLY in the generator (null: no monthly cap).
  const RUNS=window.BACKTEST_RUNS||{},BTV={},BTV_STATE={};
  const W_SET=[25,30,35,40],M_SET=[null,50,45,40];
  // r: the RiskD1 gate (risk_d1) of an asset that has one; its re-runs add "|gate" to the key ("35||0.4").
  let curKey=null,sig={w:null,m:null,r:null},fmOpen=false;
  const sigKey=(w,m,r)=>w+"|"+(m==null?"":m)+(r==null?"":"|"+r);
  const defOf=key=>{const b=DATA[key].bt;return {w:b.threshold,m:b.monthly_cap==null?null:b.monthly_cap,r:b.risk_cap==null?null:b.risk_cap};};
  const wOpts=key=>Array.from(new Set(W_SET.concat([defOf(key).w]))).sort((x,y)=>x-y);
  function mOpts(key){const d=defOf(key).m,o=M_SET.slice();if(d!=null&&o.indexOf(d)<0)o.push(d);return o;}
  // The backtest of an entry rule: the payload's for the asset's own rule, a re-run otherwise (undefined: not loaded).
  function btFor(key,w,m,r){
    const d=defOf(key);
    if(w===d.w&&m===d.m&&r===d.r)return DATA[key].bt;
    const v=BTV[key];return v?(v[sigKey(w,m,r)]||null):undefined;
  }
  window.__btv=function(key,obj){BTV[key]=obj;BTV_STATE[key]="ok";if(curKey===key&&modal&&modal.open)refreshTop();};
  function loadRuns(key){
    const f=(RUNS.files||{})[key];
    if(!f){BTV_STATE[key]="none";return;}
    if(BTV_STATE[key]&&BTV_STATE[key]!=="failed")return;
    BTV_STATE[key]="loading";
    const s=document.createElement("script");
    s.src=(RUNS.dir||"")+f+(RUNS.v?"?v="+encodeURIComponent(RUNS.v):"");
    s.onerror=()=>{BTV_STATE[key]="failed";s.remove();if(curKey===key&&modal&&modal.open)refreshTop();};
    document.head.appendChild(s);
  }
  // Operations an option keeps: its backtest through the active Risk levels.
  function countFor(bt,c){
    if(!bt)return null;
    const es=bt.entries||[];
    return c.d==null&&c.w==null&&c.i==null&&c.v==null?es.length:es.filter(e=>volIn(e,c)&&fillsOf(e).some(f=>passes(f,c))).length;
  }
  function activeList(){
    const d=defOf(curKey),act=[];
    if(sig.w!==d.w)act.push("RSI W &le; "+sig.w);
    if(sig.m!==d.m)act.push(sig.m==null?"RSI M off":"RSI M &le; "+sig.m);
    if(sig.r!==d.r)act.push(sig.r==null?"RiskD1 gate off":"RiskD1 gate &le; "+sig.r.toFixed(2));
    if(cuts.d!=null)act.push("RiskD1 &le; "+cuts.d.toFixed(2));
    if(cuts.w!=null)act.push("RiskW1 &le; "+cuts.w.toFixed(2));
    if(cuts.i!=null)act.push("Ibov &le; "+cuts.i.toFixed(2));
    if(cuts.v!=null)act.push("Volume &gt; "+volTxt(cuts.v));
    return act;
  }
  function optBtn(attr,val,label,n,on,def,band){
    return '<button type="button" data-'+attr+'="'+val+'" aria-pressed="'+on+'" class="'+(on?'on':'')+(band==null?'':' rz-'+band)+'"'+(n==null?' disabled':'')+'>'+
      (band==null?'':'<i></i>')+'<span>'+label+(def?'<small class="bf-def">default</small>':'')+'</span><b>'+(n==null?'&hellip;':n)+'</b></button>';
  }
  function filterMenu(a){
    const key=curKey,d=defOf(key),all=a.bt.entries||[],st=BTV_STATE[key];
    const rW=wOpts(key).map(w=>optBtn("fsw",w,"&le; "+w,countFor(btFor(key,w,sig.m,sig.r),cuts),w===sig.w,w===d.w)).join("");
    const rM=mOpts(key).map(m=>optBtn("fsm",m==null?"":m,m==null?"Off":"&le; "+m,countFor(btFor(key,sig.w,m,sig.r),cuts),m===sig.m,m===d.m)).join("");
    // The RiskD1 gate row: only for an asset with a gate (risk_d1), on or off.
    const rR=d.r==null?'':[null,d.r].map(r=>optBtn("fsr",r==null?"":r,r==null?"Off":"&le; "+r.toFixed(2),countFor(btFor(key,sig.w,sig.m,r),cuts),r===sig.r,r===d.r)).join("");
    const has=tf=>tf==="i"?(f=>!!ibovAt(f.entry_date)):(f=>f[RISK_KEY[tf]]!=null);
    const rk=tf=>{
      if(!all.some(e=>fillsOf(e).some(has(tf))))return '<span class="bf-none">'+(all.length?'No fill has '+(tf==="i"?'an ':'a ')+RISK_NAME[tf]+' score in this history.':'No entries.')+'</span>';
      return [null].concat(RISK_CUTS).map(c=>optBtn("fr"+tf,c==null?"":c,c==null?"All":"&le; "+c.toFixed(2),
        countFor(a.bt,Object.assign({},cuts,{[tf]:c})),c===cuts[tf],false,c==null?null:cutBand(c))).join("");
    };
    const rV=!all.some(e=>e.vol_m!=null)?'<span class="bf-none">'+(all.length?'No entry has its week&#39;s volume in this history.':'No entries.')+'</span>':
      [null].concat(VOL_MONTHS).map(m=>optBtn("fv",m==null?"":m,m==null?"Off":"&gt; "+volTxt(m),countFor(a.bt,Object.assign({},cuts,{v:m})),m===cuts.v,m==null)).join("");
    const note=st==="loading"?'<span class="bf-note">loading the re-runs&hellip;</span>':
      (st==="failed"||st==="none")?'<span class="bf-note">the re-runs are not available in this copy</span>':'';
    return '<div class="btr-filtermenu" id="btr-filterpanel" role="region" aria-label="Filter the backtest"'+(fmOpen?'':' hidden')+'>'+
      '<div class="bf-col"><section class="bf-sec"><header><b>Entry rule</b><span>Re-runs the backtest: the entries move to other weeks and prices</span>'+note+'</header>'+
        '<div class="bf-row"><span class="bf-l">Weekly RSI</span><div class="bf-opts">'+rW+'</div></div>'+
        '<div class="bf-row"><span class="bf-l">Monthly RSI</span><div class="bf-opts">'+rM+'</div></div>'+
        (rR?'<div class="bf-row"><span class="bf-l">RiskD1 gate</span><div class="bf-opts">'+rR+'</div></div>':'')+'</section>'+
      '<section class="bf-sec"><header><b>Volume at entry</b><span>Keeps the operations whose entry week traded more than every one of the previous 4 weekly candles (1 month), 8 or 12</span></header>'+
        '<div class="bf-row"><span class="bf-l">Volume</span><div class="bf-opts">'+rV+'</div></div></section></div>'+
      '<section class="bf-sec"><header><b>Risk at each fill</b><span>Keeps the fills at or below the level; an operation with only some is measured from those</span></header>'+
        '<div class="bf-row"><span class="bf-l">RiskD1</span><div class="bf-opts bf-risk">'+rk("d")+'</div></div>'+
        '<div class="bf-row"><span class="bf-l">RiskW1</span><div class="bf-opts bf-risk">'+rk("w")+'</div></div>'+
        (hasIbov(a)?'<div class="bf-row"><span class="bf-l" title="The Ibovespa&#39;s RiskD1 at the close of each fill&#39;s week">Ibov RiskD1</span><div class="bf-opts bf-risk">'+rk("i")+'</div></div>':'')+'</section>'+
      '<footer class="bf-foot"><button type="button" data-freset'+(activeList().length?'':' disabled')+'>Reset to default</button>'+
        '<button type="button" class="bf-close" data-fclose>Close</button><span>Each option counts the operations it keeps with the other choices</span></footer></div>';
  }
  const FUNNEL='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 4h18l-7 8.5V19l-4 2v-8.5z"/></svg>';
  function filterButton(a,view){
    const act=activeList(),all=a.bt.entries||[];
    const partial=view&&view.rows?view.rows.filter(r=>!r.keep.every(Boolean)).length:0;
    const note=act.length?((view&&view.rows?view.bt.count+" of "+all.length:all.length)+" entries"+(partial?" · "+partial+" partial":"")):"the asset&#39;s own rule";
    return '<div class="btr-filter'+(fmOpen?' open':'')+(act.length?' on':'')+'">'+
      '<button type="button" class="btr-filterbtn" aria-controls="btr-filterpanel" aria-expanded="'+fmOpen+'" title="Entry rule (weekly and monthly RSI, and the RiskD1 gate where set), volume at entry and RiskD1 / RiskW1 at each fill (and the Ibovespa&#39;s RiskD1 for a Brazilian stock)">'+
      '<span class="fi">'+FUNNEL+'</span><span class="ft"><b>Filter</b><em>'+(act.length?act.length+" active":"Default")+'</em></span><span class="fv" aria-hidden="true">&#9662;</span></button>'+
      '<div class="btr-factive">'+act.map(x=>'<span>'+x+'</span>').join('')+'<small>'+note+'</small></div></div>';
  }
  function syncMenu(){
    if(!card)return;
    const el=card.querySelector(".btr-filter");if(el)el.classList.toggle("open",fmOpen);
    const m=card.querySelector(".btr-filtermenu");if(m)m.hidden=!fmOpen;
    const b=card.querySelector(".btr-filterbtn");if(b)b.setAttribute("aria-expanded",String(fmOpen));
  }

  // ===== Top section: the 1Y statistics and the Filter button, the Filter panel (in the page, so the statistics
  // stay in view while it changes them) and a tile per holding period =====
  const edgeTxt=v=>v==null?"&mdash;":((v>0?"+":"")+v.toFixed(1)+" pp");
  const winCls=w=>w==null?"":(w>=60?"pos":(w>=45?"warn":"neg"));
  const winTxt=w=>w==null?"&mdash;":w.toFixed(0)+"%";
  // Per holding period: average and median (in-progress entries at the latest close), per year and win rate (completed).
  function horizons(bt){
    return HOR.map(y=>{
      const closed=(bt.entries||[]).filter(e=>e["complete_"+y+"y"]&&typeof e["return_"+y+"y"]==="number");
      const wn=closed.filter(e=>e["return_"+y+"y"]>0).length;
      return {y:y,avg:bt["avg_return_"+y+"y"],med:bt["med_return_"+y+"y"],py:perYear(bt,y).v,
        done:bt["completed_"+y+"y"]??0,total:bt["return_count_"+y+"y"]??bt.count??0,
        wn:wn,wd:closed.length,win:closed.length?pyRound1(100*wn/closed.length):null};
    });
  }
  function topHtml(a,view){
    const bt=view?view.bt:a.bt,base=bt.base_12m||null,pos=bt.positive_rate_1y;
    const edge=(bt.avg_return_1y!=null&&base&&base.avg!=null)?(bt.avg_return_1y-base.avg):null;
    const stat=(k,v,cls,sub,extra,title)=>'<div class="btr-stat"'+(title?' title="'+esc(title)+'"':'')+'><span class="k">'+k+'</span><b class="'+(cls||'')+'">'+v+'</b><small>'+sub+'</small>'+(extra||'')+'</div>';
    const strip='<div class="btr-strip">'+
      stat("Entries",String(bt.count||0),"","weekly RSI(14) &le; "+bt.threshold+(bt.monthly_cap!=null?" + monthly &le; "+bt.monthly_cap:"")+(bt.risk_cap!=null?" + RiskD1 &le; "+bt.risk_cap.toFixed(2):"")+" · "+(bt.scaled_entry_count||0)+" scaled fills across "+(bt.scaled_operation_count||0)+" operations")+
      stat("Positive at 1Y",winTxt(pos),winCls(pos),bt.completed_1y?(bt.positive_count_1y+" of "+bt.completed_1y+" completed entries"):"no completed 1Y entries",pos==null?"":'<i class="btr-bar" style="--w:'+pos+'%"></i>')+
      stat("1Y peak return",pct(bt.avg_peak_1y),tone(bt.avg_peak_1y),bt.med_months_to_peak_1y!=null?("median time to peak ~"+Math.round(bt.med_months_to_peak_1y)+"m"):"completed 1Y entries","","Average best return reached inside the first year after each completed entry.")+
      stat("1Y MAE",pct(bt.avg_mae_1y),tone(bt.avg_mae_1y),"average worst loss vs entry within 1 year","","Average maximum adverse excursion inside the first year after each completed entry.")+
      stat("1Y edge vs any week",edgeTxt(edge),tone(edge),base?("signal "+pct(bt.avg_return_1y)+" vs any week "+pct(base.avg)):"history too short","","Average 1Y return after RSI entries minus the average 12-month return from any week in the same history.")+
      '<div class="btr-fcell">'+filterButton(a,view)+'</div></div>';
    const tiles=horizons(bt).map(h=>{
      const tip=h.y+"Y hold: average "+pct(h.avg)+" · median "+pct(h.med)+" · per year "+(h.py==null?"open (no completed hold yet)":pct(h.py))+
        " · "+h.done+" of "+h.total+" entries completed"+(h.wd?" · "+h.wn+" of "+h.wd+" positive":"");
      return '<div class="btr-tile '+(h.total?tone(h.avg):'na')+'" title="'+esc(tip)+'">'+
        '<span class="h">'+h.y+'Y<small>hold</small></span>'+
        '<b class="avg '+tone(h.avg)+'">'+pct(h.avg)+'</b>'+
        '<span class="md">median <em class="'+tone(h.med)+'">'+pct(h.med)+'</em></span>'+
        '<span class="py">'+(h.py==null?'open':pct(h.py)+'<small>/yr</small>')+'</span>'+
        '<span class="wr"><b class="'+winCls(h.win)+'">'+winTxt(h.win)+'</b><small>'+(h.wd?'positive · '+h.wn+'/'+h.wd:'no completed hold')+'</small></span>'+
        '<i class="btr-bar c" style="--w:'+(h.total?(100*h.done/h.total).toFixed(1):0)+'%"></i><span class="cl">'+h.done+' of '+h.total+' completed</span></div>';
    }).join("");
    return strip+filterMenu(a)+'<div class="btr-hzh"><b>Average return by holding period</b><span>bold = average · median · blue = per year (completed entries) · in-progress entries count at the latest close</span></div>'+
      '<div class="btr-tiles">'+tiles+'</div>';
  }
  function refreshTop(){
    if(!curA||!card)return;
    const view=riskView(curA,cuts);
    card.querySelector(".btr-top").innerHTML=topHtml(curA,view.rows?view:null);
  }
  function currentA(){
    const base=DATA[curKey];let bt=btFor(curKey,sig.w,sig.m,sig.r);
    if(!bt){sig=defOf(curKey);bt=base.bt;}
    return Object.assign({},base,{bt:bt});
  }
  function applyRisk(tf,cut){cuts=Object.assign({},cuts,{[tf]:cut});applyView();}
  function applyView(){
    const a=curA;if(!a)return;
    const view=riskView(a,cuts),entries=a.bt.entries||[];
    viewRows=view.rows?new Map(view.rows.map(r=>[r.i,r])):null;
    card.querySelector(".btr-top").innerHTML=topHtml(a,view.rows?view:null);
    // Dots: a fill the level left out fades; an entry dot takes its operation's 2y result in the view.
    card.querySelectorAll(".btr-chart .mk").forEach(m=>{
      const i=Number(m.getAttribute("data-i")),sc=m.getAttribute("data-scale"),r=viewRows&&viewRows.get(i);
      m.classList.toggle("off",!!viewRows&&!(r&&r.keep[sc===null?0:Number(sc)+1]));
      if(sc===null&&entries[i])m.setAttribute("fill",dotColor(r?r.e:entries[i]));
    });
    const tb=entryBody();if(!tb)return;
    const active=["d","w","i"].filter(k=>cuts[k]!=null).map(k=>RISK_NAME[k]+" at or below "+cuts[k].toFixed(2))
      .concat(cuts.v!=null?["volume above every one of the previous "+(4*cuts.v)+" weekly candles"]:[]).join(" and ");
    tb.innerHTML=view.rows&&!view.rows.length
      ?'<tr class="btr-riskempty"><td colspan="7" class="btr-emptyrow">No entry with '+active+' in this history.</td></tr>'
      :(entryRows(a,view.rows)||'<tr><td colspan="7" class="btr-emptyrow">No RSI entries with this entry rule in this history.</td></tr>');
    clearSelection(tb);
  }

  function markerBaseR(m){return m.classList.contains("mk-scale")?"3.8":"4.6";}
  function markerActiveR(m,selected){return m.classList.contains("mk-scale")?(selected?"6":"5.4"):(selected?"8":"7");}
  function entryBody(){return card&&card.querySelector(".btr-entrybody");}
  function restoreEntryOrder(tb){
    Array.from(tb.querySelectorAll("tr[data-i]"))
      .sort((a,b)=>Number(b.getAttribute("data-i"))-Number(a.getAttribute("data-i")))
      .forEach(r=>tb.appendChild(r));
  }
  function clearSelection(tb){
    tb.querySelectorAll("tr.sel").forEach(r=>r.classList.remove("sel"));
    card.querySelectorAll(".mk").forEach(m=>{m.classList.remove("sel");m.classList.remove("on");m.setAttribute("r",markerBaseR(m));});
    restoreEntryOrder(tb);
  }
  function selectEntry(i,scroll){
    const tb=entryBody();if(!tb)return;
    const tr=tb.querySelector('tr[data-i="'+i+'"]');
    const wasSel=tr&&tr.classList.contains("sel");
    clearSelection(tb);
    if(wasSel)return;
    const row=tb.querySelector('tr[data-i="'+i+'"]');
    const markers=card.querySelectorAll('.mk[data-i="'+i+'"]');
    if(row){tb.prepend(row);row.classList.add("sel");}
    markers.forEach(m=>{m.classList.add("sel");m.setAttribute("r",markerActiveR(m,true));});
    if(row&&scroll)row.scrollIntoView({behavior:"smooth",block:"nearest"});
  }
  /* An opener from the Backtest Results tab carries the tab's RiskD1 / RiskW1 levels (data-bt-rd, data-bt-rw):
     the report opens with its cards at those levels. Anywhere else they open at All. */
  function presetRisk(b){
    [["d","data-bt-rd"],["w","data-bt-rw"]].forEach(([tf,at])=>{
      const v=b.getAttribute(at);
      if(v!=null&&v!==""&&isFinite(Number(v)))applyRisk(tf,Number(v));
    });
  }
  /* Opened from one operation (the Backtest Results tab's losing operations): its row is selected as a click on
     its dot would, scrolled into view and flashed once. */
  function focusEntry(v){
    if(v==null||v===""||!modal||!modal.open)return;
    const i=Number(v),tb=entryBody();
    if(!tb||!tb.querySelector('tr[data-i="'+i+'"]'))return;
    selectEntry(i,false);
    const row=tb.querySelector('tr[data-i="'+i+'"]');
    row.classList.add("btr-flash");
    setTimeout(()=>row.classList.remove("btr-flash"),1900);
    requestAnimationFrame(()=>row.scrollIntoView({behavior:"smooth",block:"center"}));
  }

  function methodText(a){
    const bt=a.bt;
    const scaleSource=bt.scale_ohlc_source?(" Scale OHLC source: "+bt.scale_ohlc_source+"."):"";
    return '<div class="btr-method-body">'+
      '<p><b>Entry rule</b>First week when rounded weekly RSI(14) is at or below '+bt.threshold+(bt.monthly_cap!=null?' AND the in-progress monthly RSI(14) is at or below '+bt.monthly_cap+' (per-asset buy_mensal filter)':'')+(bt.risk_cap!=null?' AND RiskD1 at the week&#39;s close, on two decimals, is at or below '+bt.risk_cap.toFixed(2)+' (per-asset risk_d1 filter; a week without a score has no entry)':'')+'; consecutive weeks inside the zone count as one entry.'+(bt.warmup_weeks?' No entry starts in the first '+bt.warmup_weeks+' weeks of the history, while the weekly RSI is still settling.':'')+'</p>'+
      '<p><b>Scaled entries</b>Up to two blue fills: the weekly low only needs to touch each price 10% below the previous fill. '+(bt.peak_basis==="Weekly high"?'A weekly high above the principal signal candle high':'A weekly close above the principal signal candle close')+' cancels the remaining plan.</p>'+
      '<p><b>Entry price</b>The principal uses adjusted weekly close; each scale executes at its exact -10% trigger. Returns use the arithmetic average of equally sized lots. Avg price is that average, adjusted for dividends and splits; traded, shown only where later dividends or splits make it differ, is the average price traded at the time.</p>'+
      '<p><b>Holding clock</b>All horizons restart at the last fill in the operation; scaled fills remain inside the principal entry and do not increase Entries.</p>'+
      '<p><b>Average return</b>Mean return from average fill price to adjusted weekly close at the horizon end when completed; in-progress entries use the latest available close.</p>'+
      '<p><b>Peak return</b>'+(bt.peak_basis==="Weekly high"?"Highest adjusted weekly high":"Highest adjusted weekly close")+' inside the same horizon.</p>'+
      '<p><b>MAE</b>'+(bt.drawdown_basis==="Weekly low"?"Lowest adjusted weekly low":"Lowest adjusted weekly close")+' versus average fill price, starting after the last fill.</p>'+
      '<p><b>Average edge</b>Average 1Y return after RSI entries minus the average 12-month return from any week in the same history.</p>'+
      '<p><b>Filter</b><em>Entry rule</em>: another weekly RSI level or a monthly RSI cap re-runs this backtest with the same rules, so the entries, their weeks and prices change; the monthly cap is the buy_mensal gate, and an asset with a RiskD1 gate (risk_d1) can turn it off. <em>Volume at entry</em>: keeps the operations whose entry week&#39;s volume is above every one of the previous 4, 8 or 12 weekly candles (1, 2 or 3 months; weeks without volume are skipped). The scaled fills do not check it; an entry without its week&#39;s volume or 4 earlier candles never qualifies, and an entry in the week in progress counts the volume so far. <em>Risk at each fill</em>: each fill shows the Risk at its week close, RiskD1 on daily closes (374-day SMA) and RiskW1 on weekly closes (374-week SMA). A level keeps the fills at or below it, on the two decimals shown; with more than one set, a fill must pass each. An operation with only some fills kept is measured from those: their average price, every horizon from the last of them; the others read skipped. One with none leaves, and the other dots fade on the chart; Any week stays the whole history. Fills with fewer than 374 daily closes (RiskD1) or 374 weekly closes (RiskW1) behind them have no score and leave a view filtered on it. It never waits for the Risk to fall. The Filter returns to the asset&#39;s own rule each time the report opens, except from the Backtest Results tab, which opens it with the tab&#39;s RiskD1 and RiskW1 levels.</p>'+
      (hasIbov(a)?'<p><b>Ibov</b>Each fill of a Brazilian stock also shows the Ibovespa&#39;s RiskD1 at the close of its week (the index&#39;s own series, daily closes, 374-day SMA): the market&#39;s Risk then. The Filter&#39;s Ibov RiskD1 level keeps the fills at or below it, like the stock&#39;s own RiskD1 and RiskW1; a week without an Ibovespa score never qualifies.</p>':'')+
      '<p class="btr-method-note">Average Return includes in-progress entries marked &quot;so far&quot;; Peak Return, MAE, Positive at 1Y and time-to-peak use completed 1Y entries only. Both scales can fill in the same weekly candle if its low crosses both levels. If that candle also breaks the principal high, invalidation wins because weekly OHLC cannot establish the intrabar order.'+scaleSource+' Median return is still calculated internally as a distortion check. Click any chart dot to move its principal operation row to the top; click again to restore it.</p></div>';
  }

  // The asset's own entry rule beside its ticker: weekly RSI, plus the monthly RSI cap (buy_mensal) and the
  // RiskD1 gate (risk_d1) where set. The Filter's tests leave it as is.
  function setupHtml(key){
    const d=defOf(key),parts=[{c:"w",t:"RSI W &le; "+d.w,l:"weekly RSI(14) &le; "+d.w}];
    if(d.m!=null)parts.push({c:"m",t:"RSI M &le; "+d.m,l:"monthly RSI(14) &le; "+d.m});
    if(d.r!=null)parts.push({c:"r",t:"RiskD1 &le; "+d.r.toFixed(2),l:"RiskD1 &le; "+d.r.toFixed(2)});
    return '<span class="btr-setup" title="Entry setup of this asset: '+parts.map(p=>p.l).join(" and ")+'"><em>Setup</em>'+
      parts.map(p=>'<span class="'+p.c+'">'+p.t+'</span>').join('<i>+</i>')+'</span>';
  }
  function renderCard(){
    curA=currentA();viewRows=null;
    const a=curA,bt=a.bt;
    const rows=entryRows(a);
    card.innerHTML='<div class="btr-accent"></div>'+
      '<div class="btr-head"><div class="btr-title"><span class="nm">'+esc(a.name)+'</span><span class="tk">'+esc(a.tk)+'</span>'+setupHtml(curKey)+
      '<span class="src">'+esc(a.years)+'y</span></div>'+
      '<button class="btr-x" aria-label="Close">&times;</button></div>'+
      '<div class="btr-top">'+topHtml(a,null)+'</div>'+
      '<div class="btr-plot"><h4>Where the entries happened &mdash; weekly close, log scale</h4><div class="btr-chartbox"></div>'+
      '<div class="btr-legend"><span><i style="background:var(--rm-green)"></i>2y closed positive</span><span><i style="background:var(--rm-red)"></i>2y closed negative</span><span><i style="background:var(--rm-yellow)"></i>2y not completed yet</span><span><i style="background:var(--btr-scale)"></i>scaled entry</span><span>&mdash; hover a dot or a row · click a dot to highlight its operation</span></div></div>'+
      '<div class="btr-twrap"><table><thead><tr>'+entryHead(a)+'<th title="Worst weekly low versus the average fill price during the first year after the last fill">1Y MAE</th><th>1y close &amp; peak</th><th>2y close &amp; peak</th><th>3y close &amp; peak</th><th>5y close &amp; peak</th><th>10y close &amp; peak</th></tr></thead><tbody class="btr-entrybody">'+
      (rows||('<tr><td colspan="7" class="btr-emptyrow">No RSI entries found in this history.</td></tr>'))+'</tbody></table></div>'+
      '<details class="btr-method"><summary><span>Methodology <span aria-hidden="true">&#9432;</span></span></summary>'+methodText(a)+'</details>';
    card.querySelector(".btr-x").onclick=()=>modal.close();
    drawChart(card.querySelector(".btr-chartbox"),a);
    const tb=entryBody();
    if(tb){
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
    }
    if(cuts.d!=null||cuts.w!=null||cuts.i!=null||cuts.v!=null)applyView();
  }
  function openReport(key){
    const a=DATA[key];if(!a||!a.bt)return;
    ensureUI();
    curKey=key;sig=defOf(key);cuts={d:null,w:null,i:null,v:null};fmOpen=false;
    loadRuns(key);
    renderCard();
    if(!modal.open)modal.showModal();
    card.scrollTop=0;
    return true;
  }

  /* ---- delegated icon click (capture: beat the row-expand handler) ---- */
  document.addEventListener("click",function(e){
    const b=e.target.closest&&e.target.closest(".bt-ico");
    if(!b)return;
    e.preventDefault();e.stopPropagation();
    if(openReport(b.getAttribute("data-bt"))){presetRisk(b);focusEntry(b.getAttribute("data-bt-entry"));}
  },true);
  document.addEventListener("keydown",function(e){
    if((e.key==="Enter"||e.key===" ")&&document.activeElement&&document.activeElement.classList.contains("bt-ico")){
      e.preventDefault();e.stopPropagation();
      const b=document.activeElement;
      if(openReport(b.getAttribute("data-bt"))){presetRisk(b);focusEntry(b.getAttribute("data-bt-entry"));}
    }
  },true);
})();
"""


# ==============================================================
# DATA FETCHING
# ==============================================================
# Approved "field v3 / fm" visual layer (overview, Sector Radar, matrix, KPIs).
# Copied verbatim from the approved prototype and loaded after every other stylesheet;
# its selectors are scoped to body.research-v2.profile-field-v3.fm. Some layers target
# elements this generator does not render (zone guide, "Queda" column); they are inert.
FM_PROTOTYPE_CSS = r"""
body.research-v2.profile-field-v3:not(.fundamental-open):not(.backtest-open) .overview-section-heading{
  display:flex;
  width:var(--content-width);
  max-width:none;
  align-items:flex-end;
  justify-content:space-between;
  gap:20px;
  margin:31px auto 0;
  padding:0 2px 12px;
  border-bottom:1px solid rgba(148,163,184,.11);
}
.research-v2.profile-field-v3 .overview-section-heading > div:first-child > span{
  color:var(--rm-cyan);
  font-family:var(--mono);
  font-size:.58rem;
  font-weight:850;
  letter-spacing:.19em;
}
.research-v2.profile-field-v3 .overview-section-heading h2{
  margin:5px 0 0;
  color:#eaf2f8;
  font-size:1.05rem;
  font-weight:880;
  letter-spacing:-.025em;
}
.research-v2.profile-field-v3 .overview-section-heading p{
  margin:4px 0 0;
  color:#67798c;
  font-size:.65rem;
  font-weight:650;
}
.research-v2.profile-field-v3 .overview-heading-meta{
  display:flex;
  align-items:center;
  gap:7px;
  padding:6px 9px;
  border:1px solid rgba(148,163,184,.12);
  border-radius:999px;
  color:#718396;
  background:rgba(5,10,16,.42);
  font-family:var(--mono);
  font-size:.56rem;
  font-weight:800;
  white-space:nowrap;
}
.research-v2.profile-field-v3 .overview-rank-heading{margin-top:34px!important}

body.research-v2.profile-field-v3:not(.fundamental-open):not(.backtest-open) .overview-section-heading + .wc-section{
  padding-top:12px;
}
@media(min-width:1301px){
  body.research-v2.profile-field-v3:not(.fundamental-open):not(.backtest-open) .wc-section{
    grid-template-columns:minmax(0,.85fr) minmax(0,.85fr) minmax(0,1.3fr);
  }
}
.research-v2.profile-field-v3 .overview-section-heading + .desk-highlights .highlight-card,
.research-v2.profile-field-v3 .overview-rankings .highlight-card{
  border-radius:13px;
  border-color:rgba(148,163,184,.14);
  background:
    linear-gradient(180deg,rgba(255,255,255,.018),transparent 34%),
    rgba(8,14,21,.78);
  box-shadow:0 16px 42px rgba(0,0,0,.16),inset 0 1px 0 rgba(255,255,255,.02);
}
.research-v2.profile-field-v3 .overview-section-heading + .desk-highlights .highlight-card:hover,
.research-v2.profile-field-v3 .overview-rankings .highlight-card:hover{
  border-color:rgba(125,177,255,.22);
  box-shadow:0 20px 48px rgba(0,0,0,.22),inset 0 1px 0 rgba(255,255,255,.03);
}
.research-v2.profile-field-v3 .overview-section-heading + .desk-highlights .highlight-head,
.research-v2.profile-field-v3 .overview-rankings .highlight-head{
  padding-bottom:12px;
  border-bottom:1px solid rgba(148,163,184,.09);
}
.research-v2.profile-field-v3 .overview-rankings{padding-top:12px!important}

@media(max-width:760px){
  body.research-v2.profile-field-v3:not(.fundamental-open):not(.backtest-open) .overview-section-heading{
    align-items:flex-start;
    flex-direction:column;
  }
}



/* ===== VISÃO GERAL V4 · CONTEXTUAL MARKET MAP ===== */

.research-v2.profile-field-v3 .zone-guide-head{
  display:flex;
  align-items:flex-end;
  justify-content:space-between;
  gap:24px;
  padding:17px 20px 14px;
  border-bottom:1px solid rgba(148,163,184,.1);
}
.research-v2.profile-field-v3 .zone-guide-head > div:first-child > span{
  color:var(--rm-cyan);
  font-family:var(--mono);
  font-size:.58rem;
  font-weight:850;
  letter-spacing:.19em;
}
.research-v2.profile-field-v3 .zone-guide-head h2{
  margin:5px 0 0;
  color:#edf4f8;
  font-size:1.08rem;
  font-weight:880;
  letter-spacing:-.025em;
}
.research-v2.profile-field-v3 .zone-guide-head p{
  margin:5px 0 0;
  color:#708296;
  font-size:.66rem;
  font-weight:650;
}
.research-v2.profile-field-v3 .zone-guide-note{
  display:flex;
  align-items:center;
  gap:7px;
  padding:6px 10px;
  border:1px solid rgba(67,215,232,.15);
  border-radius:999px;
  color:#7893a2;
  background:rgba(67,215,232,.035);
  font-family:var(--mono);
  font-size:.56rem;
  font-weight:800;
  white-space:nowrap;
}
.research-v2.profile-field-v3 .zone-guide-note i{
  width:5px;height:5px;border-radius:50%;background:var(--rm-cyan);box-shadow:0 0 8px rgba(67,215,232,.62)
}
.research-v2.profile-field-v3 .zone-guide-grid{
  display:grid;
  grid-template-columns:repeat(4,minmax(0,1fr));
}
.research-v2.profile-field-v3 .zone-guide-card{
  position:relative;
  min-height:126px;
  padding:17px 19px 18px;
  border-left:1px solid rgba(148,163,184,.085);
  background:
    radial-gradient(circle at 100% 0,rgba(var(--zone-rgb),.075),transparent 44%),
    linear-gradient(180deg,rgba(255,255,255,.014),transparent);
  transition:background .18s ease,border-color .18s ease,transform .18s ease;
}
.research-v2.profile-field-v3 .zone-guide-card:first-child{border-left:0}
.research-v2.profile-field-v3 .zone-guide-card:hover{
  z-index:2;
  background:
    radial-gradient(circle at 100% 0,rgba(var(--zone-rgb),.125),transparent 48%),
    linear-gradient(180deg,rgba(255,255,255,.025),transparent);
}
.research-v2.profile-field-v3 .zone-guide-top{
  display:flex;
  align-items:center;
  gap:8px;
}
.research-v2.profile-field-v3 .zone-guide-marker{
  width:7px;
  height:7px;
  flex:0 0 7px;
  border-radius:50%;
  background:var(--zone);
  box-shadow:0 0 11px rgba(var(--zone-rgb),.55),0 0 0 4px rgba(var(--zone-rgb),.07);
}
.research-v2.profile-field-v3 .zone-guide-top b{
  color:#dce7ef;
  font-size:.72rem;
  font-weight:850;
}
.research-v2.profile-field-v3 .zone-guide-top small{
  margin-left:auto;
  color:rgba(var(--zone-rgb),.34);
  font-family:var(--mono);
  font-size:.86rem;
  font-weight:900;
}
.research-v2.profile-field-v3 .zone-guide-card p{
  margin:12px 0 0;
  color:#718396;
  font-size:.63rem;
  font-weight:650;
  line-height:1.55;
}

.research-v2.profile-field-v3 .overview-section-heading h2{font-size:1.12rem}
.research-v2.profile-field-v3 .overview-section-heading p{font-size:.67rem}
.research-v2.profile-field-v3 .overview-heading-meta{
  border-color:rgba(125,177,255,.14);
  background:rgba(7,13,20,.58);
}
.research-v2.profile-field-v3 .overview-section-heading + .desk-highlights .highlight-card,
.research-v2.profile-field-v3 .overview-rankings .highlight-card{
  border-color:rgba(125,177,255,.14);
  background:
    radial-gradient(circle at 100% 0,rgba(67,215,232,.035),transparent 40%),
    linear-gradient(180deg,rgba(255,255,255,.018),transparent 34%),
    rgba(7,13,20,.82);
  box-shadow:0 18px 48px rgba(0,0,0,.18),inset 0 1px 0 rgba(255,255,255,.022);
}
.research-v2.profile-field-v3 .wc-neartrigger{
  background:
    radial-gradient(circle at 100% 0,rgba(241,188,75,.055),transparent 42%),
    linear-gradient(180deg,rgba(255,255,255,.018),transparent 34%),
    rgba(7,13,20,.82)!important;
}
.research-v2.profile-field-v3 .nt-watch{
  display:inline-flex;
  align-items:center;
  min-height:25px;
  padding:5px 9px;
  border:1px solid rgba(241,188,75,.2);
  border-radius:999px;
  color:#d9b866;
  background:rgba(241,188,75,.055);
  font-size:.6rem;
  font-weight:820;
  white-space:nowrap;
}
.research-v2.profile-field-v3 .nt-dist.nt-buy,
.research-v2.profile-field-v3 .nt-dist.nt-sell{
  display:inline-flex;
  align-items:center;
  min-height:25px;
  padding:5px 9px;
  border-radius:999px;
  font-size:.6rem;
  font-weight:820;
  white-space:nowrap;
}
.research-v2.profile-field-v3 .nt-dist.nt-buy{
  border:1px solid rgba(53,208,143,.24);
  color:#58dba2;
  background:rgba(53,208,143,.075);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.018);
}
.research-v2.profile-field-v3 .nt-dist.nt-sell{
  border:1px solid rgba(240,111,104,.24);
  color:#f1847d;
  background:rgba(240,111,104,.075);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.018);
}
.research-v2.profile-field-v3 .wc-foot{
  color:#667a8e;
  line-height:1.55;
}

@media(max-width:1180px){
  .research-v2.profile-field-v3 .zone-guide-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .research-v2.profile-field-v3 .zone-guide-card:nth-child(3){border-left:0;border-top:1px solid rgba(148,163,184,.085)}
  .research-v2.profile-field-v3 .zone-guide-card:nth-child(4){border-top:1px solid rgba(148,163,184,.085)}
}
@media(max-width:760px){
  .research-v2.profile-field-v3 .zone-guide-head{align-items:flex-start;flex-direction:column;gap:12px;padding:16px}
  .research-v2.profile-field-v3 .zone-guide-grid{grid-template-columns:1fr}
  .research-v2.profile-field-v3 .zone-guide-card{min-height:auto;border-left:0;border-top:1px solid rgba(148,163,184,.085)}
  .research-v2.profile-field-v3 .zone-guide-card:first-child{border-top:0}
}


/* ===== VISÃO GERAL V5 · FINAL REFINEMENTS ===== */
/* Guia de leitura: menor altura, porém com tipografia realmente legível. */
.research-v2.profile-field-v3 .zone-guide-head{
  padding:11px 18px 9px;
}
.research-v2.profile-field-v3 .zone-guide-head > div:first-child > span{
  font-size:.66rem;
}
.research-v2.profile-field-v3 .zone-guide-head h2{
  margin-top:4px;
  font-size:1.16rem;
}
.research-v2.profile-field-v3 .zone-guide-head p{
  margin-top:4px;
  font-size:.74rem;
  line-height:1.4;
}
.research-v2.profile-field-v3 .zone-guide-note{
  padding:5px 9px;
  font-size:.62rem;
}
.research-v2.profile-field-v3 .zone-guide-card{
  min-height:104px;
  padding:13px 17px 14px;
}
.research-v2.profile-field-v3 .zone-guide-top b{
  font-size:.81rem;
}
.research-v2.profile-field-v3 .zone-guide-top small{
  font-size:.8rem;
}
.research-v2.profile-field-v3 .zone-guide-card p{
  margin-top:9px;
  color:#8799aa;
  font-size:.71rem;
  font-weight:660;
  line-height:1.48;
}

/* Mudanças e acompanhamento: três cards com a mesma largura. */
@media(min-width:1181px){
  body.research-v2.profile-field-v3:not(.fundamental-open):not(.backtest-open) .wc-section{
    grid-template-columns:repeat(3,minmax(0,1fr));
  }
  body.research-v2.profile-field-v3:not(.fundamental-open):not(.backtest-open) .wc-card.wc-neartrigger{
    grid-column:auto;
  }
}

@media(max-width:760px){
  .research-v2.profile-field-v3 .zone-guide-head{padding:14px 16px 11px}
  .research-v2.profile-field-v3 .zone-guide-card{min-height:auto;padding:15px 16px}
  .research-v2.profile-field-v3 .zone-guide-card p{font-size:.74rem}
}



/* ===== VISÃO GERAL V6 · READABILITY SYSTEM =====
   Escala pensada para leitura confortável em 100% de zoom.
   Escopo restrito à Visão Geral; Fundamentos, Ciclos, modais e matriz permanecem intactos. */

/* Guia de leitura: texto explicativo com tamanho editorial mínimo. */
.research-v2.profile-field-v3 .zone-guide-head{
  padding:14px 20px 12px;
}
.research-v2.profile-field-v3 .zone-guide-head > div:first-child > span{
  font-size:.72rem;
  letter-spacing:.17em;
}
.research-v2.profile-field-v3 .zone-guide-head h2{
  margin-top:5px;
  font-size:1.28rem;
  line-height:1.2;
}
.research-v2.profile-field-v3 .zone-guide-head p{
  max-width:880px;
  margin-top:6px;
  color:#91a2b4;
  font-size:.86rem;
  font-weight:640;
  line-height:1.5;
}
.research-v2.profile-field-v3 .zone-guide-note{
  padding:7px 11px;
  font-size:.68rem;
}
.research-v2.profile-field-v3 .zone-guide-card{
  min-height:132px;
  padding:16px 19px 18px;
}
.research-v2.profile-field-v3 .zone-guide-top{
  gap:9px;
}
.research-v2.profile-field-v3 .zone-guide-top b{
  font-size:.91rem;
  line-height:1.3;
}
.research-v2.profile-field-v3 .zone-guide-top small{
  font-size:.86rem;
}
.research-v2.profile-field-v3 .zone-guide-card p{
  margin-top:11px;
  color:#91a2b4;
  font-size:.8rem;
  font-weight:630;
  line-height:1.58;
}

/* Títulos das seções e seus resumos. */
.research-v2.profile-field-v3 .overview-section-heading > div:first-child > span{
  font-size:.7rem;
  letter-spacing:.17em;
}
.research-v2.profile-field-v3 .overview-section-heading h2{
  font-size:1.22rem;
  line-height:1.25;
}
.research-v2.profile-field-v3 .overview-section-heading p{
  margin-top:6px;
  color:#8496a8;
  font-size:.82rem;
  font-weight:640;
  line-height:1.5;
}
.research-v2.profile-field-v3 .overview-heading-meta{
  font-size:.65rem;
}

/* Responsividade: manter legibilidade, sem comprimir os textos novamente. */
@media(max-width:1180px){
  .research-v2.profile-field-v3 .zone-guide-card{min-height:142px}
}
@media(max-width:760px){
  .research-v2.profile-field-v3 .zone-guide-head{padding:16px 17px 14px}
  .research-v2.profile-field-v3 .zone-guide-head p{font-size:.88rem}
  .research-v2.profile-field-v3 .zone-guide-card{
    min-height:auto;
    padding:17px;
  }
  .research-v2.profile-field-v3 .zone-guide-card p{font-size:.84rem}
  .research-v2.profile-field-v3 .overview-section-heading p{font-size:.84rem}
}


/* Prevent overview-only headings from leaking into other tabs. */
body.research-v2.profile-field-v3.backtest-open .overview-section-heading,
body.research-v2.profile-field-v3.profit-open .overview-section-heading,
body.research-v2.profile-field-v3.fundamental-open .overview-section-heading{
  display:none!important;
}




/* ===== V9 · RADAR SETORIAL + MATRIZ QUANTITATIVA ===== */
.research-v2.profile-field-v3 .sector-radar{
  position:relative;
  margin:20px 0 22px;
  border:1px solid rgba(125,177,255,.2);
  border-radius:16px;
  background:
    radial-gradient(circle at 86% 4%,rgba(67,215,232,.075),transparent 28%),
    linear-gradient(145deg,rgba(85,166,255,.045),transparent 38%),
    rgba(7,12,18,.84);
  box-shadow:0 24px 64px rgba(0,0,0,.25);
  overflow:hidden;
  isolation:isolate;
}
.research-v2.profile-field-v3 .sector-radar::before{
  content:"";position:absolute;inset:0;z-index:-1;pointer-events:none;opacity:.22;
  background:
    linear-gradient(120deg,transparent 0 19%,rgba(67,215,232,.1) 19.1% 19.2%,transparent 19.3% 100%),
    linear-gradient(60deg,transparent 0 72%,rgba(111,168,255,.08) 72.1% 72.2%,transparent 72.3% 100%);
}
.research-v2.profile-field-v3 .sector-radar-head{
  display:flex;align-items:center;justify-content:space-between;gap:28px;
  padding:24px 26px 20px;border-bottom:1px solid rgba(148,163,184,.12);
}
.research-v2.profile-field-v3 .sector-radar-copy{max-width:900px}
.research-v2.profile-field-v3 .sector-radar-eyebrow,
.research-v2.profile-field-v3 .matrix-intro-copy>span{
  display:block;color:var(--rm-cyan);font-family:var(--mono);font-size:.72rem;font-weight:850;
  letter-spacing:.16em;text-transform:uppercase;
}
.research-v2.profile-field-v3 .sector-radar-copy h2{
  margin:8px 0 0;color:var(--rm-text);font-size:clamp(1.35rem,1.8vw,1.72rem);
  font-weight:880;letter-spacing:-.035em;line-height:1.12;
}
.research-v2.profile-field-v3 .sector-radar-copy p{
  max-width:820px;margin:9px 0 0;color:#9fb0c1;font-size:.93rem;font-weight:560;line-height:1.58;
}
.research-v2.profile-field-v3 .sector-radar-coverage{
  min-width:160px;padding:12px 16px;border:1px solid rgba(67,215,232,.18);border-radius:12px;
  background:rgba(67,215,232,.045);text-align:right;
}
.research-v2.profile-field-v3 .sector-radar-coverage strong{
  display:block;color:var(--rm-cyan);font-family:var(--mono);font-size:1.45rem;line-height:1;
}
.research-v2.profile-field-v3 .sector-radar-coverage span,
.research-v2.profile-field-v3 .sector-radar-coverage small{display:block;margin-top:5px;color:#b7c5d2;font-size:.76rem;font-weight:750}
.research-v2.profile-field-v3 .sector-radar-coverage small{color:var(--rm-dim);font-size:.69rem}

.research-v2.profile-field-v3 .radar-sector-selector{
  display:grid;grid-template-columns:repeat(8,minmax(0,1fr));gap:8px;padding:16px 18px;
  border-bottom:1px solid rgba(148,163,184,.11);background:rgba(3,8,13,.32);
}
.research-v2.profile-field-v3 .radar-sector-chip{
  position:relative;display:grid;grid-template-columns:8px minmax(0,1fr) auto;align-items:center;gap:8px;
  min-height:46px;padding:8px 10px;border:1px solid rgba(148,163,184,.13);border-radius:10px;
  background:linear-gradient(180deg,rgba(255,255,255,.025),rgba(255,255,255,.008));
  color:#9eacba;font-family:var(--font);font-size:.73rem;font-weight:730;text-align:left;cursor:pointer;
  transition:transform .18s,border-color .18s,background .18s,color .18s,box-shadow .18s,opacity .18s;
}
.research-v2.profile-field-v3 .radar-sector-chip:hover{
  transform:translateY(-1px);color:#e8f1f7;border-color:color-mix(in srgb,var(--sc) 35%,rgba(148,163,184,.15));
  background:linear-gradient(180deg,rgba(255,255,255,.05),rgba(255,255,255,.015));
}
.research-v2.profile-field-v3 .radar-sector-chip.active{
  color:#f5fbff;border-color:color-mix(in srgb,var(--sc) 56%,rgba(255,255,255,.08));
  background:linear-gradient(150deg,color-mix(in srgb,var(--sc) 12%,rgba(10,16,23,.96)),rgba(10,16,23,.9));
  box-shadow:0 12px 28px color-mix(in srgb,var(--sc) 11%,transparent),inset 0 1px 0 rgba(255,255,255,.06);
}
.research-v2.profile-field-v3 .radar-sector-chip.dimmed{opacity:.58}
.research-v2.profile-field-v3 .radar-chip-dot{
  width:7px;height:7px;border-radius:50%;background:var(--sc);opacity:.68;
  box-shadow:0 0 0 3px color-mix(in srgb,var(--sc) 8%,transparent);
}
.research-v2.profile-field-v3 .radar-sector-chip.active .radar-chip-dot{
  opacity:1;box-shadow:0 0 12px color-mix(in srgb,var(--sc) 72%,transparent),0 0 0 3px color-mix(in srgb,var(--sc) 13%,transparent);
}
.research-v2.profile-field-v3 .radar-chip-label{overflow:hidden;text-overflow:ellipsis;line-height:1.18}
.research-v2.profile-field-v3 .radar-chip-count{
  min-width:23px;padding:3px 5px;border:1px solid rgba(148,163,184,.12);border-radius:999px;
  background:rgba(2,6,12,.34);color:#8090a1;font-family:var(--mono);font-size:.62rem;font-weight:850;text-align:center;
}
.research-v2.profile-field-v3 .radar-sector-chip.active .radar-chip-count{color:color-mix(in srgb,var(--sc) 70%,white);border-color:color-mix(in srgb,var(--sc) 22%,transparent)}

.research-v2.profile-field-v3 .radar-detail{
  display:grid;grid-template-columns:minmax(0,1fr) minmax(290px,340px);gap:0;min-height:292px;
  border-top:1px solid color-mix(in srgb,var(--active-sector) 16%,transparent);
}
.research-v2.profile-field-v3 .radar-detail-main{padding:22px 24px 20px}
.research-v2.profile-field-v3 .radar-detail-heading{display:flex;align-items:flex-start;justify-content:space-between;gap:18px}
.research-v2.profile-field-v3 .radar-detail-label{
  color:color-mix(in srgb,var(--active-sector) 78%,white);font-family:var(--mono);font-size:.67rem;font-weight:850;letter-spacing:.13em;text-transform:uppercase;
}
.research-v2.profile-field-v3 .radar-detail-heading h3{margin:6px 0 0;color:#edf5fa;font-size:1.34rem;font-weight:880;letter-spacing:-.03em}
.research-v2.profile-field-v3 .radar-detail-heading p{margin:6px 0 0;color:#8797a8;font-size:.82rem;line-height:1.45}
.research-v2.profile-field-v3 .radar-assets-badge{
  flex:0 0 auto;padding:7px 10px;border:1px solid color-mix(in srgb,var(--active-sector) 22%,rgba(148,163,184,.1));
  border-radius:999px;background:color-mix(in srgb,var(--active-sector) 6%,rgba(4,9,15,.7));
  color:#c9d5df;font-family:var(--mono);font-size:.68rem;font-weight:800;
}
.research-v2.profile-field-v3 .radar-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-top:18px}
.research-v2.profile-field-v3 .radar-metric{
  min-height:92px;padding:14px 15px;border:1px solid rgba(148,163,184,.12);border-radius:11px;
  background:linear-gradient(160deg,rgba(255,255,255,.026),rgba(255,255,255,.006));
}
.research-v2.profile-field-v3 .radar-metric span{display:block;color:#8ea0b1;font-size:.72rem;font-weight:780}
.research-v2.profile-field-v3 .radar-metric strong{display:block;margin-top:8px;color:#ecf4f9;font-family:var(--mono);font-size:1.42rem;font-weight:900;letter-spacing:-.04em;line-height:1}
.research-v2.profile-field-v3 .radar-metric small{display:block;margin-top:8px;color:#637487;font-size:.65rem;font-weight:670}
.research-v2.profile-field-v3 .radar-metric-lower strong{color:var(--rm-green)}
.research-v2.profile-field-v3 .radar-metric-upper strong{color:var(--rm-red)}
.research-v2.profile-field-v3 .radar-distribution{margin-top:14px;padding:13px 15px;border:1px solid rgba(148,163,184,.11);border-radius:11px;background:rgba(2,7,12,.34)}
.research-v2.profile-field-v3 .radar-distribution-head{display:flex;align-items:center;justify-content:space-between;gap:12px;color:#aab8c5;font-size:.72rem;font-weight:780}
.research-v2.profile-field-v3 .radar-distribution-head strong{color:#748596;font-family:var(--mono);font-size:.65rem}
.research-v2.profile-field-v3 .radar-zone-bar{display:flex;height:9px;margin-top:10px;overflow:hidden;border-radius:999px;background:rgba(148,163,184,.08)}
.research-v2.profile-field-v3 .radar-zone-bar span{display:block;min-width:0;height:100%;transition:flex-basis .28s ease}
.research-v2.profile-field-v3 .radar-zone-bar .z-ultra{background:#34d399}.research-v2.profile-field-v3 .radar-zone-bar .z-buy{background:#65dca6}
.research-v2.profile-field-v3 .radar-zone-bar .z-neutral{background:#6fa8ff}.research-v2.profile-field-v3 .radar-zone-bar .z-sell{background:#f06f68}
.research-v2.profile-field-v3 .radar-zone-legend{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:9px;margin-top:11px}
.research-v2.profile-field-v3 .radar-zone-legend span{display:flex;align-items:center;gap:6px;min-width:0;color:#8192a4;font-size:.67rem;font-weight:690;white-space:nowrap}
.research-v2.profile-field-v3 .radar-zone-legend i{width:6px;height:6px;flex:0 0 6px;border-radius:50%}
.research-v2.profile-field-v3 .radar-zone-legend .z-ultra{background:#34d399}.research-v2.profile-field-v3 .radar-zone-legend .z-buy{background:#65dca6}
.research-v2.profile-field-v3 .radar-zone-legend .z-neutral{background:#6fa8ff}.research-v2.profile-field-v3 .radar-zone-legend .z-sell{background:#f06f68}
.research-v2.profile-field-v3 .radar-zone-legend b{margin-left:auto;color:#c9d5df;font-family:var(--mono);font-size:.68rem}

.research-v2.profile-field-v3 .radar-highlight{
  position:relative;padding:22px 21px;border-left:1px solid color-mix(in srgb,var(--active-sector) 20%,rgba(148,163,184,.1));
  background:radial-gradient(circle at 80% 8%,color-mix(in srgb,var(--active-sector) 12%,transparent),transparent 38%),rgba(5,11,17,.52);
}
.research-v2.profile-field-v3 .radar-highlight::before{content:"";position:absolute;inset:0 auto 0 0;width:2px;background:linear-gradient(180deg,transparent,var(--active-sector),transparent);opacity:.62}
.research-v2.profile-field-v3 .radar-highlight-eyebrow{color:color-mix(in srgb,var(--active-sector) 72%,white);font-family:var(--mono);font-size:.68rem;font-weight:850;letter-spacing:.13em;text-transform:uppercase}
.research-v2.profile-field-v3 .radar-highlight-asset{display:flex;align-items:center;gap:12px;margin-top:18px}
.research-v2.profile-field-v3 .radar-highlight-rank{display:grid;width:36px;height:36px;place-items:center;border:1px solid color-mix(in srgb,var(--active-sector) 28%,transparent);border-radius:10px;background:color-mix(in srgb,var(--active-sector) 7%,transparent);color:color-mix(in srgb,var(--active-sector) 76%,white);font-family:var(--mono);font-size:.72rem;font-weight:900}
.research-v2.profile-field-v3 .radar-highlight-asset strong{display:block;color:#f1f7fb;font-family:var(--mono);font-size:1.25rem;font-weight:900;letter-spacing:-.025em}
.research-v2.profile-field-v3 .radar-highlight-asset span{display:block;margin-top:4px;color:#7f91a3;font-size:.75rem;font-weight:720}
.research-v2.profile-field-v3 .radar-highlight-readings{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:18px}
.research-v2.profile-field-v3 .radar-highlight-readings span{padding:10px;border:1px solid rgba(148,163,184,.11);border-radius:9px;color:#77899a;font-size:.68rem;font-weight:720}
.research-v2.profile-field-v3 .radar-highlight-readings b{display:block;margin-top:5px;color:#dce7ee;font-family:var(--mono);font-size:1rem}
.research-v2.profile-field-v3 .radar-highlight p{margin:16px 0 0;color:#91a2b2;font-size:.76rem;line-height:1.55}
.research-v2.profile-field-v3 .radar-view-assets{display:flex;width:100%;align-items:center;justify-content:space-between;margin-top:17px;padding:10px 12px;border:1px solid color-mix(in srgb,var(--active-sector) 25%,rgba(148,163,184,.1));border-radius:9px;background:color-mix(in srgb,var(--active-sector) 6%,rgba(3,8,13,.7));color:#cdd9e2;font-size:.73rem;font-weight:800;cursor:pointer;transition:.18s}
.research-v2.profile-field-v3 .radar-view-assets:hover{border-color:color-mix(in srgb,var(--active-sector) 52%,transparent);color:#fff;transform:translateY(-1px)}

.research-v2.profile-field-v3 .matrix-intro{
  display:flex;align-items:center;justify-content:space-between;gap:28px;margin:25px 0 12px;padding:20px 22px;
  border:1px solid rgba(125,177,255,.18);border-radius:14px;background:linear-gradient(130deg,rgba(85,166,255,.055),transparent 42%),rgba(8,14,21,.76);
}
.research-v2.profile-field-v3 .matrix-intro-copy{max-width:840px}
.research-v2.profile-field-v3 .matrix-intro-copy h2{margin:7px 0 0;color:#edf4f8;font-size:1.3rem;font-weight:880;letter-spacing:-.03em}
.research-v2.profile-field-v3 .matrix-intro-copy p{margin:8px 0 0;color:#91a1b1;font-size:.84rem;line-height:1.52}
.research-v2.profile-field-v3 .matrix-sector-context{display:flex;align-items:center;gap:10px;min-width:230px;padding:11px 12px;border:1px solid color-mix(in srgb,var(--context-color) 22%,rgba(148,163,184,.1));border-radius:11px;background:color-mix(in srgb,var(--context-color) 5%,rgba(3,8,13,.68))}
.research-v2.profile-field-v3 .matrix-context-dot{width:8px;height:8px;flex:0 0 8px;border-radius:50%;background:var(--context-color);box-shadow:0 0 12px color-mix(in srgb,var(--context-color) 65%,transparent)}
.research-v2.profile-field-v3 .matrix-sector-context>div{min-width:0;flex:1}
.research-v2.profile-field-v3 .matrix-sector-context strong{display:block;overflow:hidden;color:#dce7ee;font-size:.78rem;font-weight:820;text-overflow:ellipsis;white-space:nowrap}
.research-v2.profile-field-v3 .matrix-sector-context small{display:block;margin-top:4px;color:#718294;font-family:var(--mono);font-size:.64rem;font-weight:720}
.research-v2.profile-field-v3 #matrixClearSector{padding:6px 8px;border:1px solid rgba(148,163,184,.13);border-radius:7px;background:rgba(255,255,255,.025);color:#91a2b2;font-size:.65rem;font-weight:760;cursor:pointer}
.research-v2.profile-field-v3 #matrixClearSector:hover{color:#fff;border-color:rgba(67,215,232,.3)}
.research-v2.profile-field-v3 .matrix-filter-strip{margin-bottom:14px}
.research-v2.profile-field-v3 .matrix-filter-strip .filter-group+ .filter-group{display:none}

@media(max-width:1240px){
  .research-v2.profile-field-v3 .radar-sector-selector{grid-template-columns:repeat(4,minmax(0,1fr))}
  .research-v2.profile-field-v3 .radar-detail{grid-template-columns:1fr}
  .research-v2.profile-field-v3 .radar-highlight{border-left:0;border-top:1px solid rgba(148,163,184,.12)}
  .research-v2.profile-field-v3 .radar-highlight-readings{max-width:360px}
}
@media(max-width:820px){
  .research-v2.profile-field-v3 .sector-radar-head,.research-v2.profile-field-v3 .matrix-intro{align-items:flex-start;flex-direction:column}
  .research-v2.profile-field-v3 .sector-radar-coverage{width:100%;text-align:left}
  .research-v2.profile-field-v3 .radar-sector-selector{grid-template-columns:repeat(2,minmax(0,1fr));padding:13px}
  .research-v2.profile-field-v3 .radar-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
  .research-v2.profile-field-v3 .radar-zone-legend{grid-template-columns:repeat(2,minmax(0,1fr))}
  .research-v2.profile-field-v3 .matrix-sector-context{width:100%}
}
@media(max-width:520px){
  /* Antes esta faixa era `display:flex;overflow-x:auto` com chips de 178px fixos.
     Com 16 setores isso gerava ~3000px de rolagem horizontal — cerca de 9
     viewports de swipe em 320px só para alcançar o último setor. Em grade de 2
     colunas todos ficam alcançáveis por rolagem vertical normal. */
  .research-v2.profile-field-v3 .radar-sector-selector{grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;padding:12px}
  .research-v2.profile-field-v3 .radar-detail-main,.research-v2.profile-field-v3 .radar-highlight{padding:18px 15px}
  .research-v2.profile-field-v3 .radar-metrics{grid-template-columns:1fr 1fr}
  .research-v2.profile-field-v3 .radar-detail-heading{flex-direction:column}
}



/* ===== V10 · MATRIZ PREMIUM REFINEMENT ===== */
.research-v2.profile-field-v3 .matrix-intro{
  margin-top:28px;
  padding:22px 24px;
  border:1px solid rgba(125,177,255,.18);
  border-radius:15px;
  background:
    linear-gradient(118deg,rgba(67,215,232,.055),transparent 38%),
    rgba(6,11,17,.78);
  box-shadow:0 18px 52px rgba(0,0,0,.2);
}
.research-v2.profile-field-v3 .matrix-intro-copy>span{font-size:.74rem}
.research-v2.profile-field-v3 .matrix-intro-copy h2{
  margin-top:7px;
  font-size:clamp(1.32rem,1.65vw,1.62rem);
  letter-spacing:-.035em;
}
.research-v2.profile-field-v3 .matrix-intro-copy p{
  max-width:780px;
  margin-top:8px;
  color:#9eafbf;
  font-size:.91rem;
  line-height:1.58;
}
.research-v2.profile-field-v3 .matrix-sector-context{
  min-width:240px;
  padding:10px 13px;
  border-color:color-mix(in srgb,var(--context-color) 22%,rgba(148,163,184,.1));
  border-radius:11px;
  background:color-mix(in srgb,var(--context-color) 5%,rgba(3,8,13,.62));
}
.research-v2.profile-field-v3 .matrix-sector-context strong{font-size:.84rem}
.research-v2.profile-field-v3 .matrix-sector-context small{font-size:.72rem}

/* One institutional segmented control, without repeated summaries. */
.research-v2.profile-field-v3 .matrix-filter-strip.filter-strip{
  position:relative;
  display:flex;
  align-items:center;
  gap:14px;
  margin:12px 0 14px;
  padding:10px 12px;
  border:1px solid rgba(125,177,255,.17);
  border-radius:13px;
  background:rgba(5,10,16,.82);
  box-shadow:0 14px 34px rgba(0,0,0,.17),inset 0 1px 0 rgba(255,255,255,.025);
  backdrop-filter:blur(14px);
}
.research-v2.profile-field-v3 .matrix-filter-strip .signal-filter{
  display:grid;
  width:100%;
  grid-template-columns:112px repeat(5,minmax(0,1fr));
  gap:5px;
  align-items:center;
}
.research-v2.profile-field-v3 .matrix-filter-strip .signal-filter>label{
  padding:0 10px;
  color:#8394a5;
  font-size:.73rem;
  font-weight:800;
  letter-spacing:.08em;
  text-transform:uppercase;
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn{
  min-height:39px;
  padding:8px 10px;
  border-color:transparent;
  border-radius:8px;
  background:transparent;
  color:#8798a8;
  font-size:.76rem;
  font-weight:780;
  box-shadow:none;
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn:hover{
  border-color:rgba(148,163,184,.14);
  background:rgba(255,255,255,.03);
  color:#dce8ef;
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn.active{
  color:#f5fbff;
  border-color:rgba(67,215,232,.26);
  background:linear-gradient(180deg,rgba(67,215,232,.13),rgba(67,215,232,.045));
  box-shadow:0 8px 22px rgba(0,0,0,.18),inset 0 0 0 1px rgba(255,255,255,.025);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="UltraBuy"].active,
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="Buy"].active{
  color:#d8fff0;border-color:rgba(53,208,143,.28);background:linear-gradient(180deg,rgba(53,208,143,.14),rgba(53,208,143,.045));
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="Neutral"].active{
  color:#e6efff;border-color:rgba(111,168,255,.3);background:linear-gradient(180deg,rgba(111,168,255,.15),rgba(111,168,255,.045));
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="Sell"].active{
  color:#ffe6e4;border-color:rgba(240,111,104,.3);background:linear-gradient(180deg,rgba(240,111,104,.15),rgba(240,111,104,.045));
}
.research-v2.profile-field-v3 .matrix-filter-strip .fc{
  margin-left:5px;
  padding:2px 6px;
  border:1px solid rgba(148,163,184,.12);
  border-radius:999px;
  background:rgba(2,6,12,.28);
  color:inherit;
  font-size:.65rem;
}

/* Institutional table surface and category hierarchy. */
.research-v2.profile-field-v3 .matrix-table-wrap{
  position:relative;
  border-color:rgba(125,177,255,.18);
  border-radius:14px;
  background:rgba(6,11,17,.84);
  box-shadow:0 22px 58px rgba(0,0,0,.24);
}
.research-v2.profile-field-v3 .matrix-table-wrap::after{
  content:"";
  position:absolute;
  z-index:20;
  top:0;right:0;bottom:0;
  width:22px;
  pointer-events:none;
  background:linear-gradient(90deg,transparent,rgba(4,8,13,.7));
  opacity:.7;
}
.research-v2.profile-field-v3 .matrix-group-head th{
  height:31px;
  padding:8px 12px 7px;
  border-bottom:1px solid rgba(148,163,184,.1);
  border-left:1px solid rgba(148,163,184,.075);
  background:#080d13;
  color:#66788a;
  font-family:var(--mono);
  font-size:.61rem;
  font-weight:850;
  letter-spacing:.12em;
  text-align:center;
  text-transform:uppercase;
  white-space:nowrap;
}
.research-v2.profile-field-v3 .matrix-group-head th:first-child{border-left:0;text-align:left;padding-left:16px}
.research-v2.profile-field-v3 .matrix-column-head th{
  top:31px;
  height:46px;
  padding-top:11px;
  padding-bottom:11px;
  background:#0b1118;
  color:#93a4b4;
  font-size:.72rem;
  font-weight:800;
  text-transform:none;
}
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(n+2),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(4),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(7),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(8),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(12),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(13),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(14){
  border-left:1px solid rgba(148,163,184,.09);
}
.research-v2.profile-field-v3 .t-assets td{
  padding-top:13px;
  padding-bottom:13px;
  border-bottom-color:rgba(148,163,184,.085);
}
.research-v2.profile-field-v3 .t-assets tbody tr:hover td{background:rgba(67,215,232,.034)}

/* Sector identification: restrained institutional dot, no emoji. */
.research-v2.profile-field-v3 .v10-sector-tag{
  display:inline-flex;
  align-items:center;
  gap:8px;
  max-width:100%;
  padding:0;
  border:0;
  background:transparent;
  color:#9cabb9;
  font-size:.76rem;
  font-weight:690;
  white-space:nowrap;
}
.research-v2.profile-field-v3 .v10-sector-tag i{
  width:7px;
  height:7px;
  flex:0 0 7px;
  border-radius:50%;
  background:var(--sc);
  box-shadow:0 0 0 3px color-mix(in srgb,var(--sc) 8%,transparent);
  opacity:.78;
}
.research-v2.profile-field-v3 .v10-sector-tag span{overflow:hidden;text-overflow:ellipsis}

/* Keep core signals vivid; make secondary controls quieter until interaction. */
.research-v2.profile-field-v3 .dd-ico,
.research-v2.profile-field-v3 .bt-ico{
  color:#7f91a2;
  border-color:rgba(148,163,184,.15);
  background:rgba(255,255,255,.018);
  box-shadow:none;
}
.research-v2.profile-field-v3 .dd-ico:hover,
.research-v2.profile-field-v3 .bt-ico:hover{
  color:var(--rm-cyan);
  border-color:rgba(67,215,232,.34);
  background:rgba(67,215,232,.08);
  box-shadow:0 8px 20px rgba(0,0,0,.18);
}
.research-v2.profile-field-v3 .vol-badge{
  border-color:rgba(148,163,184,.13)!important;
  background:rgba(255,255,255,.018)!important;
  box-shadow:none!important;
  color:#93a4b4!important;
}
.research-v2.profile-field-v3 .vol-badge small{color:#738496!important}
.research-v2.profile-field-v3 .cagr-value{font-weight:820}

@media(max-width:1180px){
  .research-v2.profile-field-v3 .matrix-filter-strip .signal-filter{grid-template-columns:96px repeat(5,minmax(125px,1fr));overflow-x:auto;padding-bottom:3px}
}
@media(max-width:760px){
  .research-v2.profile-field-v3 .matrix-intro{align-items:flex-start;flex-direction:column}
  .research-v2.profile-field-v3 .matrix-sector-context{width:100%}
  .research-v2.profile-field-v3 .matrix-filter-strip{padding:8px}
  .research-v2.profile-field-v3 .matrix-filter-strip .signal-filter{grid-template-columns:repeat(5,minmax(132px,1fr));}
  .research-v2.profile-field-v3 .matrix-filter-strip .signal-filter>label{display:none}
  .research-v2.profile-field-v3 .matrix-group-head{display:none}
  .research-v2.profile-field-v3 .matrix-column-head th{top:0}
}


/* ===== V11 · MATRIX BREATHING ROOM + ANALYSIS/VOLUME COLOR ===== */
/* Give the matrix more horizontal breathing room. On narrower screens it scrolls instead of compressing content. */
.research-v2.profile-field-v3 .matrix-table-wrap{
  overflow:auto;
  scrollbar-gutter:stable;
}
.research-v2.profile-field-v3 .matrix-table-wrap::after{
  position:sticky;
  float:right;
}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets{
  width:100%;
  min-width:1510px;
  table-layout:fixed;
  font-size:.86rem;
}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(1),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(1){width:92px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(2),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(2){width:178px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(3),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(3){width:188px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(4),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(4){width:100px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(5),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(5),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(6),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(6){width:124px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(7),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(7){width:108px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(8),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(8){width:94px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(11),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(11){width:102px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(12),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(12){width:104px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(13),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(13){width:144px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(14),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(14){width:132px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td{
  padding-top:14px;
  padding-bottom:14px;
  padding-left:14px;
  padding-right:14px;
}
.research-v2.profile-field-v3 .matrix-column-head th{
  padding-left:14px;
  padding-right:14px;
  font-size:.76rem;
}
.research-v2.profile-field-v3 .matrix-group-head th{
  padding-left:14px;
  padding-right:14px;
  font-size:.63rem;
}
.research-v2.profile-field-v3 .v10-sector-tag{
  gap:9px;
  font-size:.79rem;
}
.research-v2.profile-field-v3 .v10-sector-tag i{
  width:8px;
  height:8px;
  flex-basis:8px;
}

/* Restore meaningful volume color while keeping the badge controlled and premium. */
.research-v2.profile-field-v3 .vol-badge{
  min-width:92px;
  justify-content:center;
  padding:5px 9px!important;
  border-radius:7px!important;
  font-size:.73rem!important;
  font-weight:800!important;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.025)!important;
}
.research-v2.profile-field-v3 .vol-badge.vol-high{
  color:#55e6b1!important;
  border-color:rgba(53,208,143,.30)!important;
  background:linear-gradient(180deg,rgba(53,208,143,.12),rgba(53,208,143,.045))!important;
}
.research-v2.profile-field-v3 .vol-badge.vol-high small{color:#83d8bb!important}
.research-v2.profile-field-v3 .vol-badge.vol-low{
  color:#ff8b94!important;
  border-color:rgba(240,111,104,.28)!important;
  background:linear-gradient(180deg,rgba(240,111,104,.105),rgba(240,111,104,.038))!important;
}
.research-v2.profile-field-v3 .vol-badge.vol-low small{color:#d69a9e!important}
.research-v2.profile-field-v3 .vol-badge.vol-na{
  color:#8394a5!important;
  border-color:rgba(148,163,184,.13)!important;
  background:rgba(255,255,255,.018)!important;
}

/* Analysis actions: distinct identities, always visible, stronger on hover. */
.research-v2.profile-field-v3 .dd-ico,
.research-v2.profile-field-v3 .bt-ico{
  width:31px;
  height:31px;
  border-radius:8px;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.035),0 6px 16px rgba(0,0,0,.14);
  transition:transform .18s ease,color .18s ease,border-color .18s ease,background .18s ease,box-shadow .18s ease;
}
.research-v2.profile-field-v3 .dd-ico{
  color:#54d9ec;
  border-color:rgba(67,215,232,.28);
  background:linear-gradient(180deg,rgba(67,215,232,.105),rgba(67,215,232,.035));
}
.research-v2.profile-field-v3 .bt-ico{
  color:#b9a1ff;
  border-color:rgba(167,139,250,.29);
  background:linear-gradient(180deg,rgba(167,139,250,.11),rgba(167,139,250,.035));
}
.research-v2.profile-field-v3 .dd-ico:hover{
  color:#e8fcff;
  border-color:rgba(67,215,232,.58);
  background:rgba(67,215,232,.18);
  box-shadow:0 9px 24px rgba(20,155,178,.20),inset 0 1px 0 rgba(255,255,255,.09);
  transform:translateY(-1px);
}
.research-v2.profile-field-v3 .bt-ico:hover{
  color:#f4efff;
  border-color:rgba(167,139,250,.60);
  background:rgba(167,139,250,.18);
  box-shadow:0 9px 24px rgba(111,78,196,.21),inset 0 1px 0 rgba(255,255,255,.09);
  transform:translateY(-1px);
}
.research-v2.profile-field-v3 .dd-ico svg,
.research-v2.profile-field-v3 .bt-ico svg{
  width:16px;
  height:16px;
}

/* Alvo de toque: 31px e confortavel com mouse e fica abaixo dos 44px de
   referencia para toque. Só o alvo cresce; o icone quase nao muda, preservando a
   densidade da tabela. Precisa da mesma especificidade composta das regras acima
   (.research-v2.profile-field-v3) — uma versao em .research-v2 perde a cascata.

   A condicao é `pointer:coarse`, nao largura: um celular em horizontal tem 844px
   e uma media query por largura deixaria de valer justamente ali, embora o dedo
   nao mude de tamanho ao girar. `max-width` fica no OR como degradacao para
   navegador que nao entenda `pointer`. */
@media (pointer:coarse), (max-width:760px){
  .research-v2.profile-field-v3 .dd-ico,
  .research-v2.profile-field-v3 .bt-ico{
    width:44px;
    height:44px;
    border-radius:9px;
  }
  .research-v2.profile-field-v3 .dd-ico svg,
  .research-v2.profile-field-v3 .bt-ico svg{
    width:19px;
    height:19px;
  }
}

@media(max-width:1180px){
  .research-v2.profile-field-v3 .matrix-table-wrap .t-assets{min-width:1510px}
}



/* ===== V12 · MATRIX COLUMN BALANCE + COLORED GROUP HIERARCHY ===== */
/* The explicit colgroup keeps the single Risk KPI compact and gives identification enough room. */
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets{
  width:100%;
  min-width:1510px;
  table-layout:fixed;
}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td{
  width:auto!important;
}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(1){width:95px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(2){width:230px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(3){width:210px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(4){width:105px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(5){width:132px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(6){width:132px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(7){width:112px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(8){width:100px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(11){width:108px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(12){width:110px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(13){width:150px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(14){width:126px}

/* Center every column label while preserving sensible body-cell alignment. */
.research-v2.profile-field-v3 .matrix-column-head th,
.research-v2.profile-field-v3 .matrix-column-head th.th-r,
.research-v2.profile-field-v3 .matrix-column-head th.th-c{
  text-align:center!important;
  vertical-align:middle;
}
.research-v2.profile-field-v3 .matrix-group-head th,
.research-v2.profile-field-v3 .matrix-group-head th:first-child{
  position:relative;
  padding-left:12px;
  padding-right:12px;
  text-align:center!important;
}

/* Category accents inspired by the Fundamental table hierarchy. */
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(1){
  --matrix-group-rgb:67,215,232;
  color:#63deec;
  background:linear-gradient(180deg,rgba(var(--matrix-group-rgb),.09),rgba(8,13,19,.98) 78%);
  box-shadow:inset 0 2px 0 rgba(var(--matrix-group-rgb),.72);
}
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(2){
  --matrix-group-rgb:111,168,255;
  color:#82b5ff;
  background:linear-gradient(180deg,rgba(var(--matrix-group-rgb),.09),rgba(8,13,19,.98) 78%);
  box-shadow:inset 0 2px 0 rgba(var(--matrix-group-rgb),.72);
}
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(3){
  --matrix-group-rgb:240,111,104;
  color:#f58a84;
  background:linear-gradient(180deg,rgba(var(--matrix-group-rgb),.09),rgba(8,13,19,.98) 78%);
  box-shadow:inset 0 2px 0 rgba(var(--matrix-group-rgb),.72);
}
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(-n+3)::after{
  content:"";
  position:absolute;
  right:14px;
  bottom:6px;
  left:14px;
  height:1px;
  background:linear-gradient(90deg,transparent,rgba(var(--matrix-group-rgb),.28),transparent);
}

/* Keep identification readable rather than truncating it prematurely. */
.research-v2.profile-field-v3 .matrix-table-wrap .col-name .cn-txt,
.research-v2.profile-field-v3 .matrix-table-wrap .v10-sector-tag span{
  max-width:100%;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-name,
.research-v2.profile-field-v3 .matrix-table-wrap .col-sector{
  padding-left:16px;
  padding-right:16px;
}

@media(max-width:1180px){
  .research-v2.profile-field-v3 .matrix-table-wrap .t-assets{min-width:1510px}
}


/* ===== V13 · MATRIX FINAL REFINEMENT ===== */
/* Rebalance identification without increasing the overall matrix footprint. */
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(1){width:118px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(2){width:250px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(3){width:167px}

/* Keep labels optically centered; sorting arrows no longer push the text sideways. */
.research-v2.profile-field-v3 .matrix-column-head th{
  position:relative;
  text-align:center!important;
}
.research-v2.profile-field-v3 .matrix-column-head th.th-sort::after{
  position:absolute;
  top:50%;
  right:10px;
  margin:0;
  transform:translateY(-50%);
}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(4),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(7),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(8),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(11),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(12),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(13),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(14){
  text-align:center!important;
}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(4) .fs-num,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(7) .dd-pill,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(12) .cagr-value,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(13) .signal-badge,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(14) .vol-badge{
  margin-inline:auto;
}

/* Complete the category palette using the same institutional language as Fundamentos. */
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(4){--matrix-group-rgb:167,139,250;color:#b8a2ff}
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(5){--matrix-group-rgb:53,208,143;color:#59dfa6}
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(6){--matrix-group-rgb:111,168,255;color:#86b7ff}
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(7){--matrix-group-rgb:241,188,75;color:#f4c968}
.research-v2.profile-field-v3 .matrix-group-head th:nth-child(n+4){
  background:linear-gradient(180deg,rgba(var(--matrix-group-rgb),.09),rgba(8,13,19,.98) 78%);
  box-shadow:inset 0 2px 0 rgba(var(--matrix-group-rgb),.72);
}
.research-v2.profile-field-v3 .matrix-group-head th::after{
  content:"";
  position:absolute;
  right:14px;
  bottom:6px;
  left:14px;
  height:1px;
  background:linear-gradient(90deg,transparent,rgba(var(--matrix-group-rgb),.28),transparent);
}

/* Premium zone selector: stronger label and radar-like selected state. */
.research-v2.profile-field-v3 .matrix-filter-strip .signal-filter>label{
  position:relative;
  display:flex;
  min-height:39px;
  align-items:center;
  gap:9px;
  padding:0 12px;
  border-right:1px solid rgba(67,215,232,.14);
  color:#d9f8fc;
  font-size:.82rem;
  font-weight:880;
  letter-spacing:.105em;
  text-shadow:0 0 16px rgba(67,215,232,.18);
}
.research-v2.profile-field-v3 .matrix-filter-strip .signal-filter>label::before{
  content:"";
  width:8px;
  height:8px;
  flex:0 0 8px;
  border:1px solid rgba(67,215,232,.76);
  border-radius:50%;
  background:rgba(67,215,232,.18);
  box-shadow:0 0 0 4px rgba(67,215,232,.055),0 0 14px rgba(67,215,232,.38);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn{
  --zone-rgb:67,215,232;
  position:relative;
  overflow:hidden;
  border:1px solid transparent;
  transition:color .18s ease,border-color .18s ease,background .18s ease,box-shadow .18s ease,transform .18s ease,opacity .18s ease,filter .18s ease;
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="UltraBuy"]{--zone-rgb:53,208,143}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="Buy"]{--zone-rgb:78,215,164}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="Neutral"]{--zone-rgb:111,168,255}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="Sell"]{--zone-rgb:240,111,104}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn:hover{
  border-color:rgba(var(--zone-rgb),.24);
  background:rgba(var(--zone-rgb),.055);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn.active{
  color:#f8fdff!important;
  border-color:rgba(var(--zone-rgb),.5)!important;
  background:
    radial-gradient(circle at 12% 50%,rgba(var(--zone-rgb),.18),transparent 34%),
    linear-gradient(180deg,rgba(var(--zone-rgb),.16),rgba(var(--zone-rgb),.045))!important;
  box-shadow:0 10px 26px rgba(var(--zone-rgb),.11),inset 0 1px 0 rgba(255,255,255,.07),0 0 0 1px rgba(var(--zone-rgb),.08)!important;
  transform:translateY(-1px);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn.active::before{
  content:"";
  position:absolute;
  top:50%;
  left:10px;
  width:6px;
  height:6px;
  border-radius:50%;
  background:rgb(var(--zone-rgb));
  box-shadow:0 0 12px rgba(var(--zone-rgb),.9),0 0 0 4px rgba(var(--zone-rgb),.1);
  transform:translateY(-50%);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn.active::after{
  content:"";
  position:absolute;
  inset:0;
  background:linear-gradient(105deg,transparent 15%,rgba(var(--zone-rgb),.09) 50%,transparent 85%);
  transform:translateX(-115%);
  animation:matrixFilterScan 2.8s ease-in-out infinite;
  pointer-events:none;
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn.active{padding-left:22px}
.research-v2.profile-field-v3 .matrix-filter-strip .signal-filter.has-selection .fbtn.is-muted{
  opacity:.48;
  filter:saturate(.55);
}
.research-v2.profile-field-v3 .matrix-filter-strip .signal-filter.has-selection .fbtn.is-muted:hover{
  opacity:.82;
  filter:saturate(.9);
}
@keyframes matrixFilterScan{
  0%,55%{transform:translateX(-115%);opacity:0}
  70%{opacity:1}
  100%{transform:translateX(115%);opacity:0}
}

/* Replace the redundant result card with a compact animated radar instrument. */
.research-v2.profile-field-v3 .matrix-radar-visual{
  position:relative;
  width:174px;
  height:112px;
  flex:0 0 174px;
  overflow:hidden;
  border:1px solid color-mix(in srgb,var(--context-color) 25%,rgba(148,163,184,.12));
  border-radius:14px;
  background:
    radial-gradient(circle at 50% 52%,color-mix(in srgb,var(--context-color) 12%,transparent),transparent 55%),
    linear-gradient(145deg,color-mix(in srgb,var(--context-color) 4%,rgba(4,9,15,.92)),rgba(4,9,15,.82));
  box-shadow:inset 0 1px 0 rgba(255,255,255,.035),0 16px 38px rgba(0,0,0,.22);
  isolation:isolate;
}
.research-v2.profile-field-v3 .matrix-radar-visual::before{
  content:"RADAR";
  position:absolute;
  top:10px;
  left:12px;
  z-index:5;
  color:color-mix(in srgb,var(--context-color) 72%,white);
  font-family:var(--mono);
  font-size:.56rem;
  font-weight:900;
  letter-spacing:.18em;
  opacity:.82;
}
.research-v2.profile-field-v3 .matrix-radar-stage{
  position:absolute;
  right:17px;
  bottom:-27px;
  width:136px;
  height:136px;
  border-radius:50%;
  filter:drop-shadow(0 0 16px color-mix(in srgb,var(--context-color) 12%,transparent));
}
.research-v2.profile-field-v3 .matrix-radar-grid,
.research-v2.profile-field-v3 .matrix-radar-ring,
.research-v2.profile-field-v3 .matrix-radar-cross,
.research-v2.profile-field-v3 .matrix-radar-sweep,
.research-v2.profile-field-v3 .matrix-radar-point,
.research-v2.profile-field-v3 .matrix-radar-core{position:absolute;display:block}
.research-v2.profile-field-v3 .matrix-radar-grid{
  inset:0;
  border:1px solid color-mix(in srgb,var(--context-color) 24%,transparent);
  border-radius:50%;
  background:repeating-radial-gradient(circle,transparent 0 21px,color-mix(in srgb,var(--context-color) 11%,transparent) 22px 23px);
  opacity:.8;
}
.research-v2.profile-field-v3 .matrix-radar-ring{border:1px solid color-mix(in srgb,var(--context-color) 18%,transparent);border-radius:50%}
.research-v2.profile-field-v3 .matrix-radar-ring-one{inset:22px}
.research-v2.profile-field-v3 .matrix-radar-ring-two{inset:44px}
.research-v2.profile-field-v3 .matrix-radar-cross{background:color-mix(in srgb,var(--context-color) 13%,transparent)}
.research-v2.profile-field-v3 .matrix-radar-cross-h{top:50%;right:0;left:0;height:1px}
.research-v2.profile-field-v3 .matrix-radar-cross-v{top:0;bottom:0;left:50%;width:1px}
.research-v2.profile-field-v3 .matrix-radar-sweep{
  inset:0;
  border-radius:50%;
  background:conic-gradient(from 0deg,transparent 0 296deg,color-mix(in srgb,var(--context-color) 5%,transparent) 310deg,color-mix(in srgb,var(--context-color) 30%,transparent) 352deg,transparent 360deg);
  animation:matrixRadarSpin 5.8s linear infinite;
  transform-origin:center;
}
.research-v2.profile-field-v3 .matrix-radar-sweep::after{
  content:"";
  position:absolute;
  top:50%;
  left:50%;
  width:48%;
  height:1px;
  background:linear-gradient(90deg,color-mix(in srgb,var(--context-color) 86%,white),transparent);
  box-shadow:0 0 9px color-mix(in srgb,var(--context-color) 58%,transparent);
  transform-origin:left center;
}
.research-v2.profile-field-v3 .matrix-radar-point{
  width:5px;
  height:5px;
  border-radius:50%;
  background:color-mix(in srgb,var(--context-color) 78%,white);
  box-shadow:0 0 9px color-mix(in srgb,var(--context-color) 86%,transparent),0 0 0 3px color-mix(in srgb,var(--context-color) 9%,transparent);
  animation:matrixRadarBlink 2.4s ease-in-out infinite;
}
.research-v2.profile-field-v3 .matrix-radar-point-one{top:33px;left:88px}
.research-v2.profile-field-v3 .matrix-radar-point-two{top:73px;left:33px;animation-delay:.7s}
.research-v2.profile-field-v3 .matrix-radar-point-three{top:92px;left:92px;animation-delay:1.35s}
.research-v2.profile-field-v3 .matrix-radar-core{
  top:50%;
  left:50%;
  width:8px;
  height:8px;
  border:1px solid color-mix(in srgb,var(--context-color) 64%,white);
  border-radius:50%;
  background:color-mix(in srgb,var(--context-color) 22%,rgba(3,8,13,.92));
  box-shadow:0 0 16px color-mix(in srgb,var(--context-color) 45%,transparent);
  transform:translate(-50%,-50%);
}
.research-v2.profile-field-v3 .matrix-radar-visual #matrixClearSector{
  position:absolute;
  top:8px;
  right:8px;
  z-index:8;
  width:24px;
  height:24px;
  padding:0;
  border:1px solid color-mix(in srgb,var(--context-color) 27%,rgba(148,163,184,.12));
  border-radius:7px;
  background:rgba(3,8,13,.58);
  color:color-mix(in srgb,var(--context-color) 68%,white);
  font-size:1rem;
  line-height:1;
  cursor:pointer;
}
.research-v2.profile-field-v3 .matrix-radar-visual #matrixClearSector:hover{
  border-color:color-mix(in srgb,var(--context-color) 58%,transparent);
  background:color-mix(in srgb,var(--context-color) 10%,rgba(3,8,13,.86));
  color:#fff;
}
.research-v2.profile-field-v3 .matrix-visually-hidden{
  position:absolute!important;
  width:1px!important;
  height:1px!important;
  padding:0!important;
  margin:-1px!important;
  overflow:hidden!important;
  clip:rect(0,0,0,0)!important;
  white-space:nowrap!important;
  border:0!important;
}
@keyframes matrixRadarSpin{to{transform:rotate(360deg)}}
@keyframes matrixRadarBlink{0%,100%{opacity:.42;transform:scale(.82)}50%{opacity:1;transform:scale(1.16)}}

@media(prefers-reduced-motion:reduce){
  .research-v2.profile-field-v3 .matrix-radar-sweep,
  .research-v2.profile-field-v3 .matrix-radar-point,
  .research-v2.profile-field-v3 .matrix-filter-strip .fbtn.active::after{animation:none!important}
}
@media(max-width:820px){
  .research-v2.profile-field-v3 .matrix-radar-visual{width:100%;height:96px;flex-basis:96px}
  .research-v2.profile-field-v3 .matrix-radar-stage{right:28px;bottom:-36px}
}



/* ===== V14 · MATRIX VISUAL CORRECTIONS ===== */
/* 1. Radar becomes a subtle ambient background effect. */
.research-v2.profile-field-v3 .matrix-intro{
  position:relative;
  overflow:hidden;
  isolation:isolate;
}
.research-v2.profile-field-v3 .matrix-intro::after{
  content:"";
  position:absolute;
  z-index:0;
  inset:0;
  pointer-events:none;
  background:linear-gradient(90deg,transparent 54%,rgba(67,215,232,.018) 78%,rgba(67,215,232,.04));
}
.research-v2.profile-field-v3 .matrix-intro-copy{
  position:relative;
  z-index:2;
  max-width:min(980px,78%);
}
.research-v2.profile-field-v3 .matrix-radar-visual{
  position:absolute;
  z-index:1;
  top:0;
  right:0;
  bottom:0;
  width:min(420px,32vw);
  height:auto;
  flex:none;
  overflow:hidden;
  border:0;
  border-radius:0;
  background:transparent;
  box-shadow:none;
  opacity:.20;
  pointer-events:none;
  -webkit-mask-image:linear-gradient(90deg,transparent 0%,rgba(0,0,0,.42) 24%,#000 62%);
  mask-image:linear-gradient(90deg,transparent 0%,rgba(0,0,0,.42) 24%,#000 62%);
}
.research-v2.profile-field-v3 .matrix-radar-visual::before{display:none}
.research-v2.profile-field-v3 .matrix-radar-stage{
  right:26px;
  bottom:-88px;
  width:245px;
  height:245px;
  filter:drop-shadow(0 0 20px color-mix(in srgb,var(--context-color) 8%,transparent));
}
.research-v2.profile-field-v3 .matrix-radar-grid{opacity:.46}
.research-v2.profile-field-v3 .matrix-radar-ring,
.research-v2.profile-field-v3 .matrix-radar-cross{opacity:.58}
.research-v2.profile-field-v3 .matrix-radar-sweep{opacity:.52;animation-duration:9s}
.research-v2.profile-field-v3 .matrix-radar-point{opacity:.55}
.research-v2.profile-field-v3 .matrix-radar-core{opacity:.68}
.research-v2.profile-field-v3 .matrix-radar-visual #matrixClearSector{
  pointer-events:auto;
  top:12px;
  right:14px;
  opacity:1;
}

/* 2. Remove sticky-header overlap that hid the first asset row. */
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-group-head th,
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-column-head th{
  position:static!important;
  top:auto!important;
}
.research-v2.profile-field-v3 .matrix-group-head th{height:32px}
.research-v2.profile-field-v3 .matrix-column-head th{
  height:48px;
  padding-top:12px;
  padding-bottom:12px;
  vertical-align:middle;
}
.research-v2.profile-field-v3 .matrix-column-head th.th-sort::after{
  top:50%;
  transform:translateY(-50%);
}

/* 3. Rebalance Identification: wider ticker, tighter and centered name. */
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(1){width:138px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(2){width:210px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(3){width:165px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(5){width:143px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(6){width:143px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(1),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(2),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(3){
  overflow:hidden;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-name{
  padding-left:10px;
  padding-right:10px;
  text-align:center!important;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-name .name-cell{
  display:flex;
  width:100%;
  align-items:center;
  justify-content:center;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-name .cn-txt{
  display:block;
  width:100%;
  overflow:hidden;
  text-align:center;
  text-overflow:ellipsis;
  white-space:nowrap;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-tk{
  padding-left:14px;
  padding-right:14px;
  text-align:center!important;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-tk .tk-badge{margin-inline:auto}

/* 4. Precisely center weekly/monthly indicators under their labels. */
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(5),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets th:nth-child(6),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(5),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(6){
  padding-left:10px;
  padding-right:10px;
  text-align:center!important;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-rsi .rsi-meter{
  display:flex!important;
  width:92px;
  min-width:92px;
  margin:0 auto!important;
  align-items:center;
  justify-content:center;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-rsi .rsi-pill{
  align-self:center;
  text-align:center;
}
.research-v2.profile-field-v3 .matrix-table-wrap .col-rsi .rsi-track{
  width:64px;
  margin-inline:auto;
}

@media(max-width:900px){
  .research-v2.profile-field-v3 .matrix-intro-copy{max-width:100%}
  .research-v2.profile-field-v3 .matrix-radar-visual{width:46%;opacity:.13}
  .research-v2.profile-field-v3 .matrix-radar-stage{right:-18px;bottom:-104px}
}



/* ===== V15 · AMBIENT RADAR REFINEMENT ===== */
/* Matrix radar: slightly more visible, still behaving as a background effect. */
.research-v2.profile-field-v3 .matrix-radar-visual{
  opacity:.27;
}
.research-v2.profile-field-v3 .matrix-radar-grid{opacity:.56}
.research-v2.profile-field-v3 .matrix-radar-ring,
.research-v2.profile-field-v3 .matrix-radar-cross{opacity:.68}
.research-v2.profile-field-v3 .matrix-radar-sweep{opacity:.62}
.research-v2.profile-field-v3 .matrix-radar-point{opacity:.66}
.research-v2.profile-field-v3 .matrix-radar-core{opacity:.78}

/* Sector radar: replaces the numeric coverage card with the same subtle visual language. */
.research-v2.profile-field-v3 .sector-radar-head{
  position:relative;
  overflow:hidden;
  isolation:isolate;
  min-height:142px;
}
.research-v2.profile-field-v3 .sector-radar-copy{
  position:relative;
  z-index:2;
  max-width:min(900px,76%);
}
.research-v2.profile-field-v3 .sector-radar-ambient{
  position:absolute;
  z-index:1;
  top:0;
  right:0;
  bottom:0;
  width:min(390px,31vw);
  overflow:hidden;
  opacity:.25;
  pointer-events:none;
  -webkit-mask-image:linear-gradient(90deg,transparent 0%,rgba(0,0,0,.4) 24%,#000 66%);
  mask-image:linear-gradient(90deg,transparent 0%,rgba(0,0,0,.4) 24%,#000 66%);
}
.research-v2.profile-field-v3 .sector-radar-ambient::before{
  content:"";
  position:absolute;
  inset:0;
  background:linear-gradient(90deg,transparent 5%,rgba(67,215,232,.025) 58%,rgba(67,215,232,.055));
}
.research-v2.profile-field-v3 .sector-radar-ambient-stage{
  position:absolute;
  right:28px;
  bottom:-92px;
  width:250px;
  height:250px;
  border-radius:50%;
  filter:drop-shadow(0 0 22px color-mix(in srgb,var(--context-color) 10%,transparent));
}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-grid{opacity:.58}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-ring,
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-cross{opacity:.68}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-sweep{opacity:.58;animation-duration:10.5s}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-point{opacity:.62}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-core{opacity:.76}

@media(max-width:980px){
  .research-v2.profile-field-v3 .sector-radar-copy{max-width:82%}
  .research-v2.profile-field-v3 .sector-radar-ambient{width:42%;opacity:.20}
  .research-v2.profile-field-v3 .sector-radar-ambient-stage{right:-8px;bottom:-104px}
}
@media(max-width:720px){
  .research-v2.profile-field-v3 .sector-radar-head{min-height:128px}
  .research-v2.profile-field-v3 .sector-radar-copy{max-width:100%;padding-right:52px}
  .research-v2.profile-field-v3 .sector-radar-ambient{width:48%;opacity:.14}
  .research-v2.profile-field-v3 .sector-radar-ambient-stage{right:-56px;bottom:-120px}
  .research-v2.profile-field-v3 .matrix-radar-visual{opacity:.20}
}


/* ===== V16 · RADARES +2 NÍVEIS DE VISIBILIDADE ===== */
/* Mantém o efeito ambiente, apenas com presença visual um pouco maior. */
.research-v2.profile-field-v3 .matrix-radar-visual{opacity:.35}
.research-v2.profile-field-v3 .matrix-radar-grid{opacity:.66}
.research-v2.profile-field-v3 .matrix-radar-ring,
.research-v2.profile-field-v3 .matrix-radar-cross{opacity:.78}
.research-v2.profile-field-v3 .matrix-radar-sweep{opacity:.72}
.research-v2.profile-field-v3 .matrix-radar-point{opacity:.76}
.research-v2.profile-field-v3 .matrix-radar-core{opacity:.88}
.research-v2.profile-field-v3 .matrix-radar-stage{filter:drop-shadow(0 0 24px color-mix(in srgb,var(--context-color) 13%,transparent))}

.research-v2.profile-field-v3 .sector-radar-ambient{opacity:.33}
.research-v2.profile-field-v3 .sector-radar-ambient::before{
  background:linear-gradient(90deg,transparent 5%,rgba(67,215,232,.038) 58%,rgba(67,215,232,.078));
}
.research-v2.profile-field-v3 .sector-radar-ambient-stage{
  filter:drop-shadow(0 0 26px color-mix(in srgb,var(--context-color) 14%,transparent));
}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-grid{opacity:.68}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-ring,
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-cross{opacity:.78}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-sweep{opacity:.70}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-point{opacity:.74}
.research-v2.profile-field-v3 .sector-radar-ambient .matrix-radar-core{opacity:.86}

@media(max-width:980px){
  .research-v2.profile-field-v3 .sector-radar-ambient{opacity:.27}
}
@media(max-width:720px){
  .research-v2.profile-field-v3 .sector-radar-ambient{opacity:.20}
  .research-v2.profile-field-v3 .matrix-radar-visual{opacity:.27}
}



/* ===== V17 · CORES NOS NOMES DOS FILTROS DE ZONA ===== */
.research-v2.profile-field-v3 .matrix-filter-strip .zone-filter-name{
  color:rgb(var(--zone-rgb));
  font-weight:820;
  text-shadow:0 0 14px rgba(var(--zone-rgb),.16);
  transition:color .18s ease,text-shadow .18s ease,opacity .18s ease;
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn[data-filter="all"] .zone-filter-name{
  color:var(--rm-cyan);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn:hover .zone-filter-name{
  color:color-mix(in srgb,rgb(var(--zone-rgb)) 82%,white);
  text-shadow:0 0 18px rgba(var(--zone-rgb),.28);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn.active .zone-filter-name{
  color:#f8fdff;
  text-shadow:0 0 18px rgba(var(--zone-rgb),.48);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn .fc{
  color:rgba(173,190,204,.84);
}
.research-v2.profile-field-v3 .matrix-filter-strip .fbtn.active .fc{
  color:#f8fdff;
}



/* ===== V18 · COLUNA QUEDA: REBALANCEAMENTO DE 12 PARA 13 COLUNAS ===== */
/* A matriz ganhou "Queda" ao lado de "DD 5A" dentro do grupo Risco. Nome cedeu
   largura (250px -> 175px) para pagar a coluna nova sem apertar as demais. */
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(1){width:138px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(2){width:175px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(3){width:160px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(4){width:100px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(5){width:140px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(6){width:140px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(7){width:100px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(8){width:112px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(11){width:96px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(12){width:104px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(13){width:104px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(14){width:146px}
.research-v2.profile-field-v3 .matrix-table-wrap .matrix-colgroup col:nth-child(15){width:122px}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets{min-width:1630px}

/* Reseta as divisorias das camadas anteriores (indexadas em 12 colunas) e
   redesenha apenas nos inicios de grupo do novo layout: Posicionamento(4),
   Risco(7), Analises(9), Retorno(11), Zona(12), Liquidez(13). */
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(n){border-left:0}
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(4),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(7),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(11),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(13),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(14),
.research-v2.profile-field-v3 .matrix-column-head th:nth-child(15){border-left:1px solid rgba(148,163,184,.09)}

.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(4),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(7),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(8),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(11),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(12),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(13),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(14),
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(15){text-align:center!important}
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(8) .dd-pill,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(8) .dd-na,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(13) .cagr-value,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(14) .signal-badge,
.research-v2.profile-field-v3 .matrix-table-wrap .t-assets td:nth-child(15) .vol-badge{margin-inline:auto}

@media(max-width:1180px){
  .research-v2.profile-field-v3 .matrix-table-wrap .t-assets{min-width:1630px}
}


/* ===== V18a · PILULAS DA COLUNA QUEDA ===== */
/* A paleta espelha a legenda do grafico de drawdown (drawdown.js::ddContext), nao
   a escala do DD 5A: atencao=azul(--rm-blue), rara=amarelo(--rm-yellow),
   severa=vermelho(--rm-red). Coluna e modal contam a mesma historia com as mesmas
   cores. "Normal" fica neutro de proposito: e a maioria das linhas e nao deve
   competir com os tres estados que pedem leitura. Fonte sans, nao mono: aqui o
   conteudo e palavra, nao numero. */
.research-v2.profile-field-v3 .col-queda .qd-pill{
  min-width:80px;
  padding:4px 11px;
  font-family:var(--font);
  font-size:.725rem;
  font-weight:800;
  letter-spacing:.005em;
}
.research-v2.profile-field-v3 .qd-atencao{
  color:#93bfff;
  background:linear-gradient(180deg,rgba(111,168,255,.15),rgba(111,168,255,.055));
  border:1px solid rgba(111,168,255,.34);
}
.research-v2.profile-field-v3 .qd-rara{
  color:#f5c96f;
  background:linear-gradient(180deg,rgba(241,188,75,.15),rgba(241,188,75,.055));
  border:1px solid rgba(241,188,75,.34);
}
.research-v2.profile-field-v3 .qd-severa{
  color:#fa9089;
  background:linear-gradient(180deg,rgba(240,111,104,.16),rgba(240,111,104,.06));
  border:1px solid rgba(240,111,104,.37);
}
.research-v2.profile-field-v3 .qd-normal{
  color:#8999a8;
  background:rgba(148,163,184,.06);
  border:1px solid rgba(148,163,184,.17);
}


/* ===== V18b · FILTROS DENTRO DO CARTAO DA MATRIZ ===== */
/* Zona, CAGR e Queda dividem uma bandeja no rodape do proprio cartao "Matriz
   quantitativa por ativo". Antes eram faixas soltas abaixo dele, o que lia como
   um segundo cartao flutuando. O cartao deixa de ser uma linha flex (copy|radar)
   e passa a empilhar cabecalho + bandeja; o radar segue absoluto, como fundo. */
.research-v2.profile-field-v3 .matrix-intro{
  display:block;
  margin-bottom:16px;
  padding:22px 24px 18px;
}
.research-v2.profile-field-v3 .matrix-intro-copy{
  max-width:min(920px,70%);
}
/* Limita o radar a faixa do cabecalho: sem isso ele se estica sobre os botoes. */
.research-v2.profile-field-v3 .matrix-intro .matrix-radar-visual{
  bottom:auto;
  height:158px;
}

.research-v2.profile-field-v3 .mx-filters{
  position:relative;
  z-index:2;
  margin-top:19px;
  border-top:1px solid rgba(148,163,184,.13);
}

/* Cabecalho reusa o idioma de "eyebrow" do produto: mono, caixa alta, ciano. */
.research-v2.profile-field-v3 .mx-filters-head{
  display:flex;
  align-items:center;
  gap:9px;
  padding:13px 0 10px;
}
.research-v2.profile-field-v3 .mx-filters-title{
  color:var(--rm-cyan);
  font-family:var(--mono);
  font-size:.7rem;
  font-weight:850;
  letter-spacing:.16em;
  text-transform:uppercase;
}
.research-v2.profile-field-v3 .mx-filters-sep{
  color:rgba(148,163,184,.3);
  font-family:var(--mono);
  font-size:.7rem;
}
.research-v2.profile-field-v3 .mx-filters-count{
  color:#66788a;
  font-family:var(--mono);
  font-size:.685rem;
  font-weight:750;
  letter-spacing:.01em;
}
.research-v2.profile-field-v3 .mx-filters-reset{
  display:inline-flex;
  align-items:center;
  gap:6px;
  margin-left:auto;
  padding:5px 11px;
  border:1px solid rgba(148,163,184,.16);
  border-radius:999px;
  background:rgba(255,255,255,.022);
  color:#8fa1b1;
  font-family:var(--font);
  font-size:.69rem;
  font-weight:790;
  cursor:pointer;
  transition:color .18s ease,border-color .18s ease,background .18s ease;
}
.research-v2.profile-field-v3 .mx-filters-reset:hover{
  color:#eaf6fb;
  border-color:rgba(67,215,232,.36);
  background:rgba(67,215,232,.08);
}
.research-v2.profile-field-v3 .mx-reset-x{
  font-size:.95rem;
  line-height:1;
  opacity:.8;
}

/* Bandeja embutida, mais escura que o cartao: agrupa os controles sem criar
   outra superficie elevada. */
.research-v2.profile-field-v3 .mx-filters-tray{
  padding:3px 15px;
  border:1px solid rgba(148,163,184,.1);
  border-radius:12px;
  background:linear-gradient(180deg,rgba(2,7,12,.52),rgba(2,7,12,.26));
  box-shadow:inset 0 1px 0 rgba(255,255,255,.022);
}

/* Rotulo de largura fixa: alinha os botoes das tres dimensoes em colunas. */
.research-v2.profile-field-v3 .mx-frow{
  display:grid;
  grid-template-columns:86px minmax(0,1fr);
  align-items:center;
  gap:16px;
  padding:8px 0;
}
.research-v2.profile-field-v3 .mx-frow + .mx-frow{
  border-top:1px solid rgba(148,163,184,.06);
}

/* A etiqueta usa o mesmo inset-top colorido dos cabecalhos de grupo da tabela, e
   no mesmo tom do grupo que ela filtra: Zona=azul (grupo Zona), CAGR=verde
   (grupo Retorno), Queda=vermelho (grupo Risco). O olho liga o controle a coluna
   sem precisar de legenda. */
.research-v2.profile-field-v3 .mx-flabel{
  display:flex;
  align-items:center;
  justify-content:center;
  min-height:26px;
  padding:5px 8px;
  border-radius:7px;
  background:linear-gradient(180deg,rgba(var(--mx-accent),.13),rgba(var(--mx-accent),.035));
  box-shadow:inset 0 2px 0 rgba(var(--mx-accent),.8);
  color:rgb(var(--mx-accent));
  font-family:var(--mono);
  font-size:.63rem;
  font-weight:850;
  letter-spacing:.13em;
  text-transform:uppercase;
  white-space:nowrap;
  cursor:default;
}
.research-v2.profile-field-v3 .mx-fopts{
  display:flex;
  flex-wrap:wrap;
  gap:5px;
}

/* --mx-accent = cor do grupo (etiqueta); --mx-rgb = cor do botao. */
.research-v2.profile-field-v3 .mx-frow-zona{--mx-accent:111,168,255;--mx-rgb:67,215,232}
.research-v2.profile-field-v3 .mx-frow-cagr{--mx-accent:53,208,143;--mx-rgb:53,208,143}
.research-v2.profile-field-v3 .mx-frow-queda{--mx-accent:240,111,104;--mx-rgb:67,215,232}

/* Cada botao carrega a cor do que ele seleciona na tabela: o chip de Zona usa a
   cor do selo de sinal, o de Queda usa a cor da pilula da coluna Queda. */
.research-v2.profile-field-v3 .mx-frow-zona .fbtn[data-filter="UltraBuy"]{--mx-rgb:53,208,143}
.research-v2.profile-field-v3 .mx-frow-zona .fbtn[data-filter="Buy"]{--mx-rgb:78,215,164}
.research-v2.profile-field-v3 .mx-frow-zona .fbtn[data-filter="Neutral"]{--mx-rgb:111,168,255}
.research-v2.profile-field-v3 .mx-frow-zona .fbtn[data-filter="Sell"]{--mx-rgb:240,111,104}
.research-v2.profile-field-v3 .mx-frow-queda .fbtn[data-queda-filter="atencao"]{--mx-rgb:111,168,255}
.research-v2.profile-field-v3 .mx-frow-queda .fbtn[data-queda-filter="rara"]{--mx-rgb:241,188,75}
.research-v2.profile-field-v3 .mx-frow-queda .fbtn[data-queda-filter="severa"]{--mx-rgb:240,111,104}
.research-v2.profile-field-v3 .mx-frow-queda .fbtn[data-queda-filter="normal"]{--mx-rgb:148,163,184}

/* Botoes proprios: a bandeja nao carrega .matrix-filter-strip, logo as regras de
   grade/scan/dot das camadas V10-V17 nao alcancam aqui. Estilo declarado por
   inteiro, sem !important e sem depender da cascata antiga. As duas declaracoes
   de `color` sao progressive enhancement: a primeira e o fallback caso
   color-mix() nao resolva. */
.research-v2.profile-field-v3 .mx-filters .fbtn{
  position:relative;
  display:inline-flex;
  align-items:center;
  gap:7px;
  min-height:29px;
  padding:5px 11px;
  border:1px solid rgba(148,163,184,.1);
  border-radius:8px;
  background:rgba(255,255,255,.012);
  color:#9fb0c0;
  color:color-mix(in srgb,rgb(var(--mx-rgb)) 74%,#a9b8c6);
  font-family:var(--font);
  font-size:.745rem;
  font-weight:780;
  cursor:pointer;
  box-shadow:none;
  transition:color .18s ease,border-color .18s ease,background .18s ease,box-shadow .18s ease,opacity .18s ease;
}
.research-v2.profile-field-v3 .mx-filters .fbtn:hover{
  color:#e6f2f8;
  color:color-mix(in srgb,rgb(var(--mx-rgb)) 86%,white);
  border-color:rgba(var(--mx-rgb),.34);
  background:rgba(var(--mx-rgb),.07);
}
.research-v2.profile-field-v3 .mx-filters .fbtn.active{
  color:#f7fcff;
  border-color:rgba(var(--mx-rgb),.5);
  background:linear-gradient(180deg,rgba(var(--mx-rgb),.17),rgba(var(--mx-rgb),.05));
  box-shadow:inset 0 1px 0 rgba(255,255,255,.06),0 7px 18px rgba(var(--mx-rgb),.11);
}
/* Ponto de estado: mesma gramatica do chip setorial ativo, em escala menor. */
.research-v2.profile-field-v3 .mx-filters .fbtn.active::before{
  content:"";
  width:5px;
  height:5px;
  flex:0 0 5px;
  border-radius:50%;
  background:rgb(var(--mx-rgb));
  box-shadow:0 0 9px rgba(var(--mx-rgb),.85);
}
.research-v2.profile-field-v3 .mx-filters .fbtn.is-muted{opacity:.46}
.research-v2.profile-field-v3 .mx-filters .fbtn.is-muted:hover{opacity:.95}
.research-v2.profile-field-v3 .mx-filters .fbtn .zone-filter-name{
  color:inherit;
  font-weight:inherit;
  text-shadow:none;
}
.research-v2.profile-field-v3 .mx-filters .fbtn .fc{
  margin:0;
  padding:1px 6px;
  border:1px solid rgba(148,163,184,.1);
  border-radius:999px;
  background:rgba(2,7,12,.45);
  color:#7d8f9f;
  font-family:var(--mono);
  font-size:.635rem;
  font-weight:800;
  opacity:1;
}
.research-v2.profile-field-v3 .mx-filters .fbtn.active .fc{
  border-color:rgba(var(--mx-rgb),.24);
  background:rgba(var(--mx-rgb),.18);
  color:#eaf7fc;
}

@media(max-width:900px){
  .research-v2.profile-field-v3 .matrix-intro-copy{max-width:100%}
  .research-v2.profile-field-v3 .matrix-intro .matrix-radar-visual{height:132px}
  .research-v2.profile-field-v3 .mx-filters-tray{padding:3px 11px}
  .research-v2.profile-field-v3 .mx-frow{
    grid-template-columns:minmax(0,1fr);
    gap:8px;
    padding:10px 0;
  }
  .research-v2.profile-field-v3 .mx-flabel{justify-content:flex-start;width:fit-content}
}
/* ===== V26 · RADAR SETORIAL EM LEITURA ÚNICA ===== */
.research-v2.profile-field-v3 .radar-unified-layout{
  display:grid;
  grid-template-columns:minmax(520px,.92fr) minmax(620px,1.08fr);
  min-height:338px;
  border-top:1px solid rgba(148,163,184,.11);
  background:rgba(3,8,13,.24);
}
.research-v2.profile-field-v3 .radar-filter-column{
  min-width:0;
  padding:20px 20px 22px;
  border-right:1px solid color-mix(in srgb,var(--active-sector,#43d7e8) 16%,rgba(148,163,184,.10));
  background:linear-gradient(145deg,rgba(67,215,232,.025),transparent 44%);
}
.research-v2.profile-field-v3 .radar-column-heading{
  display:flex;
  align-items:flex-end;
  justify-content:space-between;
  gap:18px;
  margin-bottom:14px;
  padding:0 4px;
}
.research-v2.profile-field-v3 .radar-column-eyebrow{
  display:block;
  color:var(--rm-cyan);
  font:850 .65rem/1 var(--mono);
  letter-spacing:.14em;
  text-transform:uppercase;
}
.research-v2.profile-field-v3 .radar-column-heading h3{
  margin:7px 0 0;
  color:var(--rm-text);
  font-size:1.08rem;
  font-weight:860;
  letter-spacing:-.025em;
}
.research-v2.profile-field-v3 .radar-column-heading p{
  max-width:310px;
  margin:0;
  color:#8293a5;
  font-size:.76rem;
  font-weight:620;
  line-height:1.42;
  text-align:right;
}
.research-v2.profile-field-v3 .radar-filter-column .radar-sector-selector{
  display:grid;
  grid-template-columns:repeat(auto-fit,minmax(145px,1fr));
  align-content:start;
  gap:8px;
  padding:0;
  border:0;
  background:transparent;
}
.research-v2.profile-field-v3 .radar-filter-column .radar-sector-chip{
  min-height:44px;
  padding:8px 10px;
}
.research-v2.profile-field-v3 .radar-unified-layout .radar-detail{
  display:block;
  min-width:0;
  min-height:0;
  border:0;
  background:
    radial-gradient(circle at 94% 4%,color-mix(in srgb,var(--active-sector) 8%,transparent),transparent 30%),
    rgba(5,11,17,.34);
}
.research-v2.profile-field-v3 .radar-unified-layout .radar-detail-main{
  height:100%;
  padding:20px 22px 22px;
}
.research-v2.profile-field-v3 .radar-unified-layout .radar-detail-heading{
  align-items:center;
}
.research-v2.profile-field-v3 .radar-unified-layout .radar-metrics{
  margin-top:16px;
}
.research-v2.profile-field-v3 .radar-unified-layout .radar-metric{
  min-height:86px;
  padding:13px 14px;
}
.research-v2.profile-field-v3 .radar-unified-layout .radar-distribution{
  margin-top:12px;
}
/* Destaque relativo foi removido desta composição. */
.research-v2.profile-field-v3 .radar-highlight{display:none!important}

@media(max-width:1500px){
  .research-v2.profile-field-v3 .radar-unified-layout{
    grid-template-columns:minmax(470px,.88fr) minmax(560px,1.12fr);
  }
  .research-v2.profile-field-v3 .radar-filter-column .radar-sector-selector{
    grid-template-columns:repeat(auto-fit,minmax(132px,1fr));
  }
  .research-v2.profile-field-v3 .radar-column-heading p{display:none}
}
@media(max-width:1120px){
  .research-v2.profile-field-v3 .radar-unified-layout{grid-template-columns:1fr}
  .research-v2.profile-field-v3 .radar-filter-column{
    border-right:0;
    border-bottom:1px solid rgba(148,163,184,.11);
  }
  .research-v2.profile-field-v3 .radar-filter-column .radar-sector-selector{
    grid-template-columns:repeat(4,minmax(0,1fr));
  }
}
@media(max-width:760px){
  .research-v2.profile-field-v3 .radar-filter-column{padding:16px 14px 18px}
  .research-v2.profile-field-v3 .radar-column-heading{align-items:flex-start}
  /* Regua de setores no telefone: era flex + overflow-x com chip de 180px fixos,
     o que dava ~3000px de rolagem horizontal para os 16 setores (auditoria de
     2026-07-25). Vira grade de 2 colunas: todos os setores ficam alcancaveis sem
     swipe. Esta regra vive aqui, e nao no matrix_radar.css, porque o seletor com
     .radar-filter-column tem especificidade maior e este arquivo carrega depois. */
  .research-v2.profile-field-v3 .radar-filter-column .radar-sector-selector{
    display:grid;
    grid-template-columns:repeat(2,minmax(0,1fr));
    overflow-x:visible;
    gap:7px;
    padding:1px 0 7px;
  }
  .research-v2.profile-field-v3 .radar-filter-column .radar-sector-selector::-webkit-scrollbar{display:none}
  .research-v2.profile-field-v3 .radar-filter-column .radar-sector-chip{flex:initial;min-width:0}
  .research-v2.profile-field-v3 .radar-unified-layout .radar-detail-main{padding:17px 14px 18px}
  .research-v2.profile-field-v3 .radar-unified-layout .radar-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
  .research-v2.profile-field-v3 .radar-zone-legend{grid-template-columns:repeat(2,minmax(0,1fr))}
}




/* Financial Monitor — visualização independente */
body.fm{
  --edge:clamp(16px,3vw,40px);
  --content-width:min(calc(100% - clamp(36px,5.3vw,88px)),1920px);
  --obs:#091119;
  --thin:rgba(155,187,216,.13)
}
@media(max-width:640px){
  body.fm{--content-width:calc(100% - 28px)}
}
body.fm .brand-chart{color:var(--rm-cyan);flex:none}
body.fm.research-v2 .topbar{padding:12px var(--edge);min-height:64px;gap:22px}
body.fm .search-icon{color:var(--rm-cyan)}
body.fm #overview{width:var(--content-width);margin:0 auto;padding-inline:0}


body.fm:is(.data-contract-open,.backtest-open,.profit-open) .overview-section-heading{display:none!important}
body.fm .radar-sector-chip .radar-chip-label{white-space:normal;overflow:visible;text-overflow:clip;line-height:1.3;overflow-wrap:anywhere;display:block}
body.fm .radar-zone-bar{display:flex}
body.fm .radar-zone-bar>span{display:block;min-width:2px;height:100%}
body.fm .filter-strip.mx-filters-tray{padding:4px 14px;margin:0;gap:0;position:relative;top:auto}
body.fm .filter-strip .filter-group{padding:9px 0;gap:7px;align-items:center;display:flex;flex-wrap:wrap;border-bottom:1px solid var(--thin)}
body.fm .filter-strip .filter-group:last-child{border:0}
body.fm .filter-strip .filter-group>label{padding:8px 5px;flex:0 0 84px;min-width:0;text-align:center;color:var(--mark);font:800 11px/1.1 var(--mono);letter-spacing:.07em;text-transform:uppercase;background:linear-gradient(color-mix(in srgb,var(--mark) 12%,transparent),transparent);box-shadow:inset 0 1px var(--mark);border-radius:6px;margin:0 8px 0 0}
body.fm .signal-filter{--mark:#8ab5ff}
body.fm .zone-filter{--mark:#fc8786}
body.fm .cagr-filter{--mark:#56dfa9}
body.fm .market-filter{--mark:#5ed6e8}
/* A paleta da matriz alimenta o texto, o ponto, o fundo e o contador do seletor. */
body.fm .filter-strip{--mx-rgb:67,215,232}
body.fm .filter-strip .fbtn{white-space:nowrap}
body.fm .filter-strip :is(.cagr-filter,[data-filter="UltraBuy"],[data-setup]){--mx-rgb:53,208,143}
body.fm .filter-strip [data-filter="Buy"]{--mx-rgb:78,215,164}
body.fm .filter-strip :is([data-filter="Sell"],[data-ddzone="p95"]){--mx-rgb:240,111,104}
body.fm .filter-strip :is([data-filter="Neutral"],[data-ddzone="p75"]){--mx-rgb:111,168,255}
body.fm .filter-strip :is([data-ddzone="p90"],#favoritesOnly){--mx-rgb:241,188,75}
body.fm .filter-strip #holdOnly{--mx-rgb:72,200,220}
body.fm .filter-strip .market-filter .fbtn:not(.active):not(:hover){color:#a9b8c6}
body.fm .mx-filters .filter-strip .has-selection .fbtn.is-muted{opacity:.68;filter:none}
body.fm .mx-filters .filter-strip .has-selection .fbtn.is-muted:is(:hover,:focus-visible){opacity:1}
body.fm #mxFilterReset[hidden]{display:none!important}
body.fm .filter-strip .setup-set{padding-left:14px;margin:0 2px 0 8px;border-left:1px solid var(--thin)}
body.fm .panel-summary{gap:16px;display:flex;flex-wrap:wrap;align-items:center;margin:22px 0 12px}
body.fm .panel-summary h3{display:flex;align-items:center;gap:10px;font-size:1.03rem;letter-spacing:-.025em;color:var(--rm-text)}
body.fm .market-n{font:700 11px var(--mono);padding:4px 8px;background:#43d7e811;border:1px solid #43d7e82b;border-radius:7px;color:var(--rm-cyan)}
body.fm .t-assets{min-width:1280px!important;table-layout:fixed;border-collapse:separate;border-spacing:0}
body.fm .table-wrap{background:linear-gradient(115deg,#0d1821ae,#0a1018b0);border:1px solid var(--thin);overflow:auto;scrollbar-color:#274756 #0a1118}
body.fm .t-assets tr.fm-group th{position:static;width:auto!important;padding:10px 0!important;text-align:center!important;text-transform:uppercase;letter-spacing:.095em;font:800 .65rem/1.1 var(--mono);color:var(--band);background:linear-gradient(color-mix(in srgb,var(--band) 12%,var(--obs)),var(--obs));border-top:2px solid var(--band);border-right:1px solid var(--thin);box-shadow:none}
body.fm .t-assets .fm-col th,body.fm .t-assets .asset-row td{padding-inline:5px!important;width:auto!important;min-width:0!important;text-align:center!important;box-sizing:border-box}
body.fm .t-assets .fm-col th{font-size:11px;height:43px;letter-spacing:0;color:#b9c8dc;background:#0b131e}
body.fm .t-assets .fm-col th:is(:hover,.asc,.desc){color:var(--rm-cyan)}
body.fm .t-assets .asset-row td{height:55px;font-size:.79rem;border-bottom:1px solid #88bbdd11}
body.fm .t-assets .asset-row td:is(.col-tk,.col-name,.col-sector),body.fm .t-assets .fm-col th:nth-child(-n+3){text-align:left!important}
body.fm .t-assets .asset-row td:first-child,body.fm .t-assets .fm-col th:first-child{padding-left:9px!important;background:var(--obs);position:sticky;left:0}
body.fm .t-assets .asset-row td:first-child{z-index:1}
body.fm .t-assets .col-sector .sec-tag{display:inline-flex;max-width:100%;align-items:center;gap:6px;margin:0;padding:0;background:none;border:none;font-size:11px;color:var(--rm-muted)}
body.fm .t-assets .sec-tag i{width:6px;height:6px;flex:none;border-radius:50%;background:var(--sc);box-shadow:0 0 7px var(--sc)}
body.fm .t-assets .sec-tag span{overflow:hidden;text-overflow:ellipsis}
body.fm .t-assets .asset-row :is(.dd-ico,.bt-ico){display:inline-grid;place-items:center;width:31px;height:31px;border-radius:8px;vertical-align:middle}
body.fm .t-assets .asset-row .bt-ico{background:#ac91fe0c;color:#b396ff;border-color:#a68bfa42}
body.fm .t-assets .asset-row .signal-badge{padding:5px 7px;font-size:.62rem;min-width:0;letter-spacing:.02em}
body.fm .t-assets .asset-row td.col-vol .vol-badge{padding:4px 5px!important;min-width:0!important;width:min(100%,94px);font-size:10px;gap:4px}
body.fm .t-assets .asset-row .rsi-meter{margin:auto}
body.fm .t-assets .asset-row .dd-pill{min-width:0}
body.fm .t-assets .asset-row .tk-badge{font-size:11.5px}
body.fm :is(button,a,[tabindex]):focus-visible{outline:2px solid var(--rm-cyan);outline-offset:-2px}
@media(max-width:900px){
body.fm .topbar{flex-wrap:wrap;justify-content:space-between}
body.fm.research-v2 .topbar{gap:10px;padding:10px 16px}
body.fm .topbar .search-wrap{order:3;flex:1 0 100%;max-width:none}
body.fm .topbar .topbar-meta{width:auto;margin:0;padding:2px 4px;background:none;border:none}
body.fm .topbar .topbar-meta>span{display:none}
body.fm .v2nav{display:flex;flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;padding-inline:14px}
body.fm .v2nav-link{white-space:nowrap;flex:none}
body.fm .filter-strip .filter-group{gap:5px}
body.fm .filter-strip .filter-group>label{flex-basis:100%;box-shadow:none;text-align:left;background:none;padding:5px 0}
body.fm .filter-strip .setup-set{padding:0;margin:4px 0;border:none;flex-wrap:wrap}
body.fm .filter-strip .cagr-set{display:flex;flex-wrap:wrap}
body.fm .filter-strip .fbtn{font-size:.71rem;padding:6px 8px}
body.fm .filter-strip .cagr-sets{width:100%;min-width:0}
body.fm .filter-strip.mx-filters-tray{padding:4px 9px}
body.fm .panel-summary{gap:8px}
body.fm .panel-summary h3{width:100%}
body.fm .t-assets .asset-row :is(.dd-ico,.bt-ico){width:40px;height:40px}
}
@media(max-width:600px){
body.fm .brand-name{font-size:.89rem}
body.fm .topbar .topbar-meta time{font:600 9.5px var(--mono)}
body.fm .topbar .topbar-brand{min-width:0;gap:6px}
body.fm .brand-chart{width:22px}

body.fm .filter-strip .setup-set-tag{display:none}
body.fm .filter-strip .cagr-set-tag{width:100%}
}

@media(prefers-reduced-motion:reduce){body.fm *{scroll-behavior:auto!important;animation:none!important;transition:none!important}}

/* A mesma largura útil para os cartões, tabelas e relatórios. */
body.fm.research-v2.profile-field-v3 > :is(.desk-highlights,.main,.footer,.backtest-board,.data-contract-board){
  width:var(--content-width);
  max-width:none;
  margin-inline:auto;
  padding-inline:0;
}
body.fm.research-v2.profile-field-v3 > :is(.topbar,.v2nav){padding-inline:var(--edge)}
body.fm.research-v2.profile-field-v3 > .overview-section-heading{width:var(--content-width)}
body.fm.research-v2.profile-field-v3 > .overview-section-heading{padding-inline:0}

body.fm .radar-sector-chip .radar-chip-label{overflow-wrap:normal;hyphens:auto}
@media(min-width:1101px) and (max-width:1660px){body.fm #radarSectorSelector{grid-template-columns:repeat(3,minmax(0,1fr))!important}}
@media(max-width:700px){
body.fm #matrix .mx-filters-head{flex-wrap:wrap;gap:6px}
body.fm .filter-strip .fbtn{min-height:34px}
}
body.fm.theme-light .brand-name,body.fm.theme-light .topbar-meta time,body.fm.theme-light .topbar-meta span{color:#16354b}
body.fm.theme-light .v2nav-link{color:#096072;background:#e2f3fa}
body.fm.theme-light .v2nav-link.active{background:#0e5064;color:#fff}
body.fm.theme-light :is(.topbar-meta,.search-input){border-color:#c2d4e1}
body.fm.theme-light .overview-section-heading :is(h2,p,span),body.fm.theme-light .panel-summary h3,body.fm.theme-light .market-n{color:#123f53!important}
body.fm.theme-light .highlight-card,body.fm.theme-light .sector-radar,body.fm.theme-light #matrix,body.fm.theme-light .table-wrap{background-color:#0a121c!important}
body.fm.theme-light :is(.overview-section-heading .overview-heading-meta,.panel-summary .ps-item){background:#10212c}
body.fm.theme-light :is(.highlight-card,.sector-radar,#matrix,.table-wrap,.dd-card){--rm-text:#f1f6fa;--rm-dim:#879ab0;--rm-muted:#adbed2;--rm-surface:#0d1620;--rm-surface-2:#101b27;--rm-line:rgba(143,168,194,.2);--rm-cyan:#43d7e8;--rm-green:#36dca0;--rm-blue:#88afff;--rm-yellow:#ffc559;--rm-red:#ff7084;color:var(--rm-text)}
body.fm.theme-light .t-assets .asset-row td,body.fm.theme-light .t-assets .th-sort{background-color:#091119;color:var(--rm-text)}
body.fm.theme-light .t-assets .asset-row td .tk-badge{color:#fff;background-color:#162330}

body.fm.theme-light .v2nav .v2nav-link.active{background:#0e5064!important;color:#fff!important}
body.fm.theme-light .t-assets .dd-pill{background:color-mix(in srgb,currentColor 9%,transparent)!important}
body.fm .t-assets .col-sig .signal-badge:has(.mgate){padding-inline:4px;gap:3px}
body.fm .t-assets .col-sig .mgate{padding:2px;font-size:.5rem;margin-left:1px}
body.fm .t-assets .asset-row .rsi-meter{width:100%;max-width:58px}
body.fm .table-wrap{scrollbar-width:thin}
@media(max-width:1480px){
body.fm .t-assets .asset-row td:first-child,body.fm .t-assets .fm-col th:first-child{padding-left:6px!important}
body.fm .t-assets .asset-row .tk-badge{font-size:11px}
body.fm .t-assets .asset-row .signal-badge{font-size:9.5px}
body.fm .t-assets .asset-row .dd-pill{padding-inline:6px}
body.fm .t-assets .fm-col th{font-size:10.5px}
body.fm .t-assets .asset-row td.col-vol .vol-badge{font-size:9.5px}
}

body.fm .t-assets .asset-row .rsi-meter,body.fm .t-assets .asset-row .rsi-track{min-width:0!important;width:100%!important;max-width:56px!important}

/* Light theme: overview title. */
body.fm.theme-light #overview .brief-copy h1{background-image:linear-gradient(135deg,#102d41 22%,#36536b 78%)}
body.fm.theme-light #overview .brief-copy p{color:#425970}
body.fm.theme-light #overview .brief-copy .eyebrow{color:#07667a}
@media(max-width:900px){
  body.fm #overview{padding-block:24px;gap:20px}
}
@media(max-width:600px){
  body.fm .topbar .brand-name{font-size:.81rem}
  body.fm .topbar .brand-chart{width:20px}
}
@media(max-width:480px){
  body.fm .brand-name .brand-suffix{display:none}
  body.fm .topbar .topbar-meta{margin-left:auto}
}
"""


# Overview header ("split cockpit"): title on the left, KPI tiles on the right.
# The coverage tile carries the signal-allocation donut. Loaded last so it
# wins over the older executive-board / kpi-strip layers.
OVERVIEW_COCKPIT_CSS = r"""
body.fm.research-v2.profile-field-v3 #overview.overview-cockpit{
  display:grid;
  grid-template-columns:minmax(0,1fr) minmax(0,1.12fr);
  gap:36px;
  align-items:center;
  padding-block:30px 26px;
}
body.fm #overview.overview-cockpit .brief-copy{display:flex;flex-direction:column;justify-content:center;gap:14px;container-type:inline-size}
body.fm #overview.overview-cockpit .brief-copy .eyebrow{margin:0}
/* Two lines on desktop: the <br> sets the break and the size follows the column width. */
body.fm #overview.overview-cockpit .brief-copy h1{margin:0;font-size:2rem;font-size:clamp(1.45rem,4.7cqi,2.45rem);line-height:1.1}
body.fm #overview.overview-cockpit .brief-copy p{margin:0;max-width:560px}

.ovc-live{width:7px;height:7px;flex:none;border-radius:50%;background:var(--rm-green);box-shadow:0 0 0 0 rgba(46,230,166,.6);animation:ovcPulse 2s infinite}
@keyframes ovcPulse{70%{box-shadow:0 0 0 8px rgba(46,230,166,0)}100%{box-shadow:0 0 0 0 rgba(46,230,166,0)}}

.ovc-grid{display:grid;grid-template-columns:minmax(190px,1fr) minmax(0,1fr) minmax(0,1fr);grid-template-rows:auto auto;gap:8px}
.ovc-tile{
  position:relative;min-width:0;display:flex;flex-direction:column;justify-content:space-between;gap:6px;
  padding:11px 14px 10px;border:1px solid rgba(148,170,200,.10);border-radius:12px;
  background:linear-gradient(180deg,rgba(var(--ka-rgb),.07),rgba(14,18,25,.55) 55%),rgba(6,9,13,.6);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.025);
  transition:border-color .2s,transform .2s,background .2s;
}
.ovc-tile::before{content:"";position:absolute;left:14px;right:14px;top:-1px;height:2px;border-radius:2px;background:linear-gradient(90deg,var(--ka),transparent)}
.ovc-tile:hover{border-color:rgba(var(--ka-rgb),.28);transform:translateY(-2px)}
.ovc-num{font-family:var(--font);font-size:1.8rem;font-weight:800;line-height:1;letter-spacing:-.03em;color:var(--ka);font-variant-numeric:tabular-nums}
.ovc-label{font-size:.84rem;font-weight:800;color:var(--rm-text)}
.ovc-tile .kpi-delta{margin-top:3px;font-size:.72rem}
.ovc-tile .d-ctx{color:#56697d}
.ovc-top{display:flex;justify-content:space-between;align-items:center;gap:10px}
.ovc-share{font-family:var(--mono);font-size:.72rem;font-weight:700;color:var(--ka);padding:2px 7px;border-radius:6px;background:rgba(var(--ka-rgb),.1)}
.ovc-bar{margin-top:7px;height:4px;border-radius:4px;background:rgba(148,170,200,.08);overflow:hidden}
.ovc-bar i{display:block;height:100%;width:max(var(--w),3%);background:var(--ka);border-radius:4px}

.ovc-cov{grid-row:1/3;align-items:center;justify-content:center;gap:6px;text-align:center}
.ovc-cov::before{left:20px;right:20px}
.ovc-cov .kpi-delta{justify-content:center}
.ovc-donut{position:relative;width:106px;height:106px;flex:none}
.ovc-donut svg{width:100%;height:100%;transform:rotate(-90deg)}
.ovc-seg{stroke:var(--c);filter:drop-shadow(0 0 4px color-mix(in srgb,var(--c) 40%,transparent))}
.ovc-donut-center{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center}
.ovc-donut-center .ovc-num{font-size:1.95rem}
.ovc-donut-center small{margin-top:3px;font-family:var(--mono);font-size:.66rem;letter-spacing:.14em;text-transform:uppercase;color:var(--rm-dim)}

body.fm.theme-light #overview .ovc-tile{
  --rm-text:#e8edf5;--rm-muted:#94a2b8;--rm-dim:#5d6b80;--rm-cyan:#26d0e8;--rm-green:#2ee6a6;
  --rm-blue:#7aa2ff;--rm-red:#ff6472;background-color:#09131e;
}

@media(max-width:1180px){
  body.fm.research-v2.profile-field-v3 #overview.overview-cockpit{grid-template-columns:1fr;gap:24px}
}
@media(max-width:640px){
  body.fm.research-v2.profile-field-v3 #overview.overview-cockpit{padding-block:22px}
  body.fm #overview.overview-cockpit .brief-copy h1 br{display:none}
  .ovc-grid{grid-template-columns:repeat(2,minmax(0,1fr));grid-template-rows:auto}
  .ovc-cov{grid-row:auto;grid-column:1/-1;flex-direction:row;justify-content:center;gap:18px;text-align:left}
  .ovc-cov .kpi-delta{justify-content:flex-start}
  .ovc-donut{width:112px;height:112px}
  .ovc-donut-center .ovc-num{font-size:2rem}
  .ovc-tile{padding:13px 13px 12px}
  .ovc-num{font-size:1.9rem}
}
@media(prefers-reduced-motion:reduce){.ovc-live{animation:none}.ovc-tile{transition:none}}
"""


# Topbar dock: a floating glass bar with the brand, segmented section tabs, the
# search box and the snapshot time. On phones the tabs become a bottom tab bar.
TOPBAR_DOCK_CSS = r"""
body.fm.research-v2.profile-field-v3 .topbar.fm-dock{
  position:sticky;top:10px;z-index:120;
  display:flex;align-items:center;flex-wrap:nowrap;gap:14px;
  width:var(--content-width);height:62px;min-height:0;margin:10px auto 0;padding:0 10px 0 14px;
  border:1px solid rgba(148,170,200,.14);border-radius:18px;
  background:linear-gradient(180deg,rgba(18,24,33,.82),rgba(9,12,17,.88));
  backdrop-filter:blur(18px) saturate(1.3);-webkit-backdrop-filter:blur(18px) saturate(1.3);
  box-shadow:0 18px 50px rgba(0,0,0,.4),inset 0 1px 0 rgba(255,255,255,.04);
}
body.fm.research-v2.profile-field-v3 .topbar.fm-dock.scrolled{background:linear-gradient(180deg,rgba(18,24,33,.9),rgba(9,12,17,.94));box-shadow:0 18px 50px rgba(0,0,0,.6),inset 0 1px 0 rgba(255,255,255,.04)}
.fm-dock .topbar-brand{flex:none;display:flex;align-items:center;gap:9px;min-width:0;padding-right:14px;border-right:1px solid rgba(148,170,200,.12)}
body.fm .fm-dock .brand-name{font-size:.98rem;white-space:nowrap}

body.fm.research-v2.profile-field-v3 .fm-dock .v2nav{
  position:static;z-index:auto;flex:0 0 auto;min-width:0;display:inline-flex;gap:2px;margin:0;padding:4px;
  border:1px solid var(--rm-line);border-radius:12px;background:#080b10;box-shadow:none;
  backdrop-filter:none;-webkit-backdrop-filter:none;overflow-x:auto;scrollbar-width:none;
}
body.fm.research-v2.profile-field-v3 .fm-dock .v2nav::-webkit-scrollbar{display:none}
body.fm.research-v2.profile-field-v3 .fm-dock .v2nav-link{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;flex:none;padding:7px 14px;
  border:0;border-radius:9px;background:none;box-shadow:none;color:var(--rm-muted);
  font-size:.82rem;font-weight:700;line-height:1.2;white-space:nowrap;
}
body.fm.research-v2.profile-field-v3 .fm-dock .v2nav-link:hover{color:var(--rm-text);background:rgba(148,170,200,.06)}
body.fm.research-v2.profile-field-v3 .fm-dock .v2nav-link.active{color:#04161a;background:linear-gradient(180deg,#3fdcf0,#1fbfd6);box-shadow:0 4px 16px rgba(38,208,232,.3)}
.fm-dock .v2nav-link svg{display:none;width:19px;height:19px;flex:none}
.fm-dock .v2nav-link .nl-s{display:none}

/* On focus the box grows into the free space only: the tabs never shrink. */
body.fm.research-v2.profile-field-v3 .fm-dock .search-wrap{flex:0 1 230px;width:auto;min-width:230px;max-width:none;margin-left:auto;order:0;transition:flex-basis .22s ease}
body.fm.research-v2.profile-field-v3 .fm-dock .search-wrap:focus-within{flex-basis:380px}
body.fm.research-v2.profile-field-v3 .fm-dock .search-input{height:40px;border-radius:11px;padding-right:34px;font-size:.84rem;background:rgba(0,0,0,.35)}
.fm-dock .search-kbd{position:absolute;right:9px;top:50%;transform:translateY(-50%);pointer-events:none;
  font:700 .7rem var(--mono);color:var(--rm-muted);padding:1px 6px;border:1px solid var(--rm-line);border-bottom-width:2px;border-radius:5px;background:#0e1219;transition:opacity .15s}
.fm-dock .search-wrap:focus-within .search-kbd{opacity:0}

body.fm.research-v2.profile-field-v3 .fm-dock .topbar-meta{flex:none;display:flex;align-items:center;gap:8px;width:auto;margin:0;padding:0;border:0;background:none}
body.fm .fm-dock .topbar-meta .tb-live{display:inline-flex;align-items:center;gap:7px;padding:0 4px;font:600 .74rem var(--mono);color:var(--rm-text);white-space:nowrap}
body.fm .fm-dock .tb-live time{font:inherit;color:inherit}
.fm-dock .tb-date{color:var(--rm-muted)}
.fm-dock .tb-tz{color:var(--rm-dim)}
body.fm .fm-dock .theme-btn{width:36px;height:36px;border-radius:11px}

body.fm.theme-light.research-v2.profile-field-v3 .topbar.fm-dock{background:rgba(255,255,255,.86);border-color:#c2d4e1;box-shadow:0 14px 40px rgba(15,30,45,.12)}
body.fm.theme-light.research-v2.profile-field-v3 .fm-dock .v2nav{background:#eef4f8;border-color:#c2d4e1}
body.fm.theme-light.research-v2.profile-field-v3 .fm-dock .v2nav-link{color:#36536b;background:none}
body.fm.theme-light.research-v2.profile-field-v3 .fm-dock .v2nav-link:hover{color:#102d41;background:rgba(14,80,100,.07)}
body.fm.theme-light.research-v2.profile-field-v3 .fm-dock .search-input{background:#fff}
body.fm.theme-light .fm-dock .search-kbd{background:#f4f8fb;border-color:#c2d4e1;color:#425970}
body.fm.theme-light .fm-dock .tb-live{color:#16354b}
body.fm.theme-light .fm-dock .topbar-brand{border-right-color:#d3e0ea}

@media(max-width:1560px){
  body.fm .fm-dock .brand-name .brand-suffix{display:none}
  body.fm.research-v2.profile-field-v3 .fm-dock .v2nav-link{padding:7px 11px}
  body.fm.research-v2.profile-field-v3 .fm-dock .search-wrap{flex-basis:205px;min-width:205px}
}
@media(max-width:1360px){
  body.fm.research-v2.profile-field-v3 .topbar.fm-dock{height:auto;flex-wrap:wrap;row-gap:0;padding:0 10px 0 14px}
  .fm-dock .topbar-brand{height:58px;border-right:0}
  body.fm.research-v2.profile-field-v3 .fm-dock .v2nav{order:5;flex:1 0 100%;margin:0 0 10px}
}
@media(max-width:700px){
  body.fm.research-v2.profile-field-v3{padding-bottom:calc(84px + env(safe-area-inset-bottom))}
  /* No backdrop filter here: it would make the fixed tab bar position against the dock. */
  body.fm.research-v2.profile-field-v3 .topbar.fm-dock{
    top:8px;width:calc(100% - 16px);height:54px;margin-top:8px;flex-wrap:nowrap;gap:8px;padding:0 8px 0 10px;border-radius:16px;
    background:rgba(12,16,22,.96);backdrop-filter:none;-webkit-backdrop-filter:none;
  }
  body.fm.theme-light.research-v2.profile-field-v3 .topbar.fm-dock{background:rgba(255,255,255,.97)}
  .fm-dock .topbar-brand{height:auto;padding:0}
  body.fm .fm-dock .brand-name{display:none}
  body.fm.research-v2.profile-field-v3 .fm-dock .search-wrap,
  body.fm.research-v2.profile-field-v3 .fm-dock .search-wrap:focus-within{flex:1 1 auto;width:auto;min-width:0;margin:0}
  body.fm.research-v2.profile-field-v3 .fm-dock .search-input{padding-right:12px}
  .fm-dock .search-kbd,.fm-dock .tb-tz,.fm-dock .tb-date{display:none}
  body.fm .fm-dock .topbar-meta .tb-live{font-size:.7rem}
  body.fm.research-v2.profile-field-v3 .fm-dock .v2nav{
    position:fixed;left:8px;right:8px;bottom:calc(8px + env(safe-area-inset-bottom));z-index:125;
    display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:2px;margin:0;padding:5px;
    border:1px solid rgba(148,170,200,.14);border-radius:18px;background:rgba(8,11,16,.94);
    backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px);box-shadow:0 -10px 40px rgba(0,0,0,.5);overflow:visible;
  }
  body.fm.theme-light.research-v2.profile-field-v3 .fm-dock .v2nav{background:rgba(255,255,255,.95);border-color:#c2d4e1;box-shadow:0 -8px 30px rgba(15,30,45,.12)}
  body.fm.research-v2.profile-field-v3 .fm-dock .v2nav-link{flex-direction:column;gap:3px;min-width:0;padding:7px 0;border-radius:13px;font-size:.66rem}
  .fm-dock .v2nav-link svg{display:block}
  .fm-dock .v2nav-link .nl-l{display:none}
  .fm-dock .v2nav-link .nl-s{display:block}
  .sp-panel{max-height:calc(100vh - 170px)}
}
@media(prefers-reduced-motion:reduce){body.fm.research-v2.profile-field-v3 .fm-dock .search-wrap{transition:none}}
"""


# Topbar search preview: a panel under the search box with the matches on the left
# and the selected asset's card on the right. Built from the matrix rows' data.
SEARCH_PREVIEW_CSS = r"""
.research-v2 .search-wrap{position:relative}
.sp-panel{
  position:absolute;top:calc(100% + 8px);left:0;z-index:130;
  width:min(940px,calc(100vw - 28px));
  display:grid;grid-template-columns:minmax(0,.95fr) minmax(0,1.05fr);
  border:1px solid rgba(38,208,232,.28);border-radius:16px;
  background:linear-gradient(180deg,#0c1219,#080b10);
  box-shadow:0 34px 90px rgba(0,0,0,.6);overflow:hidden;
  color:var(--rm-text);text-align:left;animation:spIn .14s ease-out;
}
.sp-panel[hidden]{display:none}
@keyframes spIn{from{opacity:0;transform:translateY(-6px)}}
.sp-list{display:flex;flex-direction:column;min-width:0;border-right:1px solid var(--rm-line)}
.sp-head{padding:12px 16px 8px;font-family:var(--mono);font-size:.7rem;font-weight:700;letter-spacing:.16em;text-transform:uppercase;color:var(--rm-dim)}
.sp-list ul{list-style:none;margin:0;padding:0 8px 8px}
.sp-item{display:grid;grid-template-columns:72px minmax(0,1fr) auto 40px;align-items:center;gap:10px;padding:8px 10px;border-radius:10px;cursor:pointer;border:1px solid transparent}
.sp-item.sel{background:rgba(38,208,232,.07);border-color:rgba(38,208,232,.28)}
.sp-tk{display:inline-flex;align-items:center;justify-content:center;min-width:64px;padding:4px 8px;border-radius:7px;border:1px solid #273244;background:#0b1118;font:800 .8rem var(--mono);color:var(--rm-text)}
.sp-nm{min-width:0;font-size:.86rem;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sp-nm small{display:block;font-size:.72rem;font-weight:600;color:var(--rm-dim)}
.sp-panel mark{background:rgba(38,208,232,.2);color:inherit;border-radius:3px;padding:0 1px}
.sp-dot{width:9px;height:9px;border-radius:50%;background:rgb(var(--r));box-shadow:0 0 8px rgba(var(--r),.6)}
.sp-rsi{display:inline-block;min-width:34px;text-align:center;padding:3px 6px;border-radius:6px;font:800 .78rem var(--mono)}
.sp-rsi-deep{color:#04110c;background:#2ee6a6}.sp-rsi-value{color:#2ee6a6;background:rgba(46,230,166,.12)}
.sp-rsi-mid{color:#94a2b8;background:rgba(148,170,200,.08)}.sp-rsi-hot{color:#ff6472;background:rgba(255,100,114,.12)}.sp-rsi-na{color:var(--rm-dim)}
.sp-foot{margin-top:auto;display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;justify-content:space-between;padding:10px 16px;border-top:1px solid var(--rm-line);font-size:.74rem;color:var(--rm-dim)}
.sp-foot kbd{font-family:var(--mono);font-size:.7rem;font-weight:700;color:var(--rm-muted);padding:1px 6px;border:1px solid var(--rm-line);border-bottom-width:2px;border-radius:5px;background:#0e1219}
.sp-all{font-size:.8rem;font-weight:700;color:var(--rm-cyan);background:none;border:0;cursor:pointer;padding:0}
.sp-all:hover{text-decoration:underline}
.sp-card{padding:18px 20px;display:flex;flex-direction:column;gap:16px;min-width:0}
.sp-card-head{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:12px;align-items:center}
.sp-card-head .sp-tk{font-size:.95rem;padding:7px 10px}
.sp-card-head b{display:flex;gap:6px;align-items:center;font-size:1.06rem;font-weight:800;min-width:0}
.sp-card-head small{display:block;margin-top:2px;font-size:.78rem;color:var(--rm-dim)}
.sp-price{text-align:right}
.sp-price b{display:block;font:800 1.3rem var(--mono)}
.sp-price small{font-size:.72rem;color:var(--rm-dim)}
.sp-flag{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:5px;font-size:.66rem;font-weight:900;flex:none}
.sp-flag.fav{color:#f5c34b;background:rgba(245,195,75,.12)}
.sp-flag.hold{color:#26d0e8;background:rgba(38,208,232,.12)}
.sp-sig{display:flex;align-items:center;gap:12px;flex-wrap:wrap;font-size:.78rem;color:var(--rm-dim)}
.sp-stars{color:#f5c34b;letter-spacing:1px;font-size:.82rem}
.sp-fund{margin-left:auto;font:700 .72rem var(--mono);color:#e9b949;border:1px solid #e9b94944;border-radius:6px;padding:3px 7px}
.sp-stars span{color:#2b3546}
.sp-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.sp-cell{padding:12px 14px;border:1px solid rgba(148,170,200,.10);border-radius:12px;background:rgba(14,18,25,.55)}
.sp-cell>span{display:block;font-size:.72rem;font-weight:700;color:var(--rm-dim);text-transform:uppercase;letter-spacing:.06em;margin-bottom:8px}
.sp-gauge{display:flex;align-items:center;gap:10px}
.sp-track{position:relative;flex:1;height:6px;border-radius:6px;background:linear-gradient(90deg,rgba(46,230,166,.35) 0 30%,rgba(148,170,200,.12) 30% 70%,rgba(255,100,114,.35) 70%)}
.sp-track i{position:absolute;top:50%;width:12px;height:12px;border-radius:50%;background:#e8edf5;border:2px solid #040507;transform:translate(-50%,-50%);box-shadow:0 0 0 1px rgba(255,255,255,.4)}
.sp-row{display:flex;align-items:center;justify-content:space-between;gap:10px}
.sp-row b{font:800 1.1rem var(--mono)}
.sp-row small{font-size:.76rem;color:var(--rm-muted)}
.sp-zone{display:inline-block;min-width:38px;text-align:center;padding:3px 7px;border-radius:6px;font:800 .74rem var(--mono)}
.sp-zone-p95{color:#04110c;background:#2ee6a6}.sp-zone-p90{color:#2ee6a6;background:rgba(46,230,166,.14)}
.sp-zone-p75{color:#f5c34b;background:rgba(245,195,75,.12)}.sp-zone-na{color:var(--rm-dim)}
.sp-cagr{grid-column:1/-1;display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
.sp-cagr div{text-align:center}
.sp-cagr small{display:block;font-size:.7rem;color:var(--rm-dim);font-weight:700;margin-bottom:3px}
.sp-num{font:700 .95rem var(--mono);font-variant-numeric:tabular-nums}
.sp-pos{color:#2ee6a6}.sp-neg{color:#ff6472}.sp-na{color:var(--rm-dim)}
.sp-actions{display:flex;flex-wrap:wrap;gap:8px}
.sp-btn{display:inline-flex;align-items:center;gap:7px;padding:8px 12px;border-radius:10px;border:1px solid var(--rm-line);background:#0e1219;font:700 .8rem var(--font);color:var(--rm-text);cursor:pointer}
.sp-btn:hover{border-color:rgba(38,208,232,.45)}
.sp-btn.primary{background:rgba(38,208,232,.12);border-color:rgba(38,208,232,.45);color:#26d0e8}
.sp-empty{grid-column:1/-1;padding:28px;text-align:center;color:var(--rm-muted);font-size:.9rem}
body.fm.theme-light .sp-panel{
  --rm-text:#e8edf5;--rm-muted:#94a2b8;--rm-dim:#5d6b80;--rm-cyan:#26d0e8;--rm-line:#1a2130;
}
.t-assets tr.asset-row.sp-flash td{animation:spFlash 2.4s ease}
@keyframes spFlash{0%,60%{background-color:rgba(38,208,232,.16)}100%{background-color:transparent}}
@media(max-width:900px){
  .sp-panel{width:100%;grid-template-columns:1fr;max-height:calc(100vh - 150px);overflow-y:auto}
  .sp-list{border-right:0;border-bottom:1px solid var(--rm-line)}
}
@media(max-width:600px){
  .sp-grid{grid-template-columns:1fr}
  .sp-item{grid-template-columns:66px minmax(0,1fr) auto 36px}
  .sp-card{padding:16px 14px}
}
@media(prefers-reduced-motion:reduce){.sp-panel{animation:none}.t-assets tr.asset-row.sp-flash td{animation:none}}
"""

SEARCH_PREVIEW_SCRIPT = r"""
(function(){
  "use strict";
  var input=document.getElementById('globalSearch');
  var wrap=input&&input.closest('.search-wrap');
  if(!wrap)return;
  var MARKET={eua:'U.S. Market',brasil:'Brazilian Market',cripto:'Crypto',etf:'ETFs',indices:'Global Indices',commodities:'Commodities',moeda:'Currencies'};
  var SIG={UltraBuy:['Ultra Buy','46,230,166'],Buy:['Buy','103,216,176'],Neutral:['Neutral','122,162,255'],Sell:['Overbought','255,100,114']};
  var norm=function(s){return String(s||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().trim();};
  var esc=function(v){return String(v==null?'':v).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];});};
  var num=function(v){var n=parseFloat(v);return isFinite(n)?n:null;};

  var assets=null;
  function load(){
    if(assets)return assets;
    assets=Array.prototype.map.call(document.querySelectorAll('tr.asset-row'),function(row){
      var d=row.dataset,txt=function(sel){var el=row.querySelector(sel);return el?el.textContent.trim():'';};
      var nameEl=row.querySelector('.cn-txt'),rsi=row.querySelectorAll('.col-rsi .rsi-pill');
      var pr=(row.querySelector('.priority-stars')||{getAttribute:function(){return '';}}).getAttribute('aria-label')||'';
      var zone=txt('.zone-pill');
      var a={row:row,t:txt('.tk-badge')||String(d.ticker||'').toUpperCase(),
        n:nameEl?nameEl.getAttribute('title')||nameEl.textContent.trim():d.name,
        m:d.market,sec:d.sector||'',s:d.signal,p:txt('.col-price'),
        rw:rsi[0]?num(rsi[0].dataset.rsi):null,rm:rsi[1]?num(rsi[1].dataset.rsi):null,
        dd:d.dd||'',z:/^P\d+$/.test(zone)?zone:'',
        c5:num(d.cagr5),c10:num(d.cagr10),ch:num(d.cagr),
        fav:d.favorite==='s',hold:d.hold==='s',pr:parseInt((pr.match(/Priority (\d)/)||[0,0])[1],10),
        fd:(function(){var b=row.querySelector('.fund-btn');return b?(b.classList.contains('fund-na')?'N/A':(b.getAttribute('aria-label')||'').replace(/^Fundamentals (\d) of 5$/,'$1\u2605')):'';})()};
      a._t=norm(a.t);a._n=norm(a.n);a._s=norm(a.sec);
      return a;
    });
    return assets;
  }
  function search(q){
    q=norm(q);var hits=[];
    load().forEach(function(a){
      var sc=a._t===q?0:a._t.indexOf(q)===0?1:(a._n.indexOf(q)===0||a._n.indexOf(' '+q)>=0)?2:
        a._t.indexOf(q)>=0?3:a._n.indexOf(q)>=0?4:a._s.indexOf(q)>=0?5:-1;
      if(sc>=0)hits.push([sc,a]);
    });
    hits.sort(function(x,y){return x[0]-y[0]||x[1].t.localeCompare(y[1].t);});
    return hits.map(function(h){return h[1];});
  }
  function buySignals(){
    return load().filter(function(a){return a.s==='UltraBuy'||a.s==='Buy';})
      .sort(function(x,y){return y.pr-x.pr||(x.rw==null?99:x.rw)-(y.rw==null?99:y.rw);});
  }
  function hl(text,q){
    q=String(q||'').trim();if(!q)return esc(text);
    var i=norm(text).indexOf(norm(q));
    if(i<0||norm(text).length!==String(text).length)return esc(text);
    return esc(text.slice(0,i))+'<mark>'+esc(text.slice(i,i+q.length))+'</mark>'+esc(text.slice(i+q.length));
  }
  var rsiCls=function(v){return v==null?'na':v<=30?'deep':v<=40?'value':v>=70?'hot':'mid';};
  var rsiPill=function(v){return '<span class="sp-rsi sp-rsi-'+rsiCls(v)+'">'+(v==null?'&mdash;':Math.round(v))+'</span>';};
  var pct=function(v){return v==null?'<span class="sp-num sp-na">&mdash;</span>':'<span class="sp-num '+(v>=0?'sp-pos':'sp-neg')+'">'+(v>0?'+':'')+v.toFixed(1)+'%</span>';};
  var flags=function(a){return (a.fav?'<span class="sp-flag fav" title="Favorite">&#9733;</span>':'')+(a.hold?'<span class="sp-flag hold" title="Hold">H</span>':'');};
  var where=function(a){return esc(MARKET[a.m]||a.m)+(a.sec?' &middot; '+esc(a.sec):'');};
  var sigBadge=function(s){var k={UltraBuy:'ultrabuy',Buy:'buy',Neutral:'neutral',Sell:'sell'}[s]||'neutral';return '<span class="signal-badge sig-'+k+'">'+esc((SIG[s]||[s])[0])+'</span>';};
  function gauge(label,v){
    return '<div class="sp-cell"><span>'+label+'</span><div class="sp-gauge">'+rsiPill(v)+'<div class="sp-track">'+
      (v==null?'':'<i style="left:'+Math.max(0,Math.min(100,v))+'%"></i>')+'</div></div></div>';
  }
  function card(a){
    if(!a)return '';
    var zone=a.z?'<span class="sp-zone sp-zone-'+a.z.toLowerCase()+'">'+a.z+'</span><small>beyond '+a.z+' of history</small>'
                :'<span class="sp-zone sp-zone-na">&mdash;</span><small>shallower than P75</small>';
    return '<div class="sp-card">'+
      '<div class="sp-card-head"><span class="sp-tk">'+esc(a.t)+'</span><div><b>'+esc(a.n)+flags(a)+'</b><small>'+where(a)+'</small></div>'+
        '<div class="sp-price"><b>'+esc(a.p||'\u2014')+'</b><small>last price</small></div></div>'+
      '<div class="sp-sig">'+sigBadge(a.s)+'<span class="sp-stars" title="Priority '+a.pr+'/5">'+'\u2605'.repeat(a.pr)+'<span>'+'\u2605'.repeat(5-a.pr)+'</span></span><span>Priority</span>'+(a.fd?'<span class="sp-fund" title="Fundamentals (conservative rating)">Fundamentals '+esc(a.fd)+'</span>':'')+'</div>'+
      '<div class="sp-grid">'+gauge('RSI weekly',a.rw)+gauge('RSI monthly',a.rm)+
        '<div class="sp-cell"><span>Drawdown 5Y</span><div class="sp-row"><b>'+esc(a.dd||'\u2014')+'</b></div></div>'+
        '<div class="sp-cell"><span>Historical zone</span><div class="sp-row">'+zone+'</div></div>'+
        '<div class="sp-cell sp-cagr"><div><small>CAGR 5Y</small>'+pct(a.c5)+'</div><div><small>CAGR 10Y</small>'+pct(a.c10)+'</div><div><small>CAGR Hist</small>'+pct(a.ch)+'</div></div>'+
      '</div>'+
      '<div class="sp-actions">'+
        '<button type="button" class="sp-btn primary" data-sp="mx">Show in matrix &darr;</button>'+
        (a.row.querySelector('.dd-ico')?'<button type="button" class="sp-btn" data-sp="dd">Drawdown map</button>':'')+
        (a.row.querySelector('.bt-ico')?'<button type="button" class="sp-btn" data-sp="bt">RSI backtest</button>':'')+
        (a.row.querySelector('.fund-btn')?'<button type="button" class="sp-btn" data-sp="fd">Fundamentals</button>':'')+
      '</div></div>';
  }

  var panel=document.createElement('div');
  panel.className='sp-panel';panel.id='searchPreview';panel.hidden=true;
  panel.setAttribute('role','dialog');panel.setAttribute('aria-label','Search results');
  wrap.appendChild(panel);
  input.setAttribute('aria-controls','searchPreview');input.setAttribute('aria-expanded','false');

  var items=[],sel=0,total=0;
  var otherMode=function(){return document.body.matches('.backtest-open,.data-contract-open,.profit-open');};
  function close(){panel.hidden=true;input.setAttribute('aria-expanded','false');}
  function place(){
    var dock=wrap.closest('.topbar');
    if(dock&&window.innerWidth<=900){
      var d=dock.getBoundingClientRect(),w=wrap.getBoundingClientRect();
      panel.style.width=d.width+'px';panel.style.left=(d.left-w.left)+'px';return;
    }
    panel.style.width='';panel.style.left='0px';
    var r=panel.getBoundingClientRect(),over=r.right-(window.innerWidth-14);
    if(over>0)panel.style.left=(-over)+'px';
  }
  function render(){
    if(otherMode()){close();return;}
    var q=input.value,head;
    if(!q.trim()){items=buySignals().slice(0,7);total=0;head='Buy signals now';}
    else{var all=search(q);total=all.length;items=all.slice(0,7);head=total+(total===1?' match':' matches');}
    sel=Math.min(sel,Math.max(items.length-1,0));
    if(!items.length){
      panel.innerHTML='<div class="sp-empty">No asset matches \u201c'+esc(q)+'\u201d.</div>';
    }else{
      panel.innerHTML='<div class="sp-list"><div class="sp-head">'+head+'</div><ul role="listbox">'+
        items.map(function(a,i){
          return '<li class="sp-item'+(i===sel?' sel':'')+'" role="option" data-i="'+i+'"><span class="sp-tk">'+hl(a.t,q)+'</span>'+
            '<span class="sp-nm">'+hl(a.n,q)+'<small>'+esc(MARKET[a.m]||a.m)+'</small></span>'+
            '<i class="sp-dot" style="--r:'+(SIG[a.s]||SIG.Neutral)[1]+'" title="'+esc((SIG[a.s]||[a.s])[0])+'"></i>'+rsiPill(a.rw)+'</li>';
        }).join('')+'</ul>'+
        '<div class="sp-foot"><span><kbd>&uarr;</kbd> <kbd>&darr;</kbd> select &middot; <kbd>&crarr;</kbd> show in matrix</span>'+
          (total>items.length?'<button type="button" class="sp-all" data-sp="all">See all '+total+' in RSI Matrix</button>':'')+'</div></div>'+
        '<div class="sp-view">'+card(items[sel])+'</div>';
    }
    panel.hidden=false;input.setAttribute('aria-expanded','true');place();
  }
  function mark(){
    panel.querySelectorAll('.sp-item').forEach(function(li){li.classList.toggle('sel',+li.dataset.i===sel);});
    var v=panel.querySelector('.sp-view');if(v)v.innerHTML=card(items[sel]);
  }
  function setQuery(v){input.value=v;input.dispatchEvent(new Event('input',{bubbles:true}));}
  // Filter the matrix to the ticker (clearing other filters if they hide the row),
  // then bring the row to the middle of the screen and flash it.
  function showInMatrix(a){
    close();
    input.blur();
    setQuery(a.t);
    if(!a.row.getClientRects().length){
      var reset=document.getElementById('mxFilterReset');
      if(reset)reset.click();
      setQuery(a.t);
    }
    a.row.scrollIntoView({behavior:'smooth',block:'center'});
    a.row.classList.remove('sp-flash');void a.row.offsetWidth;a.row.classList.add('sp-flash');
    setTimeout(function(){a.row.classList.remove('sp-flash');},2600);
  }
  function act(kind,a){
    if(kind==='all'){close();var link=document.querySelector('a[href="#matrix"]');if(link)link.click();input.blur();return;}
    if(!a)return;
    if(kind==='mx'){showInMatrix(a);return;}
    var btn=a.row.querySelector(kind==='bt'?'.bt-ico':kind==='fd'?'.fund-btn':'.dd-ico');
    if(btn){close();input.blur();btn.click();}
  }

  input.addEventListener('focus',function(){sel=0;render();});
  input.addEventListener('input',function(){if(document.activeElement===input){sel=0;render();}});
  // Capture on window so these keys beat the matrix's own Enter handler on the input.
  window.addEventListener('keydown',function(e){
    if(e.target!==input||panel.hidden)return;
    if(e.key==='ArrowDown'||e.key==='ArrowUp'){
      e.preventDefault();e.stopPropagation();
      sel=e.key==='ArrowDown'?Math.min(sel+1,items.length-1):Math.max(sel-1,0);mark();
    }else if(e.key==='Enter'&&items[sel]){
      e.preventDefault();e.stopPropagation();act('mx',items[sel]);
    }else if(e.key==='Escape'||e.key==='Tab'){close();}
  },true);
  panel.addEventListener('mousemove',function(e){
    var li=e.target.closest('.sp-item');
    if(li&&+li.dataset.i!==sel){sel=+li.dataset.i;mark();}
  });
  panel.addEventListener('mousedown',function(e){if(!e.target.closest('button'))e.preventDefault();});
  panel.addEventListener('click',function(e){
    var b=e.target.closest('[data-sp]'),li=e.target.closest('.sp-item');
    if(b){act(b.dataset.sp,items[sel]);return;}
    if(li){if(+li.dataset.i!==sel){sel=+li.dataset.i;mark();}else act('mx',items[sel]);}
  });
  document.addEventListener('mousedown',function(e){if(!panel.hidden&&!wrap.contains(e.target))close();});
  window.addEventListener('resize',function(){if(!panel.hidden)place();});
})();
"""

_NAV_ICON_PATHS = {
    "overview": '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
    "changes": '<path d="M7 4v16M3 8l4-4 4 4M17 20V4M13 16l4 4 4-4"/>',
    "sectors": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 12 18 6"/>',
    "matrix": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M3 15h18M9 4v16"/>',
    "backtest-results": '<path d="M3 3v18h18"/><path d="m7 14 3.5-4.5 3 2.5L20 7"/>',
    "profitability": '<path d="M8 21h8M12 17v4"/><path d="M7 4h10v5a5 5 0 0 1-10 0z"/><path d="M17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/>',
    "data-contract": '<path d="M12 3 4 6v6c0 4.5 3.4 8 8 9 4.6-1 8-4.5 8-9V6z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
}


def _topbar_nav_html() -> str:
    """Section tabs for the topbar dock. Phones show the icon and the short label."""
    tabs = [
        ("overview", "Overview", "Overview", ""),
        ("changes", "Changes", "Changes", ""),
        ("sectors", "Sector Radar", "Sectors", ""),
        ("matrix", "RSI Matrix", "Matrix", ""),
        ("backtest-results", "Backtest Results", "Backtest", ' data-backtest-tab="true"'),
        ("profitability", "Profitability", "Profit", ' data-profit-tab="true"'),
        ("data-contract", "Data Quality", "Quality", ' data-contract-tab="true"'),
    ]
    links = []
    for i, (target, label, short, attrs) in enumerate(tabs):
        icon = (
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{_NAV_ICON_PATHS[target]}</svg>'
        )
        active = " active" if i == 0 else ""
        links.append(
            f'<a href="#{target}" class="v2nav-link{active}"{attrs}>{icon}'
            f'<span class="nl-l">{label}</span><span class="nl-s" aria-hidden="true">{short}</span></a>'
        )
    return '<nav class="v2nav" aria-label="Sections">' + "".join(links) + "</nav>"


# ==============================================================
# RISKZONE — matrix cell (risk/metric.py); its menu reuses the DD Zone button styles
# ==============================================================
# RiskD1 and RiskW1 (risk/metric.py): one color per band of 0.1, lowest risk first, as (color, fill, border).
# Green grows stronger as risk falls, neutral is blue, then yellow, amber, orange and red as risk rises.
RISK_PALETTE = (
    ("#00e676", 26, 72), ("#1fd17a", 21, 58), ("#3ec98a", 16, 46), ("#6dca9f", 12, 38), ("#97d2b8", 10, 32),
    ("#6fa8ff", 13, 40), ("#f2d24b", 12, 36), ("#f7a531", 15, 42), ("#fb7a2c", 19, 52), ("#f24a4a", 25, 68),
)
RISKZONE_CSS = r"""
/* RiskD1 and RiskW1 columns: 9th and 10th, last of the Risk group (after Zone); DD Chart through Volume
   shift by two. The pill is the DD 5Y pill (.dd-pill) in its band's color; the popup is appended to <body>. */
body.fm .t-assets{min-width:1520px!important}
#matrix .risk-set+.risk-set{margin-top:14px}
#matrix .risk-set h4{display:flex;justify-content:space-between;align-items:baseline;margin:0 0 8px;font:800 .74rem var(--mono);letter-spacing:.08em;color:#ffd2b5}
#matrix .risk-set h4 small{font:500 .72rem var(--font);letter-spacing:0;color:var(--rm-dim)}
.research-v2.profile-field-v3 .risk-set.has-selection .fbtn.is-muted{opacity:.34;filter:saturate(.55)}
.research-v2.profile-field-v3 .risk-set.has-selection .fbtn.is-muted:hover{opacity:.72;filter:saturate(.9)}
.research-v2 .col-risk{white-space:nowrap;text-align:center}
.research-v2 .dd-pill.risk-pill{cursor:pointer;margin:0;line-height:inherit;-webkit-appearance:none;appearance:none;
  color:var(--rc);background:color-mix(in srgb,var(--rc) var(--rf),transparent);
  border:1px solid color-mix(in srgb,var(--rc) var(--rb),transparent);transition:border-color .12s,box-shadow .12s}
.research-v2 .dd-pill.risk-pill:hover,.research-v2 .dd-pill.risk-pill[aria-expanded="true"]{
  border-color:var(--rc);box-shadow:0 0 0 1px color-mix(in srgb,var(--rc) 35%,transparent)}
body.fm.theme-light .t-assets .dd-pill.risk-pill{background:color-mix(in srgb,var(--rc) var(--rf),transparent)!important}
.rz-pop{position:fixed;z-index:4000;left:0;top:0;width:248px;max-width:calc(100vw - 16px);border-radius:12px;overflow:hidden;
  background:#0c151f;border:1px solid color-mix(in srgb,var(--rc) 60%,#1e2b38);box-shadow:0 18px 42px rgba(0,0,0,.6);
  font-family:var(--font);color:#d3dde6;opacity:0;visibility:hidden;transform:translateY(4px);pointer-events:none;
  transition:opacity .12s,transform .12s,visibility 0s .12s}
.rz-pop.on{opacity:1;visibility:visible;transform:none;transition:opacity .12s,transform .12s}
.rz-pop.pin{pointer-events:auto}
.rz-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 12px 9px;color:#061016;
  background:linear-gradient(135deg,var(--rc),color-mix(in srgb,var(--rc) 78%,#0c151f))}
.rz-head small{display:block;font:800 .66rem var(--mono);letter-spacing:.12em;text-transform:uppercase;opacity:.72}
.rz-head strong{display:block;font-size:1.04rem;font-weight:800;line-height:1.2}
.rz-head b{font:800 1.5rem var(--mono);line-height:1;font-variant-numeric:tabular-nums}
.rz-meta{padding:7px 12px 3px;font-size:.7rem;color:#8193a5}
.rz-lad{list-style:none;margin:0;padding:3px 8px 6px}
.rz-lad li{display:grid;grid-template-columns:8px 1fr auto;align-items:center;gap:9px;padding:2px 6px;border-radius:6px;border:1px solid transparent}
.rz-lad i{width:8px;height:13px;border-radius:2px;background:var(--lc)}
.rz-lad span{font:700 .76rem var(--mono);color:#8193a5}
.rz-lad b{font:700 .86rem var(--mono);color:#e6edf3;text-align:right;font-variant-numeric:tabular-nums}
.rz-lad li.in{background:color-mix(in srgb,var(--rc) 9%,transparent)}
.rz-lad li.now{margin:3px 0;padding:5px 6px;background:color-mix(in srgb,var(--rc) 20%,#0c151f);border-color:var(--rc)}
.rz-lad li.now span{color:#fff;font-family:var(--font);font-weight:800}
.rz-lad li.now b{color:var(--rc);font-size:.92rem}
.rz-foot{padding:6px 12px 9px;border-top:1px solid #1b2733;font-size:.68rem;line-height:1.35;color:#6b7d90}
""" + "".join(f".research-v2 .rz-{band}{{--rc:{color};--rf:{fill}%;--rb:{border}%}}\n"
              for band, (color, fill, border) in enumerate(RISK_PALETTE))

# RiskD1/RiskW1 popup: hover (mouse) or focus shows it; a click or tap pins it, instead of expanding the row.
RISKZONE_SCRIPT = r"""
(function(){
  const NAMES = __NAMES__, COLORS = __COLORS__;
  const pills = document.querySelectorAll('.risk-pill');
  if(!pills.length) return;
  const pop = document.createElement('div');
  pop.className = 'rz-pop'; pop.id = 'rzPop'; pop.setAttribute('role', 'tooltip');
  document.body.appendChild(pop);
  let cur = null, pinned = false;
  const esc = v => String(v).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  function fill(btn){
    const d = btn.dataset, s = parseFloat(d.s), z = +d.z, lv = d.lv.split('|');
    const badge = btn.closest('tr') && btn.closest('tr').querySelector('.tk-badge');
    let rows = '';
    // Levels from 1.0 down to 0.0; today's close sits inside its band, between the band's two levels.
    for(let j = 10; j >= 0; j--){
      if(j === z) rows += '<li class="now" style="--lc:' + COLORS[z] + '"><i></i><span>Today · ' + s.toFixed(2) +
        '</span><b>' + esc(d.p) + '</b></li>';
      rows += '<li' + (j === z || j === z + 1 ? ' class="in"' : '') + ' style="--lc:' + COLORS[Math.min(9, j)] +
        '"><i></i><span>' + (j / 10).toFixed(1) + '</span><b>' + esc(lv[j]) + '</b></li>';
    }
    pop.style.setProperty('--rc', COLORS[z]);
    const weekly = d.tf === 'W1';
    pop.innerHTML = '<div class="rz-head"><div><small>Risk' + (weekly ? 'W1' : 'D1') + (badge ? ' · ' + esc(badge.textContent.trim()) : '') +
      '</small><strong>' + esc(NAMES[z]) + '</strong></div><b>' + s.toFixed(3) + '</b></div>' +
      '<div class="rz-meta">' + (+d.n).toLocaleString('en-US') + (weekly ? ' weekly' : ' daily') + ' closes since ' + esc(d.from) +
      ' · SMA ' + esc(d.ma) + (weekly ? ' weeks' : ' days') + '</div>' +
      '<ul class="rz-lad">' + rows + '</ul>' +
      '<div class="rz-foot">Price at each risk level with the current SMA and extremes. Not a forecast.</div>';
  }
  function place(btn){
    const r = btn.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight, m = 8;
    const x = Math.max(m, Math.min(r.left + r.width / 2 - w / 2, innerWidth - w - m));
    let y = r.bottom + 8;
    if(y + h > innerHeight - m) y = r.top - h - 8;
    if(y < m) y = Math.max(m, innerHeight - h - m);
    pop.style.left = x + 'px'; pop.style.top = y + 'px';
  }
  function show(btn, pin){
    if(cur && cur !== btn){ cur.removeAttribute('aria-describedby'); cur.setAttribute('aria-expanded', 'false'); }
    cur = btn; pinned = !!pin;
    fill(btn);
    pop.classList.add('on'); pop.classList.toggle('pin', pinned);
    place(btn);
    btn.setAttribute('aria-describedby', 'rzPop'); btn.setAttribute('aria-expanded', String(pinned));
  }
  function hide(){
    if(!cur) return;
    pop.classList.remove('on', 'pin');
    cur.removeAttribute('aria-describedby'); cur.setAttribute('aria-expanded', 'false');
    cur = null; pinned = false;
  }
  pills.forEach(btn => {
    btn.setAttribute('aria-expanded', 'false');
    btn.addEventListener('pointerenter', e => { if(e.pointerType === 'mouse' && !pinned) show(btn, false); });
    btn.addEventListener('pointerleave', e => { if(e.pointerType === 'mouse' && !pinned && cur === btn) hide(); });
    btn.addEventListener('focus', () => { if(!pinned) show(btn, false); });
    btn.addEventListener('blur', () => { if(!pinned && cur === btn) hide(); });
  });
  // Capture phase: the pill toggles its popup and never reaches the row's expand handler.
  document.addEventListener('click', e => {
    const btn = e.target.closest && e.target.closest('.risk-pill');
    if(btn){ e.stopPropagation(); e.preventDefault(); if(pinned && cur === btn) hide(); else show(btn, true); return; }
    if(pinned && !(e.target.closest && e.target.closest('.rz-pop'))) hide();
  }, true);
  document.addEventListener('keydown', e => {
    const a = document.activeElement;
    if((e.key === 'Enter' || e.key === ' ') && a && a.classList && a.classList.contains('risk-pill')){
      e.preventDefault(); e.stopPropagation();
      if(pinned && cur === a) hide(); else show(a, true);
    } else if(e.key === 'Escape' && cur){ e.stopPropagation(); hide(); }
  }, true);
  // Capture: the matrix's own horizontal scroll moves the pill too.
  window.addEventListener('scroll', () => { if(cur) hide(); }, true);
  window.addEventListener('resize', () => { if(cur) hide(); });
})();
""".replace("__NAMES__", json.dumps(list(RISK_BANDS))).replace(
    "__COLORS__", json.dumps([color for color, _, _ in RISK_PALETTE]))


# ==============================================================
# FUNDAMENTALS — matrix cell, details dialog (rendered client-side from FUND_DATA)
# ==============================================================
FUNDAMENTALS_CSS = r"""
/* Fundamentals column: 16th, first of the Strategy group (before Priority); Priority, Signal and Volume shift by one */
.research-v2.profile-field-v3 .t-assets th:nth-child(16),
.research-v2.profile-field-v3 .t-assets td:nth-child(16){width:124px;text-align:center}
.research-v2.profile-field-v3 .t-assets th:nth-child(17),
.research-v2.profile-field-v3 .t-assets td:nth-child(17){width:110px;text-align:center}
.research-v2.profile-field-v3 .t-assets th:nth-child(18),
.research-v2.profile-field-v3 .t-assets td:nth-child(18),
.research-v2.profile-field-v3 .t-assets th:nth-child(19),
.research-v2.profile-field-v3 .t-assets td:nth-child(19){width:105px;text-align:center}
.research-v2.profile-field-v3 .t-assets{min-width:1734px}
body.fm .t-assets{min-width:1360px!important}
.research-v2 .col-fund{white-space:nowrap}
.research-v2 .fund-btn{display:inline-flex;align-items:center;gap:5px;max-width:100%;padding:3px 7px;cursor:pointer;
  border:1px solid color-mix(in srgb,var(--fq) 40%,transparent);border-radius:7px;
  background:color-mix(in srgb,var(--fq) 11%,transparent);color:inherit;font:inherit;line-height:1}
.research-v2 .fund-btn:hover{background:color-mix(in srgb,var(--fq) 22%,transparent);border-color:var(--fq)}
.research-v2 .fund-btn:focus-visible{outline:2px solid var(--rm-cyan);outline-offset:1px}
.research-v2 .fund-r5{--fq:#2ee6a6}.research-v2 .fund-r4{--fq:#6fd3a8}.research-v2 .fund-r3{--fq:#7aa2ff}
.research-v2 .fund-r2{--fq:#f0a35e}.research-v2 .fund-r1{--fq:#ff6472}.research-v2 .fund-na{--fq:#8597b0}
.research-v2 .fund-stars{letter-spacing:0;font:12.5px "Segoe UI Symbol",sans-serif;color:var(--fq)}
.research-v2 .fund-stars .unfilled{color:var(--rm-dim);opacity:.45}
.research-v2.theme-light .fund-r5,.research-v2.theme-light .fund-r4{--fq:#087f5b}
.research-v2.theme-light .fund-r3{--fq:#1d4ed8}.research-v2.theme-light .fund-r2{--fq:#c2410c}.research-v2.theme-light .fund-r1{--fq:#c92a2a}
.research-v2 .fund-na{font:700 .72rem var(--mono);color:var(--rm-muted)}
body.fm .filter-strip .fund-filter .fbtn{--mx-rgb:233,185,73}
.research-v2.profile-field-v3 .fund-dq{grid-column:1/-1}
.research-v2.profile-field-v3 .fund-dq dl{grid-template-columns:repeat(6,auto 1fr)}
.research-v2.profile-field-v3 .fund-dq-warn{color:#ffcd62!important}
.research-v2.profile-field-v3 .fund-dq-list{margin-top:12px;font-size:.74rem;color:var(--rm-muted)}
.research-v2.profile-field-v3 .fund-dq-list summary{cursor:pointer;color:var(--rm-text);font-weight:700}
.research-v2.profile-field-v3 .fund-dq-list ul{margin:8px 0 0;padding-left:0;list-style:none;display:grid;gap:5px;max-height:320px;overflow:auto}
@media(max-width:900px){.research-v2.profile-field-v3 .fund-dq dl{grid-template-columns:auto 1fr}}

/* Details dialog */
.fund-modal{
  --fd-line:rgba(155,187,216,.13);--fd-text:#e8edf5;--fd-muted:#a8b7ca;--fd-dim:#8597b0;--fd-gold:#e9b949;
  --fd-red:#ff6472;--fd-green:#2ee6a6;--fd-cyan:#26d0e8;--fd-blue:#7aa2ff;--fd-yellow:#ffca46;
  margin:auto;inset:0;position:fixed;width:min(1080px,96vw);max-width:none;max-height:94vh;max-height:94dvh;padding:0;
  border:0;border-radius:17px;background:#070d14;color:var(--fd-text);overflow:auto;overscroll-behavior:contain;
  font-family:Inter,"Segoe UI",sans-serif;scrollbar-width:thin;scrollbar-color:#32414d transparent
}
body:has(.fund-modal[open]){overflow:hidden}
.fund-modal::backdrop{background:rgba(4,7,11,.66);backdrop-filter:blur(4px)}
.fd-card{border:1px solid #94a3b82b;border-radius:16px;overflow:hidden}
.fd-head{display:flex;align-items:flex-start;gap:12px;padding:16px 20px;border-bottom:1px solid var(--fd-line);background:#080e16}
.fd-title{flex:1;min-width:0;display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px}
.fd-kicker{flex-basis:100%;font:800 .67rem/1.3 var(--mono);color:var(--fd-gold);text-transform:uppercase;letter-spacing:.13em}
.fd-title .nm{font-size:1.36rem;font-weight:800;letter-spacing:-.04em;color:#fff}
.fd-title .tk{font:700 .72rem var(--mono);border-radius:6px;padding:4px 8px;color:var(--fd-gold);background:#e9b94918}
.fd-title .md{font-size:.8rem;color:var(--fd-muted)}
.fd-x{flex:none;width:34px;height:34px;cursor:pointer;border:1px solid var(--fd-line);border-radius:9px;background:transparent;color:var(--fd-muted);font-size:1.2rem}
.fd-x:hover{color:#fff;border-color:var(--fd-red)}
.fd-body{display:grid;gap:12px;padding:14px 20px 18px}
.fd-top{display:grid;grid-template-columns:minmax(220px,280px) minmax(0,1fr);gap:12px}
.fd-box{border:1px solid var(--fd-line);border-radius:13px;padding:13px 15px;background:#ffffff03;min-width:0}
.fd-box h4{margin:0 0 9px;font:800 .7rem/1.3 var(--mono);text-transform:uppercase;letter-spacing:.11em;color:#94a6bd}
.fd-rating .stars{font:30px/1.1 "Segoe UI Symbol",sans-serif;letter-spacing:2px;color:var(--fd-gold)}
.fd-rating .stars span{color:#53647a}
.fd-rating .disp{margin-top:6px;font-size:1rem;font-weight:800}
.fd-rating p,.fd-box p{margin:7px 0 0;font-size:.8rem;line-height:1.5;color:var(--fd-muted)}
.fd-chip{display:inline-block;padding:3px 8px;border-radius:999px;font:800 .66rem var(--mono);text-transform:uppercase;letter-spacing:.04em;border:1px solid}
.fd-chip.high{color:var(--fd-green);border-color:#2ee6a655;background:#2ee6a612}
.fd-chip.medium{color:var(--fd-yellow);border-color:#ffca4655;background:#ffca4612}
.fd-chip.low{color:var(--fd-red);border-color:#ff647255;background:#ff647212}
.fd-chip.risk{color:var(--fd-red);border-color:#ff647255}
.fd-chip.data{color:var(--fd-blue);border-color:#7aa2ff55}
.fd-chip.history{color:var(--fd-yellow);border-color:#ffca4655}
.fd-age{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px}
.fd-age div{border:1px solid var(--fd-line);border-radius:9px;padding:8px 11px}
.fd-age small{display:block;font-size:.72rem;color:var(--fd-dim);font-weight:700}
.fd-age b{display:block;margin-top:3px;font:800 .9rem var(--mono);letter-spacing:-.02em}
.fd-age em{display:block;margin-top:2px;font-style:normal;font-size:.72rem;color:var(--fd-muted)}
.fd-age .warn b{color:var(--fd-yellow)}
.fd-list{margin:0;padding:0;list-style:none;display:grid;gap:7px}
.fd-list li{font-size:.8rem;line-height:1.5;color:#c9d4e2;display:flex;gap:8px;align-items:baseline}
.fd-dims{display:grid;gap:8px}
.fd-dim{display:grid;grid-template-columns:150px minmax(0,1fr) 92px;gap:10px;align-items:center;font-size:.8rem}
.fd-bar{position:relative;height:9px;border-radius:6px;background:#ffffff0d;overflow:hidden}
.fd-bar i{position:absolute;inset:0 auto 0 0;border-radius:6px}
.fd-bar i.inf{background:var(--fd-gold)}
.fd-bar i.sup{background:repeating-linear-gradient(135deg,#e9b94955 0 4px,#e9b94922 4px 8px)}
.fd-dim span:last-child{font-family:var(--mono);text-align:right;color:var(--fd-muted)}
.fd-table-wrap{overflow:auto}
.fd-table{width:100%;border-collapse:collapse;font-size:.8rem;min-width:760px}
.fd-table th{text-align:left;font-size:.72rem;color:var(--fd-dim);font-weight:800;padding:7px 8px;border-bottom:1px solid var(--fd-line)}
.fd-table td{padding:8px;border-bottom:1px solid #88bbdd10;vertical-align:top}
.fd-table td.v{font-family:var(--mono);font-weight:700;white-space:nowrap}
.fd-table td.b{color:var(--fd-muted);font-size:.74rem;line-height:1.4}
.fd-table details{margin-top:5px;overflow-wrap:anywhere}
.fd-table summary{cursor:pointer;color:var(--fd-cyan)}
.fd-table .fd-kv{margin:6px 0;font-size:inherit}
.fd-table .dim-row td{color:var(--fd-gold);font:800 .7rem var(--mono);text-transform:uppercase;letter-spacing:.08em;padding-top:12px}
.fd-st{display:inline-block;margin-left:6px;padding:2px 6px;border-radius:5px;font:700 .64rem var(--mono);border:1px solid}
.fd-st.gap{color:var(--fd-red);border-color:#ff647255}
.fd-st.interval{color:var(--fd-blue);border-color:#7aa2ff55}
.fd-st.inapplicable{color:var(--fd-dim);border-color:#8597b055}
.fd-st.proxy,.fd-st.carried{color:var(--fd-yellow);border-color:#ffca4655}
.fd-note{border-radius:9px;padding:8px 11px;font-size:.78rem;line-height:1.5;color:#c4cfdc;border:1px solid var(--fd-line)}
.fd-note b{font:800 .66rem var(--mono);text-transform:uppercase;letter-spacing:.06em;margin-right:6px}
.fd-note.proxy,.fd-note.carry_forward{border-color:#ffca4640;background:#ffca460a}.fd-note.proxy b,.fd-note.carry_forward b{color:var(--fd-yellow)}
.fd-note.gap{border-color:#ff647238;background:#ff64720a}.fd-note.gap b{color:var(--fd-red)}
.fd-note.bound,.fd-note.derived{border-color:#7aa2ff38}.fd-note.bound b,.fd-note.derived b{color:var(--fd-blue)}
.fd-note.model,.fd-note.regulatory,.fd-note.history,.fd-note.data{border-color:#26d0e830}.fd-note.model b,.fd-note.regulatory b,.fd-note.history b,.fd-note.data b{color:var(--fd-cyan)}
.fd-notes{display:grid;gap:7px}
.fd-kv{display:grid;grid-template-columns:auto 1fr;gap:5px 14px;font-size:.8rem}
.fd-kv dt{color:var(--fd-dim);font-weight:700}.fd-kv dd{margin:0;font-family:var(--mono);overflow-wrap:anywhere}
.fd-banner{border-radius:10px;padding:10px 13px;font-size:.8rem;border:1px solid #ff647255;background:#ff64720d;color:#ffd0d5}
.fd-link{cursor:pointer;border:0;background:none;color:var(--fd-cyan);font:inherit;text-decoration:underline;padding:0}
.fd-foot{padding:11px 20px 15px;border-top:1px solid var(--fd-line);font-size:.74rem;line-height:1.55;color:var(--fd-dim)}
@media(max-width:760px){
  .fd-top{grid-template-columns:1fr}
  .fd-dim{grid-template-columns:110px minmax(0,1fr) 78px}
  .fd-head,.fd-body,.fd-foot{padding-left:13px;padding-right:13px}
}
"""

FUNDAMENTALS_SCRIPT = r"""
(function(){
  "use strict";
  var F=window.FUND_DATA;
  if(!F||!F.c)return;
  var C=F.c,M=F.meta||{},IM=M.indicator_meta||{};
  var esc=function(v){return String(v==null?'':v).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];});};
  var STATUS={determined:'Determined',limited:'Data-limited',indeterminate:'Indeterminate',na:'Not rated'};
  var KIND={risk:'Risk',data:'Data',history:'History',requirement:'Requirement'};
  var NOTE={carry_forward:'Annual balance in TTM',proxy:'Proxy',gap:'Gap',bound:'Bound',derived:'Derived',model:'Model',
    regulatory:'Regulatory',history:'History',data:'Data'};
  var STATE={gap:'gap',interval:'interval',inapplicable:'not applicable',proxy:'proxy',carried:'annual balance in TTM'};

  function num(v,unit){
    if(v===null||v===undefined)return '—';
    if(v==='inf')return unit==='pct'?'+∞':'∞';
    if(v==='-inf')return '−∞';
    if(v==='inapplicable')return 'n/a';
    var n=+v;if(!isFinite(n))return esc(v);
    if(unit==='pct')return (n*100).toFixed(1)+'%';
    if(unit==='pp')return (n>=0?'+':'')+(n*100).toFixed(2)+' pp';
    if(unit==='x')return n.toFixed(2)+'x';
    if(unit==='yr')return n.toFixed(1)+' yr';
    return n.toFixed(2);
  }
  function value(ind,unit){
    var v=ind.value;
    if(v&&typeof v==='object'){
      var r=v.refinancing,w=v.runway;
      return 'Refinancing '+(r==='inf'?'∞ (no short-term debt)':num(r,'x'))+
        '<br>Runway '+(w==null?'—':w==='inf'?'no cash burn':num(w,'yr'));
    }
    return num(v,unit);
  }
  function pts(p){
    if(!p)return '—';
    var a=p[0],b=p[1];
    if(a==null&&b==null)return '—';
    if(a!=null&&b!=null&&a>b)return 'Invalid bounds in source';
    if(a==null)return '0–'+Math.round(b);
    return a===b?String(Math.round(a*10)/10):(Math.round(a*10)/10)+'–'+(Math.round(b*10)/10);
  }
  function stars(r){return '★'.repeat(r)+'<span>'+'★'.repeat(5-r)+'</span>';}
  function months(m){return m==null?'':m===1?'1 month ago':m+' months ago';}
  function explain(c){
    var r=c.rating,top=c.rating_max||r;
    if(c.lookthrough)return 'Inherited from the main investee, subject to the holding’s own leverage ceiling.';
    if(c.status==='determined')return 'Determined: no missing input can change this rating.';
    if(c.status==='limited')return 'Data-limited: the conservative '+r+'★ is shown and used by filters and sorting. '+
      'With the missing data at its best possible value the rating would be '+top+'★.';
    if(c.status==='indeterminate')return 'Indeterminate: missing data alone spans '+r+'–'+top+'★. The conservative '+r+'★ is used by filters.';
    return '';
  }
  function ttmText(c){
    var t=c.ttm||{};
    if(t.required==null)return ['Not disclosed','This export does not identify the trailing period.'];
    if(!t.required)return ['Not used','Latest quarterly data not newer than the fiscal year, annual filer or annual-only model'];
    if(t.available&&t.q_end)return ['To '+t.q_end,'Available trailing period; see the basis of each indicator.'];
    if(t.available)return ['End date not disclosed','A TTM is available, but this export does not identify its end date.'];
    return ['Missing','Required but not available: worst/best case interval'];
  }
  function tagsFor(ind){
    var t=new Set(ind.tags||[]);
    if(ind.state&&ind.state!=='observed')t.add(ind.state);
    return [...t].map(function(s){return '<span class="fd-st '+esc(s)+'">'+esc(STATE[s]||s)+'</span>';}).join('');
  }
  function basisFor(c,ind,version){
    if(version==='1.2'&&c.n_years>0&&c.n_years<6&&/^Blend of .* \+ last 3 years \+ /.test(ind.basis))
      return 'Short history · '+c.n_years+' fiscal years available. Formula components not itemized in v1.2.';
    return ind.basis||'Not disclosed';
  }
  function provenance(ind){
    var items=ind.provenance||[];
    if(!items.length)return '';
    return '<details><summary>Source evidence</summary>'+items.map(function(fact){
      return '<dl class="fd-kv">'+Object.entries(fact).filter(function(pair){return pair[1]!=null;}).map(function(pair){
        var v=pair[1];return '<dt>'+esc(pair[0].replace(/_/g,' '))+'</dt><dd>'+esc(typeof v==='object'?JSON.stringify(v):v)+'</dd>';
      }).join('')+'</dl>';
    }).join('')+'</details>';
  }

  function render(tk){
    var c=C[tk];if(!c)return '';
    var row=document.querySelector('tr.asset-row[data-ticker="'+tk.toLowerCase().replace(/"/g,'')+'"]');
    var name=c.name||(row?row.dataset.name:tk);
    var carry=c.carried_forward||{};
    var version=carry.methodology_version||c.methodology_version||M.methodology_version;
    var head='<div class="fd-head"><div class="fd-title"><span class="fd-kicker">Fundamentals · methodology v'+esc(version)+'</span>'+
      '<span class="nm">'+esc(name)+'</span><span class="tk">'+esc(tk)+'</span>'+
      (c.model_label?'<span class="md">'+esc(c.model_label)+(c.variant_label?' · '+esc(c.variant_label):'')+'</span>':'')+
      '</div><button type="button" class="fd-x" aria-label="Close">×</button></div>';
    var body='';
    if(c.carried_forward){
      body+='<div class="fd-banner">This record comes from the refresh of '+esc(String(c.carried_forward.from||'').slice(0,10))+
        '. The latest refresh could not rebuild this company ('+esc(c.carried_forward.reason||'')+'), so the last valid rating is kept.</div>';
    }
    if(c.status==='na'){
      body+='<div class="fd-box"><h4>Not rated</h4><p>'+esc(c.na_reason||'Insufficient information')+
        '.</p><p>Missing information is never treated as evidence of weakness: the company is left unrated until its filings allow an assessment.</p></div>';
    }else{
      var conf=(c.confidence||'').toLowerCase();
      var rating='<div class="fd-box fd-rating"><h4>Rating</h4><div class="stars">'+stars(c.rating)+'</div>'+
        '<div class="disp">'+esc(c.display||'')+'</div>'+
        '<p>'+esc(explain(c))+'</p>'+
        (c.score?'<p>'+(c.lookthrough?'Investee score ':'Score ')+(c.score[0]===c.score[1]?esc(c.score[0]):esc(c.score[0])+'–'+esc(c.score[1]))+' of 100'+
          (c.coverage!=null?' · data coverage '+Math.round(c.coverage*100)+'%':'')+'</p>':'')+
        '<p>Confidence <span class="fd-chip '+esc(conf)+'">'+esc(c.confidence||'—')+'</span></p>'+
        ((c.confidence_reasons||[]).length?'<ul class="fd-list">'+c.confidence_reasons.map(function(r){return '<li>· '+esc(r)+'</li>';}).join('')+'</ul>':'')+
        '</div>';
      var tt=ttmText(c);
      var age='<div class="fd-box"><h4>Data period and age</h4><div class="fd-age">'+
        (c.last_fy?'<div class="'+(c.stale?'warn':'')+'"><small>Latest fiscal year</small><b>'+esc(c.last_fy)+'</b><em>'+esc(months(c.fy_age_months))+(c.stale?' · older than 15 months':'')+'</em></div>':
          c.lookthrough?'<div><small>Holding fiscal year</small><b>Not disclosed</b><em>No separate holding FY date in this export; age unknown.</em></div>':'')+
        (c.model!=='holding_lookthrough'?'<div><small>Trailing 12 months (TTM)</small><b>'+esc(tt[0])+'</b><em>'+esc(tt[1])+'</em></div>':'')+
        (c.n_years?'<div><small>History used</small><b>'+esc(c.n_years)+' fiscal years</b><em>'+(c.short_history?'short history':'annual statements')+'</em></div>':'')+
        (c.capital?'<div><small>Regulatory capital</small><b>'+esc(c.capital.date||'—')+'</b><em>'+esc(c.capital.form||'data-base')+'</em></div>':'')+
        (c.net_capital?'<div><small>Net capital</small><b>'+esc(c.net_capital.date||'latest filing')+'</b><em>broker-dealer filing</em></div>':'')+
        '</div>';
      var lim=c.limiters||[];
      age+='<h4 style="margin-top:12px">What limits the rating</h4>'+(lim.length?'<ul class="fd-list">'+lim.map(function(l){
          return '<li><span class="fd-chip '+esc(l.kind)+'">'+esc(l.code==='requirements'?'Requirement':KIND[l.kind]||l.kind)+'</span><span>'+esc(l.reason||'')+(l.level?' (max '+esc(l.level)+'★)':'')+'</span></li>';
        }).join('')+'</ul>':c.lookthrough?'<p>Main investee rating and holding leverage ceiling; see below.</p>':'<p>No limiter is listed in this export.</p>')+'</div>';
      body+='<div class="fd-top">'+rating+age+'</div>';
      var funding=c.t4b||{};
      if(funding.alert){
        var message=funding.alert==='funding'
          ? 'Cumulative free cash flow was negative. Available cash covers '+num(funding.cash_runway,'yr')+
            ' at the recent after-capex deficit. Keeping that investment pace may require external financing.'
          : 'Insufficient data to assess financing needs. Missing evidence is not a sign of financial distress.';
        body+='<div class="fd-banner"><b>Funding assessment (T4b)</b> · '+message+' This is an advisory, not a rating limit.</div>';
      }
      if(c.lookthrough){
        var target=c.lookthrough_ticker,investee=C[target];
        var lev=lim.find(function(l){return l.code==='LEV';}),cap=c.holding_cap||(lev&&lev.level);
        body+='<div class="fd-box"><h4>Look-through holding</h4><p>Main investee: <b>'+esc(target||c.lookthrough)+'</b>. '+
          (cap?'Holding leverage ceiling: '+esc(cap)+'★.':'The holding’s own leverage can cap the inherited rating; a separate numeric ceiling is not reported.')+'</p>'+
          '<ul class="fd-list">'+(c.caps||[]).map(function(x){return '<li>· '+esc(x)+'</li>';}).join('')+'</ul>'+
          (investee&&Number.isInteger(investee.rating)?'<p><button type="button" class="fd-link" data-fund-open="'+esc(target)+'">Open '+esc(target)+' details</button></p>':
            '<p>No rated investee record in this matrix.</p>')+'</div>';
      }
      if((c.dimensions||[]).length){
        body+='<div class="fd-box"><h4>Dimensions (conservative score, hatched = best case with missing data)</h4><div class="fd-dims">'+
          c.dimensions.map(function(d){
            var a=+d.inf||0,b=d.sup==null?a:+d.sup;
            return '<div class="fd-dim"><span>'+esc(d.label)+' <small style="color:var(--fd-dim)">· weight '+esc(d.weight)+'</small></span>'+
              (a>b?'<span></span><span>Invalid bounds in source</span></div>':
              '<div class="fd-bar"><i class="sup" style="width:'+Math.max(0,Math.min(100,b))+'%"></i><i class="inf" style="width:'+Math.max(0,Math.min(100,a))+'%"></i></div>'+
              '<span>'+(a===b?a.toFixed(1):a.toFixed(1)+'–'+b.toFixed(1))+'</span></div>');
          }).join('')+'</div></div>';
      }
      if((c.indicators||[]).length){
        var dl={};(c.dimensions||[]).forEach(function(d){dl[d.key]=d.label;});
        var last='',rows='';
        c.indicators.forEach(function(i){
          var m=IM[i.key]||{label:i.key,unit:'ratio',desc:''};
          if(i.dim!==last){last=i.dim;rows+='<tr class="dim-row"><td colspan="5">'+esc(dl[i.dim]||i.dim)+'</td></tr>';}
          rows+='<tr><td><b>'+esc(m.label)+'</b>'+tagsFor(i)+'<br><span style="color:var(--fd-dim);font-size:.74rem">'+esc(m.desc)+'</span></td>'+
            '<td class="v">'+value(i,m.unit)+'</td><td class="v">'+pts(i.pts)+'</td><td class="v">'+esc(i.weight)+'</td><td class="b">'+esc(basisFor(c,i,version))+provenance(i)+'</td></tr>';
        });
        body+='<div class="fd-box"><h4>Indicators</h4><div class="fd-table-wrap"><table class="fd-table"><thead><tr><th>Indicator</th><th>Value</th>'+
          '<th>Points (0–100)</th><th>Weight</th><th>Period and source basis</th></tr></thead><tbody>'+rows+'</tbody></table></div>'+
          '<p>A gap scores 0 in the conservative score and 100 in the best case. Indicator labels come from the export. Company-wide notes do not identify which indicator used a proxy or an annual balance in the TTM.</p></div>';
      }
      if(c.capital){
        var k=c.capital;
        body+='<div class="fd-box"><h4>Regulatory capital (same entity, date and regime)</h4><dl class="fd-kv">'+
          '<dt>CET1 ratio</dt><dd>'+num(k.cet1,'pct')+'</dd><dt>Requirement</dt><dd>'+num(k.requirement,'pct')+(k.requirement_basis?' · '+esc(k.requirement_basis):'')+'</dd>'+
          '<dt>Buffer</dt><dd>'+num(k.buffer_pp,'pp')+'</dd><dt>Data-base</dt><dd>'+esc(k.date||'—')+'</dd>'+
          '<dt>Entity</dt><dd>'+esc(k.entity||'—')+'</dd><dt>Regime</dt><dd>'+esc(k.regime||'—')+'</dd>'+
          '<dt>Approach</dt><dd>'+esc(k.approach||'—')+'</dd><dt>Source</dt><dd>'+esc(k.source||'—')+'</dd></dl></div>';
      }
      if(c.net_capital){
        var n=c.net_capital;
        body+='<div class="fd-box"><h4>Broker-dealer net capital</h4><dl class="fd-kv"><dt>Coverage (binding entity)</dt><dd>'+num(n.coverage,'x')+'</dd>'+
          (n.binding_entity?'<dt>Binding entity</dt><dd>'+esc(n.binding_entity)+'</dd>':'')+(n.aggregate!=null?'<dt>Aggregate</dt><dd>'+num(n.aggregate,'x')+'</dd>':'')+
          (n.source?'<dt>Source</dt><dd>'+esc(n.source)+'</dd>':'')+'</dl></div>';
      }
      if((c.notes||[]).length){
        body+='<div class="fd-box"><h4>Data notes, proxies and limitations</h4><div class="fd-notes">'+c.notes.map(function(n){
          return '<div class="fd-note '+esc(n.kind)+'"><b>'+esc(NOTE[n.kind]||n.kind)+'</b>'+esc(n.text)+'</div>';
        }).join('')+'</div></div>';
      }
    }
    var foot='<div class="fd-foot">Fundamentals rate the financial quality of the company from filed statements and regulatory data only '+
      '(CVM, SEC EDGAR, BCB IF.data). No price, valuation or technical analysis, and independent of RSI signals, Setup Buy, Priority and drawdown zones. '+
      'Record methodology v'+esc(version)+' · export v'+esc(M.methodology_version)+(M.freeze_tag?' ('+esc(M.freeze_tag)+')':'')+
      ' · export built '+esc(String(M.built_at||'').slice(0,10))+' · export refreshed '+esc(String(M.refreshed_at||'').slice(0,10))+(M.data_view?' · '+esc(M.data_view):'')+'.</div>';
    return '<div class="fd-card">'+head+'<div class="fd-body">'+body+'</div>'+foot+'</div>';
  }

  var modal;
  function open(tk){
    if(!C[tk])return;
    if(!modal){
      modal=document.createElement('dialog');modal.className='fund-modal';
      document.body.appendChild(modal);
      modal.addEventListener('click',function(e){
        if(e.target===modal||e.target.closest('.fd-x')){modal.close();return;}
        var l=e.target.closest('[data-fund-open]');
        if(l)open(l.getAttribute('data-fund-open'));
      });
    }
    modal.setAttribute('aria-label','Fundamentals of '+tk);
    modal.innerHTML=render(tk);
    if(!modal.open)modal.showModal();
    modal.scrollTop=0;
  }
  window.openFundamentals=open;
  document.addEventListener('keydown',function(e){
    var el=document.activeElement;
    if((e.key==='Enter'||e.key===' ')&&el&&el.matches&&el.matches('.fund-btn[data-fund]')){
      e.preventDefault();e.stopPropagation();open(el.getAttribute('data-fund'));
    }
  },true);
  // Capture: beat the row-expand handler, like the drawdown and backtest icons.
  document.addEventListener('click',function(e){
    var b=e.target.closest&&e.target.closest('.fund-btn[data-fund],.dq-action[data-fund]');
    if(!b)return;
    e.stopPropagation();e.preventDefault();
    open(b.getAttribute('data-fund'));
  },true);
})();
"""


def _overview_donut_svg(parts) -> str:
    """Signal-allocation ring: parts is a list of (count, css color) in draw order."""
    r = 52
    circ = 2 * math.pi * r
    total = sum(count for count, _ in parts)
    drawn = [p for p in parts if p[0] > 0]
    gap = 2.2 if len(drawn) > 1 else 0.0
    rings = [f'<circle cx="60" cy="60" r="{r}" fill="none" stroke="rgba(148,170,200,.08)" stroke-width="10"/>']
    offset = 0.0
    for count, color in drawn:
        seg = circ * count / total
        length = max(seg - gap, 1.5)
        rings.append(
            f'<circle class="ovc-seg" style="--c:{color}" cx="60" cy="60" r="{r}" fill="none" stroke-width="10" '
            f'stroke-dasharray="{length:.2f} {circ - length:.2f}" stroke-dashoffset="{-offset:.2f}"/>'
        )
        offset += seg
    return f'<svg viewBox="0 0 120 120" aria-hidden="true">{"".join(rings)}</svg>'


def _overview_cockpit_html(total: int, ub: int, b: int, n: int, s: int, deltas) -> str:
    """Executive header: title block plus coverage donut and four signal tiles."""
    signals = [
        ("UltraBuy", ub, "Extreme asymmetry", "Ultra Buy", "var(--rm-green)", "46,230,166"),
        ("Buy", b, "Buy zone", "Buy", "#67d8b0", "103,216,176"),
        ("Neutral", n, "Neutral", "Neutral", "var(--rm-blue)", "122,162,255"),
        ("Sell", s, "Overbought", "Overbought", "var(--rm-red)", "255,100,114"),
    ]
    donut = _overview_donut_svg([(count, color) for _, count, _, _, color, _ in signals])
    donut_label = ", ".join(f"{name} {count}" for _, count, _, name, _, _ in signals)
    tiles = []
    for key, count, label, _, color, rgb in signals:
        pct = (count / total * 100) if total else 0
        tiles.append(
            f'<article class="ovc-tile" style="--ka:{color};--ka-rgb:{rgb}">'
            f'<div class="ovc-top"><div class="ovc-num">{count}</div><span class="ovc-share">{pct:.1f}%</span></div>'
            f'<div><div class="ovc-label">{label}</div>{_kpi_delta_html(key, deltas)}'
            f'<div class="ovc-bar"><i style="--w:{pct:.2f}%"></i></div></div></article>'
        )
    return f"""<section class="executive-board overview-cockpit" id="overview" aria-label="Executive summary">
  <div class="brief-copy">
    <div class="eyebrow">Multi-asset research desk</div>
    <h1>Institutional dashboard for momentum,<br> drawdowns, and risk zones.</h1>
    <p>Track weekly and monthly RSI, historical drawdowns, and returns across global indices, stocks, crypto, ETFs, commodities, and currencies.</p>
  </div>
  <div class="ovc-grid" aria-label="Key indicators">
    <article class="ovc-tile ovc-cov" style="--ka:var(--rm-cyan);--ka-rgb:38,208,232">
      <div class="ovc-donut" role="img" aria-label="Signal allocation: {donut_label}">{donut}<div class="ovc-donut-center"><div class="ovc-num">{total}</div><small>assets</small></div></div>
      <div><div class="ovc-label">Assets in coverage</div>{_kpi_delta_html("total", deltas)}</div>
    </article>
    {"".join(tiles)}
  </div>
</section>"""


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


def _dd_currency(setor: str, tk: str = "") -> str:
    if tk == "DXY":  # US Dollar Index: points, not a BRL price
        return "pts"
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


def _brazilian_adjustment_breaks(close: pd.Series) -> pd.Series:
    returns = close.pct_change()
    return returns[(returns >= 3.0) | (returns <= -0.95)].dropna()


def _trim_brazilian_adjustment_breaks(close: pd.Series, key: str) -> pd.Series:
    """Trim pre-adjustment artifacts from older Brazilian equity histories."""
    if len(close) < 3:
        return close

    breaks = _brazilian_adjustment_breaks(close)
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


# The Drawdown Map dates week i as start + 7 days * i, so its bars must sit on a regular grid of
# Monday-labelled weeks. Longer gaps in an anchored history are flagged for review.
_MAX_FILLED_WEEKS = 4
# A close unchanged for this many weeks in a row is a stale quote, not a market price.
_FROZEN_WEEKS = 26
_ZERO_VOLUME_FROZEN_WEEKS = 20
_DD_REVIEW_MIN_WEEKS = 8
_DD_REVIEW_FRACTION = 0.05


def _local_dates(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    index = pd.DatetimeIndex(index)
    return (index.tz_localize(None) if index.tz is not None else index).normalize()


def _week_labels(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    days = _local_dates(index)
    return days - pd.to_timedelta(days.weekday, unit="D")


def _weekly_bars_from_daily(daily: pd.DataFrame) -> pd.DataFrame:
    """Rebuild Monday weeks when Yahoo labels its weekly bars on another day."""
    daily = daily.set_axis(_local_dates(daily.index)).sort_index(kind="stable")
    agg = {k: v for k, v in (("Open", "first"), ("High", "max"), ("Low", "min"), ("Close", "last"),
                             ("Volume", "sum")) if k in daily.columns}
    return daily.resample("W-MON", label="left", closed="left").agg(agg).dropna(subset=["Close"])


def _dd_weekly_frame(close: pd.Series, key: str, setor: str, anos: int, min_points: int,
                     high: Optional[pd.Series] = None, low: Optional[pd.Series] = None,
                     open_: Optional[pd.Series] = None,
                     volume: Optional[pd.Series] = None,
                     anchor: Optional[str] = None) -> Tuple[Optional[pd.DataFrame], dict]:
    """Weekly bars of the drawdown payload, on a regular grid of Monday-labelled weeks.

    With a registered anchor, later gaps and price breaks are reported and the start stays fixed.
    Without an anchor, use the legacy trims to propose an initial start. Missing weeks carry the
    previous close on the chart grid and are marked so the study can skip them."""
    notes: dict = {}
    parts = {name: series.astype(float) for name, series in
             {"Close": close, "Open": open_, "High": high, "Low": low, "Volume": volume}.items()
             if series is not None}
    # Align by original date before checking for Monday collisions. OHLC columns
    # from a different feed (crypto highs/lows) do not create close observations.
    bars = pd.DataFrame({name: series for name, series in parts.items() if series.index.equals(close.index)})
    for name, series in parts.items():
        if name not in bars:
            mapped = series.set_axis(_week_labels(series.index))
            bars[name] = mapped[~mapped.index.duplicated(keep=False)].reindex(_week_labels(bars.index)).to_numpy()
    if not _local_dates(bars.index).is_monotonic_increasing:
        notes["out_of_order"] = True
    labels = _week_labels(bars.index)
    notes["relabelled"] = int((_local_dates(bars.index) != labels).sum())
    bars.index = labels
    invalid = ~np.isfinite(bars["Close"]) | (bars["Close"] <= 0)
    notes["invalid_close"] = int(invalid.sum())
    duplicate = bars.index.duplicated(keep=False)
    if duplicate.any():
        collisions = bars.loc[duplicate].groupby(level=0).nunique(dropna=False)
        conflicts = collisions.index[collisions.gt(1).any(axis=1)]
        notes["duplicate_weeks"] = len(collisions)
        notes["conflicting_weeks"] = len(conflicts)
        bars = bars.loc[~bars.index.isin(conflicts) & ~bars.index.duplicated(keep="first")]
    bars = bars.loc[np.isfinite(bars["Close"]) & (bars["Close"] > 0)].sort_index()
    if anchor is not None:
        start = pd.Timestamp(anchor)
        bars = bars.loc[start:]
        if bars.empty:
            notes["anchor_unavailable"] = anchor
            return None, notes
        if bars.index[0] != start:
            notes["anchor_shifted"] = anchor
    if len(bars) < min_points:
        return None, notes

    missing = (bars.index.to_series().diff().dt.days // 7 - 1).fillna(0).astype(int)
    long_holes = missing[missing > _MAX_FILLED_WEEKS]
    if not long_holes.empty:
        cut = long_holes.index[-1]
        gap = {"from": cut.strftime("%Y-%m-%d"), "weeks": int(long_holes.iloc[-1])}
        if anchor is not None:
            notes["long_gap"] = gap
        elif len(bars.loc[cut:]) >= min_points:
            notes["gap_trim"] = gap
            bars = bars.loc[cut:]

    if setor == "Brasil" and anchor is not None:
        breaks = _brazilian_adjustment_breaks(bars["Close"])
        if not breaks.empty:
            notes["new_break"] = breaks.index[-1].strftime("%Y-%m-%d")
    elif setor == "Brasil":
        start = bars.index[0]
        trimmed = _trim_brazilian_adjustment_breaks(bars["Close"], key)
        if trimmed.index[0] != start:
            notes["break_trim"] = True
            bars = bars.loc[trimmed.index[0]:]
        if len(bars) < min_points:
            return None, notes
    if anchor is None:
        cutoff = bars.index[-1] - pd.DateOffset(years=anos)
        recent = bars[bars.index >= cutoff]
        if len(recent) >= min_points:
            bars = recent

    grid = pd.date_range(bars.index[0], bars.index[-1], freq="7D")
    original = bars.index
    if len(grid) != len(bars):
        notes["filled"] = int(len(grid) - len(bars))
        bars = bars.reindex(grid)
        bars["Close"] = bars["Close"].ffill()
        if "Volume" in bars.columns:
            bars["Volume"] = bars["Volume"].fillna(0.0)
    bars["Filled"] = ~bars.index.isin(original)
    return bars, notes


def _longest_frozen_run(close: pd.Series, filled: Optional[pd.Series] = None) -> Tuple[int, Optional[pd.Timestamp]]:
    """Longest run of weeks with the same close as the week before, and the week that close first appeared.

    Weeks filled with the previous close are not counted as frozen."""
    values = close.to_numpy(dtype=float)
    same = values[1:] == values[:-1]
    if filled is not None:
        synthetic = filled.to_numpy(dtype=bool)
        same &= ~(synthetic[1:] | synthetic[:-1])
    best, best_start, run = 0, None, 0
    for i, flag in enumerate(same, start=1):
        run = run + 1 if flag else 0
        if run > best:
            best, best_start = run, close.index[i - run]
    return best, best_start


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


# Weeks at the start of a history in which the backtest opens no entry. Across 228
# assets (Dec 2026), a weekly RSI(14) started 52 weeks earlier sits 0.2 points from
# the settled value (99th percentile 1.3) and puts a week in the buy zone that the
# settled RSI leaves 3+ points out in 0.2% of zone weeks; at 26 weeks, 17.7%.
RSI_WARMUP_WEEKS = 52


# The levels of the backtest report's RiskD1 and RiskW1 menus (RISK_CUTS in BACKTEST_SCRIPT).
RISK_FILTER_CUTS = (0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1)
# The report Filter re-runs the backtest with these weekly RSI levels and monthly RSI caps (None: no cap), besides the
# asset's own rule (_entry_rule_runs).
ENTRY_RULE_WEEKLY = (25, 30, 35, 40)
ENTRY_RULE_MONTHLY = (None, 50, 45, 40)
# RiskW1: the same indicator on the weekly closes, with the same 374-bar SMA, as MT5 runs it on a W1
# chart: 374 weeks, about 7.2 years of history before the first score.
RISK_W1_MA = RISK_MA
# The report Filter's volume levels: the entry week's volume above every one of the previous 4 weekly candles
# (1 month), 8 (2 months) or 12 (3 months).
VOLUME_MONTHS = 3
VOLUME_WEEKS_PER_MONTH = 4
# The Ibovespa: its RiskD1 at each week close goes with its drawdown entry (``rks``), and the backtest
# report shows it at each fill of a Brazilian stock; its Filter's Ibov RiskD1 level reads it.
IBOV_KEY = "BVSP"


def _ibov_risk_lookup(start: str, path: Optional[list]) -> Optional[Callable[[str], Optional[float]]]:
    """The Ibovespa's RiskD1 at a grid week (``rks``: index i is ``start`` + 7·i), as the report reads it
    (ibovAt): the 4-decimal score, or None before its start, after its end or in a week without one."""
    if not path:
        return None
    first = date.fromisoformat(start)

    def at(day: str) -> Optional[float]:
        i = round((date.fromisoformat(day) - first).days / 7)
        item = path[i] if 0 <= i < len(path) else None
        return None if item is None else float(item[0])

    return at


def _risk_gate_open(score: Optional[float], cap: Optional[float]) -> bool:
    """Per-asset RiskD1 gate (``risk_d1`` in finance_stocks.py, like ``buy_mensal``): the score, on the two
    decimals the Risk columns show, at or below the cap. No cap always passes; a missing score never does."""
    if cap is None:
        return True
    return score is not None and math.isfinite(score) and float(f"{score:.2f}") <= cap


def _build_rsi_backtest(close: pd.Series, buy_threshold: int,
                        high: Optional[pd.Series] = None,
                        low: Optional[pd.Series] = None,
                        monthly_cap: Optional[int] = None,
                        risk_closes: Optional[pd.Series] = None,
                        risk_cap: Optional[float] = None,
                        ibov_risk_at: Optional[Callable[[str], Optional[float]]] = None,
                        volume: Optional[pd.Series] = None) -> dict:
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

    Each entry and scaled fill carries RiskD1 (``risk``: the score of the daily
    closes, _risk_closes, at its week's close) and RiskW1 (``risk_w``: the score
    of these weekly closes at that week). Where a combination of the report's
    RiskD1 and RiskW1 menus (and, for a Brazilian stock, ``ibov_risk_at``: the
    Ibovespa RiskD1 menu) keeps only some fills of an operation, ``rv`` holds
    that operation's results from the kept fills, keyed by them ("101":
    principal and second scale): their average price, every horizon from the
    last of them.

    ``vol_m`` (with ``volume``: the weekly volumes; NaN or 0 is a week without a candle) is how many months of
    weekly candles the entry week's volume beats: above every one of the previous 4 (1), 8 (2) or 12 (3)
    candles, or 0. It is absent without the entry week's volume or 4 earlier candles.

    ``monthly_cap`` (buy_mensal) and ``risk_cap`` (risk_d1) are per-asset gates:
    the entry zone also needs the in-progress monthly RSI, or RiskD1 at the
    week's close, at or below them.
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
    # In-progress monthly RSI at each week, rounded like the weekly one: shown
    # with every entry and used by the monthly gate.
    monthly_rounded = _monthly_rsi_at_week(close).map(
        lambda value: math.floor(float(value) + 0.5) if pd.notna(value) else math.nan
    )
    if monthly_cap is not None:
        # Per-asset monthly gate (buy_mensal): the entry zone also requires the
        # in-progress monthly RSI at or below the cap — the same rule the live
        # signal applies. NaN monthly (fewer than `window` monthly bars)
        # compares False, so no entry can happen there.
        in_buy_zone = in_buy_zone & (monthly_rounded <= int(monthly_cap))
    risk_at = _risk_lookup(risk_closes)
    week_risk = None
    if risk_cap is not None:
        # Per-asset RiskD1 gate (risk_d1): the entry zone also requires RiskD1 at the week's close, on two
        # decimals, at or below the cap: the rule _apply_risk_gate applies to the live signal. It reads the
        # 4-decimal value each fill stores (``risk``), so the report never shows a gated entry above the cap.
        # A week without a score (fewer than RISK_MA daily closes, or none in this run) blocks, like a
        # missing monthly RSI.
        def week_score(day) -> Optional[float]:
            value = risk_at(day.strftime("%Y-%m-%d")) if risk_at is not None else None
            return None if value is None else round(value, 4)

        week_risk = pd.Series([week_score(day) for day in close.index], index=close.index, dtype=object)
        in_buy_zone = in_buy_zone & week_risk.map(lambda value: _risk_gate_open(value, risk_cap)).astype(bool)
    entries_mask = in_buy_zone & ~in_buy_zone.shift(1, fill_value=False) & rounded.shift(1).notna()
    # The weekly RSI starts at the history's first week with no earlier data, so it
    # is still settling there (UNIP6 read 33 on 1995-10-30 against 59 with six more
    # months of quotes). No entry starts in the warm-up; a zone that began inside it
    # is not a new entry when the warm-up ends.
    entries_mask &= pd.Series(range(len(close)), index=close.index) >= RSI_WARMUP_WEEKS

    def rsi_at(series: pd.Series, day) -> Optional[int]:
        value = series.loc[pd.Timestamp(day)]
        return None if pd.isna(value) else int(value)

    # The last twelve weekly bars (the last one can be the week in progress): RSI at
    # each week's close and whether the week sat in the buy zone, for the matrix
    # row's 12-week signal strip.
    # With a RiskD1 gate, each week also carries its RiskD1 (None without a score).
    recent_weeks = [
        [pd.Timestamp(day).strftime("%Y-%m-%d"), rsi_at(rounded, day), rsi_at(monthly_rounded, day),
         int(bool(in_buy_zone.loc[day]))]
        + ([] if week_risk is None else [week_risk.loc[day]])
        for day in close.index[-12:]
    ]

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
    # RiskW1 at each week's close: the indicator on these weekly closes. It only uses earlier weeks,
    # so a week's value is what the RiskW1 column showed then.
    weekly = close.dropna()
    weekly = weekly[~weekly.index.duplicated(keep="last")].sort_index()
    weekly_risk = (
        pd.Series(risk_path(weekly.to_numpy(dtype=float), RISK_W1_MA)[0], index=weekly.index)
        if len(weekly) >= RISK_W1_MA else None
    )

    def weekly_risk_at(day: str) -> Optional[float]:
        if weekly_risk is None:
            return None
        value = weekly_risk.get(pd.Timestamp(day))
        return float(value) if value is not None and math.isfinite(value) else None

    def outcome(average_buy: float, horizon_entry_date: pd.Timestamp) -> dict:
        """Holding-period results of a set of fills: from their average price, every horizon
        starting at the last fill."""
        result = {
            "horizon_entry": horizon_entry_date.strftime("%Y-%m"),
            "horizon_entry_date": horizon_entry_date.strftime("%Y-%m-%d"),
            "weeks_observed": min(
                int((last_date - horizon_entry_date).days // 7), 520
            ),
        }
        for years in (1, 2, 3, 5, 10):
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
            result[f"max_return_{years}y"] = round(
                (peak_price / average_buy - 1.0) * 100.0, 1
            )
            result[f"peak_month_{years}y"] = peak_date.strftime("%Y-%m")
            trough_price = (
                min(average_buy, float(path_drawdown.min()))
                if not path_drawdown.empty else average_buy
            )
            result[f"mae_{years}y"] = round(
                (trough_price / average_buy - 1.0) * 100.0, 1
            )
            if complete and not path_close.empty:
                terminal_price = float(path_close.iloc[-1])
                terminal_date = pd.Timestamp(path_close.index[-1])
            else:
                terminal_price = float(close.iloc[-1])
                terminal_date = last_date
            result[f"return_{years}y"] = round(
                (terminal_price / average_buy - 1.0) * 100.0, 1
            )
            result[f"close_month_{years}y"] = terminal_date.strftime("%Y-%m")
            result[f"complete_{years}y"] = complete
        return result

    # Volume at entry: the weekly candles in order. A week without volume (NaN, or 0: no trade or none reported)
    # has no candle and is skipped, as on a chart.
    candle_of, candle_volumes = {}, []
    if volume is not None:
        for position, value in enumerate(volume.reindex(close.index).to_numpy(dtype=float)):
            if math.isfinite(value) and value > 0:
                candle_of[position] = len(candle_volumes)
                candle_volumes.append(value)

    def volume_months(day: pd.Timestamp) -> Optional[int]:
        k = candle_of.get(close.index.get_loc(day))
        if k is None or k < VOLUME_WEEKS_PER_MONTH:
            return None
        months = 0
        for m in range(1, VOLUME_MONTHS + 1):
            span = m * VOLUME_WEEKS_PER_MONTH
            if k < span or candle_volumes[k] <= max(candle_volumes[k - span:k]):
                break
            months = m
        return months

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
        for item in scale_entries:
            # Weekly and in-progress monthly RSI at the close of the scaled fill's week.
            item["rsi_w"] = rsi_at(rounded, item["entry_date"])
            item["rsi_m"] = rsi_at(monthly_rounded, item["entry_date"])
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
            # Weekly and in-progress monthly RSI at the entry week's close.
            "rsi_w": int(rounded.loc[entry_date]),
            "rsi_m": None if pd.isna(monthly_rounded.loc[entry_date]) else int(monthly_rounded.loc[entry_date]),
            "average_buy": _round_px(average_buy),
            "scale_count": len(scale_entries),
            "scale_entries": scale_entries,
            **outcome(average_buy, horizon_entry_date),
        }
        months = volume_months(entry_date)
        if months is not None:
            observation["vol_m"] = months
        # RiskD1 and RiskW1 at the close of each fill's week: the values the columns showed then.
        for item in [observation] + scale_entries:
            value = risk_at(item["entry_date"]) if risk_at is not None else None
            if value is not None:
                item["risk"] = round(value, 4)
                item["risk_z"] = risk_zone(value)
            value = weekly_risk_at(item["entry_date"])
            if value is not None:
                item["risk_w"] = round(value, 4)
                item["risk_wz"] = risk_zone(value)
        if scale_entries and (risk_at is not None or weekly_risk is not None or ibov_risk_at is not None):
            # Each menu level keeps the fills at or below it, on the two decimals the report shows,
            # and the menus combine. Where a combination keeps only some fills, the operation is
            # measured from those.
            dated = [(entry_date, entry_price, observation)] + [
                (pd.Timestamp(item["entry_date"]), float(item["buy"]), item) for item in scale_entries
            ]

            def level_sets(scores: list) -> set:
                # The fills each level of one menu keeps (All keeps every fill).
                return {tuple(cut is None or (score is not None and float(f"{score:.2f}") <= cut) for score in scores)
                        for cut in (None,) + RISK_FILTER_CUTS}

            menus = [level_sets([fill.get("risk") for _, _, fill in dated]),
                     level_sets([fill.get("risk_w") for _, _, fill in dated])]
            if ibov_risk_at is not None:
                menus.append(level_sets([ibov_risk_at(fill["entry_date"]) for _, _, fill in dated]))
            variants = {}
            for combo in itertools.product(*menus):
                kept = [all(flags) for flags in zip(*combo)]
                key = "".join("1" if flag else "0" for flag in kept)
                if all(kept) or not any(kept) or key in variants:
                    continue
                chosen = [(day, price) for (day, price, _), flag in zip(dated, kept) if flag]
                average = sum(price for _, price in chosen) / len(chosen)
                variants[key] = {
                    "average_buy": _round_px(average),
                    "scale_count": sum(kept[1:]),
                    **outcome(average, chosen[-1][0]),
                }
            if variants:
                observation["rv"] = dict(sorted(variants.items()))

        observations.append(observation)

    completed_counts = {}
    return_counts = {}
    average_returns = {}
    median_returns = {}
    average_maes = {}
    median_maes = {}
    for years in (1, 2, 3, 5, 10):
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
        "risk_cap": None if risk_cap is None else float(risk_cap),
        "warmup_weeks": RSI_WARMUP_WEEKS,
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
        "completed_10y": completed_counts[10],
        "return_count_1y": return_counts[1],
        "return_count_2y": return_counts[2],
        "return_count_3y": return_counts[3],
        "return_count_5y": return_counts[5],
        "return_count_10y": return_counts[10],
        "avg_return_1y": average_returns[1],
        "avg_return_2y": average_returns[2],
        "avg_return_3y": average_returns[3],
        "avg_return_5y": average_returns[5],
        "avg_return_10y": average_returns[10],
        "positive_count_1y": positive_count_1y,
        "positive_rate_1y": positive_rate_1y,
        "positive_count_2y": positive_count_2y,
        "positive_rate_2y": positive_rate_2y,
        "med_return_1y": median_returns[1],
        "med_return_2y": median_returns[2],
        "med_return_3y": median_returns[3],
        "med_return_5y": median_returns[5],
        "med_return_10y": median_returns[10],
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
        "recent_weeks": recent_weeks,
    }


def _cagr_span(value: float, title: str) -> str:
    """Signed, colored CAGR value for the matrix cells."""
    cls = "cagr-pos" if value > 0 else "cagr-neg" if value < 0 else "cagr-flat"
    return (f'<span class="cagr-value {cls}" title="{escape(title, quote=True)}">'
            f'{"+" if value > 0 else ""}{_format_percent(value)}</span>')


def _in_price_range(price: pd.Series, high: pd.Series, low: pd.Series) -> pd.Series:
    return (np.isfinite(price) & np.isfinite(high) & np.isfinite(low) & (price > 0) & (low > 0)
            & (high >= low) & (price >= low * (1 - 1e-6)) & (price <= high * (1 + 1e-6)))


def _dd_daily_weeks(daily: pd.DataFrame, asset: dict) -> pd.DataFrame:
    """First reported open and last close, with an offset from Monday for each session."""
    daily = daily.set_axis(_local_dates(daily.index)).sort_index(kind="stable")
    daily = daily.loc[~daily.index.duplicated(keep=False)].copy()
    for day, factor in (asset.get("ratio_breaks") or {}).items():
        price_columns = daily.columns.intersection(["Open", "High", "Low", "Close"])
        daily.loc[daily.index < pd.Timestamp(day), price_columns] *= float(factor)
    if asset.get("history_start"):
        daily = daily.loc[pd.Timestamp(asset["history_start"]):]
    days = daily.index
    daily = daily.reindex(columns=["Open", "High", "Low", "Close"])
    daily["Open"] = daily["Open"].where(_in_price_range(daily["Open"], daily["High"], daily["Low"]))
    daily["Offset"] = days.weekday
    daily.index = _week_labels(days)
    first = daily.loc[~daily.index.duplicated(keep="first"), ["Open", "Offset"]]
    actual = daily.loc[np.isfinite(daily["Close"]) & (daily["Close"] > 0)]
    last = actual.loc[~actual.index.duplicated(keep="last"), ["Close", "Offset"]]
    return first.rename(columns={"Offset": "OpenDay"}).join(last.rename(columns={"Offset": "CloseDay"}))


def _dd_week_opens(bars: pd.DataFrame, market24: bool, *, index_only: bool = False,
                   daily_weeks: Optional[pd.DataFrame] = None,
                   last_sessions: Optional[dict] = None,
                   weekly_open: bool = True, check_ohlc: bool = True) -> tuple[list, str, str, str, dict]:
    """Weekly execution candidates, types, session offsets and OHLC diagnostics."""
    prices = bars.reindex(columns=["Open", "High", "Low", "Close"])
    close = prices["Close"]
    observed = ~bars["Filled"]
    open_ok = _in_price_range(prices["Open"], prices["High"], prices["Low"])
    notes = {}
    if check_ohlc:
        close_ok = _in_price_range(close, prices["High"], prices["Low"])
        comparable = observed & (prices[["High", "Low"]].notna().any(axis=1) | prices["Open"].notna())
        invalid = comparable & (~close_ok | (prices["Open"].notna() & ~open_ok))
        notes["ohlc_compared"] = int(comparable.sum())
        notes["invalid_ohlc"] = int(invalid.sum())

    close_day = pd.Series(float("nan"), index=bars.index)
    if last_sessions:
        offsets = {pd.Timestamp(week): (pd.Timestamp(session) - pd.Timestamp(week)).days
                   for week, session in last_sessions.items()}
        close_day = close_day.index.to_series().map(offsets)
    day = pd.Series(float("nan"), index=bars.index)
    kind = pd.Series("C", index=bars.index, dtype=object)
    opening = pd.Series(float("nan"), index=bars.index)
    if market24:
        proxy = observed & observed.shift(1, fill_value=False)
        opening.loc[proxy] = close.shift(1).loc[proxy]
        kind.loc[proxy] = "P"
    else:
        if weekly_open:
            opening = prices["Open"].where(open_ok)
            kind.loc[opening.notna()] = "W"
        if daily_weeks is not None:
            daily = daily_weeks.reindex(bars.index)
            comparable = observed & daily["Close"].notna()
            same_basis = comparable & ((daily["Close"] / close - 1).abs() <= 0.001)
            preferred = same_basis & daily["Open"].notna()
            notes["daily_compared"] = int(comparable.sum())
            notes["daily_basis_mismatch"] = int((comparable & ~same_basis).sum())
            close_day.loc[same_basis] = daily.loc[same_basis, "CloseDay"]
            opening.loc[preferred] = daily.loc[preferred, "Open"]
            day.loc[preferred] = daily.loc[preferred, "OpenDay"]
            kind.loc[preferred] = "I" if index_only else "O"
    kind.loc[~observed] = "-"
    opening = opening.where(observed)

    def offsets(values: pd.Series) -> str:
        return "".join(str(int(v)) if pd.notna(v) and 0 <= v <= 6 else "-" for v in values.where(observed))

    return ([_round_px(v) if pd.notna(v) else None for v in opening], "".join(kind),
            offsets(day), offsets(close_day), notes)


def _complete_weeks(index: pd.DatetimeIndex, market24: bool, today: Optional[date] = None) -> int:
    """Number of leading weeks that have closed by ``today`` (UTC date of this run).

    A Monday-labelled week closes on Friday, or on Sunday where trading never stops; the
    week in progress stays out of the Results until it closes."""
    today = today or datetime.now(timezone.utc).date()
    days = 7 if market24 else 5
    limit = pd.Timestamp(today) - pd.Timedelta(days=days)
    return int((index <= limit).sum())


def _dd_quality(bars: pd.DataFrame, notes: dict, data_issue: Optional[str]) -> list:
    """Data-quality notes for one drawdown history: critical ones distort its percentiles and Results."""
    out = []
    if data_issue:
        out.append({"code": "SCALE_BREAK", "level": "critical", "text": str(data_issue)})
    if notes.get("historical_sources"):
        out.append({"code": "ARCHIVE_PROVENANCE", "level": "info", "text": notes["historical_sources"]})
    if notes.get("historical_seam"):
        out.append({"code": "ARCHIVE_SEAM_REVIEW", "level": "warn", "text": notes["historical_seam"]})
    if notes.get("historical_pending"):
        # A registered reason is a decision to keep the Yahoo history; its data has its own checks.
        out.append({"code": "ARCHIVE_PENDING", "level": "info" if notes.get("historical_pending_reviewed") else "warn",
                    "text": notes["historical_pending"]})
    for code, field, message in (
        ("INVALID_CLOSE", "invalid_close", "invalid closing price(s) excluded"),
        ("DUPLICATE_WEEK", "duplicate_weeks", "week(s) had duplicate bars"),
        ("CONFLICTING_WEEK", "conflicting_weeks", "week(s) excluded because source bars disagree"),
    ):
        if notes.get(field):
            out.append({"code": code, "level": "warn", "text": f"{notes[field]} {message}."})
    for code, field, denominator, message in (
        ("INVALID_OHLC", "invalid_ohlc", "ohlc_compared", "had a missing or inconsistent weekly OHLC range"),
        ("DAILY_BASIS_MISMATCH", "daily_basis_mismatch", "daily_compared",
         "had a last daily close more than 0.1% away from the weekly close. Weekly execution fallback applies"),
    ):
        count, compared = notes.get(field, 0), notes.get(denominator, 0)
        if count:
            review = count >= _DD_REVIEW_MIN_WEEKS and count >= compared * _DD_REVIEW_FRACTION
            out.append({"code": code, "level": "warn" if review else "info",
                        "text": f"{count} of {compared} compared weeks {message}."})
    if notes.get("anchor_provisional"):
        out.append({"code": "ANCHOR_REQUIRED", "level": "warn",
                    "text": f"Provisional start {bars.index[0]:%Y-%m-%d}. Register a reviewed historical anchor."})
    if notes.get("anchor_shifted"):
        out.append({"code": "ANCHOR_SHIFTED", "level": "warn",
                    "text": f"The registered anchor {notes['anchor_shifted']} has no valid quote. "
                            f"This run starts at the next observed week, {bars.index[0]:%Y-%m-%d}."})
    if notes.get("index_history"):
        stored = notes["index_history"]
        moved = stored["yahoo_from"] is not None and stored["yahoo_from"] > stored["from"]
        text = (f"Bars through {stored['until']} come from the copy stored in index_history/ (Yahoo's own bars, "
                f"retrieved {stored['retrieved']}); Yahoo supplies the later ones.")
        if moved:
            text += f" Yahoo now starts on {stored['yahoo_from']}; the stored copy keeps the registered start."
        if stored["revised"]:
            text += (f" {stored['revised']} of {stored['compared']} Yahoo closes in the stored period differ from it "
                     "by more than 0.1%.")
        out.append({"code": "STORED_HISTORY", "level": "warn" if moved or stored["revised"] else "info", "text": text})
    if notes.get("out_of_order"):
        out.append({"code": "UNSORTED_WEEK", "level": "warn", "text": "Source weeks arrived out of order."})
    if notes.get("weekly_alignment_fallback"):
        out.append({"code": "WEEKLY_ALIGNMENT_FALLBACK", "level": "warn",
                    "text": "Daily history unavailable after retries. Yahoo weekly bars are mapped to Monday labels. "
                            "Their trading interval may differ from the normal daily reconstruction."})
    elif notes.get("daily_unavailable"):
        out.append({"code": "DAILY_UNAVAILABLE", "level": "warn",
                    "text": "Daily history unavailable after retries. Weekly execution prices used where available."})
    run, start = _longest_frozen_run(bars["Close"], bars.get("Filled"))
    if run >= _FROZEN_WEEKS:
        out.append({"code": "FROZEN_PRICES", "level": "critical",
                    "text": f"The close stays unchanged for {run} weeks after {start.strftime('%d %b %Y')}: stale quotes, "
                            "not traded prices. Worst drawdown, percentiles, entries and CAGR are distorted."})
    # Weeks without a trade carry the last close on the grid and still enter the percentiles and
    # CAGR, so a long run distorts the statistics as much as a frozen quote.
    filled = bars["Filled"].to_numpy(dtype=bool)
    runs = np.diff(np.flatnonzero(np.diff(np.r_[0, filled.astype(int), 0])))[::2] if filled.any() else []
    if len(runs) and max(runs) >= _FROZEN_WEEKS:
        starts = np.flatnonzero(np.diff(np.r_[0, filled.astype(int)]) == 1)
        longest = int(np.argmax(runs))
        out.append({"code": "ILLIQUID_GAP", "level": "critical",
                    "text": f"No trade for {int(runs[longest])} consecutive weeks from "
                            f"{bars.index[starts[longest]].strftime('%d %b %Y')}: the chart carries the last close. "
                            "Worst drawdown, percentiles, entries and CAGR are distorted."})
    if "Volume" in bars:
        zero = bars["Close"].where(bars["Volume"].eq(0) & ~bars["Filled"])
        zero_run, zero_start = _longest_frozen_run(zero)
        if zero_run + 1 >= _ZERO_VOLUME_FROZEN_WEEKS:
            out.append({"code": "FROZEN_ZERO_VOLUME", "level": "warn",
                        "text": f"{zero_run + 1} weeks of identical closes and zero reported volume from {zero_start:%d %b %Y}."})
    if notes.get("gap_trim"):
        g = notes["gap_trim"]
        trim_start = pd.Timestamp(g["from"]).strftime("%d %b %Y")
        out.append({"code": "GAP_TRIM", "level": "info",
                    "text": f"The initial gap trim starts {trim_start}, after {g['weeks']} missing weeks."})
    if notes.get("long_gap"):
        gap = notes["long_gap"]
        # A reviewed Brazilian history starts after its last 13-week run without a trade, so shorter
        # gaps were reviewed and approved with it (br_history/review.py).
        reviewed = bool(notes.get("historical_sources")) and gap["weeks"] < 13
        out.append({"code": "LONG_GAP", "level": "info" if reviewed else "warn",
                    "text": f"{gap['weeks']} missing weeks before {gap['from']}. "
                            + ("Reviewed: within the 13-week rule of the approved history." if reviewed
                               else "The registered start is retained.")})
    if notes.get("new_break"):
        out.append({"code": "ANCHOR_REVIEW", "level": "critical",
                    "text": f"Possible price scale break in the week of {notes['new_break']}. Review the historical anchor."})
    if notes.get("filled"):
        out.append({"code": "WEEKS_FILLED", "level": "info",
                    "text": f"{notes['filled']} missing week(s) carry the previous close."})
    if notes.get("daily_rebuilt"):
        explanation = ("Weekly bars and execution prices were rebuilt from the same daily history."
                       if notes.get("historical_sources") or notes.get("historical_pending") else
                       "Yahoo's weekly bars start on another weekday; rebuilt from daily bars into Monday weeks.")
        out.append({"code": "WEEKS_REBUILT", "level": "info",
                    "text": explanation})
    elif notes.get("relabelled"):
        out.append({"code": "WEEKS_RELABELLED", "level": "info",
                    "text": f"{notes['relabelled']} weekly bar(s) were labelled on another weekday and moved to Monday."})
    return out


def _tag_signal_zones(key: str, entry: dict) -> None:
    """The Drawdown Map's Walk-Forward zone at each RSI entry's signal week, for the Backtest Results filters.

    The lines are the Historical expanding ones (wf_lines = the browser's wfLines, earlier weeks only, after
    5 years of history) on the payload's whole grid, the week in progress included as the backtest has it.
    ``zone`` is 95 when the signal week's drawdown from the all-time high is at or below that week's P95,
    90 between P95 and P90, 0 above P90, and None where the week has no line (the first 5 years, a week
    without a trade). The drawdown is compared unrounded with the rounded lines, as the episode detection does."""
    rows = (entry.get("bt") or {}).get("entries") or []
    if not rows:
        return
    series = weekly(key, entry, complete_only=False)
    lines = wf_lines(series)
    for row in rows:
        days = (date.fromisoformat(row["entry_date"]) - series.start).days
        i = days // 7
        if days % 7 or not 0 <= i < series.n or not lines.el[i]:
            row["zone"] = None
            continue
        d = lines.dd[i]
        row["zone"] = 95 if d <= lines.l95[i] else 90 if d <= lines.l90[i] else 0


def _entry_rule_runs(close: pd.Series, buy_threshold: int, *, high: Optional[pd.Series] = None,
                     low: Optional[pd.Series] = None, monthly_cap: Optional[int] = None,
                     risk_closes: Optional[pd.Series] = None, risk_cap: Optional[float] = None,
                     ibov_risk_at: Optional[Callable[[str], Optional[float]]] = None,
                     volume: Optional[pd.Series] = None) -> dict:
    """The asset's RSI backtest under the report Filter's other entry rules: every ENTRY_RULE_WEEKLY level (and the
    asset's own) with every ENTRY_RULE_MONTHLY cap (and the asset's own), keyed "level|cap" ("30|", "35|40").
    An asset with a RiskD1 gate (risk_cap) also gets each rule with the gate on, keyed "level|cap|gate" ("35||0.4");
    "level|cap" is then the rule without it.

    The asset's own rule is the payload's bt and is left out. Same series, fills and Risk as the payload's bt."""
    runs = {}
    caps = list(ENTRY_RULE_MONTHLY) + ([monthly_cap] if monthly_cap not in ENTRY_RULE_MONTHLY else [])
    gates = [None] + ([] if risk_cap is None else [float(risk_cap)])
    for level in sorted(set(ENTRY_RULE_WEEKLY) | {int(buy_threshold)}):
        for cap in caps:
            for gate in gates:
                if level == int(buy_threshold) and cap == monthly_cap and gate == risk_cap:
                    continue
                key = f"{level}|{'' if cap is None else cap}" + ("" if gate is None else f"|{gate:g}")
                runs[key] = _build_rsi_backtest(close, level, high=high, low=low, monthly_cap=cap,
                                                risk_closes=risk_closes, risk_cap=gate, ibov_risk_at=ibov_risk_at,
                                                volume=volume)
    return runs


def _build_dd_entry(close: pd.Series, key: str, name: str, setor: str,
                    anos: int, min_points: int, fonte: str = "Yahoo",
                    buy_threshold: int = 30,
                    high: Optional[pd.Series] = None,
                    low: Optional[pd.Series] = None,
                    monthly_cap: Optional[int] = None,
                    open_: Optional[pd.Series] = None,
                    volume: Optional[pd.Series] = None,
                    market24: bool = False,
                    data_issue: Optional[str] = None,
                    notes: Optional[dict] = None,
                    today: Optional[date] = None,
                    *, anchor: Optional[str] = None, daily_weeks: Optional[pd.DataFrame] = None,
                    weekly_open: bool = True, missing: Optional[dict] = None,
                    risk_daily: Optional[pd.Series] = None,
                    entry_rule_runs: Optional[dict] = None,
                    risk_cap: Optional[float] = None,
                    ibov_risk_at: Optional[Callable[[str], Optional[float]]] = None) -> Optional[dict]:
    """Build one drawdown payload entry from raw weekly bars.

    Returns ``None`` when the history is too short. Pure computation — shared by
    the batched and single-fetch paths so both yield identical entries. The bars
    sit on a regular grid of Monday weeks (see ``_dd_weekly_frame``). Given a dict,
    ``entry_rule_runs[key]`` receives the report Filter's re-runs (_entry_rule_runs). ``ibov_risk_at``
    (_ibov_risk_lookup, Brazilian stocks) adds the report's Ibovespa RiskD1 level to their partial results (``rv``)."""
    price_as_of = close.attrs.get("price_as_of")
    bars, frame_notes = _dd_weekly_frame(close, key, setor, anos, min_points,
                                         high=high, low=low, open_=open_, volume=volume, anchor=anchor)
    frame_notes.update(notes or {})
    if bars is None:
        if missing is not None:
            if frame_notes.get("anchor_unavailable"):
                missing[key] = ("ANCHOR_UNAVAILABLE", f"Registered anchor {anchor} has no valid closing price.")
            elif anchor is not None:
                missing[key] = ("ANCHOR_INSUFFICIENT_HISTORY",
                                f"Fewer than {min_points} usable weekly closes at or after the registered anchor {anchor}.")
            else:
                missing[key] = ("SHORT_HISTORY", f"Fewer than {min_points} usable weekly closes.")
        return None
    opens, fill_types, open_days, close_days, execution_notes = _dd_week_opens(
        bars, market24, index_only=setor == "Indices", daily_weeks=daily_weeks,
        last_sessions=close.attrs.get("last_session"), weekly_open=weekly_open,
        check_ohlc=not fonte.startswith("CoinMetrics"),
    )
    frame_notes.update(execution_notes)
    close = bars["Close"]
    high = bars["High"].where(np.isfinite(bars["High"])) if "High" in bars.columns else None
    low = bars["Low"].where(np.isfinite(bars["Low"])) if "Low" in bars.columns else None
    adjustment = "Native close" if fonte.startswith(("CoinMetrics", "CoinMarketCap")) else "Auto-adjusted close"
    if frame_notes.get("break_trim"):
        adjustment = "Auto-adjusted + break trim"
    if frame_notes.get("gap_trim"):
        adjustment += " + gap trim"

    ath = close.cummax()
    dd = (close / ath - 1.0) * 100.0

    max_dd = float(dd.min())
    max_dd_ts = dd.idxmin()
    cur_dd = float(dd.iloc[-1])
    years = max((close.index[-1] - close.index[0]).days / 365.25, 0.01)
    cagr = (float(close.iloc[-1]) / float(close.iloc[0])) ** (1.0 / years) - 1.0
    as_of = pd.Timestamp(close.index[-1])
    bt_risk_closes = _risk_closes(risk_daily, close.index[0].strftime("%Y-%m-%d"))
    # The weekly volumes for the report's volume levels; a filled week has no candle.
    bt_volume = bars["Volume"].where(~bars["Filled"]) if "Volume" in bars.columns else None

    entry = {
        "name": name,
        "tk": key,
        "moeda": _dd_currency(setor, key),
        "fonte": fonte,
        "grupo": setor,
        "years": round(years, 1),
        "start": close.index[0].strftime("%Y-%m-%d"),
        "as_of": as_of.strftime("%Y-%m-%d"),
        "price_as_of": price_as_of,
        "bars": int(len(close)),
        "adjustment": adjustment,
        "p": [_round_px(v) for v in close.values],
        # One character per grid week. Session offsets 0–6 are days from Monday; '-' is unknown.
        "obs": "".join("0" if v else "1" for v in bars["Filled"]),
        "o": opens,
        "ot": fill_types,
        # weeks closed by this run; the Results leave the week in progress out
        "nc": _complete_weeks(bars.index, market24, today),
        "dq": _dd_quality(bars, frame_notes, data_issue),
        "bt": _build_rsi_backtest(close, buy_threshold, high=high, low=low,
                                  monthly_cap=monthly_cap, risk_closes=bt_risk_closes, risk_cap=risk_cap,
                                  ibov_risk_at=ibov_risk_at, volume=bt_volume),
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
        },
    }
    for horizon in (5, 10):
        window = chart_window_cagr(entry, horizon)
        entry["st"][f"c{horizon}"] = window["display"] if window else None
    _tag_signal_zones(key, entry)
    if entry_rule_runs is not None:
        entry_rule_runs[key] = _entry_rule_runs(close, buy_threshold, high=high, low=low, monthly_cap=monthly_cap,
                                                risk_closes=bt_risk_closes, risk_cap=risk_cap,
                                                ibov_risk_at=ibov_risk_at, volume=bt_volume)
    entry["uw"] = _underwater_payload(entry)
    if any(c != "-" for c in open_days):
        entry["od"] = open_days
    if any(c != "-" for c in close_days):
        entry["sd"] = close_days
    # RiskW1: the Risk indicator on the history's weekly closes (the week in progress included).
    weekly_risk, weekly_reason = _risk_entry(close, RISK_W1_MA, "weekly")
    if weekly_risk:
        entry["rkw"] = weekly_risk
    else:
        entry["rkw_na"] = weekly_reason
    return entry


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
    out.attrs["last_session"] = {k: v for k, v in close.attrs.get("last_session", {}).items() if k != week}
    out.attrs["price_as_of"] = now.isoformat(timespec="minutes") + "Z"
    return out


def _splice_live_day(daily: pd.Series, live_price: float) -> pd.Series:
    """The table's live Yahoo price as today's close of a daily CoinMetrics series (completed UTC days only)."""
    today = pd.Timestamp.now(tz="UTC").tz_convert(None).normalize()
    if daily.empty or daily.index[-1] >= today:
        return daily
    out = daily.copy()
    out.loc[today] = float(live_price)
    return out


def _risk_closes(daily: Optional[pd.Series], start: str) -> Optional[pd.Series]:
    """The daily closes RiskD1 reads: one per session from the history's first week, sorted.

    The bar index starts at the history's registered start, so the score follows the same anchor, trims
    and ratio fixes as the Drawdown Map (risk/metric.py)."""
    if daily is None or len(daily) == 0:
        return None
    index = pd.DatetimeIndex(daily.index)
    if index.tz is not None:
        index = index.tz_localize(None)
    series = pd.Series(np.asarray(daily, dtype=float), index=index.normalize()).sort_index(kind="stable")
    series = series.loc[pd.Timestamp(start):].dropna()
    return series[~series.index.duplicated(keep="last")]


def _risk_entry(closes: Optional[pd.Series], ma: int = RISK_MA,
                unit: str = "daily") -> Tuple[Optional[dict], Optional[str]]:
    """Risk of a drawdown history, as (payload, None) or (None, reason): RiskD1 from its daily closes
    (_risk_closes), RiskW1 from its weekly closes (ma=RISK_W1_MA, unit="weekly")."""
    if closes is None or len(closes) == 0:
        return None, f"{unit.capitalize()} closes are unavailable in this run."
    result = risk_metric(closes, ma)
    if result is not None:
        return result, None
    if len(closes) < ma:
        return None, f"Needs {ma} {unit} closes from the history start ({len(closes)} available)."
    return None, f"The last {unit} close has no valid score."


def _risk_lookup(closes: Optional[pd.Series]):
    """RiskD1 at the close of a week (_risk_closes): the score of its last daily close, or None.

    The score only uses earlier closes, so it is the value the RiskD1 column showed then. Weeks before
    the moving average has RISK_MA closes get none, like the monthly RSI of the first months."""
    if closes is None or len(closes) < RISK_MA:
        return None
    score = pd.Series(risk_path(closes.to_numpy(dtype=float), RISK_MA)[0], index=closes.index)

    def at(day: str) -> Optional[float]:
        week = pd.Timestamp(day)
        upto = score.loc[:week + pd.Timedelta(days=6)]
        if upto.empty or upto.index[-1] < week or not math.isfinite(upto.iloc[-1]):
            return None
        return float(upto.iloc[-1])

    return at


def _weekly_risk_path(closes: Optional[pd.Series], start: str, weeks: int) -> Optional[list]:
    """RiskD1 at the close of each grid week from ``start`` (_risk_lookup), as [score, band] or None.

    Index i is the week ``start`` + 7·i, like the drawdown entry's prices, so a fill's week reads the
    value the RiskD1 column showed then; weeks before RISK_MA closes have none."""
    at = _risk_lookup(closes)
    if at is None:
        return None
    first = pd.Timestamp(start)
    path = []
    for i in range(weeks):
        value = at((first + pd.Timedelta(days=7 * i)).strftime("%Y-%m-%d"))
        path.append(None if value is None else [round(value, 4), risk_zone(value)])
    return path if any(path) else None


def _download_dd_daily(symbols: list[str]) -> dict[str, pd.DataFrame]:
    remaining = list(dict.fromkeys(symbols))
    data = {}
    started = perf_counter()
    requests = 0
    for attempt in range(3):
        if not remaining:
            break
        if attempt:
            sleep(attempt * 5)
        requests += len(remaining)
        # Dividends and splits come along so the price traded at the time can be shown.
        batch = _download_batch(remaining, interval="1d", period="max", retries=1, timeout=12, actions=True)
        # Volume and OHLC availability are checked separately. A usable close is required.
        valid = {symbol: frame for symbol, frame in batch.items()
                 if (np.isfinite(frame["Close"]) & (frame["Close"] > 0)).any()}
        data.update(valid)
        remaining = [symbol for symbol in remaining if symbol not in valid]
    print(f"  [dd-timing] Yahoo daily: {perf_counter() - started:.2f}s; "
          f"{len(data)}/{len(set(symbols))} symbols; {requests} ticker attempts; {len(remaining)} unavailable")
    return data


def _yahoo_traded_close(daily: Optional[pd.DataFrame]) -> Optional[pd.Series]:
    """The close traded at the time from Yahoo's daily bars (see br_history.history.yahoo_traded_close)."""
    return yahoo_traded_close(daily)


def _archive_lineage(historical: HistoricalPrices, sym: str) -> Optional[list]:
    """The ticker's only archived identity as a one-segment lineage, or None."""
    with contextlib.closing(read_only(historical.path)) as db:
        identities = historical.archive_identities(db, sym)
    return [{"ticker": sym.removesuffix(".SA"), "isin": identities[0][0]}] if len(identities) == 1 else None


def _nominal_close(historical: HistoricalPrices, lineage: list) -> Optional[pd.Series]:
    """The exchange's close of a lineage: the price traded at the time on every archived session."""
    with contextlib.closing(read_only(historical.path)) as db:
        close = nominal_close(db, lineage)
    return close if len(close) else None


def _fund_history(sym: str, fund: dict, nominal: Optional[pd.Series]) -> tuple:
    """Daily bars of a listed fund: Yahoo's raw close adjusted by its FNET notices, then by Yahoo's dividends.

    Returns the adjusted bars, the traded close (the exchange's where archived, else Yahoo's raw close with
    later splits undone) and the distributions applied (br_history.funds.distribution_factor)."""
    raw = yahoo_raw_daily(sym, "max", daily_attempts=3)
    raw.index = pd.DatetimeIndex(raw.index).tz_localize(None).normalize()
    raw = raw.loc[~raw.index.duplicated(keep="last")]
    splits = raw["Stock Splits"].fillna(0.0).replace(0.0, 1.0)
    yahoo_traded = raw["Close"] * (splits[::-1].cumprod()[::-1] / splits)
    # Traded sessions with a valid range only, as in the Yahoo tail of a reviewed history.
    keep = pd.Series(raw.index.isin(traded_bars(raw).index), index=raw.index)
    daily, dividends = clean_raw_daily(raw, keep)
    factor, used = fund_history.distribution_factor(
        daily["Close"], fund_history.distributions(fund), nominal, dividends, yahoo_traded)
    adjusted = daily[["Open", "High", "Low", "Close"]].mul(factor, axis=0)
    adjusted["Volume"] = daily["Volume"]
    traded = yahoo_traded if nominal is None else nominal.combine_first(yahoo_traded)
    return adjusted, traded, used


def _distribution_note(marks: list, first: pd.Timestamp, last: pd.Timestamp, source: str) -> Optional[dict]:
    """DISTRIBUTION_COVERAGE: the exchange's cash ex-date marks against the distributions in the series.

    Above MAX_UNMATCHED of the marks unmatched, returns and drawdowns leave out enough income to distort
    the percentiles: critical. Fewer: review."""
    if not marks:
        return None
    missing = [mark for mark, matched in marks if not matched]
    span = f"from {first.date()} to {last.date()}"
    if not missing:
        return {"code": "DISTRIBUTION_COVERAGE", "level": "info",
                "text": f"All {len(marks)} exchange cash ex-date marks {span} have a distribution in the series ({source})."}
    level = "critical" if len(missing) / len(marks) > MAX_UNMATCHED else "warn"
    return {"code": "DISTRIBUTION_COVERAGE", "level": level,
            "text": f"{len(missing)} of {len(marks)} exchange cash ex-date marks {span} have no distribution in the "
                    f"series ({source}; first {missing[0].date()}, last {missing[-1].date()}): returns and drawdowns "
                    "leave them out."}


def _traded_points(adjusted: Optional[pd.Series], traded: Optional[pd.Series], start: str) -> Optional[list]:
    """Where the traded/adjusted price ratio changes (ex-dates and splits): [days from start, ratio].

    The browser multiplies an adjusted price by the ratio in force on its session to show the
    price traded at the time."""
    if adjusted is None or traded is None:
        return None
    def by_day(series: pd.Series) -> pd.Series:
        index = pd.DatetimeIndex(series.index)
        if index.tz is not None:
            index = index.tz_localize(None)
        daily = pd.Series(series.to_numpy(dtype=float), index=index.normalize())
        return daily[~daily.index.duplicated(keep="last")]

    adjusted, traded = by_day(adjusted), by_day(traded)
    ratio = (traded.reindex(adjusted.index) / adjusted).replace([np.inf, -np.inf], np.nan).dropna()
    ratio = ratio[ratio > 0]
    if ratio.empty:
        return None
    first = pd.Timestamp(start)
    points, current = [], None
    for day, value in ratio.items():
        if current is not None and abs(value / current - 1) <= 2e-4:
            continue
        offset = max(0, (day - first).days)
        point = [offset, float(f"{value:.6g}")]
        if points and points[-1][0] == offset:
            points[-1] = point
        else:
            points.append(point)
        current = value
    return points


def _load_dd_anchors() -> tuple[dict[str, str], set[str], dict[str, dict]]:
    manifest = json.loads(DD_ANCHORS_FILE.read_text(encoding="utf-8"))
    anchors = manifest["anchors"]
    for ticker, start in anchors.items():
        if date.fromisoformat(start).weekday() != 0:
            raise ValueError(f"Drawdown anchor for {ticker} must be a Monday: {start}")
    rebuilt = set(manifest["weekly_from_daily"])
    trims = {ticker: {"break_trim": True} for ticker in manifest["initial_break_trims"]}
    for ticker, weeks in manifest["initial_gap_trims"].items():
        trims.setdefault(ticker, {})["gap_trim"] = {"from": anchors[ticker], "weeks": weeks}
    if not (rebuilt | trims.keys()) <= anchors.keys():
        raise ValueError("Daily reconstruction and initial trims require a registered drawdown anchor")
    return anchors, rebuilt, trims


def _load_index_history() -> dict[str, dict]:
    """The stored bars of index_history/manifest.json, keyed by Yahoo symbol: weekly ("1wk") and daily ("1d") frames
    and their provenance. A file that does not match its manifest checksum stops the run."""
    path = INDEX_HISTORY_DIR / "manifest.json"
    if not path.exists():
        return {}
    out = {}
    for sym, spec in json.loads(path.read_text(encoding="utf-8"))["series"].items():
        file = INDEX_HISTORY_DIR / spec["file"]
        if hashlib.sha256(file.read_bytes()).hexdigest() != spec["sha256"]:
            raise ValueError(f"index_history/{spec['file']} does not match the checksum in its manifest")
        table = pd.read_csv(file, parse_dates=["date"], index_col="date")
        frames = {interval: rows.drop(columns="interval") for interval, rows in table.groupby("interval")}
        out[sym] = {"1wk": frames["1wk"], "1d": frames["1d"], "from": spec["from"], "until": spec["until"],
                    "retrieved": spec["retrieved"]}
    return out


def _with_index_history(stored: dict, weekly_bars: Optional[pd.DataFrame],
                        daily: Optional[pd.DataFrame]) -> tuple[Optional[pd.DataFrame], Optional[pd.DataFrame], dict]:
    """The stored bars through their last date, then Yahoo's, for the weekly and the daily frame; and the Data Quality
    note (STORED_HISTORY). A frame Yahoo did not deliver stays missing: the stored bars alone would end in the past."""
    note = {"from": stored["from"], "until": stored["until"], "retrieved": stored["retrieved"], "revised": 0,
            "compared": 0, "yahoo_from": None}

    def splice(mine: pd.DataFrame, yahoo: Optional[pd.DataFrame], weekly: bool) -> Optional[pd.DataFrame]:
        if yahoo is None or yahoo.empty or "Close" not in yahoo.columns:
            return yahoo
        yahoo = yahoo.set_axis(_local_dates(yahoo.index))
        closes = yahoo["Close"].where(yahoo["Close"] > 0).dropna()
        common = closes.index.intersection(mine.index)
        note["compared"] += len(common)
        note["revised"] += int(((closes[common] / mine.loc[common, "Close"] - 1).abs() > 0.001).sum())
        if weekly and len(closes):
            note["yahoo_from"] = closes.index[0].strftime("%Y-%m-%d")
        # Yahoo's daily dividend and split columns are zero on an index.
        mine = mine.assign(**{column: 0.0 for column in yahoo.columns if column not in mine.columns})
        out = pd.concat([mine, yahoo.loc[yahoo.index > mine.index[-1]]])
        out.attrs.update(yahoo.attrs)
        return out

    return splice(stored["1wk"], weekly_bars, True), splice(stored["1d"], daily, False), note


def build_drawdown_data(df: pd.DataFrame, anos: int = 30, min_points: int = 40, *,
                        missing: Optional[dict] = None, today: Optional[date] = None,
                        historical: Optional[HistoricalPrices] = None,
                        entry_rule_runs: Optional[dict] = None) -> Dict[str, dict]:
    """Download the inputs for the single anchored history used by the dashboard.

    Returns a dict keyed by the normalized ticker (matching ``df['Ticker']``).
    Assets without an anchor use the old lookback provisionally. Data Quality
    reports provisional starts and any unavailable registered starting week.
    """
    started = perf_counter()
    anchors, weekly_from_daily, initial_trims = _load_dd_anchors()
    index_history = _load_index_history()
    missing = missing if missing is not None else {}
    # (normalized_key, setor, yahoo_symbol, name, rolling_5y_drawdown,
    # buy_threshold, monthly_cap, live_price, risk_cap) for
    # each asset row. The rolling value is calculated with the RSI snapshot
    # series and remains intentionally distinct from the long-history DD.
    specs = []
    for _, r in df.iterrows():
        key = str(r["Ticker"])
        setor = str(r.get("Setor", ""))
        yahoo_symbol = str(r.get("Yahoo_Ticker") or _yahoo_symbol(key, setor))
        raw_dd_5y = r.get("Drawdown_Pct")
        dd_5y = None if raw_dd_5y is None or not math.isfinite(float(raw_dd_5y)) else float(raw_dd_5y)
        raw_mcap = r.get("Buy_Mensal")
        monthly_cap = None if raw_mcap is None or pd.isna(raw_mcap) else int(raw_mcap)
        raw_rcap = r.get("Risk_D1")
        risk_cap = None if raw_rcap is None or pd.isna(raw_rcap) else float(raw_rcap)
        raw_live = r.get("Weekly_Close")
        live_price = (
            None if raw_live is None or not math.isfinite(float(raw_live)) or float(raw_live) <= 0
            else float(raw_live)
        )
        specs.append((
            key, setor, yahoo_symbol, str(r["Name"]), dd_5y,
            int(r.get("Buy_Threshold", 30)), monthly_cap, live_price, risk_cap,
        ))

    # CoinMetrics remains the primary crypto close source. Yahoo is included in
    # the same batch so its weekly High/Low can supply the intraperiod scale
    # triggers that CoinMetrics PriceUSD does not expose.
    # Assets flagged rebuild_adjusted have broken Yahoo adjusted bars; their
    # weekly history is rebuilt from raw close + dividends instead.
    rebuilt = {str(a["ticker"]) for a in assets if a.get("rebuild_adjusted")}
    # Assets with ratio_breaks / history_start get their Yahoo bars rescaled or
    # cut before the drawdown (and the backtest built on it) is computed.
    config = {str(a["ticker"]): a for a in assets}
    fixed = {sym: a for sym, a in config.items() if a.get("ratio_breaks") or a.get("history_start")}
    # Market-cap indices (TOTAL2/TOTAL3) are not on Yahoo; see cmc_global_history.
    cmc = {str(a["ticker"]): str(a["cmc_global"]) for a in assets if a.get("cmc_global")}
    # Known data problems (investigated by hand) are flagged in the Drawdown Map and Data Quality.
    issues = {str(a["ticker"]): str(a["data_issue"]) for a in assets if a.get("data_issue")}
    archive_symbols = set(historical.rules) if historical else set()
    # Listed funds: Yahoo's raw close adjusted by their FNET notices (br_history/funds.py).
    funds = {sym: fund for sym, fund in fund_history.load().items() if sym not in archive_symbols}
    batch = _download_batch([sym for _, setor, sym, *_ in specs
                             if sym not in rebuilt and sym not in cmc and sym not in funds and
                             (setor != "Brasil" or sym not in archive_symbols)],
                            interval="1wk", period="max")
    daily_batch = _download_dd_daily([sym for _, setor, sym, *_ in specs
                                      if setor != "Cripto" and sym not in rebuilt and sym not in cmc
                                      and sym not in funds])

    data: Dict[str, dict] = {}
    total = len(specs)
    fallbacks = 0
    # The Ibovespa runs first: its RiskD1 path (rks) gives each Brazilian stock's backtest the partial results
    # of the report's Ibov RiskD1 level. The payload keeps the asset order.
    order = [spec[0] for spec in specs]
    specs = sorted(specs, key=lambda spec: spec[0] != IBOV_KEY)
    ibov_risk_at = None
    for pos, (key, setor, sym, name, dd_5y, buy_threshold, monthly_cap, live_price, risk_cap) in enumerate(specs, start=1):
        use_archive = setor == "Brasil" and sym in archive_symbols
        try:
            fonte = "Yahoo"
            live_src = None
            high = None
            low = None
            open_ = None
            volume = None
            notes = dict(initial_trims.get(key, {}))
            if key not in anchors:
                notes["anchor_provisional"] = True
            daily_weeks = None
            weekly_open = True
            anchor = anchors.get(key)
            issue = issues.get(sym)
            daily_fallback = None
            # Adjusted and traded daily closes for the Price shown next to each adjusted price.
            traded_adjusted, traded_close = None, None
            # Daily closes of crypto and market-cap indices for RiskD1 (elsewhere traded_adjusted).
            risk_daily = None
            fund = funds.get(sym) if setor == "Brasil" else None
            # A Brazilian history on Yahoo: the exchange's close and cash ex-date marks check it.
            lineage, nominal, paid, paid_source = None, None, None, ""
            if historical and setor == "Brasil" and not use_archive:
                pending = historical.registry.get("pending", {})
                notes["historical_pending"] = pending.get(
                    sym, "This instrument's archived series has not passed the historical review.")
                # A registered reason (fund, BDR, open ledger problem) is a decision; the Yahoo data is
                # checked on its own (DISTRIBUTION_COVERAGE).
                notes["historical_pending_reviewed"] = sym in pending
                lineage = fund["lineage"] if fund else _archive_lineage(historical, sym)
                nominal = _nominal_close(historical, lineage) if lineage else None
                approved = historical.registry.get("yahoo_daily", {}).get(sym)
                if anchor is not None and approved == anchor:
                    checked = yahoo_daily(daily_batch.get(sym))
                    if (pd.Timestamp(anchor) in _week_labels(checked.index)
                            and _week_labels(checked.loc[anchor:].index).nunique() >= min_points):
                        daily_fallback = checked
            if use_archive:
                daily = daily_batch.get(sym)
                yahoo_traded = _yahoo_traded_close(daily)
                if sym in rebuilt:
                    try:
                        rebuilt_history = rebuilt_adjusted_history(sym, period="max", daily_attempts=3)
                        daily, yahoo_traded = rebuilt_history["1d"], rebuilt_history["traded"]
                    except (KeyError, RuntimeError, ValueError):
                        daily = None
                if daily is not None and sym in fixed:
                    daily = fix_price_history(daily, fixed[sym])
                combined, rule, summary, seam = historical.load(sym, daily)
                source_names = {"bovdb": "BovDB", "cotahist": "COTAHIST"}
                archive_names = [source_names.get(src, src) for src in ("bovdb", "cotahist")
                                 if src in summary["source_counts"]]
                archive_names += sorted(source_names.get(src, src) for src in summary["source_counts"]
                                        if src not in ("bovdb", "cotahist"))
                fonte = " + ".join(archive_names)
                if seam["tail"]["added"] or any(gap["filled"] for gap in seam["gaps"]):
                    fonte += " + Yahoo"
                anchor = rule["anchor"]
                notes = {"daily_rebuilt": True}
                sources = ", ".join(f"{source_names.get(src, src)} {count:,}"
                                    for src, count in summary["source_counts"].items())
                lineage = " → ".join(f"{s['ticker']} ({s['first']} to {s['last']})"
                                     for s in summary["segments"] if s["sessions"])
                gap_sessions = sum(gap["filled"] for gap in seam["gaps"])
                notes["historical_sources"] = (
                    f"{lineage}. Archive sessions: {sources} ({seam['archive_start']} to {seam['archive_end']}); "
                    f"{summary['events']:,} corporate actions applied on their ex-dates. "
                    f"Yahoo used: {gap_sessions + seam['tail']['added']:,} sessions "
                    f"({gap_sessions:,} within the archive period, {seam['tail']['added']:,} after it)."
                )
                if not seam["tail"]["ok"] or any(not gap["filled"] for gap in seam["gaps"]):
                    notes["historical_seam"] = (
                        "The archive was retained where daily Yahoo data or a matching overlap was unavailable. "
                        f"Last observed session: {combined.index[-1].date()}."
                    )
                if seam["excluded_yahoo_dates"]:
                    dates = ", ".join(seam["excluded_yahoo_dates"])
                    notes["historical_sources"] += f" Archived closes independently verified on {dates}."
                if rule.get("resolved_scale_break_evidence"):
                    issue = None
                sub = _weekly_bars_from_daily(combined)
                close, open_, high, low, volume = (sub[col] for col in ("Close", "Open", "High", "Low", "Volume"))
                daily_weeks = _dd_daily_weeks(combined, {})
                weekly_open = False
                # Archived sessions: the exchange's nominal close; Yahoo sessions: Yahoo's traded close.
                traded_adjusted = combined["Close"]
                traded_close = summary["traded"].combine_first(yahoo_traded) if yahoo_traded is not None \
                    else summary["traded"]
            elif fund is not None:
                adjusted, traded_close, used = _fund_history(sym, fund, nominal)
                sub = _weekly_bars_from_daily(adjusted)
                close, open_, high, low, volume = (sub[col] for col in ("Close", "Open", "High", "Low", "Volume"))
                daily_weeks = _dd_daily_weeks(adjusted, {})
                weekly_open = False
                traded_adjusted = adjusted["Close"]
                fonte = "Yahoo + FNET"
                notes["daily_rebuilt"] = True
                if historical:
                    # A distribution goes ex on the exchange's next session after its record date.
                    sessions = historical.sessions
                    paid = {sessions[position]: {"cash": value} for base, value in zip(used["base"], used["value"])
                            for position in [sessions.searchsorted(base, side="right")] if position < len(sessions)}
                notices = used[used["source"] != "Yahoo"]
                paid_source = (f"FNET notices {fund['distributions'][0][0]} to {fund['distributions'][-1][0]}, "
                               f"retrieved {fund.get('retrieved', '?')}; {int((used['source'] == 'Yahoo').sum())} "
                               f"Yahoo dividends after them" if len(notices) else "Yahoo dividends")
            elif daily_fallback is not None:
                traded_adjusted, traded_close = daily_fallback["Close"], _yahoo_traded_close(daily_batch.get(sym))
                sub = _weekly_bars_from_daily(daily_fallback)
                close, open_, high, low, volume = (sub[col] for col in ("Close", "Open", "High", "Low", "Volume"))
                daily_weeks = _dd_daily_weeks(daily_fallback, {})
                weekly_open = False
                fonte = "Yahoo daily fallback"
                notes["daily_rebuilt"] = True
            elif sym in cmc:
                histories = cmc_global_history(cmc[sym])
                history = histories["1wk"]
                risk_daily = histories["1d"]
                close = history["Close"]
                traded_adjusted = traded_close = close
                close.attrs.update(history.attrs)
                high = history["High"]
                low = history["Low"]
                fonte = cmc_global_source()
            elif setor == "Cripto":
                cm_asset = key.lower()
                yahoo_sub = batch.get(sym)
                try:
                    cm_daily = coinmetrics_daily_price_series(cm_asset)
                    close = coinmetrics_weekly_from_daily(cm_daily)
                    if len(close.dropna()) < min_points:
                        raise RuntimeError(
                            f"CoinMetrics returned only {len(close.dropna())} weekly points "
                            f"(need {min_points})"
                        )
                    if yahoo_sub is not None:
                        # Yahoo's weekly bars give the scale triggers and the volume (in US$) CoinMetrics lacks.
                        high = yahoo_sub.get("High")
                        low = yahoo_sub.get("Low")
                        volume = yahoo_sub.get("Volume")
                    fonte = "CoinMetrics"
                    # Keep the modal's last price in step with the table.
                    if live_price is not None:
                        close = _splice_live_price(close, live_price)
                        cm_daily = _splice_live_day(cm_daily, live_price)
                        live_src = "Yahoo"
                    risk_daily = cm_daily
                except Exception as cm_exc:
                    print(f"  [WARN] drawdown CoinMetrics {cm_asset}: {cm_exc}")
                    if yahoo_sub is not None and "Close" in yahoo_sub.columns:
                        close = yahoo_sub["Close"]
                        high = yahoo_sub.get("High")
                        low = yahoo_sub.get("Low")
                        volume = yahoo_sub.get("Volume")
                    else:
                        history = yf.Ticker(sym).history(period="max", interval="1wk", auto_adjust=True)
                        close = history["Close"]
                        high = history.get("High")
                        low = history.get("Low")
                        volume = history.get("Volume")
                    fonte = "Yahoo fallback"
                    fallbacks += 1
                    # RiskD1 needs daily closes: Yahoo's, which include the day in progress.
                    try:
                        risk_daily = yf.Ticker(sym).history(period="max", interval="1d", auto_adjust=True)["Close"]
                    except Exception as daily_exc:
                        print(f"  [WARN] RiskD1 Yahoo daily {sym}: {daily_exc}")
                # Crypto prices carry no dividends: the chart's close is the traded close.
                traded_adjusted = traded_close = close
            elif sym in rebuilt:
                histories = rebuilt_adjusted_history(sym, period="max", daily_attempts=3)
                traded_adjusted, traded_close = histories["1d"]["Close"], histories["traded"]
                history = histories["1wk"]
                daily_weeks = _dd_daily_weeks(histories["1d"], config[sym])
                weekly_open = False
                close = history["Close"]
                high = history["High"]
                low = history["Low"]
                open_ = history["Open"]
                volume = history["Volume"]
            else:
                sub = batch.get(sym)
                daily = daily_batch.get(sym)
                if sub is None or "Close" not in sub.columns:
                    # Missing from the batch -> single-ticker retry.
                    sub = yf.Ticker(sym).history(period="max", interval="1wk", auto_adjust=True)
                    fonte = "Yahoo fallback"
                    fallbacks += 1
                if sym in index_history:
                    sub, daily, notes["index_history"] = _with_index_history(index_history[sym], sub, daily)
                labels = _local_dates(sub.index[sub["Close"].notna()])
                if key in weekly_from_daily or (key not in anchors and (labels.weekday != 0).any()):
                    # Weeks that start on another weekday: rebuild Monday weeks from the daily bars.
                    if daily is None:
                        fonte = "Yahoo weekly fallback"
                        notes["weekly_alignment_fallback"] = True
                        weekly_open = not (labels.weekday != 0).any()
                    else:
                        sub = _weekly_bars_from_daily(daily)
                        notes["daily_rebuilt"] = True
                        weekly_open = False
                if daily is not None:
                    daily_weeks = _dd_daily_weeks(daily, config.get(sym, {}))
                    # A ratio fix rescales the adjusted bars; the traded close stays Yahoo's, or the
                    # exchange's where the archive has it (below).
                    fixed_daily = fix_price_history(daily.copy(), fixed[sym]) if sym in fixed else daily
                    traded_adjusted, traded_close = fixed_daily["Close"], _yahoo_traded_close(daily)
                    if lineage and "Dividends" in daily:
                        days = pd.DatetimeIndex(daily.index)
                        days = (days.tz_localize(None) if days.tz is not None else days).normalize()
                        paid = {day: {"cash": cash} for day, cash in zip(days, daily["Dividends"].fillna(0.0)) if cash > 0}
                        paid_source = "Yahoo dividends"
                else:
                    notes["daily_unavailable"] = True
                close = sub["Close"]
                high = sub.get("High")
                low = sub.get("Low")
                open_ = sub.get("Open")
                volume = sub.get("Volume")
            if nominal is not None and fund is None and traded_close is not None:
                # The exchange's nominal close is the price traded at the time (FRAS3's Yahoo raw close
                # sits 2.5% low before 2022-03-29).
                traded_close = nominal.combine_first(traded_close)
            if sym in fixed and not use_archive:
                bars = {"Open": open_, "Close": close, "High": high, "Low": low, "Volume": volume}
                frame = fix_price_history(pd.DataFrame({k: v for k, v in bars.items() if v is not None}), fixed[sym],
                                          monday_weeks=True)
                close_attrs = close.attrs
                close, high, low = frame["Close"], frame.get("High"), frame.get("Low")
                close.attrs.update(close_attrs)
                open_, volume = frame.get("Open"), frame.get("Volume")

            # Elsewhere traded_adjusted holds the daily adjusted closes; crypto's is weekly.
            if setor != "Cripto" and sym not in cmc:
                risk_daily = traded_adjusted
            entry = _build_dd_entry(
                close, key, name, setor, anos, min_points, fonte, buy_threshold,
                high=high, low=low, monthly_cap=monthly_cap, open_=open_, volume=volume,
                market24=setor == "Cripto" or sym in cmc, data_issue=issue, notes=notes,
                today=today, anchor=anchor, daily_weeks=daily_weeks, weekly_open=weekly_open, missing=missing,
                risk_daily=risk_daily, entry_rule_runs=entry_rule_runs, risk_cap=risk_cap,
                ibov_risk_at=ibov_risk_at if setor == "Brasil" else None,
            )
            if entry is None:
                print(f"  [skip] {sym}: {missing[key][1]}")
                continue
            traded_points = _traded_points(traded_adjusted, traded_close, entry["start"])
            if traded_points:
                entry["tf"] = traded_points
            risk_closes = _risk_closes(risk_daily, entry["start"])
            risk, risk_reason = _risk_entry(risk_closes)
            if risk:
                entry["rk"] = risk
            else:
                entry["rk_na"] = risk_reason
            if risk_cap is not None and not risk:
                # risk_d1 gate without today's RiskD1: the signal cannot turn Buy, and without daily closes
                # no backtest week has a score either.
                entry["dq"].append({"code": "RISK_GATE_NO_SCORE", "level": "warn", "text":
                                    f"The RiskD1 gate (risk_d1 ≤ {risk_cap:.2f}) has no RiskD1 score in this run "
                                    f"({risk_reason}): the signal cannot turn Buy"
                                    + ("" if risk_closes is not None else ", and the backtest has no entries") + "."})
            if key == IBOV_KEY:
                path = _weekly_risk_path(risk_closes, entry["start"], len(entry["p"]))
                if path:
                    entry["rks"] = path
                    ibov_risk_at = _ibov_risk_lookup(entry["start"], path)
            if historical and setor == "Brasil":
                first_trade, status = historical.coverage(sym)
                if fund and nominal is not None:
                    # A fund's lineage can start under another ticker (BTLG11: TRXL11 until 2019).
                    first_trade, status = str(nominal.index[0].date()), ""
                first_week = date.fromisoformat(entry["start"])
                offset = entry.get("sd", "-")[:1]
                first_day = first_week + timedelta(days=int(offset)) if offset.isdigit() else first_week
                first_close = f" First observed close: {first_day}." if offset.isdigit() else ""
                archive_text = f"First eligible archive trade: {first_trade}." if first_trade else status
                entry["dq"].append({"code": "ARCHIVE_COVERAGE", "level": "info", "text":
                                    f"{archive_text} Drawdown starts in the week of {first_week}.{first_close}"})
                reviewed_start = (historical.rules.get(sym, {}).get("start") if use_archive else entry["start"])
                if first_trade and first_trade < reviewed_start:
                    registered = historical.registry.get("earlier_history", {}).get(sym)
                    if use_archive:
                        explanation = "Earlier trades come before the continuous-liquidity start approved for this lineage."
                    elif fund:
                        explanation = (f"Earlier trades have no known distributions: the fund's FNET notices start on "
                                       f"{fund['distributions'][0][0]}, so the drawdown starts once every exchange cash "
                                       "mark has a notice.")
                    else:
                        explanation = ("Earlier trades require a reviewed corporate-action ledger and risk comparison "
                                       "before extending the drawdown.")
                    # A reviewed lineage, a fund's notices or a registered decision fix the start on purpose;
                    # elsewhere it is open work.
                    entry["dq"].append({"code": "ARCHIVE_EARLIER_REVIEW",
                                        "level": "info" if use_archive or fund or registered else "warn",
                                        "text": registered or explanation})
                if not use_archive and lineage and nominal is not None and paid is not None:
                    first = max(pd.Timestamp(first_day), nominal.index[0])
                    prefixes = FUND_CASH_MARKS if lineage[-1]["isin"][6:9] == "CTF" else COMPANY_CASH_MARKS
                    with contextlib.closing(read_only(historical.path)) as db:
                        marks = ledger_coverage(db, lineage, paid, first + pd.Timedelta(days=1),
                                                historical.sessions[-1], nominal.index, prefixes)
                    note = _distribution_note(marks, first + pd.Timedelta(days=1), historical.sessions[-1], paid_source)
                    if note:
                        entry["dq"].append(note)
            if setor == "Cripto" and fonte == "CoinMetrics" and high is not None:
                entry["bt"]["scale_ohlc_source"] = "Yahoo"
            if use_archive:
                entry["adjustment"] = "Corporate actions on ex-date"
                if "Yahoo" in fonte:
                    entry["adjustment"] += " + validated Yahoo overlap"
            elif fund is not None:
                entry["adjustment"] = "Raw close + FNET distributions"
            elif sym in rebuilt:
                entry["adjustment"] = entry["adjustment"].replace("Auto-adjusted", "Rebuilt adjusted")
            if sym in fixed and not use_archive:
                # ratio_breaks rescale the price; history_start alone only drops unreliable early bars
                entry["adjustment"] += " + ratio fix" if fixed[sym].get("ratio_breaks") else " + start trim"
            if live_src:
                entry["live_src"] = live_src
            if sym in cmc:
                entry["moeda"] = "US$ bn"
            # The table's Drawdown_Pct is intentionally a rolling five-year
            # measure. Preserve it in the modal payload alongside the long
            # history drawdown so both perspectives remain visible.
            if dd_5y is not None and not pd.isna(dd_5y):
                entry["st"]["cd5"] = round(float(dd_5y), 1)
            data[key] = entry
            print(f"  [ok] ({pos}/{total}) {sym}: {len(entry['p'])} pts ({fonte})")
        except Exception as exc:
            if use_archive:
                raise RuntimeError(f"Reviewed historical prices could not be built for {sym}") from exc
            print(f"  [WARN] drawdown {sym}: {exc}")
            missing[key] = ("DD_SOURCE_ERROR", "Historical prices could not be prepared from the available source.")

    if fallbacks:
        print(f"  [batch] drawdown: {fallbacks} via single-fetch fallback")
    print(f"  [dd-timing] drawdown history: {perf_counter() - started:.2f}s")
    return {key: data[key] for key in order if key in data}


# ==============================================================
# HTML GENERATION — V2 Professional Financial Terminal
# ==============================================================
def _signal_class(signal: str) -> str:
    return {"UltraBuy": "sig-ultrabuy", "Buy": "sig-buy", "Neutral": "sig-neutral", "Sell": "sig-sell"}.get(signal, "sig-neutral")


def _signal_label(signal: str) -> str:
    return {"UltraBuy": "ULTRA BUY", "Buy": "BUY", "Neutral": "NEUTRAL", "Sell": "OVERBOUGHT"}.get(signal, signal)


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
    deepest zone first, like the DD 5Y column: P95=-3, P90=-2, P75=-1, none=0.
    """
    cd = st.get("cd")
    if cd is None:
        return "", 0
    for label, key, rank in (("P95", "p95", -3), ("P90", "p90", -2), ("P75", "p75", -1)):
        threshold = st.get(key)
        if threshold is not None and threshold < 0 and cd <= threshold:
            return label, rank
    return "", 0


_RISK_HINT_TAIL = ("so values differ from a broker's history in MT5. Descriptive only: no backtest, not a probability "
                   "of loss. Hover over or tap a value for its band and the price at each risk level.")
RISK_HINT = (f"RiskD1: risk score from 0 to 1 (the Risk indicator by Skywalking2874, as in MT5) on the daily chart: "
             f"today's distance from the {RISK_MA}-day simple moving average, weighted by bar index^0.395, between "
             "the lowest and highest values reached so far. Daily dividend-adjusted closes from the drawdown "
             "history's start, " + _RISK_HINT_TAIL)
RISK_W1_HINT = (f"RiskW1: the same risk score on the weekly chart, as MT5 shows it on W1: this week's distance from "
                f"the {RISK_W1_MA}-week simple moving average (about 7.2 years), weighted by weekly bar index^0.395, "
                "between the lowest and highest values reached so far. Weekly dividend-adjusted closes of the drawdown "
                "history, the week in progress included, " + _RISK_HINT_TAIL)


def _risk_cell(entry: dict | None, tf: str = "D1") -> Tuple[str, str, str]:
    """RiskD1 (rk) or RiskW1 (rkw) cell of a matrix row: (data-sort, risk group, HTML).

    The pill carries what RISKZONE_SCRIPT's popup shows: score, band, today's close and the price of each
    level from 0.0 to 1.0. No score sorts after every score in ascending order (2), as the MT5 dashboard does."""
    key = "rk" if tf == "D1" else "rkw"
    risk = (entry or {}).get(key)
    if not risk:
        reason = (entry or {}).get(key + "_na") or "No drawdown history."
        return "2", "", f'<span class="dd-na" title="{escape(f"No Risk{tf} score. " + reason, quote=True)}">—</span>'
    score = float(risk["s"])
    band = int(risk["z"])
    levels = "|".join(_format_price(price) for price in risk["lv"])
    today = _format_price(risk["p"]) if risk.get("p") else ""
    label = f"Risk{tf} {score:.2f}, {RISK_BANDS[band]}. Show the price at each risk level."
    return (f"{score:.6f}", risk_band(score),
            f'<button type="button" class="dd-pill risk-pill rz-{band}" data-tf="{tf}" data-s="{score:.6f}" data-z="{band}" '
            f'data-p="{escape(today, quote=True)}" data-lv="{escape(levels, quote=True)}" data-n="{risk["n"]}" '
            f'data-from="{risk["from"]}" data-ma="{risk["ma"]}" aria-label="{escape(label, quote=True)}">'
            f'{score:.2f}</button>')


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
<div class="overview-section-heading overview-rank-heading">
<div><span>RANKINGS</span><h2>Opportunities and risks</h2><p>The five highest-ranked assets on each side, with weekly RSI, monthly RSI, and five-year drawdown.</p></div>
<div class="overview-heading-meta"><i></i> Top 5 per group</div>
</div>
<section class="desk-highlights overview-rankings" aria-label="Executive rankings">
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

    Renders a neutral dash pill when the RSI is missing (NaN) — e.g. a recently
    listed asset without enough months yet for the monthly reading."""
    if v is None or pd.isna(v):
        return (
            '<span class="rsi-meter" data-zone="na">'
            '<span class="rsi-pill" data-zone="na" title="Not enough history">—</span>'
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


CMC_GLOBAL_TICKERS = {str(a["ticker"]).upper() for a in assets if a.get("cmc_global")}


def _asset_links(ticker: str, setor: str, yahoo_symbol: object = None) -> tuple:
    """Build Yahoo Finance and TradingView URLs from display ticker + group.

    The DataFrame ticker is normalized for display, while ``Yahoo_Ticker`` keeps
    the raw symbol for special cases such as HYPE32196-USD.
    """
    tk = str(ticker).upper()
    raw_symbol = str(yahoo_symbol or "").strip()

    if tk in CMC_GLOBAL_TICKERS:
        # Not on Yahoo: no Yahoo link, and TradingView's own CRYPTOCAP index.
        return "", f"https://www.tradingview.com/chart/?symbol={quote('CRYPTOCAP:' + tk, safe='')}"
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
        tv_sym = {"BRL=X": "FX_IDC:USDBRL", "DXY": "TVC:DXY"}.get(tk)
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


# Industry-sector accent color, shared by the Sector Radar chips and the matrix's sector tags.
SECTOR_META = {
    "Technology":      "#43d7e8",
    "Semiconductors":  "#6fa8ff",
    "Financials":      "#35d08f",
    "Healthcare":      "#f472b6",
    "Consumer":        "#f1bc4b",
    "Industrials":     "#a78bfa",
    "Energy":          "#ff8a5c",
    "Utilities":       "#facc15",
    "Materials":       "#94a3b8",
    "Telecom & Media": "#22d3ee",
    "Agribusiness":    "#84cc16",
    "Real Estate":     "#e879a0",
}
SECTOR_DEFAULT_COLOR = "#94a3b8"
SECTOR_ALL_COLOR = "#43d7e8"


def _sector_badge(industria: str) -> str:
    """Sector tag for the matrix's Sector cell (equities only): a colored dot and the name."""
    if not industria:
        return ""
    color = SECTOR_META.get(industria, SECTOR_DEFAULT_COLOR)
    name = escape(industria)
    return (f'<span class="sec-tag" style="--sc:{color}" title="{escape(industria, quote=True)}">'
            f'<i></i><span>{name}</span></span>')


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


_RADAR_STAGE = """
<span class="matrix-radar-grid"></span>
<span class="matrix-radar-ring matrix-radar-ring-one"></span>
<span class="matrix-radar-ring matrix-radar-ring-two"></span>
<span class="matrix-radar-cross matrix-radar-cross-h"></span>
<span class="matrix-radar-cross matrix-radar-cross-v"></span>
<span class="matrix-radar-sweep"></span>
<span class="matrix-radar-point matrix-radar-point-one"></span>
<span class="matrix-radar-point matrix-radar-point-two"></span>
<span class="matrix-radar-point matrix-radar-point-three"></span>
<span class="matrix-radar-core"></span>
"""


def _build_sector_radar(df: pd.DataFrame) -> str:
    """Sector Radar: multi-select sector chips for BR/US equities plus the selection summary.

    Chips filter the matrix (state.sectors in RESEARCH_V2_SCRIPT); "All sectors" clears the
    selection. The summary (averages, signal counts, distribution bar) is filled by the
    script's syncSectorUI from the rendered rows, so it always matches the matrix.
    Returns an empty string when no equity has sector metadata."""
    eq = df[df["Setor"].isin(["Brasil", "EUA"]) & (df.get("Industria", "") != "")]
    if eq.empty:
        return ""
    order = eq.groupby("Industria").size().sort_values(ascending=False).index.tolist()
    total = len(eq)

    def chip(key: str, label: str, color: str, count: int, active: bool) -> str:
        return (f'<button aria-pressed="{"true" if active else "false"}" '
                f'class="radar-sector-chip{" active" if active else ""}" '
                f'data-sector-card="{escape(key, quote=True)}" style="--sc:{color}" '
                f'title="{escape(label, quote=True)}" type="button">'
                f'<span aria-hidden="true" class="radar-chip-dot"></span>'
                f'<span class="radar-chip-label">{escape(label)}</span>'
                f'<span class="radar-chip-count">{count}</span></button>')

    chips = chip("all", "All sectors", SECTOR_ALL_COLOR, total, True)
    for sec in order:
        chips += chip(sec, sec, SECTOR_META.get(sec, SECTOR_DEFAULT_COLOR),
                      int((eq["Industria"] == sec).sum()), False)

    return f'''
<section aria-labelledby="sectorRadarTitle" class="sector-radar" id="sectors">
<header class="sector-radar-head">
<div class="sector-radar-copy">
<span class="sector-radar-eyebrow">Sector radar</span>
<h2 id="sectorRadarTitle">Compare sectors and explore their stocks.</h2>
<p>Select one or more sectors to compare U.S. and Brazilian stocks and filter the asset matrix below.</p>
</div>
<div aria-hidden="true" class="sector-radar-ambient" id="sectorRadarAmbient" style="--context-color:{SECTOR_ALL_COLOR}">
<div class="sector-radar-ambient-stage">{_RADAR_STAGE}</div>
</div>
</header>
<div class="radar-unified-layout">
<section aria-labelledby="radarFilterTitle" class="radar-filter-column">
<div class="radar-column-heading">
<div>
<span class="radar-column-eyebrow">Sector navigation</span>
<h3 id="radarFilterTitle">Select sectors</h3>
</div>
<p>Select All sectors to clear your selection.</p>
</div>
<div aria-label="Select sectors" class="radar-sector-selector" id="radarSectorSelector">{chips}</div>
</section>
<section aria-labelledby="radarSectorName" class="radar-detail" id="radarDetail" style="--active-sector:{SECTOR_ALL_COLOR}">
<div class="radar-detail-main">
<div class="radar-detail-heading">
<div>
<span class="radar-detail-label">Sector focus</span>
<h3 id="radarSectorName">All sectors</h3>
<p id="radarSectorDescription">All stocks with sector coverage.</p>
</div>
<span class="radar-assets-badge" id="radarAssetCount">{total} assets</span>
</div>
<div aria-label="Selected sector summary" class="radar-metrics">
<article class="radar-metric">
<span>Weekly RSI</span><strong id="radarWeeklyAvg">—</strong><small>Group average</small>
</article>
<article class="radar-metric">
<span>Monthly RSI</span><strong id="radarMonthlyAvg">—</strong><small>Group average</small>
</article>
<article class="radar-metric radar-metric-lower">
<span>Buy signals</span><strong id="radarLowerCount">—</strong><small>Ultra Buy + Buy</small>
</article>
<article class="radar-metric radar-metric-upper">
<span>Overbought</span><strong id="radarUpperCount">—</strong><small>At or above threshold</small>
</article>
</div>
<div class="radar-distribution">
<div class="radar-distribution-head"><span>Signal distribution</span><strong id="radarDistributionContext">{total} assets</strong></div>
<div aria-label="Signal distribution" class="radar-zone-bar" id="radarZoneBar"></div>
<div class="radar-zone-legend">
<span><i class="z-ultra"></i>Ultra Buy <b id="radarUltraCount">0</b></span>
<span><i class="z-buy"></i>Buy <b id="radarBuyCount">0</b></span>
<span><i class="z-neutral"></i>Neutral <b id="radarNeutralCount">0</b></span>
<span><i class="z-sell"></i>Overbought <b id="radarSellCount">0</b></span>
</div>
</div>
</div>
</section>
</div>
</section>'''


def _build_sector_rows(df_sector: pd.DataFrame, market_key: str, dd_data: dict | None = None,
                       show_sector: bool = False, fund: dict | None = None,
                       beat_index: set[str] | None = None, badges: dict | None = None) -> str:
    dd_data = dd_data or {}
    beat_index = beat_index or set()
    badges = badges or {}
    fund_by = (fund or {}).get("by_ticker") or {}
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
            # Per-asset gates, monthly (buy_mensal) and RiskD1 (risk_d1): keep the rule
            # visible on the signal badge, and call out explicitly when a gate (not
            # the weekly RSI) holds the entry back.
            gate_raw = r.get("Buy_Mensal")
            gate = None if gate_raw is None or pd.isna(gate_raw) else int(gate_raw)
            rcap_raw = r.get("Risk_D1")
            rcap = None if rcap_raw is None or pd.isna(rcap_raw) else float(rcap_raw)
            sig_title = ""
            gate_badge = ""
            if gate is not None or rcap is not None:
                buy_thr = int(r.get("Buy_Threshold", 30))
                rsi_m_txt = "n/a" if pd.isna(rsi_m) else str(int(rsi_m))
                held = (
                    str(r["Signal"]) == "Neutral"
                    and not pd.isna(rsi_w) and int(rsi_w) <= buy_thr
                )
                blocked = held and gate is not None and (pd.isna(rsi_m) or int(rsi_m) > gate)
                now_raw = r.get("Risk_D1_Now")
                now = None if now_raw is None or pd.isna(now_raw) else float(now_raw)
                r_blocked = held and not blocked and rcap is not None and not _risk_gate_open(now, rcap)
                if blocked:
                    title_txt = (
                        f"Buy blocked by the monthly filter: weekly RSI {int(rsi_w)} is inside "
                        f"the buy zone (≤ {buy_thr}) but monthly RSI {rsi_m_txt} > {gate} (buy_mensal)"
                    )
                elif r_blocked:
                    title_txt = (
                        f"Buy blocked by the RiskD1 filter: weekly RSI {int(rsi_w)} is inside the buy zone "
                        f"(≤ {buy_thr}) but RiskD1 {'n/a' if now is None else f'{now:.2f}'} > {rcap:.2f} (risk_d1)"
                    )
                else:
                    title_txt = (
                        f"Entry rule for this asset: weekly RSI ≤ {buy_thr}"
                        + ("" if gate is None else f" AND monthly RSI ≤ {gate} (buy_mensal filter)")
                        + ("" if rcap is None else f" AND RiskD1 ≤ {rcap:.2f} (risk_d1 filter)")
                    )
                sig_title = f' title="{escape(title_txt, quote=True)}"'
                if gate is not None:
                    gate_badge += f'<i class="mgate{" mgate-block" if blocked else ""}">M{gate}</i>'
                if rcap is not None:
                    gate_badge += f'<i class="mgate{" mgate-block" if r_blocked else ""}">D1≤{rcap:.2f}</i>'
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
            c10_attr = ""  # under 10 years of history: excluded whenever a 10Y CAGR filter is active
            c5_attr = ""  # under 5 years of history: ranked last by Filter Setup Buy
            rsiw_attr = "" if pd.isna(rsi_w) else f"{float(rsi_w):.1f}"
            zone_sort = "1"  # no drawdown history: below "no zone" (0) when sorted deepest-first
            zone_attr = ""  # outside every zone: hidden whenever a DD Zone filter choice is active
            zone_cell = '<span class="zone-pill zone-none">N/A</span>'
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
                    else f'<span class="zone-pill zone-none" title="{escape(zone_title, quote=True)}">N/A</span>'
                )
                chart_cell = (
                    f'<button class="dd-ico" type="button" data-dd="{escape(tkey, quote=True)}" '
                    f'title="Historical drawdown" aria-label="Historical drawdown of {escape(str(r["Name"]), quote=True)}">'
                    f'{_DD_ICON}</button>'
                )
                backtest_cell = (
                    f'<button class="bt-ico" type="button" data-bt="{escape(tkey, quote=True)}" '
                    f'title="Open RSI backtest" aria-label="Open RSI backtest for {escape(str(r["Name"]), quote=True)}">'
                    f'{_BT_ICON}</button>'
                )
            else:
                chart_cell = '<span class="dd-na">—</span>'
                backtest_cell = '<span class="dd-na">—</span>'
            industria = str(r.get("Industria", "")) if show_sector else ""
            sector_attr = f' data-sector="{escape(industria, quote=True)}"' if show_sector else ""
            asset_name = str(r["Name"])
            favorite = "s" if r.get("Favorite", False) else "n"
            hold = "s" if r.get("Hold", False) else "n"
            beat = "s" if tkey in beat_index else "n"
            favorite_icon = (
                '<span class="favorite-star" role="img" aria-label="Favorite" title="Favorite">★</span>'
                if favorite == "s" else ""
            )
            priority = _buy_priority(market_key, dd_entry, rsi_w)
            priority_cell = (
                f'<span class="priority-stars" role="img" aria-label="Priority {priority} of 5" '
                f'title="{priority}/5 · {PRIORITY_HINT}">{"★" * priority}'
                f'<span class="unfilled">{"☆" * (5 - priority)}</span></span>'
            )
            name_inner = (
                f'<span class="cn-txt" title="{escape(asset_name, quote=True)}">'
                f'{escape(asset_name)}</span>'
            )
            sector_html = _sector_badge(industria) if industria else '<span class="sec-na">-</span>'
            sector_sort = industria.lower() if industria else ""
            fund_sort, fund_attr, fund_cell = _fund_cell(tkey, fund_by.get(tkey))
            badge_line = _badge_line(tkey, badges.get(tkey))
            risk_sort, risk_attr, risk_cell = _risk_cell(dd_entry, "D1")
            riskw_sort, riskw_attr, riskw_cell = _risk_cell(dd_entry, "W1")
            rows_html += f'''
            <tr class="asset-row" data-favorite="{favorite}" data-hold="{hold}" data-beat-index="{beat}" data-signal="{r['Signal']}" data-market="{escape(market_key)}"{sector_attr} data-ticker="{escape(str(r['Ticker']).lower())}" data-name="{escape(str(r['Name']).lower())}" data-peak-close="{escape(peak_close, quote=True)}" data-peak-date="{escape(peak_date, quote=True)}" data-dd="{escape(_format_percent(drawdown), quote=True)}" data-cagr="{cagr_attr}" data-cagr10="{c10_attr}" data-cagr5="{c5_attr}" data-rsiw="{rsiw_attr}" data-ddzone="{zone_attr}" data-riskband="{risk_attr}" data-riskwband="{riskw_attr}" data-fund="{fund_attr}" data-yahoo="{escape(yahoo_url, quote=True)}" data-tv="{escape(tv_url or '', quote=True)}">
              <td class="col-tk"><span class="tk-badge">{escape(str(r['Ticker']))}</span></td>
              <td class="col-name{" bdg-cell" if badge_line else ""}" data-sort="{escape(asset_name, quote=True)}"><div class="name-cell">{favorite_icon}{name_inner}</div>{badge_line}</td>
              <td class="col-sector" data-sort="{escape(sector_sort, quote=True)}">{sector_html}</td>
              <td class="col-price">{_format_price(r['Weekly_Close'])}</td>
              <td class="col-rsi">{_rsi_meter(rsi_w)}</td>
              <td class="col-rsi">{_rsi_meter(rsi_m)}</td>
              <td class="col-dd"><span class="dd-pill {dd_cls}" title="{escape(peak_meta, quote=True)}">{_format_percent(drawdown)}</span></td>
              <td class="col-zone" data-sort="{zone_sort}">{zone_cell}</td>
              <td class="col-risk" data-sort="{risk_sort}">{risk_cell}</td>
              <td class="col-risk col-riskw" data-sort="{riskw_sort}">{riskw_cell}</td>
              <td class="col-chart">{chart_cell}</td>
              <td class="col-backtest">{backtest_cell}</td>
              <td class="col-cagr" data-sort="{window_cells[5][0]}">{window_cells[5][1]}</td>
              <td class="col-cagr" data-sort="{window_cells[10][0]}">{window_cells[10][1]}</td>
              <td class="col-cagr" data-sort="{cagr_sort}">{cagr_cell}</td>
              <td class="col-fund" data-sort="{fund_sort}">{fund_cell}</td>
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


def _apply_risk_gate(df: pd.DataFrame, dd_data: dict) -> pd.DataFrame:
    """The per-asset RiskD1 gate (``risk_d1``, the rows' Risk_D1) on the live signal.

    finance_stocks computes the signal before the drawdown history exists, so a Buy or UltraBuy of a gated asset
    turns Neutral here when today's RiskD1 (the matrix column, on two decimals) is above the cap or missing.
    Risk_D1_Now keeps the score for the signal badge and the near-trigger list."""
    if "Risk_D1" not in df.columns:
        return df
    df = df.copy()
    now = []
    for idx, r in df.iterrows():
        raw = r.get("Risk_D1")
        cap = None if raw is None or pd.isna(raw) else float(raw)
        risk = (dd_data.get(str(r["Ticker"])) or {}).get("rk") or {}
        score = risk.get("s")
        now.append(score)
        if cap is not None and str(r["Signal"]) in ("Buy", "UltraBuy") and not _risk_gate_open(score, cap):
            df.at[idx, "Signal"] = "Neutral"
    df["Risk_D1_Now"] = now
    return df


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
            <span class="highlight-chip chip-market">{escape(_market_title(c["market"]))}</span>{rsi_chip}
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
        rcap_raw = r.get("Risk_D1")
        rcap = None if rcap_raw is None or pd.isna(rcap_raw) else float(rcap_raw)
        rsi_m = r.get("Monthly_RSI")
        month_held = gate is not None and (rsi_m is None or pd.isna(rsi_m) or int(rsi_m) > gate)
        if rcap is not None and rsi <= buy and not month_held:
            # risk_d1 gate: the weekly trigger fired but today's RiskD1 is above the cap.
            now_raw = r.get("Risk_D1_Now")
            out.append({
                "ticker": str(r["Ticker"]),
                "name": str(r["Name"]),
                "market": str(r.get("Setor", "")),
                "rsi": rsi,
                "dist": 0,
                "direction": "Buy",
                "blocked": True,
                "risk": None if now_raw is None or pd.isna(now_raw) else float(now_raw),
                "risk_cap": rcap,
            })
            continue
        if gate is not None and rsi <= buy:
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
        # Weekly trigger already hit; the buy_mensal or the risk_d1 gate holds the entry.
        if "risk_cap" in c:
            r_txt = "n/a" if c.get("risk") is None else f'{c["risk"]:.2f}'
            dist_html = f'waiting D1 &le; {c["risk_cap"]:.2f} (D1 {r_txt})'
            why = f'RiskD1 &le; {c["risk_cap"]:.2f} (risk_d1 filter)'
        else:
            m_txt = "n/a" if c.get("monthly") is None else c["monthly"]
            dist_html = f'waiting M &le; {c["cap"]} (M {m_txt})'
            why = f'monthly RSI &le; {c["cap"]} (buy_mensal filter)'
        return f'''
      <div class="highlight-row wc-row" data-goto="{escape(c["ticker"], quote=True)}" title="Weekly RSI {c["rsi"]} is inside the buy zone, but the entry requires {why}. Click to locate in the RSI Matrix">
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


def _dd_week_diagnostics(entry: dict, today: date) -> tuple[str, bool, str]:
    """Latest observed week, absolute staleness, and execution candidates by week."""
    obs = entry.get("obs", "1" * len(entry["p"]))
    start = date.fromisoformat(entry["start"])
    last = obs.rfind("1")
    complete = entry.get("nc", len(obs))
    last_complete = obs.rfind("1", 0, complete)
    cutoff = today - timedelta(days=7 if entry["grupo"] == "Cripto" else 5)
    expected = cutoff - timedelta(days=cutoff.weekday())
    closed_week = start + timedelta(weeks=last_complete)
    stale = last_complete < 0 or (expected - closed_week).days >= 14
    week_label = start + timedelta(weeks=last)
    offsets = entry.get("sd", "")
    day = offsets[last:last + 1]
    displayed = (week_label + timedelta(days=int(day))).isoformat() if day.isdigit() else f"Week of {week_label}"
    types = entry.get("ot", "")[:complete]
    weekly, closing = types.count("W"), types.count("C")
    counts = (f"Observed open {types.count('O')} · Fallback {weekly + closing} "
              f"({weekly} weekly open, {closing} close) · Proxy {types.count('P') + types.count('I')}")
    return displayed, stale, counts


def _build_data_contract(df: pd.DataFrame, dd_data: dict, missing: dict | None = None,
                         today: date | None = None, fund: dict | None = None) -> str:
    """Build a per-asset, evidence-based data diagnostic for this exact run."""
    configured = [(_configured_ticker(asset), asset) for asset in assets]
    rendered = {str(row["Ticker"]): row for _, row in df.iterrows()}
    today = today or datetime.now(timezone.utc).date()
    missing = missing or {}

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
        quality_text = ""
        execution_counts = "—"

        if row is None:
            alerts.append("MISSING_ASSET")
            severity, status = "error", "Missing"
        elif entry is None:
            alerts.append("MISSING_DD_HISTORY")
            if ticker in missing:
                alerts.append(missing[ticker][0])
            severity, status = ("info", "Limited") if "SHORT_HISTORY" in alerts else ("warn", "Review")
        else:
            source = str(entry.get("fonte", "Yahoo"))
            if "fallback" in source.lower():
                alerts.append("FALLBACK_USED")
            if float(entry.get("years", 0.0) or 0.0) < 5.0:
                alerts.append("SHORT_HISTORY")
            try:
                as_of_text, stale, execution_counts = _dd_week_diagnostics(entry, today)
                if stale:
                    alerts.append("STALE_DATA")
            except ValueError:
                alerts.append("AS_OF_UNAVAILABLE")
                as_of_text = "—"
            # Drawdown-history notes: critical ones distort the percentiles and the Results.
            quality = entry.get("dq") or []
            alerts.extend(item["code"] for item in quality)
            critical = [item["text"] for item in quality if item.get("level") == "critical"]
            warnings = [item["text"] for item in quality if item.get("level") == "warn"]
            visible_info = [item["text"] for item in quality if item.get("level") == "info" and
                            (item["code"] in {"DAILY_BASIS_MISMATCH", "INVALID_OHLC", "ARCHIVE_PROVENANCE", "STORED_HISTORY",
                                              "ARCHIVE_COVERAGE", "ARCHIVE_PENDING", "DISTRIBUTION_COVERAGE"}
                             or (asset.get("setor") == "Brasil" and item["code"] == "WEEKS_FILLED"))]
            quality_text = " ".join(warnings + visible_info)

            if critical:
                severity, status = "warn", "Critical data"
            elif warnings or "STALE_DATA" in alerts or "AS_OF_UNAVAILABLE" in alerts:
                severity, status = "warn", "Review"
            elif "FALLBACK_USED" in alerts:
                severity, status = "info", "Fallback"
            elif "SHORT_HISTORY" in alerts:
                severity, status = "info", "Limited"

        rsi_source = "CoinMarketCap" if asset.get("cmc_global") else "Yahoo"
        if row is None:
            source_text = f"{rsi_source} RSI / no usable snapshot"
            as_of_text = "—"
            bars_text = "0"
            adjustment = "—"
            impact = "Excluded from breadth and signal counts."
        elif entry is None:
            source_text = f"{rsi_source} RSI / DD unavailable"
            as_of_text = "—"
            bars_text = "—"
            adjustment = "—"
            impact = missing[ticker][1] if ticker in missing else "RSI remains usable; historical risk metrics are unavailable."
        else:
            dd_source = str(entry.get("fonte", "Yahoo"))
            source_text = f"{rsi_source} RSI / {dd_source} DD"
            bars = int(entry.get("bars", len(entry.get("p", []))) or 0)
            years = float(entry.get("years", 0.0) or 0.0)
            bars_text = f"{bars} weekly / {years:.1f}y"
            adjustment = str(entry.get("adjustment") or "Not reported")
            if critical:
                impact = " ".join(critical)
            elif "STALE_DATA" in alerts or "AS_OF_UNAVAILABLE" in alerts:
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
            "quality_text": quality_text,
            "execution_counts": execution_counts,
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
    critical_count = sum(item["status"] == "Critical data" for item in diagnostics)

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
    cmc_note = (
        f", except {' and '.join(sorted(CMC_GLOBAL_TICKERS))}, built from CoinMarketCap and CoinMetrics"
        if CMC_GLOBAL_TICKERS else ""
    )
    latest_label = f"Week of {reference_date}" if reference_date else "unavailable"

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
            <td>{escape(item["execution_counts"])}</td>
            <td><code>{escape(alert_text)}</code><div class="dq-muted">{escape(item["quality_text"])}</div></td>
            <td class="dq-muted">{escape(item["impact"])}</td>
            <td>{action}</td>
          </tr>''')

    bovdb_credit = ""
    if any("BovDB" in entry.get("fonte", "") for entry in dd_data.values()):
        bovdb_credit = (
            '<p>Archived Brazilian OHLC from <a href="https://doi.org/10.7910/DVN/TMB4IG">'
            'BovDB V2, Souza et al. (2024)</a>, normalized and filtered for this dashboard. '
            '<a href="https://creativecommons.org/licenses/by-nc/4.0/">CC BY-NC 4.0</a>.</p>'
        )
    return f'''
<section class="data-contract-board" id="data-contract" aria-label="Data contract diagnostics">
  <div class="dq-shell">
    <div class="dq-head">
      <div>
        <div class="eyebrow">Data contract · current run</div>
        <h2>Coverage, history, source, and adjustment diagnostics.</h2>
        <p>Calculated from the same inputs that generated this dashboard. Yahoo series are auto-adjusted; split events are not independently verified.</p>
        {bovdb_credit}
      </div>
      <div class="dq-verdict {verdict_class}">
        <span>{escape(verdict_label)}</span>
        <strong>{escape(verdict_detail)}</strong>
      </div>
    </div>
    <div class="dq-stats dq-stats7" aria-label="Data quality summary">
      <div class="dq-stat"><strong>{expected_count}</strong><span>Configured</span></div>
      <div class="dq-stat is-ok"><strong>{rendered_count}</strong><span>Rendered</span></div>
      <div class="dq-stat {'is-error' if missing_count else 'is-ok'}"><strong>{missing_count}</strong><span>Missing</span></div>
      <div class="dq-stat {'is-ok' if dd_ready_count == rendered_count else 'is-warn'}"><strong>{dd_ready_count}</strong><span>DD histories</span></div>
      <div class="dq-stat {'is-info' if fallback_count else 'is-ok'}"><strong>{fallback_count}</strong><span>Fallback sources</span></div>
      <div class="dq-stat {'is-warn' if short_history_count else 'is-ok'}"><strong>{short_history_count}</strong><span>Short histories</span></div>
      <div class="dq-stat {'is-warn' if critical_count else 'is-ok'}"><strong>{critical_count}</strong><span>Critical data</span></div>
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
        <p>RSI snapshots come from Yahoo{cmc_note}. Historical DD uses Yahoo or CoinMetrics, with fallback and Brazilian adjustment-break cleanup recorded per asset.</p>
        <dl><dt>Adjusted series</dt><dd>{adjusted_count}</dd><dt>Break trims</dt><dd>{cleaned_count}</dd></dl>
      </article>
      {_build_fund_quality_card(df, fund if fund is not None else load_fundamentals(), today)}
    </div>
    <div class="dq-table-wrap">
      <table class="dq-table">
        <thead><tr><th>Asset</th><th>Status</th><th>Source / Series</th><th>Last observed</th><th>Bars / Horizon</th><th>Adjustment</th><th>Execution by completed week</th><th>Alerts</th><th>Decision impact</th><th></th></tr></thead>
        <tbody>{''.join(table_rows)}</tbody>
      </table>
    </div>
  </div>
</section>'''


CAGR_FILTER_STEPS = (0, 5, 10, 15, 20)


# Matrix command bar: one menu per filter, then Setup Buy and the lists on the same row.
MXC_ZONES = (("P75", "#6fa8ff", "Shallow"), ("P90", "#f1bc4b", "Deep"), ("P95", "#f06f68", "Deepest"))
MXC_SIGNALS = (
    ("UltraBuy", "Ultra Buy", "#35d08f", "Weekly buy, monthly confirms"),
    ("Buy", "Buy", "#4ed7a4", "Weekly RSI in the buy zone"),
    ("Neutral", "Neutral", "#6fa8ff", "No RSI signal"),
    ("Sell", "Overbought", "#f06f68", "Weekly RSI above the sell line"),
)
MXC_MARKETS = {  # key: (short label for the menu button, color)
    "indices": ("Indices", "#8ab5ff"), "cripto": ("Crypto", "#f59e42"), "eua": ("U.S.", "#5b8cff"),
    "etf": ("ETFs", "#43d7e8"), "commodities": ("Commodities", "#e9b949"), "brasil": ("Brazil", "#35d08f"),
    "moeda": ("Currencies", "#b396ff"),
}
MXC_ICONS = {
    "market": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3.2 3 14.8 0 18M12 3c-3 3.2-3 14.8 0 18"/></svg>',
    "signal": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12h4l3-7 4 14 3-7h6"/></svg>',
    "zone": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6l6 6 4-4 8 8"/><path d="M15 16h6v-6"/></svg>',
    "cagr": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 18l6-6 4 4 8-8"/><path d="M15 8h6v6"/></svg>',
    "fund": '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2.8l2.8 5.8 6.3.9-4.6 4.4 1.1 6.3L12 17.2 6.4 20.2l1.1-6.3L2.9 9.5l6.3-.9z"/></svg>',
    "risk": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 17a8 8 0 0 1 16 0"/><path d="M12 17l4-5"/></svg>',
}
# RiskD1/RiskW1 groups: key, color, label (menu button, chip), description. Bounds on the two-decimal score.
MXC_RISK = (("low", "#1fd17a", f"≤ {RISK_LOW:.2f}", "Low risk"),
            ("mid", "#6fa8ff", f"{RISK_LOW:.2f}–{RISK_HIGH:.2f}", "Middle"),
            ("high", "#f8613a", f"≥ {RISK_HIGH:.2f}", "High risk"))
MXC_MENUS = (  # key, label, color, default value, menu description, width class
    ("market", "Market", "#5ed6e8", "All markets", "Scope the matrix to one or more markets.", "w2"),
    ("signal", "Signal", "#8ab5ff", "All signals", "Weekly and monthly RSI, including the bar in progress.", "w2"),
    ("zone", "DD Zone", "#fc8786", "All zones", "Current drawdown vs. the asset’s full history.", ""),
    ("risk", "Risk", "#ff9d5c", "All levels", "RiskD1 and RiskW1, 0 to 1, grouped at the MT5 alert levels. Both sets combine.", ""),
    ("cagr", "CAGR", "#56dfa9", "Any", "One minimum per set. Both sets combine when active.", "w3"),
    ("fund", "Fundamentals", "#f1bc4b", "All ratings", "Conservative rating from filed statements (CVM, SEC, BCB).", ""),
)


MATRIX_COMMAND_CSS = r"""
/* ===== Matrix command bar (RSI Opportunity Matrix filters) =====
   The .fbtn buttons keep the legacy filter bindings; #matrix scoping resets their older styles. */
body.fm #matrix.matrix-intro{overflow:visible;z-index:20}
body.fm #matrix .matrix-radar-visual{overflow:hidden}
#matrix .mxc{position:relative;z-index:2;margin-top:18px}
#matrix .mxc .fbtn{all:unset;box-sizing:border-box;position:relative;cursor:pointer;font-family:var(--font);color:var(--rm-text);-webkit-tap-highlight-color:transparent}
#matrix .mxc .fbtn[hidden]{display:none!important}
#matrix .mxc :is(.fbtn,.mxc-trig,.mxc-lnk,.mxc-done,.mxc-reset,.mxc-chip button):focus-visible{outline:2px solid var(--rm-cyan);outline-offset:2px}
#matrix .mxc-bar{position:relative;display:flex;align-items:stretch;gap:8px;padding:9px;border:1px solid var(--thin);border-radius:14px;background:linear-gradient(180deg,#0b1620,#08111a)}
#matrix .mxc-bar .setup-set{display:contents}
/* Menu buttons */
#matrix .mxc-trig{position:relative;flex:var(--grow,1) 1 0;min-width:0;display:flex;align-items:center;gap:10px;padding:7px 32px 7px 8px;border-radius:10px;text-align:left;cursor:pointer;font-family:var(--font);
  border:1px solid color-mix(in srgb,var(--mk) 34%,transparent);
  background:linear-gradient(160deg,color-mix(in srgb,var(--mk) 13%,#0d1823),color-mix(in srgb,var(--mk) 4%,#0b141d));transition:border-color .16s,background .16s,transform .16s}
#matrix .mxc-trig::after{content:"";position:absolute;right:13px;top:50%;width:7px;height:7px;border-right:2px solid var(--mk);border-bottom:2px solid var(--mk);opacity:.85;transform:translateY(-70%) rotate(45deg);transition:transform .16s}
#matrix .mxc-trig[aria-expanded="true"]::after{transform:translateY(-20%) rotate(225deg)}
#matrix .mxc-ic{flex:none;display:grid;place-items:center;width:30px;height:30px;border-radius:8px;color:var(--mk);background:color-mix(in srgb,var(--mk) 16%,transparent);box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--mk) 30%,transparent)}
#matrix .mxc-ic svg{width:17px;height:17px}
#matrix .mxc-tx{display:grid;gap:1px;min-width:0}
#matrix .mxc-tx small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:800 .68rem var(--mono);letter-spacing:.11em;text-transform:uppercase;color:var(--mk)}
#matrix .mxc-val{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.86rem;font-weight:700;color:#d3dde6}
#matrix .mxc-badge{position:absolute;top:-7px;right:-6px;min-width:20px;height:20px;padding:0 6px;border-radius:10px;display:grid;place-items:center;font:800 .68rem var(--mono);color:#061016;background:var(--mk);box-shadow:0 0 12px color-mix(in srgb,var(--mk) 60%,transparent)}
#matrix .mxc-badge[hidden]{display:none}
#matrix .mxc-trig:hover{border-color:color-mix(in srgb,var(--mk) 65%,transparent);transform:translateY(-1px)}
#matrix .mxc-trig:is(.is-set,[aria-expanded="true"]){border-color:var(--mk);background:linear-gradient(160deg,color-mix(in srgb,var(--mk) 24%,#0d1823),color-mix(in srgb,var(--mk) 8%,#0b141d));box-shadow:0 0 0 1px color-mix(in srgb,var(--mk) 25%,transparent),0 8px 24px color-mix(in srgb,var(--mk) 12%,transparent)}
#matrix .mxc-trig.is-set .mxc-val{color:#fff}
/* Setup Buy, Favorites, Hold */
#matrix .mxc .mxc-tog{flex:none;display:inline-flex;align-items:center;gap:7px;padding:0 12px;border-radius:10px;white-space:nowrap;font-size:.86rem;font-weight:750;transition:border-color .16s,background .16s,transform .16s;
  color:color-mix(in srgb,var(--c) 75%,#fff);border:1px solid color-mix(in srgb,var(--c) 38%,transparent);
  background:linear-gradient(160deg,color-mix(in srgb,var(--c) 14%,#0d1823),color-mix(in srgb,var(--c) 4%,#0b141d))}
#matrix .mxc .mxc-tog .fc{font:800 .74rem var(--mono);padding:2px 7px;border-radius:6px;color:var(--c);background:color-mix(in srgb,var(--c) 15%,transparent)}
#matrix .mxc .mxc-ck{display:grid;place-items:center;width:18px;height:18px;border-radius:50%;border:1.5px solid color-mix(in srgb,var(--c) 60%,transparent);font-size:.7rem;font-weight:900;line-height:1}
#matrix .mxc .mxc-star{color:var(--c)}
#matrix .mxc .mxc-tog:hover{border-color:color-mix(in srgb,var(--c) 70%,transparent);transform:translateY(-1px)}
#matrix .mxc .mxc-tog.active{color:#061016;border-color:var(--c);background:linear-gradient(160deg,color-mix(in srgb,var(--c) 92%,#fff),var(--c));box-shadow:0 0 0 1px color-mix(in srgb,var(--c) 45%,transparent),0 8px 26px color-mix(in srgb,var(--c) 30%,transparent)}
#matrix .mxc .mxc-tog.active .fc{color:#061016;background:rgba(6,16,22,.16)}
#matrix .mxc .mxc-tog.active .mxc-ck{background:#061016;border-color:#061016;color:var(--c)}
#matrix .mxc .mxc-tog.active .mxc-ck::before{content:"✓"}
#matrix .mxc .mxc-tog.active .mxc-star{color:#061016}
/* Menus */
#matrix .mxc-pop{position:absolute;z-index:30;top:calc(100% + 10px);left:0;width:400px;max-width:calc(100vw - 32px);border-radius:14px;overflow:hidden;
  border:1px solid color-mix(in srgb,var(--mk) 35%,transparent);background:#0c1620;box-shadow:0 24px 60px rgba(0,0,0,.6),0 0 0 1px rgba(0,0,0,.4)}
#matrix .mxc-pop[hidden]{display:none}
#matrix .mxc-pop.w2{width:520px}
#matrix .mxc-pop.w3{width:600px}
#matrix .mxc-ph{display:flex;align-items:center;gap:12px;padding:14px 16px;background:linear-gradient(120deg,color-mix(in srgb,var(--mk) 18%,#0c1620),#0c1620 75%);border-bottom:1px solid color-mix(in srgb,var(--mk) 20%,transparent)}
#matrix .mxc-ph h3{margin:0;font:800 .82rem var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--mk)}
#matrix .mxc-ph p{margin:2px 0 0;font-size:.78rem;line-height:1.4;color:#8d9fb0}
#matrix .mxc-sel{margin-left:auto;font:700 .72rem var(--mono);color:var(--mk);white-space:nowrap}
#matrix .mxc-pb{padding:14px 16px}
#matrix .mxc-pf{display:flex;align-items:center;justify-content:space-between;padding:10px 16px;border-top:1px solid var(--thin);background:#0a131c}
#matrix .mxc-lnk{border:0;background:none;cursor:pointer;font:700 .76rem var(--mono);color:var(--rm-dim)}
#matrix .mxc-lnk:hover{color:var(--rm-text)}
#matrix .mxc-done{border:0;border-radius:8px;padding:7px 16px;cursor:pointer;font:800 .8rem var(--font);color:#061016;background:var(--mk)}
#matrix .mxc-done:hover{filter:brightness(1.1)}
#matrix .mxc .fbtn .fc{margin:0;opacity:1}
#matrix .mxc .mxc-bar>.mxc-pop .fbtn.active::before{content:"✓";position:absolute;top:10px;right:12px;width:18px;height:18px;border-radius:50%;display:grid;place-items:center;font-size:.7rem;font-weight:900;color:#061016;background:var(--c)}
#matrix .mxc .mxc-bar>.mxc-pop .mxc-rung.active::before{content:none}
#matrix .mxc .mxc-bar>.mxc-pop .mxc-mk.active::before{top:-7px;right:-7px}
#matrix .mxc .mxc-bar>.mxc-pop .mxc-mk-all.active::before{content:none}
#matrix .mxc .mxc-bar>.mxc-pop :is(.mxc-zone,.mxc-fund).active::before{top:50%;transform:translateY(-50%)}
#matrix .mxc-bar :is(.mxc-zone,.mxc-fund) .fc{font-variant-numeric:tabular-nums}
/* Market tiles */
#matrix .mxc-mgrid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
#matrix .mxc .mxc-mk{display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:6px 9px;padding:10px 12px;border-radius:10px;border:1px solid var(--thin);background:#0f1b26;transition:border-color .14s,background .14s}
#matrix .mxc .mxc-mk-all{grid-column:1/-1}
#matrix .mxc-dot{width:9px;height:9px;border-radius:50%;background:var(--c);box-shadow:0 0 8px var(--c)}
#matrix .mxc-mk .mxc-nm{font-size:.86rem;font-weight:700;color:#dbe4ec}
#matrix .mxc .mxc-mk .fc{font:800 .95rem var(--mono);color:var(--c)}
#matrix .mxc-pop .mxc-mk .mxc-meter{grid-column:1/-1;height:4px}
#matrix .mxc .mxc-mk:hover{border-color:color-mix(in srgb,var(--c) 50%,transparent)}
#matrix .mxc .mxc-mk.active{border-color:var(--c);background:color-mix(in srgb,var(--c) 13%,#0f1b26)}
/* Proportion bars */
#matrix .mxc-pop .mxc-meter{display:block;height:8px;border-radius:4px;background:#182633;overflow:hidden;padding:0;border:0}
#matrix .mxc-pop .mxc-meter i{display:block;height:100%;border-radius:inherit;background:var(--c);opacity:.8}
/* Signal tiles */
#matrix .mxc-sgrid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
#matrix .mxc .mxc-sig{display:grid;gap:3px;padding:12px 14px;border-radius:11px;border:1px solid color-mix(in srgb,var(--c) 28%,transparent);background:linear-gradient(160deg,color-mix(in srgb,var(--c) 10%,#0f1b26),#0f1b26 70%);transition:border-color .14s,background .14s}
#matrix .mxc-sig .mxc-nm{font-size:.88rem;font-weight:800;color:var(--c)}
#matrix .mxc .mxc-sig .fc{font:800 1.6rem var(--mono);line-height:1.05;color:var(--c)}
#matrix .mxc-sig small{font-size:.74rem;line-height:1.35;color:#8193a5}
#matrix .mxc .mxc-sig:hover{border-color:color-mix(in srgb,var(--c) 60%,transparent)}
#matrix .mxc .mxc-sig.active{border-color:var(--c);background:linear-gradient(160deg,color-mix(in srgb,var(--c) 24%,#0f1b26),color-mix(in srgb,var(--c) 6%,#0f1b26));box-shadow:0 0 22px color-mix(in srgb,var(--c) 16%,transparent)}
/* DD Zone */
#matrix .mxc-scale{position:relative;height:8px;border-radius:4px;margin:4px 4px 26px;background:linear-gradient(90deg,#1d2a36 0 40%,#6fa8ff 55%,#f1bc4b 78%,#f06f68)}
#matrix .mxc-scale span{position:absolute;top:12px;transform:translateX(-50%);font:800 .68rem var(--mono);color:var(--c)}
#matrix .mxc-scale span::before{content:"";position:absolute;left:50%;top:-14px;width:2px;height:10px;background:var(--c);transform:translateX(-50%)}
#matrix .mxc-scale em{position:absolute;top:12px;left:0;font:600 .68rem var(--mono);font-style:normal;color:var(--rm-dim)}
#matrix .mxc-zlist{display:grid;gap:8px}
#matrix .mxc .mxc-zone{display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:12px;padding:11px 40px 11px 12px;border-radius:11px;border:1px solid color-mix(in srgb,var(--c) 28%,transparent);background:linear-gradient(160deg,color-mix(in srgb,var(--c) 9%,#0f1b26),#0f1b26 70%);transition:border-color .14s,background .14s}
#matrix .mxc-gauge{display:flex;align-items:flex-end;gap:3px;height:24px}
#matrix .mxc-gauge i{width:7px;border-radius:2px;background:#22313f}
#matrix .mxc-gauge i:nth-child(1){height:40%}
#matrix .mxc-gauge i:nth-child(2){height:70%}
#matrix .mxc-gauge i:nth-child(3){height:100%}
#matrix .mxc-gauge i.f{background:var(--c);box-shadow:0 0 6px color-mix(in srgb,var(--c) 60%,transparent)}
#matrix .mxc-zone strong{font:800 .95rem var(--mono);color:var(--c)}
#matrix .mxc-zone strong small{display:block;font:500 .74rem var(--font);color:#8193a5}
#matrix .mxc .mxc-zone .fc{font:800 1.2rem var(--mono);color:var(--c)}
#matrix .mxc .mxc-zone:hover{border-color:color-mix(in srgb,var(--c) 60%,transparent)}
#matrix .mxc .mxc-zone.active{border-color:var(--c);background:linear-gradient(160deg,color-mix(in srgb,var(--c) 22%,#0f1b26),color-mix(in srgb,var(--c) 6%,#0f1b26))}
#matrix .mxc-note{margin:10px 2px 0;font-size:.74rem;color:var(--rm-dim)}
/* CAGR ladders */
#matrix .mxc-lads{display:grid;grid-template-columns:1fr 1fr;gap:16px}
#matrix .mxc .mxc-lad{display:block;margin:0;padding:0;border:0;background:none}
#matrix .mxc-lad h4{display:flex;justify-content:space-between;align-items:baseline;margin:0 0 8px;font:800 .74rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:#bff5dc}
#matrix .mxc-lad h4 small{font:500 .72rem var(--font);letter-spacing:0;text-transform:none;color:var(--rm-dim)}
#matrix .mxc .mxc-rung{--c:#35d08f;display:grid;grid-template-columns:18px 54px 1fr 36px;align-items:center;gap:9px;width:100%;padding:6px 8px;margin-bottom:3px;border-radius:8px;border:1px solid transparent;transition:background .12s}
#matrix .mxc-rd{width:15px;height:15px;border-radius:50%;border:1.5px solid #3b5a50;box-sizing:border-box}
#matrix .mxc-lb{font:800 .8rem var(--mono);color:#7fe3b6}
#matrix .mxc-pop .mxc-rung .mxc-meter{background:#14231d}
#matrix .mxc-pop .mxc-rung .mxc-meter i{opacity:1;background:linear-gradient(90deg,#1f8a5e,#35d08f)}
#matrix .mxc .mxc-rung .fc{font:800 .78rem var(--mono);color:#35d08f;text-align:right}
#matrix .mxc .mxc-rung:hover{background:rgba(53,208,143,.06)}
#matrix .mxc .mxc-rung.active{border-color:#35d08f;background:rgba(53,208,143,.13)}
#matrix .mxc .mxc-rung.active .mxc-rd{border-color:#35d08f;background:#35d08f;box-shadow:inset 0 0 0 3px #0c1620}
#matrix .mxc .mxc-rung.active :is(.mxc-lb,.fc){color:#8ff0c3}
#matrix .mxc .mxc-rung.is-below :is(.mxc-lb,.fc){color:#4d6a5e}
#matrix .mxc-pop .mxc-rung.is-below .mxc-meter i{background:#24392f}
/* Fundamentals */
#matrix .mxc-flist{display:grid;gap:6px}
#matrix .mxc .mxc-fund{--c:#f1bc4b;display:grid;grid-template-columns:96px 1fr 40px;align-items:center;gap:12px;padding:9px 40px 9px 12px;border-radius:10px;border:1px solid rgba(241,188,75,.18);background:linear-gradient(160deg,rgba(241,188,75,.06),#0f1b26 70%);transition:border-color .14s,background .14s}
#matrix .mxc-stars{font-size:1rem;letter-spacing:2px;color:#f1bc4b;text-shadow:0 0 8px rgba(241,188,75,.35)}
#matrix .mxc-stars u{text-decoration:none;color:#2a3744;text-shadow:none}
#matrix .mxc-pop .mxc-fund .mxc-meter{background:#221d10}
#matrix .mxc-pop .mxc-fund .mxc-meter i{opacity:1;background:linear-gradient(90deg,#a87b22,#f1bc4b)}
#matrix .mxc .mxc-fund .fc{font:800 1rem var(--mono);color:#f1bc4b;text-align:right}
#matrix .mxc .mxc-fund.is-na{--c:#9cabb9;border-color:rgba(156,171,185,.18);background:#0f1b26}
#matrix .mxc-fund.is-na .mxc-stars{font:800 .82rem var(--mono);letter-spacing:.04em;color:#9cabb9;text-shadow:none}
#matrix .mxc-pop .mxc-fund.is-na .mxc-meter i{background:#4a5967}
#matrix .mxc .mxc-fund.is-na .fc{color:#9cabb9}
#matrix .mxc .mxc-fund:hover{border-color:color-mix(in srgb,var(--c) 55%,transparent)}
#matrix .mxc .mxc-fund.active{border-color:var(--c);background:linear-gradient(160deg,color-mix(in srgb,var(--c) 18%,#0f1b26),color-mix(in srgb,var(--c) 5%,#0f1b26))}
/* Readout: sentence, chips, Clear filters */
#matrix .mxc-read{display:flex;align-items:center;gap:10px 12px;flex-wrap:wrap;margin-top:12px;font-size:.88rem;color:var(--rm-muted)}
#matrix .mxc-sent b{font-family:var(--mono);color:var(--rm-text)}
#matrix .mxc-sent em{font-style:normal;font-weight:700;color:var(--cc)}
#matrix .mxc-chips{display:flex;flex-wrap:wrap;gap:6px;margin-left:auto}
#matrix .mxc-chip{display:inline-flex;align-items:center;gap:6px;padding:5px 6px 5px 10px;border-radius:999px;font-size:.76rem;font-weight:650;color:#eef6fa;border:1px solid color-mix(in srgb,var(--cc) 45%,transparent);background:color-mix(in srgb,var(--cc) 11%,transparent)}
#matrix .mxc-chip i{font-style:normal;font:700 .68rem var(--mono);letter-spacing:.06em;text-transform:uppercase;color:var(--cc)}
#matrix .mxc-chip button{display:grid;place-items:center;width:20px;height:20px;padding:0;border:0;border-radius:50%;cursor:pointer;background:rgba(255,255,255,.08);color:#dff;font-size:.85rem;line-height:1}
#matrix .mxc-chip button:hover{background:rgba(240,111,104,.35)}
#matrix .mxc-reset{display:inline-flex;align-items:center;gap:6px;padding:7px 13px;border:1px solid rgba(148,163,184,.2);border-radius:999px;cursor:pointer;background:rgba(255,255,255,.025);color:#a4b4c3;font:750 .76rem var(--font);transition:color .18s,border-color .18s,background .18s}
#matrix .mxc-reset:hover{color:#fff;border-color:rgba(67,215,232,.45);background:rgba(67,215,232,.08)}
#matrix .mxc-chips:empty+.mxc-reset{margin-left:auto}
#matrix .mxc-scrim{display:none}
@media(max-width:1700px){
  #matrix .mxc-trig .mxc-ic{display:none}
  #matrix .mxc-trig{padding-left:12px}
  #matrix .mxc .mxc-tog{padding:0 10px;gap:6px}
  #matrix .mxc .mxc-tog .mxc-ck{display:none}
}
/* Six menus and five toggles need about 1540px on one row: below that the toggles take a second row. */
@media(max-width:1540px) and (min-width:761px){
  #matrix .mxc-bar{flex-wrap:wrap}
  #matrix .mxc-trig{flex:1 1 calc(100% / 6 - 8px)}
  #matrix .mxc .mxc-tog{flex:1 1 calc(20% - 8px);justify-content:center;min-height:44px}
}
@media(max-width:1000px) and (min-width:761px){
  #matrix .mxc-trig{flex:1 1 calc(100% / 3 - 8px)}
}
@media(max-width:760px){
  #matrix .mxc-bar{flex-wrap:wrap}
  #matrix .mxc-trig{flex:1 1 calc(50% - 8px)}
  #matrix .mxc .mxc-tog{flex:1 1 calc(50% - 8px);justify-content:center;min-height:46px}
  #matrix .mxc-pop,#matrix .mxc-pop.w2,#matrix .mxc-pop.w3{position:fixed;left:0!important;right:0;bottom:0;top:auto;width:100%;max-width:none;max-height:80vh;overflow:auto;border-radius:18px 18px 0 0}
  #matrix .mxc-lads{grid-template-columns:1fr}
  #matrix .mxc-scrim:not([hidden]){display:block;position:fixed;inset:0;z-index:25;background:rgba(0,0,0,.55)}
  #matrix .mxc-chips{margin-left:0}
  /* The mobile dock sits in the topbar's stacking context: hide it while a menu sheet is open. */
  body.fm.mxc-open .fm-dock .v2nav{visibility:hidden}
}
@media(prefers-reduced-motion:reduce){#matrix .mxc *{transition:none!important}}
"""

MATRIX_COMMAND_SCRIPT = r"""
(function(){
  "use strict";
  // Menus, button labels and the readout of the matrix command bar. The filter state
  // itself lives in RESEARCH_V2_SCRIPT; this script only clicks its buttons and reads them.
  const root = document.querySelector('#matrix .mxc');
  if(!root) return;
  const bar = root.querySelector('.mxc-bar');
  const scrim = root.querySelector('.mxc-scrim');
  const sentence = document.getElementById('mxcSentence');
  const chipsBox = document.getElementById('mxcChips');
  const countEl = document.getElementById('mxFilterCount');
  const search = document.getElementById('globalSearch');
  const total = document.querySelectorAll('.asset-row').length;
  const COLOR = {market:'#5ed6e8', signal:'#8ab5ff', zone:'#fc8786', cagr:'#56dfa9', fund:'#f1bc4b', risk:'#ff9d5c',
    setup:'#35d08f', fav:'#f1bc4b', hold:'#48c8dc', beat:'#79d9a8', sector:'#43d7e8', search:'#9cabb9'};
  const ALL = '.fbtn[data-market="all"],.fbtn[data-filter="all"],.fbtn[data-ddzone="all"],.fbtn[data-cagr="all"],.fbtn[data-cagr10="all"],.fbtn[data-fund="all"],.fbtn[data-riskband="all"],.fbtn[data-riskwband="all"]';
  let open = null;
  let chipActions = [];
  const trig = k => bar.querySelector('.mxc-trig[data-pop="' + k + '"]');
  const panel = k => bar.querySelector('.mxc-pop[data-pop-panel="' + k + '"]');
  const mobile = () => window.matchMedia('(max-width:760px)').matches;

  function place() {
    if(!open) return;
    const p = panel(open), t = trig(open);
    p.style.left = mobile() ? '' : Math.max(0, Math.min(t.offsetLeft, bar.clientWidth - p.offsetWidth)) + 'px';
  }
  function setOpen(key, focusBack) {
    const prev = open;
    if(prev) { panel(prev).hidden = true; trig(prev).setAttribute('aria-expanded', 'false'); }
    open = key;
    scrim.hidden = !key;
    document.body.classList.toggle('mxc-open', !!key);
    if(key) {
      panel(key).hidden = false;
      trig(key).setAttribute('aria-expanded', 'true');
      place();
      const first = panel(key).querySelector('.mxc-pb .fbtn:not([hidden])');
      if(first) first.focus({preventScroll: true});
    } else if(prev && focusBack) {
      trig(prev).focus({preventScroll: true});
    }
  }
  bar.addEventListener('click', e => {
    const t = e.target.closest('.mxc-trig');
    if(t) { setOpen(open === t.dataset.pop ? null : t.dataset.pop); return; }
    const reset = e.target.closest('[data-pop-reset]');
    if(reset) { reset.closest('.mxc-pop').querySelectorAll(ALL).forEach(b => b.click()); return; }
    if(e.target.closest('[data-pop-close]')) setOpen(null, true);
  });
  scrim.addEventListener('click', () => setOpen(null, false));
  document.addEventListener('click', e => {
    if(!open) return;
    const path = e.composedPath();
    if(path.includes(panel(open)) || path.includes(trig(open))) return;
    setOpen(null, false);
  });
  // Capture phase: Escape closes the menu without also clearing the search box.
  window.addEventListener('keydown', e => {
    if(e.key === 'Escape' && open) { e.preventDefault(); e.stopPropagation(); setOpen(null, true); }
  }, true);
  window.addEventListener('resize', place);

  const picked = attr => [...bar.querySelectorAll('.fbtn[' + attr + '].active')].filter(b => b.getAttribute(attr) !== 'all');
  const fullName = b => (b.querySelector('.mxc-nm') || b).textContent.trim();
  function setTrigger(key, value, n) {
    const t = trig(key), v = t.querySelector('.mxc-val'), badge = t.querySelector('.mxc-badge');
    v.textContent = value || v.dataset.default;
    t.classList.toggle('is-set', n > 0);
    badge.hidden = !n;
    badge.textContent = n || '';
    panel(key).querySelector('.mxc-sel').textContent = n ? (key === 'cagr' ? value : n + ' selected') : 'All';
  }
  function chip(parts, key, label, text, remove) {
    parts.push({key, label, text, remove});
  }
  function refresh() {
    bar.querySelectorAll('.mxc-pop .fbtn, .setup-set .fbtn').forEach(b => b.setAttribute('aria-pressed', String(b.classList.contains('active'))));
    const many = list => list.length <= 2 ? list.join(', ') : list.length + ' selected';
    const markets = picked('data-market'), signals = picked('data-filter'), zones = picked('data-ddzone'), funds = picked('data-fund'), risks = picked('data-riskband'), riskws = picked('data-riskwband');
    const hist = picked('data-cagr')[0], ten = picked('data-cagr10')[0];
    setTrigger('market', many(markets.map(b => b.dataset.label)), markets.length);
    setTrigger('signal', many(signals.map(b => b.dataset.label)), signals.length);
    setTrigger('zone', many(zones.map(b => b.dataset.label)), zones.length);
    setTrigger('fund', many(funds.map(b => b.dataset.label)), funds.length);
    const riskParts = [risks.length ? 'D1 ' + many(risks.map(b => b.dataset.label)) : '',
                       riskws.length ? 'W1 ' + many(riskws.map(b => b.dataset.label)) : ''].filter(Boolean);
    setTrigger('risk', riskParts.join(' · '), riskParts.length);
    const cagr = [hist ? 'Hist > ' + hist.dataset.cagr + '%' : '', ten ? '10Y > ' + ten.dataset.cagr10 + '%' : ''].filter(Boolean);
    setTrigger('cagr', cagr.join(' · '), cagr.length);
    bar.querySelectorAll('.mxc-lad').forEach(lad => {
      const on = lad.querySelector('.mxc-rung.active');
      const min = on ? parseFloat(on.dataset.cagr ?? on.dataset.cagr10) : null;
      lad.querySelectorAll('.mxc-rung').forEach(r => r.classList.toggle('is-below', min !== null && parseFloat(r.dataset.cagr ?? r.dataset.cagr10) < min));
    });

    const parts = [];
    const clickAll = sel => () => bar.querySelector(sel).click();
    const setups = [...bar.querySelectorAll('.fbtn[data-setup].active')];
    if(setups.length) {
      setups.forEach(b => chip(parts, 'setup', 'Setup Buy', b.dataset.label, () => b.click()));
    } else {
      if(markets.length) chip(parts, 'market', 'Market', markets.map(fullName).join(' or '), clickAll('.fbtn[data-market="all"]'));
      if(signals.length) chip(parts, 'signal', 'Signal', signals.map(b => b.dataset.label).join(' or '), clickAll('.fbtn[data-filter="all"]'));
      if(zones.length) chip(parts, 'zone', 'DD Zone', zones.map(b => b.dataset.label).join(' or '), clickAll('.fbtn[data-ddzone="all"]'));
      if(hist) chip(parts, 'cagr', 'CAGR Hist', '> ' + hist.dataset.cagr + '%', clickAll('.fbtn[data-cagr="all"]'));
      if(ten) chip(parts, 'cagr', 'CAGR 10Y', '> ' + ten.dataset.cagr10 + '%', clickAll('.fbtn[data-cagr10="all"]'));
      if(funds.length) chip(parts, 'fund', 'Fundamentals', funds.map(b => b.dataset.label).join(' or '), clickAll('.fbtn[data-fund="all"]'));
      if(risks.length) chip(parts, 'risk', 'RiskD1', risks.map(b => b.dataset.label).join(' or '), clickAll('.fbtn[data-riskband="all"]'));
      if(riskws.length) chip(parts, 'risk', 'RiskW1', riskws.map(b => b.dataset.label).join(' or '), clickAll('.fbtn[data-riskwband="all"]'));
    }
    const fav = document.getElementById('favoritesOnly'), hold = document.getElementById('holdOnly');
    if(fav.classList.contains('active')) chip(parts, 'fav', 'List', '★ Favorites', () => fav.click());
    if(hold.classList.contains('active')) chip(parts, 'hold', 'List', 'Hold', () => hold.click());
    const beat = document.getElementById('beatIndexOnly');
    if(beat.classList.contains('active')) chip(parts, 'beat', 'List', 'Beat Index', () => beat.click());
    const sectors = [...document.querySelectorAll('.radar-sector-chip.active')].filter(c => c.dataset.sectorCard !== 'all');
    if(sectors.length) {
      const allCard = document.querySelector('.radar-sector-chip[data-sector-card="all"]');
      chip(parts, 'sector', 'Sector', sectors.map(c => c.title).join(' or '), () => allCard && allCard.click());
    }
    const query = search ? search.value.trim() : '';
    if(query) chip(parts, 'search', 'Search', '“' + query + '”', () => { search.value = ''; search.dispatchEvent(new Event('input', {bubbles: true})); });

    const shown = parseInt(countEl.textContent, 10);
    const n = Number.isFinite(shown) ? shown : total;
    sentence.replaceChildren();
    const b = document.createElement('b');
    if(!parts.length) {
      b.textContent = total;
      sentence.append('Showing all ', b, ' assets. Open a menu or start from Setup Buy.');
    } else {
      b.textContent = n;
      sentence.append('Showing ', b, ' of ' + total + ' assets — ');
      parts.forEach((p, i) => {
        const em = document.createElement('em');
        em.style.setProperty('--cc', COLOR[p.key]);
        em.textContent = p.key === 'setup' ? p.text + ' preset' : (p.label === 'List' ? p.text : p.label + ' ' + p.text);
        sentence.append(em, i < parts.length - 1 ? ', ' : '.');
      });
    }
    chipActions = parts.map(p => p.remove);
    chipsBox.replaceChildren(...parts.map((p, i) => {
      const el = document.createElement('span');
      el.className = 'mxc-chip';
      el.style.setProperty('--cc', COLOR[p.key]);
      const tag = document.createElement('i');
      tag.textContent = p.label;
      const x = document.createElement('button');
      x.type = 'button';
      x.dataset.chip = i;
      x.setAttribute('aria-label', 'Remove ' + p.label + ' filter');
      x.textContent = '×';
      el.append(tag, p.text, x);
      return el;
    }));
  }
  chipsBox.addEventListener('click', e => {
    const x = e.target.closest('button[data-chip]');
    if(x && chipActions[+x.dataset.chip]) chipActions[+x.dataset.chip]();
  });
  // Every filter change ends in RESEARCH_V2_SCRIPT rewriting the result count.
  new MutationObserver(refresh).observe(countEl, {childList: true, characterData: true, subtree: true});
  refresh();
})();
"""


MATRIX_BADGES_CSS = r"""
/* Matrix badges under the asset name (docs/matrix.md, Badges) */
body.fm .t-assets .asset-row td.col-name.bdg-cell{padding-top:3px;padding-bottom:3px;line-height:1.15}
.t-assets .col-name .bdg-line{display:flex;align-items:center;gap:4px;margin-top:3px}
.bdg{display:inline-grid;place-items:center;flex:none;width:18px;height:18px;padding:0;border:1px solid color-mix(in srgb,var(--c) 36%,transparent);border-radius:6px;
  background:color-mix(in srgb,var(--c) 13%,transparent);color:var(--c);cursor:help;transition:background .12s,border-color .12s}
.bdg svg,.bdg-lg svg{width:12px;height:12px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.bdg:is(:hover,:focus-visible){background:color-mix(in srgb,var(--c) 28%,transparent);border-color:var(--c);outline:none}
.bdg.rn{width:auto;min-width:18px;gap:1px;padding:0 4px 0 3px;grid-auto-flow:column;background:color-mix(in srgb,var(--c) 9%,transparent)}
.bdg.rn b{font:800 .66rem/1 var(--mono);color:var(--c)}
.bdg-top.r1{--c:#f1bc4b}
.bdg-top.r2{--c:#c5d0de}
.bdg-top.r3{--c:#d69560}
.bdg-top:is(.r4,.r5){--c:#9aa8b8}
.bdg-beat{--c:#79d9a8}
.bdg-safe1{--c:#2ede6e}
.bdg-safe2{--c:#78ad8a}
.bdg-safe3{--c:#efd047}
.bdg-dip{--c:#ff6472}
.bdg-long{--c:#a78bfa}
body.theme-light .bdg-top.r1{--c:#c08a12}
body.theme-light .bdg-top.r2{--c:#7d8a9b}
body.theme-light .bdg-top.r3{--c:#b06a2e}
body.theme-light .bdg-top:is(.r4,.r5){--c:#5f6b7a}
body.theme-light .bdg-beat{--c:#1d9a68}
body.theme-light .bdg-safe1{--c:#03a646}
body.theme-light .bdg-safe2{--c:#5a7b6b}
body.theme-light .bdg-safe3{--c:#b38000}
body.theme-light .bdg-dip{--c:#d63a4a}
body.theme-light .bdg-long{--c:#6d4fd1}
#matrix .bdg-legend{display:flex;flex-wrap:wrap;align-items:center;gap:10px 18px;margin-top:12px;padding-top:12px;border-top:1px solid var(--rm-line);color:var(--rm-muted);font-size:.76rem}
#matrix .bdg-legend .bdg-lt{font:800 .64rem var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--rm-dim)}
#matrix .bdg-lg{display:inline-flex;align-items:center;gap:7px;padding:0;border:0;background:none;color:var(--rm-text);font:inherit;font-size:.76rem;font-weight:600;line-height:1.2;cursor:help}
#matrix .bdg-lg .bdg{pointer-events:none}
#matrix .bdg-lg b{font:700 .7rem var(--mono);color:var(--rm-muted)}
#matrix .bdg-lg:is(:hover,:focus-visible) span{text-decoration:underline dotted;text-underline-offset:3px;outline:none}
#bdgTip{position:fixed;z-index:10050;left:0;top:0;pointer-events:none;color:var(--rm-text);opacity:0;visibility:hidden;transform:translateY(4px);transition:opacity .12s,transform .12s,visibility .12s;
  --bc-stock:#2bb077;--bc-pos:#2bb077;--bc-neg:#f2555a;--bc-idx:#338ced;
  width:min(304px,calc(100vw - 16px));max-width:none;padding:0;overflow:hidden;border-radius:14px;
  border:1px solid #273340;
  background:linear-gradient(180deg,rgba(255,255,255,.045) 0,rgba(255,255,255,0) 78px),var(--rm-surface,#111820);
  box-shadow:0 20px 50px rgba(0,0,0,.55),inset 0 1px 0 rgba(255,255,255,.03);font-size:.76rem;line-height:1.4}
#bdgTip .bc-hd{display:flex;align-items:center;gap:10px;padding:13px 14px 10px}
#bdgTip .bc-ic{flex:none;display:grid;place-items:center;width:30px;height:30px;border-radius:9px;color:var(--c);
  background:color-mix(in srgb,var(--c) 16%,transparent);border:1px solid color-mix(in srgb,var(--c) 42%,transparent)}
#bdgTip .bc-ic svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
#bdgTip .bc-tt{min-width:0}
#bdgTip .bc-tt b{display:block;font-size:.86rem;font-weight:800;color:var(--rm-text);letter-spacing:-.01em}
#bdgTip .bc-tt small{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.7rem;color:var(--rm-muted)}
#bdgTip .bc-tk{margin-left:auto;flex:none;padding:3px 7px;border:1px solid var(--rm-line);border-radius:6px;background:rgba(255,255,255,.04);font:700 .66rem var(--mono);color:var(--rm-muted)}
#bdgTip .bc-bd{padding:0 14px 12px}
#bdgTip .bc-lead{margin:0 0 11px;color:var(--rm-muted);font-size:.76rem;line-height:1.45}
#bdgTip .bc-lead b{color:var(--rm-text);font-weight:700}
#bdgTip .bc-ft{padding:8px 14px 9px;border-top:1px solid var(--rm-line);background:rgba(0,0,0,.14);font-size:.68rem;color:var(--rm-dim);line-height:1.4}
/* stock vs index rows */
#bdgTip .bc-key{display:flex;gap:12px;margin:0 0 7px;font-size:.68rem;color:var(--rm-muted)}
#bdgTip .bc-key i{display:inline-block;width:10px;height:4px;margin-right:5px;border-radius:2px;vertical-align:middle;background:var(--bc-stock)}
#bdgTip .bc-key i.ix,#bdgTip .bc-bar.ix span i{background:var(--bc-idx)}
#bdgTip .bc-cr{display:grid;grid-template-columns:62px 1fr 62px;align-items:center;gap:8px;padding:6px 0;border-top:1px solid color-mix(in srgb,var(--rm-line) 70%,transparent)}
#bdgTip .bc-cl{font:700 .7rem var(--mono);color:var(--rm-muted)}
#bdgTip .bc-bars{display:grid;gap:3px}
#bdgTip .bc-bar{display:grid;grid-template-columns:1fr 50px;align-items:center;gap:6px}
#bdgTip .bc-bar span{height:5px;border-radius:3px;background:rgba(255,255,255,.05);overflow:hidden}
#bdgTip .bc-bar span i{display:block;height:100%;border-radius:3px;background:var(--bc-stock)}
#bdgTip .bc-bar em{font:700 .7rem var(--mono);font-style:normal;text-align:right;color:var(--rm-text)}
#bdgTip .bc-bar.ix em{color:var(--rm-text);font-weight:600}
#bdgTip .bc-edge{justify-self:end;padding:3px 6px;border-radius:6px;background:rgba(43,176,119,.16);font:800 .68rem var(--mono);color:#79d9a8;white-space:nowrap}
/* sector rank */
#bdgTip .bc-rank{display:flex;align-items:center;gap:12px;margin:0 0 12px}
#bdgTip .bc-rank>b{font:800 1.7rem/1 var(--mono);color:var(--rm-text);letter-spacing:-.04em}
#bdgTip .bc-rank div{min-width:0;font-size:.74rem;color:var(--rm-muted);line-height:1.35}
#bdgTip .bc-rank div strong{display:block;color:var(--rm-text);font-weight:700}
#bdgTip .bc-strip{display:grid;gap:2px;margin:0 0 4px}
#bdgTip .bc-strip i{height:8px;border-radius:2px;background:rgba(255,255,255,.07)}
#bdgTip .bc-strip i.zone{background:rgba(255,255,255,.3)}
#bdgTip .bc-strip i.el{background:rgba(255,255,255,.15)}
#bdgTip .bc-strip i.me{background:var(--bc-stock);box-shadow:0 0 0 1px rgba(43,176,119,.6)}
#bdgTip .bc-strip-l{display:grid;margin:0 0 12px;font:600 .64rem var(--mono);color:var(--rm-dim);white-space:nowrap}
#bdgTip .bc-strip-l .z{color:var(--rm-muted);text-align:center}
#bdgTip .bc-strip-l .e{justify-self:end;text-align:right}
/* Safe1Y, Safe2Y and Safe3Y horizons */
#bdgTip .bc-hz{display:grid;grid-template-columns:30px 1fr 44px 58px;align-items:center;gap:8px;padding:6px 0;border-top:1px solid color-mix(in srgb,var(--rm-line) 70%,transparent)}
#bdgTip .bc-hz:first-of-type{border-top:0}
#bdgTip .bc-seg{display:grid;gap:2px}
#bdgTip .bc-seg i{height:8px;border-radius:2px;background:var(--bc-pos)}
#bdgTip .bc-hz .n{font:700 .7rem var(--mono);color:var(--rm-text);text-align:right}
#bdgTip .bc-hz .lo{font:600 .68rem var(--mono);color:var(--rm-muted);text-align:right}
#bdgTip .bc-colh{display:grid;grid-template-columns:30px 1fr 44px 58px;gap:8px;margin:0 0 2px;font-size:.64rem;color:var(--rm-dim);text-transform:uppercase;letter-spacing:.06em}
#bdgTip .bc-colh span:nth-child(n+3){text-align:right}
/* Deep Dip chart */
#bdgTip .bc-dd{position:relative;height:78px;margin:2px 0 4px;padding-left:34px}
#bdgTip .bc-dd .bars{position:absolute;left:34px;right:0;top:0;bottom:0;display:grid;align-items:start}
#bdgTip .bc-dd .bars i{justify-self:center;width:100%;max-width:22px;border-radius:0 0 3px 3px;background:#5a6778}
#bdgTip .bc-dd .bars i.deep{background:var(--bc-neg)}
#bdgTip .bc-dd .base{position:absolute;left:34px;right:0;top:0;border-top:1px solid var(--rm-muted)}
#bdgTip .bc-dd .thr{position:absolute;left:34px;right:0;border-top:1px dashed var(--bc-neg)}
#bdgTip .bc-dd .ax{position:absolute;left:0;width:30px;transform:translateY(-50%);font:600 .64rem var(--mono);color:var(--rm-dim);text-align:right}
#bdgTip .bc-dd .ax.t{color:var(--bc-neg)}
#bdgTip .bc-yrs{display:flex;justify-content:space-between;margin:9px 0 10px 34px;font:600 .64rem var(--mono);color:var(--rm-dim)}
#bdgTip .bc-stats{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin:0 0 10px}
#bdgTip .bc-stats div{padding:7px 8px;border:1px solid var(--rm-line);border-radius:9px;background:rgba(255,255,255,.025)}
#bdgTip .bc-stats small{display:block;font-size:.64rem;color:var(--rm-muted);margin-bottom:2px}
#bdgTip .bc-stats b{font:800 .84rem var(--mono);color:var(--rm-text)}
#bdgTip .bc-stats b.hot{color:var(--bc-neg)}
#bdgTip .bc-rec{display:grid;gap:7px;padding:9px 10px;border-radius:9px;background:rgba(255,255,255,.035);font-size:.74rem;color:var(--rm-muted)}
#bdgTip .bc-rec b{color:var(--rm-text)}
#bdgTip .bc-rec .bc-mini{display:grid}
#bdgTip .bc-rec .bc-mini i{height:8px;border-radius:2px;background:#5a6778}
#bdgTip .bc-rec .bc-mini i.up{background:var(--bc-pos)}
/* Long Recovery key-value rows */
#bdgTip .bc-kv{display:flex;justify-content:space-between;align-items:baseline;gap:14px;padding:7px 0;border-top:1px solid color-mix(in srgb,var(--rm-line) 70%,transparent);font-size:.74rem;color:var(--rm-muted)}
#bdgTip .bc-kv b{font:700 .74rem var(--mono);color:var(--rm-text);white-space:nowrap}
#bdgTip .bc-kv b.neg{color:var(--bc-neg)}
/* legend card */
#bdgTip .bc-rule{margin:0;color:var(--rm-muted);font-size:.76rem;line-height:1.5}
#bdgTip.on{opacity:1;visibility:visible;transform:none}
body.theme-light #bdgTip{box-shadow:0 18px 44px rgba(15,30,45,.18)}
/* Long Recovery: the longest and the current stretch against the 9-year line */
#bdgTip .bc-lr{position:relative;margin:2px 0 12px}
#bdgTip .bc-lrr{display:grid;grid-template-columns:54px 1fr;align-items:center;gap:8px;padding:4px 0}
#bdgTip .bc-lrr>span{font:700 .68rem var(--mono);color:var(--rm-muted)}
#bdgTip .bc-lrt{position:relative;height:10px;border-radius:3px;background:rgba(255,255,255,.05)}
#bdgTip .bc-lrt i{position:absolute;left:0;top:0;bottom:0;border-radius:3px;background:var(--c)}
#bdgTip .bc-lrt i.now{background:color-mix(in srgb,var(--c) 55%,transparent)}
#bdgTip .bc-lrt b{position:absolute;top:-3px;bottom:-3px;border-left:1px dashed var(--bc-neg)}
#bdgTip .bc-lrs{position:relative;height:14px;margin-left:62px;font:600 .64rem var(--mono);color:var(--rm-dim)}
#bdgTip .bc-lrs span{position:absolute;top:2px;transform:translateX(-50%);white-space:nowrap}
#bdgTip .bc-lrs span:first-child{transform:none}
#bdgTip .bc-lrs span:last-child{transform:translateX(-100%)}
#bdgTip .bc-lrs span.t{color:var(--bc-neg)}
"""

MATRIX_BADGES_SCRIPT = r"""
/* Matrix badges: the card of each badge under the asset names (matrix and Backtest Results) and of the legend, from
   MATRIX_BADGES. Hover with a mouse, tap on touch, Enter or Space from the keyboard; a badge never expands or opens its row. */
(function(){
  var D=window.MATRIX_BADGES,R=D&&D.rows;
  if(!R)return;
  var esc=function(s){return String(s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});};
  var sp=function(v){v=Number(v);return (v>0?'+':v<0?'\u2212':'')+Math.abs(v).toFixed(1)+'%';};
  var pp=function(v){v=Math.round(v*10)/10;return (v>0?'+':v<0?'\u2212':'')+Math.abs(v).toFixed(1)+' pp';};
  /* the edge of the shown CAGRs; when they round to the same value, the unrounded excess with two decimals */
  var edge=function(a,b,x){return Math.abs(a-b)<0.05&&x!=null?(x>0?'+':x<0?'\u2212':'')+Math.abs(x).toFixed(2)+' pp':pp(a-b);};
  var yrs=function(v){return Number(v).toFixed(1)+' years';};
  var kv=function(a,b,cls){return '<div class="bc-kv"><span>'+a+'</span><b'+(cls?' class="'+cls+'"':'')+'>'+b+'</b></div>';};
  var IDX_COLOR={Ibovespa:'#e76624'};  /* the market colors of the Backtest Results tab; SPY blue */
  function cmpRows(rows,idx){
    var c=IDX_COLOR[idx]||'#338ced';
    var mx=Math.max.apply(null,rows.map(function(r){return Math.max(Math.abs(r[2]),Math.abs(r[3]));}))||1;
    var w=function(v){return v>0?Math.max(3,v/mx*100):0;};
    return '<div class="bc-key" style="--bc-idx:'+c+'"><span><i></i>This stock</span><span><i class="ix"></i>'+esc(idx)+'</span></div>'+rows.map(function(r){
      return '<div class="bc-cr" style="--bc-idx:'+c+'"><span class="bc-cl">'+r[0]+(r[1]?'<small style="display:block;font-size:.62rem;font-weight:600;color:var(--rm-dim)">'+r[1]+'</small>':'')+'</span><div class="bc-bars">'+
        '<div class="bc-bar"><span><i style="width:'+w(r[2])+'%"></i></span><em>'+sp(r[2])+'</em></div>'+
        '<div class="bc-bar ix"><span><i style="width:'+w(r[3])+'%"></i></span><em>'+sp(r[3])+'</em></div></div>'+
        '<span class="bc-edge">'+edge(r[2],r[3],r[4])+'</span></div>';}).join('');
  }
  function body(k,d){
    if(k==='top'){
      /* the sector's stocks: eligible first (podium, then the rest), then those that missed the 5Y or 10Y test */
      var strip='';for(var i=1;i<=d.n;i++)strip+='<i class="'+(i===d.rank?'me':i<=Math.min(d.of,d.e)?'zone':i<=d.e?'el':'')+'"></i>';
      var cols='grid-template-columns:repeat('+d.n+',1fr)';
      return {t:'Top '+d.of+' in sector',b:
        '<div class="bc-rank"><b>#'+d.rank+'</b><div><strong>of '+d.e+' eligible '+(d.e===1?'stock':'stocks')+'</strong>'+esc(d.mk)+' '+esc(d.sec)+' &middot; '+d.n+' in the sector</div></div>'+
        '<div class="bc-strip" style="'+cols+'">'+strip+'</div>'+
        '<div class="bc-strip-l" style="'+cols+'"><span class="z" style="grid-column:1 / span '+Math.min(d.of,d.e)+'">top '+d.of+'</span>'+
          (d.n>d.e?'<span class="e" style="grid-column:'+(d.e+1)+' / span '+(d.n-d.e)+'">not eligible</span>':'')+'</div>'+
        cmpRows([['5Y','',d.c5,d.i5,d.x5],['10Y','',d.c10,d.ib,d.x10]],d.idx),
        f:'Eligible: CAGR above '+esc(d.idx)+' over both 5Y and 10Y. Ranked by the 10Y CAGR.'};
    }
    if(k==='beat')return {t:esc(D.names.beat),b:'<p class="bc-lead">Total-return CAGR above <b>'+esc(d.idx)+'</b> in all three windows, each ending this week.</p>'+
      cmpRows([['5Y','',d['5y'].a,d['5y'].b,d['5y'].x],['10Y','',d['10y'].a,d['10y'].b,d['10y'].x],['Hist','since '+String(d.hist.from).slice(0,4),d.hist.a,d.hist.b,d.hist.x]],d.idx),
      f:'Edge: stock minus index, in percentage points per year. Dividends included.'};
    if(/^safe\d$/.test(k)){
      var rows='';
      Object.keys(d.h).forEach(function(y){
        var p=d.h[y][0],n=d.h[y][1],seg='';for(var i=0;i<n;i++)seg+='<i></i>';
        rows+='<div class="bc-hz"><span class="bc-cl">'+y+'</span><div class="bc-seg" style="grid-template-columns:repeat('+n+',1fr);gap:'+(n>24?1:2)+'px">'+seg+'</div>'+
          '<span class="n">'+p+'/'+n+'</span><span class="lo">'+sp(d.w[y])+'</span></div>';
      });
      return {t:esc(D.names[k]),b:'<p class="bc-lead">Every RSI entry held <b>'+d.y+(d.y>1?' years':' year')+' or more</b> ended <b>positive</b>.</p>'+
        '<div class="bc-colh"><span></span><span>Entries</span><span>Positive</span><span>Weakest</span></div>'+rows,
        f:'Weakest: the lowest return among the entries closed at that horizon. Same entries as the RSI backtest.'};
    }
    if(k==='dip'){
      var scale=Math.max(40,Math.ceil(Math.max.apply(null,d.m.map(Math.abs))/10)*10),H=78,thr=(30/scale*H).toFixed(1);
      var bars=d.m.map(function(m){return '<i class="'+(m<=-30?'deep':'')+'" style="height:'+(Math.abs(m)/scale*H).toFixed(1)+'px"></i>';}).join('');
      var up=d.rec.filter(function(r){return r;}).length,mini=d.rec.map(function(r){return '<i class="'+(r?'up':'')+'"></i>';}).join('');
      return {t:esc(D.names.dip),b:
        '<p class="bc-lead">After the RSI buy signal the price often kept falling: in <b>'+d.k+' of '+d.n+'</b> entries it dropped <b>30% or more</b> within the next 12 months.</p>'+
        '<div class="bc-key" style="margin-bottom:6px"><span>Worst fall within 1 year of each entry</span></div>'+
        '<div class="bc-dd"><span class="base"></span><span class="thr" style="top:'+thr+'px"></span>'+
          '<span class="ax" style="top:0">0%</span><span class="ax t" style="top:'+thr+'px">\u221230%</span><span class="ax" style="top:'+H+'px">\u2212'+scale+'%</span>'+
          '<div class="bars" style="grid-template-columns:repeat('+d.m.length+',1fr);column-gap:'+(d.m.length>24?1:3)+'px">'+bars+'</div></div>'+
        '<div class="bc-yrs"><span>'+d.y0+'</span><span>'+d.n+' entries</span><span>'+d.y1+'</span></div>'+
        '<div class="bc-stats"><div><small>Fell 30%+</small><b class="hot">'+d.k+'/'+d.n+'</b></div><div><small>Typical fall</small><b>'+sp(d.med)+'</b></div><div><small>Deepest</small><b>'+sp(d.worst)+'</b></div></div>'+
        (d.rec.length?'<div class="bc-rec"><span>After the deep falls, back above the entry price 2 years later: <b>'+up+' of '+d.rec.length+'</b></span><span class="bc-mini" style="grid-template-columns:repeat('+d.rec.length+',1fr);column-gap:'+(d.rec.length>20?1:2)+'px">'+mini+'</span></div>'
                     :'<div class="bc-rec"><span>Too recent to tell how the deep falls did 2 years later.</span></div>'),
        f:'Bars: the lowest price within 12 months of each entry, against the entry price (MAE). Same entries as the RSI backtest.'};
    }
    /* Long Recovery: the longest and the current stretch against the 9-year line */
    var S=Math.max(12,Math.ceil(d.y/5)*5),  /* 12+ so the 9y mark never meets the scale's end label */
      at=function(v){return (Math.min(v,S)/S*100).toFixed(1)+'%';},mk='<b style="left:'+at(9)+'"></b>';
    return {t:esc(D.names.long),b:'<p class="bc-lead">Historically prolonged recovery periods.</p>'+
      '<div class="bc-lr">'+
        '<div class="bc-lrr"><span>Longest</span><div class="bc-lrt"><i style="width:'+at(d.y)+'"></i>'+mk+'</div></div>'+
        '<div class="bc-lrr"><span>Now</span><div class="bc-lrt"><i class="now" style="width:'+at(d.cur)+'"></i>'+mk+'</div></div>'+
        '<div class="bc-lrs"><span style="left:0">0</span><span class="t" style="left:'+at(9)+'">9y</span><span style="left:100%">'+S+'y</span></div></div>'+
      kv('Longest underwater period',yrs(d.y))+kv('Peak &rarr; Recovery',d.from+' &rarr; '+(d.to==null?'Ongoing':d.to))+
      kv('Max drawdown in period',sp(d.dd),'neg')+kv('Current underwater period',d.cur>0?yrs(d.cur):'At peak'),f:''};
  }
  function card(icon,title,sub,tk,html,foot){
    return '<div class="bc-hd"><span class="bc-ic">'+icon+'</span><div class="bc-tt"><b>'+title+'</b>'+(sub?'<small>'+sub+'</small>':'')+'</div>'+(tk?'<span class="bc-tk">'+esc(tk)+'</span>':'')+'</div>'+
      '<div class="bc-bd">'+html+'</div>'+(foot?'<div class="bc-ft">'+foot+'</div>':'');
  }
  var tip=document.createElement('div');tip.id='bdgTip';tip.setAttribute('role','tooltip');document.body.appendChild(tip);
  var cur=null,wasOpen=false,ptr='mouse';
  var hit=function(e){return e.target&&e.target.closest?e.target.closest('.bdg[data-tk],.bdg-lg'):null;};
  function show(el){
    var k=el.getAttribute('data-badge'),tk=el.getAttribute('data-tk'),d=tk?(R[tk]||{})[k]:null;
    if(tk?!d:!D.rules[k])return;
    /* one card per badge kind: the legend's icon sets its color (a trophy card looks the same at every rank) */
    var ico=el.matches('.bdg')?el:el.querySelector('.bdg'),kindIco=document.querySelector('#matrix .bdg-lg[data-badge="'+k+'"] .bdg')||ico;
    var svg=ico.querySelector('svg'),icon=svg?svg.outerHTML:'';
    tip.style.setProperty('--c',getComputedStyle(kindIco).getPropertyValue('--c').trim()||'currentColor');
    if(tk){
      var tr=el.closest('tr'),nm=tr&&tr.querySelector('.cn-txt,.bdg-nm'),c=body(k,d);
      tip.innerHTML=card(icon,c.t,nm?esc(nm.textContent.trim()):'',tk,c.b,c.f);
    }else{
      var n=Object.keys(R).filter(function(t){return R[t][k];}).length;
      tip.innerHTML=card(icon,esc(D.names[k]),n+' assets',null,'<p class="bc-rule">'+esc(D.rules[k])+'</p>','');
    }
    tip.classList.add('on');cur=el;
    var r=el.getBoundingClientRect(),w=tip.offsetWidth,h=tip.offsetHeight;
    var x=Math.min(Math.max(8,r.left+r.width/2-w/2),window.innerWidth-w-8),y=r.top-h-8;
    if(y<8)y=r.bottom+8;
    tip.style.left=x+'px';tip.style.top=y+'px';
  }
  function hide(){tip.classList.remove('on');cur=null;}
  document.addEventListener('pointerdown',function(e){var b=hit(e);ptr=e.pointerType||'mouse';wasOpen=!!b&&cur===b;},true);
  document.addEventListener('pointerover',function(e){if(e.pointerType!=='mouse')return;var b=hit(e);if(b)show(b);});
  document.addEventListener('pointerout',function(e){if(e.pointerType!=='mouse')return;var b=hit(e);if(b&&!b.contains(e.relatedTarget))hide();});
  document.addEventListener('focusin',function(e){var b=hit(e);if(b)show(b);});
  document.addEventListener('focusout',function(e){if(hit(e)&&hit(e)===cur)hide();});
  // Capture: the row's own click (expand) and keydown (Enter/Space) handlers never see a badge.
  document.addEventListener('click',function(e){
    var b=hit(e);
    if(b){e.stopPropagation();e.preventDefault();if(ptr!=='mouse'){if(wasOpen)hide();else show(b);}return;}
    if(cur)hide();
  },true);
  document.addEventListener('keydown',function(e){
    if(e.key==='Escape'){if(cur)hide();return;}
    if(e.key!=='Enter'&&e.key!==' ')return;
    var b=hit(e);if(!b)return;
    e.preventDefault();e.stopPropagation();
    if(cur===b)hide();else show(b);
  },true);
  window.addEventListener('scroll',function(){if(cur)hide();},true);
  window.addEventListener('resize',function(){if(cur)hide();});
})();
"""


def _mxc_bar(count: int, total: int) -> str:
    """Proportion bar of a menu option (count over the rendered rows)."""
    width = 100 * count / total if total else 0
    return f'<span class="mxc-meter" aria-hidden="true"><i style="width:{width:.1f}%"></i></span>'


def _build_zone_filter(df: pd.DataFrame, dd_data: dict) -> str:
    """DD Zone menu: multi-select of the drawdown zones shown in the Zone column.

    Zones are exclusive (each asset sits in its deepest one), so picking P90 alone
    hides P95 assets; pick several to widen the view. Counted over the rendered rows."""
    counts = {"P75": 0, "P90": 0, "P95": 0}
    for t in df["Ticker"]:
        entry = dd_data.get(str(t))
        label = _dd_zone(entry["st"])[0] if entry else ""
        if label:
            counts[label] += 1
    buttons = f'<button class="fbtn active" type="button" data-ddzone="all" hidden>All <span class="fc">{len(df)}</span></button>'
    for i, (label, color, depth) in enumerate(MXC_ZONES):
        gauge = "".join(f'<i class="{"f" if j <= i else ""}"></i>' for j in range(3))
        buttons += (
            f'<button class="fbtn mxc-zone" type="button" data-ddzone="{label.lower()}" data-label="{label}" '
            f'style="--c:{color}" title="Historical drawdown zone {label}">'
            f'<span class="mxc-gauge" aria-hidden="true">{gauge}</span><strong>{label}<small>{depth}</small></strong>'
            f'<span class="fc">{counts[label]}</span></button>'
        )
    scale = ('<div class="mxc-scale" aria-hidden="true"><em>shallow</em>'
             + "".join(f'<span style="left:{left}%;--c:{color}">{label}</span>'
                       for (label, color, _), left in zip(MXC_ZONES, (55, 78, 94))) + '</div>')
    return (f'{scale}<div class="mxc-zlist">{buttons}</div>'
            '<p class="mxc-note">Zones are exclusive: each asset sits in its deepest one. Pick several to widen.</p>')


def _build_risk_filter(df: pd.DataFrame, dd_data: dict) -> str:
    """Risk menu: two sets, RiskD1 and RiskW1, each a multi-select of the risk groups split at the MT5
    dashboard's alert levels. The sets combine: with both active, a row must match each.

    Groups use the two-decimal score the cell shows (risk_band), as the row attributes do.
    Assets without a score match no group of that set. Counted over the rendered rows."""
    gradient = ",".join(f"{color} {10 * j + 5}%" for j, (color, _, _) in enumerate(RISK_PALETTE))
    scale = (f'<div class="mxc-scale" style="background:linear-gradient(90deg,{gradient})" aria-hidden="true"><em>0</em>'
             + "".join(f'<span style="left:{round(100 * edge)}%;--c:#d3dde6">{edge:.1f}</span>'
                       for edge in (RISK_LOW, RISK_HIGH)) + '</div>')
    sets = ""
    for set_key, tag, sub, payload, attr in (
        ("d1", "RiskD1", f"daily closes, {RISK_MA}-day SMA", "rk", "riskband"),
        ("w1", "RiskW1", f"weekly closes, {RISK_W1_MA}-week SMA", "rkw", "riskwband"),
    ):
        counts = {key: 0 for key, *_ in MXC_RISK}
        for t in df["Ticker"]:
            risk = (dd_data.get(str(t)) or {}).get(payload)
            if risk:
                counts[risk_band(float(risk["s"]))] += 1
        buttons = f'<button class="fbtn active" type="button" data-{attr}="all" hidden>All <span class="fc">{len(df)}</span></button>'
        for i, (key, color, label, desc) in enumerate(MXC_RISK):
            gauge = "".join(f'<i class="{"f" if j <= i else ""}"></i>' for j in range(3))
            buttons += (
                f'<button class="fbtn mxc-zone" type="button" data-{attr}="{key}" data-label="{label}" '
                f'style="--c:{color}" title="{desc}: {tag} {label}">'
                f'<span class="mxc-gauge" aria-hidden="true">{gauge}</span><strong>{label}<small>{desc}</small></strong>'
                f'<span class="fc">{counts[key]}</span></button>'
            )
        sets += (f'<div class="risk-set" data-risk-set="{set_key}"><h4>{tag}<small>{sub}</small></h4>'
                 f'<div class="mxc-zlist">{buttons}</div></div>')
    return (f'{scale}{sets}'
            '<p class="mxc-note">Assets without a score match no group of that set. Both sets combine when active.</p>')


def _build_signal_filter(counts: dict, total: int) -> str:
    """Signal menu: multi-select of the RSI signals."""
    buttons = f'<button class="fbtn active" type="button" data-filter="all" hidden>All <span class="fc">{total}</span></button>'
    for key, label, color, desc in MXC_SIGNALS:
        buttons += (f'<button class="fbtn mxc-sig" type="button" data-filter="{key}" data-label="{label}" style="--c:{color}">'
                    f'<span class="mxc-nm">{label}</span><span class="fc">{counts.get(key, 0)}</span>'
                    f'<small>{desc}</small></button>')
    return f'<div class="mxc-sgrid">{buttons}</div>'


def _build_market_filter(df: pd.DataFrame) -> str:
    """Market menu: one tile per rendered market, plus All markets."""
    total = len(df)
    tiles = (f'<button class="fbtn mxc-mk mxc-mk-all active" type="button" data-market="all" style="--c:#5ed6e8">'
             f'<i class="mxc-dot" aria-hidden="true"></i><span class="mxc-nm">All markets</span>'
             f'<span class="fc">{total}</span>{_mxc_bar(total, total)}</button>')
    for grupo in GROUP_ORDER:
        cnt = int((df["Setor"] == grupo).sum())
        if not cnt:
            continue
        key = grupo.lower()
        short, color = MXC_MARKETS.get(key, (GROUP_TITLES.get(grupo, grupo), "#5ed6e8"))
        tiles += (f'<button class="fbtn mxc-mk" type="button" data-market="{key}" data-label="{escape(short, quote=True)}" '
                  f'style="--c:{color}"><i class="mxc-dot" aria-hidden="true"></i>'
                  f'<span class="mxc-nm">{escape(GROUP_TITLES.get(grupo, grupo))}</span>'
                  f'<span class="fc">{cnt}</span>{_mxc_bar(cnt, total)}</button>')
    return f'<div class="mxc-mgrid">{tiles}</div>'


SETUP_BUY = (("eua", "EUA", "Buy US"), ("brasil", "Brasil", "Buy BR"))
SETUP_ZONES = ("P90", "P95")
SETUP_MIN_CAGR = 10
PRIORITY_HINT = (
    "One star for matching Buy US or Buy BR, plus one for each condition met · "
    "P95 · Weekly RSI ≤ 40 · 10Y CAGR &gt; 10% · 5Y CAGR &gt; 0%"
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
    """Setup Buy set (Buy US, Buy BR), buttons on the matrix command bar: one preset per market.

    A preset clears the other filters, then applies the market, DD Zone P90 + P95 and
    CAGR Hist > 10%. It ranks the market's table by CAGR 10Y (highest first), then CAGR 5Y
    (highest first), then weekly RSI (lowest first). Counts use the same rounded values as
    the row attributes the filters read."""
    buttons = ""
    title = (f"P90 or P95 with historical CAGR above {SETUP_MIN_CAGR}%. Ranked by 10Y CAGR, "
             f"then 5Y CAGR, then lowest weekly RSI.")
    for key, setor, label in SETUP_BUY:
        count = sum(bool(_setup_zone(dd_data.get(str(t)))) for t in df.loc[df["Setor"] == setor, "Ticker"])
        buttons += (f'<button class="fbtn mxc-tog" type="button" data-setup="{key}" data-label="{label}" '
                    f'style="--c:#35d08f" title="{escape(title, quote=True)}">'
                    f'<span class="mxc-ck" aria-hidden="true"></span>{label}<span class="fc">{count}</span></button>')
    return f'<div class="setup-set">{buttons}</div>'


def _build_cagr_filter(df: pd.DataFrame, dd_data: dict) -> str:
    """CAGR menu: two ladders, CAGR Hist (whole history) and CAGR 10Y.

    Each set is a single-choice minimum (nested, so picking one replaces the
    other); the two sets combine, so both minimums must hold. Counted over the
    rendered rows with the same rounded values the table shows."""
    entries = [dd_data[str(t)]["st"] for t in df["Ticker"] if str(t) in dd_data]
    sets = (
        ("hist", "CAGR Hist", "full history", "cagr", [float(st["cagr"]) for st in entries], "Historical CAGR"),
        ("10", "CAGR 10Y", "last 10 years", "cagr10",
         [float(st["c10"]) for st in entries if st.get("c10") is not None], "10Y CAGR"),
    )
    html_sets = ""
    for key, tag, sub, attr, values, what in sets:
        buttons = f'<button class="fbtn active" type="button" data-{attr}="all" hidden>All <span class="fc">{len(df)}</span></button>'
        for step in CAGR_FILTER_STEPS:
            count = sum(v > step for v in values)
            buttons += (
                f'<button class="fbtn mxc-rung" type="button" data-{attr}="{step}" title="{what} above {step}%">'
                f'<span class="mxc-rd" aria-hidden="true"></span><span class="mxc-lb">&gt; {step}%</span>'
                f'{_mxc_bar(count, len(df))}<span class="fc">{count}</span></button>'
            )
        html_sets += (f'<div class="mxc-lad cagr-set" data-cagr-set="{key}"><h4>{tag}<small>{sub}</small></h4>'
                      f'{buttons}</div>')
    return f'<div class="mxc-lads">{html_sets}</div>'


# ==============================================================
# FUNDAMENTALS — financial quality rating (1-5★) from fundamentals.json
# ==============================================================
# The rating comes only from filed statements and regulatory data (CVM, SEC EDGAR, BCB IF.data), never
# from prices. It is produced by `python -m fundamentals.pipeline refresh` and
# only read here, so the daily run never recomputes it. It is independent of the RSI signals, Setup Buy,
# Priority and the drawdown zones.
FUNDAMENTALS_FILE = Path(__file__).with_name("fundamentals.json")
FUND_STALE_DAYS = 45          # refresh expected monthly; older than this -> Data Quality warning
FUND_FILTERS = (("5", "5★"), ("4", "4★"), ("3", "3★"), ("2", "2★"), ("1", "1★"), ("na", "N/A"))
FUND_HINT = ("Financial quality of the company from its filed statements only (no price, valuation or "
             "technical analysis). Conservative rating: missing data never raises it. Click a rating for details.")


from fundamentals.contract import validate_export as _validate_fund_export


def load_fundamentals(path: Path | None = None) -> dict:
    """Last validated Fundamentals export, keyed by the dashboard ticker.

    Never raises: a missing or unreadable file leaves the column at '—' and is reported in Data Quality."""
    out = {"ok": False, "error": None, "meta": {}, "by_ticker": {}, "unmatched": []}
    path = path or FUNDAMENTALS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        reversed_legacy = _validate_fund_export(data)
    except FileNotFoundError:
        out["error"] = f"{path.name} not found"
        return out
    except (OSError, ValueError, RecursionError) as exc:
        out["error"] = f"{path.name} unreadable ({exc})"
        return out
    comps = data["companies"]
    key = {str(a["ticker"]): _configured_ticker(a) for a in assets}
    for source, rec in comps.items():
        if source in key:
            if rec.get("lookthrough"):
                rec = {**rec, "lookthrough_ticker": key.get(rec["lookthrough"])}
            out["by_ticker"][key[source]] = rec
    out["unmatched"] = sorted(key[t] for t in key if t not in comps)
    out["invalid_legacy_bounds"] = sorted(key[t] for t in reversed_legacy if t in key)
    out["meta"] = {k: v for k, v in data.items() if k != "companies"}
    out["ok"] = True
    return out


def _fund_age_days(meta: dict, today: date | None = None) -> int | None:
    try:
        refreshed = datetime.fromisoformat(str(meta.get("refreshed_at", "")).replace("Z", "+00:00")).date()
    except ValueError:
        return None
    return ((today or datetime.now(timezone.utc).date()) - refreshed).days


def _fund_cell(ticker: str, rec: dict | None) -> tuple[str, str, str]:
    """Matrix cell of the Fundamentals column: (sort value, filter value, cell html)."""
    if rec is None or rec.get("status") == "not_company":
        title = "Not a company: no fundamentals rating" if rec else "No fundamentals record"
        return ("-3" if rec is None else "-2"), "", f'<span class="dd-na" title="{title}">—</span>'
    tk = escape(ticker, quote=True)
    if rec.get("status") == "na":
        reason = escape(f"Not rated: {rec.get('na_reason') or 'insufficient information'}. Click for details.", quote=True)
        return "-1", "na", (f'<button class="fund-btn fund-na" type="button" data-fund="{tk}" title="{reason}" '
                            f'aria-label="Fundamentals not rated">N/A</button>')
    rating = int(rec["rating"])
    top = int(rec.get("rating_max") or rating)
    score = rec.get("score") or [0, 0]
    s_inf = float(score[0]) if isinstance(score[0], (int, float)) else 0.0
    parts = [str(rec.get("display") or f"{rating}★"), f"confidence {rec.get('confidence') or '—'}"]
    if rec.get("last_fy"):
        parts.append(f"latest FY {rec['last_fy']}")
    if rec.get("status") == "limited":
        parts.append(f"missing data could raise it to {top}★")
    elif rec.get("status") == "indeterminate":
        parts.append(f"missing data spans {rating}–{top}★")
    if rec.get("stale"):
        parts.append("latest fiscal year older than 15 months")
    if rec.get("carried_forward"):
        parts.append(f"kept from the refresh of {str(rec['carried_forward'].get('from', ''))[:10]}")
    alert = (rec.get("t4b") or {}).get("alert")
    if alert:
        parts.append("May require external financing at current capex" if alert == "funding" else "Financing assessment: insufficient data")
    title = escape(" · ".join(parts) + ". Click for details.", quote=True)
    cell = (f'<button class="fund-btn fund-r{rating}" type="button" data-fund="{tk}" title="{title}" '
            f'aria-label="Fundamentals {rating} of 5">'
            f'<span class="fund-stars">{"★" * rating}<span class="unfilled">{"★" * (5 - rating)}</span></span></button>')
    return f"{rating + s_inf / 1000:.4f}", str(rating), cell


def _build_fund_filter(df: pd.DataFrame, fund: dict) -> str:
    """Fundamentals menu: multi-select of the conservative rating (what the column shows), plus N/A."""
    by = fund.get("by_ticker") or {}
    counts = {k: 0 for k, _ in FUND_FILTERS}
    for t in df["Ticker"]:
        value = _fund_cell(str(t), by.get(str(t)))[1]
        if value in counts:
            counts[value] += 1
    top = max(counts.values()) or 1
    buttons = f'<button class="fbtn active" type="button" data-fund="all" hidden>All <span class="fc">{len(df)}</span></button>'
    for value, label in FUND_FILTERS:
        what = "not rated (insufficient information)" if value == "na" else f"a conservative Fundamentals rating of {label}"
        stars = "N/A" if value == "na" else "★" * int(value) + f'<u>{"★" * (5 - int(value))}</u>'
        aria = "Not rated" if value == "na" else f"{value} of 5 stars"
        buttons += (f'<button class="fbtn mxc-fund{" is-na" if value == "na" else ""}" type="button" data-fund="{value}" '
                    f'data-label="{label}" aria-label="{aria}, {counts[value]} assets" title="Companies with {what}">'
                    f'<span class="mxc-stars" aria-hidden="true">{stars}</span>'
                    f'<span class="mxc-meter" aria-hidden="true"><i style="width:{100 * counts[value] / top:.1f}%"></i></span>'
                    f'<span class="fc">{counts[value]}</span></button>')
    return f'<div class="mxc-flist">{buttons}</div>'


def _mxc_grow(label: str, default: str) -> str:
    """Share of the bar's free width for a menu button, from the wider of its label and default value.

    Fixed per menu, so the buttons keep their widths when a choice changes the value they show."""
    return f"{(max(7.7 * len(label), 7.3 * len(default)) + 40) / 100:.2f}"


def _build_matrix_filters(menus: dict, setup_html: str, favorite_count: int, hold_count: int, total: int,
                          *, beat_index_count: int = 0, badge_legend: str = "") -> str:
    """Matrix command bar with the menus, Setup Buy and quick filters.

    The menus hold the same .fbtn buttons and data attributes RESEARCH_V2_SCRIPT binds,
    so the filter state, Setup Buy and Clear filters keep their behavior. The readout
    under the bar (sentence and chips) is filled by MATRIX_COMMAND_SCRIPT."""
    triggers = pops = ""
    for key, label, color, default, desc, width in MXC_MENUS:
        icon = f'<span class="mxc-ic" aria-hidden="true">{MXC_ICONS[key]}</span>'
        triggers += (
            f'<button type="button" class="mxc-trig" data-pop="{key}" style="--mk:{color};--grow:{_mxc_grow(label, default)}" '
            f'aria-haspopup="dialog" '
            f'aria-expanded="false" aria-controls="mxcPop-{key}">{icon}'
            f'<span class="mxc-tx"><small>{label}</small><span class="mxc-val" data-default="{default}">{default}</span></span>'
            f'<b class="mxc-badge" hidden></b></button>'
        )
        group = {"market": "market-filter", "signal": "signal-filter", "zone": "zone-filter",
                 "cagr": "cagr-filter", "fund": "fund-filter", "risk": "risk-filter"}[key]
        pops += (
            f'<div class="mxc-pop {group} {width}" id="mxcPop-{key}" data-pop-panel="{key}" style="--mk:{color}" '
            f'role="dialog" aria-label="{label} filter" hidden>'
            f'<div class="mxc-ph">{icon}<div><h3>{label}</h3><p>{desc}</p></div><span class="mxc-sel"></span></div>'
            f'<div class="mxc-pb">{menus[key]}</div>'
            f'<div class="mxc-pf"><button type="button" class="mxc-lnk" data-pop-reset>Reset</button>'
            f'<button type="button" class="mxc-done" data-pop-close>Done</button></div></div>'
        )
    return f'''<div class="mxc">
      <div class="mxc-bar">
        {triggers}
        {setup_html}
        <button type="button" class="fbtn mxc-tog" id="favoritesOnly" data-label="★ Favorites" style="--c:#f1bc4b" aria-pressed="false" title="Show only favorites matching the active filters">
          <span class="mxc-star" aria-hidden="true">★</span>Favorites<span class="fc">{favorite_count}</span>
        </button>
        <button type="button" class="fbtn mxc-tog" id="holdOnly" data-label="Hold" style="--c:#48c8dc" aria-pressed="false" title="Show only long-term holds (profitable, perennial companies) matching the active filters">
          <span class="mxc-ck" aria-hidden="true"></span>Hold<span class="fc">{hold_count}</span>
        </button>
        <button type="button" class="fbtn mxc-tog" id="beatIndexOnly" data-label="Beat Index" style="--c:#79d9a8" aria-pressed="false" title="Stocks with higher total-return CAGR than Ibovespa or SPY in 5Y, 10Y and the full common history. Stock and index use the same observed weeks.">
          <span class="mxc-ck" aria-hidden="true"></span>Beat Index<span class="fc">{beat_index_count}</span>
        </button>
        {pops}
      </div>
      <div class="mxc-scrim" data-pop-close hidden></div>
      <div class="mxc-read">
        <span class="mxc-sent" id="mxcSentence" aria-live="polite">Showing all <b>{total}</b> assets. Open a menu or start from Setup Buy.</span>
        <span class="matrix-visually-hidden" id="mxFilterCount">{total} of {total} assets</span>
        <div class="mxc-chips" id="mxcChips"></div>
        <button class="mxc-reset" hidden="" id="mxFilterReset" type="button"><span aria-hidden="true">×</span> Clear filters</button>
      </div>
      {badge_legend}
    </div>'''


def _fund_payload(df: pd.DataFrame, fund: dict) -> str:
    """Records of the rendered companies for the details dialog (methodology metadata once)."""
    by = fund.get("by_ticker") or {}
    rows = {str(t): by[str(t)] for t in df["Ticker"] if str(t) in by and by[str(t)].get("status") != "not_company"}
    meta = fund.get("meta") or {}
    keep = ("methodology_version", "freeze_tag", "built_at", "refreshed_at", "data_view", "ifdata_quarter",
            "sources", "indicator_meta", "spec_sha256")
    payload = {"meta": {k: meta.get(k) for k in keep}, "c": rows}
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).replace("</", "<\\/")


def _build_fund_quality_card(df: pd.DataFrame, fund: dict, today: date | None = None) -> str:
    """Data Quality card: version, refresh age, coverage and every not-rated or data-limited company."""
    if not fund.get("ok"):
        return (
            '<article class="dq-card is-error fund-dq">'
            '<div class="dq-card-top"><h3>Fundamentals</h3><span class="dq-chip error">Unavailable</span></div>'
            f'<p>{escape(str(fund.get("error") or "No data"))}. The Fundamentals column shows “—”; '
            'every other feature is unaffected.</p></article>'
        )
    meta = fund["meta"]
    by = fund["by_ticker"]
    names = {str(t): str(n) for t, n in zip(df["Ticker"], df["Name"])}
    rendered = [r for t, r in by.items() if t in names]
    count = {k: sum(r.get("status") == k for r in rendered) for k in ("determined", "limited", "indeterminate", "na")}
    rated = count["determined"] + count["limited"] + count["indeterminate"]
    stale = sorted(t for t, r in by.items() if r.get("stale") and t in names)
    carried = sorted(t for t, r in by.items() if r.get("carried_forward") and t in names)
    unmatched = [t for t in fund.get("unmatched", []) if t in names]
    bad_bounds = [t for t in fund.get("invalid_legacy_bounds", []) if t in names]
    age = _fund_age_days(meta, today)
    old = age is None or age > FUND_STALE_DAYS
    if bad_bounds and not old:
        chip = ("warn", "Check legacy bounds")
    elif not old:
        chip = ("ok", "Current")
    else:
        chip = ("warn", f"{age} days old" if age is not None else "Age unknown")
    limited = sorted((t, r) for t, r in by.items() if t in names and r.get("status") in ("limited", "indeterminate"))
    not_rated = sorted((t, r) for t, r in by.items() if t in names and r.get("status") == "na")

    def item(t: str, text: str) -> str:
        return (f'<li><button class="dq-action" type="button" data-fund="{escape(t, quote=True)}">{escape(t)}</button> '
                f'{escape(names.get(t, ""))} · <span class="dq-muted">{escape(text)}</span></li>')

    lim_html = "".join(
        item(t, f"{r.get('display')} · " + "; ".join(str(x.get("reason", "")) for x in r.get("limiters") or []
                                                      if x.get("kind") == "data"))
        for t, r in limited)
    na_html = "".join(item(t, f"Not rated · {r.get('na_reason') or ''}") for t, r in not_rated)
    warn_html = ""
    if old:
        warn_html = (f'<p class="fund-dq-warn">Fundamentals data refreshed '
                     f'{str(age) + " days ago" if age is not None else "at an unknown date"} '
                     f'(monthly refresh expected). Each rating stays tied to the filings it was built from.</p>')
    if bad_bounds:
        warn_html += (f'<p class="fund-dq-warn">Reversed bounds in the legacy source: {escape(", ".join(bad_bounds))}. '
                      'The affected intervals are marked invalid, not reordered; the published rating is unchanged.</p>')
    sources = meta.get("sources") or {}
    src_html = ""
    if sources:
        src_html = ('<p class="dq-muted">Source archives (last modified upstream): '
                    + escape(" · ".join(f"{k} {v}" for k, v in sources.items())) + '</p>')
    card_cls = "is-warn" if (old or carried or unmatched or bad_bounds) else "is-info"
    version = escape(str(meta.get("methodology_version", "")))
    return f'''
      <article class="dq-card {card_cls} fund-dq">
        <div class="dq-card-top"><h3>Fundamentals · methodology v{version}</h3><span class="dq-chip {chip[0]}">{escape(chip[1])}</span></div>
        <p>Financial quality rated from filed statements and regulatory data only (CVM, SEC EDGAR, BCB IF.data); no price input.
        Refreshed on demand by the Fundamentals workflow; the daily run reuses the last validated file.
        Ratings are conservative: missing data never raises them, and each limitation is listed below and in the rating details.</p>
        {warn_html}
        {src_html}
        <dl>
          <dt>Built</dt><dd>{escape(str(meta.get("built_at") or "—")[:10])}</dd>
          <dt>Refreshed</dt><dd>{escape(str(meta.get("refreshed_at") or "—")[:10])}</dd>
          <dt>Rated</dt><dd>{rated} of {rated + count["na"]} companies</dd>
          <dt>Determined</dt><dd>{count["determined"]}</dd>
          <dt>Data-limited</dt><dd>{count["limited"] + count["indeterminate"]}</dd>
          <dt>Not rated</dt><dd>{count["na"]}</dd>
          <dt>Latest FY over 15 months</dt><dd>{len(stale)}</dd>
          <dt>Kept from an earlier refresh</dt><dd>{len(carried)}</dd>
          <dt>No record</dt><dd>{len(unmatched)}</dd>
        </dl>
        <details class="fund-dq-list"><summary>Data-limited ({len(limited)}) and not rated ({len(not_rated)})</summary>
          <ul>{lim_html}{na_html}</ul></details>
      </article>'''


# Matrix column widths (%) and the colored column groups above the header row, in column order.
MATRIX_COL_WIDTHS = ("5.4755", "7.7620", "6.8593", "5.4755", "4.0915", "4.0915", "4.5128", "3.7906", "5.1233", "5.1233",
                     "3.9712", "3.9110", "4.8136", "5.0543", "5.2348", "6.4183", "5.7763", "6.4983", "6.0169")
MATRIX_GROUPS = (("Identification", 3, "#43d7e8"), ("Positioning", 3, "#7ea5ff"), ("Risk", 4, "#fd7d80"),
                 ("Analysis", 2, "#b49afa"), ("Returns", 3, "#4bdbab"), ("Strategy", 3, "#f7c351"),
                 ("Liquidity", 1, "#75cede"))


def _serialize_dd_entries(dd_data: dict, missing: dict) -> tuple[dict, str]:
    """Keep malformed histories out of both the payload and the matrix's historical columns."""
    accepted = {}
    encoded = []
    for ticker, entry in dd_data.items():
        try:
            value = json.dumps(entry, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError, OverflowError):
            missing[ticker] = ("INVALID_DD_PAYLOAD", "Historical data contains a non-finite or invalid value. "
                               "The RSI snapshot is still available.")
            continue
        accepted[ticker] = entry
        encoded.append(json.dumps(ticker, ensure_ascii=False) + ":" + value)
    return accepted, "{" + ",".join(encoded) + "}"


def _write_backtest_runs(runs: dict, dd_data: dict, out_dir: Path | None = None) -> dict:
    """Write each asset's entry-rule re-runs to ``out_dir`` (BACKTEST_RUNS_DIR) as one script,
    ``window.__btv(key, {"level|cap": bt})``, and return {key: file name}. Earlier files are removed first; a
    re-run with a non-finite value is left out."""
    out_dir = BACKTEST_RUNS_DIR if out_dir is None else out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.js"):
        old.unlink()
    files, used = {}, set()
    for key in sorted(runs):
        if key not in dd_data:
            continue
        source = dd_data[key]["bt"].get("scale_ohlc_source")
        kept = {}
        for rule, bt in runs[key].items():
            if source:
                bt["scale_ohlc_source"] = source
            try:
                json.dumps(bt, allow_nan=False)
            except (ValueError, TypeError):
                continue
            kept[rule] = bt
        stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in key) or "asset"
        name, n = f"{stem}.js", 1
        while name.lower() in used:
            n += 1
            name = f"{stem}_{n}.js"
        used.add(name.lower())
        body = json.dumps(kept, separators=(",", ":"), ensure_ascii=False, allow_nan=False).replace("</", "<\\/")
        (out_dir / name).write_text(f"window.__btv({json.dumps(key)},{body});", encoding="utf-8")
        files[key] = name
    return files


def _backtest_runs_payload(files: dict | None, dd_data: dict, version: str) -> str:
    """window.BACKTEST_RUNS: where the report finds each asset's re-runs (none: the Filter's entry rule is off)."""
    payload = {"dir": BACKTEST_RUNS_DIR.name + "/", "v": version,
               "files": {k: v for k, v in (files or {}).items() if k in dd_data}}
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")


def _profitability_payload(dd_data: dict, cdi=None, cdi_error: str | None = None,
                           today: date | None = None) -> str:
    """PROF_DATA: the Profitability and Strategy scores of the accepted drawdown histories (profitability/).

    A failure leaves the board in an unavailable state; it never blocks the dashboard."""
    started = perf_counter()
    meta = {_configured_ticker(a): {"market": str(a.get("setor", "")), "sector": a.get("industria")} for a in assets}
    try:
        payload = profitability.build(dd_data, meta, cdi=cdi, cpi=profitability.load_cpi(), generated=today,
                                      cdi_error=cdi_error)
        text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except Exception as exc:
        print(f"  [WARN] profitability scores unavailable: {type(exc).__name__}: {exc}")
        text = json.dumps({"error": "The scores could not be computed in this run."})
    else:
        scored = sum(a["prof"]["score"] is not None for a in payload["assets"].values())
        strat = sum(a["strat"]["score"] is not None for a in payload["assets"].values())
        print(f"  [OK] profitability v{payload['v']}: {scored} Profitability and {strat} Strategy scores "
              f"({len(text):,} bytes, {perf_counter() - started:.2f}s)")
    return text.replace("</", "<\\/")


def _index_windows(ticker: str, entry: dict, index: Weekly) -> dict | None:
    """The Beat Index windows, all ending on the last week: the 5Y and 10Y chart windows, then the common history.

    Each window holds both total-return CAGRs (one decimal, as the matrix shows them), the unrounded excess in
    percentage points (two decimals) and whether the stock won, or is None when the two series cannot be compared."""
    stock = weekly(ticker, entry, complete_only=False)
    offset = stock.shift_to(index)
    if offset is None or stock.n < 2:
        return None
    last = stock.n - 1
    index_last = last + offset
    if not 0 <= index_last < index.n or not (stock.obs[last] and index.obs[index_last]):
        return None

    def compare(i: int) -> dict | None:
        j = i + offset
        if not 0 <= j < index_last or not (stock.obs[i] and index.obs[j]):
            return None
        years = (last - i) * 7 / 365.25
        mine, theirs = float(stock.p[last] / stock.p[i]), float(index.p[index_last] / index.p[j])
        # Comparing growth factors on identical dates is equivalent to comparing unrounded CAGRs.
        return {"from": (stock.start + timedelta(weeks=int(i))).isoformat(),
                "a": js_round1((mine ** (1 / years) - 1) * 100), "b": js_round1((theirs ** (1 / years) - 1) * 100),
                "x": round((mine ** (1 / years) - theirs ** (1 / years)) * 100, 2), "beat": mine > theirs}

    windows = {}
    for years in (5, 10):
        window = chart_window_cagr(entry, years)
        start = None if window is None else (date.fromisoformat(window["from"]) - stock.start).days // 7
        windows[f"{years}y"] = None if start is None else compare(start)
    overlap = max(0, -offset)
    common = np.flatnonzero(stock.obs[overlap:last] & index.obs[overlap + offset:index_last])
    windows["hist"] = compare(overlap + int(common[0])) if common.size else None
    return windows


def _beats_index(windows: dict | None) -> bool:
    """Strict wins on every Beat Index window."""
    return bool(windows) and all(w is not None and w["beat"] for w in windows.values())


# Short benchmark names for the badge tooltips; other benchmarks show their ticker (SPY).
BENCHMARK_SHORT = {"BVSP": "Ibovespa"}


def _index_comparisons(df: pd.DataFrame, dd_data: dict) -> dict[str, dict]:
    """Each local stock's market and Beat Index windows, against the same local benchmarks as Profitability."""
    try:
        universe = profitability.load_config()["universe"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    benchmarks = {}
    for market, spec in universe["markets"].items():
        key = spec["benchmark"]
        if key in dd_data:
            benchmarks[market] = (spec, weekly(key, dd_data[key], complete_only=False))

    out = {}
    for ticker, market in df[["Ticker", "Setor"]].itertuples(index=False, name=None):
        ticker = str(ticker)
        entry, bench = dd_data.get(ticker), benchmarks.get(market)
        if entry is None or bench is None or ticker in universe["excluded"]:
            continue
        # Brazilian depositary receipts (suffixes 31–39) are outside the local stock universe.
        if market == "Brasil" and "31" <= ticker[-2:] <= "39":
            continue
        spec, index = bench
        out[ticker] = {"market": market, "label": spec.get("label", market),
                       "index": BENCHMARK_SHORT.get(spec["benchmark"], spec["benchmark"]),
                       "windows": _index_windows(ticker, entry, index)}
    return out


def _beat_index_matches(comparisons: dict[str, dict]) -> set[str]:
    """The Beat Index set: stocks that beat their local benchmark on every window."""
    return {ticker for ticker, c in comparisons.items() if _beats_index(c["windows"])}


# Matrix badges (docs/matrix.md, Badges). Descriptive: they feed no filter, preset or score.
SECTOR_TOP = 3                # trophies per market and sector, among the stocks above the index over 5Y and 10Y
SECTOR_TOP_WIDE = 5           # ... where the sector has at least SECTOR_TOP_WIDE_MIN stocks with a 10Y window
SECTOR_TOP_WIDE_MIN = 10
SAFE_TIERS = (1, 2, 3)        # SafeNY: every RSI backtest entry held N years or more closed positive
SAFE_HORIZONS = (1, 2, 3, 5, 10)
SAFE_MIN_CLOSED = 5           # RSI backtest entries closed at the tier's own horizon
DEEP_DIP_DROP = -30.0         # MAE within the first year, in %
DEEP_DIP_MIN_CLOSED = 5       # RSI backtest entries closed at 1Y
LONG_RECOVERY_YEARS = 9.0     # the longest stretch below a true peak
LONG_RECOVERY_LOOKBACK = 20   # stretches that recovered within these many years, or are still open
LONG_RECOVERY_EXCLUDED = {"Moeda"}  # a currency quote below its peak has no holding reading
MATRIX_BADGE_ORDER = ("top", "beat", *(f"safe{n}" for n in SAFE_TIERS), "dip", "long")
MATRIX_BADGE_NAMES = {"top": "Top in sector", "beat": "Beat Index", **{f"safe{n}": f"Safe{n}Y" for n in SAFE_TIERS},
                      "dip": "Deep Dip", "long": "Long Recovery"}
MATRIX_BADGE_RULES = {
    "top": ("Eligible: stocks with a total-return CAGR above their index (Ibovespa or SPY) over both the last 5 and "
            "the last 10 years. Among them, the highest 10Y CAGRs of each sector, ranked separately in Brazil and the "
            f"U.S.: the top {SECTOR_TOP_WIDE} where the sector has {SECTOR_TOP_WIDE_MIN} or more stocks with 10 years of "
            f"history, the top {SECTOR_TOP} elsewhere. Each trophy shows its rank: gold, silver and bronze for #1 to #3, "
            "gray for #4 and #5. Stocks only: no FIIs or BDRs."),
    "beat": "Total-return CAGR above the Ibovespa or SPY over 5Y, 10Y and the full common history: the rule of the "
            "Beat Index filter.",
    **{f"safe{n}": (f"Every RSI backtest entry held {n} year{'s' if n > 1 else ''} or more closed positive at "
                    f"{', '.join(f'{y}Y' for y in SAFE_HORIZONS if y >= n)}, with at least {SAFE_MIN_CLOSED} entries "
                    f"closed at {n}Y. Each asset shows one Safe badge, the shortest hold it earned.")
       for n in SAFE_TIERS},
    "dip": (f"In at least half of the RSI backtest entries ({DEEP_DIP_MIN_CLOSED} or more closed at 1Y), the price fell "
            f"{-DEEP_DIP_DROP:.0f}% or more within the first year."),
    "long": (f"Spent {LONG_RECOVERY_YEARS:.0f} years or more below a previous all-time high (its true peak, from the whole "
             f"history) in a stretch that recovered within the last {LONG_RECOVERY_LOOKBACK} years or is still open. "
             "Weekly dividend-adjusted closes, as in the Drawdown Map. Currencies are excluded."),
}
MATRIX_BADGE_ICONS = {
    "top": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 4h10v4a5 5 0 0 1-10 0z"/><path d="M7 6H4v1a3 3 0 0 0 3 3M17 6h3v1a3 3 0 0 1-3 3"/><path d="M12 13v4M8.5 20h7M10 17h4"/></svg>',
    "beat": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 19h18" stroke-dasharray="2 3"/><path d="M4 15l5-5 3 3 7-7"/><path d="M14 6h5v5"/></svg>',
    **{f"safe{n}": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l7 3v5c0 4.6-3 8.1-7 10-4-1.9-7-5.4-7-10V6z"/><path d="M9 12l2 2 4-4"/></svg>'
       for n in SAFE_TIERS},
    "dip": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5h18" stroke-dasharray="2 3"/><path d="M4 9l5 5 3-3 7 7"/><path d="M14 18h5v-5"/></svg>',
    "long": '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 3h14M5 21h14"/><path d="M7 3v2.5a5 5 0 0 0 2.2 4.1L12 12l-2.8 2.4A5 5 0 0 0 7 18.5V21M17 3v2.5a5 5 0 0 1-2.2 4.1L12 12l2.8 2.4a5 5 0 0 1 2.2 4.1V21"/></svg>',
}


def _underwater_periods(entry: dict) -> tuple[list[dict], date | None]:
    """Stretches below a true peak on the weekly dividend-adjusted closes (the Drawdown Map series), and the last observed week.

    The peak is the highest observed close since the history starts. A stretch ends on the first observed close back at or
    above it, or stays open to the last observed close. Filled weeks (no trade) never set a peak or end a stretch."""
    prices, flags = entry.get("p") or [], entry.get("obs") or ""
    seen = [i for i, flag in enumerate(flags[:len(prices)]) if flag == "1"]
    if not seen:
        return [], None
    start = date.fromisoformat(entry["start"])
    out, peak, low = [], seen[0], prices[seen[0]]

    def stretch(end: int, is_open: bool) -> dict:
        return {"peak": start + timedelta(weeks=peak), "end": start + timedelta(weeks=end), "open": is_open,
                "years": (end - peak) * 7 / 365.25, "dd": (low / prices[peak] - 1) * 100}

    for i in seen[1:]:
        if prices[i] >= prices[peak]:
            if low < prices[peak]:
                out.append(stretch(i, False))
            peak, low = i, prices[i]
        else:
            low = min(low, prices[i])
    if peak != seen[-1]:
        out.append(stretch(seen[-1], True))
    return out, start + timedelta(weeks=seen[-1])


def _underwater_summary(entry: dict) -> tuple[dict | None, dict | None] | None:
    """The longest stretch below a true peak that recovered within the lookback or is still open, and the open one.

    None when the history has no observed close below a peak."""
    periods, last = _underwater_periods(entry)
    if not periods:
        return None
    cutoff = minus_years(last, LONG_RECOVERY_LOOKBACK)
    scope = [x for x in periods if x["open"] or x["end"] >= cutoff]
    longest = max(scope, key=lambda x: x["years"], default=None)
    return longest, (periods[-1] if periods[-1]["open"] else None)


def _long_recovery(entry: dict) -> dict | None:
    """Long Recovery: the longest stretch below a true peak that recovered within the lookback, or is still open."""
    summary = _underwater_summary(entry)
    longest, current = summary or (None, None)
    if longest is None or longest["years"] < LONG_RECOVERY_YEARS:
        return None
    return {"y": round(longest["years"], 1), "from": longest["peak"].year,
            "to": None if longest["open"] else longest["end"].year, "dd": round(longest["dd"], 1),
            "cur": round(current["years"], 1) if current else 0.0}


def _underwater_payload(entry: dict) -> dict:
    """The Drawdown Map's `Underwater now` and `Longest underwater`: the Long Recovery reading, for every asset."""
    longest, current = _underwater_summary(entry) or (None, None)
    out = {"cur": round(current["years"], 1) if current else 0.0,
           "cf": current["peak"].isoformat() if current else None}
    if longest is not None:
        out.update({"y": round(longest["years"], 1), "from": longest["peak"].isoformat(),
                    "to": None if longest["open"] else longest["end"].isoformat(), "dd": round(longest["dd"], 1)})
    return out


def _matrix_badges(df: pd.DataFrame, dd_data: dict, comparisons: dict[str, dict]) -> dict[str, dict]:
    """The badges each matrix asset earned, keyed by ticker, with the numbers their tooltips show."""
    badges: dict[str, dict] = {}
    sector_of = {}
    if "Industria" in df:
        sector_of = {str(t): s for t, s in zip(df["Ticker"], df["Industria"]) if isinstance(s, str) and s}

    groups: dict[tuple, list] = {}
    for ticker, c in comparisons.items():
        windows = c["windows"]
        if _beats_index(windows):
            badges.setdefault(ticker, {})["beat"] = {"idx": c["index"], **{
                k: {"from": w["from"], "a": w["a"], "b": w["b"], "x": w["x"]} for k, w in windows.items()}}
        window = chart_window_cagr(dd_data[ticker], 10)
        if ticker in sector_of and window is not None:
            groups.setdefault((c["market"], sector_of[ticker]), []).append((window["annual"], ticker, window["display"]))
    for (_, sector), members in groups.items():
        # The sector's size sets the podium; only stocks above the index over both 5Y and 10Y compete for it.
        size = SECTOR_TOP_WIDE if len(members) >= SECTOR_TOP_WIDE_MIN else SECTOR_TOP
        eligible = []
        for m in members:
            w = comparisons[m[1]]["windows"] or {}
            if all(w.get(k) is not None and w[k]["beat"] for k in ("5y", "10y")):
                eligible.append(m)
        eligible.sort(key=lambda m: (-m[0], m[1]))
        for rank, (_, ticker, shown) in enumerate(eligible[:size], 1):
            c = comparisons[ticker]
            w5, w10 = c["windows"]["5y"], c["windows"]["10y"]
            badges.setdefault(ticker, {})["top"] = {
                "rank": rank, "of": size, "e": len(eligible), "n": len(members), "mk": c["label"], "sec": sector,
                "c10": shown, "ib": w10["b"], "x10": w10["x"], "c5": w5["a"], "i5": w5["b"], "x5": w5["x"], "idx": c["index"]}

    for ticker in df["Ticker"].astype(str):
        entries = ((dd_data.get(ticker) or {}).get("bt") or {}).get("entries") or []
        closed = {y: [e[f"return_{y}y"] for e in entries if e.get(f"complete_{y}y") and e.get(f"return_{y}y") is not None]
                  for y in SAFE_HORIZONS}
        # Tiers nest (Safe1Y checks every longer horizon too), so an asset shows only the shortest one it earned.
        for tier in SAFE_TIERS:
            horizons = [y for y in SAFE_HORIZONS if y >= tier]
            if len(closed[tier]) >= SAFE_MIN_CLOSED and all(r > 0 for y in horizons for r in closed[y]):
                badges.setdefault(ticker, {})[f"safe{tier}"] = {
                    "y": tier, "h": {f"{y}Y": [len(closed[y])] * 2 for y in horizons if closed[y]},
                    "w": {f"{y}Y": min(closed[y]) for y in horizons if closed[y]}}
                break
        closed_1y = sorted((e for e in entries if e.get("complete_1y") and e.get("mae_1y") is not None),
                           key=lambda e: str(e.get("entry_date")))
        first_year = [e["mae_1y"] for e in closed_1y]
        deep = sum(m <= DEEP_DIP_DROP for m in first_year)
        if len(first_year) >= DEEP_DIP_MIN_CLOSED and 2 * deep >= len(first_year):
            # the card's bars (each entry's worst first year, in order) and whether each deep fall was back above
            # its entry price two years later
            badges.setdefault(ticker, {})["dip"] = {
                "k": deep, "n": len(first_year), "worst": min(first_year), "m": first_year,
                "y0": int(str(closed_1y[0]["entry_date"])[:4]), "y1": int(str(closed_1y[-1]["entry_date"])[:4]),
                "med": float(np.median(first_year)),
                "rec": [int(e["return_2y"] > 0) for e in closed_1y
                        if e["mae_1y"] <= DEEP_DIP_DROP and e.get("complete_2y") and e.get("return_2y") is not None]}

    for ticker, market in df[["Ticker", "Setor"]].itertuples(index=False, name=None):
        ticker = str(ticker)
        if market in LONG_RECOVERY_EXCLUDED or ticker not in dd_data:
            continue
        long_recovery = _long_recovery(dd_data[ticker])
        if long_recovery:
            badges.setdefault(ticker, {})["long"] = long_recovery
    return badges


def _badge_button(kind: str, ticker: str, data: dict) -> str:
    """One badge in a matrix name cell; MATRIX_BADGES_SCRIPT builds its tooltip from MATRIX_BADGES."""
    if kind == "top":
        rank = data["rank"]
        label, cls, number = f"Top {data['of']} in sector, #{rank}", f" r{rank} rn", f"<b>{rank}</b>"
    elif kind.startswith("safe"):
        label, cls, number = MATRIX_BADGE_NAMES[kind], " rn", f"<b>{data['y']}Y</b>"
    else:
        label, cls, number = MATRIX_BADGE_NAMES[kind], "", ""
    return (f'<button type="button" class="bdg bdg-{kind}{cls}" data-badge="{kind}" data-tk="{escape(ticker, quote=True)}" '
            f'aria-label="{escape(label, quote=True)}">{MATRIX_BADGE_ICONS[kind]}{number}</button>')


def _badge_line(ticker: str, earned: dict | None) -> str:
    if not earned:
        return ""
    return ('<div class="bdg-line">' + "".join(
        _badge_button(k, ticker, earned[k]) for k in MATRIX_BADGE_ORDER if k in earned) + "</div>")


def _badge_legend(badges: dict[str, dict]) -> str:
    """Legend under the matrix command bar: each badge, how many assets hold it, its rule on hover or tap."""
    items = "".join(
        f'<button type="button" class="bdg-lg" data-badge="{k}"><i class="bdg bdg-{k}{" r1" if k == "top" else ""}">'
        f'{MATRIX_BADGE_ICONS[k]}</i><span>{MATRIX_BADGE_NAMES[k]}</span>'
        f'<b>{sum(k in v for v in badges.values())}</b></button>'
        for k in MATRIX_BADGE_ORDER)
    return f'<div class="bdg-legend" role="group" aria-label="Badges"><span class="bdg-lt">Badges</span>{items}</div>'


def _badges_payload(badges: dict[str, dict]) -> str:
    payload = {"rows": badges, "names": MATRIX_BADGE_NAMES, "rules": MATRIX_BADGE_RULES,
               "order": list(MATRIX_BADGE_ORDER), "icons": MATRIX_BADGE_ICONS}
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).replace("</", "<\\/")


def generate_html(df: pd.DataFrame, deltas: dict | None = None,
                  dd_data: dict | None = None, with_sectors: bool = True,
                  signal_history: list | None = None, dd_missing: dict | None = None,
                  today: date | None = None, fund: dict | None = None, cdi=None,
                  cdi_error: str | None = None, backtest_runs: dict | None = None) -> str:
    dd_missing = dict(dd_missing or {})
    fund = load_fundamentals() if fund is None else fund
    dd_data, dd_data_json = _serialize_dd_entries(dd_data or {}, dd_missing)
    backtest_runs_json = _backtest_runs_payload(backtest_runs, dd_data, sao_paulo_now().strftime("%Y%m%d%H%M"))
    prof_json = _profitability_payload(dd_data, cdi, cdi_error, today)
    sector_radar_html = _build_sector_radar(df) if with_sectors else ""
    now = sao_paulo_now().strftime("%d/%m/%Y %H:%M BRT")
    counts = df["Signal"].value_counts().to_dict()
    total = len(df)
    ub = counts.get("UltraBuy", 0)
    b = counts.get("Buy", 0)
    n = counts.get("Neutral", 0)
    s = counts.get("Sell", 0)
    overview_html = _overview_cockpit_html(total, ub, b, n, s, deltas)
    nav_html = _topbar_nav_html()
    snap_day, snap_hm = now[:5], now[11:16]

    executive_rankings = _build_executive_rankings(df)
    data_contract_html = _build_data_contract(df, dd_data, dd_missing, today, fund)
    fund_json = _fund_payload(df, fund)
    favorite_count = int(df["Favorite"].sum()) if "Favorite" in df else 0
    hold_count = int(df["Hold"].sum()) if "Hold" in df else 0
    comparisons = _index_comparisons(df, dd_data)
    beat_index = _beat_index_matches(comparisons)
    badges = _matrix_badges(df, dd_data, comparisons)
    matrix_filters_html = _build_matrix_filters(
        {
            "market": _build_market_filter(df),
            "signal": _build_signal_filter(counts, total),
            "zone": _build_zone_filter(df, dd_data),
            "cagr": _build_cagr_filter(df, dd_data),
            "fund": _build_fund_filter(df, fund),
            "risk": _build_risk_filter(df, dd_data),
        },
        _build_setup_filter(df, dd_data), favorite_count, hold_count, total, beat_index_count=len(beat_index),
        badge_legend=_badge_legend(badges))

    # Signal changes ("What changed") + Watch-zone + per-asset timeline payload
    signal_history = signal_history or []
    signal_changes_html = _build_signal_changes_section(
        _compute_signal_changes(signal_history, df),
        _compute_near_triggers(df))
    signal_hist_json = json.dumps(
        _build_signal_timeline_payload(signal_history),
        separators=(",", ":"), ensure_ascii=False)

    colgroup = "<colgroup>" + "".join(f'<col style="width:{w}%"/>' for w in MATRIX_COL_WIDTHS) + "</colgroup>"
    group_row = '<tr class="fm-group">' + "".join(
        f'<th colspan="{span}" scope="colgroup" style="--band:{color}">{label}</th>'
        for label, span, color in MATRIX_GROUPS) + "</tr>"

    # Build table content
    sector_panels = ""
    first = True
    for grupo in GROUP_ORDER:
        sub = df[df["Setor"] == grupo]
        if sub.empty:
            continue
        title = GROUP_TITLES.get(grupo, grupo)
        cnt = len(sub)

        s_counts = sub["Signal"].value_counts().to_dict()

        rows = _build_sector_rows(sub, grupo.lower(), dd_data, show_sector=with_sectors,
                                  fund=fund, beat_index=beat_index, badges=badges)
        sector_panels += f'''
      <div class="sector-panel {"active" if first else ""}" id="panel-{grupo.lower()}">
        <div class="panel-summary"><h3>{title} <span class="market-n"></span></h3>
          <span class="ps-item ps-green">{s_counts.get("UltraBuy", 0) + s_counts.get("Buy", 0)} opportunities</span>
          <span class="ps-item ps-blue">{s_counts.get("Neutral", 0)} neutral</span>
          <span class="ps-item ps-red">{s_counts.get("Sell", 0)} overbought</span>
        </div>
        <div class="table-wrap">
          <table class="t-assets">
            {colgroup}
            <thead>
              {group_row}
              <tr class="fm-col">
                <th class="th-sort" data-col="0">Ticker</th>
                <th class="th-sort" data-col="1">Name</th>
                <th class="th-sort" data-col="2">Sector</th>
                <th class="th-sort th-r" data-col="3">Price</th>
                <th class="th-sort th-r" data-col="4">RSI W</th>
                <th class="th-sort th-r" data-col="5">RSI M</th>
                <th class="th-sort th-r" data-col="6">DD 5Y</th>
                <th class="th-sort th-c" data-col="7" title="Drawdown from the all-time high. P75, P90, and P95 mark the deepest 25%, 10%, and 5% of weekly drawdowns.">Zone</th>
                <th class="th-sort th-c" data-col="8" title="{RISK_HINT}">RiskD1</th>
                <th class="th-sort th-c" data-col="9" title="{RISK_W1_HINT}">RiskW1</th>
                <th class="th-c">DD Chart</th>
                <th class="th-c">Backtest</th>
                <th class="th-sort th-r" data-col="12" title="Compound annual growth over the last five years. A dash indicates insufficient history.">CAGR 5Y</th>
                <th class="th-sort th-r" data-col="13" title="Compound annual growth over the last ten years. A dash indicates insufficient history.">CAGR 10Y</th>
                <th class="th-sort th-r" data-col="14" title="Annualized growth from the registered historical start. Hover over a value for the start date.">CAGR Hist</th>
                <th class="th-sort th-c" data-col="15" data-first-sort="desc" title="{FUND_HINT}">Fundamentals</th>
                <th class="th-sort th-c" data-col="16" data-first-sort="desc" title="{PRIORITY_HINT}">Priority</th>
                <th>Signal</th>
                <th class="th-sort th-c" data-col="18">Volume</th>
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

/* ===== MAIN LAYOUT ===== */
.main{{max-width:1280px;margin:0 auto;padding:28px 24px}}
.section-title{{font-size:1.3rem;font-weight:800;margin-bottom:16px;display:flex;align-items:center;gap:10px}}
.section-title::before{{content:'';width:4px;height:22px;border-radius:4px;background:linear-gradient(180deg,var(--teal),var(--blue))}}

/* ===== GAIN / LOSS TEXT ===== */
.pos{{color:var(--green)}}
.neg{{color:var(--red)}}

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
  .main{{padding:20px 14px}}
  .sector-nav{{gap:2px}}
  .sector-tab{{padding:8px 10px;font-size:.75rem}}
  .t-assets{{font-size:.76rem}}
  .t-assets th,.t-assets td{{padding:8px 10px}}
  .filter-strip{{gap:5px}}
}}
{RESEARCH_V2_CSS}
{RESEARCH_V3_CSS}
{DRAWDOWN_CSS}
{BACKTEST_CSS}
{SIGNAL_CHANGES_CSS}
{DATA_CONTRACT_CSS}
{BACKTEST_RESULTS_CSS}
{PROFITABILITY_CSS}
{FM_PROTOTYPE_CSS}
{OVERVIEW_COCKPIT_CSS}
{SEARCH_PREVIEW_CSS}
{TOPBAR_DOCK_CSS}
{FUNDAMENTALS_CSS}
{MATRIX_COMMAND_CSS}
{MATRIX_BADGES_CSS}
{RISKZONE_CSS}
</style>
</head>
<body class="research-v2 profile-field-v3 fm">

<!-- TOPBAR -->
<header class="topbar fm-dock">
  <div class="topbar-brand">
    <svg aria-hidden="true" class="brand-chart" fill="none" height="29" viewBox="0 0 30 30" width="29"><rect fill="currentColor" fill-opacity=".08" height="28" rx="8" stroke="currentColor" stroke-opacity=".4" width="28" x="1" y="1"></rect><path d="m6 20 6-7 4 4 8-9m-6 0h6v6" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2.2"></path></svg>
    <span class="brand-name">Financial Monitor<span class="brand-suffix"> Research</span></span>
  </div>
  {nav_html}
  <div class="search-wrap" role="search">
    <svg class="search-icon" fill="none" height="17" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24" width="17"><circle cx="10" cy="10" r="7"></circle><path d="m15 15 6 6"></path></svg>
    <input aria-label="Search ticker or name" autocomplete="off" class="search-input" id="globalSearch" placeholder="Search ticker or name" type="text"/>
    <kbd class="search-kbd" aria-hidden="true">/</kbd>
  </div>
  <div class="topbar-meta">
    <span class="tb-live" title="Research snapshot · {now} · refreshed daily"><i class="ovc-live"></i><time><span class="tb-date">{snap_day} · </span>{snap_hm}<span class="tb-tz"> BRT</span></time></span>
  </div>
</header>

<!-- EXECUTIVE BRIEF -->
{overview_html}

{data_contract_html}

<!-- BACKTEST RESULTS (rendered client-side from DD_DATA on first open) -->
<section class="backtest-board" id="backtest-results" aria-label="Consolidated RSI backtest results"></section>

<!-- PROFITABILITY SCORE (rendered client-side from PROF_DATA on first open) -->
<section class="profit-board" id="profitability" aria-label="Profitability Score and Strategy Score rankings"></section>

<div class="overview-section-heading">
<div><span>MOVEMENTS</span><h2>Signal changes and watchlist</h2><p>Recent RSI signal changes and assets approaching a buy or overbought threshold.</p></div>
<div class="overview-heading-meta"><i></i> Latest snapshot</div>
</div>
{signal_changes_html}

{executive_rankings}

<div class="main">

  {sector_radar_html}

  <!-- RSI MONITOR -->
  <section aria-labelledby="matrixTitle" class="matrix-intro" id="matrix">
    <div class="matrix-intro-copy">
      <span>RSI opportunity matrix</span>
      <h2 id="matrixTitle">Where momentum, drawdown and returns line up.</h2>
      <p>Screen {total} assets by RSI signal, drawdown zone, CAGR and fundamentals. Stack filters or start from a Setup Buy preset, sort any column, and open each asset’s Drawdown Map and RSI backtest.</p>
    </div>
    <div class="matrix-radar-visual" id="matrixSectorContext" style="--context-color:{SECTOR_ALL_COLOR}" title="The radar reflects your sector selection">
      <div aria-hidden="true" class="matrix-radar-stage">{_RADAR_STAGE}</div>
      <strong class="matrix-visually-hidden" id="matrixSectorName">All sectors</strong>
      <small class="matrix-visually-hidden" id="matrixResultCount">{total} of {total} assets</small>
    </div>
    {matrix_filters_html}
  </section>

  <!-- Panels -->
  {sector_panels}
  <div class="global-empty-state" id="globalEmpty">No assets match the current filters.</div>

</div>

<div class="footer">
  Financial Monitor Research · Updated <a>{now}</a> · Data: Yahoo Finance + CoinMetrics + CoinMarketCap · Fundamentals: CVM + SEC EDGAR + BCB · Static research dashboard
</div>

<script>window.DD_DATA={dd_data_json};window.SIGNAL_HISTORY={signal_hist_json};window.FUND_DATA={fund_json};window.BACKTEST_RUNS={backtest_runs_json};</script>
<script>window.PROF_DATA={prof_json};window.MATRIX_BADGES={_badges_payload(badges)};</script>
<script>
{RESEARCH_V2_SCRIPT}
</script>
<script>
{MATRIX_COMMAND_SCRIPT}
</script>
<script>
{MATRIX_BADGES_SCRIPT}
</script>
<script>
{SEARCH_PREVIEW_SCRIPT}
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
<script>
{PROFITABILITY_SCRIPT}
</script>
<script>
{FUNDAMENTALS_SCRIPT}
</script>
<script>
{RISKZONE_SCRIPT}
</script>
</body>
</html>'''


# ==============================================================
# MAIN
# ==============================================================
def _load_br_history():
    db_path = os.getenv("FM_BR_HISTORY_DB")
    registry = os.getenv("FM_BR_HISTORY_REGISTRY")
    if bool(db_path) != bool(registry):
        raise ValueError("Set both FM_BR_HISTORY_DB and FM_BR_HISTORY_REGISTRY")
    public_history = os.getenv("FM_BR_HISTORY_PUBLIC") == "1"
    if not db_path:
        root = Path(__file__).resolve().parent
        manifest = root / "database" / "manifest.json"
        registry = root / "br_history" / "approved.json"
        if not (manifest.exists() and registry.exists()):
            if public_history or manifest.exists() or registry.exists():
                raise FileNotFoundError("Brazilian history requires both the versioned archive and its registry")
            return None
        db_path = cached_public_archive(manifest, root / ".cache" / "br_history")
        public_history = True
    historical = HistoricalPrices(db_path, registry, public=public_history)
    if not historical.rules:
        # Nothing approved yet: every Brazilian history stays on Yahoo, as before the archive.
        return None
    if public_history:
        anchors, _, _ = _load_dd_anchors()
        brazil = {a["ticker"] for a in assets if a.get("setor") == "Brasil"}
        for ticker, rule in historical.rules.items():
            if ticker in brazil and anchors.get(ticker.removesuffix(".SA")) != rule["anchor"]:
                raise ValueError(f"The reviewed start for {ticker} must be registered before publishing")
    return historical


def main():
    started = perf_counter()
    print("=" * 60)
    print("  FINANCIAL MONITOR RESEARCH — Dashboard Generator")
    print("=" * 60)

    historical = _load_br_history()
    if historical:
        print(f"  [info] Brazilian drawdown archive: {historical.path}")

    print("\n[1/3] Fetching RSI for all assets...")
    df = fetch_rsi_data()

    if df.empty:
        print("  [ERROR] No data returned. Check the connection or yfinance.")
        sys.exit(1)

    print(f"  [OK] {len(df)} assets processed")

    print("[2/3] Building drawdown history (long weekly series)...")
    dd_missing = {}
    dd_today = datetime.now(timezone.utc).date()
    entry_rule_runs = {}
    dd_data = build_drawdown_data(df, missing=dd_missing, today=dd_today, historical=historical,
                                  entry_rule_runs=entry_rule_runs)
    print(f"  [OK] drawdown ready for {len(dd_data)}/{len(df)} assets")
    run_files = _write_backtest_runs(entry_rule_runs, dd_data)
    print(f"  [OK] entry-rule re-runs for {len(run_files)} assets in {BACKTEST_RUNS_DIR}")

    # The RiskD1 gate reads the drawdown history's RiskD1, so the signals settle here, before the histories.
    df = _apply_risk_gate(df, dd_data)
    persist_history = _should_persist_history()
    deltas = _update_snapshot(df, persist=persist_history)
    signal_history = _update_signal_history(df, persist=persist_history)
    if not persist_history:
        print("  [info] History files not persisted locally (set FM_PERSIST_HISTORY=1 to write).")

    cdi, cdi_error = None, None
    try:
        cdi = fetch_cdi(end=dd_today)
        print(f"  [OK] CDI (BCB SGS 12) {cdi.first} to {cdi.last}")
    except Exception as exc:
        cdi_error = "Central Bank of Brazil API unavailable in this run"
        print(f"  [WARN] CDI unavailable ({type(exc).__name__}); the Profitability details omit it")

    print("[3/3] Generating dashboard HTML...")
    fund = load_fundamentals()
    if fund["ok"]:
        print(f"  [OK] fundamentals v{fund['meta'].get('methodology_version')} for {len(fund['by_ticker'])} assets "
              f"(refreshed {str(fund['meta'].get('refreshed_at', ''))[:10]})")
    else:
        print(f"  [WARN] fundamentals unavailable: {fund['error']} (column shows '—')")
    html = generate_html(df, deltas, dd_data, signal_history=signal_history, dd_missing=dd_missing, today=dd_today,
                         fund=fund, cdi=cdi, cdi_error=cdi_error, backtest_runs=run_files)
    OUTPUT_FILE.write_text(html, encoding="utf-8")
    print(f"  [OK] Saved to: {OUTPUT_FILE}")
    print(f"  [dd-timing] total generation: {perf_counter() - started:.2f}s; HTML: {OUTPUT_FILE.stat().st_size} bytes")
    print(f"\n  Open in browser: file:///{OUTPUT_FILE.as_posix()}")
    print("=" * 60)


if __name__ == "__main__":
    main()
