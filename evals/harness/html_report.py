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

from evals.harness.reporting import (
    MAX_TOOL_CALLS,
    NA,
    build_compare_data,
    build_report_data,
)

ARTIFACTS = ("final.diff", "harness.log", "hidden-checks.json", "run.json", "traces")

CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1c2127;--muted:#5d6670;--line:#d7dce1;--card:#f5f7f9;
--accent:#2b6cb0;--accent-rgb:43 108 176;--track:#e4e8ec;--better:#1a7f4b;--worse:#b4382f;--na:#6b737b;--warn-bg:#fff4d6;--warn-line:#d19a00}
@media (prefers-color-scheme:dark){:root{--bg:#14181c;--fg:#e6e9ec;--muted:#9aa4ae;--line:#2d343b;--card:#1d2328;
--accent:#6aa5e0;--accent-rgb:106 165 224;--track:#2a3138;--better:#4cc38a;--worse:#ef7b72;--na:#8a939c;--warn-bg:#3a3014;--warn-line:#b38600}}
body{margin:0;padding:24px 32px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
h1{font-size:22px;margin:0 0 12px}h2{font-size:18px;margin:32px 0 8px;border-bottom:1px solid var(--line);padding-bottom:4px}h3{font-size:15px;margin:20px 0 6px}
h4{font-size:13px;margin:12px 0 4px}
table{border-collapse:collapse;font-variant-numeric:tabular-nums;margin:8px 0}th,td{border:1px solid var(--line);padding:4px 10px;text-align:left;vertical-align:middle}
th{background:var(--card)}th.sortable{cursor:pointer}
.tiles{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}.tile{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:8px 14px;min-width:80px}
.tile b{display:block;font-size:20px;font-variant-numeric:tabular-nums}.tile span{color:var(--muted);font-size:12px}
.meta{color:var(--muted)}.meta b{color:var(--fg)}code,pre{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px}
pre{background:var(--card);border:1px solid var(--line);padding:8px;overflow:auto;white-space:pre-wrap}
.cell{display:flex;align-items:center;gap:6px;white-space:nowrap}.pct{display:inline-block;min-width:3.6em;text-align:right}
.n{color:var(--muted);font-size:12px}svg.bar{width:100px;height:12px}svg.bar .track{fill:var(--track)}svg.bar .fill{fill:var(--accent)}
svg.bar .whisker{stroke:var(--fg);stroke-width:1.5}.better{color:var(--better)}.worse{color:var(--worse)}.neutral,.na{color:var(--na)}
.delta{font-size:12px;font-weight:600}.heat td{text-align:center;background:rgb(var(--accent-rgb) / var(--a,0))}.heat td.nan{background:none;color:var(--na)}
.warn{background:var(--warn-bg);border-left:4px solid var(--warn-line);padding:8px 12px;margin:8px 0;font-weight:600}
details{border:1px solid var(--line);border-radius:6px;margin:6px 0;padding:4px 10px}summary{cursor:pointer;font-weight:600}
.links a{margin-right:12px;color:var(--accent)}button{font:inherit;padding:2px 10px;margin:4px 0}
.badge{padding:1px 8px;border-radius:10px;border:1px solid var(--line);font-size:12px}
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
document.querySelectorAll('button[data-expand]').forEach(function(b){
 b.addEventListener('click',function(){var open=b.getAttribute('data-open')!=='1';
  document.querySelectorAll('details.run').forEach(function(d){d.open=open;});
  b.setAttribute('data-open',open?'1':'0');b.textContent=open?'Collapse all':'Expand all';});
});
})();
"""


def _e(x: Any) -> str:
    return html.escape(str(x), quote=True)


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _num(x: float) -> str:
    return f"{x:.4g}" if abs(x) < 1000 else f"{x:,.0f}"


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


def _agg_cell(agg: dict[str, Any] | None, delta: str | None = None, tone: str = "neutral") -> str:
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
        f'<td data-v="{agg["mean"]:.6f}"><div class="cell"><span>{_num(agg["mean"])}</span>'
        f'<span class="n">n={agg["n"]}</span>{d}</div></td>'
    )


def _page(title: str, body: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_e(title)}</title><style>{CSS}</style></head>\n<body>\n{body}\n<script>{JS}</script>\n</body></html>\n"
    )


def _tile(value: Any, label: str) -> str:
    return f'<div class="tile"><b>{_e(value)}</b><span>{_e(label)}</span></div>'


def _header_html(h: dict[str, Any], baseline: str | None) -> str:
    out = [f"<h1>Eval report {_e(h['eval_id'])}</h1>", '<p class="meta">']
    out.append(f"<b>Eval id</b> {_e(h['eval_id'])} · <b>takt commit</b> {_e(', '.join(h['commits']) or NA)}")
    if h.get("date"):
        out.append(f" · <b>date</b> {_e(h['date'])}")
    out.append(f" · <b>runner</b> {_e(', '.join(h['runners']) or NA)}")
    out.append(f"<br><b>Models</b> {_e(', '.join(h['models']) or NA)}")
    if baseline:
        out.append(f" · <b>baseline configuration</b> {_e(baseline)}")
    out.append("</p><ul>")
    for c in h["configs"]:
        out.append(f'<li>{_e(c["name"])} <span class="n">fingerprint {_e(", ".join(c["fingerprints"]) or NA)}</span></li>')
    out.append('</ul><div class="tiles">')
    out.append(_tile(h["total_runs"], "runs"))
    for status, n in h["status_counts"]:
        out.append(_tile(n, status))
    cost = h["total_cost"]
    out.append(_tile(f"${cost:.2f}" if cost is not None else NA, "total cost"))
    out.append("</div>")
    return "".join(out)


def _headline_html(sd: dict[str, Any], idx: int) -> str:
    if not sd["rows"]:
        return "<p><em>No runs.</em></p>"
    head = "".join(f'<th class="sortable">{_e(m)}</th>' for m in sd["metrics"])
    rows = []
    for row in sd["rows"]:
        cells = "".join(
            _agg_cell(c["agg"], c["delta"], c["tone"]) for c in (row["cells"][m] for m in sd["metrics"])
        )
        label = _e(row["config"]) + (' <span class="badge">baseline</span>' if row["is_baseline"] else "")
        rows.append(f'<tr><th data-v="{_e(row["config"])}">{label}</th>{cells}</tr>')
    return (
        f'<table class="sortable" id="headline-{idx}"><thead><tr><th class="sortable">Configuration</th>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _heat_cell(agg: dict[str, Any] | None) -> str:
    if not _usable(agg):
        return f'<td class="nan">{NA}</td>'
    assert agg is not None
    if agg.get("kind") == "bool":
        a = 0.08 + 0.52 * agg["rate"]
        return f'<td style="--a:{a:.2f}">{_pct(agg["rate"])} <span class="n">n={agg["n"]}</span></td>'
    return f'<td class="nan" style="color:var(--fg)">{_num(agg["mean"])} <span class="n">n={agg["n"]}</span></td>'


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
            f"<tr><th>{_e(b['fixture'])}</th>{''.join(_heat_cell(b['cells'][c]) for c in sd['configs'])}</tr>"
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


def _failure_html(f: dict[str, Any], results_dir: Path) -> str:
    title = f"{f['suite']} / {f['fixture']} / {f['config']} / rep {f['rep']}"
    out = [f'<details class="run"><summary>{_e(title)} <span class="n">{_e(", ".join(f["failed"]))}</span></summary>']
    out.append(f"<p><b>Status</b> {_e(f['status'])} · <b>Failed metrics</b> {_e(', '.join(f['failed']))}</p>")
    run_dir = f["run_dir"]
    links = []
    if run_dir is not None and Path(run_dir).is_dir():
        for name in ARTIFACTS:
            p = Path(run_dir) / name
            if p.exists():
                suffix = "/" if p.is_dir() else ""
                links.append(f'<a href="{_e(_rel_link(results_dir, p) + suffix)}">{_e(name)}</a>')
    out.append(f'<p class="links"><b>Artifacts</b> {"".join(links) or NA}</p>')
    out.append(f"<h4>First {MAX_TOOL_CALLS} tool calls</h4>")
    if f["codex"] or not f["has_events"]:
        out.append(f"<p>{NA if f['codex'] else '<em>no trace events available</em>'}</p>")
    else:
        out.append("<ol>" + "".join(f"<li><code>{_e(t)}</code> {_e(target)}</li>" for t, target in f["tool_calls"]) + "</ol>")
    out.append("<h4>Search queries</h4>")
    if f["searches"]:
        out.append("<ul>" + "".join(
            f"<li><code>{_e(c)}</code> → {_e(r) if r else '(no result excerpt)'}</li>" for c, r in f["searches"]) + "</ul>")
    else:
        out.append(f"<p>{NA if f['codex'] else '<em>none</em>'}</p>")
    out.append("<h4>Hidden-check output</h4>")
    if f["hidden"]:
        for name, text in f["hidden"]:
            out.append(f"<p><code>{_e(name)}</code></p><pre>{_e(text)}</pre>")
    else:
        out.append("<p><em>none</em></p>")
    out.append("</details>")
    return "".join(out)


def render_report_html(results_dir: Path | str, suites_dir: Path | str | None = None) -> str:
    """Render the self-contained HTML report for a results directory."""
    results_dir = Path(results_dir)
    data = build_report_data(results_dir, suites_dir)
    h = data["header"]
    body = [_header_html(h, data["baseline"])]
    for i, sd in enumerate(data["suites"]):
        body.append(
            f"<h2>Suite: {_e(sd['suite'])}</h2><p class=\"meta\">Rates exclude harness_error runs. "
            "Deltas are versus the baseline configuration; lower is better for cost and turns.</p>"
        )
        body.append(_headline_html(sd, i))
        body.append(f"<h3>Per-fixture breakdown ({_e(sd['suite'])})</h3>")
        body.append(_heatmaps_html(sd))
    body.append("<h2>Failure drill-down</h2>")
    if data["failures"]:
        body.append('<button type="button" data-expand="1" data-open="0">Expand all</button>')
        body += [_failure_html(f, results_dir) for f in data["failures"]]
    else:
        body.append("<p><em>No failing runs.</em></p>")
    body.append("<h2>Harness errors</h2>")
    if data["errors"]:
        rows = "".join(
            f"<tr><td>{_e(r.suite)}</td><td>{_e(r.fixture)}</td><td>{_e(r.config_name)}</td><td>{_e(r.rep)}</td>"
            f"<td>{_e(' '.join(str(r.error or NA).split())[:300])}</td></tr>"
            for r in data["errors"]
        )
        body.append(
            "<table><thead><tr><th>Suite</th><th>Fixture</th><th>Config</th><th>Rep</th><th>Error</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
        )
    else:
        body.append("<p><em>None.</em></p>")
    return _page(f"Eval report {h['eval_id']}", "\n".join(body))


def render_compare_html(a: Path | str | dict[str, Any], b: Path | str | dict[str, Any]) -> str:
    """Render the self-contained HTML comparison page for two history summaries."""
    d = build_compare_data(a, b)
    body = [f"<h1>Eval comparison: {_e(d['label_a'])} vs {_e(d['label_b'])}</h1>"]
    for w in d["warnings"]:
        body.append(f'<div class="warn" role="alert">Warning: {_e(w)}</div>')
    body.append(
        f"<p><b>A</b> {_e(d['label_a'])}, commit {_e(d['a']['commit'])}, fingerprint {_e(d['a']['fingerprint'])}<br>"
        f"<b>B</b> {_e(d['label_b'])}, commit {_e(d['b']['commit'])}, fingerprint {_e(d['b']['fingerprint'])}</p>"
    )
    rows = []
    for r in d["rows"]:
        tone = r["tone"] if r["delta"] != NA else "na"
        ov = r["overlap"]
        cls = "neutral" if ov == "yes" else "better" if ov == "no" else "na"
        rows.append(
            f"<tr><th>{_e(r['metric'])}</th>{_agg_cell(r['a'])}{_agg_cell(r['b'])}"
            f'<td class="delta {tone}">{_e(r["delta"])}</td><td><span class="badge {cls}">{_e(ov)}</span></td></tr>'
        )
    body.append(
        "<table><thead><tr><th>Metric</th><th>A</th><th>B</th><th>Delta (B−A)</th>"
        f"<th>Intervals overlap</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )
    body.append('<p class="meta">Overlapping 95% Wilson intervals mean the difference may be noise.</p>')
    return _page("Eval comparison", "\n".join(body))


__all__ = ["render_compare_html", "render_report_html"]
