"""A12 — document heading detection, diagnostics only.

`detect_structure` returns the headings it found, each with its position
(section index, line index), or ``none``. Only headings the author declared
(tier ``outline``) may label a section, and only through
`StructureResult.usable_headings`; the other tiers are guesses kept for the
diagnostics panel. A wrong section label sends a reader to the wrong place,
while a missing one still leaves the page number, so every rule below prefers
``none`` over a guess.

Sources of evidence:

1. ``outline`` — structure the author declared (PDF bookmarks, DOCX ``Heading N``
   styles, HTML ``h1``–``h6``). Entries that are not found in the body are
   dropped, and an outline that mostly cannot be found is ignored.
2. Body numbering, which must form one consecutive run:
   - ``5.2.1`` / ``A.3.1`` / ``Chapter 4`` / ``第三章``, backed by a table of
     contents or by sub-sections (a bare 1. 2. 3. list is not a structure);
   - ``第 12 條`` / ``Article 12`` with their chapters (款 and 項 are content);
   - ``壹、`` → ``一、`` → ``（一）``.
3. A table of contents only *corroborates* the body (tier ``toc_page``): its
   entries are looked up in the body, never used without a position, because the
   list itself may be missing pages or carry tables and wrapped fragments.
4. ``none`` — nothing usable, or the result failed `_rejection`. This is the
   expected tier for a large share of real documents (docs/ROADMAP.md A12).

Font size is deliberately **not** used: Phase 0 measured it near zero.

The result only feeds the A6a diagnostics panel via
``ExtractionResult.details["structure"]``. It never changes sections, chunks or
the index. Each layer swallows its own errors and falls through, because a
detector bug must never fail an ingest.
"""
from __future__ import annotations

import bisect
import dataclasses
import difflib
import logging
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

TIER_OUTLINE = "outline"
TIER_TOC_PAGE = "toc_page"
TIER_NUMBERING = "numbering"
TIER_NONE = "none"

MIN_OUTLINE_NODES = 3
MIN_TOC_LINES = 5
MIN_TOC_CONTINUATION_LINES = 2
MAX_TOC_TAIL_LINES = 5
MIN_CONTENTS_LINES = 8
MIN_NUMBERED_HEADINGS = 3
MIN_ARTICLES = 5
#: Longest line that can be a heading; CJK characters carry about twice as much.
MAX_HEADING_CHARS = 160
MAX_HEADING_CJK_CHARS = 60
#: A wrapped title spans at most this many lines.
MAX_WRAPPED_LINES = 5
#: The same line on this many pages, close together, is a running header or
#: footer. A "Summary" in every chapter is not: its pages are far apart.
RUNNING_LINE_PAGES = 3
RUNNING_LINE_DENSITY = 0.4
#: Self-check limits (see `_rejection`).
MIN_FOUND_RATIO = 0.6
MAX_SINGLE_HEADING_SHARE = 0.5
#: Share of a scheme's numbered lines that must fit one consecutive run.
MIN_RUN_SHARE = 0.6

_CN_DIGITS = {c: i for i, c in enumerate("一二三四五六七八九", 1)}
_ZH_UPPER = "壹貳參肆伍陸柒捌玖拾"
_CN_NUM = "一二三四五六七八九十百"
_ROMAN = r"[IVX]{1,5}"

