"""Drug notices of 2018-2021 that print their criteria only as comparison tables."""
import json
import re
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
PRINTED = {"2018-174": 31, "2019-93": 32, "2021-26": 16, "2021-189": 1}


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
              if document["version"]["발령일자"] <= "20261227"
              and "세부사항(약제)" in document["version"]["행정규칙명"].replace(" ", "")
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


def test_every_drug_notice_on_the_board_is_collected():
    board = json.loads((ROOT / "data/board_benefit.json").read_text())
    held = {version["발령번호"] for version in json.loads((ROOT / "data/versions.json").read_text())}
    posted = {row["발령번호"] for row in board if row.get("발령번호") and "20180101" <= row["registered"] <= "20261227"
              and "약제" in row["title"] + row["department"]}
    assert posted - held == {"2024-224"}  # the post of 2025-12-24 misprints 2025-224


def test_a_notice_missing_from_the_law_centre_is_read_from_the_board(documents):
    actions = [entry["action"] for entry in documents["2018-253"]["entries"]]
    # The notice counts 6 new, 45 changed and 38 deleted criteria.
    assert (actions.count("신설"), actions.count("변경")) == (6, 45)
    titles = [entry["title"] for entry in documents["2018-253"]["entries"] if entry["action"] == "신설"]
    assert any(title.startswith("Clopidogrel napadisilate") and "(Besylate)" in title for title in titles)


@pytest.mark.parametrize("notice, words", [
    ("2019-171", ["strontium"]), ("2019-191", ["Fosphenytoin"]), ("2020-17", ["Epinephrine", "Phenoxybenzamine"])])
def test_a_deletion_that_only_the_comparison_prints_ends_the_criterion(documents, notice, words):
    deleted = [entry["title"].lower() for entry in documents[notice]["entries"]
               if entry["action"] == "삭제" and "change" in entry]
    for word in words:
        assert any(word.lower() in title for title in deleted), (word, deleted)


def test_the_page_names_the_notice_that_changed_part_of_an_edition():
    from drug_criteria.site.criterion import changes_markup

    page = changes_markup({"changed_by": [{"effective": "20190607", "notice_number": "2019-93", "official_url": "https://www.law.go.kr/x?a=1&b=2"}]})
    assert "2019-06-07부터" in page and "고시 제2019-93호" in page and "a=1&amp;b=2" in page
    assert changes_markup(None) == changes_markup({}) == ""


def test_a_class_heading_stands_over_a_text_that_mentions_the_general_rules():
    from drug_criteria.verify.relations import block_header

    text = "[218] 동맥경화용제\n가나정\n[일반원칙] 항혈전제 범위 내에서 인정함.\n다라정\n허가사항 범위 내에서 인정함."
    entry = {"title": "다라정", "body": "허가사항 범위 내에서 인정함."}
    assert block_header(text, entry, "[218] 동맥경화용제").startswith("[218]동맥경화용제")
    other = text.replace("[일반원칙] 항혈전제", "[219] 항혈전제")
    assert not block_header(other, entry, "[218] 동맥경화용제").startswith("[218]동맥경화용제")


def test_a_renamed_criterion_keeps_one_history(ledger):
    from drug_criteria.contracts.criteria_constants import RENAMED, norm_title
    assert norm_title("219", "Icatibant acetate 주사제 (품명: 피라지르)") == norm_title("219", "Icatibant 주사제 (품명: 피라지르)")
    assert not set(RENAMED) & set(RENAMED.values())
    history = ledger
    assert not set(RENAMED) & set(history)
    days = {key: [row["valid_from"] for row in history[key]] for key in RENAMED.values()}
    assert days["[429]anagrelideacetate"] [:2] == ["20181201", "20191101"]
    assert days["[219]icatibant주사제"][:3] == ["20180901", "20210301", "20241201"]
    assert days["[269]tacrolimus외용제"][:4] == ["20181201", "20190101", "20190401", "20200501"]
    assert "45만/μL 이상" in history["[429]anagrelideacetate"][1]["text"]
    assert "2회분까지" in history["[219]icatibant주사제"][1]["text"]


def test_an_item_starts_on_the_day_its_addendum_names(ledger):
    from drug_criteria.contracts.law_fields import NUMBER
    from drug_criteria.l1.mohw_drug import later_starts, postponing_documents
    from drug_criteria.storage.l1 import read_json
    root, notices = Path("data/normalized"), json.loads(Path("data/versions.json").read_text(encoding="utf-8"))
    found = {}
    for notice in notices:
        document = read_json(root / f"{notice['행정규칙일련번호']}.json")
        for key, source in later_starts(notice, document, postponing_documents(notice, notices, root)).items():
            found[notice[NUMBER], key] = source["effective"]
    assert len(found) >= 20
    assert found["2019-171", "[339]eltrombopagolamine경구제"] == "20190805"
    assert found["2021-194", "[399]avocadosoyaunsaponifiables경구제"] == "20210723"
    assert found["2022-56", "[219]vitisviniferaext.경구제"] == "20220311"
    assert found["2025-169", "[일반원칙]당뇨병용제"] == "20251024"
    assert [row["valid_from"] for row in ledger["[119]pitolisanthydrochloride경구제"]][:1] == ["20220201"]


