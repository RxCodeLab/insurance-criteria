import json
import os
import runpy
import subprocess
from pathlib import Path

import pytest

from drug_criteria.search.local import Candidates, rank_published
from drug_criteria.search.query_shape import parse_query
from drug_criteria.site.source_manifest import encoded, manifest


def test_normalized_compound_queries_match_browser():
    queries = ["자473가（１）（다） 2022‑09‑01", "carboplatin 소세포폐암 1차", "자658주1 250650 250651",
               "치료재료 C6411123 2020-09-01 목록 적용 자료", "2020년 11월 1일 치료재료 전체판 수록 여부",
               "ＣＯＩＬ Ⅳ", "V193 자658주1 선별급여와 산정특례", "V193 자658주1 본인부담 20260706",
               "20260231 알 수 없는 문구", "2026-12-13"]
    probe = (
        "const s=require('./drug_criteria/site/assets/search-core.js');"
        "const d=require('./drug_criteria/site/assets/coverage-date.js');"
        "console.log(JSON.stringify(JSON.parse(process.argv[1]).map(q=>s.parseQuery(q,'20261212',d.valid))));"
    )
    actual = json.loads(subprocess.check_output(["node", "-e", probe, json.dumps(queries)], text=True))
    assert actual == [parse_query(query, "20261212") for query in queries]
    assert actual[0]["codes"] == ["자473가(1)(다)"]
    assert actual[0]["day"] == "20220901"
    assert actual[1]["literal"] == "carboplatin"
    assert actual[1]["filters"] == {"cancer": "소세포폐암", "line": "1차"}
    assert actual[3]["codes"] == ["c6411123"]
    assert actual[4]["day"] == "20201101"
    assert actual[-2]["day"] == actual[-1]["day"] == "20261212"


def test_group_filters_keep_independent_editions_and_the_representative():
    base = {"key": "subject", "title": "정확한 제목", "body": "", "aliases": "", "effective_date": "20261201"}
    active = {**base, "sequence": "active", "care_state": "시행 중"}
    mixed = {**base, "sequence": "mixed", "care_state": "이력 상충", "title": "이력 근거"}
    unknown = {**base, "sequence": "unknown", "care_state": "해당일 확인 불가", "title": "출처 링크"}
    members = [unknown, mixed, active]
    (group,) = rank_published([active], base["title"], Candidates(), lambda key: members, brand=None,
                             assignments={}, qualifies=lambda row: row is active, code="")
    assert group.records == [active, mixed, unknown]
    assert group.representative is active and group.matched is active
    assert group.match_type == "제목 일치"
    (filtered,) = rank_published([mixed], mixed["title"], Candidates(), lambda key: members, brand=None,
                                assignments={}, qualifies=lambda row: row is mixed, code="")
    assert filtered.records == [mixed, active, unknown]
    assert filtered.representative is active and filtered.matched is mixed


def test_uncovered_rows_rank_by_their_published_membership_in_both_runtimes():
    rows = [{"key": key, "sequence": key, "title": "pembrolizumab", "body": "", "aliases": "", "effective_date": day,
             "care_state": "해당일 확인 불가", "rank_state": rank}
            for key, day, rank in (("newer", "20261001", "해당일 확인 불가"), ("older", "20260402", "시행 중"))]
    groups = rank_published(rows, "pembrolizumab", Candidates(), lambda key: [row for row in rows if row["key"] == key],
                            brand=None, assignments={}, qualifies=lambda row: True, code="")
    assert [group.records[0]["key"] for group in groups] == ["older", "newer"]
    probe = (
        "const s=require('./drug_criteria/site/assets/search-core.js');"
        "const rows=JSON.parse(process.argv[1]);"
        "const groups=s.rankPublished(rows,'pembrolizumab',{codes:[],relations:[],semantic:[]},"
        "key=>rows.filter(row=>row.key===key),{brand:null,assignments:new Map(),qualifies:()=>true,code:'',"
        "state:row=>row.rank_state});"
        "console.log(JSON.stringify(groups.map(group=>group[0].key)));"
    )
    assert json.loads(subprocess.check_output(["node", "-e", probe, json.dumps(rows)], text=True)) == ["older", "newer"]


def test_of_the_similar_rows_those_in_force_on_the_care_date_come_first():
    states = {"가": "시행 전", "나": "종료", "다": "시행 중", "라": "해당일 확인 불가", "마": "시행 중"}
    rows = [{"key": key, "sequence": key, "title": key, "body": "", "aliases": "", "effective_date": "20260101",
             "care_state": state, "rank_state": state} for key, state in states.items()]
    groups = rank_published([], "없는 말", Candidates(semantic=tuple(states)),
                            lambda key: [row for row in rows if row["key"] == key],
                            brand=None, assignments={}, qualifies=lambda row: True, code="")
    assert [group.records[0]["key"] for group in groups] == ["다", "마", "가", "나", "라"]
    probe = (
        "const s=require('./drug_criteria/site/assets/search-core.js');"
        "const rows=JSON.parse(process.argv[1]);"
        "const groups=s.rankPublished([],'없는 말',{codes:[],relations:[],semantic:rows.map(row=>row.key)},"
        "key=>rows.filter(row=>row.key===key),{brand:null,assignments:new Map(),qualifies:()=>true,code:'',"
        "state:row=>row.rank_state});"
        "console.log(JSON.stringify(groups.map(group=>group[0].key)));"
    )
    assert json.loads(subprocess.check_output(["node", "-e", probe, json.dumps(rows)], text=True)) == [
        "다", "마", "가", "나", "라"]


@pytest.mark.parametrize("mutation", [{"body": "제한된 원문"}, {"aliases": "권한 없는 별칭"},
                                      {"cited_codes": ["자292"]}, {"link_only": False}])
def test_source_manifest_rejects_restricted_search_fields(mutation):
    source_url = "https://www.hira.or.kr/ebooksc/test.pdf"
    coverage = {"build_id": "build", "benefit_members": [], "sources": [{
        "id": "hira-oncology", "edition": "시험판", "edition_url": source_url, "edition_sha256": "a" * 64,
    }]}
    row = {"key": "hira_onc:test", "sequence": ":1234567891234567", "source_url": source_url + "#page=34",
           "series": "hira_onc", "title": "허용된 제목", "notice_number": "", "body": "",
           "link_only": True, "book_pages": [1, 1]}
    valid = json.loads(manifest(coverage, encoded([row])))
    assert {receipt["role"] for receipt in valid["receipts"].values()} == {"title", "link"}
    with pytest.raises(ValueError):
        manifest(coverage, encoded([{**row, **mutation}]))
    with pytest.raises(ValueError, match="검토한 페이지"):
        manifest(coverage, encoded([{**row, "source_url": source_url + "#page=35"}]))


def test_search_oracle_and_upload_check_are_enabled():
    path = Path(".github/scripts/evaluate-public-search.py")
    evaluator = runpy.run_path(str(path))
    labels = evaluator["read_oracle"]()
    assert len(labels) == 146
    assert len(next(row for row in labels if row["id"] == "A006")["assertions"][0]["links"]) == 90
    workflow = Path(".github/workflows/update.yml").read_text()
    assert workflow.index("Evaluate public search candidate") < workflow.index("Verify search verdict for the upload tree")
    assert workflow.index("Verify search verdict for the upload tree") < workflow.index("actions/upload-pages-artifact")


