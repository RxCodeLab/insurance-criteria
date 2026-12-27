import json
import re
from pathlib import Path

import pytest

from drug_criteria.contracts import carried_criteria
from drug_criteria.contracts.carried_criteria import SEQUENCES, VERSIONS, carried
from drug_criteria.parsing.criteria_annex import parse_annex_entries
from drug_criteria.site.criterion import reprinted
from drug_criteria.storage.collection import history_start


DATA = Path(__file__).parents[1] / "data"
NOTICES = json.loads(Path(carried_criteria.__file__).with_suffix(".json").read_text(encoding="utf-8"))["notices"]


def normalized(sequence):
    return json.loads((DATA / "normalized" / f"{sequence}.json").read_text(encoding="utf-8"))


def criteria(document):
    return [entry for entry in document["entries"] if entry["action"] != "notice"]


def test_each_older_notice_holds_only_the_criteria_no_later_notice_names():
    listed = json.loads((DATA / "versions.json").read_text(encoding="utf-8"))
    assert listed[:len(VERSIONS)] == VERSIONS
    named = {}
    for notice in NOTICES:
        document = normalized(notice["version"]["행정규칙일련번호"])
        assert document["version"] == notice["version"]
        expected = sorted(name for pages in notice["criteria"].values() for name in pages)
        assert sorted(entry["block_identity"] for entry in criteria(document)) == expected
        named.update(dict.fromkeys(expected, notice["version"]["발령번호"]))
    assert len(named) == 144
    for version in listed:
        if version["행정규칙일련번호"] not in SEQUENCES:
            again = named.keys() & {entry["block_identity"] for entry in criteria(normalized(version["행정규칙일련번호"]))}
            assert not again, (version["발령번호"], again)


def test_older_texts_hold_no_page_numbers_and_no_shortened_parts():
    for notice in NOTICES:
        for entry in criteria(normalized(notice["version"]["행정규칙일련번호"])):
            assert entry["body"].strip() and not re.search(
                r"^\s*[-－]\s*\d+\s*[-－]\s*$|생\s*략|현행과\s*같음|^구\s*분$", entry["body"], re.M), entry["title"]


def test_an_annex_that_lost_a_criterion_stops_the_reading():
    sha256, pages = next(iter(NOTICES[1]["criteria"].items()))
    attachment = {"sha256": sha256, "original_name": "별지.hwp"}
    row = {"index": 0, "layout": True, "cells": [{"row": 1, "col": 0, "text": "약제"}, {"row": 1, "col": 1, "text": "인정함."}]}
    entries = [{"block_identity": name, "class_no": "439", "title": "약제", "body": "인정함.", "tables": [row]} for name in pages]
    read, record = carried([*entries, {"block_identity": "[111]다른기준"}], {"table_count": 9, "unattached_tables": [row]}, attachment)
    assert read == entries and record == {"table_count": 1, "unattached_tables": []}
    with pytest.raises(ValueError, match="표 칸을 찾지 못했습니다"):
        carried([{**entry, "tables": []} for entry in entries], {}, attachment)
    with pytest.raises(ValueError, match="찾지 못했습니다"):
        carried([{"block_identity": "[111]다른기준"}], {}, attachment)
    others = [{"block_identity": "[111]다른기준"}]
    assert carried(others, {}, {"sha256": "0" * 64})[0] is others


def test_the_table_cell_decides_where_the_page_text_runs_on():
    sha256, pages = next(iter(NOTICES[1]["criteria"].items()))
    table = {"index": 0, "layout": True, "cells": [{"row": 1, "col": 0, "text": "[232]\nLafutidine 경구제\n(품명∶스토가정10밀리그램)"},
                                       {"row": 1, "col": 1, "text": "요양급여를 인정함."}]}
    heading = {"index": 1, "cells": [{"row": 0, "col": 0, "text": "233"}, {"row": 0, "col": 1, "text": "건위소화제"}]}
    entry = {"block_identity": next(iter(pages)), "class_no": "232", "title": "Lafutidine 경구제 (품명:스토가정10", "source_body": "",
             "body": "밀리그램)\n요양급여를 인정함.\n[표] 233 건위소화제", "tables": [table, heading], "line_cells": [0, 0, 0]}
    (read,), _ = carried([entry], {}, {"sha256": sha256, "original_name": "별지.hwp"})
    assert read == {"block_identity": entry["block_identity"], "class_no": "232", "title": entry["title"],
                    "body": "요양급여를 인정함.", "tables": [table], "line_cells": [-1]}


def test_no_older_text_runs_on_into_the_next_heading():
    for notice in NOTICES:
        for entry in criteria(normalized(notice["version"]["행정규칙일련번호"])):
            assert "형태: 목록표 (열: 열 1, 열 2, 열 3" not in entry["body"] and "<삭제>" not in entry["body"], entry["title"]


