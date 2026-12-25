"""A12 Phase 1：標題結構偵測（只進診斷，不改 chunk）。"""
from pathlib import Path

import pytest

from app import heading_detect, ingest
from app.heading_detect import (
    TIER_NONE,
    TIER_NUMBERING,
    TIER_OUTLINE,
    TIER_TOC_PAGE,
    detect_structure,
    numbering_depth,
)


@pytest.mark.parametrize(
    ("title", "depth"),
    [
        ("壹、計畫緣起", 1),
        ("一、會議目的", 2),
        ("（一）出席人員", 3),
        ("(二) 決議", 3),
        ("（1）細項", 5),
        ("第三章 研究方法", 1),
        ("第 2 節 樣本", 2),
        ("第 12 條", 3),
        ("第 6-1 條", 3),
        ("5.2.1 Treatment-Emergent Adverse Events", 3),
        ("5.2.1.1 Subgroups", 4),
        ("1. Introduction", 1),
        ("Chapter 4 Results", 1),
        ("Chapter IV Registration", 1),
        ("Article 27-1", 3),
        ("第三章之一 專利連結", 1),
        ("A.3.1 Table of Contents", 3),
        ("2.2建議劑量", 2),
        ("3 週給藥一次", None),
        ("28mg daily", None),
        ("本研究的限制如下", None),
        ("2024 年度報告", None),
    ],
)
def test_numbering_depth(title, depth):
    assert numbering_depth(title) == depth


def _docx(path: Path, paragraphs: list[tuple[str, str | None]]) -> Path:
    from docx import Document

    doc = Document()
    for text, style in paragraphs:
        doc.add_paragraph(text, style=style)
    doc.save(str(path))
    return path


def test_docx_heading_styles_are_the_outline_tier(tmp_path):
    path = _docx(tmp_path / "a.docx", [
        ("緒論", "Heading 1"), ("內文。", None),
        ("研究方法", "Heading 1"), ("樣本", "Heading 2"), ("內文。", None),
    ])
    result = detect_structure(path, ingest.extract_sections(path).sections)
    assert result.tier == TIER_OUTLINE
    assert [(h.title, h.depth) for h in result.detected_headings] == [("緒論", 1), ("研究方法", 1), ("樣本", 2)]
    assert result.summary() == {"tier": TIER_OUTLINE, "headings": 3, "levels": 2, "toc_pages": []}


def test_outline_with_too_few_nodes_falls_through_to_numbering(tmp_path):
    # 一兩個節點的大綱不是可用的樹（Phase 0 實測常見），要往下一層找。
    path = _docx(tmp_path / "b.docx", [
        ("會議紀錄", "Heading 1"),
        ("一、會議目的", None), ("說明。", None),
        ("二、討論事項", None), ("（一）時程", None), ("說明。", None),
    ])
    result = detect_structure(path, ingest.extract_sections(path).sections)
    assert result.tier == TIER_NUMBERING
    assert result.summary()["headings"] == 3
    assert result.summary()["levels"] == 2


def test_html_h_tags_are_the_outline_tier(tmp_path):
    path = tmp_path / "a.html"
    path.write_text("<h1>A</h1><p>x</p><h2>B</h2><p>y</p><h2>C</h2>", encoding="utf-8")
    result = detect_structure(path, ingest.extract_sections(path).sections)
    assert result.tier == TIER_OUTLINE
    assert result.summary()["levels"] == 2