_CN_UNIT_RE = re.compile(
    rf"^第\s*(?P<num>[{_CN_NUM}]+|\d+)\s*(?:-\s*(?P<sub>\d+)\s*)?(?P<unit>[篇部章節條])"
    rf"(?:\s*之\s*(?P<of>[{_CN_NUM}]+|\d+))?(?P<rest>.*)$"
)
_EN_UNIT_RE = re.compile(
    rf"^(?P<unit>Chapter|CHAPTER|Section|SECTION|Article|ARTICLE)\s+"
    rf"(?P<num>\d+|{_ROMAN})(?:-(?P<sub>\d+))?(?P<rest>(?:[.:\s].*)?)$"
)
_ZH_UPPER_RE = re.compile(rf"^(?P<num>[{_ZH_UPPER}叁]+)[、．.]\s*(?P<rest>.+)$")
_ZH_LIST_RE = re.compile(rf"^(?P<num>[{_CN_NUM}]+)[、．]\s*(?P<rest>.+)$")
_ZH_PAREN_RE = re.compile(rf"^[（(](?P<num>[{_CN_NUM}]+)[）)]\s*(?P<rest>.+)$")
_ITEM_RE = re.compile(r"^[（(]\d{1,2}[）)]")
_DOTTED_RE = re.compile(
    r"^(?P<num>(?:[A-Z]\.)?\d{1,2}(?:\.\d{1,2}){0,5})(?P<dot>\.?)(?P<space>\s*)(?P<rest>(?:[^\d\s]|\d+-[A-Z]).*)$"
)
_ANNEX_RE = re.compile(
    rf"^(?:ANNEX|Annex|APPENDIX|Appendix)\s+(?P<id>{_ROMAN}|\d{{1,2}}|[A-Z])\s*(?P<sub>[a-z])?(?P<rest>(?:[.:\s](?!\d).*)?)$"
)
_ROMAN_TITLE_RE = re.compile(rf"^(?P<num>{_ROMAN})\.\s+(?P<rest>\S.*)$")
_TOC_LINE_RE = re.compile(
    r"^(?P<title>.{0,160}?)[.．·…_\-\s]{3,}(?P<page>\d{1,4})$"
)
_CAPTION_RE = re.compile(r"^(?:(?:Table|TABLE|Figure|FIGURE|Listing|LISTING)\s+(?:\d|[A-Z][.\d-])|附?[圖表]\s*[\d、：:])")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
#: A CJK unit right after a number makes it a quantity (3 週、200毫克), not a heading.
_QUANTITY_RE = re.compile(r"^(?:毫克|公斤|公克|毫升|個|年|月|日|週|周|天|位|級|小時|分|例|次|歲|倍|項|名|元|萬)")
#: Finite verbs that turn a numbered line into a numbered sentence. A title-case
#: title ("When X is Added to Y") capitalises the word after the verb.
_SENTENCE_RE = re.compile(
    r"\b(?:is|are|was|were|should|shall|must|will|may|can|has|have|had)(?:\s+[a-z(]|$)"
)
_PAGE_RE = re.compile(r"^page (\d+)")
_NON_BODY_RE = re.compile(r"\btable\b|header|footer|footnote|endnote|text box", re.IGNORECASE)
_DOCX_HEADING_RE = re.compile(r"^(?:Heading|標題)\s*(\d)")


@dataclasses.dataclass
class Heading:
    title: str
    depth: int
    #: Index into the ``sections`` passed to `detect_structure`.
    section: int = -1
    #: Index into that section's ``text.splitlines()``.
    line: int = -1


@dataclasses.dataclass
class StructureResult:
    tier: str
    #: Everything the detector found, guesses included. Diagnostics and tests
    #: only: anything that labels a section must read `usable_headings`.
    detected_headings: list[Heading] = dataclasses.field(default_factory=list)
    #: PDF page numbers detected as table-of-contents pages. Phase 2 must not
    #: index these as body text, or their entries pollute retrieval.
    toc_pages: list[int] = dataclasses.field(default_factory=list)

    @property
    def usable_headings(self) -> list[Heading]:
        """The only entry point for labelling text with a section.

        Empty unless the author declared the headings. Guessed tiers miss
        headings, and the text after a missed one is then labelled with the
        previous section (docs/ROADMAP.md A12, 2026-12-25 acceptance).
        """
        return self.detected_headings if self.tier == TIER_OUTLINE else []

    def summary(self) -> dict[str, Any]:
        """The compact, content-free shape stored in ``diagnostics_json``."""
        return {
            "tier": self.tier,
            "headings": len(self.detected_headings),
            # Distinct levels, not the largest number: a document numbered
            # 一、 → （一） has two levels even though （一） maps to depth 3.
            "levels": len({h.depth for h in self.detected_headings}),
            "toc_pages": self.toc_pages,
        }


@dataclasses.dataclass(frozen=True)
class _Line:
    section: int
    line: int
    page: int | None
    text: str
    key: str


@dataclasses.dataclass(frozen=True)
class _Label:
    """The leading number of a line: which scheme it belongs to, and its value."""

    scheme: str  # dotted | chapter | part | article | upper | list | paren | item
    number: tuple[int | str, ...]
    depth: int
    rest: str = ""


