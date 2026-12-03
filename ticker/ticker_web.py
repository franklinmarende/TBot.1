#!/usr/bin/env python3
"""Ticker: a read-only web dashboard for the autopilot, in the dark "Ticker" style.

    python ticker_web.py                         # http://127.0.0.1:8766
    python ticker_web.py --port 9000 --project C:/Users/frank/day-trader-skill/trading

Binds to 127.0.0.1 only. Alpaca keys are read server-side from ALPACA_API_KEY /
ALPACA_SECRET_KEY and are never sent to the browser or printed. It only makes GET
calls: it cannot place, change, cancel or close anything.
"""
import argparse, csv, datetime as dt, json, os, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"
NAMES = {"TSLA": "Tesla", "NVDA": "NVIDIA", "AMD": "Advanced Micro Devices", "AAPL": "Apple",
         "META": "Meta Platforms", "AMZN": "Amazon.com", "MSFT": "Microsoft", "PLTR": "Palantir"}
RANGES = {  # range -> (timeframe, days back)
    "1D": ("5Min", 5), "5D": ("15Min", 9), "1M": ("1Hour", 32), "3M": ("1Day", 95), "1Y": ("1Day", 370)}

_cache, _lock = {}, threading.Lock()


def cached(key, ttl, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (now, val)
    return val


def ny_now():
    utc = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    mar = dt.datetime(utc.year, 3, 8)
    dst_start = mar + dt.timedelta(days=(6 - mar.weekday()) % 7, hours=7)
    nov = dt.datetime(utc.year, 11, 1)
    dst_end = nov + dt.timedelta(days=(6 - nov.weekday()) % 7, hours=6)
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-4 if dst_start <= utc < dst_end else -5)))


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def tail(path, n=40):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return [l.rstrip("\n") for l in f.readlines()[-n:]]
    except OSError:
        return []


def get(url):
    key, sec = os.environ.get("ALPACA_API_KEY", ""), os.environ.get("ALPACA_SECRET_KEY", "")
    if not key or not sec:
        raise RuntimeError("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set")
    req = urllib.request.Request(url, headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=12) as r:
        return json.loads(r.read() or b"null")


def iso(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def bars_multi(symbols, timeframe, days):
    start = iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days))
    out, token = {}, None
    for _ in range(10):
        q = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start,
             "limit": 10000, "feed": "iex", "adjustment": "split"}
        if token:
            q["page_token"] = token
        r = get(DATA_URL + "/v2/stocks/bars?" + urllib.parse.urlencode(q)) or {}
        for s, bs in (r.get("bars") or {}).items():
            out.setdefault(s, []).extend(bs)
        token = r.get("next_page_token")
        if not token:
            break
    return out


def last_session(bs):
    """Keep only the bars from the most recent trading date (New York)."""
    if not bs:
        return []
    day = lambda b: (dt.datetime.fromisoformat(b["t"].replace("Z", "+00:00")) - dt.timedelta(hours=5)).date()
    d = day(bs[-1])
    return [b for b in bs if day(b) == d]


def regular_last_session(bs):
    """Bars from the latest regular session (09:30-16:00 New York), ignoring pre-market."""
    off = ny_now().utcoffset()
    def mins(b):
        t = dt.datetime.fromisoformat(b["t"].replace("Z", "+00:00")) + off
        return t.hour * 60 + t.minute
    return last_session([b for b in bs if 570 <= mins(b) < 960])


def journal_trades():
    path = os.path.join("trader", "journal", "trades.csv")
    try:
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def state():
    cfg = read_json("trader/config.json", {}) or {}
    auto = cfg.get("autotrade") or {}
    paper = cfg.get("paper", True) is not False
    base = PAPER_URL if paper else LIVE_URL
    syms = list(auto.get("symbols") or NAMES.keys())
    out = {"now_ny": ny_now().strftime("%Y-%m-%d %H:%M:%S"), "paper": paper, "symbols": syms,
           "names": NAMES, "enabled": bool(auto.get("enabled")), "kill_switch": os.path.exists("trader/STOP"),
           "limits": {k: cfg.get(k) for k in ("budget", "max_loss_per_trade_usd", "max_daily_loss_usd",
                                              "max_trades_per_day", "no_entries_before", "no_entries_after",
                                              "flat_by")},
           "gates": {k: auto.get(k) for k in ("min_sim_avg_R", "min_history_avg_R", "min_history_trades")},
           "bot": read_json("trader/state/autotrade.json", {}) or {},
           "log": tail("trader/state/autotrade.log"), "trades": journal_trades(), "error": None}
    try:
        out["account"] = get(base + "/v2/account")
        out["clock"] = get(base + "/v2/clock")
        out["positions"] = get(base + "/v2/positions") or []
        start = ny_now().replace(hour=0, minute=0, second=0, microsecond=0)
        out["orders"] = get(base + "/v2/orders?" + urllib.parse.urlencode(
            {"status": "all", "nested": "true", "limit": 100, "direction": "desc", "after": iso(start)})) or []
        allsyms = sorted(set(syms) | {p["symbol"] for p in out["positions"] if p.get("asset_class") == "us_equity"})
        out["snapshots"] = cached("snap", 4, lambda: get(DATA_URL + "/v2/stocks/snapshots?" + urllib.parse.urlencode(
            {"symbols": ",".join(allsyms), "feed": "iex"})) or {})
        out["sparks"] = cached("spark:" + ",".join(allsyms), 60, lambda: {
            s: [b["c"] for b in regular_last_session(bs)] for s, bs in bars_multi(allsyms, "15Min", 5).items()})
        try:  # optional: only feeds the "account since start" figure
            out["history"] = cached("hist", 300, lambda: get(base + "/v2/account/portfolio/history?" + urllib.parse.urlencode(
                {"period": "1A", "timeframe": "1D"})) or {})
        except (urllib.error.URLError, OSError, ValueError):
            out["history"] = {}
    except (RuntimeError, urllib.error.URLError, OSError, ValueError) as e:
        out["error"] = "Alpaca: %s" % e
    return out