def test_toc_page_tier_merges_consecutive_pages_and_survives_a_broken_outline(tmp_path):
    # 不是真的 PDF：outline 那一層會出錯，必須自己吞掉並往下走。
    path = tmp_path / "fake.pdf"
    path.write_bytes(b"not a pdf")
    toc_a = "\n".join(f"{i}. 第 {i} 部分 ........ {i * 3}" for i in range(1, 5))
    toc_b = "\n".join(f"{i}. 第 {i} 部分 ........ {i * 3}" for i in range(5, 9))
    sections = [
        ("page 2 paragraph 1", toc_a + "\n4.1 細項 ...... 13"),
        ("page 3 paragraph 1", toc_b),
        *[(f"page {i * 3} paragraph 1", f"{i}. 第 {i} 部分\n正文內容。") for i in range(2, 5)],
        ("page 13 paragraph 1", "4.1 細項\n正文內容。"),
        *[(f"page {i * 3} paragraph 1", f"{i}. 第 {i} 部分\n正文內容。") for i in range(5, 9)],
    ]
    sections.insert(2, ("page 4 paragraph 1", "1. 第 1 部分\n正文內容。"))
    result = detect_structure(path, sections)
    assert result.tier == TIER_TOC_PAGE
    assert result.toc_pages == [2, 3]
    assert len(result.detected_headings) == 9
    assert all(not sections[h.section][0].startswith(("page 2 ", "page 3 ")) for h in result.detected_headings)


def test_running_header_is_not_counted_as_many_headings(tmp_path):
    sections = [(f"page {i} paragraph 1", "1 Introduction\n內文。") for i in range(1, 6)]
    assert detect_structure(tmp_path / "x.pdf", sections).tier == TIER_NONE


def test_plain_document_is_tier_none(tmp_path):
    path = _docx(tmp_path / "c.docx", [("沒有任何標題的一段話。", None)])
    assert detect_structure(path, ingest.extract_sections(path).sections).tier == TIER_NONE


def test_extraction_reports_structure_without_changing_sections_or_chunks(tmp_path, monkeypatch):
    """Phase 1 的硬性要求：偵測只進診斷，sections 與 chunk 必須和偵測前一模一樣。"""
    path = _docx(tmp_path / "d.docx", [
        ("緒論", "Heading 1"), ("第一段內文。" * 30, None),
        ("方法", "Heading 1"), ("第二段內文。" * 30, None),
        ("結果", "Heading 2"), ("第三段內文。" * 30, None),
    ])
    with_detection = ingest.extract_sections(path)
    assert with_detection.details["structure"]["tier"] == TIER_OUTLINE

    monkeypatch.setattr(ingest, "_STRUCTURE_SUFFIXES", set())
    without_detection = ingest.extract_sections(path)
    assert "structure" not in without_detection.details
    assert with_detection.sections == without_detection.sections
    assert ingest.chunk_sections(with_detection.sections) == ingest.chunk_sections(without_detection.sections)


def test_a_failing_detector_layer_never_fails_extraction(tmp_path, monkeypatch):
    def boom(_path):
        raise RuntimeError("detector bug")

    monkeypatch.setattr(heading_detect, "_outline_headings", boom)
    path = _docx(tmp_path / "e.docx", [("一、目的", None), ("二、範圍", None), ("三、時程", None)])
    result = ingest.extract_sections(path)
    assert result.sections
    assert result.details["structure"]["tier"] == TIER_NUMBERING


def test_structure_round_trips_into_ingest_diagnostics(tmp_path):
    """producer→reader：diagnostics_json 的 details.structure 由真正的 extract_sections 產生。"""
    path = _docx(tmp_path / "f.docx", [("A", "Heading 1"), ("B", "Heading 2"), ("C", "Heading 2")])
    extraction = ingest.extract_sections(path)
    diagnostics = ingest.collect_ingest_diagnostics(extraction, ingest.chunk_sections(extraction.sections))
    assert diagnostics["details"]["structure"] == {
        "tier": TIER_OUTLINE, "headings": 3, "levels": 2, "toc_pages": [],
    }


# --- 2026-12-25 抽查找到的錯誤，每種一個合成案例 -------------------------------

BODY = "This paragraph is ordinary body text for the section above.\nIt goes on for one more line."


def _pages(*pages: str, start: int = 1) -> list[tuple[str, str]]:
    return [(f"page {n} paragraph 1", text) for n, text in enumerate(pages, start)]


def _detect(tmp_path, sections, name="x.pdf"):
    result = detect_structure(tmp_path / name, sections)
    # 每個標題都要指得回正文的那一行。
    for h in result.detected_headings:
        line = sections[h.section][1].splitlines()[h.line].strip()
        assert line and (h.title.startswith(line[:10]) or line.startswith(h.title))
    return result


