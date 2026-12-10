"""Command-line entry points for ``evals/run.py`` and ``evals/report.py``."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evals.harness import configs as configs_mod
from evals.harness import execute, fixtures, history, html_report, reporting, sandbox
from evals.harness.models import Configuration, RunResult, RunSpec

REPO_ROOT = configs_mod.REPO_ROOT
HISTORY_DIR = configs_mod.EVALS_DIR / "history"
DEFAULT_RESULTS_DIR = "evals/results"


def new_eval_id(now: datetime | None = None) -> str:
    """``E-<YYYYMMDD>-<6 hex>``."""
    now = now or datetime.now(timezone.utc)
    return f"E-{now:%Y%m%d}-{secrets.token_hex(3)}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_run_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run.py", description="Run an eval matrix of suites x fixtures x configurations x reps.")
    p.add_argument("--suite", action="append", default=[], help="suite name (repeatable; required unless --list)")
    p.add_argument("--fixture", action="append", default=[], help="restrict to fixture name (repeatable)")
    p.add_argument("--config", action="append", default=[], help="configuration name (repeatable; default baseline)")
    p.add_argument("--model", help="override every agent type's model; derives <config>@<model>")
    p.add_argument("--runner", choices=["claude", "codex"], help="override the configuration runner")
    p.add_argument("--reps", type=int, default=3, help="repetitions per cell (default 3)")
    p.add_argument("--parallel", type=int, default=1, help="max concurrent runs (default 1)")
    p.add_argument("--record", action="store_true", help="write history summaries after the run")
    p.add_argument("--keep-sandboxes", action="store_true", help="do not delete sandboxes")
    p.add_argument("--results-dir", default=DEFAULT_RESULTS_DIR, help="results root (default evals/results)")
    p.add_argument("--list", action="store_true", dest="list_only", help="list suites, fixtures and configurations")
    p.add_argument("--dry-run", action="store_true", help="print the run matrix and run count; run nothing")
    return p


def build_report_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="report.py", description="Render an eval report or compare two history summaries.")
    p.add_argument("results_dir", nargs="?", help="results directory (evals/results/<eval-id>)")
    p.add_argument("--compare", nargs=2, metavar=("A", "B"), help="compare two history summary JSON files")
    p.add_argument("--format", choices=["md", "html", "both"], default="both",
                   help="report files to write into the results directory (default: both)")
    p.add_argument("--open", action="store_true", dest="open_report", help="open report.html (or, with --compare, compare.html) afterwards")
    p.add_argument("--sample", metavar="OUT_DIR",
                   help="write a realistic synthetic results directory to OUT_DIR, then render its report there")
    p.add_argument("--html-out", metavar="FILE", help="with --compare: write the HTML comparison page to FILE (default: compare.html next to B)")
    return p


def _print_listing() -> None:
    print("Suites:")
    for suite in fixtures.list_suites():
        names = [p.name for p in fixtures.list_fixtures(suite)]
        print(f"  {suite} ({len(names)} fixtures)")
        for n in names:
            print(f"    - {n}")
    print("Configurations:")
    for name in configs_mod.list_configurations():
        print(f"  - {name}")


def _resolve_results_dir(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else REPO_ROOT / p


def _build_configs(args: argparse.Namespace) -> list[Configuration]:
    out: list[Configuration] = []
    for name in args.config or ["baseline"]:
        cfg = configs_mod.load_configuration(name)
        if args.runner:
            cfg = replace(cfg, runner=args.runner)
        if args.model:
            cfg = configs_mod.apply_model_override(cfg, args.model)
        out.append(cfg)
    return out


def _build_cells(args: argparse.Namespace, cfgs: list[Configuration]) -> list[tuple[str, Path, Configuration, int]]:
    cells: list[tuple[str, Path, Configuration, int]] = []
    wanted = set(args.fixture)
    found: set[str] = set()
    for suite in args.suite:
        for fx_dir in fixtures.list_fixtures(suite):
            if wanted and fx_dir.name not in wanted:
                continue
            fixtures.load_fixture(fx_dir)  # validate early
            found.add(fx_dir.name)
            for cfg in cfgs:
                for rep in range(1, args.reps + 1):
                    cells.append((suite, fx_dir, cfg, rep))
    missing = wanted - found
    if missing:
        raise fixtures.FixtureError(f"fixture(s) not found in selected suites: {', '.join(sorted(missing))}")
    return cells


def _print_matrix(cells: list[tuple[str, Path, Configuration, int]]) -> None:
    print("Run matrix:")
    seen: dict[tuple[str, str, str], int] = {}
    for suite, fx, cfg, _ in cells:
        key = (suite, fx.name, cfg.name)
        seen[key] = seen.get(key, 0) + 1
    for (suite, fx, cfg), n in seen.items():
        print(f"  {suite} / {fx} / {cfg} x{n}")
    print(f"Total runs: {len(cells)}")


def _run_cell(spec: RunSpec, spec_path: Path, env: dict[str, str]) -> RunResult:
    run_dir = execute.run_dir_for(spec)
    detail = ""
    try:
        proc = execute.spawn(spec_path, REPO_ROOT, env)
        out, _ = proc.communicate()
        if proc.returncode != 0:
            detail = f"executor exited {proc.returncode}: {(out or '').strip()[-500:]}"
    except Exception as exc:  # noqa: BLE001
        detail = f"could not start executor: {exc}"
    run_json = run_dir / "run.json"
    if run_json.is_file():
        try:
            return RunResult.from_dict(json.loads(run_json.read_text(encoding="utf-8")))
        except (ValueError, TypeError) as exc:
            detail = detail or f"unreadable run.json: {exc}"
    return RunResult(
        eval_id=spec.eval_id,
        takt_commit="unknown",
        config_name=spec.configuration.name,
        config_fingerprint="",
        suite=spec.suite,
        fixture=Path(spec.fixture_path).name,
        status="harness_error",
        runner=spec.configuration.runner,
        rep=spec.rep,
        artifact_path=str(run_dir),
        error=detail or "executor produced no run.json",
    )


def run_main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = build_run_parser()
    args = parser.parse_args(raw)
    if args.list_only:
        _print_listing()
        return 0
    if not args.suite:
        parser.error("--suite is required unless --list is given")
    if args.reps < 1 or args.parallel < 1:
        parser.error("--reps and --parallel must be >= 1")
    try:
        cfgs = _build_configs(args)
        cells = _build_cells(args, cfgs)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not cells:
        print("error: the selection matches no runs", file=sys.stderr)
        return 2
    if args.dry_run:
        _print_matrix(cells)
        return 0

    eval_id = new_eval_id()
    results_root = _resolve_results_dir(args.results_dir)
    eval_dir = results_root / eval_id
    specs_dir = eval_dir / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    info: dict[str, Any] = {
        "eval_id": eval_id,
        "argv": raw,
        "matrix": {
            "suites": list(args.suite),
            "fixtures": sorted({fx.name for _, fx, _, _ in cells}),
            "configs": [c.name for c in cfgs],
            "reps": args.reps,
            "runs": len(cells),
        },
        "configurations": [configs_mod.describe(c) for c in cfgs],
        "parallel": args.parallel,
        "started_at": _now(),
        "finished_at": None,
    }
    eval_json = eval_dir / "eval.json"
    eval_json.write_text(json.dumps(info, indent=2), encoding="utf-8")

    env = sandbox.scrubbed_env(os.environ, eval_dir / "memory.db", REPO_ROOT)
    jobs: list[tuple[RunSpec, Path]] = []
    for i, (suite, fx_dir, cfg, rep) in enumerate(cells):
        spec = RunSpec(
            eval_id=eval_id, suite=suite, fixture_path=fx_dir, configuration=cfg, rep=rep,
            results_dir=eval_dir, keep_sandbox=args.keep_sandboxes,
        )
        spec_path = specs_dir / f"{i:04d}.json"
        spec_path.write_text(json.dumps(spec.to_dict(), indent=2), encoding="utf-8")
        jobs.append((spec, spec_path))

    runs_path = eval_dir / "runs.jsonl"
    runs_path.write_text("", encoding="utf-8")
    lock = threading.Lock()
    done = 0

    def work(job: tuple[RunSpec, Path]) -> RunResult:
        nonlocal done
        result = _run_cell(job[0], job[1], env)
        with lock:
            with runs_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(result.to_dict(), sort_keys=True, default=str) + "\n")
            done += 1
            print(f"[{done}/{len(jobs)}] {result.suite}/{result.fixture} {result.config_name} rep {result.rep}: {result.status}", flush=True)
        return result

    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        list(pool.map(work, jobs))

    info["finished_at"] = _now()
    eval_json.write_text(json.dumps(info, indent=2), encoding="utf-8")
    report = reporting.render_report(eval_dir)
    (eval_dir / "report.md").write_text(report, encoding="utf-8")
    (eval_dir / "report.html").write_text(html_report.render_report_html(eval_dir), encoding="utf-8")
    print(f"\nResults: {eval_dir}")
    if args.record:
        for path in history.write_summaries(eval_dir, HISTORY_DIR):
            print(f"recorded {path}")
    return 0


def _open_in_browser(path: Path) -> None:
    """Best-effort open with the platform opener; never raises."""
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen([opener, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:  # noqa: BLE001 - opening is a convenience only
        print(f"warning: could not open {path}: {exc}", file=sys.stderr)


def report_main(argv: list[str] | None = None) -> int:
    parser = build_report_parser()
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        if args.compare:
            print(reporting.render_compare(args.compare[0], args.compare[1]), end="")
            out = Path(args.html_out) if args.html_out else Path(args.compare[1]).resolve().parent / "compare.html"
            out.write_text(html_report.render_compare_html(args.compare[0], args.compare[1]), encoding="utf-8")
            print(f"wrote {out}")
            if args.open_report:
                _open_in_browser(out)
            return 0
        if args.sample:
            from evals.harness.sample_results import write_sample_results

            results_dir = write_sample_results(Path(args.sample))
        elif not args.results_dir:
            parser.error("results_dir is required unless --compare or --sample is given")
        else:
            results_dir = Path(args.results_dir)
        written: list[Path] = []
        text = reporting.render_report(results_dir)
        page = html_report.render_report_html(results_dir) if args.format in ("html", "both") else None
        if args.format in ("md", "both"):
            (results_dir / "report.md").write_text(text, encoding="utf-8")
            written.append(results_dir / "report.md")
            print(text, end="")
        if page is not None:
            (results_dir / "report.html").write_text(page, encoding="utf-8")
            written.append(results_dir / "report.html")
        for path in written:
            print(f"wrote {path}")
        if args.open_report and page is not None:
            _open_in_browser(results_dir / "report.html")
        return 0
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
