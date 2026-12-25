"""Retrieval quality eval harness.

Run against the live SQLite + Chroma data:

    .venv/bin/python -m tests.eval_retrieval
    .venv/bin/python -m tests.eval_retrieval --no-rerank
    .venv/bin/python -m tests.eval_retrieval --top-k 10
    .venv/bin/python -m tests.eval_retrieval --questions local/q1_3_r1/eval_questions_r1.json --notebook-id 7

Reads ``tests/eval_questions.json`` by default (``--questions`` points at another
set with the same shape, e.g. the Q1-3 R1 set kept under ``local/``; ``--notebook-id``
overrides the file's ``notebook_id``), calls the
real ``retrieve()`` for each question against the configured notebook, then
prints per-question hits and overall recall@k + MRR.

A "hit" means at least one of the top-k retrieved chunks
  (a) comes from ``expected_filename`` AND
  (b) contains at least ONE substring listed in ``expected_substrings``.

When the same answer also lives in other files, a question may add the optional
``also_accept``: a list of ``{"filename": ..., "expected_substrings": [...]}``.
A chunk matching any one of those items counts as a hit too; each item's
substrings apply only to its own file. The report names the file whenever the
first hit is not in ``expected_filename``. Questions without the field are scored
on ``expected_filename`` alone.

ANY-of semantics keeps the eval fair across chunk sizes — smaller chunks
correctly hold less context per chunk, so requiring ALL substrings would
penalise good small-chunk retrieval rather than measuring it.

Skips when no embedding model is configured. API keys are optional for local
OpenAI-compatible services, and a chat model is optional: without one the
harness measures the production single-query / hybrid-order fallback path.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = Path(__file__).parent / "eval_questions.json"


def _contains_any(chunk: dict, filename: str, substrings: list[str]) -> bool:
    text = chunk.get("text", "")
    return chunk.get("filename") == filename and any(sub in text for sub in substrings)


def chunk_matches(
    chunk: dict,
    expected_filename: str,
    expected_substrings: list[str],
    also_accept: list[dict] | None = None,
) -> bool:
    """A chunk hits iff it is from an accepted file AND contains one of THAT file's substrings.

    ``also_accept`` lists other files holding the same answer, each with its own
    substrings. ANY-of (not all-of) keeps the eval chunk-size-agnostic — see
    module docstring.
    """
    return _contains_any(chunk, expected_filename, expected_substrings) or any(
        _contains_any(chunk, item["filename"], item["expected_substrings"]) for item in also_accept or []
    )


def first_hit_rank(
    retrieved: list[dict],
    expected_filename: str,
    expected_substrings: list[str],
    also_accept: list[dict] | None = None,
) -> int | None:
    """1-based rank of the first chunk that hits, or None."""
    return next(
        (
            rank
            for rank, chunk in enumerate(retrieved, start=1)
            if chunk_matches(chunk, expected_filename, expected_substrings, also_accept)
        ),
        None,
    )


def reciprocal_rank(
    retrieved: list[dict],
    expected_filename: str,
    expected_substrings: list[str],
    also_accept: list[dict] | None = None,
) -> float:
    rank = first_hit_rank(retrieved, expected_filename, expected_substrings, also_accept)
    return 1.0 / rank if rank else 0.0


async def run(
    top_k: int,
    disable_rerank: bool,
    questions_path: Path = FIXTURES,
    notebook_id_override: int | None = None,
) -> int:
    from app.db import connect, load_llm_settings
    from app.main import retrieve

    with connect() as conn:
        settings = load_llm_settings(conn) or {}

    if not settings.get("embedding_model"):
        print("Embedding model not configured — skipping eval.")
        return 1

    chat_model_configured = bool(settings.get("chat_model"))
    if disable_rerank:
        # Strip chat model so rewrite/rerank both fall back to no-LLM paths.
        settings = {**settings, "chat_model": ""}

    fixtures = json.loads(questions_path.read_text(encoding="utf-8"))
    notebook_id = notebook_id_override if notebook_id_override is not None else fixtures["notebook_id"]
    questions = fixtures["questions"]

    with connect() as conn:
        notebook = conn.execute("SELECT * FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
        if notebook is None:
            print(f"Notebook id={notebook_id} not found in this database. Edit {questions_path.name} or pass --notebook-id.")
            return 2
        user_id = notebook["user_id"]
        source_ids = [
            row["id"]
            for row in conn.execute(
                "SELECT id FROM sources WHERE notebook_id = ? AND status = 'indexed'",
                (notebook_id,),
            ).fetchall()
        ]

    if not source_ids:
        print(f"Notebook id={notebook_id} has no indexed sources.")
        return 3

    print(f"Running {len(questions)} questions against notebook id={notebook_id} ({len(source_ids)} indexed sources)")
    if disable_rerank:
        chat_path = "off (--no-rerank; query rewrite also disabled)"
    elif chat_model_configured:
        chat_path = "on"
    else:
        chat_path = "off (chat model not configured; production fallback)"
    print(f"top_k={top_k}, chat rewrite/rerank={chat_path}")
    print("=" * 80)

    hits = 0
    rr_sum = 0.0
    rows = []
    for q in questions:
        retrieved = await retrieve(
            q["q"], None, settings, history=[], user_id=user_id, source_ids=source_ids,
        )
        # retrieve() already caps at 6 (rerank limit); for top_k > 6 we can
        # only score what came back. Note the truncation in the report.
        top = retrieved[:top_k]
        hit_rank = first_hit_rank(
            top, q["expected_filename"], q["expected_substrings"], q.get("also_accept"),
        )
        hit_file = top[hit_rank - 1]["filename"] if hit_rank else None
        rr = (1.0 / hit_rank) if hit_rank else 0.0
        if hit_rank:
            hits += 1
        rr_sum += rr
        rows.append({
            "q": q["q"][:48],
            "expected": q["expected_filename"][:32],
            "hit_rank": hit_rank,
            "rr": rr,
            "other_file": hit_file if hit_file != q["expected_filename"] else None,
        })

    print()
    print(f"{'Hit @':>5}  {'1/r':>5}  Question / expected file")
    print("-" * 80)
    for r in rows:
        rank_str = str(r["hit_rank"]) if r["hit_rank"] else "—"
        print(f"{rank_str:>5}  {r['rr']:>5.2f}  {r['q']}")
        print(f"{' ':>5}  {' ':>5}  └── expected: {r['expected']}")
        if r["other_file"]:
            print(f"{' ':>5}  {' ':>5}      hit via also_accept: {r['other_file']}")

    n = len(questions)
    recall_at_k = hits / n
    mrr = rr_sum / n
    print()
    print("=" * 80)
    print(f"Recall@{top_k}: {recall_at_k:.1%} ({hits}/{n})")
    print(f"MRR:        {mrr:.3f}")
    if any(q.get("also_accept") for q in questions):
        other_hits = sum(1 for r in rows if r["other_file"])
        print(f"Hits by file: {hits - other_hits} primary, {other_hits} also_accept")
    print("=" * 80)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top-k", type=int, default=5, help="rank cutoff for hit/MRR (default: 5)")
    parser.add_argument(
        "--no-rerank",
        action="store_true",
        help="disable query rewrite and LLM rerank to measure the production hybrid fallback",
    )
    parser.add_argument(
        "--questions",
        type=Path,
        default=FIXTURES,
        help="question-set JSON (default: tests/eval_questions.json)",
    )
    parser.add_argument("--notebook-id", type=int, default=None, help="override the set's notebook_id")
    args = parser.parse_args()
    return asyncio.run(
        run(
            top_k=args.top_k,
            disable_rerank=args.no_rerank,
            questions_path=args.questions,
            notebook_id_override=args.notebook_id,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
