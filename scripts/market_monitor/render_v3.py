"""
v3 layout (27/11/26), top-down, based on the original monitor:

  1  Macro indicators            (Grok, borrowed)
  2  Market sentiment            (Grok, borrowed)
  3  Major indices               (Grok, borrowed)
  4  Market breadth
     4A % of index constituents above 20/50/200-day SMA — line charts (own calc)
     4B Stockbee Market Monitor  (Grok, borrowed; was 4C)
     4C Breadth table + 4% pulse + momentum share (recent + 10 years)
  5  Core sector ETFs vs SPY (5/21/63-day excess return)
  6  Momentum by group: level, direction, strengthening groups' leaders + ETF,
     group mapping table
Writes market-monitor-v3.html.
"""
import html
import json
import os
import re
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render as R  # noqa: E402
import render_v2 as V2  # noqa: E402
from groups import GROUP_ETF  # noqa: E402

OUT3 = os.path.join(R.ROOT, "docs", "index.html")
ARCH = os.path.join(R.ROOT, "docs", "archive")
DATA = os.path.join(R.ROOT, "data", "monitor")
SECTORS = [("XLK", "科技"), ("XLF", "金融"), ("XLV", "醫療"), ("XLY", "非必需消費"), ("XLP", "必需消費"),
           ("XLE", "能源"), ("XLI", "工業"), ("XLB", "原材料"), ("XLU", "公用"), ("XLRE", "地產"), ("XLC", "通訊")]
C20, C50, C200 = "#42a5f5", "#ff9800", "#ce93d8"


V3_CSS = """
<style>
.page-wrap>.section{background:#101010;border:1px solid #262626;border-radius:10px;padding:14px 16px 10px;margin-bottom:22px}
.page-wrap>.section>.section-title{font-size:12px;color:#cfcfcf;border-left:3px solid var(--amber);margin-bottom:12px}
.mm-wrap{background:#181818;border:1px solid #2a2a2a;border-radius:6px}
.mm-card{background:#1c1c1c;border-color:#2e2e2e}
.mm-box{background:#181818}
.mom-chart{background:#181818;border-color:#2a2a2a}
.mm-t th{background:#222;color:#bbb}
.mm-t tr:nth-child(even) td{background-color:rgba(255,255,255,.025)}
.mm-t tr:hover td{background-color:rgba(255,255,255,.07)}
.mm-t td.tp{background:rgba(76,175,80,.16)}
.mm-t td.tn{background:rgba(244,67,54,.16)}
/* colour classes must beat the row striping/hover (09/12/26 fix) */
.mm-t tbody tr td.g1{background:rgba(76,175,80,.22)}
.mm-t tbody tr td.g2{background:#1b5e20;color:#fff}
.mm-t tbody tr td.r1{background:rgba(244,67,54,.22)}
.mm-t tbody tr td.r2{background:#8e1b1b;color:#fff}
.mm-t tbody tr td.a1{background:rgba(255,193,7,.22)}
.mm-t tbody tr td.tp{background:rgba(76,175,80,.16)}
.mm-t tbody tr td.tn{background:rgba(244,67,54,.16)}
.table-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
.chart-grid2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
@media (max-width:640px){.chart-grid2{grid-template-columns:1fr}}
@media (max-width:640px){
 .table-wrap .data-table{font-size:11px;width:100%}
 .table-wrap .data-table th,.table-wrap .data-table td{padding:6px 3px;font-size:10.5px;letter-spacing:0}
 .table-wrap .data-table th{font-size:9px}
 .table-wrap .sym-name,.table-wrap .rsi-track,.table-wrap .ad-cnt{display:none}
 .table-wrap .sym{font-size:12px}
 .table-wrap .chg-pill{padding:1px 3px;font-size:10.5px}
 .table-wrap .rsi-wrap{gap:0}
 .table-wrap .dsk{display:none}
 .page-wrap>.section{padding:12px 8px 8px}
}
.sub-title{color:#bdbdbd;font-size:11px}
</style>
"""


def tcls(x):
    if x is None or x != x:
        return ""
    return "tp" if x > 0 else ("tn" if x < 0 else "")


# ---------------------------------------------------------------- charts
def line_chart(series, w=360, hgt=190, ymin=0, ymax=100, colors=(), labels=(), title=""):
    """series: list of pd.Series sharing an index."""
    pl, pr, pt, pb = 30, 38, 18, 20
    iw, ih = w - pl - pr, hgt - pt - pb
    idx = series[0].index
    n = len(idx)
    X = lambda k: pl + (k / (n - 1 if n > 1 else 1)) * iw
    Y = lambda v: pt + ih - (v - ymin) / (ymax - ymin) * ih
    g = []
    for v in (ymin, (ymin + ymax) / 2, ymax) if ymax - ymin != 100 else (0, 25, 50, 75, 100):
        g.append(f'<line x1="{pl}" y1="{Y(v):.1f}" x2="{pl+iw}" y2="{Y(v):.1f}" stroke="#2a2a2a"/>'
                 f'<text x="{pl-4}" y="{Y(v)+3:.1f}" text-anchor="end" font-size="9" fill="#888">{v:g}</text>')
    for k in sorted({0, n // 2, n - 1}):
        g.append(f'<text x="{X(k):.1f}" y="{hgt-5}" text-anchor="middle" font-size="9" fill="#888">{R.ddmm(idx[k])}</text>')
    lines, ends = [], []
    for s, col in zip(series, colors):
        pts = [(X(k), Y(v)) for k, v in enumerate(s.tolist()) if v == v]
        if len(pts) < 2:
            continue
        lines.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}" fill="none" stroke="{col}" stroke-width="1.6"/>')
        lv = s.dropna().iloc[-1]
        ends.append([Y(lv), f"{lv:.0f}", col])
    # end labels: keep at least 11 units apart so they never overlap
    ends.sort(key=lambda e: e[0])
    for i in range(1, len(ends)):
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 11)
    over = ends[-1][0] - (pt + ih) if ends else 0
    if over > 0:
        for e in ends:
            e[0] -= over
    for y, txt, col in ends:
        lines.append(f'<text x="{pl+iw+3}" y="{y+3:.1f}" font-size="9" fill="{col}">{txt}</text>')
    leg = "".join(f'<span style="margin-right:8px;white-space:nowrap"><span style="display:inline-block;width:9px;height:3px;'
                  f'background:{c};vertical-align:middle;margin-right:3px"></span>{R.esc(l)}</span>'
                  for c, l in zip(colors, labels))
    return (f'<div class="mom-chart" style="padding:8px"><div style="font-size:11px;font-weight:700;color:#ccc;margin-bottom:4px">'
            f'{R.esc(title)} <span style="font-weight:400;color:var(--text-muted)">{leg}</span></div>'
            f'<svg viewBox="0 0 {w} {hgt}" xmlns="http://www.w3.org/2000/svg">{"".join(g)}{"".join(lines)}</svg></div>')