def _titles(result):
    return [h.title for h in result.detected_headings]


def _pdf_outline(monkeypatch, *headings):
    monkeypatch.setattr(
        heading_detect, "_outline_headings",
        lambda _path: [heading_detect.Heading(title, depth) for title, depth in headings],
    )


REPORT_TOC = """TABLE OF CONTENTS
1 Introduction ........................ 2
2 Methods ............................. 3
2.1 Study Design ...................... 3
2.2 Study Population .................. 4
3 Results ............................. 5"""
REPORT_BODY = [
    f"1 Introduction\n{BODY}", f"2 Methods\n{BODY}\n2.1 Study Design\n{BODY}",
    f"2.2 Study Population\n{BODY}", f"3 Results\n{BODY}",
]
REPORT_TITLES = ["1 Introduction", "2 Methods", "2.1 Study Design", "2.2 Study Population", "3 Results"]


def test_bookmarks_missing_from_the_body_do_not_hide_the_contents_page(tmp_path, monkeypatch):
    _pdf_outline(monkeypatch, ("Patient #", 1), ("Patient #", 1), ("Patient #", 1))
    result = _detect(tmp_path, _pages(REPORT_TOC, *REPORT_BODY))
    assert result.tier == TIER_TOC_PAGE
    assert _titles(result) == REPORT_TITLES


def test_repeated_bookmark_under_one_parent_is_dropped(tmp_path, monkeypatch):
    _pdf_outline(monkeypatch, ("Scope", 1), ("Methods", 1), ("Notes", 2), ("Notes", 2), ("Results", 1), ("Notes", 2))
    sections = _pages(
        f"Scope\n{BODY}", f"Methods\n{BODY}\nNotes\n{BODY}\nNotes\n{BODY}", BODY, BODY, BODY, BODY,
        f"Results\n{BODY}\nNotes\n{BODY}", BODY, BODY, BODY, BODY, f"Appendix\nNotes\n{BODY}")
    result = _detect(tmp_path, sections)
    assert result.tier == TIER_OUTLINE
    # 不同上層底下的同名標題是正常的（每章都有 Notes），要留著。
    assert _titles(result) == ["Scope", "Methods", "Notes", "Results", "Notes"]


def test_bookmark_position_is_the_body_not_the_contents_page(tmp_path, monkeypatch):
    _pdf_outline(monkeypatch, *[(t, t.split()[0].count(".") + 1) for t in REPORT_TITLES])
    result = _detect(tmp_path, _pages(REPORT_TOC, *REPORT_BODY))
    assert result.tier == TIER_OUTLINE
    assert [h.section for h in result.detected_headings] == [1, 2, 2, 3, 4]


def test_long_sentence_in_a_heading_style_is_not_a_heading(tmp_path):
    path = _docx(tmp_path / "s.docx", [
        ("緒論", "Heading 1"), ("第一節的內文。", None), ("這一整句內文誤套了標題樣式。", "Heading 1"),
        ("方法", "Heading 1"), ("第二節的內文。" * 3, None), ("結果", "Heading 1"), ("第三節的內文。" * 3, None),
    ])
    result = detect_structure(path, ingest.extract_sections(path).sections)
    assert _titles(result) == ["緒論", "方法", "結果"]


def test_contents_page_captions_and_wrapped_fragments_are_not_headings(tmp_path):
    toc = """1 Introduction ........................ 2
2 Methods ............................. 3
2.1 Study Design, Including the Choice of
Control Groups ........................ 3
2.2 Change in Score between Baseline and Week
12 in the Treatment Arms .............. 4
....................................... 4
3 Results of the Trial That Just Fill the Line 5
Table 2-1 Analysis Set ................ 5
Figure 3 Mean Score over Time ......... 5"""
    sections = _pages(
        toc, f"1 Introduction\n{BODY}",
        f"2 Methods\n{BODY}\n2.1 Study Design, Including the Choice of\nControl Groups\n{BODY}",
        f"2.2 Change in Score between Baseline and Week\n12 in the Treatment Arms\n{BODY}",
        f"3 Results of the Trial That Just Fill the Line\n{BODY}\nTable 2-1 Analysis Set\n{BODY}",
    )
    result = _detect(tmp_path, sections)
    assert result.tier == TIER_TOC_PAGE
    assert [t.split()[0] for t in _titles(result)] == ["1", "2", "2.1", "2.2", "3"]
    assert [h.depth for h in result.detected_headings] == [1, 1, 2, 2, 1]