@pytest.mark.parametrize("fixture", ["A006", "A012"])
def test_booklet_gate_checks_every_reviewed_notice_period_and_exact_inventory(fixture):
    from collections import Counter

    from drug_criteria.contracts.coverage_dates import member_state

    evaluator = runpy.run_path(".github/scripts/evaluate-public-search.py")
    label = next(row for row in evaluator["read_oracle"]() if row["id"] == fixture)
    assertion, = label["assertions"]
    day = label["care_date"]
    links = sorted(assertion["links"], key=lambda row: row["id"] not in assertion["top_relevance"])
    members = []
    for row in [*links, *assertion["notice_only"]]:
        period = row["notice_period"]
        proof = [{"checked_through": row["checked_through"]}] if row["checked_through"] else []
        state = member_state({**period, "valid_to": period["valid_to"] or None, "unverified_from": None,
                              "proof": proof}, day) if period else "해당일 확인 불가"
        members.append({"target": row["id"], "id": ":" + row["revision"], "title": row["title"],
                        "state": state, "link_only": True, "booklet_url": row["source"], "url": row["official_url"],
                        "notice_period": period, "proof": proof})

    def check(rows):
        return evaluator["compare_booklet_links"](assertion, {"groups": [
            {"representative": row} for row in rows]}, day)

    assert check(members)
    if fixture == "A006":
        assert assertion["notice_only_count"] == 8
        assert Counter(row["state"] for row in members if row["booklet_url"]) == {
            "시행 중": 46, "종료": 2, "해당일 확인 불가": 42,
        }
    index = next(i for i, row in enumerate(members) if row["notice_period"] and row["booklet_url"])
    row = members[index]
    other_notice = row["url"].rsplit("=", 1)[0] + "=45654"
    if other_notice == row["url"]:
        other_notice = other_notice.rsplit("=", 1)[0] + "=45655"
    assert not check([*members[:index], {**row, "url": other_notice}, *members[index + 1:]])
    period = {**row["notice_period"], "valid_from": "20260101"}
    wrong_start = {**row, "notice_period": period}
    assert member_state({**period, "valid_to": period["valid_to"] or None, "unverified_from": None,
                         "proof": row["proof"]}, day) == wrong_start["state"]
    assert not check([*members[:index], wrong_start, *members[index + 1:]])
    extras = [{**row, "target": f"hira_onc:extra-{i}", "booklet_url": None} for i in range(500)]
    assert not check([*members, *extras])
    assert not check([*members[:index], {**row, "booklet_url": None}, *members[index + 1:]])
    assert not check([*members[:index], {**row, "booklet_url": row["booklet_url"] + "0"}, *members[index + 1:]])


def test_cli_hira_oncology_receipt_uses_notice_for_selected_date_and_keeps_booklet():
    from drug_criteria.cli.search import care_state, rendered_group
    from drug_criteria.search.local import CriterionGroup

    board = "https://www.hira.or.kr/bbsDummy.do?pgmid=HIRAA030023010000&brdScnBltNo=4&brdBltNo="
    booklet = "https://www.hira.or.kr/ebooksc/2026/01/BZ202601052750163.pdf#page=50"
    row = {"key": "hira_onc:test", "sequence": "2026-88:booklet-revision", "title": "carboplatin",
           "series": "hira_onc", "effective_date": "20260402", "valid_to": "", "notice_number": "2026-88",
           "source_url": booklet, "hira_url": booklet, "book_pages": [18, 18], "link_only": True,
           "notice_checked_through": "20261215", "notice_url": board + "45654",
           "notice_intervals": [["20260101", None]], "notice_history": [
               {"kind": "문구 시행", "effective_date": "20260402", "url": board + "45654", "notice": "2026-88"},
               {"kind": "문구 시행", "effective_date": "20260101", "url": board + "45501", "notice": "2025-272"},
           ]}
    for day, posting, state in (("20260201", "45501", "시행 중"), ("20260402", "45654", "시행 중"),
                                ("20261216", "45654", "해당일 확인 불가")):
        record = {**row, "care_state": care_state(row, day)}
        group = CriterionGroup("exact_title", [record])
        receipt = rendered_group(group, "carboplatin", {"date": day})["representative"]
        assert (receipt["url"], receipt["booklet_url"], receipt["state"]) == (board + posting, booklet, state)
        assert receipt["proof"] == [{"checked_through": "20261215"}]
        assert receipt["notice_period"]["intervals"] == [["20260101", None]]


@pytest.mark.parametrize("source,field", [("material", "price"), ("fee", "manufacturer")])
def test_names_only_provider_projection_refuses_extra_fields(source, field):
    from types import SimpleNamespace

    from drug_criteria.contracts.stage4b import FEE_LOOKUP, MATERIAL_SOURCE
    from drug_criteria.site.source_manifest import provider_receipts

    def receipt(url, fields):
        return {"official_lookup": url, "provider_fields": fields, "fetched_on_kst": "20261212",
                "projection": {"sha256": "a" * 64}}

    fee_rows = [("diagnosis", "10100")]
    stage = SimpleNamespace(observed_materials=[["C6411123", "치료재료 품명"]], fee_rows=fee_rows,
                            fee_sources=((fee_rows, "a" * 64, "20261212"),),
                            material_receipt=receipt(MATERIAL_SOURCE, ["mcatCd", "itmNm"]),
                            fee_receipt=receipt(FEE_LOOKUP, ["mdfeeCd"]))
    received = []
    provider_receipts(stage, lambda *args: received.append(args))
    assert {row[5] for row in received if row[0] == "3074384"} == {"code", "name", "link"}
    assert {row[5] for row in received if row[0] == "15021028"} == {"code", "link"}
    rows = stage.observed_materials if source == "material" else stage.fee_rows
    rows[0] = [*rows[0], {field: "RESTRICTED_PROVIDER_VALUE"}]
    with pytest.raises(ValueError):
        provider_receipts(stage, lambda *args: None)


def test_faq_body_does_not_flow_through_title_only_matcher(monkeypatch):
    from drug_criteria.search import hira_faq

    monkeypatch.setattr(hira_faq, "name_index", lambda *args: {"carboplatin": "carboplatin"})
    post = dict(id="1", number="1", category="FAQ", title="공식 질문", department="심사",
                posted="20261212", url="https://www.hira.or.kr/", body="carboplatin RESTRICTED_FAQ_OCR")
    assert hira_faq.faq_links([post], {}, {}, {}, allow_body=False) == {}
    links = hira_faq.faq_links([{**post, "title": "carboplatin"}], {}, {}, {}, allow_body=False)
    assert links["carboplatin"][0]["url"] == post["url"]
    assert "RESTRICTED_FAQ_OCR" not in str(links)


@pytest.mark.parametrize("field,mutation", [("body", "RESTRICTED_GUIDELINE_OCR"),
                                           ("aliases", "RESTRICTED_OTHER_ALIAS"), ("link_only", False)])
def test_lookup_vocabulary_refuses_restricted_book_fields(field, mutation):
    from drug_criteria.site.semantic.publication import series_targets, vocabulary

    row = dict(series="hira_guideline", key="guide", class_no="1", sequence="1", effective_date="20261212",
               ordinal=1, action="변경", title="허용된 공식 지침", class_header="", body="", aliases="", link_only=True)
    [(key, _, approved)] = series_targets([row], "20261212", enforce_link_fields=True)
    assert key == "guide" and "지침" in vocabulary([approved])[0]
    with pytest.raises(ValueError):
        series_targets([{**row, field: mutation}], "20261212", enforce_link_fields=True)


@pytest.mark.parametrize("purpose", ["criterion-passage-v1", "lookup-query-v1"])
def test_semantic_cache_refuses_a_mutated_vector_on_reuse(purpose):
    import sqlite3
    from contextlib import closing

    from drug_criteria.site.semantic.publication import vector_cache

    with closing(sqlite3.connect(":memory:")) as db:
        assert vector_cache(db, purpose, "model", "manifest", "span", lambda: b"clean") == (b"clean", False)
        assert vector_cache(db, purpose, "model", "manifest", "span", lambda: b"new") == (b"clean", True)
        assert vector_cache(db, purpose, "model", "other", "span", lambda: b"new") == (b"new", False)
        db.execute("UPDATE publication_vectors SET vector=? WHERE authority='manifest'", (b"RESTRICTED_CACHE_VECTOR",))
        with pytest.raises(ValueError, match="지문"):
            vector_cache(db, purpose, "model", "manifest", "span", lambda: b"other")