def sec4a():
    p = os.path.join(DATA, "index_breadth.csv")
    if not os.path.exists(p):
        return '<div class="mm-box">4A 數據未有（等下一次 run）。</div>'
    d = pd.read_csv(p, index_col="date", parse_dates=True).iloc[-130:]
    try:
        cnt = json.load(open(os.path.join(DATA, "index_members.json")))
    except Exception:  # noqa: BLE001
        cnt = {}
    names = sorted({c.split("|")[0] for c in d.columns},
                   key=lambda x: ["S&P 500", "Nasdaq-100", "Dow 30", "Russell 2000"].index(x)
                   if x in ["S&P 500", "Nasdaq-100", "Dow 30", "Russell 2000"] else 9)
    charts = "".join(
        line_chart([d[f"{nm}|20"], d[f"{nm}|50"], d[f"{nm}|200"]], colors=(C20, C50, C200),
                   labels=("> 20 日", "> 50 日", "> 200 日"), title=f"{nm}（{cnt.get(nm, '?')} 隻）")
        for nm in names)
    missing = [x for x in ["S&P 500", "Nasdaq-100", "Dow 30"] if x not in names]
    return (f'<div class="chart-grid2">{charts}</div>'
            f'<p class="mm-note">% 成份股收市高過 20／50／200 日簡單平均線，最近 130 個交易日。成份股名單：S&amp;P 500 用 Wikipedia，Nasdaq-100 用 NASDAQ 官網 API，'
            f'Dow 30 用 SSGA DIA 持倉；Russell 2000 唔包（冇攞到成份股名單）。全段歷史都用今日嘅名單，所以舊啲嘅數係近似值。價錢 = Yahoo Finance。'
            + (f' 今次攞唔到：{"、".join(missing)}。' if missing else "") + '</p>')


def sec4b_grok(live):
    a = live.find('id="s4-breadth"')
    b = live.find('<div class="section"', a + 10)
    blk = live[a:b] if a >= 0 else ""
    k = blk.find("<!-- 4C")
    if k < 0:
        return '<div class="mm-box">Grok 嘅 Stockbee 部分今日搵唔到。</div>'
    part = blk[k:]
    part = part[:part.rfind("</div>")]  # drop the section's closing div
    part = part.replace("4C — Stockbee", "4B — Stockbee", 1)
    return part.replace("Stockbee Market Monitor</div>",
                        'Stockbee Market Monitor<span class="mm-tag" style="background:#555">Grok 數據（暫借）</span></div>', 1)


def mom10y_chart(h):
    p = os.path.join(DATA, "mom10y.csv")
    if not os.path.exists(p):
        return '<div class="mm-box">10 年動力股比例：數據計緊（另一個 job，第一次要大約一個鐘）。</div>'
    w = pd.read_csv(p, index_col="date", parse_dates=True)["mom_pct"]
    recent = h["mom_pct"].dropna()
    recent = recent[recent.index > w.index[-1]]
    if len(recent):
        recent = recent.groupby(recent.index.to_period("W")).tail(1)
        w = pd.concat([w, recent])
    W, H = 700, 210
    pl, pr, pt, pb = 34, 40, 14, 22
    iw, ih = W - pl - pr, H - pt - pb
    ymax = max(10, (int(w.max() / 10) + 1) * 10)
    n = len(w)
    X = lambda k: pl + k / (n - 1) * iw
    Y = lambda v: pt + ih - v / ymax * ih
    g = [f'<line x1="{pl}" y1="{Y(v):.1f}" x2="{pl+iw}" y2="{Y(v):.1f}" stroke="#2a2a2a"/>'
         f'<text x="{pl-4}" y="{Y(v)+3:.1f}" text-anchor="end" font-size="9" fill="#888">{v}%</text>'
         for v in range(0, ymax + 1, 10)]
    years = sorted({d.year for d in w.index})
    for yr in years:
        k = next(i for i, d in enumerate(w.index) if d.year == yr)
        g.append(f'<line x1="{X(k):.1f}" y1="{pt}" x2="{X(k):.1f}" y2="{pt+ih}" stroke="#222"/>'
                 f'<text x="{X(k)+2:.1f}" y="{H-6}" font-size="9" fill="#888">{yr}</text>')
    pts = " ".join(f"{X(k):.1f},{Y(v):.1f}" for k, v in enumerate(w.tolist()))
    lv = w.iloc[-1]
    pct = 100 * (w <= lv).mean()
    svg = (f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg">{"".join(g)}'
           f'<polyline points="{pts}" fill="none" stroke="#ce93d8" stroke-width="1.4"/>'
           f'<circle cx="{X(n-1):.1f}" cy="{Y(lv):.1f}" r="3" fill="#ce93d8"/>'
           f'<text x="{X(n-1)+4:.1f}" y="{Y(lv)+3:.1f}" font-size="10" fill="#ce93d8">{lv:.1f}%</text></svg>')
    return (f'<div class="sub-title">動力股比例：10 年（每星期最後一個交易日）</div><div class="mom-chart" style="padding:8px">{svg}</div>'
            f'<p class="mm-note">{R.ddmm(w.index[0])}/{w.index[0].year} 至今，{n} 個星期。今日 {lv:.1f}%，'
            f'10 年入面有 {pct:.0f}% 嘅星期等於或者低過今日。定義同每日數字一樣（$5、30 萬股、$500 萬、63 日 ≥ +20%）。'
            '用今日嘅股票名單倒計，冇計已經除牌嘅股票，舊時嘅數會偏高少少：當大概走勢睇，唔好當準確歷史。</p>')


# ---------------------------------------------------------------- interactive momentum charts
HOVER_JS = """
<script>
(function(){
  document.querySelectorAll('table[data-sortable]').forEach(function(t){
    var heads=t.rows[0].cells;
    for(let c=2;c<=4;c++){heads[c].style.cursor='pointer';heads[c].addEventListener('click',function(){
      var rows=Array.prototype.slice.call(t.rows,1), dir=t.getAttribute('data-dir'+c)==='d'?1:-1;
      t.setAttribute('data-dir'+c,dir===-1?'d':'a');
      rows.sort(function(a,b){return dir*(parseFloat(a.cells[c].textContent)-parseFloat(b.cells[c].textContent));});
      rows.forEach(function(r){t.tBodies[0].appendChild(r);});
    });}
  });
})();
</script>
<script>
(function(){
  function fmt(p,ref){return p.d+' · '+p.v.toFixed(1)+'% · '+ref+'第 '+Math.round(p.p)+' 百分位';}
  document.querySelectorAll('svg[data-pts]').forEach(function(svg){
    var pts=JSON.parse(svg.getAttribute('data-pts')); var ref=svg.getAttribute('data-ref')||'10 年';
    var ns='http://www.w3.org/2000/svg';
    var vb=svg.viewBox.baseVal;
    var line=document.createElementNS(ns,'line');line.setAttribute('stroke','#666');line.setAttribute('y1',0);line.setAttribute('y2',vb.height);line.style.display='none';
    var dot=document.createElementNS(ns,'circle');dot.setAttribute('r',3.5);dot.setAttribute('fill','#fff');dot.style.display='none';
    svg.appendChild(line);svg.appendChild(dot);
    var tip=document.createElement('div');
    tip.style.cssText='position:absolute;pointer-events:none;background:#111;border:1px solid #555;color:#eee;font-size:11px;padding:3px 6px;border-radius:4px;white-space:nowrap;display:none;z-index:9';
    svg.parentNode.style.position='relative';svg.parentNode.appendChild(tip);
    function move(ev){
      var e=ev.touches?ev.touches[0]:ev;var r=svg.getBoundingClientRect();
      var x=(e.clientX-r.left)/r.width*vb.width;var best=pts[0];
      for(var i=1;i<pts.length;i++){if(Math.abs(pts[i].x-x)<Math.abs(best.x-x))best=pts[i];}
      line.setAttribute('x1',best.x);line.setAttribute('x2',best.x);line.style.display='';
      dot.setAttribute('cx',best.x);dot.setAttribute('cy',best.y);dot.style.display='';
      tip.textContent=fmt(best,ref);tip.style.display='';
      var px=best.x/vb.width*r.width, py=best.y/vb.height*r.height;
      tip.style.left=Math.min(Math.max(px-60,0),r.width-170)+'px';tip.style.top=Math.max(py-30,0)+'px';
    }
    function hide(){line.style.display='none';dot.style.display='none';tip.style.display='none';}
    svg.addEventListener('mousemove',move);svg.addEventListener('touchstart',move,{passive:true});
    svg.addEventListener('touchmove',move,{passive:true});svg.addEventListener('mouseleave',hide);
  });
})();
</script>
"""


