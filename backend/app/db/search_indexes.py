from neo4j import Query

from app.db.neo4j import get_driver


FULLTEXT_INDEX_QUERIES = (
    "CREATE FULLTEXT INDEX hocphan_names_fulltext IF NOT EXISTS "
    "FOR (n:HocPhan) ON EACH [n.ten, n.ten_hp, n.ten_hoc_phan, n.ma_hp, n.ma_hoc_phan, n.id]",
    "CREATE FULLTEXT INDEX nganh_names_fulltext IF NOT EXISTS "
    "FOR (n:Nganh) ON EACH [n.ten_nganh_vi, n.ten_nganh_en, n.bi_danh, n.id]",
    "CREATE FULLTEXT INDEX khoikienthuc_fulltext IF NOT EXISTS "
    "FOR (n:KhoiKienThuc) ON EACH [n.ten, n.ten_khoi, n.id]",
)

VECTOR_INDEX_QUERY = """
    CREATE VECTOR INDEX global_knowledge_index IF NOT EXISTS
    FOR (n:Entity) ON (n.embedding)
    OPTIONS {indexConfig: {
        `vector.dimensions`: 1024,
        `vector.similarity_function`: 'cosine'
    }}
"""


def ensure_search_indexes() -> None:
    with get_driver().session(connection_acquisition_timeout=5) as session:
        for query in (*FULLTEXT_INDEX_QUERIES, VECTOR_INDEX_QUERY):
            session.run(Query(query, timeout=5)).consume()