@pytest.mark.parametrize("path", [
    "criteria/test.html", "criteria/annex-1234567812345678.html", "coverage/phase1.json", "changes/atom.xml",
    "search-products/names/11.json", "mfds/blocks/11.json", "targets/drug/test.html", "404.html",
])
def test_pinned_artifact_checks_independently_approved_bytes(path):
    from hashlib import sha256

    from drug_criteria.site.source_manifest import bind_artifacts
    from drug_criteria.verify.source_release import verify_pinned_artifacts

    approved = b"approved content"
    checksum = sha256(approved).hexdigest()
    value = json.loads(bind_artifacts(encoded({"receipts": {}}), {path: checksum}))
    verify_pinned_artifacts({path: (checksum, len(approved))}, value)
    with pytest.raises(ValueError, match="산출물 영수증"):
        verify_pinned_artifacts({path: ("0" * 64, len(approved))}, value)


def test_network_comparisons_are_verified_only_on_the_pages_path():
    workflow = Path(".github/workflows/update.yml").read_text()
    reference = workflow.index("build-public-search-reference.py --before")
    network = workflow.index("--network-only --candidate public")
    verify = workflow.index("public-search-timing.cjs --verify")
    upload = workflow.index("actions/upload-artifact")
    pages = workflow.index("actions/upload-pages-artifact")
    assert upload < reference < network < verify < pages
    reference_arg = '--reference "$RUNNER_TEMP/public-search-reference"'
    assert reference_arg in workflow[network:verify]
    assert reference_arg in workflow[verify:pages]
    baseline = json.loads(Path("eval/public_search_network_baseline.json").read_bytes())
    assert set(baseline) == {"version", "tasks_sha256", "driver_sha256"}
    assert baseline["version"] == 3


@pytest.mark.parametrize("merge_base", ["a" * 40, "c" * 40])
def test_network_reference_selects_before_or_its_merge_base(merge_base, monkeypatch):
    from subprocess import CompletedProcess

    module = runpy.run_path(".github/scripts/build-public-search-reference.py")
    select = module["select_reference"]
    before, head = "a" * 40, "b" * 40
    calls = []

    def git(*args, **kwargs):
        calls.append(args)
        return CompletedProcess(args, 0, merge_base + "\n" if args[0] == "merge-base" else "")

    monkeypatch.setitem(select.__globals__, "git", git)
    assert select(before, head) == merge_base
    assert calls == [("cat-file", "-e", before + "^{commit}"), ("cat-file", "-e", head + "^{commit}"),
                     ("merge-base", before, head)]
    with pytest.raises(ValueError, match="커밋"):
        select("0" * 40, head)


def test_network_reference_override_is_scoped_to_a_reviewed_transition(monkeypatch):
    from subprocess import CompletedProcess

    module = runpy.run_path(".github/scripts/build-public-search-reference.py")
    approved = module["approved_entry"]
    before, head, change, newer = "a" * 40, "b" * 40, "c" * 40, "d" * 40
    override = [{"commit": change, "reference": before, "reason": "검토한 파서 계약 변경"}]

    def git(*args, **kwargs):
        if args[0] == "merge-base":
            return CompletedProcess(args, int(args[-2] != change))
        assert args[-1] == ":(exclude)eval/public_search_reference_overrides.json"
        return CompletedProcess(args, int(args[3] != head))

    monkeypatch.setitem(approved.__globals__, "git", git)
    assert approved(override, head, before) == override[0]
    assert approved(override, head, "e" * 40) is None
    assert approved(override, newer, before) is None
    with pytest.raises(ValueError, match="중복"):
        approved(override * 2, head, before)


def test_growth_approval_only_applies_to_the_reviewed_change_and_base(monkeypatch):
    from subprocess import CompletedProcess

    module = runpy.run_path(".github/scripts/build-public-search-reference.py")
    select = module["approved_entry"]
    base, change, head, other, later = (letter * 40 for letter in "abcde")
    record = {"commit": change, "reference": base, "reason": "검토한 전송량",
              "deltas": {"index.html": {"requests": 0, "bytes": 60}, "total": {"requests": 0, "bytes": 60}}}
    parents = {head: change, other: base, later: head}

    def git(*args, **kwargs):
        if args[0] == "rev-parse":
            return CompletedProcess(args, 0, parents[args[1][:-1]] + "\n")
        if args[0] == "diff":
            assert args[-1] == ":(exclude)eval/public_search_reference_overrides.json"
            return CompletedProcess(args, int(args[3] != head))
        return CompletedProcess(args, 0)

    monkeypatch.setitem(select.__globals__, "git", git)
    assert select([record], head, base) == record
    assert select([], head, base) is None
    assert select([record], other, base) is None
    assert select([record], later, base) is None
    assert select([record], head, other) is None
    invalid = {**record, "deltas": {"targets/exact/": {"requests": 1, "bytes": 60},
                                   "targets/exact/a.json": {"requests": 0, "bytes": 60},
                                   "total": {"requests": 1, "bytes": 60}}}
    with pytest.raises(ValueError, match="승인 범위"):
        select([invalid], head, base)


@pytest.mark.parametrize("approved", [False, True, "growth"])
def test_incompatible_reference_fails_closed_without_review(approved, tmp_path, monkeypatch, capsys):
    import sys
    from subprocess import CompletedProcess

    module = runpy.run_path(".github/scripts/build-public-search-reference.py")
    main = module["main"]
    before = "a" * 40
    (tmp_path / "eval").mkdir()
    (tmp_path / module["OVERRIDES"]).write_text("[]")
    coverage = tmp_path / "candidate" / "coverage"
    coverage.mkdir(parents=True)
    (coverage / "phase1.json").write_text('{"as_of":"20261216"}')
    decision = tmp_path / "decision.json"
    output = tmp_path / "ci-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", ["reference", "--before", before, "--candidate", str(coverage.parent),
                                     "--semantic-cache", str(tmp_path), "--output", str(tmp_path / "reference"),
                                     "--decision", str(decision)])
    context = main.__globals__
    monkeypatch.setitem(context, "ROOT", tmp_path)
    monkeypatch.setitem(context, "git", lambda *a: CompletedProcess(a, 0, "b" * 40))
    monkeypatch.setitem(context, "select_reference", lambda *a: before)
    override = {"reason": "심평원 원장 검토"}
    if approved == "growth":
        override["deltas"] = {"total": {"requests": 1, "bytes": 512}}
    monkeypatch.setitem(context, "approved_entry", lambda *a: override if approved else None)
    monkeypatch.setitem(context, "render_reference", lambda *a: 17)
    if approved is True:
        main()
        assert json.loads(decision.read_bytes()) == {"revision": before, "candidate": "b" * 40,
                                                     "override": "심평원 원장 검토", "growth": None}
        assert "overridden=true\n" in output.read_text()
    else:
        with pytest.raises(SystemExit) as failure:
            main()
        assert failure.value.code == 1
        assert before in capsys.readouterr().err
        assert not decision.exists() and not output.exists()


