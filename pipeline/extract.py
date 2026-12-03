import spacy
from langdetect import detect
from pipeline.db import engine
from sqlalchemy import text

nlp_en = spacy.load("en_core_web_lg")
nlp_es = spacy.load("es_core_news_lg")

ENTITY_TYPES = {"ORG", "PERSON", "GPE"}

DOC_TYPE_KEYWORDS = {
    "contrato": "Contract", "convenio": "Agreement",
    "informe": "Report", "resolución": "Resolution",
    "decreto": "Decree", "factura": "Invoice",
    "carta": "Letter", "acta": "Minutes",
    "ley": "Law", "contract": "Contract",
    "agreement": "Agreement", "report": "Report",
    "invoice": "Invoice", "filing": "Filing",
    "prospectus": "Prospectus", "announcement": "Announcement",
}

def detect_doc_type(doc_id):
    with engine.connect() as conn:
        pages = conn.execute(text(
            "SELECT text FROM pages WHERE document_id = :doc_id ORDER BY page_number LIMIT 2"
        ), {"doc_id": doc_id}).fetchall()
    combined = " ".join(p.text for p in pages).lower()
    for keyword, doc_type in DOC_TYPE_KEYWORDS.items():
        if keyword in combined:
            return doc_type
    return None

def pick_model(text_sample):
    try:
        lang = detect(text_sample[:500])
        return nlp_es if lang == "es" else nlp_en
    except:
        return nlp_en

def extract_entities(doc_id):
    with engine.connect() as conn:
        pages = conn.execute(
            text("SELECT page_number, text FROM pages WHERE document_id = :doc_id ORDER BY page_number"),
            {"doc_id": doc_id}
        ).fetchall()

        for page in pages:
            nlp = pick_model(page.text)
            doc = nlp(page.text)
            for ent in doc.ents:
                if ent.label_ in ENTITY_TYPES:
                    conn.execute(
                        text("""
                            INSERT INTO entities (document_id, page_number, entity_type, value, start_char, end_char)
                            VALUES (:doc_id, :page, :type, :value, :start, :end)
                        """),
                        {"doc_id": doc_id, "page": page.page_number, "type": ent.label_,
                         "value": ent.text, "start": ent.start_char, "end": ent.end_char}
                    )
        conn.commit()

def extract_all():
    with engine.connect() as conn:
        docs = conn.execute(text("""
            SELECT DISTINCT d.id FROM documents d
            WHERE d.id NOT IN (SELECT DISTINCT document_id FROM entities)
        """)).fetchall()
    for doc in docs:
        print(f"Extracting entities from doc {doc.id}")
        extract_entities(doc.id)

def label_document(doc_id, project_id):
    with engine.begin() as conn:
        orgs = conn.execute(text(
            "SELECT name, aliases FROM tracked_orgs WHERE project_id = :pid"
        ), {"pid": project_id}).fetchall()

        entities = conn.execute(text(
            "SELECT LOWER(value) as val FROM entities WHERE document_id = :doc_id AND entity_type = 'ORG'"
        ), {"doc_id": doc_id}).fetchall()
        entity_vals = [e.val for e in entities]

        best_org, best_count = None, 0
        for org in orgs:
            count = sum(1 for v in entity_vals if v in [a.lower() for a in org.aliases])
            if count > best_count:
                best_count = count
                best_org = org.name

        doc_type = detect_doc_type(doc_id)
        conn.execute(text(
            "UPDATE documents SET company = :company, doc_type = :doc_type WHERE id = :doc_id"
        ), {"company": best_org, "doc_type": doc_type, "doc_id": doc_id})

def label_all(project_id):
    with engine.connect() as conn:
        docs = conn.execute(text(
            "SELECT id FROM documents WHERE project_id = :pid"
        ), {"pid": project_id}).fetchall()
    for doc in docs:
        label_document(doc.id, project_id)