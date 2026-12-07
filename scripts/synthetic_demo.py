"""Start and verify a disposable, localhost-only synthetic demonstration."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMP_ROOT = Path("/tmp").resolve()
PREFIX = "underwriting-synthetic-"
REVISION = "0008_conflict_reconciliation"
ROLES = ("ADMIN", "OFFICER", "UNDERWRITER", "SUPERVISOR")
MARKER = ".synthetic-demo.json"

# Install the guard before importing any application modules. The optional live
# mode admits only the Gemini SDK destination and its HTTPS connections.
GUARD = """
import ipaddress, os, runpy, socket, sys
allowed_external = 'generativelanguage.googleapis.com'
gemini_ips = set()
live = os.environ.get('GEMINI_ENABLED') == 'true'
original_lookup = socket.getaddrinfo
def resolves_locally(value):
    if value == 'localhost':
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except (ValueError, TypeError):
        return False
def audit(event, args):
    if event in ('socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyaddr'):
        if not resolves_locally(args[0]) and not (live and args[0] == allowed_external):
            raise OSError('Network guard rejected external resolution.')
    if event in ('socket.connect', 'socket.sendto', 'socket.sendmsg') and args[0].family in (socket.AF_INET, socket.AF_INET6):
        addr = args[-1]
        if not isinstance(addr, tuple) or not (
            resolves_locally(addr[0]) or
            (live and addr[0] in gemini_ips and addr[1] == 443)
        ):
            raise OSError('Network guard rejected external connection.')
def lookup(host, *args, **kwargs):
    result = original_lookup(host, *args, **kwargs)
    if live and host == allowed_external:
        gemini_ips.update(row[4][0] for row in result)
    return result
sys.addaudithook(audit)
socket.getaddrinfo = lookup
target = sys.argv.pop(1)
sys.argv[0] = target
if target.endswith('.py'):
    runpy.run_path(target, run_name='__main__')
else:
    runpy.run_module(target, run_name='__main__', alter_sys=True)
