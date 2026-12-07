"""
Runtime settings, read from environment variables with `.env` files as fallback.

The online evaluation starts `main.py` without our shell profile, so credentials
and paths can also live in a `.env` file (never committed, see .gitignore).
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

# Directory that contains the `agent` package: the repo root during development,
# `additional_files/` inside a submission folder.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

NUVOLOS_GRAPH_PATH = "/space_mounts/atai-hs26/dataset/graph.nt"
NUVOLOS_MODEL_CACHE = "/files/hf_cache"  # persistent storage, so the model is downloaded only once
NUVOLOS_STORE = "/files/kg_store"  # outside the submission folder, which may hold at most 100 MB
DEFAULT_HOST = "https://speakeasy.ifi.uzh.ch"


def parse_dotenv(text: str) -> dict:
    """Parses KEY=VALUE lines; accepts `export`, comments and quoted values."""
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def dotenv_candidates() -> list:
    # cwd, the project root, and the submission folder that holds additional_files/
    return [Path.cwd() / ".env", PROJECT_ROOT / ".env", PROJECT_ROOT.parent / ".env"]


def load_dotenv(paths: Optional[Iterable[Path]] = None) -> None:
    """Fills missing environment variables from .env files; real env vars win."""
    for path in paths if paths is not None else dotenv_candidates():
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            continue
        for key, value in parse_dotenv(text).items():
            os.environ.setdefault(key, value)


def _default_store_path() -> str:
    return NUVOLOS_STORE if Path("/files").is_dir() else str(PROJECT_ROOT / "kg_store")


def _default_graph_path() -> str:
    local = PROJECT_ROOT / "dataset" / "graph.nt"
    return str(local) if local.exists() else NUVOLOS_GRAPH_PATH


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _bool_env(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in ("1", "true", "yes", "on")


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    host: str
    username: Optional[str]
    password: Optional[str]
    graph_path: str
    store_path: str
    workers: int  # concurrent answer computations
    reply_timeout_s: float  # max time before the user gets a fallback reply
    query_timeout_s: float  # max time for a single SPARQL query
    max_fetch_rows: int  # rows materialised per query before truncating
    log_dir: str
    heartbeat_s: float
    llm_model: str  # Hugging Face model id
    llm_4bit: bool  # 4-bit loading for small GPUs (local 6 GB card); off on Nuvolos (fp16)
    rephrase_answers: bool  # LLM rephrasing of graph answers; off (default) saves one LLM call per answer
    llm_max_batch: int  # LLM calls generated together; lower on small GPUs
    ratings_path: str  # average user rating per movie (Stage 4), next to the graph
    ai_safety_db_dsn: str  # Postgres DSN for the pgvector store; "" = not provisioned
    ai_safety_embed_model: str  # Hugging Face embedding model id (chunks and questions)
    ai_safety_embed_revision: str  # pinned model revision; "" = latest
    ai_safety_top_k: int  # final chunk count after the BM25 re-rank
    ai_safety_bar: float  # cascade: the accepted similarity level at the start
    ai_safety_bar_step: float  # cascade: the bar's decrease per level
    ai_safety_floor: float  # cascade: chunk gate and hard stop
    ai_safety_budget: float  # cascade: accumulated similarity target
    ai_safety_candidates: int  # ANN candidates fetched per source and query
    ai_safety_script_bar: float  # script chunks are corollary only: very high bar
    ai_safety_script_cap: int  # at most this many script chunks
    ai_safety_hnsw_m: int  # pgvector HNSW: connections per layer (vector database lane)
    ai_safety_hnsw_ef_construction: int  # pgvector HNSW: build-time search width (vector database lane)
    ai_safety_hnsw_ef_search: int  # pgvector HNSW: query-time search width (vector database lane)


def load_settings() -> Settings:
    load_dotenv()
    if Path("/files").is_dir():  # on Nuvolos; must be set before transformers is imported
        os.environ.setdefault("HF_HOME", NUVOLOS_MODEL_CACHE)
    graph_path = os.environ.get("GRAPH_PATH") or _default_graph_path()
    return Settings(
        host=os.environ.get("SPEAKEASY_HOST", DEFAULT_HOST),
        username=os.environ.get("BOT_USERNAME"),
        password=os.environ.get("BOT_PASSWORD"),
        graph_path=graph_path,
        store_path=os.environ.get("KG_STORE_PATH") or _default_store_path(),
        workers=max(1, _int_env("AGENT_WORKERS", 8)),
        reply_timeout_s=_float_env("REPLY_TIMEOUT_S", 25.0),
        query_timeout_s=_float_env("QUERY_TIMEOUT_S", 20.0),
        max_fetch_rows=max(1, _int_env("MAX_FETCH_ROWS", 10_000)),
        log_dir=os.environ.get("LOG_DIR") or str(PROJECT_ROOT / "logs"),
        heartbeat_s=_float_env("HEARTBEAT_S", 300.0),
        llm_model=os.environ.get("LLM_MODEL", "Qwen/Qwen3-4B-Instruct-2507"),  # "" = no LLM (Stage 2 agent)
        llm_4bit=_bool_env("LLM_4BIT", False),
        rephrase_answers=_bool_env("REPHRASE", False),
        llm_max_batch=max(1, _int_env("LLM_MAX_BATCH", 8)),
        ratings_path=os.environ.get("RATINGS_PATH") or str(Path(graph_path).parent / "item_ratings.csv"),
        ai_safety_db_dsn=os.environ.get("AI_SAFETY_DB_DSN", ""),
        ai_safety_embed_model=os.environ.get("AI_SAFETY_EMBED_MODEL", "BAAI/bge-small-en-v1.5"),
        ai_safety_embed_revision=os.environ.get("AI_SAFETY_EMBED_REVISION", ""),
        ai_safety_top_k=max(1, _int_env("AI_SAFETY_TOP_K", 8)),
        ai_safety_bar=_float_env("AI_SAFETY_BAR", 0.70),
        ai_safety_bar_step=_float_env("AI_SAFETY_BAR_STEP", 0.10),
        ai_safety_floor=_float_env("AI_SAFETY_FLOOR", 0.10),
        ai_safety_budget=_float_env("AI_SAFETY_BUDGET", 1.5),
        ai_safety_candidates=max(1, _int_env("AI_SAFETY_CANDIDATES", 24)),
        ai_safety_script_bar=_float_env("AI_SAFETY_SCRIPT_BAR", 0.70),
        ai_safety_script_cap=max(0, _int_env("AI_SAFETY_SCRIPT_CAP", 2)),
        ai_safety_hnsw_m=max(2, _int_env("AI_SAFETY_HNSW_M", 16)),
        ai_safety_hnsw_ef_construction=max(1, _int_env("AI_SAFETY_HNSW_EF_CONSTRUCTION", 64)),
        ai_safety_hnsw_ef_search=max(1, _int_env("AI_SAFETY_HNSW_EF_SEARCH", 40)),
    )
