"""檢索評分程式的命中判斷：主要文件、`also_accept`，以及 `run` 的輸出。

不呼叫 embedding 或 LLM：`run` 的測試把 `retrieve` 換成固定的檢索結果。
"""
import asyncio
import json
import sqlite3
from contextlib import contextmanager

import pytest

from tests.eval_retrieval import chunk_matches, reciprocal_rank, run

PRIMARY = "us_label.pdf"
OTHER = "tw_label.pdf"
PRIMARY_SUBS = ["0.69 (0.52, 0.90)"]
ALSO = [
    {"filename": OTHER, "expected_substrings": ["死亡(%) | 92 (33%)", "風險比 0.69"]},
    {"filename": "tw_label.docx", "expected_substrings": ["92 (33%) | 85 (30%)"]},
]


def _chunk(filename: str, text: str) -> dict:
    return {"filename": filename, "text": text}


@pytest.mark.parametrize(
    ("chunk", "expected"),
    [
        (_chunk(PRIMARY, "HR 0.69 (0.52, 0.90)"), True),
        # 其他可接受的文件：符合該項任一條字串即可，清單的每一項都要看。
        (_chunk(OTHER, "風險比 0.69"), True),
        (_chunk("tw_label.docx", "92 (33%) | 85 (30%)"), True),
        # 檔名對但字串錯。
        (_chunk(OTHER, "不相關的段落"), False),
        # 字串只對自己的檔案有效，不能跨檔案混用。
        (_chunk(OTHER, "HR 0.69 (0.52, 0.90)"), False),
        (_chunk(PRIMARY, "風險比 0.69"), False),
        (_chunk("tw_label.docx", "風險比 0.69"), False),
        # 沒有列出的文件。
        (_chunk("unlisted.pdf", "HR 0.69 (0.52, 0.90) 風險比 0.69"), False),
    ],
)
def test_chunk_matches_with_also_accept(chunk, expected):
    assert chunk_matches(chunk, PRIMARY, PRIMARY_SUBS, ALSO) is expected


@pytest.mark.parametrize("extra", [(), (None,), ([],)])
def test_without_also_accept_only_the_primary_file_counts(extra):
    primary = _chunk(PRIMARY, "HR 0.69 (0.52, 0.90)")
    other = _chunk(OTHER, "HR 0.69 (0.52, 0.90)")

    assert chunk_matches(primary, PRIMARY, PRIMARY_SUBS, *extra) is True
    assert chunk_matches(other, PRIMARY, PRIMARY_SUBS, *extra) is False
    assert reciprocal_rank([other, primary], PRIMARY, PRIMARY_SUBS, *extra) == 0.5


def test_reciprocal_rank_uses_the_first_acceptable_chunk():
    retrieved = [
        _chunk(OTHER, "不相關的段落"),
        _chunk(OTHER, "風險比 0.69"),
        _chunk(PRIMARY, "HR 0.69 (0.52, 0.90)"),
    ]
    assert reciprocal_rank(retrieved, PRIMARY, PRIMARY_SUBS, ALSO) == 0.5
    assert reciprocal_rank(retrieved, PRIMARY, PRIMARY_SUBS) == pytest.approx(1 / 3)


def _run_eval(monkeypatch, tmp_path, questions: list[dict], results: dict[str, list[dict]]) -> int:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE notebooks (id INTEGER, user_id INTEGER);"
        "CREATE TABLE sources (id INTEGER, notebook_id INTEGER, status TEXT);"
        "INSERT INTO notebooks VALUES (1, 1);"
        "INSERT INTO sources VALUES (1, 1, 'indexed');"
    )

    @contextmanager
    def fake_connect():
        yield conn

    async def fake_retrieve(question, *args, **kwargs):
        return results[question]

    # 一定要在替換 app.db 之前載入 app.main：它會連帶載入各模組，而那些模組的
    # `from .db import connect` 若在替換期間才執行，會一直綁著假連線，汙染後面的測試。
    import app.main  # noqa: F401

    monkeypatch.setattr("app.db.connect", fake_connect)
    monkeypatch.setattr("app.db.load_llm_settings", lambda _conn: {"embedding_model": "fake"})
    monkeypatch.setattr("app.main.retrieve", fake_retrieve)
    path = tmp_path / "questions.json"
    path.write_text(json.dumps({"notebook_id": 1, "questions": questions}), encoding="utf-8")
    try:
        return asyncio.run(run(top_k=5, disable_rerank=False, questions_path=path))
    finally:
        conn.close()


def _question(q: str, **extra) -> dict:
    return {"q": q, "expected_filename": PRIMARY, "expected_substrings": PRIMARY_SUBS, **extra}


def test_run_scores_and_labels_other_acceptable_files(monkeypatch, tmp_path, capsys):
    primary = _chunk(PRIMARY, "HR 0.69 (0.52, 0.90)")
    other = _chunk(OTHER, "風險比 0.69")
    wrong = _chunk(OTHER, "HR 0.69 (0.52, 0.90)")
    code = _run_eval(
        monkeypatch,
        tmp_path,
        [_question("q-primary", also_accept=ALSO), _question("q-other", also_accept=ALSO),
         _question("q-miss", also_accept=ALSO)],
        {"q-primary": [primary, other], "q-other": [wrong, other, primary], "q-miss": [wrong]},
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "Recall@5: 66.7% (2/3)" in out
    assert "MRR:        0.500" in out
    assert "Hits by file: 1 primary, 1 also_accept" in out
    # 每題的標示：只有命中其他文件的那一題列出實際命中的檔名。
    assert out.count("hit via also_accept:") == 1
    assert f"hit via also_accept: {OTHER}" in out.split("q-other")[1].split("q-miss")[0]


def test_run_output_is_unchanged_without_also_accept(monkeypatch, tmp_path, capsys):
    primary = _chunk(PRIMARY, "HR 0.69 (0.52, 0.90)")
    other = _chunk(OTHER, "風險比 0.69")
    code = _run_eval(
        monkeypatch, tmp_path, [_question("q1"), _question("q2")],
        {"q1": [other, primary], "q2": [other]},
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "Recall@5: 50.0% (1/2)" in out
    assert "MRR:        0.250" in out
    assert "also_accept" not in out
