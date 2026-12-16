import os
import json
import re
import time
from dotenv import load_dotenv
from google import genai
from sqlalchemy import text
from pipeline.db import engine

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]

DEFAULT_TYPES = [
    "report", "filing", "contract", "agreement", "letter",
    "invoice", "resolution", "decree", "minutes", "presentation",
    "legal", "financial", "technical", "other"
]


def _chat(prompt, doc_text, retries=5):
    for model in MODELS:
        for attempt in range(retries):
            try:
                resp = client.models.generate_content(
                    model=model,
                    contents=f"{prompt}\n\n{doc_text}",
                    config={"temperature": 0}
                )
                return resp.text
            except Exception as e:
                if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                    break
                if "503" in str(e) or "UNAVAILABLE" in str(e):
                    time.sleep(3)
                    continue
                raise
    raise Exception("All models exhausted")


def _get_pages(doc_id):
    with engine.connect() as conn:
        return conn.execute(text(
            "SELECT text FROM pages WHERE document_id = :doc_id ORDER BY page_number"
        ), {"doc_id": doc_id}).fetchall()


def _chunk_pages(pages, size=10):
    chunks = []
    for i in range(0, len(pages), size):
        batch = pages[i:i + size]
        combined = "\n\n".join(p.text for p in batch)
        chunks.append((combined, i + 1, i + len(batch)))
    return chunks


def _store(doc_id, analysis_type, content):
    with engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM analysis WHERE document_id = :doc_id AND analysis_type = :type"
        ), {"doc_id": doc_id, "type": analysis_type})
        conn.execute(text(
            "INSERT INTO analysis (document_id, analysis_type, content) VALUES (:doc_id, :type, :content)"
        ), {"doc_id": doc_id, "type": analysis_type, "content": json.dumps(content)})


def _parse_json(raw):
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r'\{.*\}', raw, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                return None
    return None


def _get_project_config(project_id):
    if not project_id:
        return None
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT classification_config FROM projects WHERE id = :pid"
        ), {"pid": project_id}).fetchone()
    if row and row.classification_config:
        return row.classification_config if isinstance(row.classification_config, dict) else json.loads(row.classification_config)
    return None


def _build_type_block(doc_types, descriptions):
    if descriptions:
        return "\n".join(
            f'- "{dt}" — {descriptions[dt]}' if dt in descriptions else f'- "{dt}"'
            for dt in doc_types
        )
    return ", ".join(f'"{dt}"' for dt in doc_types)


def classify_document(doc_id, project_id=None):
    pages = _get_pages(doc_id)
    if not pages:
        return None

    config = _get_project_config(project_id)
    doc_types = config.get("doc_types", DEFAULT_TYPES) if config else DEFAULT_TYPES
    instruction = config.get("instruction", "You are classifying documents.") if config else "You are classifying documents."
    descriptions = config.get("descriptions", {}) if config else {}
    type_block = _build_type_block(doc_types, descriptions)

    prompt = f"""{instruction}

Given the first pages of this document, return ONLY valid JSON:

{{"doc_type": "<type>", "company": "<primary organization or null>", "date": "<YYYY-MM-DD or null>", "title": "<short descriptive title, under 10 words>"}}

Document types:
{type_block}

Document text:
"""

    text_content = "\n\n".join(p.text for p in pages[:3])
    data = _parse_json(_chat(prompt, text_content))
    if not data:
        return None

    doc_type = data.get("doc_type")
    if doc_type not in doc_types:
        doc_type = "other"

    with engine.begin() as conn:
        conn.execute(text(
            """UPDATE documents
               SET doc_type = :doc_type, company = :company,
                   doc_date = :date, title = :title
               WHERE id = :doc_id"""
        ), {
            "doc_type": doc_type,
            "company": data.get("company"),
            "date": data.get("date"),
            "title": data.get("title"),
            "doc_id": doc_id
        })

    return {"doc_id": doc_id, "doc_type": doc_type, "company": data.get("company"),
            "title": data.get("title"), "doc_date": data.get("date")}


def classify_all(project_id):
    with engine.connect() as conn:
        docs = conn.execute(text(
            "SELECT id FROM documents WHERE project_id = :pid AND doc_type IS NULL"
        ), {"pid": project_id}).fetchall()

    for doc in docs:
        try:
            result = classify_document(doc.id, project_id)
            if result:
                print(f"  {doc.id}: {result['company']} — {result['doc_type']} — {result['title']}")
            else:
                print(f"  {doc.id}: FAILED")
        except Exception as e:
            print(f"  {doc.id}: ERROR {e}")
        time.sleep(4)

    print(f"Done. Processed {len(docs)} docs.")