def _int(text: str) -> int:
    """Arabic, Chinese or Roman numeral to int."""
    if text.isdigit():
        return int(text)
    if text[0] in "IVX":
        values = [{"I": 1, "V": 5, "X": 10}[c] for c in text]
        return sum(-v if v < max(values[i:]) else v for i, v in enumerate(values))
    if text[0] in _ZH_UPPER + "叁":
        text = "".join("一二三四五六七八九十"[_ZH_UPPER.index("參" if c == "叁" else c)] for c in text)
    total = digit = 0
    for char in text:
        if char in _CN_DIGITS:
            digit = _CN_DIGITS[char]
        else:
            total += (digit or 1) * (10 if char == "十" else 100)
            digit = 0
    return total + digit


def _label(text: str) -> _Label | None:
    text = text.strip()
    if m := _CN_UNIT_RE.match(text) or _EN_UNIT_RE.match(text):
        groups = m.groupdict()
        number = [_int(groups["num"])]
        number += [_int(groups[k]) for k in ("sub", "of") if groups.get(k)]
        scheme, depth = {
            "篇": ("part", 1), "部": ("part", 1), "章": ("chapter", 1), "chapter": ("chapter", 1),
            "節": ("part", 2), "section": ("part", 2), "條": ("article", 3), "article": ("article", 3),
        }[groups["unit"].lower()]
        return _Label(scheme, tuple(number), depth, groups["rest"].strip())
    for scheme, pattern, depth in (
        ("upper", _ZH_UPPER_RE, 1), ("list", _ZH_LIST_RE, 2), ("paren", _ZH_PAREN_RE, 3),
    ):
        if m := pattern.match(text):
            return _Label(scheme, (_int(m["num"]),), depth, m["rest"])
    if _ITEM_RE.match(text):
        return _Label("item", (), 5)
    if m := _DOTTED_RE.match(text):
        # "2.2建議劑量" is a heading; "28mg" and "1/PD-L1" are not.
        if not m["space"] and not _CJK_RE.match(m["rest"]):
            return None
        if _QUANTITY_RE.match(m["rest"]):
            return None
        number = tuple(int(p) if p.isdigit() else p for p in m["num"].split("."))
        return _Label("dotted", number, len(number), m["rest"].strip())
    return None


def numbering_depth(title: str) -> int | None:
    """Heading depth implied by a title's leading number, or None."""
    label = _label(title)
    return label.depth if label else None


def _key(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold().rstrip(".:：。")


# --- Reading the inputs -------------------------------------------------------


def _body_lines(sections: list[tuple[str, str]], skip_pages: set[int]) -> list[_Line]:
    """Body lines in reading order, without tables, running lines or skipped pages."""
    lines: list[_Line] = []
    pages_by_key: dict[str, set[int]] = defaultdict(set)
    for section, (location, text) in enumerate(sections):
        if _NON_BODY_RE.search(location):
            continue
        match = _PAGE_RE.match(location)
        page = int(match.group(1)) if match else None
        if page in skip_pages:
            continue
        for number, raw in enumerate(text.splitlines()):
            if stripped := raw.strip():
                key = _key(stripped)
                lines.append(_Line(section, number, page, stripped, key))
                if page is not None:
                    pages_by_key[key].add(page)
    running = {
        key for key, pages in pages_by_key.items()
        if len(pages) >= RUNNING_LINE_PAGES
        and len(pages) >= RUNNING_LINE_DENSITY * (max(pages) - min(pages) + 1)
    }
    contents = _contents_pages(lines)
    return [x for x in lines if x.key not in running and x.page not in contents]


def _contents_pages(lines: list[_Line]) -> set[int]:
    """Pages that list headings without page numbers, which `_toc_entries` cannot see.

    They show as many numbered lines that nearly all come back on later pages.
    """
    pages_by_mark: dict[tuple, set[int]] = defaultdict(set)
    marks_by_page: dict[int, list[tuple]] = defaultdict(list)
    for line in lines:
        label = _label(line.text) if line.page is not None else None
        if label and label.scheme == "dotted":
            mark = (label.number, label.rest.split()[0].casefold())
            pages_by_mark[mark].add(line.page)
            marks_by_page[line.page].append(mark)
    return {
        page for page, marks in marks_by_page.items()
        if len(marks) >= MIN_CONTENTS_LINES
        and sum(max(pages_by_mark[m]) > page for m in marks) >= 0.7 * len(marks)
    }


def _flatten_pdf_outline(items: list, depth: int, out: list[Heading]) -> None:
    for item in items:
        if isinstance(item, list):
            _flatten_pdf_outline(item, depth + 1, out)
            continue
        title = (getattr(item, "title", None) or "").strip()
        if title:
            out.append(Heading(title, depth))


def _outline_headings(path: Path) -> list[Heading]:
    suffix = path.suffix.lower()
    headings: list[Heading] = []
    if suffix == ".pdf":
        from pypdf import PdfReader

        _flatten_pdf_outline(PdfReader(str(path)).outline, 1, headings)
    elif suffix == ".docx":
        from docx import Document

        for paragraph in Document(str(path)).paragraphs:
            style = paragraph.style.name if paragraph.style is not None else ""
            match = _DOCX_HEADING_RE.match(style or "")
            if match and paragraph.text.strip():
                headings.append(Heading(paragraph.text.strip(), int(match.group(1))))
    elif suffix in {".html", ".htm"}:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="ignore"), "html.parser")
        for tag in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
            title = tag.get_text(" ", strip=True)
            if title:
                headings.append(Heading(title, int(tag.name[1])))
    return headings