def bars(symbol, rng):
    tf, days = RANGES.get(rng, RANGES["1D"])
    bs = cached("bars:%s:%s" % (symbol, rng), 30 if rng in ("1D", "5D") else 600,
                lambda: bars_multi([symbol], tf, days).get(symbol, []))
    if rng == "1D":
        bs = regular_last_session(bs)
    return [{"t": b["t"], "c": b["c"]} for b in bs]


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Ticker</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
:root{--bg:#050505;--panel:#0c0c0c;--card:#111111;--line:#1f1f1f;--line2:#2a2a2a;--fg:#f4f4f5;--mute:#8b8b90;
 --dim:#5c5c62;--up:#3ddc84;--up-bg:rgba(61,220,132,.12);--down:#f05252;--down-bg:rgba(240,82,82,.12);--warn:#f5b041;--chip:#1a1a1a}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--fg)}
body{font:14px/1.45 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}
.num{font-variant-numeric:tabular-nums}
.app{display:grid;grid-template-columns:232px 1fr;min-height:100vh;gap:12px;padding:12px}
aside{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:16px 12px;display:flex;flex-direction:column;gap:4px;position:sticky;top:12px;height:calc(100vh - 24px)}
.brand{display:flex;align-items:center;gap:10px;font-weight:600;font-size:16px;padding:2px 6px 14px}
.logo{width:28px;height:28px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#4ade80,#15803d 70%);display:grid;place-items:center;color:#04130a;font-weight:700;font-size:14px}
.search{display:flex;align-items:center;gap:8px;border:1px solid var(--line2);border-radius:10px;padding:7px 10px;margin-bottom:10px;color:var(--mute)}
.search input{all:unset;flex:1;color:var(--fg);font-size:13px}
.nav a{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:10px;color:#cfcfd4;text-decoration:none;font-size:13.5px;cursor:pointer}
.nav a:hover{background:#151515}.nav a.on{background:#1b1b1b;color:#fff}
.nav svg{width:16px;height:16px;stroke:currentColor;fill:none;stroke-width:1.7;opacity:.85}
.sep{height:1px;background:var(--line);margin:10px 4px}
.srow{display:flex;justify-content:space-between;align-items:center;padding:7px 10px;font-size:13px;color:#cfcfd4}
.pill{display:inline-flex;align-items:center;gap:6px;padding:2px 9px;border-radius:999px;font-size:11.5px;font-weight:500;background:var(--chip);color:var(--mute)}
.pill .dot{width:6px;height:6px;border-radius:50%;background:currentColor}
.pill.up{color:var(--up);background:var(--up-bg)}.pill.down{color:var(--down);background:var(--down-bg)}.pill.warn{color:var(--warn);background:rgba(245,176,65,.12)}
.acct{margin-top:auto;border:1px solid var(--line2);border-radius:12px;padding:10px;display:flex;gap:10px;align-items:center}
.avatar{width:32px;height:32px;border-radius:50%;display:grid;place-items:center;font-weight:600;font-size:12px;background:#1d1d1f;color:#d4d4d8;flex:none}
.small{font-size:12px;color:var(--mute)}
main{min-width:0;display:flex;flex-direction:column;gap:12px}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:4px 2px 2px}
h1{font-size:22px;font-weight:600;margin:0;letter-spacing:-.01em}
.hbtns{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.chipbtn{display:inline-flex;align-items:center;gap:8px;border:1px solid var(--line2);border-radius:10px;padding:7px 12px;font-size:13px;color:#d4d4d8;background:transparent}
.btn{border:0;border-radius:10px;padding:8px 14px;font:inherit;font-size:13px;font-weight:600;background:#fff;color:#000;cursor:pointer;display:inline-flex;gap:8px;align-items:center}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;min-width:0}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.kpi .k{font-size:13px;color:#d4d4d8;margin-bottom:12px}.kpi .v{font-size:28px;font-weight:600;letter-spacing:-.02em}
.kpi .s{font-size:12.5px;color:var(--mute);margin-top:4px}
.up{color:var(--up)}.down{color:var(--down)}.mute{color:var(--mute)}
.mid{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:12px}
.right{display:flex;flex-direction:column;gap:12px}
.chead{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
.sym{display:flex;gap:10px;align-items:center}.sym b{font-size:14px}
.tabs{display:flex;gap:2px;background:transparent}
.tabs button{all:unset;cursor:pointer;font-size:12px;color:var(--mute);padding:4px 9px;border-radius:999px}
.tabs button.on{background:#222;color:#fff}
.price{display:flex;align-items:baseline;gap:10px;margin:14px 0 6px;flex-wrap:wrap}.price .p{font-size:28px;font-weight:600;letter-spacing:-.02em}
#chart{width:100%;height:330px;display:block;touch-action:none}
.tt{font:11px Inter,sans-serif}
.ctitle{font-size:13px;color:#d4d4d8;margin:0 0 12px;font-weight:500;display:flex;justify-content:space-between;align-items:center}
.seg{display:grid;grid-template-columns:1fr 1fr;background:#161616;border-radius:10px;padding:3px;margin-bottom:14px}
.seg button{all:unset;text-align:center;padding:7px;border-radius:8px;font-size:13px;color:var(--mute);cursor:pointer}
.seg button.on{background:#262626;color:#fff}
.big{text-align:center;font-size:26px;font-weight:600;letter-spacing:-.02em}.bigsub{text-align:center;font-size:12px;color:var(--mute);margin:2px 0 14px}
.chips{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-bottom:12px}
.chips div{border:1px solid var(--line2);border-radius:999px;text-align:center;font-size:12px;padding:6px 4px;color:#d4d4d8}
.row{display:flex;justify-content:space-between;align-items:center;padding:9px 0;border-top:1px solid var(--line);font-size:13px;gap:8px}
.row:first-child{border-top:0}
.foot{text-align:center;font-size:11.5px;color:var(--mute);margin-top:10px}
.mover{display:flex;align-items:center;gap:10px;padding:9px 0;border-top:1px solid var(--line);cursor:pointer}
.mover:first-of-type{border-top:0}.mover .n{flex:1;min-width:0;font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
table{width:100%;border-collapse:collapse}th,td{padding:11px 10px;text-align:left;white-space:nowrap;font-size:13px}
th{color:var(--mute);font-weight:500;font-size:12px;border-bottom:1px solid var(--line)}
td{border-bottom:1px solid var(--line)}tr:last-child td{border-bottom:0}
td.r,th.r{text-align:right}tbody tr{cursor:pointer}tbody tr:hover td{background:#141414}
.asset{display:flex;gap:10px;align-items:center}.asset .t{font-weight:600}.asset .nm{font-size:12px;color:var(--mute)}
.tw{overflow-x:auto}
.log{font:12px/1.6 ui-monospace,Consolas,monospace;max-height:280px;overflow:auto;white-space:pre-wrap;word-break:break-word}
.log .l{padding:2px 0;color:#a1a1aa}.log .BUY,.log .FLAT{color:var(--up)}.log .PASS{color:#93c5fd}.log .ERROR{color:var(--down)}.log .SKIP{color:#71717a}
.err{border-color:var(--down);color:var(--down)}
.empty{color:var(--mute);padding:14px 2px;font-size:13px}
@media (max-width:1150px){.mid{grid-template-columns:1fr}.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:860px){.app{grid-template-columns:1fr;padding:12px 16px}aside{display:none}.kpi .v{font-size:22px}#chart{height:240px}}
</style></head><body>
<div class="app">
<aside>
 <div class="brand"><div class="logo">T</div>Ticker</div>
 <label class="search"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input id="q" placeholder="Search symbol" autocomplete="off"></label>
 <nav class="nav">
  <a class="on" data-go="top"><svg viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg>Dashboard</a>
  <a data-go="holdings"><svg viewBox="0 0 24 24"><path d="M3 7h18v13H3z"/><path d="M8 7V4h8v3"/></svg>Positions</a>
  <a data-go="orders"><svg viewBox="0 0 24 24"><path d="M6 3h12v18l-3-2-3 2-3-2-3 2z"/><path d="M9 8h6M9 12h6"/></svg>Orders</a>
  <a data-go="trades"><svg viewBox="0 0 24 24"><path d="M4 19V9M10 19V5M16 19v-7M22 19H2"/></svg>Bot trades</a>
  <a data-go="watch"><svg viewBox="0 0 24 24"><path d="m12 3 2.7 5.6 6.2.9-4.5 4.3 1.1 6.1L12 17l-5.5 2.9 1.1-6.1L3.1 9.5l6.2-.9z"/></svg>Watchlist</a>
  <a data-go="activity"><svg viewBox="0 0 24 24"><path d="M3 12h4l3-8 4 16 3-8h4"/></svg>Activity</a>
 </nav>
 <div class="sep"></div>
 <div class="srow">Autopilot <span id="s-auto" class="pill">—</span></div>
 <div class="srow">Account <span id="s-mode" class="pill">—</span></div>
 <div class="srow">Kill switch <span id="s-kill" class="pill">—</span></div>
 <div class="srow">Market <span id="s-mkt" class="pill">—</span></div>
 <div class="acct"><div class="avatar">AP</div><div style="min-width:0"><div style="font-size:13px;font-weight:600">Autopilot</div><div class="small" id="s-acct">—</div></div></div>
</aside>
<main id="top">
 <header><h1>Overview</h1>
  <div class="hbtns"><span class="chipbtn num"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/></svg><span id="clock">—</span></span>
  <button class="btn" id="export"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3v12m0-12-4 4m4-4 4 4M5 15v4h14v-4"/></svg>Export</button></div>
 </header>
 <div id="err"></div>
 <section class="kpis" id="kpis"></section>
 <section class="mid">
  <div class="card">
   <div class="chead"><div class="sym"><div class="avatar" id="c-av">—</div><div><b id="c-sym">—</b><div class="small" id="c-name">—</div></div></div>
    <div class="tabs" id="ranges"></div></div>
   <div class="price"><span class="p num" id="c-price">—</span><span id="c-chg"></span><span class="small" id="c-per"></span></div>
   <svg id="chart" aria-label="price chart"></svg>
   <div class="small" id="c-leg" style="margin-top:6px"></div>
  </div>
  <div class="right">
   <div class="card"><div class="ctitle">Bot ticket <span class="pill" id="t-mode">—</span></div>
    <div class="seg"><button class="on" data-seg="today">Today</button><button data-seg="rules">Rules</button></div>
    <div id="ticket"></div>
    <div class="foot">Read-only. This page cannot place orders.</div></div>
   <div class="card"><div class="ctitle">Top movers</div><div id="movers"></div></div>
  </div>
 </section>
 <section class="card" id="holdings"><div class="ctitle">Holdings <span class="small" id="h-sum"></span></div><div class="tw" id="h-tbl"></div></section>
 <section class="card" id="trades"><div class="ctitle">Bot trades <span class="small" id="tr-sum"></span></div><div class="tw" id="tr-tbl"></div></section>
 <section class="card" id="orders"><div class="ctitle">Today's orders</div><div class="tw" id="o-tbl"></div></section>
 <section class="card" id="watch"><div class="ctitle">Watchlist <span class="small">the bot's symbols · IEX feed</span></div><div class="tw" id="w-tbl"></div></section>
 <section class="card" id="activity"><div class="ctitle">Activity <span class="small">autopilot log</span></div><div class="log" id="log"></div></section>
 <div class="small" id="foot" style="text-align:center;padding:4px 0 8px"></div>
</main></div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const usd=(x,d=2)=>x==null||x===''||isNaN(+x)?'—':(+x<0?'-':'')+'$'+Math.abs(+x).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const sgnUsd=x=>x==null||isNaN(+x)?'—':(+x>=0?'+':'-')+'$'+Math.abs(+x).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const pct=x=>x==null||!isFinite(x)?'—':(x>=0?'+':'')+x.toFixed(2)+'%';
const cls=x=>+x>0?'up':+x<0?'down':'mute';
const arrow=x=>+x>=0?'<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M4 17 10 11l4 4 6-7M14 8h6v6"/></svg>':'<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M4 7l6 6 4-4 6 7M14 16h6v-6"/></svg>';
const nyT=(s,o)=>new Date(s).toLocaleString('en-US',Object.assign({timeZone:'America/New_York'},o));
let S=null,sel=null,rng='1D',seg='today',userPicked=false,CH={pts:[],ref:{}};

function snapInfo(sym){const sn=(S.snapshots||{})[sym]||{};const last=(sn.latestTrade||{}).p,prev=(sn.prevDailyBar||{}).c;
 return {last,prev,chg:last!=null&&prev?last-prev:null,pc:last!=null&&prev?(last-prev)/prev*100:null,day:sn.dailyBar||{}}}
function spark(vals){if(!vals||vals.length<2)return '<span class="mute">—</span>';const w=72,h=22,mn=Math.min(...vals),mx=Math.max(...vals),r=mx-mn||1;
 const p=vals.map((v,i)=>(i/(vals.length-1)*w).toFixed(1)+','+(h-2-(v-mn)/r*(h-4)).toFixed(1)).join(' ');
 const c=vals[vals.length-1]>=vals[0]?'var(--up)':'var(--down)';
 return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><polyline points="${p}" fill="none" stroke="${c}" stroke-width="1.6" stroke-linejoin="round"/></svg>`}
const av=s=>`<div class="avatar">${esc(s.slice(0,2))}</div>`;

function renderSide(){const a=S.account||{},c=S.clock||{};
 $('s-auto').className='pill '+(S.enabled?'up':'warn');$('s-auto').innerHTML='<span class="dot"></span>'+(S.enabled?'On':'Off');
 $('s-mode').className='pill '+(S.paper?'up':'down');$('s-mode').textContent=S.paper?'Paper':'LIVE';
 $('s-kill').className='pill '+(S.kill_switch?'down':'');$('s-kill').textContent=S.kill_switch?'ON':'Off';
 $('s-mkt').className='pill '+(c.is_open?'up':'');$('s-mkt').innerHTML='<span class="dot"></span>'+(c.is_open?'Open':'Closed');
 $('s-acct').textContent=(a.account_number||'—')+(S.paper?' · paper':' · live');
 $('t-mode').className='pill '+(S.paper?'up':'down');$('t-mode').textContent=S.paper?'PAPER':'LIVE';
 $('clock').textContent=nyT(Date.now(),{weekday:'short',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})+' ET';}

function renderKpis(){const a=S.account||{},eq=+a.equity,le=+a.last_equity,day=a.equity?eq-le:null,h=S.history||{};
 const base=+h.base_value||null,tr=base?eq-base:null;const trades=(S.trades||[]).filter(t=>t.status==='closed'&&t.pnl_usd!=='');
 const bot=trades.reduce((s,t)=>s+(+t.pnl_usd||0),0),wins=trades.filter(t=>+t.pnl_usd>0).length;
 const k=[['Portfolio value',usd(a.equity),day!=null?`<span class="${cls(day)}">${arrow(day)} ${pct(day/le*100)}</span> today`:''],
  ['Day P&amp;L',`<span class="${cls(day)}">${sgnUsd(day)}</span>`,"vs yesterday's close"],
  ['Buying power',usd(Math.min(+a.buying_power||0,+(S.limits||{}).budget||Infinity)),`bot budget ${usd((S.limits||{}).budget,0)} · account ${usd(a.buying_power,0)}`],
  ['Bot return',`<span class="${cls(bot)}">${trades.length?sgnUsd(bot):'$0.00'}</span>`,trades.length?`${trades.length} trade${trades.length>1?'s':''} · ${Math.round(wins/trades.length*100)}% wins`+(tr!=null?` · account ${sgnUsd(tr)}`:''):'no closed trades yet']];
 $('kpis').innerHTML=k.map(([t,v,s])=>`<div class="card kpi"><div class="k">${t}</div><div class="v num">${v}</div><div class="s num">${s}</div></div>`).join('');}

function renderTicket(){const L=S.limits||{},b=S.bot||{},today=(S.now_ny||'').slice(0,10);
 const tt=(S.trades||[]).filter(t=>t.date===today),pos=S.positions||[];
 const real=tt.reduce((s,t)=>s+(+t.pnl_usd||0),0),unr=pos.reduce((s,p)=>s+(+p.unrealized_pl||0),0);
 if(seg==='today'){const n=(b.traded||[]).length;
  $('ticket').innerHTML=`<div class="big num ${cls(real+unr)}">${sgnUsd(real+unr)}</div><div class="bigsub">bot P&amp;L today · ${n} of ${L.max_trades_per_day??'—'} trades</div>`+
  `<div class="chips"><div>Entries ${esc(L.no_entries_before)}–${esc(L.no_entries_after)}</div><div>Flat by ${esc(L.flat_by)}</div></div>`+
  ((b.traded||[]).map(s=>{const p=pos.find(p=>p.symbol===s),t=tt.find(t=>t.symbol===s);
    const v=p?+p.unrealized_pl:t?+t.pnl_usd:null,how=p?'open':t?t.exit_type+(t.R?` · ${(+t.R).toFixed(2)}R`:''):'';
    return `<div class="row"><span><b>${esc(s)}</b> <span class="small">${esc(how)}</span></span><span class="num ${cls(v)}">${sgnUsd(v)}</span></div>`}).join('')||
   Object.entries(b.skipped||{}).slice(0,4).map(([s,w])=>`<div class="row"><b>${esc(s)}</b><span class="small" style="text-align:right;white-space:normal">${esc(String(w).slice(0,60))}</span></div>`).join('')||
   '<div class="empty" style="text-align:center">No trades yet today.</div>');}
 else{const G=S.gates||{};$('ticket').innerHTML=[['Budget',usd(L.budget,0)],['Max loss a trade',usd(L.max_loss_per_trade_usd,0)],['Max loss a day',usd(L.max_daily_loss_usd,0)],
  ['Trades a day',L.max_trades_per_day],['Min simulated R',G.min_sim_avg_R],['Min past R',G.min_history_avg_R],['Min past trades',G.min_history_trades]]
  .map(([k,v])=>`<div class="row"><span class="mute">${k}</span><b class="num">${esc(v)}</b></div>`).join('');}}

function renderMovers(){const m=S.symbols.map(s=>({s,...snapInfo(s)})).filter(x=>x.pc!=null).sort((a,b)=>Math.abs(b.pc)-Math.abs(a.pc)).slice(0,5);
 $('movers').innerHTML=m.map(x=>`<div class="mover" data-sym="${x.s}">${av(x.s)}<span class="n">${esc(S.names[x.s]||x.s)}</span><span class="num">${usd(x.last)}</span><span class="num ${cls(x.pc)}" style="min-width:62px;text-align:right">${pct(x.pc)}</span></div>`).join('')||'<div class="empty">No quotes.</div>';}

function table(cols,rows,key){if(!rows.length)return null;return `<table><thead><tr>${cols.map(c=>`<th class="${c.r?'r':''}">${c.h}</th>`).join('')}</tr></thead><tbody>`+
 rows.map(r=>`<tr ${key?`data-sym="${esc(key(r))}"`:''}>${cols.map(c=>`<td class="num ${c.r?'r':''}">${c.f(r)}</td>`).join('')}</tr>`).join('')+'</tbody></table>'}

function renderTables(){const pos=(S.positions||[]).filter(p=>p.asset_class==='us_equity'),tot=pos.reduce((s,p)=>s+(+p.market_value||0),0);
 $('h-sum').textContent=`${pos.length} position${pos.length===1?'':'s'} · ${usd(tot)}`;
 $('h-tbl').innerHTML=table([{h:'Asset',f:p=>`<div class="asset">${av(p.symbol)}<div><div class="t">${esc(p.symbol)}</div><div class="nm">${esc(S.names[p.symbol]||'')}</div></div></div>`},
  {h:'Shares',f:p=>esc(p.qty)},{h:'Avg entry',f:p=>usd(p.avg_entry_price)},{h:'Price',f:p=>usd(p.current_price)},
  {h:'Day change',f:p=>{const i=snapInfo(p.symbol);return `<span class="${cls(i.pc)}">${arrow(i.pc)} ${pct(i.pc)}</span>`}},
  {h:'Trend',f:p=>spark((S.sparks||{})[p.symbol])},{h:'Value',r:1,f:p=>usd(p.market_value)},
  {h:'P&amp;L',r:1,f:p=>`<span class="${cls(p.unrealized_pl)}">${sgnUsd(p.unrealized_pl)}</span>`},
  {h:'Weight',r:1,f:p=>tot?(+p.market_value/tot*100).toFixed(1)+'%':'—'}],pos,p=>p.symbol)||'<div class="empty">No open positions. The bot is flat.</div>';
 const tr=[...(S.trades||[])].reverse(),cl=tr.filter(t=>t.status==='closed'),pn=cl.reduce((s,t)=>s+(+t.pnl_usd||0),0),rs=cl.filter(t=>t.R!=='');
 $('tr-sum').textContent=cl.length?`${cl.length} closed · ${sgnUsd(pn)} · avg ${(rs.reduce((s,t)=>s+(+t.R),0)/(rs.length||1)).toFixed(2)}R`:'';
 $('tr-tbl').innerHTML=table([{h:'Date',f:t=>esc(t.date)},{h:'Asset',f:t=>`<div class="asset">${av(t.symbol)}<div class="t">${esc(t.symbol)}</div></div>`},
  {h:'Qty',f:t=>esc(t.qty)},{h:'Entry',f:t=>usd(t.entry)},{h:'Stop',f:t=>usd(t.stop)},{h:'Target',f:t=>usd(t.target)},{h:'Exit',f:t=>usd(t.exit)},
  {h:'How',f:t=>`<span class="pill ${t.exit_type==='target'?'up':t.exit_type==='stop'?'down':t.status==='open'?'warn':''}">${esc(t.exit_type)}</span>`},
  {h:'Predicted',r:1,f:t=>t.pred_sim_R!==''?(+t.pred_sim_R).toFixed(2)+'R':'—'},{h:'R',r:1,f:t=>t.R!==''?`<span class="${cls(t.R)}">${(+t.R).toFixed(2)}R</span>`:'—'},
  {h:'P&amp;L',r:1,f:t=>`<span class="${cls(t.pnl_usd)}">${sgnUsd(t.pnl_usd===''?null:t.pnl_usd)}</span>`}],tr,t=>t.symbol)||'<div class="empty">No bot trades yet. The nightly review fills this in (trader/journal/trades.csv).</div>';
 const os=[];(S.orders||[]).forEach(o=>{os.push(o);(o.legs||[]).forEach(l=>os.push({...l,_leg:1}))});
 $('o-tbl').innerHTML=table([{h:'Time',f:o=>o.filled_at||o.submitted_at?nyT(o.filled_at||o.submitted_at,{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):'—'},
  {h:'Symbol',f:o=>(o._leg?'<span class="mute">↳ </span>':'')+`<b>${esc(o.symbol)}</b>`},{h:'Side',f:o=>`<span class="${o.side==='buy'?'up':'down'}">${esc(o.side)}</span>`},
  {h:'Type',f:o=>esc(o.type)+(o.order_class&&!o._leg?` <span class="mute">· ${esc(o.order_class)}</span>`:'')},{h:'Qty',r:1,f:o=>esc(o.qty)},
  {h:'Limit / stop',r:1,f:o=>o.stop_price?'stop '+usd(o.stop_price):o.limit_price?usd(o.limit_price):'mkt'},{h:'Fill',r:1,f:o=>o.filled_avg_price?usd(o.filled_avg_price):'—'},
  {h:'Status',r:1,f:o=>`<span class="pill ${o.status==='filled'?'up':/rejected/.test(o.status)?'down':''}">${esc(o.status)}</span>`}],os,o=>o.symbol)||'<div class="empty">No orders today.</div>';
 const held=Object.fromEntries(pos.map(p=>[p.symbol,p]));
 $('w-tbl').innerHTML=table([{h:'Asset',f:s=>`<div class="asset">${av(s)}<div><div class="t">${esc(s)}</div><div class="nm">${esc(S.names[s]||'')}</div></div></div>`},
  {h:'Price',f:s=>usd(snapInfo(s).last)},{h:'Day change',f:s=>{const i=snapInfo(s);return `<span class="${cls(i.pc)}">${arrow(i.pc)} ${pct(i.pc)}</span>`}},
  {h:'Open',f:s=>usd(snapInfo(s).day.o)},{h:'High',f:s=>usd(snapInfo(s).day.h)},{h:'Low',f:s=>usd(snapInfo(s).day.l)},
  {h:'Volume',r:1,f:s=>snapInfo(s).day.v?(+snapInfo(s).day.v).toLocaleString():'—'},{h:'Trend',f:s=>spark((S.sparks||{})[s])},
  {h:'Bot',r:1,f:s=>held[s]?'<span class="pill up">holding</span>':(S.bot.skipped||{})[s]?'<span class="pill">skipped</span>':''}],S.symbols,s=>s)||'';
 const lg=$('log'),atB=lg.scrollTop+lg.clientHeight>=lg.scrollHeight-6;
 lg.innerHTML=(S.log||[]).map(l=>{const m=l.match(/ET\s+(BUY|FLAT|PASS|ERROR|SKIP|NO)\b/);return `<div class="l ${m?m[1]:''}">${esc(l)}</div>`}).join('')||'<div class="empty">No log yet.</div>';
 if(atB)lg.scrollTop=lg.scrollHeight;}

function pickDefault(){if(userPicked&&sel)return;const p=(S.positions||[]).find(p=>p.asset_class==='us_equity');
 if(p){sel=p.symbol;return}const m=S.symbols.map(s=>({s,...snapInfo(s)})).filter(x=>x.pc!=null).sort((a,b)=>Math.abs(b.pc)-Math.abs(a.pc));
 sel=sel||(m[0]?m[0].s:S.symbols[0]);}

async function loadChart(){if(!sel)return;const sym=sel,r=rng;
 $('c-av').textContent=sym.slice(0,2);$('c-sym').textContent=sym;$('c-name').textContent=(S.names[sym]||sym)+' · IEX feed';
 let pts=[];try{pts=await (await fetch(`/api/bars?symbol=${encodeURIComponent(sym)}&range=${r}`,{cache:'no-store'})).json()}catch(e){}
 if(sym!==sel||r!==rng)return;CH.pts=Array.isArray(pts)?pts:[];
 const p=(S.positions||[]).find(p=>p.symbol===sym),ref={};
 if(p){ref.entry=+p.avg_entry_price;(S.orders||[]).forEach(o=>[o,...(o.legs||[])].forEach(x=>{if(x.symbol===sym&&/new|accepted|held|open/.test(x.status)&&x.side==='sell'){if(x.stop_price)ref.stop=+x.stop_price;else if(x.limit_price)ref.target=+x.limit_price}}))}
 CH.ref=ref;drawChart();}

function drawChart(hx){const svg=$('chart'),W=svg.clientWidth||800,H=svg.clientHeight||330,pts=CH.pts,ref=CH.ref;
 const info=snapInfo(sel);
 if(!pts.length){svg.innerHTML=`<text x="${W/2}" y="${H/2}" fill="#8b8b90" text-anchor="middle" class="tt">No bars for this range.</text>`;$('c-price').textContent=usd(info.last);$('c-chg').innerHTML='';$('c-per').textContent='';return}
 const last=rng==='1D'&&info.last!=null?info.last:pts[pts.length-1].c,first=rng==='1D'&&info.prev?info.prev:pts[0].c,ch=last-first;
 $('c-price').textContent=usd(last);$('c-chg').innerHTML=`<span class="${cls(ch)} num" style="font-size:13px">${arrow(ch)} ${sgnUsd(ch)} (${pct(ch/first*100)})</span>`;
 $('c-per').textContent={'1D':'today','5D':'past 5 days','1M':'past month','3M':'past 3 months','1Y':'past year'}[rng];
 const L=46,R=14,T=12,B=26,vals=pts.map(p=>p.c).concat(Object.values(ref));let mn=Math.min(...vals),mx=Math.max(...vals);const pad=(mx-mn)*.08||1;mn-=pad;mx+=pad;
 const x=i=>L+i/(pts.length-1||1)*(W-L-R),y=v=>T+(mx-v)/(mx-mn)*(H-T-B),up=pts[pts.length-1].c>=pts[0].c,col=up?'#3ddc84':'#f05252';
 let g='';const ticks=4;for(let i=0;i<=ticks;i++){const v=mn+(mx-mn)*i/ticks,yy=y(v);g+=`<line x1="${L}" x2="${W-R}" y1="${yy}" y2="${yy}" stroke="#1c1c1c"/><text x="${L-8}" y="${yy+4}" fill="#6b6b70" text-anchor="end" class="tt">$${v.toFixed(v>=1000?0:v>=100?1:2)}</text>`}
 const nx=Math.min(6,pts.length);for(let i=0;i<nx;i++){const k=Math.round(i*(pts.length-1)/(nx-1||1)),d=pts[k].t;
  const lab=rng==='1D'?nyT(d,{hour:'2-digit',minute:'2-digit',hour12:false}):rng==='5D'?nyT(d,{weekday:'short',hour:'2-digit',hour12:false}):nyT(d,{month:'short',day:'numeric'});
  g+=`<text x="${x(k)}" y="${H-6}" fill="#6b6b70" text-anchor="${i===0?'start':i===nx-1?'end':'middle'}" class="tt">${lab}</text>`}
 const line=pts.map((p,i)=>`${i?'L':'M'}${x(i).toFixed(1)},${y(p.c).toFixed(1)}`).join('');
 const area=line+`L${x(pts.length-1).toFixed(1)},${H-B}L${L},${H-B}Z`;
 let refs='';[['entry','#a1a1aa','Entry'],['stop','#f05252','Stop'],['target','#3ddc84','Target']].forEach(([k,c,n])=>{if(ref[k]){const yy=y(ref[k]);
  refs+=`<line x1="${L}" x2="${W-R}" y1="${yy}" y2="${yy}" stroke="${c}" stroke-dasharray="4 4" opacity=".7"/><text x="${W-R-4}" y="${yy-5}" fill="${c}" text-anchor="end" class="tt">${n} $${ref[k].toFixed(2)}</text>`}});
 let hov='';if(hx!=null){const i=Math.max(0,Math.min(pts.length-1,Math.round((hx-L)/(W-L-R)*(pts.length-1)))),px=x(i),py=y(pts[i].c);
  const lab=(rng==='1D'||rng==='5D'?nyT(pts[i].t,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}):nyT(pts[i].t,{month:'short',day:'numeric',year:'numeric'}));
  const tw=lab.length*5.6+68,tx=Math.max(L,Math.min(W-R-tw,px-tw/2)),ty=Math.max(2,py-36);
  hov=`<line x1="${px}" x2="${px}" y1="${T}" y2="${H-B}" stroke="#3f3f46"/><circle cx="${px}" cy="${py}" r="5" fill="${col}" stroke="#0b0b0b" stroke-width="2"/>`+
  `<rect x="${tx}" y="${ty}" width="${tw}" height="22" rx="11" fill="#1f1f1f" stroke="#2f2f2f"/><text x="${tx+10}" y="${ty+15}" fill="#a1a1aa" class="tt">${lab}</text><text x="${tx+tw-10}" y="${ty+15}" fill="#fff" text-anchor="end" class="tt" font-weight="600">$${pts[i].c.toFixed(2)}</text>`}
 svg.setAttribute('viewBox',`0 0 ${W} ${H}`);
 svg.innerHTML=`<defs><linearGradient id="gf" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${col}" stop-opacity=".22"/><stop offset="1" stop-color="${col}" stop-opacity="0"/></linearGradient></defs>${g}<path d="${area}" fill="url(#gf)"/><path d="${line}" fill="none" stroke="${col}" stroke-width="2" stroke-linejoin="round"/>${refs}${hov}`;
 $('c-leg').textContent=Object.keys(ref).length?'Dashed lines: your entry and the bot\'s live stop / target.':'';}

function select(sym){if(!sym)return;sel=sym;userPicked=true;loadChart();scrollTo({top:0,behavior:'smooth'})}

async function tick(){try{S=await (await fetch('/api/state',{cache:'no-store'})).json()}catch(e){$('err').innerHTML='<div class="card err">The Ticker server is not reachable.</div>';return}
 $('err').innerHTML=S.error?`<div class="card err">${esc(S.error)}</div>`:'';const first=!sel;
 renderSide();renderKpis();renderTicket();renderMovers();renderTables();pickDefault();if(first)loadChart();else drawChart(CH.hx);
 $('foot').textContent='Updated '+new Date().toLocaleTimeString()+' · refreshes every 5 s · read-only · New York '+(S.now_ny||'').slice(11,16);}

$('ranges').innerHTML=['1D','5D','1M','3M','1Y'].map(r=>`<button data-r="${r}" class="${r===rng?'on':''}">${r}</button>`).join('');
$('ranges').onclick=e=>{const r=e.target.dataset.r;if(!r)return;rng=r;[...$('ranges').children].forEach(b=>b.classList.toggle('on',b.dataset.r===r));loadChart()};
document.querySelector('.seg').onclick=e=>{const s=e.target.dataset.seg;if(!s)return;seg=s;[...e.currentTarget.children].forEach(b=>b.classList.toggle('on',b.dataset.seg===s));renderTicket()};
document.addEventListener('click',e=>{const r=e.target.closest('[data-sym]');if(r)select(r.dataset.sym);const n=e.target.closest('[data-go]');
 if(n){document.querySelectorAll('.nav a').forEach(a=>a.classList.toggle('on',a===n));document.getElementById(n.dataset.go).scrollIntoView({behavior:'smooth',block:'start'})}});
const svg=$('chart');svg.addEventListener('pointermove',e=>{const b=svg.getBoundingClientRect();CH.hx=(e.clientX-b.left)*(svg.viewBox.baseVal.width||b.width)/b.width;drawChart(CH.hx)});
svg.addEventListener('pointerleave',()=>{CH.hx=null;drawChart()});
$('q').addEventListener('keydown',e=>{if(e.key==='Enter'){const v=e.target.value.trim().toUpperCase();if(/^[A-Z.]{1,6}$/.test(v)){select(v);e.target.value=''}}});
$('export').onclick=()=>{const t=S&&S.trades||[];if(!t.length){alert('No bot trades to export yet.');return}const k=Object.keys(t[0]);
 const csv=[k.join(',')].concat(t.map(r=>k.map(c=>`"${String(r[c]??'').replace(/"/g,'""')}"`).join(','))).join('\n');
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));a.download='bot-trades.csv';a.click()};
addEventListener('resize',()=>drawChart(CH.hx));
tick();setInterval(tick,5000);setInterval(()=>{if(rng==='1D'||rng==='5D')loadChart()},30000);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/state":
                body, ctype = json.dumps(state()).encode(), "application/json"
            elif u.path == "/api/bars":
                q = urllib.parse.parse_qs(u.query)
                sym = (q.get("symbol") or [""])[0].upper()
                if not sym.replace(".", "").isalpha() or len(sym) > 6:
                    self.send_error(400)
                    return
                try:
                    data = bars(sym, (q.get("range") or ["1D"])[0])
                except (RuntimeError, urllib.error.URLError, OSError, ValueError):
                    data = []
                body, ctype = json.dumps(data).encode(), "application/json"
            elif u.path in ("/", "/index.html"):
                body, ctype = PAGE.encode(), "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
        except Exception as e:  # never take the server down over one request
            body, ctype = json.dumps({"error": "%s: %s" % (type(e).__name__, e)}).encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--project", default=os.path.join(os.path.dirname(here), "trading"))
    a = ap.parse_args()
    os.chdir(a.project)
    if not os.path.isdir("trader"):
        sys.exit("no trader/ folder in %s" % a.project)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print("Ticker: http://127.0.0.1:%d  (Ctrl+C to stop)" % a.port, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
