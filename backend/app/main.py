from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import asyncio
import logging
from app.api import auth, chat, graph
from app.db.search_indexes import ensure_search_indexes
from app.services.retrieval_service import warmup_embedding_model


app = FastAPI(title="CTU GraphRAG Assistant API")

app.include_router(auth.router, prefix="/admin")
app.include_router(chat.router)
app.include_router(graph.router, prefix="/graph")

# Giữ nguyên cấu trúc CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"], 
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup_event():
    try:
        await asyncio.to_thread(ensure_search_indexes)
    except Exception:
        logging.getLogger(__name__).warning("Không thể khởi tạo chỉ mục truy xuất Neo4j", exc_info=True)

    try:
        await asyncio.to_thread(warmup_embedding_model)
        print("[Startup] BGE embedding model warmed up")
    except Exception as e:
        print(f"[Startup] Embedding warmup skipped: {e}")

    await graph.start_ingestion_worker()


@app.on_event("shutdown")
async def shutdown_event():
    await graph.stop_ingestion_worker()

@app.get("/")
def root():
    return {"msg": "API running"}







