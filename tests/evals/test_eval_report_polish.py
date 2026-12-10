"""Report polish: axis labels, run buttons and summaries, square meanings, thresholds for the
disagreement highlight and the scoreboard arrows."""

from __future__ import annotations

import html
import re

import pytest

from evals.harness import fixtures, reporting
from evals.harness.models import RunResult
from evals.harness.sample_results import CONFIGS, REPS
from evals.harness.stats import aggregate_metric

CONFIG_NAMES = [c["name"] for c in CONFIGS]


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", fragment))


def _panels(page: str) -> list[str]:
    return re.findall(r'<tr class="panel-row".*?</tr>', page, flags=re.S)


# ------------------------------------------------------------------ labels


def test_axes_are_labelled_and_variants_described(page):
    head = page[page.index('class="matrix"'):page.index("<tbody>", page.index('class="matrix"'))]
    assert 'Task<div class="axis">rows = tasks (fixtures)</div>' in head
    assert 'class="spanhdr">Prompt variants' in head
    assert 'class="cfgdesc">Key instructions moved to the top' in head and "Model: claude-sonnet-5-5" in head
    score = page[page.index('class="score"'):]
    assert "<th>Prompt variant</th>" in score and "<th>Configuration</th>" not in score
    outside = page[:page.index('id="technical-details"')]
    assert "configuration" not in _text(outside).lower()
    assert "variant" in _text(page[page.index('class="how"'):page.index("<h2>Scoreboard")])


def test_every_row_states_what_a_square_means(page):
    matrix = page[page.index('class="matrix"'):page.index("</table>", page.index('class="matrix"'))]
    rows = re.findall(r'<tr class="fx[^"]*".*?</tr>', matrix, flags=re.S)
    meanings = [re.search(r'class="sqmean">([^<]*)<', r).group(1) for r in rows]
    assert len(meanings) == 8 and "Square =" not in matrix
    controls = [m for r, m in zip(rows, meanings) if 'class="tag">control' in r]
    assert controls == ["✓ = task completed (control)"] * 2
    assert sum(m == "✓ = correct result" for m in meanings) >= 1
    assert all(m.startswith("✓ = ") for m in meanings)


# ------------------------------------------------------------------ runs


def test_run_buttons_have_marks_and_run_1_is_selected_first(page):
    for panel in _panels(page):
        for col in re.findall(r'<div class="col" data-config.*?(?=<div class="col" data-config|$)', panel, flags=re.S):
            buttons = re.findall(r'<button type="button" class="repbtn( active)?" data-rep="(\d)">Run \d <span class="mk (\w+)">(.)</span>',
                                 col)
            assert [b[1] for b in buttons] == [str(i) for i in range(1, REPS + 1)]
            assert [bool(b[0]) for b in buttons] == [True, False, False]
            assert all((b[2], b[3]) in {("ok", "✓"), ("bad", "✗"), ("na", "!"), ("na", "·")} for b in buttons)
            shown = re.findall(r'<div class="rep" data-rep="(\d)"( hidden)?', col)
            assert [(n, bool(h)) for n, h in shown] == [("1", False), ("2", True), ("3", True)]


def test_square_click_opens_the_row_and_selects_that_run(page):
    assert "toggle(row,sq?true:undefined)" in page and "selectRep(col,sq.getAttribute('data-rep'))" in page
    assert re.search(r'class="sq (ok|bad)" data-config="[^"]+" data-rep="\d" role="img" aria-label="Run \d:', page)


def test_each_run_starts_with_a_result_summary_line(page, report_data):
    view = report_data["views"][0]
    panels = _panels(page)
    assert page.count('class="runsum"') == len([r for r in view["runs"]])
    lines = [html.unescape(_text(m)).split() for m in re.findall(r'<p class="runsum">(.*?)</p>', page)]
    joined = [" ".join(parts) for parts in lines]
    pattern = re.compile(r"^Run \d: [✓✗·] (Correct result|Task completed|Wrote the relevant fact) · Consulted project context: (yes|no|n/a( \(control\))?) · "
                         r"Found the planted fact: (yes|no|n/a( \(control\))?) · \$\d+\.\d+ · \d+ turns$")
    ok_lines = [ln for ln in joined if "Harness error" not in ln]
    assert ok_lines and all(pattern.match(ln) for ln in ok_lines), [ln for ln in ok_lines if not pattern.match(ln)][:3]
    assert sum("Harness error (not counted)" in ln for ln in joined) == 1
    # controls have no planted fact: n/a; a run's line comes before its first section heading
    first = panels[0]
    assert first.index('class="runsum"') < first.index("<h4>What the agent reported</h4>")
    assert any("Found the planted fact: n/a" in ln for ln in joined)


