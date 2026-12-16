"""Start a disposable, local-only evaluation of both interfaces with demo cases."""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import uvicorn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--classic", type=int, help="Optional second port for Classic")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sys.path.insert(0, str(root))
    if not (root / "folio/dist/index.html").exists():
        parser.error("Run npm --prefix folio run build first.")
    base = f"http://127.0.0.1:{args.port}"
    with (
        tempfile.TemporaryDirectory(prefix="folio-demo-") as tmp,
        socket.socket() as sock,
    ):
        # Reserve the port before seeding so an existing service never receives writes.
        sock.bind(("127.0.0.1", args.port))
        docs = Path(tmp) / "documents"
        docs.mkdir()
        os.environ.update(
            LANGGRAPH_CHECKPOINT_DB_PATH=str(Path(tmp) / "demo.db"),
            DATABASE_URL=f"sqlite:///{tmp}/demo.db",
            DOCUMENTS_BASE_DIR=str(docs),
            API_BASE_URL=base,
            WORKBENCH_URL=base + "/folio/",
            GEMINI_ENABLED="false",
            GROQ_ENABLED="false",
            LLM_FALLBACK_ENABLED="false",
            PUBLIC_DEMO_MODE="true",
            PUBLIC_DEMO_RESET_HOURS="0",
            PUBLIC_DEMO_PASSWORD=secrets.token_hex(20),
            JWT_SECRET_KEY=secrets.token_hex(48),
            DEFAULT_ADMIN_PASSWORD=secrets.token_hex(24),
            DEMO_ADMIN_PASSWORD="",
            STREAMLIT_BROWSER_GATHER_USAGE_STATS="false",
            STREAMLIT_LANDING_FIRST="false",
        )
        from deploy.seed_demo import seed_cases, seed_users

        seed_users()
        classic = None
        if args.classic:
            classic = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "streamlit",
                    "run",
                    "app/main.py",
                    "--server.address",
                    "127.0.0.1",
                    "--server.port",
                    str(args.classic),
                    "--server.headless",
                    "true",
                ]
            )
        try:
            threading.Thread(target=seed_cases, daemon=True).start()
            print(f"Folio · {base}/folio/", flush=True)
            uvicorn.Server(
                uvicorn.Config("folio.server:app", host="127.0.0.1", port=args.port)
            ).run(sockets=[sock])
        finally:
            if classic:
                classic.terminate()
                classic.wait()


if __name__ == "__main__":
    main()
