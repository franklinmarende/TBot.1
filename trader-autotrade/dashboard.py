#!/usr/bin/env python3
"""Live, read-only dashboard for the autopilot.

    python dashboard.py            # then open http://127.0.0.1:8765
    python dashboard.py --port 9000

Run from the project folder that holds trader/. Binds to 127.0.0.1 only.
The Alpaca keys are read from environment variables on the server side and
are never sent to the browser. It only makes GET calls: it cannot place,
cancel or close anything.
"""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"


def ny_now():
    """Aware New York time, without needing tz data (US DST rules since 2007)."""
    utc = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    mar = dt.datetime(utc.year, 3, 8)
    dst_start = mar + dt.timedelta(days=(6 - mar.weekday()) % 7, hours=7)
    nov = dt.datetime(utc.year, 11, 1)
    dst_end = nov + dt.timedelta(days=(6 - nov.weekday()) % 7, hours=6)
    tz = dt.timezone(dt.timedelta(hours=-4 if dst_start <= utc < dst_end else -5))
    return dt.datetime.now(tz)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def tail(path, n=60):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return [l.rstrip("\n") for l in f.readlines()[-n:]]
    except OSError:
        return []


def alpaca(base, path):
    key, sec = os.environ.get("ALPACA_API_KEY", ""), os.environ.get("ALPACA_SECRET_KEY", "")
    if not key or not sec:
        raise RuntimeError("ALPACA_API_KEY / ALPACA_SECRET_KEY not set")
    req = urllib.request.Request(base + path, headers={
        "APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"null")


def snapshot():
    cfg = read_json("trader/config.json", {}) or {}
    paper = cfg.get("paper", True) is not False
    base = PAPER_URL if paper else LIVE_URL
    now = ny_now()
    out = {
        "now_ny": now.strftime("%Y-%m-%d %H:%M:%S"),
        "paper": paper,
        "limits": {k: cfg.get(k) for k in ("budget", "max_loss_per_trade_usd", "max_daily_loss_usd",
                                           "max_trades_per_day", "no_entries_before",
                                           "no_entries_after", "flat_by")},
        "symbols": (cfg.get("autotrade") or {}).get("symbols", []),
        "enabled": (cfg.get("autotrade") or {}).get("enabled", False),
        "kill_switch": os.path.exists("trader/STOP"),
        "state": read_json("trader/state/autotrade.json", {}) or {},
        "log": tail("trader/state/autotrade.log"),
        "error": None,
    }
    try:
        out["account"] = alpaca(base, "/v2/account")
        out["clock"] = alpaca(base, "/v2/clock")
        out["positions"] = alpaca(base, "/v2/positions")
        start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        out["orders"] = alpaca(base, "/v2/orders?status=all&nested=true&limit=100&direction=desc"
                                     "&after=" + urllib.request.quote(start))
    except (RuntimeError, urllib.error.URLError, OSError, ValueError) as e:
        out["error"] = "Alpaca: %s" % e
    return out


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Autopilot Live</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--fg:#14171c;--mute:#667085;--line:#e4e7ec;--up:#0f8a4b;--down:#c8322b;--warn:#b26b00;--acc:#2f5bd3}
@media (prefers-color-scheme:dark){:root{--bg:#0e1116;--card:#161a21;--fg:#e8ebf0;--mute:#8b94a5;--line:#262c36;--up:#3ccf7f;--down:#ff6b61;--warn:#f0b04a;--acc:#7c9cff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1200px;margin:0 auto;padding:16px}
header{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;justify-content:space-between;margin-bottom:16px}
h1{font-size:20px;margin:0}h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--mute);margin:0 0 10px}
.pill{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid var(--line)}
.ok{color:var(--up)}.bad{color:var(--down)}.warn{color:var(--warn)}.mute{color:var(--mute)}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));margin-bottom:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:12px;overflow:auto}
.grid .card{margin:0}.k{color:var(--mute);font-size:12px}.v{font-size:22px;font-weight:650;font-variant-numeric:tabular-nums}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--mute);font-weight:500;font-size:12px}td.n,th.n{text-align:right}
pre{margin:0;font:12px/1.5 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-word;max-height:340px;overflow:auto}
.err{background:color-mix(in srgb,var(--down) 12%,transparent);border-color:var(--down)}
.empty{color:var(--mute);padding:8px 0}
</style></head><body><main>
<header><h1>Autopilot Live</h1><div id="badges"></div></header>
<div id="err"></div>
<div class="grid" id="kpis"></div>
<div class="card"><h2>Open positions</h2><div id="pos"></div></div>
<div class="card"><h2>Today's orders</h2><div id="ord"></div></div>
<div class="card"><h2>Today's decisions</h2><div id="dec"></div></div>
<div class="card"><h2>Autopilot log</h2><pre id="log"></pre></div>
<p class="mute" id="foot"></p>
</main><script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const usd=x=>x==null||x===''?'—':(+x).toLocaleString('en-US',{style:'currency',currency:'USD'});
const sgn=x=>+x>0?'ok':+x<0?'bad':'';
const t=s=>s?new Date(s).toLocaleTimeString('en-US',{timeZone:'America/New_York',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):'—';
function table(rows,cols){if(!rows.length)return '<div class="empty">None yet.</div>';
 return '<table><tr>'+cols.map(c=>`<th class="${c.n?'n':''}">${c.h}</th>`).join('')+'</tr>'+
 rows.map(r=>'<tr>'+cols.map(c=>{const v=c.f(r);return `<td class="${c.n?'n ':''}${c.cls?c.cls(r):''}">${v}</td>`}).join('')+'</tr>').join('')+'</table>'}
function flatOrders(os){const out=[];(os||[]).forEach(o=>{out.push(o);(o.legs||[]).forEach(l=>out.push({...l,_leg:true}))});return out}
async function tick(){
 let d;try{d=await (await fetch('/api/state',{cache:'no-store'})).json()}catch(e){$('err').innerHTML='<div class="card err">Dashboard server not reachable.</div>';return}
 const c=d.clock||{},a=d.account||{},pos=d.positions||[],st=d.state||{};
 $('err').innerHTML=d.error?`<div class="card err">${esc(d.error)}</div>`:'';
 $('badges').innerHTML=[
  `<span class="pill ${d.paper?'ok':'bad'}">${d.paper?'PAPER':'LIVE MONEY'}</span>`,
  `<span class="pill ${c.is_open?'ok':'mute'}">${c.is_open?'Market open':'Market closed'}</span>`,
  `<span class="pill ${d.enabled?'ok':'warn'}">Autopilot ${d.enabled?'on':'off'}</span>`,
  d.kill_switch?'<span class="pill bad">KILL SWITCH ON</span>':''].join(' ');
 const eq=+a.equity,le=+a.last_equity,dayPL=a.equity?eq-le:null;
 const upl=pos.reduce((s,p)=>s+(+p.unrealized_pl||0),0);
 const L=d.limits||{};
 $('kpis').innerHTML=[
  ['Equity',usd(a.equity),''],['Today P/L',usd(dayPL),sgn(dayPL)],['Unrealized P/L',usd(upl),sgn(upl)],
  ['Trades today',`${(st.traded||[]).length} / ${L.max_trades_per_day??'—'}`,''],
  ['Max loss a trade / day',`${usd(L.max_loss_per_trade_usd)} / ${usd(L.max_daily_loss_usd)}`,''],
  ['New York',esc((d.now_ny||'').slice(11)),''],
  [c.is_open?'Closes':'Next open',c.is_open?t(c.next_close):(c.next_open?new Date(c.next_open).toLocaleString('en-US',{timeZone:'America/New_York',weekday:'short',hour:'2-digit',minute:'2-digit'}):'—'),''],
  ['Entry window',`${esc(L.no_entries_before)}–${esc(L.no_entries_after)}, flat ${esc(L.flat_by)}`,'']
 ].map(([k,v,cl])=>`<div class="card"><div class="k">${k}</div><div class="v ${cl}">${v}</div></div>`).join('');
 $('pos').innerHTML=table(pos,[
  {h:'Symbol',f:p=>`<b>${esc(p.symbol)}</b>`},{h:'Qty',n:1,f:p=>esc(p.qty)},
  {h:'Avg entry',n:1,f:p=>usd(p.avg_entry_price)},{h:'Last',n:1,f:p=>usd(p.current_price)},
  {h:'Value',n:1,f:p=>usd(p.market_value)},{h:'P/L',n:1,f:p=>usd(p.unrealized_pl),cls:p=>sgn(p.unrealized_pl)},
  {h:'P/L %',n:1,f:p=>(+p.unrealized_plpc*100).toFixed(2)+'%',cls:p=>sgn(p.unrealized_plpc)}]);
 $('ord').innerHTML=table(flatOrders(d.orders),[
  {h:'Time',f:o=>t(o.filled_at||o.submitted_at)},{h:'Symbol',f:o=>(o._leg?'&nbsp;&nbsp;↳ ':'')+esc(o.symbol)},
  {h:'Side',f:o=>esc(o.side),cls:o=>o.side==='buy'?'ok':'bad'},{h:'Type',f:o=>esc(o.type)+(o.order_class&&!o._leg?' · '+esc(o.order_class):'')},
  {h:'Qty',n:1,f:o=>esc(o.filled_qty&&+o.filled_qty?o.filled_qty+'/'+o.qty:o.qty)},
  {h:'Limit / stop',n:1,f:o=>o.stop_price?'stop '+usd(o.stop_price):o.limit_price?usd(o.limit_price):'mkt'},
  {h:'Fill',n:1,f:o=>o.filled_avg_price?usd(o.filled_avg_price):'—'},
  {h:'Status',f:o=>esc(o.status),cls:o=>o.status==='filled'?'ok':/rejected|canceled|expired/.test(o.status)?'mute':'warn'}]);
 const sk=Object.entries(st.skipped||{});
 $('dec').innerHTML=(st.traded||[]).length||sk.length?
  ((st.traded||[]).map(s=>`<div><span class="ok">●</span> <b>${esc(s)}</b> traded</div>`).join('')+
   sk.map(([s,w])=>`<div><span class="mute">○</span> <b>${esc(s)}</b> skipped: <span class="mute">${esc(w)}</span></div>`).join(''))
  :`<div class="empty">No decisions yet for ${esc(st.date||'today')}. Watching ${esc((d.symbols||[]).join(', ')||'the morning scan')}.</div>`;
 const lg=$('log'),atBottom=lg.scrollTop+lg.clientHeight>=lg.scrollHeight-4;
 lg.textContent=(d.log||[]).join('\n')||'No log yet.';if(atBottom)lg.scrollTop=lg.scrollHeight;
 $('foot').textContent='Updated '+new Date().toLocaleTimeString()+' · refreshes every 3 s · read-only';
}
tick();setInterval(tick,3000);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api/state"):
            body, ctype = json.dumps(snapshot()).encode(), "application/json"
        elif self.path in ("/", "/index.html"):
            body, ctype = PAGE.encode(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    if not os.path.isdir("trader"):
        sys.exit("run from the project folder that holds trader/")
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print("Autopilot dashboard: http://127.0.0.1:%d  (Ctrl+C to stop)" % a.port, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