def test_sections_missing_from_the_contents_page_are_still_found(tmp_path):
    # 檔案缺了目錄第一頁（第 1、2 節），而且目錄只列到第二層。
    toc = "\n".join(f"{t} ................ {p}" for t, p in [
        ("3 Results", 4), ("3.1 Efficacy", 4), ("3.2 Safety", 5), ("4 Discussion", 6), ("5 Conclusions", 7)])
    sections = _pages(
        toc, f"1 Introduction\n{BODY}", f"2 Methods\n{BODY}", f"3 Results\n{BODY}\n3.1 Efficacy\n{BODY}",
        f"3.1.1 Primary Endpoint\n{BODY}\n3.1.2 Secondary Endpoint\n{BODY}\n3.2 Safety\n{BODY}",
        f"4 Discussion\n{BODY}", f"5 Conclusions\n{BODY}",
    )
    assert [t.split()[0] for t in _titles(_detect(tmp_path, sections))] == [
        "1", "2", "3", "3.1", "3.1.1", "3.1.2", "3.2", "4", "5"]


def test_axis_ticks_doses_and_wrapped_text_are_not_headings(tmp_path):
    sections = _pages(
        f"1 Indications\n{BODY}\n1.1 Melanoma\n{BODY}",
        f"1.2 Lung Cancer\nPatients received at least\n1 dose of adjuvant treatment.\n{BODY}",
        f"2 Dosage\n0 4 8 12 16 20 24 28\n20.1 (17.9, 22.9)\n{BODY}",
        f"2.1 Adults\n3 週給藥一次\n{BODY}\n2.2 Children\n{BODY}",
    )
    assert _titles(_detect(tmp_path, sections)) == [
        "1 Indications", "1.1 Melanoma", "1.2 Lung Cancer", "2 Dosage", "2.1 Adults", "2.2 Children"]


def test_long_titles_and_chinese_titles_without_a_space(tmp_path):
    long_title = "1.2 " + "與含鉑化學療法併用於轉移性非小細胞肺癌病人之建議劑量調整" + "及其他應注意之特殊族群用法用量"
    assert len(long_title) > 40
    sections = _pages(
        "1用法用量\n本節說明用法。\n1.1建議劑量\n每三週一次，靜脈輸注，每次三十分鐘以上。",
        f"{long_title}\n依不良反應調整，不建議調降。", "2禁忌\n沒有已知的禁忌，但仍應注意過敏史。\n使用前請先詢問病人的用藥紀錄。",
    )
    assert _titles(_detect(tmp_path, sections)) == ["1用法用量", "1.1建議劑量", long_title, "2禁忌"]


def test_contents_list_without_page_numbers_is_not_the_position(tmp_path):
    names = ["Indications", "Dosage", "Forms", "Warnings", "Reactions"]
    titles = [x for n, t in enumerate(names, 1) for x in (f"{n} {t}", f"{n}.1 {t} in Adults")]
    sections = _pages("\n".join(titles), *(f"{t}\n{BODY}" for t in titles))
    result = _detect(tmp_path, sections)
    assert [h.section for h in result.detected_headings] == list(range(1, 11))


def test_action_items_are_not_a_structure(tmp_path):
    sections = [("document", "會議紀錄\n待辦事項\n1. 請廠商下週提供報價\n2. 確認測試環境\n3. 更新專案時程\n4. 安排下次會議")]
    result = _detect(tmp_path, sections, "minutes.docx")
    assert result.tier == TIER_NONE
    assert result.detected_headings == []