def test_network_reference_uses_the_same_data_and_candidate_publication_date(tmp_path, monkeypatch):
    import sqlite3
    import sys

    module = runpy.run_path(".github/scripts/build-public-search-reference.py")
    render = module["render_reference"]
    data = tmp_path / "data"
    data.mkdir()
    cache = tmp_path / "cache"
    (cache / "models").mkdir(parents=True)
    with sqlite3.connect(cache / "vectors.sqlite") as database:
        database.execute("CREATE TABLE example (value TEXT)")
        database.execute("INSERT INTO example VALUES ('candidate')")
    output = tmp_path / "reference"
    commands = []

    def archive(command, **kwargs):
        assert command == ["git", "archive", "a" * 40, "drug_criteria", ".github"]
        return b"reviewed renderer"

    def run(command, **kwargs):
        commands.append(command)
        if command[0] == sys.executable:
            assert (Path(kwargs["cwd"]) / "data").resolve() == data
            assert kwargs["env"]["PYTHONPATH"] == str(kwargs["cwd"])
            isolated_cache = Path(command[command.index("--semantic-cache") + 1])
            assert (isolated_cache / "models").resolve() == cache / "models"
            with sqlite3.connect(isolated_cache / "vectors.sqlite") as database:
                database.execute("UPDATE example SET value='reference'")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(module["subprocess"], "check_output", archive)
    monkeypatch.setattr(module["subprocess"], "run", run)
    render("a" * 40, "20261216", data, cache, output)

    renderer = commands[-1]
    assert renderer[3] == "20261216"
    assert renderer[renderer.index("--data-dir") + 1] == str(data)
    assert renderer[renderer.index("--output") + 1] == str(output)
    with sqlite3.connect(cache / "vectors.sqlite") as database:
        assert database.execute("SELECT value FROM example").fetchone() == ("candidate",)


def test_the_comparison_build_reads_the_vectors_the_candidate_used(tmp_path):
    """GitHub run 51488015244: vectors kept from another processor put 173 terms in another order, with no change in code."""
    import sqlite3
    import sys

    module = runpy.run_path(".github/scripts/build-public-search-reference.py")
    package = tmp_path / "drug_criteria"
    for name in ("contracts", "infra", "site/semantic", "cli"):
        (package / name).mkdir(parents=True)
    (package / "contracts/coverage_dates.py").write_text("")
    (package / "infra/common.py").write_text("")
    source = Path("drug_criteria/site/semantic/publication.py").read_text()
    guarded = source[source.index("def vector_cache("):source.index("def criterion_vectors(")]
    (package / "site/semantic/publication.py").write_text(
        "from hashlib import sha256\ndigest = lambda value: sha256(value).hexdigest()\n\n" + guarded)
    (package / "cli/build_site.py").write_text(
        "import sqlite3\nfrom drug_criteria.site.semantic import publication\n"
        "with sqlite3.connect('vectors.sqlite') as cache:\n"
        "    for source in ('kept', 'new'):\n"
        "        print(publication.vector_cache(cache, 'query', 'model', 'published', source, lambda: b'computed'))\n")
    with sqlite3.connect(tmp_path / "vectors.sqlite") as cache:
        cache.execute("""CREATE TABLE publication_vectors (purpose TEXT, model TEXT, authority TEXT, source TEXT,
            checksum TEXT NOT NULL, vector BLOB NOT NULL, PRIMARY KEY (purpose, model, authority, source))""")
        cache.executemany("INSERT INTO publication_vectors VALUES ('query', 'model', ?, 'kept', 'x', ?)",
                          [("published", b"other processor"), ("candidate", b"this processor")])
    result = subprocess.run([sys.executable, "-c", module["RENDER"], "20261224"], cwd=tmp_path, text=True,
                            env={**os.environ, "PYTHONPATH": str(tmp_path)}, capture_output=True)
    assert result.stdout.splitlines() == ["(b'this processor', True)", "(b'computed', False)"], result.stderr


def test_publication_cache_audit_verifies_both_current_vector_purposes(tmp_path):
    import sqlite3
    from contextlib import closing
    from hashlib import sha256
    from struct import pack

    pytest.importorskip("numpy")
    from drug_criteria.site.semantic.publication import CACHE_FORMAT, DIM, audit_vector_cache, vector_cache, vector_model

    path = tmp_path / "cache.sqlite"
    authority, index = "a" * 64, "b" * 64
    query_authority = sha256(f"{authority}/{index}".encode()).hexdigest()
    with closing(sqlite3.connect(path)) as db:
        vector_cache(db, "criterion-passage-v1", vector_model(CACHE_FORMAT), authority, "c" * 64,
                     lambda: b"\x01" * DIM)
        vector_cache(db, "lookup-query-v1", vector_model("query"), query_authority, "d" * 64,
                     lambda: pack("<f", 1) * DIM)
        db.commit()
        assert audit_vector_cache(path, authority, index) == {"criterion-passage-v1": 1, "lookup-query-v1": 1}
        db.execute("UPDATE publication_vectors SET source='RESTRICTED_CACHE_TERM' WHERE purpose='lookup-query-v1'")
        db.commit()
    with pytest.raises(ValueError, match="지문"):
        audit_vector_cache(path, authority, index)


def test_document_routing_retains_all_ascii_substrings_and_uses_full_search_otherwise():
    from drug_criteria.search.indexes import document_grams

    content = encoded([{"title": "간단 문서 ABCdef77", "body": "결과 ＸＹＺ123 니다"}])
    queries = ["abcd", "cdef77", "xyz123", "b77", "zzzzqv875xx", "결과", "ab", "abc-def"]
    probe = (
        "const {documentMayMatch}=require('./drug_criteria/site/assets/search-core.js');"
        "const grams=atob(process.argv[1]);"
        "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(q=>documentMayMatch(grams,q))));"
    )
    result = subprocess.check_output(["node", "-e", probe, document_grams(content), json.dumps(queries)])
    assert json.loads(result) == [True, True, True, False, False, True, True, True]


def test_guideline_notice_receipts_require_the_verified_attachment():
    published = {"key": "hira_guideline:test", "sequence": "2026-9:revision", "series": "hira_guideline",
                 "source_url": "https://www.hira.or.kr/rc/drug/insuadtcrtr/bbsView.do?brdBltNo=1&brdScnBltNo=4&pgmid=HIRAA030069000410&isPopupYn=Y", "title": "공식 공고", "notice_number": "2026-9",
                 "body": "", "link_only": True}
    full = {**published, "ordinal": 1, "source_sha256": "c" * 64}
    coverage = {"build_id": "build", "benefit_members": [], "sources": [{"id": "hira-guideline"}]}
    value = json.loads(manifest(coverage, encoded([published]), index=[full]))
    assert {r["artifact_sha256"] for r in value["receipts"].values()} == {full["source_sha256"]}
    assert {r["role"] for r in value["receipts"].values()} == {"title", "link"}
    for key, injected in (("title", "권한 없는 제목"), ("source_url", "https://www.hira.or.kr/other"),
                          ("body", "공개할 수 없는 공고 원문")):
        with pytest.raises(ValueError):
            manifest(coverage, encoded([{**published, key: injected}]), index=[full])


def test_fee_sample_keeps_its_own_attachment_and_cannot_invent_a_member():
    from types import SimpleNamespace

    from drug_criteria.contracts.stage4b import FEE_LOOKUP, MATERIAL_SOURCE
    from drug_criteria.site.source_manifest import provider_receipts

    batch = [("korean_medicine", "10100")]
    sample = [("diagnosis", "10100")]
    stage = SimpleNamespace(observed_materials=[], fee_rows=[*batch, *sample],
                            material_receipt={"official_lookup": MATERIAL_SOURCE, "provider_fields": ["mcatCd", "itmNm"],
                                              "fetched_on_kst": "20261212", "projection": {"sha256": "c" * 64}},
                            fee_receipt={"official_lookup": FEE_LOOKUP, "provider_fields": ["mdfeeCd"]},
                            fee_sources=((batch, "a" * 64, "20261212"), (sample, "b" * 64, "검토 표본")))
    received = []
    provider_receipts(stage, lambda *args: received.append(args))
    assert {entry[1] for entry in received if entry[5] == "code"} == {"a" * 64, "b" * 64}
    stage.fee_rows.append(("pharmacy", "RESTRICTED_PROVIDER_CODE"))
    with pytest.raises(ValueError):
        provider_receipts(stage, lambda *args: None)


