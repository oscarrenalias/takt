"""Thin entry point: `uv run python evals/run.py ...`."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.harness.cli import run_main  # noqa: E402

if __name__ == "__main__":
    sys.exit(run_main())
