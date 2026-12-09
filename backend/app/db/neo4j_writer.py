import os
import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional

from neo4j import AsyncGraphDatabase

from app.db.search_indexes import FULLTEXT_INDEX_QUERIES, VECTOR_INDEX_QUERY
from app.schemas.ingestion import StagingGraphPayload

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BATCH_SIZE = 300


def _safe_ident(name: str, fallback: str = "Entity") -> str:
    cleaned = (name or "").strip()
    return cleaned if _IDENT_RE.match(cleaned) else fallback


def _chunked(items: List[Dict[str, Any]], size: int = _BATCH_SIZE) -> Iterable[List[Dict[str, Any]]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


class Neo4jWriter:
    """Async Neo4j writer with batch UNWIND, atomic transactions, and document provenance."""

    def __init__(
        self,
        uri: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ):
        self.uri = uri or os.getenv("NEO4J_URI", "bolt://localhost:7687")
        self.username = username or os.getenv("NEO4J_USERNAME", "neo4j")
        self.password = password or os.getenv("NEO4J_PASSWORD", "")
        if not self.password:
            raise RuntimeError("Missing NEO4J_PASSWORD in environment")
        self.driver = AsyncGraphDatabase.driver(self.uri, auth=(self.username, self.password))

    async def close(self) -> None:
        if self.driver:
            await self.driver.close()

    async def ensure_schema(self, labels: List[str]) -> None:
        async with self.driver.session() as session:
            await session.run(
                "CREATE CONSTRAINT unique_entity_id IF NOT EXISTS "
                "FOR (n:Entity) REQUIRE n.id IS UNIQUE"
            )
            await session.run(
                "CREATE CONSTRAINT unique_source_doc_id IF NOT EXISTS "
                "FOR (d:SourceDocument) REQUIRE d.doc_id IS UNIQUE"
            )
            for label in labels:
                safe_label = _safe_ident(label)
                await session.run(
                    f"CREATE CONSTRAINT unique_{safe_label.lower()}_id IF NOT EXISTS "
                    f"FOR (n:{safe_label}) REQUIRE n.id IS UNIQUE"
                )

            for query in (*FULLTEXT_INDEX_QUERIES, VECTOR_INDEX_QUERY):
                result = await session.run(query)
                await result.consume()

    async def _delete_document_tx(self, tx, doc_id: str) -> None:
        # Remove provenance links from this document and clean up orphaned entities
        await tx.run(
            """
            MATCH (d:SourceDocument {doc_id: $doc_id})<-[r:TRICH_XUAT_TU]-(n:Entity)
            DELETE r
            WITH n
            WHERE NOT (n)-[:TRICH_XUAT_TU]->(:SourceDocument)
            DETACH DELETE n
            """,
            doc_id=doc_id,
        )
        await tx.run("MATCH (d:SourceDocument {doc_id: $doc_id}) DETACH DELETE d", doc_id=doc_id)

    async def delete_document_subgraph(self, doc_id: str) -> None:
        async with self.driver.session() as session:
            async with await session.begin_transaction() as tx:
                await self._delete_document_tx(tx, doc_id)
                await tx.commit()

    async def commit_document_graph(
        self,
        payload: StagingGraphPayload,
        embeddings_by_node_id: Dict[str, List[float]],
        sha256: str,
    ) -> Dict[str, int]:
        nodes_by_label: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for node in payload.nodes:
            if not node.id:
                continue
            label = _safe_ident(node.label, "Entity")
            props = dict(node.properties or {})
            props.pop("id", None)
            props.pop("type", None)
            source_name = props.pop("ten_nguon", None)
            source_code = props.pop("ma_nguon", None)
            source_details = {}
            if label == "HocPhan":
                source_details = {
                    key: props[key] for key in (
                        "ten_hp", "so_tin_chi", "so_tiet_ly_thuyet", "so_tiet_thuc_hanh",
                        "noi_dung_tien_quyet", "noi_dung_song_hanh", "mo_ta",
                        "don_vi_giang_day", "trang_nguon", "trang_mo_ta", "yeu_cau_hoc_phan", "hoc_ky", "ghi_chu",
                    ) if key in props
                }
            if node.text:
                props["text"] = node.text
            emb = embeddings_by_node_id.get(node.id)
            if emb is not None:
                props["embedding"] = emb
            nodes_by_label[label].append({
                "id": node.id, "props": props, "source_name": source_name, "source_code": source_code,
                "source_details": source_details,
            })

        edges_by_type: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for edge in payload.edges:
            if not edge.source or not edge.target:
                continue
            rel_type = _safe_ident(edge.type, "RELATED_TO")
            edges_by_type[rel_type].append(
                {
                    "source": edge.source,
                    "target": edge.target,
                    "props": dict(edge.properties or {}),
                }
            )

        node_count = 0
        edge_count = 0

        async with self.driver.session() as session:
            async with await session.begin_transaction() as tx:
                # Replace any previous version of this document cleanly
                await self._delete_document_tx(tx, payload.doc_id)

                await tx.run(
                    """
                    MERGE (d:SourceDocument {doc_id: $doc_id})
                    SET d.filename = $filename,
                        d.category = $category,
                        d.sha256 = $sha256,
                        d.updated_at = datetime()
                    """,
                    doc_id=payload.doc_id,
                    filename=payload.filename,
                    category=payload.category,
                    sha256=sha256,
                )

                for label, rows in nodes_by_label.items():
                    cypher_nodes = f"""
                    UNWIND $rows AS row
                    MERGE (n:Entity {{id: row.id}})
                    SET n:{label}
                    SET n += row.props
                    WITH n, row
                    MATCH (d:SourceDocument {{doc_id: $doc_id}})
                    MERGE (n)-[source:TRICH_XUAT_TU]->(d)
                    SET source.ten_nguon = row.source_name,
                        source.ma_nguon = row.source_code
                    SET source += row.source_details
                    """
                    for batch in _chunked(rows):
                        await tx.run(cypher_nodes, rows=batch, doc_id=payload.doc_id)
                        node_count += len(batch)

                for rel_type, rows in edges_by_type.items():
                    cypher_edges = f"""
                    UNWIND $rows AS row
                    MATCH (a:Entity {{id: row.source}})
                    MATCH (b:Entity {{id: row.target}})
                    MERGE (a)-[r:{rel_type}]->(b)
                    SET r += row.props
                    """
                    for batch in _chunked(rows):
                        await tx.run(cypher_edges, rows=batch)
                        edge_count += len(batch)

                await tx.commit()

        return {"nodes": node_count, "edges": edge_count}