def test_the_annex_inside_a_notice_file_is_read_whole():
    whole = {}
    for path in Path("data/normalized").glob("*.json"):
        document = json.loads(path.read_text(encoding="utf-8"))
        if "change_rows" in document and not any(item["role"] == "annex" for item in document["attachments"]):
            entries = [entry for entry in document["entries"] if entry["class_no"] and "change" not in entry]
            if entries:
                whole[document["version"]["발령번호"]] = entries
    assert {number: len(entries) for number, entries in whole.items()}.items() >= {
        "2020-195": 4, "2020-217": 6, "2020-244": 9, "2020-265": 11, "2020-271": 1, "2020-305": 7}.items()
    assert all(entry["action"] in {"신설", "변경"} for entries in whole.values() for entry in entries)
    bedaquiline, = [entry for entry in whole["2020-265"] if "bedaquiline" in entry["block_identity"]]
    assert "○ 투여 기준" in bedaquiline["body"] and "어느 하나에 해당" not in bedaquiline["body"]


def test_a_filled_clause_keeps_its_opening_bracket():
    from drug_criteria.l1.drug_changes import fill_same_places
    held = "가. 투여대상 환자\n[복합제] 흡입제 두 가지\n나. 투여기간 12주"
    assert "[복합제] 흡입제" in fill_same_places(
        "가. 투여대상 환자\n(생략)\n나. 투여기간 12주", "가. 투여대상 환자\n(현행과 같음)\n나. 투여기간 24주", held)


def test_a_quote_is_looked_up_in_the_annex_and_not_in_the_table_before_it():
    from drug_criteria.parsing.embedded_annex import annex_text
    assert annex_text("변경대비표\n옛 문구\n[별지 2]\nⅡ. 약제 2. 약제별\n새 문구") == "[별지 2]\nⅡ. 약제 2. 약제별\n새 문구"
    assert annex_text("[별지 1]\n[변경]\n문구") == "[별지 1]\n[변경]\n문구"


def test_a_start_day_for_an_item_that_is_not_found_leaves_the_days_open(documents, tmp_path):
    from drug_criteria.l1.mohw_drug import unread_starts
    assert not [number for number, document in documents.items()
                if document["version"]["발령일자"] <= "20261227" and unread_starts(document["version"], document)]
    document = json.loads(json.dumps(documents["2024-100"]).replace("GnRH agonist", "GnRH other"))
    document["entries"] = [entry for entry in document["entries"] if "gnrh" not in entry["block_identity"]]
    assert unread_starts(document["version"], document) == ["20250101"]
    (tmp_path / "2100000241950.json").write_text(json.dumps(document), encoding="utf-8")
    ledger, _ = consolidate_notices([document["version"]], tmp_path)
    rows = [{**row, "revision_id": str(index)} for index, history in enumerate(ledger.values()) for row in history]
    assert all(row["source"].get("start_unread") and "partial" not in row["source"] for row in rows)
    members = list(drug_date_members(rows, "20261227"))
    assert members and {member["unverified_from"] for member in members} == {"20240601"}


def test_a_criterion_whose_left_out_clauses_are_shown_is_in_force(ledger):
    for key in ("[249]난포자극호르몬(fsh)주사제", "[249]menotrophin주사제"):
        rows = [{**row, "revision_id": str(index)} for index, row in enumerate(ledger[key])]
        member = next(member for member in drug_date_members(rows, "20261227") if member["valid_from"] == "20220501")
        assert member["kind"] == "operative" and "partial" not in member and member["proof"]


@pytest.mark.parametrize("notice, printed, misread, day", [
    ("2022-56", "s-adenosyl-l-methionine", "s-adenosine-l-methionine", "20220311"),
    ("2019-252", "clonidine", "clonidin", "20191205"),
    ("2024-211", "nirmatrelvir", "nirmatrelvr", "20241025"),
    ("2024-211", "본인부담 경감", "본인부담금 경감", "20241025"),
])
def test_one_item_that_is_not_found_among_several_leaves_the_days_open(documents, notice, printed, misread, day):
    from drug_criteria.l1.mohw_drug import unread_starts
    document = json.loads(json.dumps(documents[notice]))
    for entry in document["entries"]:
        if entry["action"] in {"notice", "other"}:
            entry["body"] = re.sub(re.escape(printed), misread, entry["body"], flags=re.I)
    assert document != documents[notice]
    assert unread_starts(document["version"], document) == [day]


def test_a_clause_without_a_day_is_seen_past_a_full_stop_in_a_name(documents):
    from drug_criteria.l1.mohw_drug import _addendum_days
    document = json.loads(json.dumps(documents["2022-56"]))
    for entry in document["entries"]:
        if entry["action"] in {"notice", "other"}:
            entry["body"] = re.sub(r"2022년\s*3월\s*1[01]일부터", "협상이 완료된 날의 다음날부터", entry["body"])
    assert None in [day for _, day, _ in _addendum_days(document)]


def test_an_annex_that_no_file_carries_leaves_the_days_open(documents):
    from drug_criteria.l1.mohw_drug import unread_starts
    document = json.loads(json.dumps(documents["2021-194"]))
    for attachment in document["attachments"]:
        attachment["original_name"] = attachment["original_name"].replace("별지2", "별지")
    assert unread_starts(document["version"], document) == ["20210723"]


def test_a_day_without_a_year_is_read_from_the_issue_of_the_notice(ledger, documents):
    from drug_criteria.l1.mohw_drug import unread_starts
    for key in ("[629]nirmatrelvir+ritonavir경구제", "[629]remdesivir주사제",
                "[일반원칙]코로나바이러스감염증-19(covid-19)치료제관련본인부담경감등"):
        assert ledger[key][0]["valid_from"] == "20241025"
    assert [row["valid_from"] for row in ledger["[142]pegcetacoplan주사제"]][:1] == ["20241101"]
    document = json.loads(json.dumps(documents["2024-211"]))
    for entry in document["entries"]:
        if entry["action"] in {"notice", "other"}:
            entry["body"] = re.sub(r"10월\s*25일부터", "협상이 완료된 날의 다음날부터", entry["body"])
    assert unread_starts(document["version"], document) == ["날짜 없음"]
