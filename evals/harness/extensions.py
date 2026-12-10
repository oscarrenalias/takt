"""Extension registries: run-detail sections and sample-data hooks.

The report core knows nothing about any suite. Scorer modules (or a suite's own
scorer modules) contribute suite-specific pieces by registering them here:

* ``register_section(name, title, render)``: an extra block of the side-by-side
  run panel. ``render(detail)`` receives the run's detail mapping (see
  ``reporting.build_run_detail``) and returns an HTML fragment. The fragment is
  inserted as-is, so every agent- or trace-derived string must go through
  :func:`esc`. A section may also pass ``render_text(detail) -> list[str]`` to
  add plain lines to the Markdown failure drill-down.
* ``register_sample_hook(name, metrics=..., artifacts=...)``: optional flavour
  for ``sample_results`` (synthetic data); ``name`` is a scorer name, and the
  hook only runs for fixtures that list that scorer.

Pure registries; importing this module has no side effects.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any, Callable, Iterable

RenderFn = Callable[[dict[str, Any]], str]
TextFn = Callable[[dict[str, Any]], list[str]]
SampleFn = Callable[[dict[str, Any]], None]


def esc(value: Any) -> str:
    """HTML-escape any value (the only way agent-derived text may enter a fragment)."""
    return html.escape("" if value is None else str(value), quote=True)


def muted(text: str) -> str:
    return f'<p class="muted">{esc(text)}</p>'


def bullets(items: Iterable[str]) -> str:
    """``<ul>`` of already-escaped fragments."""
    return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


@dataclass(frozen=True)
class Section:
    name: str
    title: str
    render: RenderFn
    render_text: TextFn | None = None


@dataclass(frozen=True)
class SampleHook:
    name: str
    metrics: SampleFn | None = None
    artifacts: SampleFn | None = None


ValidatorFn = Callable[[dict[str, Any], Any, Any, Callable[[str], Exception]], None]

_SECTIONS: dict[str, Section] = {}
_HOOKS: dict[str, SampleHook] = {}
_VALIDATORS: list[ValidatorFn] = []


def register_fixture_validator(fn: ValidatorFn) -> ValidatorFn:
    """Register ``fn(data, fixture_dir, target_dir, fail)``, called for every fixture at load time.

    ``data`` is the parsed ``fixture.yaml`` mapping; ``fail(message)`` returns the
    exception to raise. A scorer module uses this to validate the fixture keys it owns.
    """
    if fn not in _VALIDATORS:
        _VALIDATORS.append(fn)
    return fn


def fixture_validators() -> list[ValidatorFn]:
    _ensure_loaded()
    return list(_VALIDATORS)


def register_section(name: str, title: str, render: RenderFn, render_text: TextFn | None = None) -> Section:
    """Register a run-detail section; re-registering a name replaces it (module reloads)."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("section name must be a non-empty string")
    if not callable(render):
        raise TypeError(f"section {name!r}: render must be callable")
    section = Section(name, title, render, render_text)
    _SECTIONS[name] = section
    return section


def get_section(name: str) -> Section | None:
    _ensure_loaded()
    return _SECTIONS.get(name)


def known_sections() -> list[str]:
    _ensure_loaded()
    return sorted(_SECTIONS)


def register_sample_hook(name: str, metrics: SampleFn | None = None, artifacts: SampleFn | None = None) -> None:
    """Register synthetic-data flavour for the scorer called ``name``."""
    _HOOKS[name] = SampleHook(name, metrics, artifacts)


def sample_hooks(scorer_names: Iterable[str]) -> list[SampleHook]:
    """Hooks for the given scorers, in the order the scorers are listed."""
    _ensure_loaded()
    out: list[SampleHook] = []
    for n in scorer_names:
        hook = _HOOKS.get(n)
        if hook is not None and not any(hook.metrics is h.metrics and hook.artifacts is h.artifacts for h in out):
            out.append(hook)
    return out


def _ensure_loaded() -> None:
    """Import the scorer modules so their sections and hooks are registered."""
    from evals.harness import scorers

    scorers.load_implementations()


__all__ = [
    "Section", "SampleHook", "bullets", "esc", "get_section", "known_sections", "muted",
    "fixture_validators", "register_fixture_validator", "register_sample_hook", "register_section",
    "sample_hooks",
]
