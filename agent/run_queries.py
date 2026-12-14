import csv
import sys
from pathlib import Path

from agent.grep_agent import run_agent


QUERIES = Path("data/queries.csv")
QRELS = Path("data/qrels.csv")
BASELINE_RUN = Path("data/runs/arctic_haiku_cohere.csv")
RUN_PATH = Path("data/runs/grep_rag_agent_10.csv")
EMPTY_PATH = Path("data/runs/grep_rag_agent_10_empty.txt")


def load_queries() -> dict:
    with QUERIES.open(encoding="utf-8") as f:
        return {row["query_id"]: row for row in csv.DictReader(f)}


def load_qrels() -> tuple[dict, dict]:
    relevant = {}
    labeled = {}
    with QRELS.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            comment_id = int(row["comment_id"])
            labeled.setdefault(row["query_id"], set()).add(comment_id)
            if row["label"] == "2":
                relevant.setdefault(row["query_id"], set()).add(comment_id)
    return relevant, labeled


def load_run(path: Path) -> dict:
    pairs = {}
    if not path.exists():
        return pairs
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            pairs.setdefault(row["query_id"], []).append((int(row["rank"]), int(row["comment_id"])))
    return {qid: [cid for _, cid in sorted(items)] for qid, items in pairs.items()}


def load_empty() -> set:
    if not EMPTY_PATH.exists():
        return set()
    return set(EMPTY_PATH.read_text(encoding="utf-8").split())


def mark_empty(query_id: str) -> None:
    with EMPTY_PATH.open("a", encoding="utf-8") as f:
        f.write(query_id + "\n")


def recall_at(ids: list, relevant: set, k: int) -> float:
    if not relevant:
        return 0.0
    return len(set(ids[:k]) & relevant) / len(relevant)


def append_run(query_id: str, ids: list) -> None:
    new_file = not RUN_PATH.exists()
    with RUN_PATH.open("a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if new_file:
            writer.writerow(["query_id", "rank", "comment_id", "score"])
        for rank, comment_id in enumerate(ids, start=1):
            writer.writerow([query_id, rank, comment_id, f"{1 / rank:.4f}"])


if __name__ == "__main__":
    queries = load_queries()
    relevant, labeled = load_qrels()
    baseline = load_run(BASELINE_RUN)
    done = load_run(RUN_PATH)
    empty = load_empty()
    qids = sys.argv[1:] or [qid for qid, row in queries.items() if row["type"] == "pointed"]
    for qid in qids:
        if qid in done or qid in empty:
            ids = done.get(qid, [])
            print(f"=== {qid}: cached")
        else:
            print(f"=== {qid}: {queries[qid]['query']}")
            ids = run_agent(queries[qid]["query"], qid)
            if ids:
                append_run(qid, ids)
            else:
                mark_empty(qid)
        rel = relevant.get(qid, set())
        unlabeled = len(set(ids) - labeled.get(qid, set()))
        print(
            f"{qid}: relevant={len(rel)} | agent R@10={recall_at(ids, rel, 10):.2f} "
            f"R@20={recall_at(ids, rel, 20):.2f} unlabeled={unlabeled}/{len(ids)} | "
            f"cohere R@10={recall_at(baseline.get(qid, []), rel, 10):.2f}"
        )