def mom_chart(series, ref, title, note, W=700, H=210, color="#ce93d8", ref_label="10 年"):
    """series: dated mom_pct values to plot; ref: 10y weekly series for percentiles."""
    import json as _json
    series = series.dropna()
    pl, pr, pt, pb = 34, 64, 14, 22
    iw, ih = W - pl - pr, H - pt - pb
    ymax = max(10, (int(max(series.max(), ref.quantile(.95)) / 10) + 1) * 10)
    n = len(series)
    X = lambda k: pl + k / (n - 1 if n > 1 else 1) * iw
    Y = lambda v: pt + ih - v / ymax * ih
    g = [f'<line x1="{pl}" y1="{Y(v):.1f}" x2="{pl+iw}" y2="{Y(v):.1f}" stroke="#2a2a2a"/>'
         f'<text x="{pl-4}" y="{Y(v)+3:.1f}" text-anchor="end" font-size="9" fill="#888">{v}%</text>'
         for v in range(0, ymax + 1, 10)]
    labs = []
    for q, lab, col in [(.05, "第 5", "#c62828"), (.10, "第 10", "#ef5350"), (.50, "中位數", "#9e9e9e"),
                        (.90, "第 90", "#66bb6a"), (.95, "第 95", "#2e7d32")]:
        v = ref.quantile(q)
        g.append(f'<line x1="{pl}" y1="{Y(v):.1f}" x2="{pl+iw}" y2="{Y(v):.1f}" stroke="{col}" stroke-dasharray="4 3" stroke-width="1"/>')
        labs.append([Y(v), f"{lab} {v:.1f}%", col])
    # keep percentile labels at least 11 units apart (top to bottom)
    labs.sort(key=lambda e: e[0])
    for i in range(1, len(labs)):
        labs[i][0] = max(labs[i][0], labs[i - 1][0] + 11)
    over = labs[-1][0] - (pt + ih + 4)
    if over > 0:
        for e in labs:
            e[0] -= over
    for y, txt, col in labs:
        g.append(f'<text x="{pl+iw+3}" y="{y+3:.1f}" font-size="9" fill="{col}">{txt}</text>')
    idx = series.index
    if (idx[-1] - idx[0]).days > 800:
        last_x = -999
        for yr in sorted({d.year for d in idx}):
            k = next(i for i, d in enumerate(idx) if d.year == yr)
            if X(k) - last_x < 28:  # skip a year label that would overlap the previous one
                continue
            last_x = X(k)
            g.append(f'<text x="{X(k)+2:.1f}" y="{H-6}" font-size="9" fill="#888">{yr}</text>')
    else:
        for k in sorted({0, n // 4, n // 2, 3 * n // 4, n - 1}):
            g.append(f'<text x="{X(k):.1f}" y="{H-6}" text-anchor="middle" font-size="9" fill="#888">{R.ddmm(idx[k])}</text>')
    refv = ref.values
    pts = [{"x": round(X(k), 1), "y": round(Y(v), 1), "v": float(v), "d": d.strftime("%d/%m/%Y"),
            "p": float(100 * (refv <= v).mean())} for k, (d, v) in enumerate(series.items())]
    poly = " ".join(f"{p['x']},{p['y']}" for p in pts)
    lv, lp = pts[-1]["v"], pts[-1]["p"]
    svg = (f"<svg viewBox=\"0 0 {W} {H}\" xmlns=\"http://www.w3.org/2000/svg\" style=\"touch-action:pan-y;cursor:crosshair\" "
           f"data-ref='{ref_label}' data-pts='{_json.dumps(pts, separators=(',', ':'))}'>{''.join(g)}"
           f'<polyline points="{poly}" fill="none" stroke="{color}" stroke-width="1.4"/>'
           f'<circle cx="{pts[-1]["x"]}" cy="{pts[-1]["y"]}" r="3" fill="{color}"/></svg>')
    return (f'<div class="sub-title">{R.esc(title)}</div><div class="mom-chart" style="padding:8px">{svg}</div>'
            f'<p class="mm-note">今日 {lv:.1f}%，係{ref_label}入面第 {lp:.0f} 百分位（即係 {lp:.0f}% 嘅{"交易日" if ref_label != "10 年" else "星期"}等於或者低過今日）。'
            f'將游標放喺線上（手機用手指撳住）就見到嗰日嘅數值、日期同百分位。{note}</p>')


def momentum_charts(h):
    p = os.path.join(DATA, "mom10y.csv")
    if not os.path.exists(p):
        return '<div class="mm-box">10 年動力股比例：數據計緊。</div>'
    w = pd.read_csv(p, index_col="date", parse_dates=True)["mom_pct"].dropna()
    daily = h["mom_pct"].dropna()
    recent = daily.iloc[-260:]
    after = daily[daily.index > w.index[-1]]
    if len(after):
        after = after.groupby(after.index.to_period("W")).tail(1)
        w10 = pd.concat([w, after])
    else:
        w10 = w
    ref = w10
    return (mom_chart(recent, recent, "動力股比例：最近 260 個交易日（每日）",
                      "百分位線用呢 260 個交易日自己計（08/12 改）。", ref_label="最近 260 日")
            + mom_chart(w10, ref, "動力股比例：10 年（每星期最後一個交易日）",
                        "定義同每日數字一樣（$5、30 萬股、$500 萬、63 日 ≥ +20%）。用今日嘅股票名單倒計，冇計已經除牌嘅股票，"
                        "舊時嘅數會偏高少少：當大概走勢睇，唔好當準確歷史。"))


# ---------------------------------------------------------------- 4A extra: 20-session trend charts (hover)
MULTI_JS = """
<script>
(function(){
  document.querySelectorAll('svg[data-multi]').forEach(function(svg){
    var D=JSON.parse(svg.getAttribute('data-multi')), ns='http://www.w3.org/2000/svg', vb=svg.viewBox.baseVal;
    var line=document.createElementNS(ns,'line');line.setAttribute('stroke','#666');line.setAttribute('y1',0);line.setAttribute('y2',vb.height);line.style.display='none';svg.appendChild(line);
    var tip=document.createElement('div');
    tip.style.cssText='position:absolute;pointer-events:none;background:#111;border:1px solid #555;color:#eee;font-size:11px;padding:3px 6px;border-radius:4px;white-space:nowrap;display:none;z-index:9';
    svg.parentNode.style.position='relative';svg.parentNode.appendChild(tip);
    function move(ev){
      var e=ev.touches?ev.touches[0]:ev, r=svg.getBoundingClientRect(), x=(e.clientX-r.left)/r.width*vb.width, k=0;
      for(var i=1;i<D.x.length;i++){if(Math.abs(D.x[i]-x)<Math.abs(D.x[k]-x))k=i;}
      line.setAttribute('x1',D.x[k]);line.setAttribute('x2',D.x[k]);line.style.display='';
      var h='<b>'+D.d[k]+'</b>';
      D.s.forEach(function(s){var v=s.v[k];h+='<br><span style="color:'+s.c+'">■</span> '+s.n+': '+(v===null?'—':(v>0&&s.sign?'+':'')+v.toFixed(s.nd)+s.u);});
      tip.innerHTML=h;tip.style.display='';
      var px=D.x[k]/vb.width*r.width;tip.style.left=Math.min(Math.max(px-70,0),r.width-150)+'px';tip.style.top='4px';
    }
    function hide(){line.style.display='none';tip.style.display='none';}
    svg.addEventListener('mousemove',move);svg.addEventListener('touchstart',move,{passive:true});
    svg.addEventListener('touchmove',move,{passive:true});svg.addEventListener('mouseleave',hide);
  });
})();
</script>
"""


def multi_chart(dates, series, title, unit="%", nd=1, sign=False, zero=False, W=360, H=190):
    """series: list of (name, values list, color)."""
    import json as _json
    pl, pr, pt, pb = 30, 12, 10, 20
    iw, ih = W - pl - pr, H - pt - pb
    vals = [v for _, vs, _ in series for v in vs if v == v]
    lo, hi = min(vals), max(vals)
    if zero:
        lo, hi = min(lo, 0), max(hi, 0)
    pad = (hi - lo) * 0.1 or 1
    lo, hi = lo - pad, hi + pad
    if unit == "%" and not sign:
        lo, hi = max(0, lo), min(100, hi)
    n = len(dates)
    X = lambda k: pl + k / (n - 1 if n > 1 else 1) * iw
    Y = lambda v: pt + ih - (v - lo) / (hi - lo) * ih
    step = [1, 2, 5, 10, 20, 25, 50][min(6, max(0, int((hi - lo) / 5).bit_length() - 1))]
    g = []
    v0 = int(lo // step + 1) * step
    while v0 <= hi:
        g.append(f'<line x1="{pl}" y1="{Y(v0):.1f}" x2="{pl+iw}" y2="{Y(v0):.1f}" stroke="{"#555" if v0 == 0 else "#2a2a2a"}"/>'
                 f'<text x="{pl-4}" y="{Y(v0)+3:.1f}" text-anchor="end" font-size="9" fill="#888">{("+" if sign and v0 > 0 else "")}{v0:g}</text>')
        v0 += step
    for k in sorted({0, n // 2, n - 1}):
        g.append(f'<text x="{X(k):.1f}" y="{H-5}" text-anchor="middle" font-size="9" fill="#888">{R.ddmm(dates[k])}</text>')
    lines = []
    for name, vs, col in series:
        pts = [(X(k), Y(v)) for k, v in enumerate(vs) if v == v]
        lines.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}" fill="none" stroke="{col}" stroke-width="1.6"/>')
        lines += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="1.8" fill="{col}"/>' for x, y in pts]
    data = {"x": [round(X(k), 1) for k in range(n)], "d": [d.strftime("%d/%m") for d in dates],
            "s": [{"n": nm, "c": col, "u": (" pp" if sign else unit), "nd": nd, "sign": sign,
                   "v": [round(float(v), 2) if v == v else None for v in vs]} for nm, vs, col in series]}
    leg = "".join(f'<span style="margin-right:8px;white-space:nowrap"><span style="display:inline-block;width:9px;height:3px;'
                  f'background:{c};vertical-align:middle;margin-right:3px"></span>{R.esc(nm)}</span>' for nm, _, c in series)
    return (f'<div class="mom-chart" style="padding:8px"><div style="font-size:11px;font-weight:700;color:#ccc;margin-bottom:4px">'
            f'{R.esc(title)} <span style="font-weight:400;color:var(--text-muted)">{leg}</span></div>'
            f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" style="touch-action:pan-y;cursor:crosshair" '
            f"data-multi='{_json.dumps(data, separators=(',', ':'))}'>{''.join(g)}{''.join(lines)}</svg></div>")


def trend20(h, latest, n=20):
    t = h.iloc[-n:]
    c1 = multi_chart(list(t.index), [("> 20 日 EMA", t.pct20.tolist(), C20), ("> 50 日 SMA", t.pct50.tolist(), C50)],
                     "% 高過均線（全市場）")
    rel = ((latest.get("themes") or {}).get("rel_closes")) or {}
    if all(k in rel for k in ("SPY", "RSP", "IWM")):
        df = pd.DataFrame({k: pd.Series({pd.Timestamp(d): v for d, v in rel[k]}) for k in ("SPY", "RSP", "IWM")}).dropna()
        df = df.iloc[-(n + 1):]
        base = df.iloc[0]
        ret = (df / base - 1) * 100
        sp = ret.iloc[1:]
        c3 = multi_chart(list(sp.index), [("RSP − SPY", (sp.RSP - sp.SPY).tolist(), "#42a5f5"),
                                          ("IWM − SPY", (sp.IWM - sp.SPY).tolist(), "#ff9800")],
                         f"參與度：{R.ddmm(df.index[0])} 收市至今累計跑贏 SPY（pp）", sign=True, zero=True, nd=2)
        note3 = (f'右圖：由 {R.ddmm(df.index[0])} 收市起計，RSP（S&amp;P 500 等權重）同 IWM（Russell 2000）嘅累計回報減 SPY，'
                 '單位係百分點；高過 0 = 跑贏 SPY，即係參與度闊過大型股。')
    else:
        c3, note3 = '<div class="mm-box">RSP／IWM 數據等下一次 run。</div>', ""
    return (f'<div class="chart-grid2">{c1}{c3}</div>'
            f'<p class="mm-note">最近 {n} 個交易日。左圖：全市場（同 4C 一樣嘅宇宙同定義）% 高過 20 日 EMA 同 50 日 SMA。'
            f'{note3}游標放喺圖上（手機用手指撳住）會顯示嗰日每條線嘅數值。</p>')


# ---------------------------------------------------------------- Sections 1–3, 4B (own data, 27/11/26)
def _ctx():
    p = os.path.join(DATA, "context.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def _card(k, v, s, cls=""):
    return f'<div class="mm-card"><div class="k">{k}</div><div class="v {cls}">{v}</div><div class="s">{s}</div></div>'


def _pct(x, nd=2):
    return "—" if x is None else f'<span class="{"text-green" if x > 0 else ("text-red" if x < 0 else "")}">{x*100:+.{nd}f}%</span>'


def sec1(ctx):
    m = ctx.get("macro")
    if not m:
        return '<div class="mm-box">Macro 數據今次攞唔到。</div>'
    spec = [("VIX", "VIX", "恐慌指數", "{:.2f}"), ("DXY", "DXY", "美元指數", "{:.3f}"), ("TNX", "10Y", "美債息 %", "{:.3f}"),
            ("GOLD", "Gold", "金 USD/oz", "{:,.1f}"), ("OIL", "WTI", "油 USD/bbl", "{:.2f}"), ("BTC", "Bitcoin", "USD", "{:,.0f}")]
    cards = "".join(_card(lab, (fmt.format(m[k]["price"]) if m.get(k) else "—"),
                          f'{sub} · {_pct(m[k]["chg"]) if m.get(k) else ""}') for k, lab, sub, fmt in spec)
    dates = sorted({v["date"] for v in m.values() if v})
    return (f'<div class="mm-cards">{cards}</div><p class="mm-note">Yahoo Finance 日線（{"、".join(R.ddmm(d) for d in dates)}），'
            '變幅對比上一根日線。金同油係近月期貨（GC=F、CL=F）；Bitcoin 用當日 UTC 日線。</p>')


def sec2(ctx):
    fg, pc = ctx.get("fear_greed"), ctx.get("cboe")
    cards = []
    if fg:
        cards.append(_card("CNN Fear &amp; Greed", f'{fg["score"]:.0f}', f'{R.esc(str(fg["rating"]).title())} · 前一日 {fg["previous_close"]:.0f}'))
        cards.append(_card("1 星期前 / 1 個月前", f'{fg["previous_1_week"]:.0f} / {fg["previous_1_month"]:.0f}', f'1 年前 {fg["previous_1_year"]:.0f}'))
    else:
        cards.append(_card("CNN Fear &amp; Greed", "—", "今次攞唔到"))
    if pc and pc.get("ratio") is not None:
        cards.append(_card("Cboe Equity Put/Call", f'{pc["ratio"]:.2f}', f'Calls {pc["calls"]:,} / Puts {pc["puts"]:,}'))
    else:
        cards.append(_card("Cboe Equity Put/Call", "—", R.esc((pc or {}).get("note") or "今次攞唔到")))
    ts = R.esc(str((fg or {}).get("timestamp", ""))[:16].replace("T", " "))
    return (f'<div class="mm-cards">{"".join(cards)}</div>'
            f'<p class="mm-note">Fear &amp; Greed = CNN graphdata（時間 {ts} UTC）。Put/Call = Cboe Daily Market Statistics 嘅 EQUITY PUT/CALL RATIO，'
            f'{R.ddmm(ctx.get("asof", ""))} 收市；Cboe 未出就留空，唔會用上一日。高 = 多人買 put（驚），低 = 自滿。</p>')


def _g_pct(x, nd=2):
    return "" if x is None else f"{x*100:+.{nd}f}%"


def _g_cls(x):
    return "" if x is None or abs(x) < 5e-5 else ("text-green" if x > 0 else "text-red")


def _g_rsi(f):
    if f is None:
        return '<span class="na-val"></span>'
    if f >= 70:
        fill, txt = "rsi-fill rsi-ob", "text-red"
    elif f <= 30:
        fill, txt = "rsi-fill rsi-os", "text-green"
    else:
        fill, txt = "rsi-fill rsi-neu", ""
    return (f'<div class="rsi-wrap"><span class="{txt}">{f:.1f}</span><div class="rsi-track">'
            f'<div class="{fill}" style="width:{max(0, min(100, f)):.0f}%"></div></div></div>')


def _g_pill(x):
    return f'<span class="chg-pill {"text-green-bg" if x >= 0 else "text-red-bg"}">{_g_pct(x)}</span>'


def sec3(ctx):
    """Same layout and colour rules as Grok's Section 3 (08/12/26)."""
    ix = ctx.get("indices")
    if not ix:
        return '<div class="mm-box">指數數據今次攞唔到。</div>'
    names = {"SPY": "S&amp;P 500 ETF", "QQQ": "Nasdaq 100 ETF", "DIA": "Dow Jones ETF", "IWM": "Russell 2000 ETF"}
    rows = []
    for s, nm in names.items():
        r = ix.get(s)
        if not r:
            rows.append(f'<tr><td><div class="sym-cell"><span class="sym">{s}</span><span class="sym-name">{nm}</span></div></td>'
                        '<td colspan="7">—</td></tr>')
            continue
        a = r.get("ad") or {}
        up, dn = a.get("up"), a.get("down")
        if up is not None and dn:
            q = up / dn
            adc = "text-green" if q >= 1.0 else ("text-red" if q < 0.8 else "text-amber")
            ad = (f'<span class="{adc}">{q:.3f}</span>'
                  f'<span class="ad-cnt" style="font-size:10px;color:var(--text-muted)"> ({up}↑/{dn}↓)</span>')
        else:
            ad = ""
        rows.append(f'<tr><td><div class="sym-cell"><span class="sym">{s}</span><span class="sym-name">{nm}</span></div></td>'
                    f'<td>{r["close"]:.2f}</td><td>{_g_pill(r["chg"])}</td>'
                    f'<td>{_g_rsi(r["rsi"])}</td>'
                    f'<td class="{_g_cls(r["vs20"])}">{_g_pct(r["vs20"])}</td>'
                    f'<td class="{_g_cls(r["vs50"])}">{_g_pct(r["vs50"])}</td>'
                    f'<td class="{_g_cls(r["vs200"])}">{_g_pct(r["vs200"])}</td><td>{ad}</td></tr>')
    p = ix.get("participation") or {}
    c = p.get("chg") or {}

    def pa(label, x, spread=False):
        if x is None:
            v = '<span class="na-val"></span>'
        else:
            num = (f"{x*100:+.2f} pp" if spread else _g_pct(x)).replace("-", "&minus;")
            v = f'<strong class="{_g_cls(x)}">{num}</strong>'
        return f'<span style="white-space:nowrap;"><span style="color:var(--text-muted);">{label}</span> {v}</span>'

    asof = ctx.get("asof", "")
    part = ('<div style="background:var(--bg-card2);border:1px solid var(--border);border-radius:8px;padding:8px 14px;margin-bottom:10px;font-size:12px;">'
            '<div style="display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 22px;">'
            '<span style="font-size:11px;font-weight:700;color:#ccc;">Participation (1D)</span>'
            + pa("SPY", c.get("SPY")) + pa("RSP (equal weight)", c.get("RSP")) + pa("IWM", c.get("IWM"))
            + pa("RSP &minus; SPY", p.get("rsp_minus_spy"), True) + pa("IWM &minus; SPY", p.get("iwm_minus_spy"), True)
            + '</div><div style="font-size:10px;color:var(--text-muted);margin-top:2px;">'
            f'Yahoo 日線，{R.ddmm(asof)} 收市；RSP = S&amp;P 500 等權重 ETF。1 日變幅用除息調整收市價，同下面 1D Chg% 一樣。'
            '差距單位係百分點（pp）；負數 = 等權重或者小型股 ETF 跑輸 SPY。</div></div>')
    table = ('<div class="table-wrap"><table class="data-table"><thead><tr><th>Symbol</th><th>Price</th>'
             '<th>1D<span class="dsk"> Chg%</span></th><th>RSI<span class="dsk"> 14</span></th><th><span class="dsk">vs </span>20MA</th>'
             '<th><span class="dsk">vs </span>50MA</th><th><span class="dsk">vs </span>200MA</th><th>A/D<span class="dsk"> Ratio</span></th></tr></thead><tbody>'
             + "".join(rows) + '</tbody></table></div>')
    note = ('<p class="src-note" style="margin-top:8px;">價錢用 Yahoo 除息調整收市價；RSI 用 Wilder 14 日；MA 係簡單平均線。'
            'A/D = 當日升 ÷ 跌嘅成份股數（≥ 1.0 綠、0.8–1.0 琥珀、&lt; 0.8 紅，同 Grok 一樣）：S&amp;P 500、Nasdaq-100、Dow 30 用本站價錢計；'
            'Russell 2000 用 Finviz 執行時嘅數。RSI ≥ 70 紅、≤ 30 綠。</p>')
    return part + table + note

def sec4b(ctx):
    sb = ctx.get("stockbee")
    if not sb or not sb.get("rows"):
        return '<div class="mm-box">Stockbee 數據今次攞唔到。</div>'
    short = ["日期", "Up 4%", "Down 4%", "5 日比率", "10 日比率", "季升 25%", "季跌 25%", "月升 25%", "月跌 25%",
             "月升 50%", "月跌 50%", "34 日升 13%", "34 日跌 13%", "股票總數", "T2108", "S&amp;P"]
    cols = sb["columns"]
    heads = [short[i] if i < len(short) else R.esc(c[:14]) for i, c in enumerate(cols)]
    col = sb.get("coloured")
    if col and len(col[0]) >= len(cols) - 1:
        def td(c):
            txt, bg, fg = c
            st = ""
            if bg and bg.lower() not in ("#ffffff", "#fff"):
                st = f' style="background:{bg};color:{fg or "#000"};font-weight:600"'
            return f"<td{st}>{R.esc(txt)}</td>"
        tr = "".join("<tr>" + "".join(td(c) for c in r[:len(cols)]) + "</tr>" for r in col[:15])
    else:
        rows = sb["rows"][:15]
        tr = "".join("<tr>" + "".join(f"<td>{R.esc(v)}</td>" for v in r) + "</tr>" for r in rows)
    first = (sb.get("coloured") or [[["", None, None]]])[0][0][0] if sb.get("coloured") else (sb["rows"][0][0] if sb.get("rows") else "")
    stale = ""
    try:
        fd = pd.Timestamp(pd.to_datetime(first, format="%m/%d/%Y"))
        if fd < pd.Timestamp(ctx.get("asof")):
            stale = (f'<div class="mm-box" style="border-color:var(--amber)">Stockbee 未更新到 {R.ddmm(ctx.get("asof"))}：'
                     f'佢個 sheet 最新一行係 {R.ddmm(fd)}（本站 {R.esc(str(ctx.get("fetched_utc","")))} UTC 讀取）。下一次自動 run 會再讀。</div>')
    except Exception:  # noqa: BLE001
        pass
    return ('<div class="sub-title" style="margin-top:20px">4B — Stockbee Market Monitor</div>' + stale +
            '<div class="mm-wrap"><table class="mm-t" style="font-size:11px"><tr>' + "".join(f"<th>{h}</th>" for h in heads) + "</tr>"
            + tr + '</table></div>'
            f'<p class="mm-note">直接讀 Stockbee 公開 Google Sheet（<a href="{sb["src"]}" style="color:#888">連結</a>），最近 15 行。'
            '顏色照搬 Stockbee sheet 自己嘅標色。Stockbee 用佢自己嘅股票範圍，所以 Up/Down 4% 同 4C 嘅數唔同係正常。欄名係簡寫：季 = 一季、月 = 一個月。</p>')


# ---------------------------------------------------------------- 5 / 6
def sec5(latest):
    ex = ((latest.get("themes") or {}).get("extra_ex")) or {}
    rows = [(t, nm, ex[t]) for t, nm in SECTORS if t in ex]
    if not rows:
        return '<div class="mm-box">Sector ETF 數據今次攞唔到。</div>'
    df = pd.DataFrame([{"etf": t, "name": nm, **v} for t, nm, v in rows])
    df["rank"] = df.ex5.rank(ascending=False, method="min").astype(int)
    if "ex5_then" in df and df.ex5_then.notna().all():
        df["rank_then"] = df.ex5_then.rank(ascending=False, method="min").astype(int)
    else:
        df["rank_then"] = None
    df = df.sort_values("rank")
    tr = "".join(
        f'<tr><td>{r.rank}</td><td style="text-align:left"><b>{r.etf}</b> {R.esc(r.name)}</td>'
        f'<td class="{tcls(r.ex5)}">{R.f(r.ex5,1,True)}</td><td class="{tcls(r.ex21)}">{R.f(r.ex21,1,True)}</td><td class="{tcls(r.ex63)}">{R.f(r.ex63,1,True)}</td>'
        f'<td style="text-align:center">{"✓" if r.above50 else "✗"}</td><td>{(V2._arrow(-r.rank, -r.rank_then) + " " + str(int(r.rank_then)) + " → " + str(r.rank)) if r.rank_then == r.rank_then and r.rank_then is not None else "—"}</td></tr>'
        for r in df.itertuples())
    return ('<p class="mm-note">每隻 sector ETF 嘅回報減 SPY 同期回報（百分點，含股息）。正數 = 跑贏 SPY。'
            '預設按 5 日排。排名變化 = 5 個交易日前嗰陣嘅 5 日排名 → 今日。</p>'
            '<div class="mm-wrap"><table class="mm-t" data-sortable="1"><tr><th>#</th><th style="text-align:left">Sector</th><th>5 日 ⇅</th><th>21 日 ⇅</th><th>63 日 ⇅</th>'
            '<th>50 日線上</th><th>排名變化</th></tr>' + tr + '</table></div>'
            '<p class="mm-note">撳「5 日／21 日／63 日」嘅欄名，可以改用嗰一欄排（再撳一次反轉）。</p>')


THEME_TOP, THEME_BOTTOM = 15, 10


def sec6_themes(latest):
    """Theme ETFs vs SPY (28/12/26, M L: 'quickly see the market and what's strong').

    Same measure as Section 5 (return minus SPY, percentage points) for the ~80 ETFs
    in watchlist.txt. Default order = 5-day; top 15 and bottom 10 shown, rest folded.
    """
    rows = ((latest.get("themes") or {}).get("etf_rows")) or []
    rows = [r for r in rows if r.get("group") != "SECTOR" and r.get("ex5") == r.get("ex5")]
    if not rows:
        return '<div class="mm-box">主題 ETF 數據今次攞唔到。</div>'
    df = pd.DataFrame(rows).sort_values("ex5", ascending=False).reset_index(drop=True)
    n = len(df)
    st_cls = {"領先": "g1", "冒起": "a1", "轉弱": "r1", "落後": "r1"}
    tr = []
    for k, r in enumerate(df.itertuples(), 1):
        fold = THEME_TOP < k <= n - THEME_BOTTOM
        tr.append(
            f'<tr{" class=th-more hidden" if fold else ""}><td>{k}</td><td style="text-align:left;line-height:1.15"><b>{R.esc(r.etf)}</b>'
            f'<br><span style="font-size:9px;color:var(--text-muted)">{R.esc(r.group)}</span></td>'
            f'<td class="{tcls(r.ex5)}">{R.f(r.ex5,1,True)}</td><td class="{tcls(r.ex21)}">{R.f(r.ex21,1,True)}</td>'
            f'<td class="{tcls(r.ex63)}">{R.f(r.ex63,1,True)}</td>'
            f'<td style="text-align:center">{"✓" if r.above50 else "✗"}</td>'
            f'<td class="{st_cls.get(r.status, "")}">{R.esc(r.status if r.status != "其他" else "—")}</td></tr>')
    return ('<p class="mm-note">每隻主題 ETF 嘅回報減 SPY 同期回報（百分點）。正數 = 跑贏 SPY。預設按 5 日排；'
            f'顯示頭 {THEME_TOP} 名同尾 {THEME_BOTTOM} 名。ETF 名單同類別嚟自你 TradingView watchlist（data/monitor/watchlist.txt）。</p>'
            '<div class="mm-wrap"><table class="mm-t" id="theme-t"><thead><tr><th>#</th><th style="text-align:left">ETF</th>'
            '<th class="th-s">5 日 ⇅</th><th class="th-s">21 日 ⇅</th><th class="th-s">63 日 ⇅</th>'
            '<th>50MA</th><th>狀態</th></tr></thead><tbody>' + "".join(tr) + '</tbody></table></div>'
            f'<button id="theme-all" style="margin:6px 0;padding:4px 10px;background:var(--bg-card);color:var(--text);'
            f'border:1px solid #555;border-radius:4px;font-size:12px">顯示全部 {n} 隻</button>'
            '<p class="mm-note">狀態：領先 = 21 日同 63 日都跑贏；冒起 = 5 日同 21 日跑贏；轉弱 = 63 日跑贏但 21 日跑輸；'
            '落後 = 21 日同 63 日都跑輸；— = 其他。撳「5 日／21 日／63 日」換排序。</p>')


THEME_JS = """
<script>
(function(){
  var t=document.getElementById('theme-t'); if(!t) return;
  var btn=document.getElementById('theme-all'), open=false, TOP=%d, BOT=%d;
  function fold(){var rs=t.tBodies[0].rows,n=rs.length;for(var i=0;i<n;i++){rs[i].cells[0].textContent=i+1;
    rs[i].hidden=!open&&i>=TOP&&i<n-BOT;}}
  btn.addEventListener('click',function(){open=!open;btn.textContent=open?'收起':'顯示全部 '+t.tBodies[0].rows.length+' 隻';fold();});
  var hs=t.tHead.rows[0].cells;
  [2,3,4].forEach(function(c){hs[c].style.cursor='pointer';hs[c].addEventListener('click',function(){
    var rows=Array.prototype.slice.call(t.tBodies[0].rows), d=t.getAttribute('data-d'+c)==='d'?1:-1;
    t.setAttribute('data-d'+c,d===-1?'d':'a');
    rows.sort(function(a,b){return d*(parseFloat(a.cells[c].textContent)-parseFloat(b.cells[c].textContent));});
    rows.forEach(function(r){t.tBodies[0].appendChild(r);}); fold();});});
  var M={}; try{M=JSON.parse(document.getElementById('grp-members').textContent);}catch(e){}
  document.querySelectorAll('.grp-t').forEach(function(td){td.style.cursor='pointer';td.addEventListener('click',function(){
    var tr=td.parentNode, nx=tr.nextElementSibling, a=td.querySelector('.grp-a');
    if(nx&&nx.classList.contains('mem-row')){nx.parentNode.removeChild(nx);a.textContent='▸';return;}
    var lst=M[td.getAttribute('data-g')]||[], h='<div style="position:sticky;left:8px;max-width:calc(100vw - 56px)">'
      +'<div class="mm-note" style="margin:2px 0 6px">'+lst.length+' 隻，按 63 日升幅排；綠底 = 動力股（63 日升 ≥ 20%%）</div>';
    lst.forEach(function(x){h+='<span class="mem-c'+(x[2]?' mem-m':'')+'">'+x[0]+' '+(x[1]>0?'+':'')+x[1].toFixed(0)+'%%</span>';});
    var r=document.createElement('tr'); r.className='mem-row';
    r.innerHTML='<td colspan="'+tr.cells.length+'" style="text-align:left;white-space:normal">'+h+'</div></td>';
    tr.parentNode.insertBefore(r,tr.nextSibling); a.textContent='▾';});});
})();
</script>
""" % (THEME_TOP, THEME_BOTTOM)

MEM_CSS = """<style>
.grp-t{color:#90caf9}.grp-a{font-size:10px;color:var(--text-muted)}
.mem-c{display:inline-block;margin:2px 4px 2px 0;padding:1px 5px;border:1px solid #444;border-radius:3px;font-size:11px}
.mem-m{background:rgba(76,175,80,.25);border-color:#4caf50}
#theme-t td,#theme-t th{padding:5px 5px}
@media (max-width:600px){#theme-t{font-size:11.5px}#theme-t td,#theme-t th{padding:5px 3px}}
</style>"""


def group_members():
    """Group -> [(ticker, 63-day %, momentum?)] from universe_latest.csv (same set as the group stats)."""
    from groups import group_of
    p = os.path.join(os.path.dirname(R.LATEST), "universe_latest.csv")
    try:
        u = pd.read_csv(p, keep_default_na=False, na_values=[""])
    except FileNotFoundError:
        return None
    u = u[u["momentum_universe"].astype(str) == "True"].copy()
    u["grp"] = u["industry"].map(lambda x: group_of(x) or "Unclassified")
    out = {}
    for g, d in u.sort_values("ret_63d_pct", ascending=False).groupby("grp", sort=False):
        out[g] = [(t, float(r), str(m) == "True") for t, r, m in zip(d.ticker, d.ret_63d_pct, d.momentum_stock)]
    return out


def leaders_box(latest, members=None):
    g = (latest.get("sectors") or {}).get("rows", [])
    g = [r for r in g if r["base"] >= 20 and r.get("dlift") == r.get("dlift")]
    top = sorted(g, key=lambda r: -r["dlift"])[:7]
    ex = ((latest.get("themes") or {}).get("extra_ex")) or {}
    tr = []
    for r in top:
        etf = GROUP_ETF.get(r["industry"])
        if etf and etf in ex:
            e = ex[etf]
            etf_s = f'<b>{etf}</b> {R.f(e["ex21"],1,True)} / {R.f(e["ex63"],1,True)}'
        elif etf:
            etf_s = f"<b>{etf}</b> —"
        else:
            etf_s = '<span style="color:var(--text-muted)">冇</span>'
        names = "、".join(f"{R.esc(t)} {R.f(v,0,True)}%" for t, v in (r.get("mom_list") or [])[:5]) or "—"
        tr.append(f'<tr>{R.name_td(r["industry"], members)}<td>{R.f(r["dlift"],2,True)}</td>'
                  f'<td>{R.f(r["lift_then"],2)} → {R.f(r["lift"],2)}</td><td style="text-align:left">{names}</td>'
                  f'<td style="text-align:left">{etf_s}</td></tr>' + R.member_row(r["industry"], members, 5))
    return ('<div class="sub-title">動能變強最多嘅組別：頭幾隻股票同代表 ETF</div>'
            '<p class="mm-note">按 21 日 Δlift 排頭 7 個組別。股票 = 組入面 63 日升幅最大嘅 5 隻動力股（括號係 63 日升幅）。'
            'ETF 後面兩個數 = 21 日／63 日跑贏 SPY 幾多百分點；「冇」= 冇一隻乾淨對應嘅 ETF。</p>'
            '<div class="mm-wrap"><table class="mm-t"><tr><th style="text-align:left">組別</th><th>Δlift</th><th>lift 21 日前 → 今日</th>'
            '<th style="text-align:left">頭 5 隻（63 日）</th><th style="text-align:left">代表 ETF（21／63 日 vs SPY）</th></tr>'
            + "".join(tr) + '</table></div>')


def renumber3(html):
    for a, b in [("Section 8–14", "Section 4C–7"), ("Section 8–13", "Section 4C–7"), ("Section 11 ", "Section 7 "),
                 ("（Section 13）", "（Section 7）"), ("Section 1–6", "Section 4C–7")]:
        html = html.replace(a, b)
    return html


def main():
    live = open(R.SRC, encoding="utf-8").read()
    h = pd.read_csv(R.HIST, index_col="date", parse_dates=True)
    latest = json.load(open(R.LATEST, encoding="utf-8"))
    m = h["mom_pct"].dropna()
    pcts = {"p5": m.quantile(.05), "p10": m.quantile(.10), "p50": m.quantile(.50),
            "p90": m.quantile(.90), "p95": m.quantile(.95), "n": len(m), "from": m.index[0]}
    if latest.get("groups"):
        latest["sectors_raw"] = latest["sectors"]
        latest["sectors"] = latest["groups"]
    members = group_members()
    level, direction = R.sector_tables(latest.get("sectors"), members=members)

    ctx = _ctx()
    s4 = ('<div class="sub-title">4A — % 指數成份股高過 20／50／200 日線</div>' + sec4a()
          + '<div class="sub-title">4A — 最近 20 日 breadth 同參與度</div>' + trend20(h, latest)
          + (sec4b(ctx) if ctx.get('stockbee') else sec4b_grok(live))
          + '<div class="sub-title" style="margin-top:20px">4C — 全市場 breadth 同動力股</div>'
          + R.breadth_section(h, pcts, latest)
          + '<div class="sub-title">4% 動量脈搏</div>' + R.pulse_svg(h)
          + momentum_charts(h))
    s6 = ('<p class="mm-note">撳任何一個組別名（藍色，Section 7 入面所有表都得）可以展開，睇組入面每隻股票；再撳收返。</p>'
          + level + '<div class="sub-title" style="margin-top:18px">方向：21 日內變強同變弱</div>' + direction
          + leaders_box(latest, members) + R.group_map_box(latest.get("sectors"), members))

    body = (R.CSS + V3_CSS + MEM_CSS
            + (V2.sec(1, "Macro indicators", sec1(ctx), "v3-s1") if ctx.get("macro") else V2.grok_section(live, "s1-macro", 1, "Macro indicators"))
            + (V2.sec(2, "Market sentiment", sec2(ctx), "v3-s2") if ctx.get("fear_greed") or ctx.get("cboe") else V2.grok_section(live, "s2-sentiment", 2, "Market sentiment"))
            + (V2.sec(3, "Major indices", sec3(ctx), "v3-s3") if ctx.get("indices") else V2.grok_section(live, "s3-indices", 3, "Major indices"))
            + V2.sec(4, "Market breadth", s4, "v3-s4")
            + V2.sec(5, "Core sector ETF 對比 SPY", sec5(latest), "v3-s5")
            + V2.sec(6, "主題 ETF 對比 SPY", sec6_themes(latest), "v3-s6t")
            + V2.sec(7, "Momentum stock breadth（組別）", s6, "v3-s6")
            + R.notes_box(latest, h)
            + R.members_json(members) + HOVER_JS + MULTI_JS + THEME_JS)
    body = renumber3(body)
    head_end = live.find('<div class="page-wrap">')
    head = live[:head_end] if head_end >= 0 else live
    asof = str(h.index[-1].date())
    from datetime import datetime, timezone, timedelta
    now_hk = datetime.now(timezone.utc) + timedelta(hours=8)
    cov = latest.get("coverage") or {}
    cov_s = ""
    if cov.get("liquid_total"):
        pct = 100 * cov["liquid_priced"] / cov["liquid_total"]
        cov_s = f' &middot; 流動股有價 {cov["liquid_priced"]:,}/{cov["liquid_total"]:,}（{pct:.1f}%）'
    header = (f'<!-- HEADER -->\n<div class="report-header">\n  <div>\n    <h1>Market Monitor</h1>\n'
              f'    <div class="subtitle">Claude pipeline &middot; US session {asof}{cov_s}</div>\n  </div>\n'
              f'  <div class="ts-badges">\n    <div class="ts-badge">Built HKT <span>{now_hk:%Y-%m-%d %H:%M}</span></div>\n'
              f'    <div class="ts-badge">Session <span>{asof}</span></div>\n  </div>\n</div>\n\n')
    hl = latest.get("health") or {}
    if hl and not hl.get("ok", True):
        items = "".join(f"<li>{html.escape(str(p))}</li>" for p in hl.get("problems", []))
        header += ('<div style="margin:8px 0;padding:10px 14px;border:1px solid #f44336;border-radius:6px;'
                   'background:rgba(244,67,54,.15);color:#ffcdd2;font-size:13px">'
                   '<b>⚠ 今日數據檢查唔合格，以下數字可能有錯：</b><ul style="margin:6px 0 0 18px">'
                   f'{items}</ul></div>\n\n')
    k = head.find("<!-- HEADER -->")
    head = (head[:k] + header) if k >= 0 else head
    page = head + '<div class="page-wrap">\n' + body + "\n</div>\n</body>\n</html>\n"
    page = re.sub(r"<title>.*?</title>", f"<title>Market Monitor — {asof}</title>", page, count=1, flags=re.S)
    os.makedirs(ARCH, exist_ok=True)
    # Pages may publish from the repo root or from /docs: write both
    for path in (OUT3, os.path.join(R.ROOT, "index.html"), os.path.join(ARCH, f"{asof}.html")):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(page)
    print(f"Wrote {OUT3} + archive/{asof}.html ({len(page)/1024:.0f} KB)")


if __name__ == "__main__":
    sys.exit(main())
