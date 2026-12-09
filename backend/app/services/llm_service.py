import httpx
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, TypeVar

from dotenv import load_dotenv
from pydantic import BaseModel


def _load_env_files() -> None:
    # Load backend and repo-level env files to support both dev run locations.
    backend_root = Path(__file__).resolve().parents[2]
    repo_root = backend_root.parent
    load_dotenv(backend_root / ".env", override=False)
    load_dotenv(repo_root / ".env", override=False)


def _get_env(*keys: str, default: str) -> str:
    for key in keys:
        value = os.getenv(key)
        if value:
            return value
    return default

_load_env_files()

OLLAMA_BASE_URL = _get_env("OLLAMA_BASE_URL", "OLLAMA_HOST", default="http://localhost:11434").rstrip("/")
OLLAMA_GENERATE_URL = os.getenv("OLLAMA_GENERATE_URL", f"{OLLAMA_BASE_URL}/api/generate")
OLLAMA_CHAT_URL = os.getenv("OLLAMA_CHAT_URL", f"{OLLAMA_BASE_URL}/api/chat")
DEFAULT_TIMEOUT_SECONDS = int(os.getenv("OLLAMA_TIMEOUT_SECONDS", "180"))
MODEL_3B = os.getenv("OLLAMA_MODEL_3B", "qwen3:4b-instruct")
INGEST_MODEL = os.getenv("OLLAMA_INGEST_MODEL", "qwen3:4b-instruct")
MODEL_7B = os.getenv("OLLAMA_MODEL_7B", "qwen3:4b-instruct")


def _extract_json_object(text: str) -> Dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        return {}

    # Try parse raw content first.
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except Exception:
        pass

    # Try parse fenced code or inline JSON object.
    match = re.search(r"\{[\s\S]*\}", raw)
    if not match:
        return {}

    try:
        data = json.loads(match.group(0))
        if isinstance(data, dict):
            return data
    except Exception:
        return {}

    return {}


async def call_model(
    model: str, prompt: str, temperature: float = 0.3, *, response_schema: Dict[str, Any] | None = None
):
    options = {"temperature": temperature, "top_p": 0.9, "top_k": 40}
    response_format = {"format": response_schema, "think": False} if response_schema is not None else {}
    async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS) as client:
        try:
            # Preferred endpoint for prompt-style calls.
            res = await client.post(
                OLLAMA_GENERATE_URL,
                json={
                    "model": model,
                    "prompt": prompt,
                    "stream": False,
                    "options": options,
                    **response_format,
                },
            )
            if res.status_code == 404:
                raise httpx.HTTPStatusError("Generate endpoint not found", request=res.request, response=res)
            res.raise_for_status()
            payload = res.json()
            if "response" not in payload:
                raise RuntimeError(f"Invalid Ollama response: {payload}")
            return payload["response"]
        except httpx.HTTPStatusError as e:
            # Fallback for runtimes exposing /api/chat but not /api/generate.
            if e.response is not None and e.response.status_code == 404:
                chat_res = await client.post(
                    OLLAMA_CHAT_URL,
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "stream": False,
                        "options": options,
                        **response_format,
                    },
                )
                chat_res.raise_for_status()
                chat_payload = chat_res.json()
                content = (chat_payload.get("message", {}) or {}).get("content")
                if not content:
                    raise RuntimeError(f"Invalid Ollama chat response: {chat_payload}")
                return content
            raise


async def call_model_json(model: str, prompt: str) -> Dict[str, Any]:
    text = await call_model(model, prompt, temperature=0.3)
    return _extract_json_object(text)


async def call_model_3b(
    prompt: str, temperature: float = 0.3, *, response_schema: Dict[str, Any] | None = None,
):
    return await call_model(MODEL_3B, prompt, temperature=temperature, response_schema=response_schema)


async def call_model_7b(prompt: str, temperature: float = 0.3):
    return await call_model(MODEL_7B, prompt, temperature=temperature)


async def call_model_3b_json(prompt: str) -> Dict[str, Any]:
    return await call_model_json(MODEL_3B, prompt)

Response = TypeVar("Response", bound=BaseModel)


async def call_ingestion_model(prompt: str, response_type: type[Response]) -> Response:
    response = await call_model(
        INGEST_MODEL, prompt, temperature=0.0, response_schema=response_type.model_json_schema()
    )
    return response_type.model_validate_json(response)