def _toc_entries(sections: list[tuple[str, str]]) -> tuple[list[str], list[int]]:
    """Titles listed on table-of-contents pages, and those pages' numbers.

    Wrapped titles are joined; table and figure captions are dropped.
    """
    by_page: dict[int, list[str]] = defaultdict(list)
    for location, text in sections:
        if (match := _PAGE_RE.match(location)) and not _NON_BODY_RE.search(location):
            by_page[int(match.group(1))] += [x.strip() for x in text.splitlines() if x.strip()]
    toc_pages: list[int] = []
    for page in sorted(by_page):
        numbers = [
            int(m["page"]) for x in by_page[page]
            if (m := _TOC_LINE_RE.match(x)) and not m["title"].strip().isdigit()
        ]
        # A continuation page right after a TOC page is often short (the
        # table of contents just ran over), so it only needs a couple of lines,
        # or one when the page holds nothing else.
        needed = MIN_TOC_LINES
        if toc_pages and toc_pages[-1] == page - 1:
            needed = 1 if len(by_page[page]) <= MAX_TOC_TAIL_LINES else MIN_TOC_CONTINUATION_LINES
        if len(numbers) < needed:
            continue
        ascending = sum(1 for a, b in zip(numbers, numbers[1:]) if b >= a)
        if ascending >= 0.8 * (len(numbers) - 1):
            toc_pages.append(page)
    entries: list[str] = []

    def add(title: str) -> None:
        title = title.strip(" .．·…_-")
        if re.search(r"\w", title) and not title.isdigit() and not _CAPTION_RE.match(title):
            entries.append(title)

    for page in toc_pages:
        pending: list[str] = []
        for text in by_page[page]:
            match = _TOC_LINE_RE.match(text)
            title = match["title"].strip() if match else text
            label = _label(title)
            # "12 between 300 mg Arms" is the tail of a wrapped title.
            starts_entry = bool(
                (label and not label.rest[:1].islower())
                or _CAPTION_RE.match(title) or _ANNEX_RE.match(title) or _ROMAN_TITLE_RE.match(title)
            )
            if starts_entry or len(pending) >= MAX_WRAPPED_LINES:
                # A title that filled its line leaves no room for the leaders.
                if unled := re.match(r"(.*[^\W\d].*\S)\s+\d{1,4}$", " ".join(pending)):
                    add(unled[1])
                pending = []
            if not match:
                # Only a numbered line can open a wrapped title; anything else
                # here is a page header.
                if starts_entry or pending:
                    pending.append(title)
                continue
            add(" ".join([*pending, title]))
            pending = []
    return entries, toc_pages


# --- Matching titles to body lines ---------------------------------------------


