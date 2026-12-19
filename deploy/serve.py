"""Serve Folio and its API together on the demo's public port."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)


def main() -> None:
    import uvicorn

    from folio.server import DIST_DIR

    if not (DIST_DIR / "index.html").is_file():
        raise SystemExit("Folio build missing. Run npm --prefix folio run build.")

    uvicorn.run(
        "app.api.main:app",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "7860")),
        log_level="warning",
    )


if __name__ == "__main__":
    main()
