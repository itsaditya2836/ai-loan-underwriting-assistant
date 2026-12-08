"""Diff the schema Alembic builds against the one the runtime creates (audit F-21).

Tables are created in two places: Alembic revisions and ``CREATE TABLE IF NOT
EXISTS`` statements run at start-up. This script builds one SQLite database
each way and compares tables, columns (type, NOT NULL, primary key), indexes
and triggers. It exits non-zero on drift, so CI and the test suite catch it.

Usage: python scripts/check_schema_parity.py
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from typing import Any, Dict, List, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Alembic's own bookkeeping table is not part of the application schema.
IGNORED_TABLES = {"alembic_version", "sqlite_sequence"}


def affinity(declared: str) -> str:
    """SQLite type affinity (https://sqlite.org/datatype3.html, section 3.1)."""
    t = declared.upper()
    if "INT" in t:
        return "INTEGER"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if not t or "BLOB" in t:
        return "BLOB"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def _comparable(declared: str) -> str:
    """Affinity, treating SQLAlchemy BOOLEAN as the INTEGER 0/1 it stores."""
    return "INTEGER" if declared.upper() == "BOOLEAN" else affinity(declared)


def _schema(path: str) -> Dict[str, Any]:
    conn = sqlite3.connect(path)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
            if r[0] not in IGNORED_TABLES
        ]
        columns: Dict[str, List[Tuple[str, str, int, int]]] = {}
        for t in tables:
            columns[t] = sorted(
                (row[1], str(row[2]).upper(), int(row[3]), int(row[5]))
                for row in conn.execute(f'PRAGMA table_info("{t}")')
            )
        indexes = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT name, tbl_name FROM sqlite_master "
                "WHERE type='index' AND name NOT LIKE 'sqlite_autoindex_%'"
            )
        }
        triggers = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
    finally:
        conn.close()
    return {
        "tables": set(tables),
        "columns": columns,
        "indexes": indexes,
        "triggers": triggers,
    }


def build_alembic(path: str) -> None:
    from alembic.config import Config

    from alembic import command

    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    cfg.cmd_opts = None
    cfg.attributes["configure_logger"] = False
    os.environ["DATABASE_URL"] = f"sqlite:///{path}"
    from config.settings import get_settings

    get_settings.cache_clear()
    command.upgrade(cfg, "head")


def build_runtime(path: str) -> None:
    os.environ["DATABASE_URL"] = f"sqlite:///{path}"
    from config.settings import get_settings

    get_settings.cache_clear()
    from sqlalchemy import create_engine

    from app.auth.service import init_auth_tables
    from app.database.db import init_db
    from app.database.dossier_schema import DOSSIER_DDL
    from app.database.reconciliation_schema import RECONCILIATION_DDL

    init_db()
    init_auth_tables(create_engine(f"sqlite:///{path}"))
    conn = sqlite3.connect(path)
    try:
        for ddl in (*DOSSIER_DDL, *RECONCILIATION_DDL):
            conn.execute(ddl)
        conn.commit()
    finally:
        conn.close()


def diff(alembic: Dict[str, Any], runtime: Dict[str, Any]) -> List[str]:
    problems: List[str] = []
    for t in sorted(alembic["tables"] - runtime["tables"]):
        problems.append(f"table only in Alembic: {t}")
    for t in sorted(runtime["tables"] - alembic["tables"]):
        problems.append(f"table only at runtime: {t}")
    for t in sorted(alembic["tables"] & runtime["tables"]):
        a = {c[0]: c for c in alembic["columns"][t]}
        r = {c[0]: c for c in runtime["columns"][t]}
        for col in sorted(set(a) - set(r)):
            problems.append(f"{t}.{col} only in Alembic")
        for col in sorted(set(r) - set(a)):
            problems.append(f"{t}.{col} only at runtime")
        for col in sorted(set(a) & set(r)):
            if a[col][3] != r[col][3]:
                problems.append(f"{t}.{col} primary key differs")
            if _comparable(a[col][1]) != _comparable(r[col][1]):
                problems.append(
                    f"{t}.{col} type affinity differs: {a[col][1]} vs {r[col][1]}"
                )
            # SQLite lets a non-INTEGER primary key hold NULL unless NOT NULL is
            # declared, so NOT NULL is compared for every column.
            if a[col][2] != r[col][2]:
                problems.append(
                    f"{t}.{col} NOT NULL differs: Alembic {bool(a[col][2])}, "
                    f"runtime {bool(r[col][2])}"
                )
    for i in sorted(set(alembic["indexes"]) - set(runtime["indexes"])):
        problems.append(f"index only in Alembic: {i}")
    for i in sorted(set(runtime["indexes"]) - set(alembic["indexes"])):
        problems.append(f"index only at runtime: {i}")
    for tr in sorted(alembic["triggers"] ^ runtime["triggers"]):
        side = "Alembic" if tr in alembic["triggers"] else "runtime"
        problems.append(f"trigger only in {side}: {tr}")
    return problems


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        a_path = os.path.join(tmp, "alembic.db")
        r_path = os.path.join(tmp, "runtime.db")
        build_alembic(a_path)
        build_runtime(r_path)
        problems = diff(_schema(a_path), _schema(r_path))
    if problems:
        print("Schema drift between Alembic and runtime DDL:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(
        "Alembic and runtime schemas match (tables, columns, keys, indexes, triggers)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
