"""Self-contained HTML rendering of eval reports and comparisons.

Both renderers format the plain data built by :mod:`evals.harness.reporting`
(``build_report_data`` / ``build_compare_data``), so the numbers are the same
as in the Markdown report. The output is a single file: inline CSS, inline SVG
and a little vanilla JS; no external assets. Every agent- or trace-derived
string is escaped with :func:`html.escape`.
"""

from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any

from evals.harness import extensions
from evals.harness import metrics as metrics_mod
from evals.harness.reporting import (
    NA,
    NOT_RECORDED,
    build_compare_data,
    build_report_data,
    _num,  # noqa: F401  (re-exported)
    build_run_detail,
    fmt_mean,
    report_title,
    view_summary,
)

CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1c2127;--muted:#5d6670;--line:#d7dce1;--card:#f5f7f9;
--accent:#3b5b8c;--track:#e4e8ec;--ok:#1a7f4b;--ok-bg:#dff3e7;--bad:#b4382f;--bad-bg:#f8e0dd;--na:#6b737b;
--warn-bg:#fff4d6;--warn-line:#d19a00;--add-bg:#e3f5e9;--del-bg:#fbe5e2;--hl:#fbf6e6}
@media (prefers-color-scheme:dark){:root{--bg:#14181c;--fg:#e6e9ec;--muted:#9aa4ae;--line:#2d343b;--card:#1d2328;
--accent:#8fb0e0;--track:#2a3138;--ok:#4cc38a;--ok-bg:#16382a;--bad:#ef7b72;--bad-bg:#3d1f1c;--na:#8a939c;
--warn-bg:#3a3014;--warn-line:#b38600;--add-bg:#14301f;--del-bg:#3a1c19;--hl:#262418}}
*{box-sizing:border-box}
body{margin:0;padding:32px 24px 64px;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1280px;margin:0 auto}
h1{font-size:28px;margin:0 0 6px;line-height:1.2}h2{font-size:19px;margin:40px 0 10px}h3{font-size:16px;margin:20px 0 6px}h4{font-size:13px;margin:14px 0 4px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.question{font-size:22px;line-height:1.35;margin:4px 0 24px;max-width:50em}
.answer{border:1px solid var(--line);border-left:5px solid var(--accent);background:var(--card);border-radius:8px;padding:6px 20px 10px}
.answer h2{margin:12px 0 6px}.answer ul{margin:0;padding-left:20px}.answer li{margin:10px 0}
.conf{display:inline-block;margin-left:6px;padding:0 10px;border-radius:10px;border:1px solid var(--accent);color:var(--accent);font-size:13px;font-weight:600;white-space:nowrap}
.conf.few{border-color:var(--na);color:var(--na)}
table{border-collapse:collapse;margin:8px 0}th,td{border:1px solid var(--line);padding:6px 12px;text-align:left;vertical-align:top}
th{background:var(--card);font-weight:600}
.score td,.score th{vertical-align:middle}.score td.lown{color:var(--na)}
.pct{color:var(--muted);font-size:13px;margin-left:4px}.arrow{font-size:12px;margin-left:6px;font-weight:700}.arrow.better{color:var(--ok)}.arrow.worse{color:var(--bad)}.arrow.neutral{color:var(--na);font-weight:400}
.help{cursor:help;color:var(--muted);font-weight:400;font-size:12px;margin-left:4px}
details{border:1px solid var(--line);border-radius:6px;margin:8px 0;padding:4px 12px}summary{cursor:pointer;font-weight:600;padding:2px 0}
details.how{margin-top:16px}details.how p{margin:6px 0}
.filters{margin:6px 0 10px;display:flex;gap:20px;flex-wrap:wrap}.filters label{cursor:pointer}
.matrix-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:8px}
table.matrix{margin:0;width:100%;border-collapse:separate;border-spacing:0}
table.matrix th,table.matrix td{border-width:0 0 1px 0;border-right:1px solid var(--line)}
table.matrix thead th{background:var(--card);font-size:14px}
table.matrix th.spanhdr{text-align:center;font-size:13px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}
table.matrix .cfgdesc{font-weight:400;color:var(--fg);font-size:14px;margin-top:3px;max-width:26em}
.axis{font-weight:400;color:var(--muted);font-size:13px;margin-top:2px}
.sqmean{font-size:14px;margin-top:6px;color:var(--fg)}.legend{margin:4px 0 8px;font-size:14px;color:var(--muted)}.swatch{display:inline-block;width:14px;height:14px;border:1px solid var(--line);background:var(--hl);vertical-align:-2px;margin-right:4px}
.note{font-size:14px;color:var(--muted);margin:6px 0}.controls{margin:10px 0 0;font-size:15px}
table.matrix th.fxname{min-width:260px;max-width:340px;background:var(--bg);font-weight:400}
table.matrix td.cellc{min-width:190px}
tr.fx{cursor:pointer}tr.fx:hover th,tr.fx:hover td{background:var(--card)}tr.fx.differs th,tr.fx.differs td{background:var(--hl)}
tr.fx.open th,tr.fx.open td{border-bottom-color:transparent}
.fxdesc{color:var(--muted);font-size:13px;margin:2px 0}.suitetitle{font-size:26px;margin:48px 0 6px}h3.sec{font-size:19px;margin:40px 0 10px;color:var(--fg);text-transform:none;letter-spacing:0}.overview ul{padding-left:20px}.overview li{margin:8px 0}.shows{margin:6px 0 0;padding:0 0 0 10px;border-left:3px solid var(--line);color:var(--muted);font-size:13px;font-style:italic}
.shows small{font-style:normal}
.tag{display:inline-block;margin-left:6px;padding:0 8px;border-radius:9px;border:1px solid var(--line);color:var(--muted);font-size:12px;font-weight:600;vertical-align:1px}
.sqs{display:flex;gap:5px;margin-bottom:6px}
.sq{width:26px;height:26px;border-radius:5px;display:inline-flex;align-items:center;justify-content:center;font-weight:700;font-size:15px;cursor:pointer;border:1px solid transparent}
.sq.ok{background:var(--ok-bg);color:var(--ok);border-color:var(--ok)}.sq.bad{background:var(--bad-bg);color:var(--bad);border-color:var(--bad)}
.sq.na{background:var(--card);color:var(--na);border-color:var(--line)}
.badges{display:flex;flex-wrap:wrap;gap:6px;font-size:12.5px}.badge{padding:0 8px;border-radius:9px;border:1px solid var(--line);color:var(--muted)}
.cost{font-size:12.5px;color:var(--muted);margin-top:4px}
.panel{position:sticky;left:0;width:min(1230px,calc(100vw - 50px));padding:14px 8px 18px;background:var(--bg)}
.cols{display:grid;grid-template-columns:repeat(var(--n,3),minmax(320px,1fr));gap:14px;align-items:start;overflow-x:auto;padding-bottom:6px}.col{min-width:0;border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--bg);overflow-wrap:anywhere}
.col h3{margin:0 0 6px}.repsel{display:flex;gap:6px;margin-bottom:8px}.repbtn{font:inherit;font-size:13px;padding:1px 10px;border:1px solid var(--line);border-radius:12px;background:var(--bg);color:var(--fg);cursor:pointer}
.repbtn.active{background:var(--accent);color:var(--bg);border-color:var(--accent)}.repbtn .mk{margin-left:4px;font-weight:700}
.repbtn .mk.ok{color:var(--ok)}.repbtn .mk.bad{color:var(--bad)}.repbtn .mk.na{color:var(--na)}.repbtn.active .mk{background:var(--bg);border-radius:8px;padding:0 4px}
.runsum{margin:0 0 6px;font-weight:600}.runsum .mk{font-weight:700}.runsum .mk.ok{color:var(--ok)}.runsum .mk.bad{color:var(--bad)}.runsum .mk.na{color:var(--na)}
.support{font-size:13.5px;color:var(--muted);margin-top:2px}
.rep h4:first-child{margin-top:2px}.rep p{margin:4px 0}.rep ul,.rep ol{margin:4px 0;padding-left:20px}
pre{margin:4px 0;padding:8px;background:var(--card);border:1px solid var(--line);border-radius:6px;overflow:auto;max-height:340px;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;white-space:pre-wrap;word-break:break-word}
pre.diff{white-space:pre-wrap}pre.diff span{display:block}pre.diff .add{background:var(--add-bg)}pre.diff .del{background:var(--del-bg)}pre.diff .hunk{color:var(--accent)}
code{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace}
.pass{color:var(--ok);font-weight:700}.fail{color:var(--bad);font-weight:700}.muted,.na{color:var(--na)}
.hit-yes{color:var(--ok);font-weight:600}.hit-no{color:var(--muted)}
.links a,a{color:var(--accent)}.links a{margin-right:12px}
.warn{background:var(--warn-bg);border-left:4px solid var(--warn-line);padding:8px 12px;margin:8px 0;font-weight:600}
.cell{display:flex;align-items:center;gap:6px;white-space:nowrap}
.n{color:var(--muted);font-size:12px}svg.bar{width:100px;height:12px}svg.bar .track{fill:var(--track)}svg.bar .fill{fill:var(--accent)}
li.soft,.arrow.soft{opacity:.7}svg.bar .whisker{stroke:var(--fg);stroke-width:1.5}.better{color:var(--ok)}.worse{color:var(--bad)}.neutral{color:var(--na)}
.delta{font-size:12px;font-weight:600}.heat td{text-align:center;background:rgb(59 91 140 / var(--a,0))}.heat td.nan{background:none;color:var(--na)}
tr.differs th,tr.differs td{background:var(--hl)}
table.sortable th.sortable{cursor:pointer}.meta{color:var(--muted)}
"""

JS = """
(function(){
function val(td){var t=td.getAttribute('data-v');if(t===null)t=td.textContent;var f=parseFloat(t);return isNaN(f)?t:f;}
document.querySelectorAll('table.sortable').forEach(function(tbl){
 tbl.querySelectorAll('th.sortable').forEach(function(th,i){
  th.addEventListener('click',function(){
   var rows=Array.prototype.slice.call(tbl.tBodies[0].rows),dir=th.getAttribute('data-dir')==='asc'?-1:1;
   th.setAttribute('data-dir',dir===1?'asc':'desc');
   rows.sort(function(a,b){var x=val(a.cells[i]),y=val(b.cells[i]);return (x>y?1:x<y?-1:0)*dir;});
   rows.forEach(function(r){tbl.tBodies[0].appendChild(r);});
  });
 });
});
function panelFor(row){return document.getElementById(row.getAttribute('data-panel'));}
function toggle(row,force){var p=panelFor(row);if(!p)return;var open=force===undefined?p.hidden:force;p.hidden=!open;row.classList.toggle('open',open);}
function selectRep(col,rep){
 col.querySelectorAll('.repbtn').forEach(function(b){b.classList.toggle('active',b.getAttribute('data-rep')===rep);});
 col.querySelectorAll('.rep').forEach(function(r){r.hidden=r.getAttribute('data-rep')!==rep;});
}
document.addEventListener('click',function(ev){
 var t=ev.target;if(!t.closest)return;
 var wc=t.closest('button.wc');
 if(wc){var d=document.getElementById(wc.getAttribute('data-target'));if(d){d.hidden=!d.hidden;
  var row=d.closest('tr');row.hidden=!row.querySelector('.diffbox:not([hidden])');}return;}
 var rb=t.closest('button.repbtn');
 if(rb){selectRep(rb.closest('.col'),rb.getAttribute('data-rep'));return;}
 if(t.closest('a,summary,details,pre,button'))return;
 var sq=t.closest('.sq');var row=t.closest('tr.fx');
 if(!row)return;
 toggle(row,sq?true:undefined);
 if(sq){var p=panelFor(row),c=sq.getAttribute('data-config');
  var col=p&&p.querySelector('.col[data-config="'+c+'"]');if(col)selectRep(col,sq.getAttribute('data-rep'));}
});
function applyFilters(sec){
 var diff=sec.querySelector('.f-differ'),fail=sec.querySelector('.f-fail');
 sec.querySelectorAll('tr.fx').forEach(function(r){
  var hide=(diff&&diff.checked&&r.getAttribute('data-differs')!=='1')||(fail&&fail.checked&&r.getAttribute('data-fail')!=='1');
  r.hidden=hide;var p=panelFor(r);if(p&&hide)p.hidden=true;if(hide)r.classList.remove('open');
 });
}
document.querySelectorAll('section.suite').forEach(function(sec){
 ['.f-differ','.f-fail'].forEach(function(sel){var e=sec.querySelector(sel);if(e)e.addEventListener('change',function(){applyFilters(sec);});});
});
})();
"""

def _e(x: Any) -> str:
    return html.escape(str(x), quote=True)


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _usable(agg: dict[str, Any] | None) -> bool:
    if not agg or not agg.get("n"):
        return False
    return agg.get("kind") == "bool" or agg.get("mean") is not None


def _bar_svg(rate: float, lo: float, hi: float) -> str:
    return (
        f'<svg class="bar" viewBox="0 0 100 12" role="img" aria-label="{rate * 100:.1f}% '
        f'(95% interval {lo * 100:.0f} to {hi * 100:.0f})">'
        f'<rect class="track" x="0" y="2" width="100" height="8" rx="2"/>'
        f'<rect class="fill" x="0" y="2" width="{rate * 100:.2f}" height="8" rx="2"/>'
        f'<line class="whisker" x1="{lo * 100:.2f}" y1="6" x2="{hi * 100:.2f}" y2="6"/>'
        f'<line class="whisker" x1="{lo * 100:.2f}" y1="3" x2="{lo * 100:.2f}" y2="9"/>'
        f'<line class="whisker" x1="{hi * 100:.2f}" y1="3" x2="{hi * 100:.2f}" y2="9"/></svg>'
    )


def _agg_cell(agg: dict[str, Any] | None, delta: str | None = None, tone: str = "neutral",
              metric: str | None = None) -> str:
    """A table cell for one aggregate: value (+bar+whisker for rates), n and optional delta."""
    if not _usable(agg):
        return f'<td class="na" data-v="">{NA}</td>'
    assert agg is not None
    d = ""
    if delta == NA:
        d = f'<span class="delta na">{NA}</span>'
    elif delta is not None:
        d = f'<span class="delta {_e(tone)}">{_e(delta)}</span>'
    if agg.get("kind") == "bool":
        lo, hi = agg["interval"]
        return (
            f'<td data-v="{agg["rate"]:.6f}"><div class="cell"><span class="pct">{_pct(agg["rate"])}</span>'
            f'{_bar_svg(agg["rate"], lo, hi)}<span class="n">[{lo * 100:.0f}–{hi * 100:.0f}] n={agg["n"]}</span>{d}</div></td>'
        )
    return (
        f'<td data-v="{agg["mean"]:.6f}"><div class="cell"><span>{fmt_mean(metric, agg["mean"])}</span>'
        f'<span class="n">n={agg["n"]}</span>{d}</div></td>'
    )


def _page(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_e(title)}</title><style>{CSS}</style></head>\n<body>\n{body}\n<script>{JS}</script>\n</body></html>\n"
    )


def _headline_html(sd: dict[str, Any], idx: int) -> str:
    if not sd["rows"]:
        return "<p><em>No runs.</em></p>"
    head = "".join(f'<th class="sortable">{_e(m)}</th>' for m in sd["metrics"])
    rows = []
    for row in sd["rows"]:
        cells = "".join(
            _agg_cell(c["agg"], c["delta"], c["tone"], m) for m, c in ((m, row["cells"][m]) for m in sd["metrics"])
        )
        label = _e(row["config"]) + (' <span class="badge">baseline</span>' if row["is_baseline"] else "")
        rows.append(f'<tr><th data-v="{_e(row["config"])}">{label}</th>{cells}</tr>')
    return (
        f'<table class="sortable" id="headline-{idx}"><thead><tr><th class="sortable">Configuration</th>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _heat_cell(agg: dict[str, Any] | None, metric: str | None = None) -> str:
    if not _usable(agg):
        return f'<td class="nan">{NA}</td>'
    assert agg is not None
    if agg.get("kind") == "bool":
        a = 0.08 + 0.52 * agg["rate"]
        return f'<td style="--a:{a:.2f}">{_pct(agg["rate"])} <span class="n">n={agg["n"]}</span></td>'
    return f'<td class="nan" style="color:var(--fg)">{fmt_mean(metric, agg["mean"])} <span class="n">n={agg["n"]}</span></td>'


def _heatmaps_html(sd: dict[str, Any]) -> str:
    if not sd["breakdown"]:
        return "<p><em>No runs.</em></p>"
    by_metric: dict[str, list[dict[str, Any]]] = {}
    for b in sd["breakdown"]:
        by_metric.setdefault(b["metric"], []).append(b)
    out = []
    for metric in sorted(by_metric):
        head = "".join(f"<th>{_e(c)}</th>" for c in sd["configs"])
        rows = "".join(
            f"<tr><th>{_e(b['fixture'])}</th>{''.join(_heat_cell(b['cells'][c], b['metric']) for c in sd['configs'])}</tr>"
            for b in by_metric[metric]
        )
        out.append(
            f'<h4>{_e(metric)}</h4><table class="heat"><thead><tr><th>Fixture</th>{head}</tr></thead>'
            f"<tbody>{rows}</tbody></table>"
        )
    return "".join(out)


def _rel_link(results_dir: Path, target: Path) -> str:
    try:
        return Path(os.path.relpath(target, results_dir)).as_posix()
    except ValueError:
        return target.as_posix()


def _sq(ok: bool | None, status: str, rep: int, config: str, label: str) -> str:
    if status == "harness_error":
        cls, ch, what = "na", "!", "harness error (not counted)"
    elif ok is True:
        cls, ch, what = "ok", "✓", label
    elif ok is False:
        cls, ch, what = "bad", "✗", f"not: {label}"
    else:
        cls, ch, what = "na", "·", "not measured"
    return (f'<span class="sq {cls}" data-config="{_e(config)}" data-rep="{rep}" role="img" '
            f'aria-label="Run {rep}: {_e(what)}" title="Run {rep}: {_e(what)} (click to open this run)">{ch}</span>')


def _ratio(x: tuple[int, int] | None) -> str:
    return f"{x[0]}/{x[1]}" if x else ""


def _diff_pre(lines: list[str]) -> str:
    out = []
    for ln in lines:
        if ln.startswith("+++") or ln.startswith("---") or ln.startswith("@@"):
            cls = "hunk"
        elif ln.startswith("+"):
            cls = "add"
        elif ln.startswith("-"):
            cls = "del"
        else:
            cls = ""
        out.append(f'<span class="{cls}">{_e(ln) or " "}</span>' if cls else f"<span>{_e(ln) or ' '}</span>")
    return f'<pre class="diff">{"".join(out)}</pre>'


def _links(results_dir: Path, run_dir: Path | None) -> str:
    if run_dir is None:
        return f"<p class=\"muted\">Artifacts: {NA}</p>"
    links = [f'<a href="{_e(_rel_link(results_dir, run_dir))}/">run folder</a>']
    for p in sorted(run_dir.iterdir()):
        links.append(f'<a href="{_e(_rel_link(results_dir, p) + ("/" if p.is_dir() else ""))}">{_e(p.name)}</a>')
    return f'<p class="links"><b>Artifacts</b> {"".join(links)}</p>'


# ---- core run-detail sections: name -> (heading or None, render(detail, results_dir) -> html)


def _sec_agent_report(d: dict[str, Any], results_dir: Path) -> str:
    out = []
    if d["handoffs"]:
        for h in d["handoffs"]:
            verdict = f' <span class="badge">verdict: {_e(h["verdict"])}</span>' if h["verdict"] else ""
            block = f'<p class="fail">Blocked: {_e(h["block_reason"])}</p>' if h["block_reason"] else ""
            out.append(f'<p>{_e(h["completed"]) or "<em>(no summary)</em>"}{verdict}</p>{block}')
    else:
        out.append("<p class=\"muted\"><em>no handoff recorded</em></p>")
    return "".join(out)


def _sec_result_line(d: dict[str, Any], results_dir: Path) -> str:
    sm = d["summary"]
    cls = {"✓": "ok", "✗": "bad"}.get(sm["mark"], "na")
    head, _, tail = d["summary_line"].partition(f" {sm['mark']} ")
    return f'<p class="runsum">{_e(head)} <span class="mk {cls}">{_e(sm["mark"])}</span> {_e(tail)}</p>'


def _sec_actions(d: dict[str, Any], results_dir: Path) -> str:
    if d["codex"] or not d["has_events"]:
        return f"<p class=\"muted\">{NA if d['codex'] else '<em>no trace events available</em>'}</p>"
    extra = d["tool_call_total"] - len(d["tool_calls"])
    more = f'<p class="muted">… and {extra} more tool calls</p>' if extra > 0 else ""
    return "<ol>" + "".join(f"<li><code>{_e(t)}</code> {_e(tg)}</li>" for t, tg in d["tool_calls"]) + "</ol>" + more


def _sec_checks(d: dict[str, Any], results_dir: Path) -> str:
    if not d["checks"]:
        return "<p class=\"muted\"><em>none</em></p>"
    items = []
    for c in d["checks"]:
        if c["na"]:
            mark, val = '<span class="na">·</span>', f' <span class="muted">{_e(c["na"])}</span>'
        elif c["ok"] is True:
            mark, val = '<span class="pass">✓</span>', ""
        elif c["ok"] is False:
            mark, val = '<span class="fail">✗</span>', ""
        else:
            v = c["value"]
            mark, val = '<span class="na">·</span>', f' <span class="muted">{_e(NA if v is None else v)}</span>'
        items.append(f'<li>{mark} {_e(c["label"])}{val}</li>')
    return "<ul>" + "".join(items) + "</ul>"


def _sec_changes(d: dict[str, Any], results_dir: Path) -> str:
    if not d["diff_lines"]:
        return "<p class=\"muted\"><em>no changes recorded</em></p>"
    out = [_diff_pre(d["diff_lines"])]
    if d["diff_total"] > len(d["diff_lines"]):
        href = _rel_link(results_dir, d["diff_path"])
        out.append(f'<p class="muted">Showing {len(d["diff_lines"])} of {d["diff_total"]} lines - '
                   f'<a href="{_e(href)}">full final.diff</a></p>')
    return "".join(out)


def _sec_prompt(d: dict[str, Any], results_dir: Path) -> str:
    if not d["prompts"]:
        return "<p class=\"muted\"><em>prompt not captured</em></p>"
    out = []
    for p in d["prompts"]:
        out.append(f'<details><summary>Prompt sent to {_e(p["bead_id"])}</summary>'
                   f'<pre>{_e(p["prompt"]) if p["prompt"] is not None else "(not captured)"}</pre></details>')
        out.append(f'<details><summary>CLAUDE.md for {_e(p["bead_id"])}</summary>'
                   f'<pre>{_e(p["claude_md"]) if p["claude_md"] is not None else "(not captured)"}</pre></details>')
    return "".join(out)


def _sec_artifacts(d: dict[str, Any], results_dir: Path) -> str:
    return _links(results_dir, d["run_dir"])


CORE_SECTIONS: dict[str, tuple[str | None, Any]] = {
    "agent_report": ("What the agent reported", _sec_agent_report),
    "result_line": (None, _sec_result_line),
    "actions": ("What it did", _sec_actions),
    "checks": ("Checks", _sec_checks),
    "changes": ("Changes", _sec_changes),
    "prompt": ("Prompt", _sec_prompt),
    "artifacts": (None, _sec_artifacts),
}


def _rep_html(d: dict[str, Any], results_dir: Path, hidden: bool) -> str:
    out = [f'<div class="rep" data-rep="{d["rep"]}"{" hidden" if hidden else ""}>']
    if d["status"] == "harness_error":
        out.append(f'<p class="warn">Harness error: {_e(" ".join(str(d["error"] or NA).split())[:300])}</p>')
    for name in d["sections"]:
        core = CORE_SECTIONS.get(name)
        if core is not None:
            heading, render = core
            body = render(d, results_dir)
        else:
            section = extensions.get_section(name)
            if section is None:
                continue
            heading, body = section.title, section.render(d)
        out.append((f"<h4>{_e(heading)}</h4>" if heading else "") + body)
    out.append("</div>")
    return "".join(out)


def _panel_html(view: dict[str, Any], row: dict[str, Any], rows_detail: dict[str, list[dict[str, Any]]],
                results_dir: Path, panel_id: str, colspan: int) -> str:
    cols = []
    for cfg in view["configs"]:
        reps = rows_detail.get(cfg["name"], [])
        sel = "".join(
            f'<button type="button" class="repbtn{" active" if i == 0 else ""}" data-rep="{d["rep"]}">Run {d["rep"]} '
            f'<span class="mk {({"✓": "ok", "✗": "bad"}).get(d["summary"]["mark"], "na")}">{_e(d["summary"]["mark"])}</span></button>'
            for i, d in enumerate(reps))
        body = "".join(_rep_html(d, results_dir, i != 0) for i, d in enumerate(reps)) or '<p class="muted">no runs</p>'
        base = ' <span class="badge">baseline</span>' if cfg["is_baseline"] else ""
        cols.append(f'<div class="col" data-config="{_e(cfg["name"])}"><h3>{_e(cfg["name"])}{base}</h3>'
                    f'<div class="repsel">{sel}</div>{body}</div>')
    return (f'<tr class="panel-row" id="{panel_id}" hidden><td colspan="{colspan}"><div class="panel">'
            f'<div class="cols" style="--n:{len(view["configs"])}">{"".join(cols)}</div></div></td></tr>')


def _answer_html(view: dict[str, Any], sub: str = "h2", subcls: str = "") -> str:
    items = []
    for a in view["answer"]:
        conf = ""
        if a["confidence"]:
            few = " few" if a["confidence"].startswith("Too few") else ""
            conf = f' <span class="conf{few}">{_e(a["confidence"])}</span>'
        support = f'<div class="support">{_e(a["support"])}</div>' if a.get("support") else ""
        items.append(f"<li>{_e(a['text'])}{conf}{support}</li>")
    body = "<ul>" + "".join(items) + "</ul>" if items else "<p><em>No runs.</em></p>"
    controls = view.get("controls")
    if controls and controls["text"]:
        body += f'<p class="controls">{_e(controls["text"])}</p>'
    intro = ('<p class="note">Each line compares one prompt variant with the baseline.</p>'
             if len(view["configs"]) > 1 else "")
    return f'<section class="answer"><{sub}{subcls}>The answer</{sub}>{intro}{body}</section>'


def how_to_read(view: dict[str, Any]) -> list[str]:
    """Paragraphs of the "How to read this report" box: generic concepts, then what the suite declares."""
    paras = [
        "Each row of the main table is one task (a fixture). Each column is one prompt variant: a version of the agent guardrails, compared against the baseline.",
        "A run is one attempt by an agent at one task with one variant. Each task is run several times per variant, so a cell shows one square per run (Run 1, Run 2, ...).",
        "A green check square means the run got the task's main result (the row says which). A red cross means it did not, and a grey dot means it could not be measured.",
    ]
    if view["badges"]:
        labels = "; ".join(b["label"] for b in view["badges"])
        paras.append(f"The small badges under the squares count, per variant, how many runs had each of: {labels}.")
    control = view["control"]
    if control is not None:
        cols = [metrics_mod.label(m) for m in control.excluded_metrics]
        what = f" ({control.description})" if control.description else ""
        paras.append(f"A task tagged {control.label}{what} is left out of the rates for {', '.join(cols)}; "
                     f"{control.label} tasks are summarised separately.")
    paras += [
        "Rows shaded yellow are ones where the variants disagree by at least a third of the runs (for example 3 of 3 against 2 of 3). Use the filters to show only those rows or only the rows with failures.",
        "Click a row, or one of its squares, to open a side-by-side comparison of every variant for that task; a square opens that run. Each column has a Run selector, with Run 1 shown first.",
        "In the scoreboard an arrow appears only when a variant differs from baseline by at least 10 percentage points (rates) or 10% (cost and counts); otherwise it shows ≈. Green is better, red is worse.",
        "'What changed' under a variant name shows how its guardrails differ from the checked-in ones.",
    ]
    return paras + list(view["explainer"])


def _scoreboard_html(view: dict[str, Any]) -> str:
    head = "".join(
        f'<th>{_e(metrics_mod.label(m))}<span class="help" tabindex="0" title="{_e(metrics_mod.explanation(m) or metrics_mod.label(m))}">(?)</span></th>'
        for m in view["headline"])
    rows = []
    for row in view["scoreboard"]:
        cells = []
        for m in view["headline"]:
            c = row["cells"][m]
            pct = f'<span class="pct">{_e(c["pct"])}</span>' if c["pct"] else ""
            arrow = f'<span class="arrow {_e(c["tone"])}" aria-label="vs baseline">{c["arrow"]}</span>' if c["arrow"] else ""
            cells.append(f'<td class="{"lown" if row["low_n"] or c["text"] == NA else ""}">{_e(c["text"])}{pct}{arrow}</td>')
        base = ' <span class="badge">baseline</span>' if row["is_baseline"] else ""
        rows.append(f'<tr><th scope="row">{_e(row["config"])}{base}'
                    f'<div class="n">{row["runs"]} runs</div></th>{"".join(cells)}</tr>')
    return (f'<table class="score"><thead><tr><th>Prompt variant</th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>'
            f'<p class="note">{_e(view["scoreboard_note"])}</p>')


def _matrix_html(view: dict[str, Any], results_dir: Path, sid: str) -> str:
    cfgs = view["configs"]
    colspan = len(cfgs) + 1
    head, wc_cells = [], []
    for i, c in enumerate(cfgs):
        base = ' <span class="badge">baseline</span>' if c["is_baseline"] else ""
        desc = f'<div class="cfgdesc">{_e(c["description"])}</div>' if c["description"] else ""
        model = f'<div class="cfgdesc">Model: {_e(c["models"])}</div>' if c["models"] else ""
        btn = ""
        box = ""
        if not c["is_baseline"]:
            did = f"{sid}-wc-{i}"
            btn = (f'<div><button type="button" class="repbtn wc" data-target="{did}">What changed</button></div>')
            if c["guardrail_diff"].strip():
                content = _diff_pre(c["guardrail_diff"].splitlines())
            else:
                content = '<p class="muted">No guardrail changes.</p>'
            box = f'<div class="diffbox" id="{did}" hidden>{content}</div>'
        head.append(f'<th scope="col">{_e(c["name"])}{base}{desc}{model}{btn}</th>')
        wc_cells.append(f"<td>{box}</td>")
    changes_row = f'<tr class="whatchanged" hidden><td></td>{"".join(wc_cells)}</tr>'
    body = []
    for fi, row in enumerate(view["matrix"]):
        shows = ""
        if row["shows"]:
            src = f'<br><small>{_e(row["shows"]["source"])}</small>' if row["shows"]["source"] else ""
            shows = f'<div class="shows">“{_e(row["shows"]["text"])}”{src}</div>'
        control = f'<span class="tag">{_e(row["control_label"])}</span>' if row["control"] else ""
        desc = f'<div class="fxdesc">{_e(row["description"])}</div>' if row["description"] else ""
        cells = []
        for c in cfgs:
            cell = row["cells"][c["name"]]
            sqs = "".join(_sq(r["ok"], r["status"], r["rep"], c["name"], row["primary_label"]) for r in cell["reps"])
            badges = [f'<span class="badge">{_e(b["label"])} {_ratio(b["ratio"])}</span>' for b in cell["badges"]]
            cost = f'<div class="cost">avg ${cell["cost"]:.2f}</div>' if cell["cost"] is not None else ""
            cells.append(f'<td class="cellc"><div class="sqs">{sqs or NA}</div>'
                         f'<div class="badges">{"".join(badges)}</div>{cost}</td>')
        pid = f"{sid}-panel-{fi}"
        cls = "fx differs" if row["differs"] else "fx"
        body.append(
            f'<tr class="{cls}" data-panel="{pid}" data-differs="{int(row["differs"])}" '
            f'data-fail="{int(row["has_failure"])}"><th scope="row" class="fxname"><b>{_e(row["title"])}</b>{control}'
            f'{desc}{shows}<div class="sqmean">{_e(row["square_meaning"])}</div></th>{"".join(cells)}</tr>')
        detail: dict[str, list[dict[str, Any]]] = {}
        fx = view["fixtures"].get(row["name"])
        for r in sorted((r for r in view["runs"] if r.fixture == row["name"]), key=lambda r: r.rep):
            detail.setdefault(r.config_name, []).append(build_run_detail(results_dir, r, fx, view["desc"]))
        body.append(_panel_html(view, row, detail, results_dir, pid, colspan))
    top = (f'<tr><th scope="col" rowspan="2">Task<div class="axis">rows = tasks (fixtures)</div></th>'
           f'<th scope="colgroup" colspan="{len(cfgs)}" class="spanhdr">Prompt variants (columns)</th></tr>')
    return (f'<div class="matrix-wrap"><table class="matrix"><thead>{top}<tr>{"".join(head)}</tr>'
            f'{changes_row}</thead><tbody>{"".join(body)}</tbody></table></div>')


def _technical_html(data: dict[str, Any], results_dir: Path) -> str:
    h = data["header"]
    out = ['<details class="tech" id="technical-details"><summary>Technical details</summary>']
    out.append(f"<p><b>Eval id</b> {_e(h['eval_id'])} · <b>takt commit</b> {_e(', '.join(h['commits']) or NA)}"
               f" · <b>runner</b> {_e(', '.join(h['runners']) or NA)} · <b>runs</b> {h['total_runs']} "
               f"({_e(', '.join(f'{s}={n}' for s, n in h['status_counts']))})"
               f" · <b>total cost</b> {('$' + format(h['total_cost'], '.2f')) if h['total_cost'] is not None else NA}</p>")
    out.append("<h3>Configuration fingerprints</h3><ul>" + "".join(
        f"<li>{_e(c['name'])} <code>{_e(', '.join(c['fingerprints']) or NA)}</code></li>" for c in h["configs"]) + "</ul>")
    out.append('<p>Markdown version of this report: <a href="report.md">report.md</a></p>')
    for i, sd in enumerate(data["suites"]):
        out.append(f"<h3>Raw metrics: {_e(sd['suite'])}</h3><p class=\"meta\">Rates exclude harness_error runs and show 95% "
                   "Wilson intervals. Deltas are versus the baseline configuration.</p>")
        out.append(_headline_html(sd, i))
        out.append(f"<h4>Per-fixture breakdown ({_e(sd['suite'])})</h4>")
        out.append(_heatmaps_html(sd))
    out.append("<h3>Harness errors</h3>")
    if data["errors"]:
        rows = "".join(
            f"<tr><td>{_e(r.suite)}</td><td>{_e(r.fixture)}</td><td>{_e(r.config_name)}</td><td>{_e(r.rep)}</td>"
            f"<td>{_e(' '.join(str(r.error or NA).split())[:300])}</td></tr>"
            for r in data["errors"])
        out.append("<table><thead><tr><th>Suite</th><th>Fixture</th><th>Config</th><th>Rep</th><th>Error</th></tr></thead>"
                   f"<tbody>{rows}</tbody></table>")
    else:
        out.append("<p><em>None.</em></p>")
    out.append("</details>")
    return "".join(out)


def _suite_html(view: dict[str, Any], results_dir: Path, sid: str, multi: bool) -> str:
    """One full suite section: answer, how to read, scoreboard and matrix."""
    title = view["title"] + (f" - {view['date']}" if view["date"] and not multi else "")
    sub = "h3" if multi else "h2"
    subcls = ' class="sec"' if multi else ""
    top = f'<h2 class="suitetitle">{_e(title)}</h2>' if multi else f"<h1>{_e(title)}</h1>"
    fid = f"-{sid}" if multi else ""
    body = [f'<section class="suite" id="{sid}">{top}<p class="question">{_e(view["question"])}</p>']
    body.append(_answer_html(view, sub, subcls))
    body.append('<details class="how"><summary>How to read this report</summary>'
                + "".join(f"<p>{_e(t)}</p>" for t in how_to_read(view)) + "</details>")
    body.append(f"<{sub}{subcls}>Scoreboard</{sub}>" + _scoreboard_html(view))
    body.append(f'<{sub}{subcls}>Results by task</{sub}><div class="filters">'
                f'<label><input type="checkbox" class="f-differ" id="f-differ{fid}"> Only rows where variants differ</label>'
                f'<label><input type="checkbox" class="f-fail" id="f-fail{fid}"> Only failures</label></div>')
    body.append('<p class="legend"><span class="swatch"></span>Shaded row = the variants differ: their pass rates for '
                'the row\'s main result are at least a third of the runs apart (for example 3 of 3 against 2 of 3).</p>')
    body.append(_matrix_html(view, results_dir, sid))
    body.append("</section>")
    return "".join(body)


def _overview_html(data: dict[str, Any]) -> str:
    """Per-suite summary of a multi-suite report: question and one-line answer, linking to each section."""
    items = "".join(
        f'<li><a href="#s{i}"><b>{_e(v["title"])}</b></a> - {_e(v["question"])}'
        f'<div class="support">{_e(view_summary(v))}</div></li>'
        for i, v in enumerate(data["views"]))
    return f'<section class="overview"><h2>Suites</h2><ul>{items}</ul></section>'


def render_report_html(results_dir: Path | str, suites_dir: Path | str | None = None) -> str:
    """Render the self-contained plain-language HTML report for a results directory."""
    results_dir = Path(results_dir)
    data = build_report_data(results_dir, suites_dir)
    h = data["header"]
    views = data["views"]
    multi = len(views) > 1
    body = ["<main>"]
    if not views:
        body.append(f"<h1>Eval report {_e(h['eval_id'])}</h1><p><em>No runs.</em></p>")
    if multi:
        body.append(f"<h1>{_e(report_title(data))}</h1>")
        body.append(_overview_html(data))
    for vi, view in enumerate(views):
        body.append(_suite_html(view, results_dir, f"s{vi}", multi))
    body.append(_technical_html(data, results_dir))
    body.append("</main>")
    return _page(report_title(data) if multi else f"Eval report {h['eval_id']}", "\n".join(body))


def _compare_table_html(rows: list[dict[str, Any]], explain: bool) -> str:
    body = []
    for r in rows:
        help_ = (f'<span class="help" tabindex="0" title="{_e(r["explanation"])}">(?)</span>'
                 if explain and r["explanation"] else "")
        arrow = (f'<span class="arrow {_e(r["tone"])}{" soft" if r.get("soft") else ""}">{_e(r["arrow"])}</span>'
                 + (f' <span class="n">{_e(r["verdict"])}</span>' if r["verdict"] and r["arrow"] != "≈" else "")
                 if r["arrow"] else f'<span class="na">{NA}</span>')
        na_a = ' class="na"' if r["a"] == NA else ""
        na_b = ' class="na"' if r["b"] == NA else ""
        body.append(f'<tr><th scope="row">{_e(r["label"])}{help_}</th><td{na_a}>{_e(r["a"])}</td>'
                    f'<td{na_b}>{_e(r["b"])}</td><td>{arrow}</td></tr>')
    return ('<table class="score"><thead><tr><th>Measure</th><th>A</th><th>B</th><th>B vs A</th></tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


def _compare_changed_html(d: dict[str, Any]) -> str:
    out = [f'<section class="answer"><h2>What changed</h2><p>{_e(d["changed"]["sentence"])}.</p>'
           f'<p class="meta"><b>A</b> {_e(d["label_a"])}<br><b>B</b> {_e(d["label_b"])}</p>']
    diffs = d["guardrail_diffs"]
    if any(v is not None for v in diffs.values()):
        parts = []
        for side in ("a", "b"):
            text = diffs[side]
            if text is None:
                content = '<p class="muted">not recorded</p>'
            elif text.strip():
                content = _diff_pre(text.splitlines())
            else:
                content = '<p class="muted">No guardrail changes.</p>'
            parts.append(f"<h4>{side.upper()}</h4>{content}")
        out.append('<details><summary>Guardrail changes versus the checked-in templates</summary>'
                   + "".join(parts) + "</details>")
    out.append("</section>")
    return "".join(out)


def _compare_answer_html(d: dict[str, Any]) -> str:
    items = []
    for x in d["answers"]:
        cls = {"better": "better", "worse": "worse"}.get(x["tone"], "")
        if cls and x.get("soft"):
            cls += " soft"
        items.append(f'<li class="{cls}">{_e(x["text"])}</li>' if cls else f"<li>{_e(x['text'])}</li>")
    body = "<ul>" + "".join(items) + "</ul>" if items else "<p><em>No headline results.</em></p>"
    return f'<section class="answer"><h2>The answer</h2>{body}</section>'


def _compare_tasks_html(d: dict[str, Any]) -> str:
    if not d["tasks"]:
        return f"<p><em>Per-task results {_e(NOT_RECORDED)}.</em></p>"
    rows = "".join(
        f'<tr class="{"differs" if t["differs"] else ""}"><th scope="row">{_e(t["title"])}</th>'
        f'<td>{_e(t["result"])}</td><td>{_e(t["a"])}</td><td>{_e(t["b"])}</td>'
        f'<td>{"yes" if t["differs"] else ""}</td></tr>' for t in d["tasks"])
    return ('<p class="legend"><span class="swatch"></span>Shaded row = the pass rates are at least a third of the runs apart.</p>'
            '<table class="score"><thead><tr><th>Task</th><th>Main result</th><th>A</th><th>B</th><th>Differs</th></tr></thead>'
            f"<tbody>{rows}</tbody></table>")


def _compare_technical_html(d: dict[str, Any]) -> str:
    t = d["technical"]
    sides = "".join(
        f"<li><b>{s.upper()}</b> eval {_e(t[s]['eval_id'])} · commit {_e(t[s]['commit'])} · fingerprint "
        f"<code>{_e(t[s]['fingerprint'])}</code> · runner {_e(t[s]['runner'])} · models {_e(t[s]['models'])}"
        f" · summary version {_e(t[s]['version'])}</li>" for s in ("a", "b"))
    rows = "".join(
        f"<tr><td><code>{_e(r['metric'])}</code></td><td>{_e(r['a'])}</td><td>{_e(r['b'])}</td>"
        f"<td>{_e(r['delta'])}</td><td>{_e(r['overlap'])}</td></tr>" for r in t["rows"])
    return ('<details class="tech"><summary>Technical details</summary>'
            f"<ul>{sides}</ul>"
            '<p class="meta">Overlapping 95% Wilson intervals mean the difference may be noise.</p>'
            "<table><thead><tr><th>Metric</th><th>A</th><th>B</th><th>Delta (B-A)</th><th>Intervals overlap</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></details>")


def render_compare_html(a: Path | str | dict[str, Any], b: Path | str | dict[str, Any]) -> str:
    """Render the self-contained plain-language HTML comparison page for two history summaries."""
    d = build_compare_data(a, b)
    body = ["<main>", f"<h1>{_e(d['title'])}</h1>"]
    if d["question"]:
        body.append(f'<p class="question">{_e(d["question"])}</p>')
    for w in d["warnings"]:
        body.append(f'<div class="warn" role="alert">Warning: {_e(w)}</div>')
    body.append(_compare_changed_html(d))
    body.append(_compare_answer_html(d))
    body.append("<h2>Headline results</h2>")
    body.append(_compare_table_html(d["headline"], True) if d["headline"] else "<p><em>No headline results.</em></p>")
    others = (_compare_table_html(d["others"], True) if d["others"] else "<p><em>No other metrics.</em></p>")
    body.append(f"<details><summary>All metrics</summary>{others}</details>")
    body.append("<h2>Results by task</h2>")
    body.append(_compare_tasks_html(d))
    body.append(_compare_technical_html(d))
    body.append("</main>")
    return _page(d["title"], "\n".join(body))


__all__ = ["render_compare_html", "render_report_html"]
