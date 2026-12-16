from fastapi import FastAPI, UploadFile, HTTPException, Header, Depends, BackgroundTasks, Query
from sqlalchemy import text
from pipeline.db import engine
from pipeline.llm import summarize, summarize_all, classify_document, classify_all, normalize_companies, extract_document, extract_all
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path
from pipeline.ingest import ingest_file, extract_tables, extract_tables_all
import traceback
import threading
import json
import os
from contextlib import asynccontextmanager

API_KEY = os.getenv("API_KEY")
UPLOADS = Path("data/uploads")

async def verify_key(authorization: str = Header()):
    if authorization != f"Bearer {API_KEY}":
        raise HTTPException(401, "Unauthorized")

@asynccontextmanager
async def lifespan(app):
    def startup():
        with engine.connect() as conn:
            projects = conn.execute(text("SELECT id FROM projects")).fetchall()
        for p in projects:
            extract_tables_all()
            classify_all(p.id)
            normalize_companies(p.id)
            extract_all(p.id)
        summarize_all()
    threading.Thread(target=startup, daemon=True).start()
    yield

app = FastAPI(dependencies=[Depends(verify_key)], lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.post("/projects")
def create_project(name: str):
    with engine.connect() as conn:
        row = conn.execute(
            text("INSERT INTO projects (name) VALUES (:name) RETURNING id, name, created_at"),
            {"name": name},
        ).first()
        conn.commit()
    return {"id": row.id, "name": row.name, "created_at": row.created_at}

@app.get("/projects")
def list_projects():
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT p.id, p.name, p.created_at, COUNT(d.id) as doc_count
            FROM projects p
            LEFT JOIN documents d ON d.project_id = p.id
            GROUP BY p.id
            ORDER BY p.created_at DESC
        """)).fetchall()
    return [{"id": r.id, "name": r.name, "created_at": r.created_at, "doc_count": r.doc_count} for r in rows]

@app.get("/projects/{project_id}/config")
def get_config(project_id: int):
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT classification_config FROM projects WHERE id = :pid"
        ), {"pid": project_id}).fetchone()
    if not row:
        raise HTTPException(404, "Project not found")
    return row.classification_config or {}

@app.put("/projects/{project_id}/config")
def set_config(project_id: int, config: dict):
    with engine.begin() as conn:
        conn.execute(text(
            "UPDATE projects SET classification_config = :config WHERE id = :pid"
        ), {"config": json.dumps(config), "pid": project_id})
    return {"status": "ok"}

@app.post("/projects/{project_id}/config/generate")
def generate_config(project_id: int):
    from pipeline.llm import _get_pages, _chat, _parse_json
    with engine.connect() as conn:
        docs = conn.execute(text(
            "SELECT id FROM documents WHERE project_id = :pid LIMIT 25"
        ), {"pid": project_id}).fetchall()

    samples = []
    for doc in docs:
        pages = _get_pages(doc.id)
        if pages:
            samples.append("\n".join(p.text for p in pages[:2])[:2000])

    prompt = """Given these sample documents from a research corpus, suggest a classification config as JSON:

{
  "instruction": "<one sentence describing what these documents are>",
  "doc_types": ["<snake_case_type>", ...],
  "descriptions": {"<type>": "<what it is and what to look for>", ...}
}

Always include "other" as the last doc_type."""

    raw = _chat(prompt, "\n\n---\n\n".join(samples))
    config = _parse_json(raw)
    if not config:
        raise HTTPException(500, "Failed to generate config")
    return config

@app.put("/documents/{doc_id}/project")
def assign_project(doc_id: int, project_id: int = None):
    with engine.connect() as conn:
        conn.execute(
            text("UPDATE documents SET project_id = :project_id WHERE id = :doc_id"),
            {"project_id": project_id, "doc_id": doc_id},
        )
        conn.commit()
    return {"ok": True}

@app.get("/documents")
async def get_documents(company: str = None, doc_type: str = None, date_from: str = None, date_to: str = None, project_id: int = None):
    with engine.connect() as conn:
        conditions = []
        params = {}
        if company:
            conditions.append("d.company = :company")
            params["company"] = company
        if doc_type:
            conditions.append("d.doc_type = :doc_type")
            params["doc_type"] = doc_type
        if date_from:
            conditions.append("d.doc_date >= :date_from")
            params["date_from"] = date_from
        if date_to:
            conditions.append("d.doc_date <= :date_to")
            params["date_to"] = date_to
        if project_id:
            conditions.append("d.project_id = :project_id")
            params["project_id"] = project_id

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        rows = conn.execute(
            text(f"""
                SELECT d.id, d.original_filename, d.page_count, d.created_at,
                       d.doc_type, d.title, d.doc_date, d.company, d.project_id
                FROM documents d
                {where}
                ORDER BY created_at DESC
                LIMIT 100
            """),
            params,
        ).fetchall()

    return [
        {
            "document_id": row.id,
            "filename": row.original_filename,
            "page_count": row.page_count,
            "created_at": row.created_at,
            "doc_type": row.doc_type,
            "title": row.title,
            "doc_date": row.doc_date,
            "company": row.company,
            "project_id": row.project_id,
        }
        for row in rows
    ]

@app.get("/documents/{doc_id}/pages")
def get_all_pages(doc_id: int):
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT p.page_number, p.text, d.original_filename
                FROM pages p
                JOIN documents d ON d.id = p.document_id
                WHERE p.document_id = :doc_id
                ORDER BY p.page_number
            """),
            {"doc_id": doc_id},
        ).fetchall()

    return {
        "filename": rows[0].original_filename if rows else "",
        "document_id": doc_id,
        "pages": [
            {"page_number": row.page_number, "text": row.text}
            for row in rows
        ],
    }