def _locate(titles: list[str], lines: list[_Line]) -> list[int | None]:
    """Body position of each title, keeping the document's order.

    A title may wrap over several body lines. When a title occurs more than once
    the longest in-order assignment decides, so a cross-reference or a repeated
    "Introduction" does not steal another heading's place.
    """
    by_start: dict[str, list[int]] = defaultdict(list)
    by_number: dict[tuple, list[int]] = defaultdict(list)
    for i, line in enumerate(lines):
        by_start[line.key[:2]].append(i)
        if label := _label(line.text):
            by_number[(label.scheme, label.number)].append(i)
        elif m := _ANNEX_RE.match(line.text):
            by_number[_annex_id(m)].append(i)

    def matches(title_key: str, i: int, fuzzy: bool) -> bool:
        joined = ""
        for line in lines[i:i + MAX_WRAPPED_LINES]:
            if line.section != lines[i].section and len(joined) >= len(title_key):
                break
            joined += line.key
            if joined == title_key or (fuzzy and len(line.key) > 8 and joined.startswith(title_key)):
                return True
            if fuzzy and difflib.SequenceMatcher(None, joined, title_key, autojunk=False).ratio() >= 0.85:
                return True
            if len(joined) > len(title_key) + 8:
                break
        return False

    options: list[list[int]] = []
    for title in titles:
        key = _key(title)
        found = [i for i in by_start.get(key[:2], []) if matches(key, i, fuzzy=False)]
        if not found and (label := _label(title)):
            # Same number, nearly the same words: lost superscripts, dashes.
            found = [i for i in by_number.get((label.scheme, label.number), []) if matches(key, i, fuzzy=True)]
        if not found and (m := _ANNEX_RE.match(title)):
            # The body often prints "ANNEX 1" alone, above its title.
            found = [i for i in by_number.get(_annex_id(m), []) if not _ANNEX_RE.match(lines[i].text)["rest"].strip()]
        options.append(found)

    # Longest strictly increasing assignment (patience sorting).
    tails: list[int] = []
    tail_at: list[tuple[int, int]] = []
    previous: dict[tuple[int, int], tuple[int, int] | None] = {}
    for t, found in enumerate(options):
        for i in sorted(found, reverse=True):
            slot = bisect.bisect_left(tails, i)
            previous[(t, i)] = tail_at[slot - 1] if slot else None
            tails[slot:slot + 1] = [i]
            tail_at[slot:slot + 1] = [(t, i)]
    result: list[int | None] = [None] * len(titles)
    node = tail_at[-1] if tail_at else None
    while node:
        result[node[0]] = node[1]
        node = previous[node]
    return result


def _annex_id(match: re.Match[str]) -> tuple:
    ident = match["id"]
    return ("annex", _int(ident) if ident.isdigit() or ident[0] in "IVX" else ident, match["sub"] or "")


def _is_heading_line(lines: list[_Line], i: int, rest: str, *, allow_colon: bool = False) -> bool:
    """Whether a numbered line reads as a title rather than a numbered sentence."""
    text = lines[i].text
    if len(text) > MAX_HEADING_CHARS or len(_CJK_RE.findall(text)) > MAX_HEADING_CJK_CHARS:
        return False
    if " | " in text:  # a table row
        return False
    if not rest or rest[-1] in "。，；.,;、" or (rest[-1] in ":：" and not allow_colon):
        return False
    if not re.match(r"[A-Z\u4e00-\u9fff“\"「『《（(]|\d+-[A-Z]", rest) or _SENTENCE_RE.search(rest):
        return False
    # A numbered paragraph: the sentence runs on into the next line.
    following = [x.text for x in lines[i + 1:i + 30] if x.section == lines[i].section]
    if following and following[0][0].islower():
        end = next((n for n, x in enumerate(following) if _label(x)), len(following))
        if following[:end] and following[end - 1][-1] in ".。;；:：":
            return False
    return True


# --- Body numbering ------------------------------------------------------------


@dataclasses.dataclass
class _Candidate:
    position: int
    number: tuple[int | str, ...]
    title: str
    listed: bool = False


