"""Upload the public demo to a Hugging Face Docker Space.

Copies only what the container needs into a temporary folder, puts the Space
card (deploy/huggingface/README.md) in place of the project README, and
uploads it as one commit. Files the bundle no longer has are deleted from the
Space. The Hub stores binaries (PDFs, PNGs, the model) on its own.

Usage (needs `pip install huggingface_hub` and a token with write access):
    HF_TOKEN=... python deploy/push_to_space.py --space <user>/<space-name>

The GitHub workflow .github/workflows/deploy-space.yml runs the same script.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Everything the container uses at runtime, relative to the repository root.
BUNDLE = (
    "Dockerfile",
    ".dockerignore",
    "requirements.txt",
    "pyproject.toml",
    ".streamlit",
    "app",
    "config",
    "landing",
    "models",
    "data/synthetic_data",
    "data/documents",
    "deploy/start.sh",
    "deploy/seed_demo.py",
)
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


def tracked_files() -> set[str]:
    """Return the files git tracks, so local-only files never leave the machine."""
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    return {name for name in out.decode().split("\0") if name}


def build_bundle(target: Path) -> int:
    tracked = tracked_files()
    count = 0
    for entry in BUNDLE:
        for name in sorted(tracked):
            if name == entry or name.startswith(entry.rstrip("/") + "/"):
                source = ROOT / name
                if "__pycache__" in name or not source.is_file():
                    continue
                destination = target / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                count += 1
    shutil.copy2(ROOT / "deploy/huggingface/README.md", target / "README.md")
    return count + 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--space",
        default=os.environ.get("HF_SPACE_ID", ""),
        help="Space id, for example someone/loan-underwriting (or HF_SPACE_ID)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Build the bundle and list it only"
    )
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp)
        count = build_bundle(target)
        print(f"Bundle: {count} files")
        if args.dry_run:
            for path in sorted(target.rglob("*")):
                if path.is_file():
                    print("  " + str(path.relative_to(target)))
            return 0
        if not args.space:
            parser.error("Pass --space or set HF_SPACE_ID.")
        token = os.environ.get("HF_TOKEN")
        if not token:
            parser.error("Set HF_TOKEN to a Hugging Face token with write access.")
        from huggingface_hub import HfApi

        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        ).stdout.strip()
        HfApi(token=token).upload_folder(
            repo_id=args.space,
            repo_type="space",
            folder_path=str(target),
            delete_patterns="*",
            commit_message=f"Deploy {commit or 'local build'} from GitHub",
        )
        print(f"Uploaded to https://huggingface.co/spaces/{args.space}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