@app.get("/documents/{doc_id}/pages/{page_num}")
def get_page(doc_id: int, page_num: int):
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT p.text, d.original_filename
                FROM pages p
                JOIN documents d ON d.id = p.document_id
                WHERE p.document_id = :doc_id AND p.page_number = :page_num
            """),
            {"doc_id": doc_id, "page_num": page_num},
        ).first()

    return {
        "filename": row.original_filename,
        "page_number": page_num,
        "text": row.text,
    }

@app.post("/uploadfile")
async def upload_file_batch(
    files: list[UploadFile],
    background_tasks: BackgroundTasks,
    project_id: int = Query(None)
):
    UPLOADS.mkdir(parents=True, exist_ok=True)
    counts = {"done": 0, "needs_ocr": 0, "failed": 0, "duplicate": 0}

    for file in files:
        content = await file.read()
        path = UPLOADS / file.filename
        open(path, "wb").write(content)
        try:
            status, doc_id = ingest_file(path, project_id=project_id)
            counts[status] += 1
            if status == "done" and doc_id:
                background_tasks.add_task(extract_tables, doc_id)
                background_tasks.add_task(classify_document, doc_id, project_id)
                background_tasks.add_task(normalize_companies, project_id)
                background_tasks.add_task(extract_document, doc_id, project_id)
                background_tasks.add_task(summarize, doc_id)
        except Exception as e:
            counts["failed"] += 1
            print(path, e)
            traceback.print_exc()

    return counts

@app.delete("/documents/{doc_id}")
async def delete_document(doc_id: int):
    with engine.connect() as conn:
        result = conn.execute(
            text("DELETE FROM documents WHERE id = :doc_id RETURNING stored_path"),
            {"doc_id": doc_id}
        )
        row = result.fetchone()
        conn.commit()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        try:
            os.remove(row.stored_path)
        except Exception:
            pass

@app.get("/search")
def search(q: str, company: str = None, doc_type: str = None, date_from: str = None, date_to: str = None, project_id: int = None):
    with engine.connect() as conn:
        conditions = ["p.search_vector @@ tsq"]
        params = {"q": q}

        if company:
            conditions.append("d.company = :company")
            params["company"] = company
        if doc_type:
            conditions.append("d.doc_type = :doc_type")
            params["doc_type"] = doc_type
        if date_from:
            conditions.append("d.doc_date >= :date_from")
            params["date_from"] = date_from
        if date_to:
            conditions.append("d.doc_date <= :date_to")
            params["date_to"] = date_to
        if project_id:
            conditions.append("d.project_id = :project_id")
            params["project_id"] = project_id

        where = " AND ".join(conditions)

        rows = conn.execute(
            text(f"""
                SELECT d.original_filename, p.page_number, p.document_id, d.doc_type, d.title, d.doc_date, d.company,
                       ts_headline('simple', p.text, tsq, 'MaxWords=40, MinWords=20, MaxFragments=3') AS snippet
                FROM pages p
                JOIN documents d ON d.id = p.document_id,
                     plainto_tsquery('simple', :q) tsq
                WHERE {where}
                ORDER BY ts_rank(p.search_vector, tsq) DESC
                LIMIT 50
            """),
            params,
        ).fetchall()

        return [
            {
                "filename": row.original_filename,
                "page_number": row.page_number,
                "snippet": row.snippet,
                "document_id": row.document_id,
                "doc_type": row.doc_type,
                "title": row.title,
                "doc_date": str(row.doc_date) if row.doc_date else None,
                "company": row.company
            }
            for row in rows
        ]

@app.get("/filters")
def get_filters():
    with engine.connect() as conn:
        companies = conn.execute(text("SELECT DISTINCT company FROM documents WHERE company IS NOT NULL")).fetchall()
        doc_types = conn.execute(text("SELECT DISTINCT doc_type FROM documents WHERE doc_type IS NOT NULL")).fetchall()
        return {
            "companies": [r.company for r in companies],
            "doc_types": [r.doc_type for r in doc_types]
        }

@app.get("/documents/{doc_id}/summary")
async def get_summary(doc_id: int):
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT content FROM analysis WHERE document_id = :doc_id AND analysis_type = 'summary'"),
            {"doc_id": doc_id}
        ).first()
        if result is None:
            raise HTTPException(status_code=404, detail="Summary not found")
        return result.content

@app.get("/projects/{project_id}/orgs")
def list_orgs(project_id: int):
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT id, name, aliases FROM tracked_orgs WHERE project_id = :pid"
        ), {"pid": project_id}).fetchall()
    return [{"id": r.id, "name": r.name, "aliases": r.aliases} for r in rows]

@app.post("/projects/{project_id}/orgs")
def create_org(project_id: int, name: str, aliases: list[str] = []):
    with engine.begin() as conn:
        row = conn.execute(text(
            "INSERT INTO tracked_orgs (project_id, name, aliases) VALUES (:pid, :name, :aliases) RETURNING id"
        ), {"pid": project_id, "name": name, "aliases": aliases}).fetchone()
    return {"id": row.id}

@app.put("/orgs/{org_id}")
def update_org(org_id: int, name: str = None, aliases: list[str] = None):
    with engine.begin() as conn:
        if name:
            conn.execute(text("UPDATE tracked_orgs SET name = :name WHERE id = :id"), {"name": name, "id": org_id})
        if aliases is not None:
            conn.execute(text("UPDATE tracked_orgs SET aliases = :aliases WHERE id = :id"), {"aliases": aliases, "id": org_id})
    return {"ok": True}

@app.delete("/orgs/{org_id}")
def delete_org(org_id: int):
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM tracked_orgs WHERE id = :id"), {"id": org_id})
    return {"ok": True}