def test_older_notices_do_not_move_the_day_the_history_starts(tmp_path):
    version = {**VERSIONS[0], "행정규칙일련번호": "2100000107740", "시행일자": "20180101"}
    (tmp_path / "versions.json").write_text(json.dumps([*VERSIONS, version]), encoding="utf-8")
    for item in [*VERSIONS, version]:
        folder = tmp_path / "raw" / item["행정규칙일련번호"]
        folder.mkdir(parents=True)
        (folder / "meta.json").write_text(json.dumps({"complete": True, "version": item}), encoding="utf-8")
    assert history_start(tmp_path, "mohw_drug", "20261227") == "20180101"


ANNEX = "Ⅱ. 약제 2. 약제별 세부인정기준 및 방법 [변경]\n\n[614] 주로 그람양성균, 리케치아, 비루스에 작용하는 것\n구 분\n세부인정기준 및 방법\nErythromycin 경구제\n(품명: 보령에릭캡슐)\n"


def test_a_change_whose_whole_text_is_deleted_is_a_deletion():
    attachment = {"ordinal": 1, "sha256": "1" * 64}
    for body, action in (("< 삭   제 >", "삭제"), ("허가사항 범위 내에서 요양급여를 인정함.", "변경")):
        entry, = parse_annex_entries(ANNEX + body, attachment)[0]
        assert (entry["action"], entry["body"]) == (action, body)


def test_a_page_number_between_wide_dashes_is_not_text():
    text = ANNEX + "허가사항 범위 내에서 아래와 같은 기준으로 투여 시\n－66－\n요양급여를 인정함."
    entry, = parse_annex_entries(text, {"ordinal": 1, "sha256": "1" * 64})[0]
    assert entry["body"] == "허가사항 범위 내에서 아래와 같은 기준으로 투여 시\n요양급여를 인정함."


def test_a_criterion_listed_as_new_again_with_the_same_text_is_a_reprint():
    first = {"action": "신설", "effective_date": "20251001", "body": "허가사항 범위 내에서\n인정함."}
    again = {"action": "신설", "effective_date": "20251101", "body": "허가사항 범위  내에서 인정함."}
    assert reprinted(again, [again, first]) and not reprinted(first, [again, first])
    assert not reprinted({**again, "body": "4주기까지 인정함."}, [again, first])
    assert not reprinted(again, [again, {**first, "action": "삭제"}])


def test_a_board_notice_links_to_its_own_post_everywhere():
    from drug_criteria.contracts.notice_links import board_file, notice_page
    from drug_criteria.site.criterion import record_source
    from drug_criteria.site.source_manifest import official_receipt_url
    from drug_criteria.verify.law import _validate_normalized_links

    page = notice_page("mohw-321702")
    assert page.startswith("https://www.mohw.go.kr/board.es?") and page.endswith("list_no=321702")
    assert notice_page("2100000288992").endswith("/LSW/admRulLsInfoP.do?admRulSeq=2100000288992")
    assert record_source({"sequence": "mohw-321702"})[0] == page and official_receipt_url("mohw_drug", page)
    file = "https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=321702&seq=2"
    assert board_file("mohw-321702", file) and not board_file("mohw-321814", file) and not board_file("2100000288992", file)
    assert not board_file("mohw-321702", file + "&key=1")
    _validate_normalized_links({"source_url": file}, {file})


def test_every_older_criterion_is_in_force_today_and_unknown_before_its_notice():
    from drug_criteria.contracts.coverage_dates import member_state
    from drug_criteria.l1.drug_evidence import publication_drug_rows
    from drug_criteria.verify.coverage import drug_date_members

    rows = publication_drug_rows(DATA, json.loads((DATA / "coverage" / "ledger_successions.json").read_text(encoding="utf-8")))
    members = {member["item_id"]: member for member in drug_date_members(rows, "20261226")
               if member["revision_id"] in SEQUENCES}
    names = {name for notice in NOTICES for pages in notice["criteria"].values() for name in pages}
    assert len(members) == len(names) == 144
    for item, member in members.items():
        assert member_state(member, "20261226") == member_state(member, member["valid_from"]) == "시행 중", item
        assert member_state(member, "20130831") in {"해당일 확인 불가", "시행 전"}, item


def test_the_notice_that_calls_its_text_column_revised_is_read():
    text = "Ⅱ. 약제 1. 일반원칙 [변경]\n[일반원칙]\n구 분\n개 정\n고지혈증치료제\n허가사항 범위 내에서 인정함.\n"
    entries, *_ = parse_annex_entries(text, {"ordinal": 1, "sha256": "0" * 64, "original_name": "별지.hwp"})
    assert [(entry["action"], entry["title"], entry["body"]) for entry in entries] == [
        ("변경", "고지혈증치료제", "허가사항 범위 내에서 인정함.")]