"""


def private_json(path: Path, values: dict) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as output:
        json.dump(values, output)


def environment(workspace: Path, settings: dict, api_port: int) -> dict[str, str]:
    env = {
        name: os.environ[name]
        for name in ("PATH", "LANG", "LC_ALL", "TMPDIR")
        if name in os.environ
    }
    env.update(
        PYTHONPATH=str(ROOT),
        PYTHONDONTWRITEBYTECODE="1",
        APP_ENV="development",
        DATABASE_URL=f"sqlite:///{workspace / 'application.sqlite'}",
        LANGGRAPH_CHECKPOINT_DB_PATH=str(workspace / "checkpoints.sqlite"),
        DOCUMENTS_BASE_DIR=str(workspace / "documents"),
        JWT_SECRET_KEY=settings["signing_key"],
        DEFAULT_ADMIN_PASSWORD=settings["default_admin_password"],
        API_BASE_URL=f"http://127.0.0.1:{api_port}",
        STREAMLIT_AUTH_REQUIRED="true",
        STREAMLIT_BROWSER_GATHER_USAGE_STATS="false",
        DEFAULT_LLM_PROVIDER="gemini",
        GEMINI_ENABLED="false",
        GROQ_ENABLED="false",
        LLM_FALLBACK_ENABLED="false",
        LLM_MAX_RETRIES="0",
        LLM_MAX_CALLS_PER_CASE="6",
        LLM_MAX_ESTIMATED_COST_PER_CASE="0.02",
        LLM_BUDGET_FAIL_CLOSED="true",
        WORKFLOW_INTERRUPT_ON_REVIEW="true",
    )
    return env


def initialize() -> Path:
    workspace = Path(tempfile.mkdtemp(prefix=PREFIX, dir=TEMP_ROOT))
    print(f"Preparing {workspace}", file=sys.stderr)
    marker = {
        "signing_key": secrets.token_urlsafe(48),
        "default_admin_password": secrets.token_urlsafe(24),
    }
    private_json(workspace / MARKER, marker)
    credentials = {f"DEMO_{role}_PASSWORD": secrets.token_urlsafe(24) for role in ROLES}
    private_json(workspace / "demo-passwords.json", credentials)
    for folder in ("documents", "models", ".streamlit"):
        (workspace / folder).mkdir()
    for name in ("risk_model.joblib", "risk_model_metadata.json"):
        source = ROOT / "models" / name
        dest = workspace / "models" / name
        shutil.copyfile(source, dest)
        if (
            hashlib.sha256(source.read_bytes()).digest()
            != hashlib.sha256(dest.read_bytes()).digest()
        ):
            raise RuntimeError("The model copy failed byte verification.")
    shutil.copyfile(
        ROOT / ".streamlit/config.toml", workspace / ".streamlit/config.toml"
    )
    shutil.copytree(ROOT / "data/synthetic_data", workspace / "data/synthetic_data")
    config = workspace / "alembic.ini"
    config.write_text(
        (ROOT / "alembic.ini")
        .read_text()
        .replace("script_location = alembic", f"script_location = {ROOT / 'alembic'}")
    )
    env = environment(workspace, marker, 18781)
    subprocess.run(
        [
            sys.executable,
            "-c",
            GUARD,
            "alembic",
            "-c",
            str(config),
            "upgrade",
            REVISION,
        ],
        cwd=workspace,
        env=env,
        check=True,
        stdout=sys.stderr,
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            GUARD,
            str(ROOT / "scripts/seed_demo_users.py"),
            "--confirm-local-demo",
        ],
        cwd=workspace,
        env=env | credentials | {"ALLOW_DEMO_SEED": "true"},
        check=True,
        stdout=sys.stderr,
    )
    subprocess.run(
        [sys.executable, "-c", GUARD, "scripts.demo_cases", "--prepare"],
        cwd=workspace,
        env=env,
        check=True,
        stdout=sys.stderr,
    )
    return workspace


def validated_workspace(value: str) -> tuple[Path, dict]:
    path = Path(value).absolute()
    if (
        path.is_symlink()
        or path.parent.resolve() != TEMP_ROOT
        or not path.name.startswith(PREFIX)
    ):
        raise ValueError(
            "Supply a private workspace created by the synthetic demo initializer."
        )
    path = path.resolve()
    if (
        not path.is_dir()
        or path.stat().st_uid != os.getuid()
        or path.stat().st_mode & 0o077
    ):
        raise ValueError(
            "The demo workspace must be a private directory owned by the current user."
        )
    # The runner never accepts storage overrides. Reject links that could point
    # any of its fixed inputs or writable files back into a real installation.
    for entry in path.rglob("*"):
        if entry.is_symlink() or (entry.is_file() and entry.stat().st_nlink != 1):
            raise ValueError("Linked workspace entries are not allowed.")
    if not (path / MARKER).is_file() or not (path / "application.sqlite").is_file():
        raise ValueError("This workspace is missing its initialization files.")
    return path, json.loads((path / MARKER).read_text())


def enable_gemini(env: dict[str, str], slot: str) -> None:
    key_name = "GEMINI_API_KEY" if slot == "1" else f"GEMINI_API_KEY_{slot}"
    credential = os.environ.get(key_name, "").strip()
    if not credential:
        raise ValueError(
            f"Set {key_name} locally before starting the authorized session."
        )
    env.update(
        GEMINI_ENABLED="true",
        GEMINI_CREDENTIAL_SLOT=slot,
        GEMINI_MODEL="gemini-3.1-flash-lite",
        LLM_PROVIDER_PROFILE="gemini_only",
    )
    env[key_name] = credential


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_subparsers(dest="command", required=True)
    options.add_parser(
        "init", help="Create an empty, independently authenticated synthetic workspace."
    )
    for command in ("backend", "frontend", "verify", "cases"):
        command_parser = options.add_parser(command)
        command_parser.add_argument("workspace")
        command_parser.add_argument("--api-port", type=int, default=18781)
        if command == "backend":
            command_parser.add_argument(
                "--authorized-gemini-slot", choices=("1", "2", "3")
            )
        if command == "frontend":
            command_parser.add_argument("--ui-port", type=int, default=18782)
    args = parser.parse_args()
    try:
        if args.command == "init":
            print(initialize())
            return 0
        workspace, marker = validated_workspace(args.workspace)
        env = environment(workspace, marker, args.api_port)
        if args.command == "verify":
            checkpoint_path = workspace / "checkpoints.sqlite"
            if not checkpoint_path.is_file():
                raise ValueError("The demo checkpoint database is missing.")
            with closing(
                sqlite3.connect(
                    (workspace / "application.sqlite").as_uri() + "?mode=ro", uri=True
                )
            ) as db:
                revision_row = db.execute(
                    "SELECT version_num FROM alembic_version"
                ).fetchone()
                revision = revision_row[0] if revision_row else None
                integrity = db.execute("PRAGMA integrity_check").fetchall()
                foreign_keys = db.execute("PRAGMA foreign_key_check").fetchall()
            with closing(
                sqlite3.connect(checkpoint_path.as_uri() + "?mode=ro", uri=True)
            ) as db:
                checkpoint_ok = db.execute("PRAGMA integrity_check").fetchall() == [
                    ("ok",)
                ]
                checkpoint_tables = [
                    row[0]
                    for row in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                ]
            if (
                revision != REVISION
                or integrity != [("ok",)]
                or foreign_keys
                or not checkpoint_ok
                or "checkpoints" not in checkpoint_tables
            ):
                raise RuntimeError("Demo storage verification failed.")
            print(
                f"{revision}: application and checkpoint integrity OK; zero foreign-key violations."
            )
            return 0
        if args.command == "backend":
            if args.authorized_gemini_slot:
                enable_gemini(env, args.authorized_gemini_slot)
            command = [
                "uvicorn",
                "app.api.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.api_port),
            ]
        elif args.command == "frontend":
            command = [
                "streamlit",
                "run",
                str(ROOT / "app/main.py"),
                "--server.address",
                "127.0.0.1",
                "--server.port",
                str(args.ui_port),
                "--server.headless",
                "true",
                "--browser.gatherUsageStats",
                "false",
            ]
        else:
            command = ["scripts.demo_cases"]
        os.chdir(workspace)
        os.execve(sys.executable, [sys.executable, "-c", GUARD, *command], env)
    except sqlite3.Error:
        print("Demo storage verification failed.", file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Demo command stopped: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
