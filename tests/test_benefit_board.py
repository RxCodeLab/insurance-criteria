"""Notices the law centre leaves out are read from the Ministry's board, and a night without the board loses none."""
import json

import pytest

from drug_criteria.contracts.notice_links import notice_sequence, notice_url
from drug_criteria.infra.common import TransportError
from drug_criteria.sources.law import benefit, benefit_board
from drug_criteria.verify.coverage import official_endpoint


RULE = "「요양급여의 적용기준 및 방법에 관한 세부사항」 일부개정"
LAW = [{"행정규칙일련번호": "2100000271858", "시행일자": "20260101", "발령일자": "20251230", "발령번호": "2026-246",
        "행정규칙명": benefit.RULE_NAME}]


def listing(rows, page=1, last=1):
    cells = "".join(
        f'<tr><td data-label="발령번호">{number}</td><td data-label="제목"><a href="/board.es?mid=a10409020000&amp;bid=0026'
        f'&amp;act=view&amp;list_no={post}">[고시] {title}</a></td><td data-label="등록일">{day}</td></tr>'
        for post, number, title, day in rows)
    return f'<p class="current">페이지 <strong>{page}</strong>/<b>{last}</b></p><table>{cells}</table>'


def page(post, department, issued, files):
    links = "".join(f'<a href="/boardDownload.es?bid=0026&amp;list_no={post}&amp;seq={seq}" title="{name}">받기</a>'
                    for seq, name in enumerate(files, 1))
    return (f'<li><strong>담당부서</strong><span>{department}</span></li><li><strong>제.개정일</strong><span>{issued}</span></li>'
            f'<div class="contents">본문</div><div class="file">{links}</div>')


@pytest.fixture
def board(monkeypatch):
    rows = [("1492722", "제2026-250호", RULE, "2026-11-30"), ("1488425", "제2025-246호", RULE, "2025-12-30"),
            ("1488892", "고시아님", RULE + " 집행정지 연장 안내", "2026-01-29"),
            ("345442", "2018-147", "요양급여의 적용기준 및 방법에 관한 세부사항(약제) 일부개정", "2018-07-19"),
            ("350001", "2019-1", "의료급여수가의 기준 세부사항", "2019-01-02"), ("300000", "2017-1", RULE, "2017-01-02")]
    notice = "(제2026-250호) 「요양급여의 적용기준 및 방법에 관한 세부사항」 일부개정.hwpx"
    pages = {"1492722": page("1492722", "보험급여과", "2026-11-30", [notice, "질의응답 (요양급여의 적용기준 및 방법에 관한 세부사항).hwp"]),
             "1488425": page("1488425", "보험급여과", "2025-12-30", ["요양급여의 적용기준 및 방법에 관한 세부사항.hwpx"]),
             "1488892": page("1488892", "보험급여과", "", []),
             "345442": page("345442", "보험약제과", "2018-07-19", ["요양급여의 적용기준 및 방법에 관한 세부사항.hwp"])}
    asked = []

    def get(url):
        asked.append(url)
        return (listing(rows) if "act=list" in url else pages[url.rsplit("list_no=", 1)[1]]).encode()

    monkeypatch.setattr(benefit_board, "effective_day", lambda html, post, get: "20261201")
    return get, asked


def test_only_the_missing_benefit_notice_is_added(board):
    get, asked = board
    missing, posts = benefit_board.board_versions(LAW, [], get)
    assert missing == [{"행정규칙일련번호": "mohw-1492722", "시행일자": "20261201", "발령일자": "20261130",
                        "발령번호": "2026-250", "행정규칙명": benefit.RULE_NAME}]
    # The law centre's 2026-246 is the Ministry's 2025-246 of the same day; a stay notice and a drug notice are no gap.
    assert [row["post"] for row in posts] == ["345442", "1488425", "1488892", "1492722"]
    asked.clear()
    assert benefit_board.board_versions(LAW, json.loads(json.dumps(posts)), get) == (missing, posts)
    assert all("act=list" in url for url in asked), "a post read once is not read again"


def test_question_sheets_are_not_taken_for_the_notice(board):
    (ordinal, url, name), = benefit_board.board_attachments({"행정규칙일련번호": "mohw-1492722"}, board[0])
    assert (ordinal, name[:13]) == (1, "(제2026-250호) ")


def test_a_file_name_without_the_particle_still_names_the_rule():
    assert benefit_board.RULE_LETTERS in benefit_board.letters("(제2018-101호) 요양급여 적용기준 및 방법에 관한 세부사항 일부개정.hwp")
    assert benefit_board.RULE_LETTERS not in benefit_board.letters("요양급여비용 청구방법 세부사항.hwp")


