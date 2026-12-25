"""A12 Phase 0：量測文件結構訊號覆蓋率與 chunk 跨章節比例 — 一次性、離線、唯讀。

回答 docs/ROADMAP.md A12 Phase 0 的兩個問題：

(a) 多少比例的文件帶可用結構訊號（層級由 `app/heading_detect.py` 判定；字級
    只當加分訊號另列）。2026-10-26 的數字是用本腳本當時自帶的寬鬆規則量的；
    2026-12-25 起改用正式偵測，前後數字不能直接相比。
(b) 用 `app/ingest.py` 現有的 `extract_sections` + `chunk_sections`（只呼叫、
    不修改）切出的 chunk，有多少比例跨越章節邊界。

不碰網路、資料庫、向量庫，也不引入新依賴（pypdf / pdfplumber / python-docx
都是既有依賴）。用法：

    PYTHONPATH=. .venv/bin/python -m tests.measure_heading_structure DIR_OR_FILE ...

「跨越」的判定：chunk 內某個標題出現在前面已有 >= STRADDLE_MIN_PREFIX 個
非空白字元之後，代表這個 chunk 同時含有上一節的內文與下一節的開頭。只在
有標題可比對的文件上計算；`none` 層的文件不列入 (b) 的分母。
"""
from __future__ import annotations

import argparse
import hashlib
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.heading_detect import detect_structure  # noqa: E402
from app.ingest import chunk_sections, extract_sections  # noqa: E402

STRADDLE_MIN_PREFIX = 30
TOC_CHUNK_HITS = 3
FONT_SAMPLE_PAGES = 20

_WS_RE = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS_RE.sub("", text)


def large_font_share(path: Path) -> float | None:
    """字級大於內文眾數 15% 的字元比例；只當加分訊號。"""
    if path.suffix.lower() != ".pdf":
        return None
    import pdfplumber

    sizes: Counter[float] = Counter()
    try:
        with pdfplumber.open(str(path)) as pdf:
            for page in pdf.pages[:FONT_SAMPLE_PAGES]:
                for char in page.chars:
                    if char.get("text", "").strip():
                        sizes[round(char["size"], 1)] += 1
    except Exception:
        return None
    if not sizes:
        return None
    body = sizes.most_common(1)[0][0]
    big = sum(n for size, n in sizes.items() if size > body * 1.15)
    return big / sum(sizes.values())


def straddling_chunks(chunks: list[tuple[str, str]], titles: list[str]) -> tuple[int, int]:
    """回傳 (跨章節 chunk 數, 目錄型 chunk 數)。

    含 >= TOC_CHUNK_HITS 個標題的 chunk 視為目錄頁本身（Phase 1 會標記不索引），
    不算跨章節，另列。
    """
    keys = {_norm(t) for t in titles if len(_norm(t)) >= 4}
    straddle = toc_like = 0
    for _, text in chunks:
        flat = _norm(text)
        hits = [flat.find(k) for k in keys]
        if sum(1 for h in hits if h >= 0) >= TOC_CHUNK_HITS:
            toc_like += 1
        elif any(h >= STRADDLE_MIN_PREFIX for h in hits):
            straddle += 1
    return straddle, toc_like


def measure(path: Path) -> dict:
    result = extract_sections(path)
    sections = result.sections
    structure = detect_structure(path, sections)
    tier, titles = structure.tier, [h.title for h in structure.detected_headings]
    chunks = chunk_sections(sections)
    straddle, toc_like = straddling_chunks(chunks, titles) if titles else (0, 0)
    return {
        "file": path.name,
        "tier": tier,
        "headings": len(titles),
        "font_share": large_font_share(path),
        "chunks": len(chunks),
        "straddle": straddle,
        "toc_like": toc_like,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    files: list[Path] = []
    for p in args.paths:
        files.extend(sorted(f for f in p.rglob("*") if f.suffix.lower() in {".pdf", ".docx", ".html", ".htm"}) if p.is_dir() else [p])
    rows, seen = [], set()
    for f in files:
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        if digest in seen:  # 同一份檔案上傳到多個 notebook 只算一次
            continue
        seen.add(digest)
        try:
            rows.append(measure(f))
        except Exception as exc:  # 一份壞檔不該中斷整次量測
            print(f"SKIP {f.name}: {exc}", file=sys.stderr)
    print("| file | tier | headings | big-font % | chunks | TOC-like | straddle |")
    print("|---|---|---|---|---|---|---|")
    for r in rows:
        fs = "-" if r["font_share"] is None else f"{r['font_share']:.1%}"
        print(f"| {r['file'][-40:]} | {r['tier']} | {r['headings']} | {fs} | {r['chunks']} | {r['toc_like']} | {r['straddle']} |")
    tiers = Counter(r["tier"] for r in rows)
    print(f"\n(a) n={len(rows)}: " + ", ".join(f"{t} {tiers[t]} ({tiers[t] / len(rows):.0%})" for t in ("outline", "toc_page", "numbering", "none")))
    for ext in sorted({Path(r["file"]).suffix.lower() for r in rows}):
        sub = [r for r in rows if r["file"].lower().endswith(ext)]
        st = [r for r in sub if r["tier"] != "none"]
        tot = sum(r["chunks"] - r["toc_like"] for r in st)
        sc = sum(r["straddle"] for r in st)
        tc = Counter(r["tier"] for r in sub)
        rate = f"{sc}/{tot} ({sc / tot:.1%})" if tot else "-"
        print(f"  {ext}: n={len(sub)} " + " ".join(f"{t}={tc[t]}" for t in ("outline", "toc_page", "numbering", "none")) + f" | straddle {rate}")
    structured = [r for r in rows if r["tier"] != "none"]
    total = sum(r["chunks"] - r["toc_like"] for r in structured)
    straddle = sum(r["straddle"] for r in structured)
    if total:
        # chunk 加權會被單一超大文件主導，另列逐份比例的中位數。
        per_doc = sorted(r["straddle"] / max(1, r["chunks"] - r["toc_like"]) for r in structured)
        print(f"(b') 逐份跨章節比例中位數 {statistics.median(per_doc):.1%}")
        print(f"(b) 有結構的 {len(structured)} 份文件：{straddle}/{total} chunks 跨章節（已排除目錄型 chunk）({straddle / total:.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