def _consecutive_run(candidates: list[_Candidate], restarts: list[int]) -> list[_Candidate]:
    """The best-scoring run in which every number follows from the one before.

    ``5.2`` may be followed by ``5.2.1``, ``5.3`` or ``6``; small gaps are allowed
    at a cost. Numbering may start over only after one of the ``restarts``
    positions (``III. ANNEX 1``) or under a new appendix letter. Deeper and
    TOC-listed numbers weigh more, since they are unlikely to be coincidence.
    """
    by_prefix: dict[tuple, tuple[float, int]] = {}
    exact: dict[tuple, tuple[float, int]] = {}
    scores: list[float] = []
    previous: list[int | None] = []
    best_so_far: list[int] = []
    for n, c in enumerate(candidates):
        number = c.number
        options: list[tuple[float, int | None]] = []
        first = number[-1] == 1 and (len(number) <= 2)
        if first:
            options.append((0.0, None))
            if isinstance(number[0], str):
                before = n - 1
            else:
                mark = bisect.bisect_right(restarts, c.position) - 1
                before = -1 if mark < 0 else bisect.bisect_left(candidates, restarts[mark], key=lambda x: x.position) - 1
            if before >= 0 and best_so_far[before] >= 0:
                options.append((scores[best_so_far[before]], best_so_far[before]))
        if number[-1] in (1, 2) and number[:-1] in exact:
            score, at = exact[number[:-1]]
            options.append((score - 0.7 * (number[-1] - 1), at))
        for gap in (1, 2, 3):
            if isinstance(number[-1], int) and (hit := by_prefix.get((*number[:-1], number[-1] - gap))):
                options.append((hit[0] - 0.7 * (gap - 1), hit[1]))
        if not options:
            scores.append(float("-inf"))
            previous.append(None)
        else:
            score, at = max(options, key=lambda o: (o[0], -1 if o[1] is None else o[1]))
            score += (1 if len(number) == 1 else 2) + (3 if c.listed else 0)
            scores.append(score)
            previous.append(at)
            if score >= exact.get(number, (float("-inf"), 0))[0]:
                exact[number] = (score, n)
            for k in range(1, len(number) + 1):
                if score >= by_prefix.get(number[:k], (float("-inf"), 0))[0]:
                    by_prefix[number[:k]] = (score, n)
        last = best_so_far[-1] if best_so_far else -1
        better = scores[n] > float("-inf") and (last < 0 or scores[n] >= scores[last])
        best_so_far.append(n if better else last)
    run: list[_Candidate] = []
    at = best_so_far[-1] if best_so_far else -1
    while at is not None and at >= 0:
        run.append(candidates[at])
        at = previous[at]
    return run[::-1]


def _heading(line: _Line, depth: int, title: str | None = None) -> Heading:
    return Heading(title or line.text, depth, line.section, line.line)


def _article_headings(lines: list[_Line]) -> list[Heading]:
    """Statutes and contracts: chapters, 節 and articles only, never 款 or 項."""
    labels = [(i, label) for i, line in enumerate(lines) if (label := _label(line.text))]
    articles = [_Candidate(i, x.number, "") for i, x in labels if x.scheme == "article"]
    run = _consecutive_run(articles, [])
    # Several statutes in one file restart at Article 1: no single run covers them.
    if len(run) < MIN_ARTICLES or len(run) < MIN_RUN_SHARE * len(articles):
        return []
    chapters = _consecutive_run(
        [_Candidate(i, x.number, "") for i, x in labels
         if x.scheme == "chapter" and _is_heading_line(lines, i, x.rest or "X")], [])
    kept = {c.position: 3 for c in run} | {c.position: 1 for c in chapters}
    expected = 1
    for i, x in labels:
        if kept.get(i) == 1:
            expected = 1
        elif x.scheme == "part" and x.depth == 2 and x.number[0] == expected and _is_heading_line(lines, i, x.rest or "X"):
            kept[i] = 2
            expected += 1
    headings = []
    for i in sorted(kept):
        text, title = lines[i].text, None
        if kept[i] == 3 and not _is_heading_line(lines, i, _label(text).rest or "X"):
            # 「第一條 本法依…制定之。」: the article's text starts on the same line.
            title = text[:len(text) - len(_label(text).rest)].strip()
        headings.append(_heading(lines[i], kept[i], title))
    return headings