def test_a_stay_posted_since_the_last_review_marks_the_notice_it_names(capsys, monkeypatch):
    rows = [("1500001", "고시아님", RULE + " 집행정지 해제 안내", "2026-12-25"),
            ("1500000", "안내", "「약제 급여 목록 및 급여 상한금액표」 집행정지 안내", "2027-01-04"),
            ("1488892", "고시아님", RULE + " 집행정지 연장 안내", "2026-12-25")]
    stays = [{"reviewed_on": "20261225", "post": "1488892"}]
    page = ('<title>제2020-1호</title><article class="board_view"><h2>' + RULE + ' (고시 제2026 - 0247호) 집행정지</h2>'
            '<p>고시 제2026-247호, 제2024-33호</p></article><a>이전글 제2026-250호</a>')
    waiting = benefit_board.unreviewed_stays(stays, lambda url: (listing(rows) if "act=list" in url else page).encode())
    assert [(row["post"], row["stay_of"]) for row in waiting] == [("1500001", ["2024-33", "2026-247"])]
    monkeypatch.setattr(benefit, "board_versions", lambda *_: ([], [{"post": "1500001"}, {"post": "7"}]))
    monkeypatch.setattr(benefit, "unreviewed_stays", lambda _: waiting)
    _, posts = benefit.with_board_notices(LAW, LAW, [], stays)
    assert posts == [{"post": "7"}, *waiting]
    # Once it has been reviewed, the mark of the last run goes away.
    listed = {"post": "1500001", "number": "고시아님", "title": RULE + " 집행정지 해제 안내", "registered": "20261225"}
    monkeypatch.setattr(benefit_board, "rule_posts", lambda _: [listed])
    known = [{**listed, "department": "보험급여과", "stay_of": ["2026-247"]}]
    assert benefit_board.board_versions(LAW, known, None)[1] == [{**listed, "department": "보험급여과"}]
    assert "집행정지 안내 검토 대기 20261225" in capsys.readouterr().out


def test_a_post_that_cannot_be_read_stops_the_collection():
    row = {"post": "1", "number": "", "registered": "20270105", "title": RULE + " 일부개정"}
    html = page("1", "보험급여과", "2027-01-05", ["요양급여의 적용기준 및 방법에 관한 세부사항.hwpx"])
    with pytest.raises(ValueError, match="발령번호"):
        benefit_board.read_post(row, html)
    assert "발령번호" not in benefit_board.read_post({**row, "number": "고시아님"}, html)
    assert "발령번호" not in benefit_board.read_post({**row, "title": RULE + " 집행정지 안내"}, html)


def test_an_earlier_number_printed_by_mistake_is_not_the_earlier_notice():
    held = [{"발령번호": "2026-247", "발령일자": "20261130"}]
    assert benefit_board.same_notice({"발령번호": "2026-247", "발령일자": "20261231"}, held)
    assert not benefit_board.same_notice({"발령번호": "2026-247", "발령일자": "20271125"}, held)


def test_an_unreachable_board_keeps_the_stored_notices(monkeypatch, capsys):
    stored = {"행정규칙일련번호": "mohw-1492722", "시행일자": "20261201", "발령일자": "20261130", "발령번호": "2026-250",
              "행정규칙명": benefit.RULE_NAME}

    def down(*_args):
        raise TransportError("GET 요청 실패", "timeout")

    monkeypatch.setattr(benefit, "board_versions", down)
    versions, posts = benefit.with_board_notices(LAW, [*LAW, stored], [{"post": "1492722"}])
    assert versions == [stored, *LAW] or versions == [*LAW, stored]
    assert posts == [{"post": "1492722"}] and "지난 수집 목록을 유지" in capsys.readouterr().err


def test_the_law_centre_takes_over_a_board_notice():
    stored = {"행정규칙일련번호": "mohw-1488425", "시행일자": "20260101", "발령일자": "20251230", "발령번호": "2026-246",
              "행정규칙명": benefit.RULE_NAME}
    benefit.verify_lineage([stored], LAW, [])
    with pytest.raises(ValueError, match="mohw-1"):
        benefit.verify_lineage([dict(stored, 행정규칙일련번호="mohw-1", 발령번호="2026-1")], LAW, [])


def test_each_notice_links_to_its_own_official_page():
    assert notice_url("2100000271858") == "https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100000271858"
    assert notice_url("mohw-1492722") == (
        "https://www.mohw.go.kr/board.es?mid=a10409020000&bid=0026&act=view&list_no=1492722")
    official_endpoint(notice_url("mohw-1492722"))
    assert not notice_sequence("mohw-") and not notice_sequence("1492722x")