def test_run_summary_line_formats():
    fx = next(f for f in fixtures.load_suite("memory-usage") if fixtures.is_control(f))
    run = RunResult(eval_id="E-1", takt_commit="c", config_name="baseline", config_fingerprint="f",
                    suite="memory-usage", fixture=fx.name, rep=2,
                    metrics={"common.bead_done": True, "common.cost_usd": 0.21, "common.turns": 7,
                             "memory.consulted": False, "memory.found_planted": False})
    d = reporting.build_run_detail(__import__("pathlib").Path("."), run, fx)
    assert d["summary_line"] == ("Run 2: ✓ Task completed · Consulted project context: n/a (control) · "
                                 "Found the planted fact: n/a (control) · $0.21 · 7 turns")
    plain = RunResult(eval_id="E-1", takt_commit="c", config_name="baseline", config_fingerprint="f",
                      suite="smoke", fixture="x", rep=1, metrics={"outcome.hidden_tests_pass": False,
                                                                 "common.cost_usd": 1.5})
    d = reporting.build_run_detail(__import__("pathlib").Path("."), plain, None)
    assert d["summary_line"] == "Run 1: ✗ Correct result · $1.50 · n/a"


# ------------------------------------------------------------------ thresholds


def _runs(passes: dict[str, list[bool]]) -> list[RunResult]:
    return [RunResult(eval_id="E-1", takt_commit="c", config_name=c, config_fingerprint="f", suite="s", fixture="f1",
                      rep=i + 1, metrics={"common.bead_done": v}) for c, vals in passes.items()
            for i, v in enumerate(vals)]


@pytest.mark.parametrize("a,b,differs", [
    ([True] * 3, [True, True, False], True),      # 3/3 vs 2/3: a third apart
    ([True] * 3, [True, False, False], True),
    ([True, True, False], [True, True, False], False),
    ([True] * 6, [True] * 5 + [False], False),    # 6/6 vs 5/6: under a third
    ([True] * 6, [True] * 4 + [False] * 2, True),
])
def test_row_highlight_threshold(a, b, differs):
    runs = _runs({"a": a, "b": b})
    (row,) = reporting.build_matrix(runs, runs, ["a", "b"], {})
    assert row["differs"] is differs


@pytest.mark.parametrize("base,cfg,arrow", [
    ((5, 10), (6, 10), "▲"),                # exactly 10 points counts as a real change
    ((50, 100), (59, 100), reporting.APPROX),
    ((5, 10), (7, 10), "▲"),
    ((5, 10), (3, 10), "▼"),
    ((5, 10), (5, 10), reporting.APPROX),
])
def test_scoreboard_rate_arrows(base, cfg, arrow):
    m = "common.bead_done"
    a = lambda s, n: aggregate_metric([True] * s + [False] * (n - s))  # noqa: E731
    got, tone = reporting._arrow(m, a(*base), a(*cfg))
    assert got == arrow
    assert (tone == "neutral") is (got == reporting.APPROX)


@pytest.mark.parametrize("base,cfg,arrow,tone", [
    (0.20, 0.215, reporting.APPROX, "neutral"),
    (0.20, 0.22, "▲", "worse"),     # +10% relative, higher cost is worse
    (0.20, 0.17, "▼", "better"),
    (0.20, 0.20, reporting.APPROX, "neutral"),
])
def test_scoreboard_cost_arrows_follow_direction(base, cfg, arrow, tone):
    a = aggregate_metric([base] * 3)
    b = aggregate_metric([cfg] * 3)
    assert reporting._arrow("common.cost_usd", a, b) == (arrow, tone)


def test_sample_page_uses_arrows_and_approx_with_colours(page):
    board = page[page.index('class="score"'):page.index("</table>", page.index('class="score"'))]
    assert re.search(r'class="arrow (better|worse)"[^>]*>[▲▼]<', board)
    # whether a neutral arrow shows depends on the sampled values; the legend always explains it
    assert "≈" in page
    assert "no meaningful change versus baseline" in page
    assert "Shaded row = the variants differ" in page
    assert '<tr class="fx differs"' in page and '<tr class="fx"' in page


def test_panel_layout_css_cannot_clip(page):
    css = page[page.index("<style>"):page.index("</style>")]
    assert "grid-template-columns:repeat(var(--n,3),minmax(320px,1fr))" in css
    assert ".cols{display:grid" in css and "overflow-x:auto" in css
    assert "pre.diff{white-space:pre-wrap}" in css and "max-height:340px" in css
    assert page.count('class="cols" style="--n:3"') == 8
