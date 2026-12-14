import csv
import atexit

from qdrant_client import QdrantClient
from sentence_transformers import SentenceTransformer

from config import CHUNKS, QDRANT_PATH, QUERY_PREFIX, VARIANTS
from evals.retrieval_eval import chunk_texts, dense_hits, make_scorer

VARIANT = VARIANTS["arctic_haiku_cohere"]
SEARCH_TOP = 10
SNIPPET_CHARS = 300

_state = {}


def load_state() -> dict:
    if not _state:
        _state["model"] = SentenceTransformer(VARIANT["model"])
        _state["client"] = QdrantClient(path=str(QDRANT_PATH))
        atexit.register(_state["client"].close)
        _state["texts"] = chunk_texts(VARIANT)
        _state["score"], _ = make_scorer(VARIANT)
        with open(CHUNKS, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        _state["stories"] = {r["chunk_id"]: r["story_id"] for r in rows}
        _state["raw"] = {r["chunk_id"]: r["text"] for r in rows}
    return _state


def search_comments(query: str, top: int = SEARCH_TOP) -> str:
    state = load_state()
    vec = state["model"].encode(QUERY_PREFIX + query, normalize_embeddings=True)
    hits = dense_hits(state["client"], VARIANT["collection"], vec)
    ids = [str(h.id) for h in hits]
    docs = [state["texts"][i] for i in ids]
    scores = state["score"](query, docs)
    ranked = sorted(zip(ids, scores), key=lambda pair: pair[1], reverse=True)[:top]

    lines = [f"top {len(ranked)} comments by meaning for {query!r}, most relevant first"]
    for comment_id, score in ranked:
        story = state["stories"][comment_id]
        text = state["raw"][comment_id].replace("\n", " ")
        if len(text) > SNIPPET_CHARS:
            text = text[:SNIPPET_CHARS] + " ..."
        lines.append(f"{story}.txt [{comment_id}] score={score:.2f} {text}")
    return "\n".join(lines)