def _chinese_headings(lines: list[_Line]) -> list[Heading]:
    """第一章 → 第一節 → 壹、 → 一、 → （一）, each level counting up under its parent."""
    order = {"chapter": 0, "part": 1, "upper": 2, "list": 3, "paren": 4}
    # None = this level may (re)start at 1.
    last: list[int | None] = [None] * len(order)
    headings: list[Heading] = []
    skipped = 0
    for i, line in enumerate(lines):
        label = _label(line.text)
        if not label or label.scheme not in order or not _CJK_RE.search(line.text):
            continue
        if not _is_heading_line(lines, i, label.rest or "X", allow_colon=True):
            continue
        level, value = order[label.scheme], label.number[0]
        if value != (last[level] or 0) + 1:
            skipped += 1
            continue
        last[level] = value
        last[level + 1:] = [None] * (len(order) - level - 1)
        headings.append(_heading(line, label.depth))
    # Lists that keep starting over cannot be told apart from headings.
    return headings if len(headings) >= MIN_RUN_SHARE * (len(headings) + skipped) else []


def _dotted_headings(lines: list[_Line], toc: list[str]) -> list[Heading]:
    """``5.2.1`` numbering plus the unnumbered and Roman titles the TOC vouches for."""
    listed: dict[int, str] = {
        at: title for title, at in zip(toc, _locate(toc, lines)) if at is not None
    }
    toc_numbers = {label.number for t in toc if (label := _label(t)) and label.scheme == "dotted"}
    located = {label.number for t in listed.values() if (label := _label(t))}
    last_sibling: dict[tuple, int] = {}
    for n in toc_numbers:
        last_sibling[n[:-1]] = max(n[-1], last_sibling.get(n[:-1], 0))
    span = (min(listed), max(listed)) if listed else (0, -1)

    candidates: list[_Candidate] = []
    containers: list[int] = []
    for i, line in enumerate(lines):
        label = _label(line.text)
        numbered = label is not None and label.scheme in ("dotted", "chapter")
        if i in listed and not numbered:
            containers.append(i)
            continue
        if not numbered:
            continue
        if i not in listed:
            if not _is_heading_line(lines, i, label.rest or "X"):
                continue
            # Where the TOC covers this level it decides: the number belongs to
            # another line, or runs past the last listed sibling. A number
            # missing from the middle is a TOC line that could not be parsed.
            past_last = label.number[-1] > last_sibling.get(label.number[:-1], label.number[-1])
            if span[0] <= i <= span[1] and (label.number in located or past_last):
                continue
        candidates.append(_Candidate(i, label.number, line.text, i in listed))
    strong = [i for i in containers if _ROMAN_TITLE_RE.match(lines[i].text) or _ANNEX_RE.match(lines[i].text)]
    run = _consecutive_run(candidates, strong)
    deep = sum(1 for c in run if len(c.number) >= 2)
    supported = sum(1 for c in run if c.listed)
    if deep < 2 and supported < MIN_NUMBERED_HEADINGS:
        run = []
    # Most multi-level numbers must fit the run, or it is a chance alignment.
    if deep < MIN_RUN_SHARE * sum(1 for c in candidates if len(c.number) >= 2):
        run = []
    return _nest(lines, run, containers)


def _nest(lines: list[_Line], run: list[_Candidate], containers: list[int]) -> list[Heading]:
    """Assign depths when numbered sections sit under Roman or appendix titles."""
    headings: list[Heading] = []
    roman = any(_ROMAN_TITLE_RE.match(lines[i].text) for i in containers)
    numbers = {c.position: c.number for c in run}
    base = 0  # depth of the title that the numbering currently sits under
    top = 1  # depth of an appendix title
    letters: dict[str, int] = {}
    previous: tuple | None = None
    container_depth: int | None = None
    for i in sorted([*numbers, *containers]):
        text = lines[i].text
        if (number := numbers.get(i)) is not None:
            if isinstance(number[0], str):
                # A.3.1 is a grandchild of "Appendix A" when that title exists.
                depth = letters.get(number[0], 0) + len(number) - 1
            else:
                if container_depth is not None and number[0] == 1 and (previous is None or previous[0] != 1):
                    base = container_depth
                depth = base + len(number)
            previous = number
            headings.append(_heading(lines[i], depth))
            continue
        if annex := _ANNEX_RE.match(text):
            depth = top
            if annex["id"].isalpha():
                letters[annex["id"]] = depth
            container_depth, previous = depth, None
        elif _ROMAN_TITLE_RE.match(text):
            depth = 1
            container_depth, previous = depth, None
        elif label := _label(text):
            depth = label.depth  # 一、 and （一） carry their own level
        else:
            # Under Roman parts, a title-case line is a sub-heading of the part.
            depth = 1 if not roman or text.isupper() else 2
            if re.fullmatch(r"(?i)appendi(?:x|ces)|annex(?:es)?|附錄", text):
                top = 2
        headings.append(_heading(lines[i], depth))
    return headings