def summarize(doc_id):
    pages = _get_pages(doc_id)
    chunks = _chunk_pages(pages)

    partials = []
    for combined, start, end in chunks:
        prompt = f"Summarize this section (pages {start}-{end}) in detail. List every party, monetary amount, date, and obligation mentioned. Prefix each fact with its page number in brackets, e.g. [p.3]. Give a single cohesive 5-10 sentence summary."
        partials.append(_chat(prompt, combined))

    if len(partials) == 1:
        summary = partials[0]
    else:
        summary = _chat(
            "Combine these partial summaries into a comprehensive summary. Preserve all page citations [p.X]. Group by: parties involved, financial flows, key obligations/terms, and dates. Give a single cohesive 5-10 sentence summary.",
            "\n\n".join(partials)
        )

    _store(doc_id, "summary", {"summary": summary})


def summarize_all():
    with engine.connect() as conn:
        docs = conn.execute(text("""
            SELECT DISTINCT d.id FROM documents d
            WHERE d.id NOT IN (SELECT DISTINCT document_id FROM analysis WHERE analysis_type = 'summary')
        """)).fetchall()

    for doc in docs:
        try:
            summarize(doc.id)
            print(f"Summarized doc {doc.id}")
        except Exception as e:
            print(f"Failed doc {doc.id}: {e}")
        time.sleep(4)

def normalize_companies(project_id):
    with engine.begin() as conn:
        orgs = conn.execute(text(
            "SELECT name, aliases FROM tracked_orgs WHERE project_id = :pid"
        ), {"pid": project_id}).fetchall()

        for org in orgs:
            for alias in org.aliases:
                conn.execute(text(
                    "UPDATE documents SET company = :canonical WHERE project_id = :pid AND LOWER(company) = LOWER(:alias)"
                ), {"canonical": org.name, "pid": project_id, "alias": alias})

def _get_tables(doc_id):
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT content FROM analysis WHERE document_id = :doc_id AND analysis_type = 'tables'"
        ), {"doc_id": doc_id}).fetchone()

    if row:
        return json.loads(row.content) if isinstance(row.content, str) else row.content
    return []

def extract_document(doc_id, project_id=None):
    with engine.connect() as conn:
        doc = conn.execute(text(
            "SELECT doc_type FROM documents WHERE id = :doc_id"
        ), {"doc_id": doc_id}).fetchone()

    if not doc or not doc.doc_type:
        return None
    config = _get_project_config(project_id)
    if not config:
        return None
    schemas = config.get("extraction_schemas", {})
    schema = schemas.get(doc.doc_type)
    if not schema:
        return None
    pages = _get_pages(doc_id)
    if not pages:
        return None
    
    tables = _get_tables(doc_id)
    tables_text = ""
    if tables:
        tables_text = "\n\nTables found in document:\n" + json.dumps(tables, indent=2)

    fields_block = "\n".join(
        f'- "{f["name"]}": {f["description"]}' for f in schema["fields"]
    )

    prompt = f"""Extract the following fields from this document. Return ONLY valid JSON.
             For each field, include the page number where you found it as "field_name_page".
             If a field is not found, set it to null.

             Fields to extract:
             {fields_block}
             {tables_text}

             Document text:
             """
    text_content = "\n\n".join(p.text for p in pages)
    result = _parse_json(_chat(prompt, text_content))
    if result:
        _store(doc_id, "extraction", result)
    return result

def extract_all(project_id):
    with engine.connect() as conn:
        docs = conn.execute(text("""
            SELECT d.id FROM documents d
            WHERE d.project_id = :pid
            AND d.doc_type IS NOT NULL
            AND d.id NOT IN (
                SELECT DISTINCT document_id FROM analysis WHERE analysis_type = 'extraction'
            )
        """), {"pid": project_id}).fetchall()
    for doc in docs:
        try:
            result = extract_document(doc.id, project_id)
            if result:
                print(f"  {doc.id}: extracted")
            else:
                print(f"  {doc.id}: skipped (info missing)")
        except Exception as e:
            print(f"  {doc.id}: ERROR {e}")
        time.sleep(4)
    print(f"Done. Processed {len(docs)} docs.")