"""Browser check of the report's side-by-side panel (``-m ui``; skipped without Playwright Chromium)."""

from __future__ import annotations

import pytest

from evals.harness import html_report

pw_sync = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")
pytestmark = pytest.mark.ui

SCRIPT = """() => {
  const panel = document.querySelector('tr.panel-row:not([hidden]) .panel');
  const cols = panel.querySelector('.cols');
  const box = cols.getBoundingClientRect();
  const kids = [...cols.querySelectorAll('.col')].map(c => {
    const r = c.getBoundingClientRect();
    return {left: r.left, right: r.right, clipped: c.scrollWidth > c.clientWidth + 1};
  });
  return {box: {left: box.left, right: box.right}, kids, vw: innerWidth,
          page: document.documentElement.scrollWidth, scrolls: cols.scrollWidth > cols.clientWidth + 1};
}"""


@pytest.fixture(scope="module")
def browser():
    pw = pw_sync.sync_playwright().start()
    try:
        b = pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001 - browser binary missing
        pw.stop()
        pytest.skip(f"Playwright Chromium unavailable: {exc}")
    yield b
    b.close()
    pw.stop()


@pytest.mark.parametrize("width", [1280, 1440])
def test_panel_columns_are_fully_visible_with_three_variants(browser, sample, tmp_path, width):
    out = tmp_path / "report.html"
    out.write_text(html_report.render_report_html(sample), encoding="utf-8")
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.goto(out.as_uri())
    page.click("tr.fx .sq >> nth=0")
    info = page.evaluate(SCRIPT)
    page.close()
    assert not info["scrolls"], info  # 3 x 320px columns fit; nothing needs scrolling
    assert all(not k["clipped"] for k in info["kids"]), info
    assert all(k["left"] >= info["box"]["left"] - 1 and k["right"] <= info["box"]["right"] + 1 for k in info["kids"])
    assert info["page"] <= info["vw"] + 1, info  # no page-level horizontal overflow