# --- Self-check and entry point --------------------------------------------------


def _rejection(headings: list[Heading], lines: list[_Line], toc: list[str]) -> str | None:
    """Why a result must not be used, or None when it passes."""
    if len(headings) < MIN_NUMBERED_HEADINGS:
        return "too_few"
    if len(toc) >= MIN_TOC_LINES:
        found = {_key(h.title)[:20] for h in headings}
        if sum(_key(t)[:20] in found for t in toc) < MIN_FOUND_RATIO * len(toc):
            return "toc_not_found"
    starts = {(h.section, h.line) for h in headings}
    share: Counter[int] = Counter()
    current = 0  # 0 = text before the first heading
    for line in lines:
        if (line.section, line.line) in starts:
            current += 1
        share[current] += len(line.text)
    if share and max(share.values()) > MAX_SINGLE_HEADING_SHARE * sum(share.values()):
        return "one_heading_dominates"
    return None


def _located_outline(path: Path, lines: list[_Line]) -> list[Heading]:
    outline: list[Heading] = []
    seen: set[tuple[str, ...]] = set()
    trail: list[tuple[int, str]] = []
    declared = _outline_headings(path)
    for h in declared:
        trail = [x for x in trail if x[0] < h.depth] + [(h.depth, _key(h.title))]
        ancestry = tuple(x[1] for x in trail)
        # Same title under the same parent, or a sentence in a heading style.
        if ancestry in seen or h.title[-1] in "。；;，,":
            continue
        seen.add(ancestry)
        outline.append(h)
    found = [
        _heading(lines[at], h.depth, h.title)
        for h, at in zip(outline, _locate([h.title for h in outline], lines)) if at is not None
    ]
    if len(found) < MIN_OUTLINE_NODES or len(found) < MIN_FOUND_RATIO * len(outline):
        return []
    return found


def _attempt(layer: str, path: Path, detect: Callable[[], Any], fallback: Any) -> Any:
    try:
        return detect()
    except Exception:
        logger.warning("structure_%s_failed path=%s", layer, path.name, exc_info=True)
        return fallback


def detect_structure(path: Path, sections: list[tuple[str, str]]) -> StructureResult:
    """Best supported heading structure, or tier ``none``; never raises."""
    toc, toc_pages = _attempt("toc", path, lambda: _toc_entries(sections), ([], []))
    lines = _attempt("lines", path, lambda: _body_lines(sections, set(toc_pages)), [])

    def usable(layer: str, detect: Callable[[], list[Heading]], toc: list[str]) -> list[Heading]:
        headings = _attempt(layer, path, detect, [])
        reason = _attempt("self_check", path, lambda: _rejection(headings, lines, toc), "error")
        if headings and reason:
            logger.info("structure_rejected path=%s layer=%s reason=%s", path.name, layer, reason)
        return [] if reason else headings

    if outline := usable("outline", lambda: _located_outline(path, lines), []):
        return StructureResult(TIER_OUTLINE, outline, toc_pages)
    if articles := usable("numbering", lambda: _article_headings(lines), []):
        return StructureResult(TIER_NUMBERING, articles, toc_pages)
    best = max(
        usable("numbering", lambda: _dotted_headings(lines, toc), toc),
        usable("numbering", lambda: _chinese_headings(lines), toc),
        key=len,
    )
    if not best:
        return StructureResult(TIER_NONE)
    return StructureResult(TIER_TOC_PAGE if len(toc) >= MIN_TOC_LINES else TIER_NUMBERING, best, toc_pages)
