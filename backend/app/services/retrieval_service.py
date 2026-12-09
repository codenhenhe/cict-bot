import asyncio
import logging
import os
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from neo4j import READ_ACCESS

from app.db.neo4j import get_driver
from app.scripts.Embedding import EmbeddingModel
from app.services.cypher_templates import TEMPLATE_HANDLERS, execute_fast_path
from app.services.entity_linker import link_entities

logger = logging.getLogger("app.retrieval")

_embed_model: EmbeddingModel | None = None
_embed_model_lock = threading.Lock()
_default_model_cache = Path(__file__).resolve().parents[3] / "my_model_weights" / "bge_m3"


def _get_embed_model() -> EmbeddingModel:
    global _embed_model
    with _embed_model_lock:
        if _embed_model is None:
            _embed_model = EmbeddingModel(
                model_name=os.getenv("EMBEDDING_MODEL_NAME", "BAAI/bge-m3"),
                cache_folder=os.getenv("EMBEDDING_CACHE_FOLDER") or str(_default_model_cache),
                device=os.getenv("EMBEDDING_DEVICE") or "cpu",
            )
        return _embed_model


@lru_cache(maxsize=128)
def _embed_query(question: str) -> list[float]:
    vectors = _get_embed_model().get_embedding_batch([question])
    return vectors[0] if vectors else []


def _execute_query_with_params(cypher: str, params: dict) -> list[dict]:
    with get_driver().session(default_access_mode=READ_ACCESS) as session:
        return session.run(cypher, **params).data()


async def _get_vector_context(question: str) -> str:
    vector = await asyncio.to_thread(_embed_query, question)
    if not vector:
        return ""

    rows = await asyncio.to_thread(
        _execute_query_with_params,
        """
        CALL db.index.vector.queryNodes('global_knowledge_index', $top_k, $vector)
        YIELD node, score
        WHERE score >= $min_score
        CALL {
            WITH node
            MATCH path = (node)-[*1..2]-(neighbor)
            WHERE neighbor <> node
              AND none(n IN nodes(path) WHERE n:SourceDocument)
            WITH path, length(path) AS hops, elementId(neighbor) AS neighbor_id,
                 size([r IN relationships(path) WHERE type(r) IN $priority_relationships]) AS relevance
            ORDER BY relevance DESC, hops, neighbor_id
            LIMIT $paths_per_anchor
            RETURN collect({
                nodes: [n IN nodes(path) | left(coalesce(
                    n.ten_hp, n.ten_hoc_phan, n.ten_nganh_vi, n.tieu_de,
                    n.ten, n.noi_dung, n.text, n.id, ''), 220)],
                edges: [r IN relationships(path) | type(r)],
                outgoing: [i IN range(0, length(path) - 1) |
                    startNode(relationships(path)[i]) = nodes(path)[i]]
            }) AS paths
        }
        RETURN left(coalesce(node.text, node.noi_dung, node.ten_hp, node.ten_hoc_phan,
                            node.ten, node.ten_nganh_vi, node.tieu_de, ''), 1800) AS txt,
               head([label IN labels(node) WHERE label <> 'Entity']) AS label,
               paths
        ORDER BY score DESC, elementId(node)
        """,
        {
            "top_k": 4, "min_score": 0.60, "vector": vector, "paths_per_anchor": 7,
            "priority_relationships": ["YEU_CAU_TIEN_QUYET", "CO_THE_SONG_HANH", "CO_KHOAN", "CO_DIEM",
                                       "co_khoan", "co_diem"],
        },
    )
    lines = []
    for row in rows:
        if row["txt"].strip():
            lines.append(f"- [{row['label'] or 'Entity'}] {row['txt'].strip()}")
        for path in row["paths"]:
            chain = path["nodes"][0]
            for edge, outgoing, name in zip(path["edges"], path["outgoing"], path["nodes"][1:]):
                arrow = f" -[{edge}]-> " if outgoing else f" <-[{edge}]- "
                chain += arrow + name
            lines.append(f"  - {chain}")
    return "\n".join(lines)


@dataclass(frozen=True)
class RetrievedContext:
    text: str
    from_template: bool = False


async def retrieve_chat_context(
    question: str,
    intent: str | None = None,
    slots: dict[str, Any] | None = None,
) -> RetrievedContext:
    """Ưu tiên mẫu truy vấn cố định, sau đó tìm ngữ cảnh bằng vector và đồ thị."""
    if intent in TEMPLATE_HANDLERS:
        try:
            linked = await asyncio.to_thread(link_entities, slots or {}, embed_query=_embed_query)
            context = await asyncio.to_thread(execute_fast_path, intent, linked)
            if context.strip():
                logger.info("[retrieval] source=fast_path intent=%s", intent)
                return RetrievedContext(context.strip(), from_template=True)
        except Exception:
            logger.exception("[retrieval] Fast Path thất bại cho intent=%s", intent)

    try:
        context = await _get_vector_context(question)
        if context.strip():
            logger.info("[retrieval] source=vector intent=%s", intent)
            return RetrievedContext("DỮ LIỆU THAM KHẢO (Vector Search + Subgraph 1–2 hop):\n" + context.strip())
    except Exception:
        logger.exception("[retrieval] Vector Search thất bại")
    return RetrievedContext("")


async def retrieve_graph_context(
    question: str, intent: str | None = None, slots: dict[str, Any] | None = None,
) -> str:
    return (await retrieve_chat_context(question, intent, slots)).text


def warmup_embedding_model() -> None:
    try:
        _embed_query("warmup_query_ctu")
    except Exception:
        logger.exception("[retrieval] Không thể khởi động embedding model")
