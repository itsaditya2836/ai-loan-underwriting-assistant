"""Generate docs/STATUS.md, the single dated source for project figures (audit F-30).

Test counts, model figures, schema and screenshot freshness used to be typed
by hand into several documents and drifted apart (671, 750, 809, 840...).
Other documents now link here instead of repeating numbers. Rerun after any
change that moves a figure:

    python scripts/project_status.py          # collect only (fast)
    python scripts/project_status.py --run    # also run the offline suite

Every figure is read from a source of truth: pytest, models/ metadata, the
benchmark JSON, Alembic and git.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "STATUS.md")
METADATA = os.path.join(ROOT, "models", "risk_model_metadata.json")
BENCHMARK = os.path.join(ROOT, "docs", "reports", "model_evaluation", "benchmark.json")
OFFLINE_ENV = {
    "GEMINI_ENABLED": "false",
    "GROQ_ENABLED": "false",
    "LLM_FALLBACK_ENABLED": "false",
}


def _run(cmd: List[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, **OFFLINE_ENV},
    )


def git(*args: str) -> str:
    out = _run(["git", *args])
    return out.stdout.strip() if out.returncode == 0 else ""


def collected_tests() -> Optional[int]:
    out = _run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
        ]
    )
    m = re.search(r"(\d+) tests? collected", out.stdout)
    return int(m.group(1)) if m else None


def run_tests() -> Dict[str, Optional[int]]:
    out = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    tail = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ""

    def grab(word: str) -> Optional[int]:
        m = re.search(rf"(\d+) {word}", tail)
        return int(m.group(1)) if m else 0

    return {
        "passed": grab("passed"),
        "skipped": grab("skipped"),
        "failed": grab("failed"),
    }


def python_files() -> int:
    return len([p for p in git("ls-files", "*.py").splitlines() if p])


def alembic_head() -> str:
    versions = os.path.join(ROOT, "alembic", "versions")
    names = sorted(f[:-3] for f in os.listdir(versions) if f.endswith(".py"))
    return names[-1] if names else "unknown"


def schema_parity() -> str:
    out = _run([sys.executable, os.path.join("scripts", "check_schema_parity.py")], 300)
    return (
        "match" if out.returncode == 0 else "DRIFT (run scripts/check_schema_parity.py)"
    )


def screenshot_freshness() -> str:
    shots = git("log", "-1", "--format=%cs", "--", "docs/screenshots")
    ui = git("log", "-1", "--format=%cs", "--", "app/ui")
    if not shots:
        return "No committed screenshots."
    if ui and ui > shots:
        return (
            f"Stale: screenshots last changed {shots}, UI code last changed {ui}. "
            "They show an earlier interface and must be recaptured before use."
        )
    return f"Current: screenshots changed {shots}, UI code changed {ui or 'n/a'}."


def render(run: Optional[Dict[str, Optional[int]]]) -> str:
    meta = json.load(open(METADATA, encoding="utf-8"))
    test = meta.get("test_metrics", {})
    bench = (
        json.load(open(BENCHMARK, encoding="utf-8"))
        if os.path.exists(BENCHMARK)
        else None
    )
    collected = collected_tests()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    commit = git("rev-parse", "--short", "HEAD") or "unknown"

    if run:
        suite = (
            f"{run['passed']} passed, {run['skipped']} skipped, {run['failed']} failed "
            "(offline, providers disabled)"
        )
    else:
        suite = "not run by this generation; use `--run`"

    lines = [
        "# Project status",
        "",
        f"Generated {today} at commit `{commit}` by `scripts/project_status.py`. "
        "This page is the single source for the figures below; other documents link "
        "here instead of repeating them. Do not edit by hand.",
        "",
        "| Item | Value |",
        "|---|---|",
        f"| Tests collected | {collected if collected is not None else 'unknown'} |",
        f"| Offline suite result | {suite} |",
        f"| Tracked Python files | {python_files()} |",
        f"| Alembic head | `{alembic_head()}` |",
        f"| Alembic vs runtime schema | {schema_parity()} |",
        f"| Risk model | `{meta.get('model_version')}`, {meta.get('estimator_type')}, "
        f"SHA-256 `{str(meta.get('artifact_sha256', ''))[:12]}…` (checked at load) |",
        f"| Training data | {meta.get('total_sample_count')} synthetic rows "
        f"({meta.get('train_sample_count')} train / {meta.get('test_sample_count')} test) |",
        f"| Held-out metrics (20 rows) | accuracy {test.get('accuracy')}, balanced "
        f"accuracy {test.get('balanced_accuracy')}, macro F1 {test.get('f1_macro')} |",
    ]
    if bench:
        ext = bench["external_check"]
        rf = bench["cohort"]["results"]["random_forest_shipped_config"]
        lines += [
            f"| Shipped model on {ext['rows']} fresh synthetic rows | accuracy "
            f"{ext['accuracy']['value']} (95% CI {ext['accuracy']['ci95'][0]}–"
            f"{ext['accuracy']['ci95'][1]}), HIGH recall {ext['recall_HIGH']['value']} |",
            f"| Same RF configuration, repeated CV on that cohort | accuracy "
            f"{rf['accuracy']['mean']} (95% CI {rf['accuracy']['ci95'][0]}–"
            f"{rf['accuracy']['ci95'][1]}) |",
        ]
    lines += [
        f"| Screenshots | {screenshot_freshness()} |",
        "",
        "Notes:",
        "",
        "- All model figures are on synthetic data whose labels are generator "
        "categories, not observed defaults. Full tables: "
        "[model benchmark](reports/model_evaluation/BENCHMARK.md).",
        "- The credit score is self-declared on both the form and the documents; no "
        "bureau value is fetched. Rules and the UI label it that way.",
        "- Historical reports under `docs/reports/` and `docs/quality_assurance/` "
        "record the counts of their own date and are not updated.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", action="store_true", help="also run the offline suite")
    args = parser.parse_args()
    text = render(run_tests() if args.run else None)
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