@pytest.mark.parametrize("fixture,check_prefix,mutation", [
    ("A032", "forbidden/", "forbidden_parent"),
    ("A134", "assertion/1", "removed_routes"),
    ("A140", "assertion/9", "removed_routes"),
    ("S0435-20220901", "assertion/2", "reverse_routes"),
    ("A034", "assertion/3", "historical_badge"),
    ("PAYMENT-38049-2026", "assertion/0", "wrong_conversion"),
])
def test_reviewed_oracle_rejects_surface_mutations(fixture, check_prefix, mutation):
    evaluator = runpy.run_path(".github/scripts/evaluate-public-search.py")
    label = next(row for row in evaluator["read_oracle"]() if row["id"] == fixture)
    _, key, witness = next(check for check in evaluator["checks_for"](label)
                           if check[1].startswith(check_prefix)
                           and (mutation != "forbidden_parent" or check[2]["member"] == "99cb79bca4cd6c13"))
    surface = {"groups": [], "routes": []}
    if mutation == "forbidden_parent":
        surface["groups"] = [{"members": []}]
        surface["groups"][0]["members"].append(
            {"id": witness["member"], "target": witness["target"], "state": "시행 중"})
    elif mutation in {"removed_routes", "reverse_routes"}:
        surface["routes"] = [a["route"] for a in label["assertions"] if a["kind"] == "route"]
        assert evaluator["check_surface"](surface, label, {}, key, witness)
        surface["routes"] = list(reversed(surface["routes"])) if mutation == "reverse_routes" else []
    elif mutation == "historical_badge":
        surface["groups"] = [{
            "representative": {"target": witness["target_id"], "id": witness["public_member_id"],
                               "state": witness["expected_state"]},
            "matched": {"id": witness["matched_id"], "state": "종료"},
            "members": [], "heading_badge": True, "summary": "다른 판의 본문 문구 일치 · 종료",
        }]
    else:
        surface["scope"] = {"dependency": "38049", "state": "미수록", "source_id": "38049",
                            "url": "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000287058"}
    assert not evaluator["check_surface"](surface, label, {}, key, witness)


def test_no_reviewed_question_forbids_the_edition_it_asks_for():
    """Joining two criteria into one once left rows that forbade every edition of the criterion they required."""
    evaluator = runpy.run_path(".github/scripts/evaluate-public-search.py")
    for label in evaluator["read_oracle"]():
        wanted = {(a["target_id"], a["public_member_id"]) for a in label["assertions"] if a["kind"] == "member" and a["expected_state"] == "시행 중"}
        wanted |= {(row["target"], row["member"]) for row in label["discovery"] if row["projection"] == "P"}
        for row in label["forbidden"]:
            assert not any(target == row["target"] and row["member"] in (None, member) for target, member in wanted), label["id"]


def test_publication_verdict_requires_the_paired_gate_inventory():
    from collections import Counter

    evaluator = runpy.run_path(".github/scripts/evaluate-public-search.py")
    labels = evaluator["read_oracle"]()
    inventory = evaluator["inventory"](labels)
    counts = Counter(row[2] for row in inventory)
    binding = {"tree": "test"}
    verdict = {"binding": binding, "success": True, "mode": "paired", "fixture_count": len(labels),
               "inventory": inventory, "problems": [],
               "gates": {name: {"opportunities": number, "failures": 0} for name, number in counts.items()}}
    assert evaluator["verify_verdict"](verdict, labels, binding)
    for missing in ("gates", "inventory", "problems", "fixture_count"):
        assert not evaluator["verify_verdict"]({key: value for key, value in verdict.items() if key != missing},
                                               labels, binding)



def test_failed_public_search_logs_only_public_check_identifiers(tmp_path, monkeypatch, capsys):
    import sys

    main = runpy.run_path(".github/scripts/evaluate-public-search.py")["main"]
    namespace = main.__globals__
    browser, receipt = tmp_path / "browser.json", tmp_path / "verdict.json"
    browser.write_text("{}")
    monkeypatch.setattr(sys, "argv", ["evaluate-public-search.py", "--site", str(tmp_path),
                                      "--audit-dir", str(tmp_path / "audit"), "--browser", str(browser),
                                      "--receipt", str(receipt), "--data-dir", str(tmp_path / "inputs")])
    monkeypatch.setitem(namespace, "site_identity", lambda *_: {})

    def read_sources(site, audit_dir, files, *, data_root):
        assert data_root == tmp_path / "inputs"
        return {"build_id": "test"}, "source"

    monkeypatch.setitem(namespace, "read_sources", read_sources)
    monkeypatch.setitem(namespace, "implementation_identity", lambda: "code")
    monkeypatch.setitem(namespace, "read_oracle", lambda: [{"id": "A001", "query": "fixture text"}])
    failed = [["A001", "browser", "coverage", "assertion/0"]]
    gates = {"coverage": {"opportunities": 1, "failures": 1}}
    monkeypatch.setitem(namespace, "evaluate", lambda *args, **kwargs: {
        "gates": gates, "success": False, "problems": failed, "mode": "paired", "discovery": [],
    })

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {"gates": gates, "success": False, "problems": failed}
    assert json.loads(receipt.read_bytes())["problems"] == failed

@pytest.mark.parametrize("projected_field", ["title", "class_header", "aliases", "body", "source_url"])
def test_publication_entry_rejects_index_field_mutation(monkeypatch, projected_field):
    from drug_criteria.site import build
    from drug_criteria.site.inputs import SiteInputs

    monkeypatch.setattr(build, "reviewed_claims", lambda *_: {})
    from tests.site_test_support import normalized_document

    document = normalized_document()
    document["version"]["행정규칙일련번호"] = "100"
    coverage = encoded({"benefit_members": [], "sources": [], "build_id": "build"})
    inputs = SiteInputs([document], [], {"219": "[219] 기타"}, {}, "20261212", None,
                        stage4b=object(), coverage=coverage)
    original = build.build_index
    observed = []

    def inject(*args, **kwargs):
        rows = original(*args, **kwargs)
        rows[0][projected_field] = "RESTRICTED_SOURCE_FIELD"
        return rows

    monkeypatch.setattr(build, "build_index", inject)
    with pytest.raises(ValueError, match="검토한 원본"):
        build.project_output(inputs, lambda *args: observed.append(args))
    assert not observed


@pytest.mark.parametrize("path", ["/unreviewed.do?admRulSeq=1", "/admRulInfoP.do?service" + "Key=fixture"])
def test_finished_source_manifest_rejects_unapproved_notice_urls(path):
    member = {"revision_id": "f9f0963e3b28811d", "title_display": "검토한 기준", "notice_number": "2026-144",
              "official_url": "https://www.law.go.kr" + path, "proof": [{
                  "attachment_ordinal": 1, "attachment_sha256": "a" * 64,
                  "checked_through": "20261212", "locator": {"new": {"table": 4, "rows": [4, 4], "cells": [[4, 5]]}},
              }]}
    with pytest.raises(ValueError, match="게시 출처"):
        manifest({"build_id": "build", "benefit_members": [member], "sources": []}, b"[]")


def test_finished_source_manifest_does_not_emit_untyped_locator_payloads():
    from drug_criteria.site.source_manifest import source_receipt

    payload = "RESTRICTED_LOCATOR"
    args = ("mohw_benefit", "a" * 64, "2026-144", {"table": 4, "block": payload}, "edition", "proof",
            "https://www.law.go.kr/admRulInfoP.do?admRulSeq=1", "검토 행", "20261212")
    _, receipt = source_receipt(*args)
    assert set(receipt["locator"]) == {"table", "block_sha256"}
    assert payload.encode() not in encoded(receipt)
    with pytest.raises(ValueError, match="허용되지 않은 필드"):
        source_receipt(*args[:3], {"table": 4, "untyped": payload}, *args[4:])


