import hashlib
import sys
import traceback
import shutil
import pdfplumber
import json
from pathlib import Path

from sqlalchemy import text

from pipeline.db import engine
from pipeline.adapters.pdf import read_pdf
from pipeline.models import Page
from pipeline.extract import extract_entities

ORIGINALS = Path("data/originals")

def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def already_ingested(sha: str) -> bool:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT 1 from documents WHERE sha256 = :sha"),
            {"sha": sha},
        ).first()
    return row is not None

def ingest_file(path: Path) -> str:
    sha = file_sha256(path)
    if already_ingested(sha):
        return "duplicate", None

    ORIGINALS.mkdir(parents=True, exist_ok=True)
    stored = ORIGINALS / f"{sha}.pdf"
    shutil.copy2(path, stored)

    pages = read_pdf(str(path))
    has_text = any(p.text.strip() for p in pages)
    status = "done" if has_text else "needs_ocr"

    with engine.begin() as conn:
        doc_id = conn.execute(
            text("""
                INSERT INTO documents
                    (sha256, original_filename, stored_path, file_type, page_count, status)
                VALUES (:sha, :name, :stored, 'pdf', :count, :status)
                ON CONFLICT (sha256) DO NOTHING
                RETURNING id
            """),
            {
                "sha": sha,
                "name": path.name,
                "stored": str(stored),
                "count": len(pages),
                "status": status,
            },
        ).scalar_one_or_none()

        if doc_id is None:
            return "duplicate", None

        for page in pages:
            conn.execute(
                text("""
                    INSERT INTO pages
                        (document_id, page_number, text, extraction_method)
                    VALUES (:document_id, :page_number, :text, :method)
                """),
                {
                    "document_id": doc_id,
                    "page_number": page.number,
                    "text": page.text,
                    "method": page.method,
                }
            )
    extract_entities(doc_id)
    return status, doc_id

def ingest_folder(path: Path):
    counts = {"done": 0, "needs_ocr": 0, "failed": 0, "duplicate": 0}

    for pdf in path.glob("*.pdf"):
        try:
            status, _ = ingest_file(pdf)
            counts[status] += 1
        except Exception as e:
            counts["failed"] += 1
            print(pdf, e)
            traceback.print_exc()

    print(counts)

def extract_tables(doc_id):
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT stored_path FROM documents where id = :doc_id"
        ), {"doc_id": doc_id}).fetchone()
    if not row:
        return
    tables_data = []
    with pdfplumber.open(row.stored_path) as pdf:
        for i, page in enumerate(pdf.pages):
            page_tables = page.extract_tables()
            for t_idx, table in enumerate(page_tables):
                if table and len(table) > 1:
                    tables_data.append({
                        "page": i + 1,
                        "table_index": t_idx,
                        "headers": table[0],
                        "rows": table[1:]
                    })
    with engine.begin() as conn:
        conn.execute(text(
            "DELETE from analysis WHERE document_id = :doc_id AND analysis_type = 'tables'"
        ), {"doc_id": doc_id})
        conn.execute(text(
            "INSERT INTO analysis (document_id, analysis_type, content) VALUES (:doc_id, 'tables', :content)"
        ), {"doc_id": doc_id, "content": json.dumps(tables_data)})

def extract_tables_all():
    with engine.connect() as conn:
        docs = conn.execute(text("""
            SELECT DISTINCT d.id FROM documents d
            WHERE d.id NOT IN (
                SELECT DISTINCT document_id FROM analysis WHERE analysis_type = 'tables'
            )
        """)).fetchall()
    for doc in docs:
        try:
            extract_tables(doc.id)
            print(f"Tables extracted: doc {doc.id}")
        except Exception as e:
            print(f"Failed doc {doc.id}: {e}")

        

if __name__ == "__main__":
    ingest_folder(Path(sys.argv[1]))