import spacy
from langdetect import detect
from pipeline.db import engine
from sqlalchemy import text

nlp_en = spacy.load("en_core_web_lg")
nlp_es = spacy.load("es_core_news_lg")

ENTITY_TYPES = {"ORG", "PERSON", "GPE"}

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