def test_dated_rank_preserves_exact_root_child_relation_and_member_dates():
    def row(key, title, state, effective, sequence=None, start=None):
        return {"key": key, "title": title, "body": "", "aliases": "", "care_state": state,
                "effective_date": effective, "sequence": sequence or key, "coverageMember": {"valid_from": start}}

    rows = [row("prefix", "자658-2 다른 시술", "시행 중", "20261206"),
            row("root", "자658 대상 시술", "해당일 확인 불가", "20230101"),
            row("child", "자658주1 제한", "시행 중", "20260706"),
            row("dosage", "공통 적용", "시행 중", "20260101", "b", "20260103"),
            row("dosage", "공통 적용", "시행 중", "20260102", "a", "20260101")]
    inventory = lambda key: [record for record in rows if record["key"] == key]
    groups = rank_published(rows[:3], "자658", Candidates(relations=["dosage"]), inventory,
                            brand=None, assignments={}, qualifies=lambda record: True, code="자658",
                            navigational={"root": "root", "child": "child"})
    assert [(g.records[0]["key"], g.match_type) for g in groups] == [
        ("root", "코드 이력 일치"), ("child", "하위 코드 일치"),
        ("prefix", "제목 문구 일치"), ("dosage", "관련 기준"),
    ]
    assert [row["sequence"] for row in groups[-1].records] == ["b", "a"]


@pytest.mark.parametrize("mutation", ["unauthorized_term", "unauthorized_posting"])
def test_lookup_terms_reject_unapproved_term_and_posting(mutation):
    from drug_criteria.contracts.lookup_scoring import packed_lookup
    from drug_criteria.site.semantic.publication import verify_lookup_terms

    targets = [["reviewed", "20260101"], ["unrelated", "20260101"]]
    content = {"term": ([1, 0], [True, False])}
    def published(term, positions):
        return encoded(packed_lookup({"targets": targets, "terms": {term: [693, positions]}, "title_terms": {},
                                      "generic": [], "codes": {}, "relations": {}}))

    verify_lookup_terms(published("term", [0]), content, targets, {}, [])
    changed = published("restricted", [0]) if mutation == "unauthorized_term" else published("term", [1])
    with pytest.raises(ValueError):
        verify_lookup_terms(changed, content, targets, {}, [])


@pytest.mark.parametrize("changed", ["target", "attributes", "source_cells"])
def test_target_relation_witness_rejects_endpoint_and_proof_mutations(changed):
    from copy import deepcopy

    from drug_criteria.site.source_manifest import verify_target_relations

    source = {"id": "edge", "target": {"id": "approved", "type": "ingredient", "label": "검토 이름"},
              "subject": {"id": "revision", "type": "revision"},
              "attributes": {"scope": "검토 범위"}, "source_cells": [[{"role": "body"}, "a" * 64, {"row": 1}]]}
    shown = {**deepcopy(source), "target": {**source["target"], "id": "canonical"}}
    targets = {"canonical": {"applies": [shown], "regimens": [], "related": [], "candidates": []}}
    routing = {"canonical": {"approved": "canonical"}}
    verify_target_relations(targets, [source], routing)
    if changed == "target":
        shown["target"]["label"] = "UNAPPROVED_LABEL"
    elif changed == "attributes":
        shown["attributes"]["scope"] = "UNAPPROVED_SCOPE"
    else:
        shown["source_cells"][0][2]["row"] = 99
    with pytest.raises(ValueError, match="관계 끝점 또는 근거"):
        verify_target_relations(targets, [source], routing)


@pytest.mark.parametrize("mode", ["all", "dated"])
def test_material_paging_completes_on_last_nonempty_page(monkeypatch, mode):
    from drug_criteria.search import stage4b

    prefix = "cat"
    pages = [str(i) * 64 for i in range(1, 4)]
    fake = {"windows": [["20200101", "20210101"]],
            "browse": {mode: {"pages": "pages", "grams": {key: "grams" for key in
                                                          [f"{i:02x}" for i in range(64)]}}}}
    monkeypatch.setattr(stage4b, "read_published_stage4b", lambda *args: (fake, None))

    def asset(site, reference):
        if reference == "pages":
            return pages
        if reference == "grams":
            return {prefix: [0, 1, 2]}
        return [["C-" + reference[1][:1], "CATHETER", [["20200101", "20210101", "active"]]]]

    monkeypatch.setattr(stage4b, "read_asset", asset)
    responses = [stage4b.material_context(Path("."), prefix, "20200901", mode, page=i) for i in range(4)]
    assert [row["complete"] for row in responses] == [False, False, True, True]
    assert [row.get("next") for row in responses] == [1, 2, None, None]
    assert [len(row["rows"]) for row in responses] == [1, 1, 1, 0]


def test_manifest_receipt_rejects_unrelated_url_parts_and_keeps_faq_id_only_in_link():
    from urllib.parse import urlsplit
    from drug_criteria.site.source_manifest import content_hash, official_receipt_url, source_receipt

    pdf = "https://www.hira.or.kr/ebooksc/2026/guide.pdf"
    assert official_receipt_url("hira_guideline", pdf + "#page=42")
    assert not official_receipt_url("hira_guideline", pdf + "#unrelated")
    law = "https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100000000000"
    assert official_receipt_url("mohw_benefit", law)
    assert not official_receipt_url("mohw_benefit", law + "&extra=text")
    assert not official_receipt_url("mohw_benefit", law + "#text")
    ministry = "https://www.mohw.go.kr/board.es?mid=a10409020000&bid=0026&act=view&list_no=1492722"
    assert all(official_receipt_url(series, ministry) for series in ("mohw_benefit", "mohw_relation"))
    assert not official_receipt_url("mohw_relation", ministry + "&extra=text")
    assert not official_receipt_url("mohw_drug", ministry)
    board = "https://www.hira.or.kr/bbsDummy.do?pgmid=HIRAA030023080000&brdScnBltNo=4&brdBltNo=999123456"
    member = content_hash(["hira_faq", "999123456"])
    _, receipt = source_receipt("hira_faq", "a" * 64, "20261212", [member, "title"], member, "title", board, "제목", None)
    assert receipt["url"] == board and urlsplit(receipt["url"]).query.endswith("999123456")
    assert "999123456" not in json.dumps({k: v for k, v in receipt.items() if k != "url"})
    assert not official_receipt_url("hira_faq", board.replace("080000", "010000"), member)
    assert not official_receipt_url("hira_faq", board.replace("999123456", "999123457"), member)


def test_target_heading_requires_reviewed_label():
    from drug_criteria.site.source_manifest import target_heading_receipt

    assert target_heading_receipt("<main><h1>검토된 성분</h1>", "검토된 성분")
    with pytest.raises(ValueError, match="원천 식별"):
        target_heading_receipt("<main><h1>검토되지 않은 값</h1>", "검토된 성분")


def test_strength_and_date_tokens_do_not_spawn_fee_alternates():
    import json
    import subprocess
    from drug_criteria.search.query_shape import parse_query

    inputs = ["아스피린 100mg", "릭시아나 150mg", "릭시아나 150 mg 20260401",
              "아스피린 20260231 150mg", "V193 자658주1 본인부담"]
    script = """
const {parseQuery}=require('./drug_criteria/site/assets/search-core.js');
const {valid}=require('./drug_criteria/site/assets/coverage-date.js');
console.log(JSON.stringify(JSON.parse(process.argv[1]).map(input=>parseQuery(input,'20261206',valid).codes)));
"""
    expected = [[], [], [], [], ["v193", "자658주1"]]
    assert [parse_query(text, "20261206")["codes"] for text in inputs] == expected
    assert json.loads(subprocess.check_output(["node", "-e", script, json.dumps(inputs)])) == expected


