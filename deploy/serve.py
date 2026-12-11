"""Run the API and the Streamlit workbench in one Python process.

Free hosts give the whole container 512 MB. The API and the workbench import
the same libraries (pandas, scikit-learn, LangGraph, PyMuPDF and the rest, about
300 MB), so two processes would need twice that. Here FastAPI runs in a
background thread on 127.0.0.1:$API_PORT and Streamlit owns the main thread on
$PORT; the workbench still reaches the API over HTTP, exactly as in local use.

If the API thread stops, the process exits so ``deploy/start.sh`` restarts it.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)


def _run_api(port: int) -> None:
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            "app.api.main:app",
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
    )
    try:
        server.run()  # uvicorn leaves signal handling to the main thread
    finally:
        print("[serve] API thread stopped; exiting", flush=True)
        os._exit(1)


def main() -> None:
    port = os.environ.get("PORT", "7860")
    api_port = int(os.environ.get("API_PORT", "8001"))
    threading.Thread(target=_run_api, args=(api_port,), daemon=True).start()

    from streamlit.web import cli as streamlit_cli

    sys.argv = [
        "streamlit",
        "run",
        "app/main.py",
        "--server.port",
        port,
        "--server.address",
        "0.0.0.0",
        "--server.headless",
        "true",
        "--server.fileWatcherType",
        "none",
        "--server.maxUploadSize",
        "25",
        "--browser.gatherUsageStats",
        "false",
    ]
    sys.exit(streamlit_cli.main())


if __name__ == "__main__":
    main()