def test_numbered_sentences_are_not_headings(tmp_path):
    sections = _pages(
        f"1 Sponsor\n{BODY}\n1.1 Oversight\n1.1.1 The sponsor should monitor the trial at each site\n{BODY}",
        f"1.2 Records\n1.2.1 Records must be kept for two years\n{BODY}", f"2 Investigator\n{BODY}",
    )
    assert _titles(_detect(tmp_path, sections)) == ["1 Sponsor", "1.1 Oversight", "1.2 Records", "2 Investigator"]


def test_contents_page_decides_which_numbers_exist_at_the_levels_it_lists(tmp_path):
    body = list(REPORT_BODY)
    body[2] += f"\n2.3 Milligrams per Kilogram\n{BODY}"  # 目錄的第 2 節只到 2.2
    assert _titles(_detect(tmp_path, _pages(REPORT_TOC, *body))) == REPORT_TITLES


def test_numbers_that_mostly_do_not_follow_on_are_not_a_structure(tmp_path):
    # 打散的編號裡總能湊出一小段連號，不能因此當成標題結構。
    numbers = ["4.2", "1.1", "3.3", "2.4", "1.2", "4.1", "2.1", "3.1", "1.3", "4.4", "2.2", "3.2"]
    sections = _pages(*(f"{n} Topic {n}\n{BODY}" for n in numbers))
    assert _detect(tmp_path, sections).tier == TIER_NONE


def test_statute_uses_chapters_and_articles_only(tmp_path):
    text = "第一章 總則\n" + "\n".join(
        f"第 {n} 條\n本條規定下列事項：\n一、未載於前款之藥品\n二、經核准之製劑\n（一）中藥" for n in range(1, 4)
    ) + "\n第二章 藥商\n第一節 通則\n" + "\n".join(
        f"第 {n} 條\n本條規定下列事項：\n一、藥品販賣業者\n二、藥品製造業者" for n in ("4", "4-1", "5", "6")
    )
    result = _detect(tmp_path, [("document", text)], "law.html")
    assert [(h.title, h.depth) for h in result.detected_headings] == [
        ("第一章 總則", 1), ("第 1 條", 3), ("第 2 條", 3), ("第 3 條", 3),
        ("第二章 藥商", 1), ("第一節 通則", 2),
        ("第 4 條", 3), ("第 4-1 條", 3), ("第 5 條", 3), ("第 6 條", 3)]


def test_article_text_on_the_same_line_is_not_part_of_the_title(tmp_path):
    text = "\n".join(f"第{n}條 乙方應依本契約之約定履行第{n}項義務。\n一、交付項目\n二、驗收方式" for n in "一二三四五六")
    assert _titles(_detect(tmp_path, [("document", text)], "contract.docx")) == [f"第{n}條" for n in "一二三四五六"]


def test_english_statute(tmp_path):
    chapters = {1: "Chapter I General Provisions", 4: "Chapter II Firms", 6: "Chapter 2-1 Patent Linkage", 7: "Chapter III Penalties"}
    text = "\n".join(
        (chapters[n] + "\n" if n in chapters else "") + f"Article {n}\nThe term applies to the following:\n1. Drugs\n2. Devices"
        for n in range(1, 9))
    result = _detect(tmp_path, [("document", text)], "act.html")
    assert [h.title for h in result.detected_headings if h.depth == 1] == list(chapters.values())
    assert [h.title for h in result.detected_headings if h.depth == 3] == [f"Article {n}" for n in range(1, 9)]


def test_official_document_sequence_is_kept(tmp_path):
    text = "\n".join([
        "壹、計畫緣起", "內文說明緣起。", "一、背景", "內文說明背景。", "二、目的", "內文說明目的。",
        "貳、執行方式", "內文說明方式。", "一、分工", "內文說明分工。", "（一）甲方", "內文說明甲方。", "（二）乙方", "內文說明乙方。"])
    result = _detect(tmp_path, [("document", text)], "plan.docx")
    assert [h.depth for h in result.detected_headings] == [1, 2, 2, 1, 2, 3, 3]


