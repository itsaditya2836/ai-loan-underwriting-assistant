"""Build verified synthetic evaluation evidence in temporary storage."""

import hashlib
import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from app.database.engine import reset_engine
from app.database.workflow_store import (
    run_begin_immediate,
    upsert_application_document,
)
from config.settings import get_settings
from scripts.generate_documents import generate_documents

SYNTHETIC_APPLICANTS = (
    Path(__file__).resolve().parents[1] / "data/synthetic_data/applicants.json"
)


@contextmanager
def synthetic_evaluation_dossiers():
    """Enroll only newly generated synthetic PDFs in an evaluation database."""
    with tempfile.TemporaryDirectory(prefix="underwriting-evaluation-") as folder:
        root = Path(folder).resolve()
        db = str(root / "evaluation.sqlite")
        documents = root / "documents"
        data = root / "synthetic-data"
        data.mkdir()
        applicants = data / "applicants.json"
        shutil.copyfile(SYNTHETIC_APPLICANTS, applicants)
        generate_documents(documents_dir=str(documents), synthetic_data_dir=str(data))

        def enroll(connection):
            for pdf in sorted(documents.glob("APP[0-9][0-9][0-9][0-9]/*.pdf")):
                content = pdf.read_bytes()
                upsert_application_document(
                    application_id=pdf.parent.name,
                    filename=pdf.name,
                    file_path=str(pdf),
                    size_bytes=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    connection=connection,
                    insert_only=True,
                )

        run_begin_immediate(db, enroll)
        previous_database = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = f"sqlite:///{db}"
        get_settings.cache_clear()
        reset_engine()
        try:
            yield {
                "documents_dir": str(documents),
                "applicants_data_path": str(applicants),
            }
        finally:
            reset_engine()
            if previous_database is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previous_database
            get_settings.cache_clear()
