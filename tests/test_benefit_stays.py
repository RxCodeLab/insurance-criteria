import json
import re
from pathlib import Path

import pytest

from drug_criteria.contracts.paths import BENEFIT_STAYS
from drug_criteria.contracts.site_series import series_evidence, stay_line
from drug_criteria.l1.benefit_records import make_revision
from drug_criteria.l1.benefit_stays import apply_stays, checked_stays
from drug_criteria.l1.mohw_benefit import verify_revisions
from drug_criteria.verify.series import series_document

ITEM = "mohw_benefit:" + "a" * 24


def edition(start, end, notice, text, action="변경"):
    source = {"notice_no": notice, "sequence": "2100000000001", "attachment_ordinal": 1, "attachment_sha256": "a" * 64,
              "locator": {"table": 1, "rows": [1]}, "url": "https://www.law.go.kr/x", "issued": start, "item": ""}
    entry = {"제목": "검사 기준", "path": ["Ⅰ. 행위"]}
    return dict(make_revision(ITEM, entry, start, text, action, source), valid_to=end)


def linked(*rows):
    for index, row in enumerate(rows):
        row["supersedes"] = rows[index - 1]["revision_id"] if index else None
    return list(rows)


def stay(**changes):
    return {"notice_no": "2024-2", "items": [ITEM], "from": "20241129", "until": None, "prior_applies": True,
            "post": "1483793", "finding": "확인", "reviewed_on": "20261225", **changes}


def run(history, claim):
    histories, outcomes, observations = {ITEM: history}, {1: {"outcome": "applied", "revision_id": history[-1]["revision_id"]}}, []
    apply_stays(histories, [claim], outcomes, observations)
    rows = histories.get(ITEM, [])
    verify_revisions(rows)
    return rows, outcomes[1], observations


def test_a_stay_before_the_start_leaves_the_earlier_wording_in_force():
    history = linked(edition("20190901", "20241201", "2019-1", "이전 기준", "신설"), edition("20241201", None, "2024-2", "새 기준"))
    rows, outcome, observations = run(history, stay())
    assert [(row["valid_from"], row["valid_to"], row["text"]) for row in rows] == [("20190901", None, "이전 기준")]
    assert outcome == {"outcome": "unresolved", "reason": "집행정지로 적용되지 않음"}
    assert observations[0]["text"] == "새 기준"
    entry, = series_document(rows[0], "mohw_benefit", attachment_name="고시.hwpx")["entries"]
    assert entry["action"] == "신설"
    assert series_evidence(entry, str)[0] == "고시 제2024-2호의 변경이 집행정지(20241129 결정)되어 변경 전 기준이 적용됨. 20261225까지 해제 안내 없음"


def test_a_new_criterion_that_never_applied_is_not_listed():
    rows, _, observations = run(linked(edition("20241201", None, "2024-2", "새 기준", "신설")), stay())
    assert rows == [] and len(observations) == 1


def test_a_stay_after_the_start_ends_a_criterion_that_had_none_before_it():
    history = linked(edition("20241001", None, "2024-2", "점수에 포함됨", "신설"))
    rows, outcome, observations = run(history, stay(prior_applies=False, effect="한시적 비급여로 실시할 수 있음"))
    assert [(row["valid_from"], row["valid_to"], row["status"]) for row in rows] == [
        ("20241001", "20241129", "in_force"), ("20241129", None, "deleted")]
    assert outcome["outcome"] == "applied" and not observations
    entry, = series_document(rows[1], "mohw_benefit", attachment_name="고시.hwpx")["entries"]
    assert entry["action"] == "집행정지"
    assert series_evidence(entry, str)[0] == (
        "고시 제2024-2호 중 이 기준이 집행정지되어 20241129부터 적용되지 않음 (한시적 비급여로 실시할 수 있음). "
        "20261225까지 해제 안내 없음")


def test_a_lifted_stay_brings_the_wording_back():
    history = linked(edition("20240101", "20260301", "2024-2", "점수에 포함됨", "신설"), edition("20260301", None, "2026-1", "다음 기준"))
    rows, _, _ = run(history, stay(until="20260206", prior_applies=False, lift_post="1489011"))
    assert rows[1]["source"]["stay"]["url"] != rows[2]["source"]["stay"]["url"]
    assert [(row["valid_from"], row["valid_to"], row["text"]) for row in rows] == [
        ("20240101", "20241129", "점수에 포함됨"), ("20241129", "20260206", ""),
        ("20260206", "20260301", "점수에 포함됨"), ("20260301", None, "다음 기준")]
    entry, = series_document(rows[2], "mohw_benefit", attachment_name="고시.hwpx")["entries"]
    assert entry["action"] == "집행정지 해제"
    assert series_evidence(entry, str)[0] == "20241129부터 집행정지되었다가 20260206 해제되어 다시 적용됨"


def test_an_amendment_after_a_stay_does_not_borrow_the_stayed_wording():
    borrowed = edition("20270201", None, "2027-1", "1. 정지된 조항\n2. 새 조항")
    borrowed["source"]["clause_evidence"] = {"notice_no": "2024-2"}
    whole = edition("20270201", None, "2027-1", "전부 새로 쓴 기준")
    for later, doubted in ((borrowed, "20270201"), (whole, None)):
        history = linked(edition("20190901", "20241201", "2019-1", "이전 기준", "신설"),
                         edition("20241201", "20270201", "2024-2", "정지된 기준"), later)
        rows, _, _ = run(history, stay())
        assert [(row["valid_from"], row["valid_to"], row["source"].get("unverified_from")) for row in rows] == [
            ("20190901", "20270201", None), ("20270201", None, doubted)]


def test_an_amendment_that_could_not_be_read_casts_doubt_on_the_wording_in_force():
    history = linked(edition("20190901", "20241201", "2019-1", "이전 기준", "신설"), edition("20241201", None, "2024-2", "정지된 기준"))
    history[1]["source"].update(end_unknown=True, unverified_from="20270201")
    rows, _, _ = run(history, stay())
    assert [(row["text"], row["source"]["unverified_from"]) for row in rows] == [("이전 기준", "20270201")]


def test_a_stay_that_no_longer_matches_the_history_stops_the_build():
    with pytest.raises(ValueError, match="집행정지된 개정을"):
        run(linked(edition("20240101", None, "2024-9", "기준", "신설")), stay())
    with pytest.raises(ValueError, match="형식"):
        checked_stays([stay(until="20240101", lift_post="1489011")])
    with pytest.raises(ValueError, match="형식"):
        checked_stays([stay(until="20260206")])


def test_the_reviewed_list_is_well_formed():
    claims = checked_stays(json.loads(BENEFIT_STAYS.read_bytes()))
    assert all(re.search(r"\d{4}\.\d{1,2}\.\d{1,2}\.", claim["finding"]) for claim in claims)


def test_the_sentences_match_the_browser():
    cases = json.loads((Path(__file__).parent / "fixtures/stay_lines.json").read_bytes())
    for stay_record, line in cases:
        assert stay_line(stay_record, lambda day: f"{day[:4]}-{day[4:6]}-{day[6:]}") == line