def test_official_sequence_listed_in_a_contents_page_keeps_its_levels(tmp_path):
    titles = ["一、計畫緣起", "（一）背景", "（二）目的", "二、執行方式", "（一）分工", "三、經費"]
    toc = "\n".join(f"{t} ........ {n}" for n, t in enumerate(titles, 2))
    result = _detect(tmp_path, _pages(toc, *(f"{t}\n這一節的內文說明。" for t in titles)))
    assert result.tier == TIER_TOC_PAGE
    assert [(h.title, h.depth) for h in result.detected_headings] == list(zip(titles, [2, 3, 3, 2, 3, 2]))


def test_restarting_numbers_nest_under_roman_parts_and_appendices(tmp_path):
    toc = """I. INTRODUCTION ...................... 2
Guideline Scope ....................... 2
II. PRINCIPLES ........................ 3
III. ANNEX ............................ 4
1. SPONSOR ............................ 4
1.1 Resources ......................... 4
2. INVESTIGATOR ....................... 5
APPENDICES ............................ 6
Appendix A. BROCHURE .................. 6
A.1 Introduction ...................... 6
A.3 Contents .......................... 6
A.3.1 Title Page ...................... 6
GLOSSARY .............................. 7"""
    sections = _pages(
        toc, f"I. INTRODUCTION\n{BODY}\nGuideline Scope\n{BODY}",
        # 條列式原則沿用同一套編號，但整段是句子，不是標題。
        f"II. PRINCIPLES\n1. Trials should follow the protocol.\n1.1 The rights of participants\nare the most important.\n{BODY}",
        f"III. ANNEX\n{BODY}\n1. SPONSOR\n{BODY}\n1.1 Resources\n{BODY}", f"2. INVESTIGATOR\n{BODY}",
        f"APPENDICES\nAppendix A. BROCHURE\n{BODY}\nA.1 Introduction\n{BODY}\nA.3 Contents\n{BODY}\nA.3.1 Title Page\n{BODY}",
        f"GLOSSARY\n{BODY}",
    )
    result = _detect(tmp_path, sections)
    assert [(h.title, h.depth) for h in result.detected_headings] == [
        ("I. INTRODUCTION", 1), ("Guideline Scope", 2), ("II. PRINCIPLES", 1), ("III. ANNEX", 1),
        ("1. SPONSOR", 2), ("1.1 Resources", 3), ("2. INVESTIGATOR", 2),
        ("APPENDICES", 1), ("Appendix A. BROCHURE", 2), ("A.1 Introduction", 3), ("A.3 Contents", 3),
        ("A.3.1 Title Page", 4), ("GLOSSARY", 1)]


def test_self_check_rejects_a_contents_page_that_the_body_does_not_match(tmp_path):
    # 正文自己的編號接得起來，但和目錄對不上：兩邊至少有一邊是錯的，不猜。
    sections = _pages(REPORT_TOC, *(f"{t}\n{BODY}" for t in (
        "1 Budget", "1.1 Hardware", "1.2 Licences", "2 Schedule", "2.1 Milestones", "3 Risks")))
    assert _detect(tmp_path, sections).tier == TIER_NONE


def test_self_check_rejects_one_heading_covering_most_of_the_text(tmp_path):
    # 排版表格型 DOCX：第 3 節之後的標題抽不出來，全文都掛在「3 劑型」底下。
    text = "1 適應症\n說明。\n1.1 肺癌\n說明。\n2 用法\n說明。\n2.1 劑量\n說明。\n3 劑型\n" + "後面所有章節的內文。" * 50
    assert _detect(tmp_path, [("document", text)], "label.docx").tier == TIER_NONE


@pytest.mark.parametrize("layer", [
    "_outline_headings", "_toc_entries", "_body_lines", "_article_headings", "_dotted_headings",
    "_chinese_headings", "_rejection",
])
def test_every_layer_swallows_its_own_errors(tmp_path, monkeypatch, layer):
    def boom(*_args):
        raise RuntimeError("detector bug")

    monkeypatch.setattr(heading_detect, layer, boom)
    result = detect_structure(tmp_path / "x.pdf", _pages(REPORT_TOC, *REPORT_BODY))
    if layer in ("_outline_headings", "_article_headings", "_chinese_headings"):
        assert result.tier == TIER_TOC_PAGE
    elif layer == "_toc_entries":
        assert result.tier in (TIER_NUMBERING, TIER_NONE)
    else:
        assert result.tier == TIER_NONE


