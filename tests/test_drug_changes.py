"""Drug notices of 2018-2021 that print their criteria only as comparison tables."""
import json
from pathlib import Path

import pytest

from drug_criteria.ingest.drug import notice_change_rows
from drug_criteria.l1.drug_changes import complete_changes, completed, start_days
from drug_criteria.l1.mohw_drug import changed_between, consolidate_notices
from drug_criteria.storage.normalized import load_normalized
from drug_criteria.verify.coverage import drug_date_members
from drug_criteria.verify.law import change_errors


ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw"
# Items that the notice or its statement of reasons counts.
PRINTED = {"2018-174": 31, "2019-93": 32, "2021-26": 16, "2020-271": 1, "2021-189": 1}


@pytest.fixture(scope="module")
def documents():
    return {document["version"]["발령번호"]: document for document in load_normalized(ROOT / "data/normalized")}


@pytest.fixture(scope="module")
def ledger():
    versions = json.loads((ROOT / "data/versions.json").read_text())
    return consolidate_notices(versions, ROOT / "data/normalized")[0]


def folder(document):
    version = document["version"]
    return RAW / f"{version['시행일자']}_{version['발령번호']}"


@pytest.mark.parametrize("notice", PRINTED)
def test_every_printed_item_is_read(documents, notice):
    document = documents[notice]
    rows = notice_change_rows(folder(document), document["attachments"])
    assert len(rows) == PRINTED[notice]
    assert rows == document["change_rows"]
    done = [entry for entry in document["entries"] if "change" in entry]
    assert len(done) + len(document["textless_changes"]) == len(rows)


def test_a_drug_notice_without_an_annex_is_never_left_unread(documents):
    unread = [notice for notice, document in documents.items()
              if "세부사항(약제)" in document["version"]["행정규칙명"].replace(" ", "")
              and not any(entry["class_no"] for entry in document["entries"]) and not document.get("textless_changes")]
    assert unread == ["2026-230"]  # words of act criteria and a form, no drug criterion


def test_stored_changes_are_what_the_notices_give(documents):
    assert complete_changes([json.loads(json.dumps(document)) for document in documents.values()]) == []


def test_an_item_starts_on_the_day_the_addendum_gives_it(documents):
    def day(notice, word):
        document = documents[notice]
        rows = document["change_rows"]
        return next(day for row, day in zip(rows, start_days(document, rows)) if word in row["title"])

    assert day("2019-21", "Ivy leaf") == day("2019-21", "Somatropin") == "20190213"
    assert day("2019-21", "Idarucizumab") == "20190201"
    assert day("2019-93", "Ivabradine") == "20190701"
    assert day("2019-69", "") is None


def test_no_edition_is_in_force_past_a_change_that_a_notice_made(ledger, documents):
    members = {}
    for history in ledger.values():
        rows = [{**row, "revision_id": str(index), "valid_to": history[index + 1]["valid_from"] if index + 1 < len(history) else None}
                for index, row in enumerate(history)]
        for member in drug_date_members(rows, "20261227"):
            members.setdefault(member["item_id"], []).append(member)
    checked = 0
    for document in documents.values():
        for change in document.get("textless_changes", ()):
            for item in {change["item_id"], change["previous_item_id"]}:
                for member in members.get(item, ()):
                    if change["effective"] and member["valid_from"] < change["effective"] and (
                            member["valid_to"] is None or change["effective"] < member["valid_to"]):
                        assert member["unverified_from"] <= change["effective"]
                        assert any(note["official_url"] for note in member["changed_by"])
                        checked += 1
    assert checked >= 20
    ledipasvir = next(rows for item, rows in members.items() if "ledipasvir" in item)
    first = next(member for member in ledipasvir if member["valid_from"] == "20180601")
    assert first["unverified_from"] == "20190607" or first["valid_to"] == "20190607"


def test_omitted_lines_are_not_taken_from_a_text_that_a_notice_had_changed(ledger):
    edition = next(row for row in ledger["[일반원칙]경구용만성b형간염치료제"] if row["valid_from"] == "20220501")
    assert "restored_from" not in edition["source"] and edition["source"]["partial"]
    assert changed_between([], edition, None) == []


HELD = "허가사항 범위 내에서 인정함.\n 가. 성인 환자에게 투여한 경우\n 나. 소아 환자에게 투여한 경우\n 다. 최대 12주까지 인정"


def test_a_clause_left_out_is_filled_only_when_the_old_column_gives_the_held_text():
    old = "허가사항 범위 내에서 인정함.\n 가. ~ 나. (생략)\n 다. 최대 12주까지 인정"
    new = "허가사항 범위 내에서 인정함.\n 가. ~ 나. (현행과 같음)\n 다. 최대 24주까지 인정"
    text, method = completed(old, new, HELD)
    assert method == "same_places" and text == HELD.replace("12주", "24주")
    assert completed(old, new, HELD.replace("최대 12주", "최대 8주")) is None
    assert completed(old, new, None) is None


def test_words_struck_inside_a_line_leave_the_text_open():
    new = "고칼슘혈증이 동반된(삭제) 이차성 부갑상선 기능항진증을 보이는 투석중인 만성신부전 환자에게 투여한 경우"
    assert completed(HELD, new, HELD) is None


@pytest.mark.parametrize("spoil", ("body", "row", "missing"))
def test_the_source_check_finds_a_changed_edition(documents, spoil):
    document = json.loads(json.dumps(documents["2021-26"]))
    everything = {item["version"]["행정규칙일련번호"]: item for item in documents.values()}
    assert change_errors(document, folder(document), everything) == []
    entry = next(entry for entry in document["entries"] if "change" in entry)
    if spoil == "body":
        entry["body"] += "\n 라. 비급여로 투여한 경우"
    elif spoil == "row":
        document["change_rows"][0]["new_text"] += "가"
    else:
        document["entries"].remove(entry)
    assert change_errors(document, folder(document), everything)