@pytest.mark.parametrize("changed", ["path", "item_id", "member_id", "section_order", "jumps", "alternate_links", "permits", "permit_strengths", "material_browse", "criterion_path", "drug_target_actions", "hira_products", "documents"])
def test_public_parity_compares_actions_and_supporting_results(changed):
    from copy import deepcopy

    compare = runpy.run_path(".github/scripts/evaluate-public-search.py")["comparable"]
    route = {"namespace": "15021028", "state": "수가 코드 관측", "label": "S0435",
             "item_id": "example", "member_id": "member", "path": "targets/procedure.html?code=S0435&date=20261206#proof"}
    group = {"path": "criteria/a.html?date=20261206#proof", "tier": "whole_phrase", "match": "일치",
             "heading_badge": False, "representative": {"id": "example"}, "matched": {"id": "example"}, "members": []}
    before = {"date": "20261206", "filters": {}, "complete": True, "hira_products": [["12345", False, None]],
              "groups": [group], "documents": [["1", "notice", 1, "고시", "https://example.invalid"]],
              "routes": [route], "drug_target_actions": [["drug", "targets/drug/a.html?date=20261206"]],
              "section_order": ["sec-criteria", "sec-stage4b-exact"],
              "jumps": ["#sec-criteria", "#sec-stage4b-exact"], "alternate_links": ["targets/material.html?date=20261206"], "permits": [["1", "mg:15", "https://example.invalid/1"]],
              "permit_strengths": [["1", "mg:15", "https://example.invalid/1", "exact"]],
              "material_browse": [{"mode": "dated", "pages": 2, "complete": True, "rows": [["D0001010", "catheter"]]}]}
    after = deepcopy(before)
    if changed in route:
        after["routes"][0][changed] = "targets/procedure.html?code=S0435&date=20261207#other" if changed == "path" else "other"
    elif changed == "criterion_path":
        after["groups"][0]["path"] = "criteria/b.html?date=20261207#other"
    elif changed in {"section_order", "jumps"}:
        after[changed].reverse()
    else:
        after[changed].clear()
    assert compare(before) != compare(after)


def test_conversion_evaluator_rejects_numeric_dom_text():
    evaluator = runpy.run_path(".github/scripts/evaluate-public-search.py")
    label = next(row for row in evaluator["read_oracle"]() if row["id"] == "PAYMENT-38049-2026")
    _, key, witness = next(check for check in evaluator["checks_for"](label)
                           if check[2] and check[2].get("no_numeric"))
    surface = {"groups": [], "routes": [], "scope_text": "2026년 환산지수는 이 사이트에 미수록"}
    assert evaluator["check_surface"](surface, label, {}, key, witness)
    surface["scope_text"] = "2026년 환산지수는 이 사이트에 미수록 · 적용 단가 100"
    assert not evaluator["check_surface"](surface, label, {}, key, witness)


def test_target_missing_title_proof_blocks_publication(tmp_path, monkeypatch):
    from drug_criteria.site import build
    from drug_criteria.site.inputs import SiteInputs

    monkeypatch.setattr(build, "reviewed_claims", lambda *_: {})

    coverage = {"build_id": "test", "benefit_members": [], "sources": []}
    inputs = SiteInputs([], [], {}, {}, "20261212", None, coverage=encoded(coverage),
                        stage4b=object(), relations=[])
    monkeypatch.setattr(build, "source_manifest", lambda *args, **kwargs: b"{}")
    monkeypatch.setattr(build, "verify_target_relations", lambda *args: None)
    target = {"label": "검토된 명칭", "products": [], "permits": [], "korean_names": set(), "parts": []}
    monkeypatch.setattr(build, "assemble_targets", lambda *args, **kwargs: {"target": target})
    monkeypatch.setattr(build, "target_slugs", lambda targets: {"target": "target"})
    monkeypatch.setattr(build, "target_files", lambda *args, **kwargs: (b"{}", {}))
    monkeypatch.setattr(build, "target_pages", lambda *args, **kwargs: [
        ("targets/drug/target.html", "<main><p>검토된 명칭</p></main>")])
    output = tmp_path / "preview"
    with pytest.raises(ValueError, match="원천 식별"):
        build.build_output(output, inputs)
    assert not (output / "targets/drug/target.html").exists()


def test_exact_tavi_ranking_requires_the_mitral_competitor():
    evaluator = runpy.run_path(".github/scripts/evaluate-public-search.py")
    label = next(row for row in evaluator["read_oracle"]() if row["id"] == "TAVI-ROOT-20260706")
    _, key, witness = next(check for check in evaluator["checks_for"](label)
                           if check[2] and check[2].get("kind") == "rank")
    groups = [{"representative": {"target": target, "id": revision, "state": state}, "members": []}
              for target, revision, state in witness["leaders"]]
    group = {"representative": {"target": witness["ordered_before"], "id": "other", "state": "시행 중"}, "members": []}
    assert evaluator["check_surface"]({"groups": [*groups, group], "routes": []}, label, {}, key, witness)
    assert not evaluator["check_surface"]({"groups": groups, "routes": []}, label, {}, key, witness)


@pytest.mark.parametrize("mutation", ["page", "book"])
def test_relation_pdf_link_matches_the_reviewed_book_and_page(mutation):
    from drug_criteria.contracts.site_series import HIRA_BOOK_URLS, ONC_BOOK, GUIDELINE_BOOK

    artifact, page = ONC_BOOK, 42
    href = HIRA_BOOK_URLS[artifact] + "#page=42"
    view = {"url": href, "page": page, "role": "근거", "publisher": "건강보험심사평가원",
            "revision_id": "edition"}
    row = {"evidence": [dict(view)], "source_cells": [(view, "a" * 64, {"artifact": artifact, "page": page})],
           "id": "relation", "status": "confirmed", "attributes": {}, "interval": {},
           "subject": {"series": "hira_onc"}, "target": {"id": "drug", "type": "ingredient"}}
    coverage = {"benefit_members": [], "sources": [], "build_id": "test"}
    assert json.loads(manifest(coverage, b"[]", relations=[row]))["receipts"]
    view["url"] = (HIRA_BOOK_URLS[GUIDELINE_BOOK] + "#page=42" if mutation == "book"
                   else HIRA_BOOK_URLS[artifact] + "#page=43")
    with pytest.raises(ValueError, match="검토한 책자"):
        manifest(coverage, b"[]", relations=[row])



def test_target_relation_rejects_a_mutated_pdf_href_in_display_evidence():
    from drug_criteria.contracts.site_series import HIRA_BOOK_URLS, ONC_BOOK
    from drug_criteria.site.source_manifest import verify_target_relations
    from drug_criteria.site.targets import evidence_links

    href = HIRA_BOOK_URLS[ONC_BOOK] + "#page=42"
    view = {"url": href, "page": 42, "role": "subject", "publisher": "건강보험심사평가원",
            "revision_id": "edition", "mode": "link"}
    row = {"evidence": [dict(view)], "source_cells": [(view, "a" * 64, {"artifact": ONC_BOOK, "page": 42})],
           "id": "relation", "status": "confirmed", "attributes": {}, "interval": {},
           "subject": {"series": "hira_onc"}, "target": {"id": "drug", "type": "ingredient"}}
    targets = {"drug": {"applies": [row], "regimens": [], "related": [], "candidates": []}}
    routing = {"canonical": {"drug": "drug"}}
    coverage = {"benefit_members": [], "sources": [], "build_id": "test"}
    verify_target_relations(targets, [row], routing)
    assert href in evidence_links(row)[0]
    row["evidence"][0]["url"] = href.rsplit("#", 1)[0] + "#page=43"
    assert href in evidence_links(row)[0]
    with pytest.raises(ValueError, match="검토한 책자"):
        verify_target_relations(targets, [row], routing)
    with pytest.raises(ValueError, match="검토한 책자"):
        manifest(coverage, b"[]", relations=[row])