# --- 只有作者設定的標題可用來標章節（2026-12-25 驗收後的裁決） ----------------
# 推測的標題漏抓一個，後面的內文就會掛到前一章；案例都是自行編寫的。

GUESSED_DOCUMENTS = {
    "編號文件後接沒編號的附件": (
        "一、會議目的\n說明本次會議的背景。\n二、討論事項\n各組說明目前進度。\n（一）時程\n預計下個月完成。\n"
        "三、散會\n附件\n附件的內容和散會無關。\n這裡列出各組提供的補充資料。"
    ),
    "編號文件後接沒編號的發言摘要": (
        "一、主席致詞\n感謝各位出席。\n二、報告事項\n說明執行情形。\n（一）經費\n目前執行過半。\n"
        "三、散會\n委員發言摘要\n王委員：建議補充說明。\n李委員：同意辦理。"
    ),
    "句尾沒標點的待辦": "待辦清單\n一、請廠商提供報價\n二、確認測試環境\n三、更新專案時程\n四、安排下次會議",
    "帶子項的待辦": (
        "待辦清單\n1. 準備教育訓練\n2. 確認測試環境\n2.1 申請測試帳號\n2.2 匯入範例資料\n3. 更新專案時程"
    ),
}


@pytest.mark.parametrize("text", GUESSED_DOCUMENTS.values(), ids=GUESSED_DOCUMENTS.keys())
def test_guessed_headings_are_never_usable(tmp_path, text):
    result = _detect(tmp_path, [("document", text)], "minutes.docx")
    # 仍要被偵測到並留在診斷，否則這個測試守不住「推測結果不可用」。
    assert result.tier == TIER_NUMBERING
    assert result.summary()["headings"] >= 3
    assert result.usable_headings == []


def test_headings_backed_by_a_contents_page_are_still_a_guess(tmp_path):
    result = _detect(tmp_path, _pages(REPORT_TOC, *REPORT_BODY))
    assert result.tier == TIER_TOC_PAGE
    assert _titles(result) == REPORT_TITLES
    assert result.usable_headings == []


def test_rejected_author_outline_does_not_make_the_guess_usable(tmp_path):
    # 只有一個標題樣式，退回編號推測：不能因為文件裡有標題樣式就當成作者設定。
    path = _docx(tmp_path / "g.docx", [
        ("會議紀錄", "Heading 1"), ("一、會議目的", None), ("說明。", None),
        ("二、討論事項", None), ("（一）時程", None), ("說明。", None),
    ])
    result = detect_structure(path, ingest.extract_sections(path).sections)
    assert result.tier == TIER_NUMBERING
    assert result.usable_headings == []


def _bookmarked_pdf(path: Path, titles: list[str]) -> Path:
    """每頁一個標題加內文，並有真正的 PDF 書籤。"""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for number, title in enumerate(titles):
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(
            f"BT /F1 12 Tf 72 720 Td ({title}) Tj 0 -20 Td (Body text for this part of the report.) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.add_outline_item(title=title, page_number=number)
    writer.write(str(path))
    return path


@pytest.mark.parametrize("kind", ["pdf_bookmarks", "docx_styles", "html_tags"])
def test_headings_declared_by_the_author_are_usable(tmp_path, kind):
    titles = ["Overview", "Methods", "Results"]
    if kind == "pdf_bookmarks":
        path = _bookmarked_pdf(tmp_path / "a.pdf", titles)
    elif kind == "docx_styles":
        path = _docx(tmp_path / "a.docx", [
            row for t in titles for row in ((t, "Heading 1"), ("Body text for this part.", None))])
    else:
        path = tmp_path / "a.html"
        path.write_text("".join(
            f"<h{n}>{t}</h{n}><p>Body text for this part.</p>" for n, t in enumerate(titles, 1)), encoding="utf-8")
    result = detect_structure(path, ingest.extract_sections(path).sections)
    assert result.tier == TIER_OUTLINE
    assert [h.title for h in result.usable_headings] == titles