def test_full_strength_and_form_in_both_adapters(tmp_path):
    from drug_criteria.search.mfds_indexes import encode_mfds_index, published_permits

    names = [
        ("1", "국제아스피린장용정100mg", "아스피린", "허가 유효기간만료 2024-10-24"),
        ("2", "넥시움주", "에스오메프라졸", "허가 취하 2026-03-10"),
        ("3", "넥시움정20밀리그램", "에스오메프라졸", ""),
        ("4", "넥시움정40밀리그램", "에스오메프라졸", ""),
        ("5", "릭시아나정15밀리그램", "에독사반", ""),
        ("6", "릭시아나정30밀리그램", "에독사반", ""),
        ("7", "릭시아나정60밀리그램", "에독사반", ""),
        ("8", "플라빅스정75밀리그램", "클로피도그렐", ""),
        ("9", "플라빅스에이정", "클로피도그렐|아스피린", ""),
        ("10", "뉴펙스듀오정5mg/10mg", "암로디핀|아토르바스타틴", ""),
        ("16", "뉴펙스듀오정5mg/20mg", "암로디핀|아토르바스타틴", ""),
        ("11", "넥사틴주5밀리그램/밀리리터(옥살리플라틴)", "옥살리플라틴", ""),
        ("12", "엑스포지정5mg/160mg", "암로디핀|발사르탄", ""),
        ("13", "뉴펙스듀오정5mg/확인불가", "암로디핀|아토르바스타틴", ""),
        ("200209641", "라믹탈정25밀리그램,50밀리그램,100밀리그램(라모트리진)", "라모트리진", ""),
        ("15", "라믹탈정25mg,확인불가,100mg", "라모트리진", ""),
        ("201309961", "플루티폼흡입제125μg/5μg", "플루티카손|포르모테롤", ""),
        ("200809099", "미쎄라프리필드주100μg/0.3mL", "메톡시폴리에틸렌글리콜-에포에틴베타", ""),
        ("200008565", "잘라탄점안액50mcg/mL", "라타노프로스트", ""),
        ("201902217", "에넥시움정20밀리그램", "에스오메프라졸", ""),
    ]
    index = encode_mfds_index([[seq, name, "제조사", ingredient, "", "20200101", 1, seq, status, "1"]
                              for seq, name, ingredient, status in names])
    path = tmp_path / "mfds.json"
    path.write_text(json.dumps(index, ensure_ascii=False))
    expected = {
        "아스피린 100mg": ["1"], "넥시움주 20mg": [], "넥시움정 20mg": ["3"], "넥시움 20mg": ["3"],
        "릭시아나 15mg": ["5"], "릭시아나 45mg": [], "플라빅스 75mg": ["8"], "뉴펙스듀오 5mg": [],
        "넥사틴 5mg": [], "뉴펙스듀오 5mg/10mg": ["10"], "넥사틴 5mg/ml": ["11"],
        "엑스포지 5/160mg": ["12"], "엑스포지 5mg/160mg": ["12"],
        "라믹탈정 25mg": ["200209641"], "라믹탈정 50mg": ["200209641"],
        "플루티폼흡입제125μg/5μg": ["201309961"],
        "미쎄라프리필드주100mcg/0.3ml": ["200809099"],
        "잘라탄점안액50mcg/ml": ["200008565"],
    }
    script = """
const fs=require('node:fs'),s=require('./drug_criteria/site/assets/search-core.js');
const index=s.buildMfdsIndex(JSON.parse(fs.readFileSync(process.argv[1])));
const queries=JSON.parse(process.argv[2]);
const output=Object.fromEntries(queries.map(q=>{
  const {groups}=s.strengthPermits(index,s.matchMfds(index,[s.permitSearchTerm(q,{})]),q);
  return [q,Object.fromEntries(Object.entries(groups).map(([kind,rows])=>[kind,rows.map(([tier,row])=>{
    const item=s.materializeMfds(index,row,tier);
    return [String(item.item_seq),s.permitDose(item.item_name),item.source_url,item.withdrawn];
  })]))];
}));
process.stdout.write(JSON.stringify(output));
"""
    browser = json.loads(subprocess.check_output(["node", "-e", script, str(path), json.dumps(list(expected))]))
    for query, identities in expected.items():
        _, strengths, _, _ = published_permits(path, query, {})
        assert [row[0] for row in strengths if row[3] == "exact"] == identities
        for kind in ("exact", "incomplete", "different", "similar"):
            assert [row[:3] for row in browser[query][kind]] == [row[:3] for row in strengths if row[3] == kind]
    assert [row[:2] for row in browser["뉴펙스듀오 5mg"]["incomplete"]] == [["10", "mg:5/10"], ["16", "mg:5/20"]]
    assert not browser["뉴펙스듀오 5mg"]["different"]
    assert [row[:2] for row in browser["뉴펙스듀오 5mg/10mg"]["different"]] == [["16", "mg:5/20"]]
    assert not browser["넥사틴 5mg"]["incomplete"]
    assert browser["아스피린 100mg"]["exact"][0][3] == "허가 유효기간만료 2024-10-24"
    assert browser["넥시움주 20mg"]["similar"][0][3] == "허가 취하 2026-03-10"
    assert "201902217" in {item[0] for item in browser["넥시움정 20mg"]["similar"]}
    for query in ("라믹탈정 25mg", "라믹탈정 50mg"):
        assert browser[query]["exact"][0][1] == "mg:25,mg:50,mg:100"
        assert [row[:2] for row in browser[query]["similar"]] == [["15", ""]]


def test_parallel_cli_keeps_oracle_order_and_propagates_timeouts(monkeypatch):
    from threading import Event

    responses = runpy.run_path(".github/scripts/evaluate-public-search.py")["cli_responses"]
    second = Event()

    def fake(site, label):
        if label == 1:
            assert second.wait(5)
        if label == 2:
            second.set()
        if label == 5:
            raise subprocess.TimeoutExpired("search", 30)
        return label

    monkeypatch.setitem(responses.__globals__, "cli_response", fake)
    assert list(responses(None, [1, 2, 3, 4], 2)) == [1, 2, 3, 4]
    with pytest.raises(subprocess.TimeoutExpired):
        list(responses(None, [3, 5], 3))


def test_public_edition_rank_requires_matching_edition_and_counts_groups():
    rank = runpy.run_path(".github/scripts/evaluate-public-search.py")["public_edition_rank"]
    wanted = {"target": "benefit:item", "member": "reviewed"}
    other = {"target": "benefit:item", "id": "1:old"}
    surface = {"groups": [{"members": [other]}, {"members": [other, dict(other, id="2:reviewed")]}]}
    assert rank(surface, wanted) == 2
    assert rank(surface, dict(wanted, member="missing")) is None


def test_short_latin_terms_match_word_starts_in_both_adapters(tmp_path):
    from drug_criteria.search.mfds_indexes import encode_mfds_index, published_permits
    rows = [("1", "페리돔정(돔페리돈)(수출명: DOMRID Tablet)", "Domperidone"), ("2", "무관주", "Milrinone|Inamrinone"),
            ("3", "가나정(수출명: MRI-Vist)", "Lactose Extract")]
    path = tmp_path / "mfds.json"
    path.write_text(json.dumps(encode_mfds_index([[seq, name, "제조사", "성분", english, "20200101", 1, seq, "", "1"]
                                                  for seq, name, english in rows]), ensure_ascii=False))
    expected = {"mri": ["3"], "dom": ["1"], "ct": [], "milr": ["2"], "mperidone": ["1"]}
    script = """
const fs=require('node:fs'),s=require('./drug_criteria/site/assets/search-core.js');
const index=s.buildMfdsIndex(JSON.parse(fs.readFileSync(process.argv[1])));
process.stdout.write(JSON.stringify(JSON.parse(process.argv[2]).map(q=>s.matchMfds(index,[q]).map(([,row])=>String(index.seqs[row])))));
"""
    browser = json.loads(subprocess.check_output(["node", "-e", script, str(path), json.dumps(list(expected))]))
    assert browser == list(expected.values())
    assert [[row[0] for row in published_permits(path, query, {})[0]] for query in expected] == list(expected.values())
