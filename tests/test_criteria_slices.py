import json
import os
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from drug_criteria.contracts.everyday_names import EVERYDAY_NAMES
from drug_criteria.contracts.lookup_scoring import unpacked_lookup
from drug_criteria.search.criteria_slices import SLICE_BUCKETS, SLICE_CRITERIA, SLICE_ROOT, criteria_slices, slice_meta, word_gaps
from drug_criteria.search.finder import find
from drug_criteria.search.mfds_indexes import gram_bucket
from drug_criteria.search.query_shape import criterion_facets, parse_query, phrase_in
from drug_criteria.verify.source_slices import verify_search_slices

ASSETS = Path(__file__).resolve().parents[1] / "drug_criteria/site/assets"
SEARCH_WORDS = Path(__file__).resolve().parents[1] / "data/search_words.json"


def row(key, title, body="본문", **fields):
    return {"key": key, "title": title, "body": body, "class_no": "219", "class_header": "[219] 기타", "action": "변경",
            "effective_date": "20250101", "notice_number": "2025-1", "sequence": "100", "source_name": "별지.hwpx", **fields}


def sample():
    rows = [
        row("a", "Dapagliflozin 경구제(품명: 포시가정 10밀리그램 등)", "제2형 당뇨병 ＭＲＩ 검사–결과", aliases="다파글리플로진\n포시가"),
        row("a", "Dapagliflozin 경구제 (급여65720 –76호)", "이전 본문", sequence="90", effective_date="20240101", cited_codes=["v193"]),
        row("b", "무릎 관절강내 주사", "치환술 𠀋 유전성 혈관부종", series="mohw_benefit", sequence="7:r1", notice_number="",
            source_url="https://www.law.go.kr", page_path="criteria/b.html"),
        *(row(f"c{number:02}", f"기준 {number}", sequence=str(200 + number)) for number in range(20)),
    ]
    members = [{"item_id": "b", "revision_id": "r1", "valid_from": "20260302", "valid_to": None, "unverified_from": None,
                "proof": [{"checked_through": "20260303"}], "kind": "operative",
                "title_display": "슬관절강 내 주사", "path_display": ["처치", "근골격"]}]
    coverage = {"schema_version": 1, "build_id": "x", "as_of": "20260303", "sources": [], "benefit_members": members,
                "date_members": [], "response_feed_runs": [[0, 2], [1, 1], [-1, len(rows) - 3]]}
    return json.dumps(rows, ensure_ascii=False).encode(), json.dumps(coverage, ensure_ascii=False).encode()


def inputs(tmp_path):
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if site:
        return (Path(site) / "search-index.json").read_bytes(), (Path(site) / "coverage/phase1.json").read_bytes()
    return sample()


NODE = r"""
const fs=require('node:fs'),path=require('node:path');
const [assets,folder]=process.argv.slice(1);
const core=require(path.join(assets,'search-core.js')),dates=require(path.join(assets,'coverage-date.js'));
const read=name=>JSON.parse(fs.readFileSync(path.join(folder,name)));
const files=new Map(),load=name=>{if(!files.has(name))files.set(name,read('search-slices/'+name));return files.get(name)};
const rows=read('index.json'),view=read('coverage.json');
const members=new Map([...view.benefit_members,...(view.date_members||[])].map(m=>[dates.memberKey(m.item_id,m.revision_id,m.attachment_ordinal),m]));
const keys=new Map();
for(const name of fs.readdirSync(path.join(folder,'search-slices/blocks')))
  load('blocks/'+name).criteria.forEach(([entries],i)=>keys.set(entries[0][2].key,Number(name.split('.')[0])*core.SLICE_CRITERIA+i));
const posted=new Map();
for(let n=0;n<core.SLICE_BUCKETS;n++)for(const [pair,gaps] of Object.entries(load(`pairs/${n}.json`).pairs)){
  if(core.sliceBucket(pair)!==n)throw Error('묶음 번호 불일치 '+pair);
  let position=-1;posted.set(pair,new Set(gaps.map(gap=>position+=gap)));
}
let checked=0;const missing=[];
for(const record of rows){
  const position=keys.get(record.key),member=dates.forRecord(record,members),base=core.searchableCriterion(record);
  const shown=member?core.searchableCriterion({...record,title:member.title_display||record.title,
    classDisplay:member.path_display?.join(' › '),coverageMember:member},base):base;
  for(const item of [base,shown])for(const text of [...item.searchFields,...item.compactNames,...[1,2,10].map(at=>item.searchFields[at].replace(/(?<=[가-힣]) | (?=[가-힣])/g,''))])for(const pair of core.slicePairs(text)){
    checked++;if(!posted.get(pair)?.has(position))missing.push([record.key,pair]);
  }
}
(async()=>{
  const all=[];
  for(const [terms,brand] of JSON.parse(process.argv[3]||'[]')){
    const found=await core.criterionSlices(terms,brand,async name=>load(name));
    all.push(found&&[found.raw.map(r=>rows.findIndex(other=>other.key===r.key&&other.sequence===r.sequence)),found.view.response_feed_runs.map(r=>r[0]),found.view.benefit_members.length]);
  }
  console.log(JSON.stringify({checked,missing:missing.slice(0,5),found:all}));
})();
"""


def opening_day(site):
    """The care date the published search page opens on."""
    return re.search(r'id="care-date-control" data-collected="(\d{8})"', (Path(site) / "index.html").read_text(encoding="utf-8"))[1]


def word_rules(site):
    """The related-criteria data, which gives heads.json its word rules."""
    return unpacked_lookup(json.loads((Path(site) / "search-lookup.json").read_text(encoding="utf-8")))


def ingredients(site):
    """The ingredient of every product name that can be typed."""
    return {entry[0] for path in Path(site, "search-products/names").glob("*.json")
            for entry in json.loads(path.read_text(encoding="utf-8"))["queries"].values() if entry[0]}


def test_the_criteria_of_an_ingredient_only_texts_write_are_the_ones_the_small_files_find(tmp_path):
    rows = [row("a", "Alpha 경구제", "beta gamma 병용"), row("b", "무릎 주사", "beta gamma, 베타 투여"), row("c", "beta gamma 주사제", "본문"),
            *(row(f"c{number:02}", f"기준 {number}", "zeta 병용", sequence=str(200 + number)) for number in range(9))]
    coverage = {"schema_version": 1, "build_id": "x", "as_of": "20260303", "sources": [], "benefit_members": [], "date_members": [],
                "response_feed_runs": [[0, len(rows)]]}
    _, files = criteria_slices(json.dumps(rows, ensure_ascii=False).encode(), json.dumps(coverage).encode(), day="20260303",
                               ingredients={"Zeta", "omega", "beta gamma"})
    for path, content in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(content)
    drugs = json.loads(files[f"{SLICE_ROOT}drugs.json"])["drugs"]
    script = '''const core=require(process.argv[1]),fs=require('fs');(async()=>{const seen=[];
for(const [terms,brand] of [[['zeta'],'제타'],[['zeta','제타'],'']])for(const known of [true,false]){const asked=[],load=async path=>{asked.push(path);const file=JSON.parse(fs.readFileSync(process.argv[2]+path));return path==='drugs.json'&&!known?{drugs:{}}:file};
const found=await core.criterionSlices(terms,brand,load);seen.push([found.raw.map(row=>row.key),asked.filter(path=>path.startsWith('pairs/')).length])}
console.log(JSON.stringify(seen))})()'''
    seen = json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js"), f"{tmp_path}/{SLICE_ROOT}"],
                                            check=True, capture_output=True, text=True).stdout)
    assert sorted(drugs) == ["beta gamma", "zeta"]
    for known, read in (seen[:2], seen[2:]):
        assert known[0] == read[0] and len(known[0]) == 9 and known[1] < read[1]


def test_the_titles_of_another_day_are_the_ones_of_a_page_that_opens_on_it(tmp_path):
    criteria, coverage = inputs(tmp_path)
    days = ["20190601", "20230601", "20250101", "20250301", "20250302", "20260303", "20270101"]
    script = '''const core=require(process.argv[1]),fs=require('fs'),at=process.argv[2],read=name=>JSON.parse(fs.readFileSync(at+name));
const files={'heads.json':read('heads.json'),'past.json':read('past.json')},plain=({classes,heads})=>heads.map(([title,aliases,path,...rest])=>[title,aliases,classes[path],...rest]);
(async()=>{const wrong=[];for(const day of process.argv.slice(3)){const found=await core.headsOn(day,async name=>files[name]);
if(found.day!==day||JSON.stringify(plain(found))!==JSON.stringify(plain(read(day+'.json'))))wrong.push(day)}console.log(JSON.stringify(wrong))})()'''
    for day in ["20260303", *days]:
        _, files = criteria_slices(criteria, coverage, day=day)
        (tmp_path / f"{day}.json").write_bytes(files[f"{SLICE_ROOT}heads.json"])
        if not (tmp_path / "heads.json").exists():
            for name in ("heads.json", "past.json"):
                (tmp_path / name).write_bytes(files[f"{SLICE_ROOT}{name}"])
    done = subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js"), f"{tmp_path}/", *days], check=True, capture_output=True, text=True)
    assert json.loads(done.stdout) == []


def browser(tmp_path, queries=()):
    criteria, coverage = inputs(tmp_path) if not queries else sample()
    site = os.environ.get("CRITERIA_SLICE_SITE") and not queries
    pin, files = criteria_slices(criteria, coverage, json.loads(SEARCH_WORDS.read_text(encoding="utf-8")) if site else None,
                                 opening_day(os.environ["CRITERIA_SLICE_SITE"]) if site else "", word_rules(os.environ["CRITERIA_SLICE_SITE"]) if site else None,
                                 ingredients(os.environ["CRITERIA_SLICE_SITE"]) if site else ())
    (tmp_path / "index.json").write_bytes(criteria)
    (tmp_path / "coverage.json").write_bytes(coverage)
    for path, content in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    done = subprocess.run(["node", "-e", NODE, str(ASSETS), str(tmp_path), json.dumps(queries)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    return pin, files, json.loads(done.stdout)


def test_every_searched_text_is_covered(tmp_path):
    _, files, result = browser(tmp_path)
    if site := os.environ.get("CRITERIA_SLICE_SITE"):
        published = {path.relative_to(site).as_posix(): path.read_bytes() for path in Path(site, SLICE_ROOT).rglob("*.json")}
        assert published == files
    assert result["checked"] > 100 and result["missing"] == []


@pytest.mark.parametrize(("terms", "brand", "expected"), [
    (["dapagliflozin"], "", [0, 1]), (["mri 검사-결과"], "", [0, 1]), (["v193"], "", [0, 1]), (["없는말"], "포시가정", [0, 1]),
    (["관절강내주사"], "", [2]), (["2026-03-02"], "", [2]), (["처치 › 근골격"], "", [2]), (["처치›근골격"], "", [2]), (["𠀋"], "", None), (["유전성혈관부종"], "", [2]), (["유전성 혈관 부종"], "", [2]), (["제 2형당뇨병"], "", [0, 1]), (["당뇨병mri"], "", [0, 1]), (["없는말"], "", []),
])
def test_queries_find_their_criteria(tmp_path, terms, brand, expected):
    _, _, result = browser(tmp_path, [[terms, brand]])
    found = result["found"][0]
    assert (found if expected is None else found[0]) == expected
    if expected == [2]:
        assert found[1:] == [[1], 1]


def test_constants_match_the_browser():
    core = (ASSETS / "search-core.js").read_text(encoding="utf-8")
    assert re.search(r"SLICE_BUCKETS=(\d+),SLICE_CRITERIA=(\d+)", core).groups() == (str(SLICE_BUCKETS), str(SLICE_CRITERIA))


def test_build_identifies_both_inputs():
    criteria, coverage = sample()
    pin, files = criteria_slices(criteria, coverage)
    assert criteria_slices(criteria, coverage)[1] == files
    assert criteria_slices(criteria, coverage.replace(b'"x"', b'"y"'))[0]["build"] != pin["build"]
    assert all(json.loads(content)["build"] == pin["build"] for content in files.values())
    assert slice_meta(pin) == f'<meta name="search-slices" content="{SLICE_ROOT}" data-build="{pin["build"]}" data-revisions="23">'
    assert 0 <= gram_bucket("v1", SLICE_BUCKETS) < SLICE_BUCKETS


@pytest.mark.parametrize("case", ["criteria", "coverage", "day", "words", "lookup", "ingredients"])
def test_build_changes_with_every_input_that_changes_the_files(case):
    criteria, coverage = sample()
    given = {"criteria": criteria, "coverage": coverage, "search_words": {"criteria": {"b": ["연골주사"]}, "names": {}, "answers": {}}, "day": "20260303",
             "lookup": {"scoring": {"k": 1}, "generic": ["검사"], "targets": [["a"], ["b"]], "formless": [0], "forms": {"주사": [1]}}, "ingredients": ("없는성분",)}
    changed = {"criteria": criteria.replace("치환술".encode(), "성형술".encode()), "coverage": coverage.replace(b'"x"', b'"y"'),
               "search_words": {"criteria": {"b": ["무릎주사"]}, "names": {}, "answers": {}}, "day": "20240601",
               "lookup": {**given["lookup"], "formless": [1]}, "ingredients": ("혈관부종",)}
    name = {"words": "search_words"}.get(case, case)
    pin, files = criteria_slices(**given)
    assert criteria_slices(**given) == (pin, files)
    other, moved = criteria_slices(**{**given, name: changed[name]})
    payloads = [{path: {**json.loads(content), "build": ""} for path, content in found.items()} for found in (files, moved)]
    assert payloads[0] != payloads[1] and other["build"] != pin["build"]
    # The release check reads a file and writes it again to work out the build.
    assert all(json.dumps(json.loads(content), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" == content.decode() for content in moved.values())


def published(tmp_path):
    criteria, coverage = sample()
    pin, files = criteria_slices(criteria, coverage)
    files = {**files, "search-index.json": criteria, "coverage/phase1.json": coverage,
             "index.html": slice_meta(pin).encode()}
    for path, content in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return dict.fromkeys(files)


def test_release_check_accepts_the_builder_output(tmp_path):
    files = published(tmp_path)
    assert verify_search_slices(tmp_path, files, json.loads) == {path for path in files if path.startswith(SLICE_ROOT)}


@pytest.mark.parametrize("case", ["row", "member", "scope", "order", "code", "position", "missing", "pin", "build", "extra", "last", "blocks", "score", "answer", "found", "head", "address", "drug", "past"])
def test_release_check_rejects_altered_files(tmp_path, case):
    files = published(tmp_path)

    def change(path, edit):
        value = json.loads((tmp_path / path).read_bytes())
        edit(value)
        (tmp_path / path).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    block, bucket = f"{SLICE_ROOT}blocks/0.json", f"{SLICE_ROOT}pairs/{gram_bucket('v1', SLICE_BUCKETS)}.json"
    if case == "row":
        change(block, lambda value: value["criteria"][0][0][0][2].update(body="다른 본문"))
    elif case == "member":
        change(f"{SLICE_ROOT}blocks/2.json", lambda value: value["criteria"][-1][1].clear())
    elif case == "scope":
        change(f"{SLICE_ROOT}scope.json", lambda value: value["coverage"].update(note="비공개"))
    elif case == "order":
        change(f"{SLICE_ROOT}keys.json", lambda value: value["keys"].reverse())
    elif case == "code":
        change(bucket, lambda value: value["codes"].update(v999=[1]))
    elif case == "position":
        change(bucket, lambda value: value["pairs"].update(v1=[999]))
    elif case == "missing":
        change(block, lambda value: value["criteria"].pop())
    elif case == "pin":
        (tmp_path / "index.html").write_text("", encoding="utf-8")
    elif case == "build":
        change(block, lambda value: value.update(build="0" * 12))
    elif case in ("score", "answer", "found"):
        path = next(path for path in files if path.startswith(f"{SLICE_ROOT}find/") and json.loads((tmp_path / path).read_bytes())["pieces"])
        if case == "score":
            change(path, lambda value: next(iter(value["pieces"].values()))[1].__setitem__(0, 1021))
        elif case == "answer":
            change(path, lambda value: value["answers"].update(없는말=[999]))
        else:
            change(path, lambda value: next(iter(value["pieces"].values()))[0].__setitem__(0, 999))
    elif case == "head":
        change(f"{SLICE_ROOT}heads.json", lambda value: value["heads"][0].__setitem__(0, "다른 제목"))
    elif case == "drug":
        change(f"{SLICE_ROOT}drugs.json", lambda value: value["drugs"].update(alpha=[999]))
    elif case == "past":
        change(f"{SLICE_ROOT}past.json", lambda value: value["heads"][0][0].__setitem__(3, "다른 제목"))
    elif case == "address":
        change(f"{SLICE_ROOT}pages.json", lambda value: value["pages"].__setitem__(0, "elsewhere"))
    elif case == "last":
        del files[f"{SLICE_ROOT}pairs/{SLICE_BUCKETS - 1}.json"]
    elif case == "blocks":
        moved = json.loads((tmp_path / block).read_bytes())["criteria"][-1]
        change(block, lambda value: value["criteria"].pop())
        change(f"{SLICE_ROOT}blocks/1.json", lambda value: value["criteria"].insert(0, moved))
    else:
        build = json.loads((tmp_path / block).read_bytes())["build"]
        files[f"{SLICE_ROOT}pairs/{SLICE_BUCKETS}.json"] = None
        (tmp_path / f"{SLICE_ROOT}pairs/{SLICE_BUCKETS}.json").write_text(
            json.dumps({"build": build, "pairs": {}, "codes": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="나눈 급여기준"):
        verify_search_slices(tmp_path, files, json.loads)


@pytest.mark.parametrize("case", ["finder", "heads", "pairs", "pins", "index"])
def test_release_check_rejects_well_formed_files_of_another_build(tmp_path, case):
    """Every pin agrees with the others and every file has the right form, but the pin is not the one of these files."""
    files = published(tmp_path)
    paths = [path for path in files if path.startswith(SLICE_ROOT)]
    values = {path: json.loads((tmp_path / path).read_bytes()) for path in paths}
    if case == "finder":
        scores = next(iter(next(value["pieces"] for path, value in values.items() if "/find/" in path and value["pieces"]).values()))[1]
        scores[0] = scores[0] % 1020 + 1
    elif case == "heads":
        values[f"{SLICE_ROOT}heads.json"]["heads"][0][3] += 1
    elif case == "pairs":
        next(value["pairs"] for path, value in values.items() if "/pairs/" in path and value["pairs"]).popitem()
    elif case == "index":
        (tmp_path / "search-index.json").write_bytes((tmp_path / "search-index.json").read_bytes() + b" ")
    else:
        build = values[paths[0]]["build"]
        other = sha256(b"".join(sha256((tmp_path / path).read_bytes()).digest() for path in ("search-index.json", "coverage/phase1.json"))).hexdigest()[:12]
        for value in values.values():
            value["build"] = other
        home = (tmp_path / "index.html").read_text(encoding="utf-8")
        (tmp_path / "index.html").write_text(home.replace(build, other), encoding="utf-8")
    for path, value in values.items():
        (tmp_path / path).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="판본"):
        verify_search_slices(tmp_path, files, json.loads)


# What someone may type, and what the title or text of a found criterion must say.
EVERYDAY = {"충치": "우식", "스케일링": "치석제거", "수면내시경": "진정내시경", "신경치료": "근관치료", "이뽑기": "발치", "독감": "인플루엔자", "중풍": "뇌졸중",
            "시험관아기": "보조생식", "물사마귀": "연속종", "뼈엉성증": "골다공증", "간질": "뇌전증", "쓸개": "담낭", "심장동맥": "관상동맥", "GERD": "위식도역류질환", "PCI": "관상동맥중재술", "PAH": "폐동맥고혈압"}


def test_everyday_words_reach_published_criteria(tmp_path):
    """Every official name in the table is still written in a published criterion, and the common ones in a title."""
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    rows = json.loads((Path(site) / "search-index.json").read_text(encoding="utf-8"))
    missing = [word for word, official in EVERYDAY_NAMES.items()
               if not any(phrase_in(f"{row['title']}\n{row['body']}", official)
                          or phrase_in(row.get("class_header") or "", official)
                          or all(part in row["title"] for part in official.split()) for row in rows)]
    assert not missing
    assert not [word for word, official in EVERYDAY.items() if not any(phrase_in(row["title"], official) for row in rows)]


@pytest.mark.parametrize(("typed", "leads"), {
    "충치": "우식", "스케일링": "치석제거", "독감 검사": "인플루엔자", "목디스크": "경추부", "허리디스크": "요추부", "연골주사": "hyaluronate",
    "시험관아기": "보조생식", "간질약": "뇌전증약", "척추 MRI": "척추 자기공명", "뇌 MRI": "뇌, 뇌혈관", "고혈압약": "고혈압약제",
    "골다공증약": "골다공증치료제", "B형간염 약": "B형간염치료제", "에이즈 약": "에이즈치료제", "유방 초음파": "유방·액와부", "인도시아닌그린": "인도시아닌그린", "도네페질": "품명: 아리셉트정 등), 패취제",
    "PET": "양전자방출단층촬영", "GERD": "위식도역류질환", "PAH": "폐동맥고혈압",
}.items())
def test_everyday_words_lead_with_the_right_criterion(typed, leads):
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    done = subprocess.run([sys.executable, "-m", "drug_criteria.cli.search", "--no-open", "--json", "--site", site, typed],
                          text=True, capture_output=True)
    assert done.returncode == 0, done.stderr[-1000:]
    assert leads in json.loads(done.stdout)["groups"][0]["representative"]["title"]


@pytest.mark.parametrize(("typed", "respaced"), [("만성 폐쇄성 폐질환", "만성폐쇄성폐질환"), ("유전성 혈관부종", "유전성혈관부종"), ("파킨슨 병", "파킨슨병"), ("유방 암", "유방암"),
                                                  ("비소세포 폐암", "비소세포폐암"), ("소세포성 폐암", "소세포폐암"), ("비호지킨 림프종", "비호지킨림프종"), ("급성 골수성 백혈병", "급성골수성백혈병")])
def test_spacing_does_not_change_the_criteria_found(typed, respaced):
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    found = []
    for query in (typed, respaced):
        done = subprocess.run([sys.executable, "-m", "drug_criteria.cli.search", "--no-open", "--json", "--site", site, query],
                              text=True, capture_output=True)
        assert done.returncode == 0, done.stderr[-1000:]
        found.append({group["representative"]["target"] for group in json.loads(done.stdout)["groups"] if group["tier"] != "semantic"})
    assert found[0] == found[1] != set()


@pytest.mark.parametrize(("typed", "word", "label"), [
    ("NHL rituximab", "rituximab", "제목에 낱말 모두 포함"), ("유방암 paclitaxel", "paclitaxel", "제목에 낱말 모두 포함"),
    ("대장암 oxaliplatin", "oxaliplatin", "제목에 낱말 모두 포함"), ("ESRD", "말기", "본문 문구 일치"), ("암 검사", "암검사", "제목 문구 일치")])
def test_a_cancer_with_a_drug_and_an_abbreviation_find_criteria_that_say_so(typed, word, label):
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    done = subprocess.run([sys.executable, "-m", "drug_criteria.cli.search", "--no-open", "--json", "--site", site, typed],
                          text=True, capture_output=True)
    assert done.returncode == 0, done.stderr[-1000:]
    first = json.loads(done.stdout)["groups"][0]
    assert (first["tier"], first["match"]) == ("whole_phrase", label)
    held = [row for row in json.loads((Path(site) / "search-index.json").read_text(encoding="utf-8"))
            if row["key"] == first["representative"]["target"]]
    assert held and any(word in row["title"] + row["body"] for row in held)


@pytest.mark.parametrize(("typed", "chapter"), [
    ("소세포폐암", "소세포폐암"), ("소세포폐암 atezolizumab", "소세포폐암"), ("SCLC", "소세포폐암"), ("호지킨림프종", "호지킨림프종"),
    ("호지킨림프종 brentuximab", "호지킨림프종"), ("비호지킨림프종 rituximab", "비호지킨림프종"), ("골 암 항암제", "골암"),
    ("중추신경계 암 항암제", "중추신경계암")])
def test_a_cancer_never_lists_its_opposite(typed, chapter):
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    done = subprocess.run([sys.executable, "-m", "drug_criteria.cli.search", "--no-open", "--json", "--site", site, typed],
                          text=True, capture_output=True)
    assert done.returncode == 0, done.stderr[-1000:]
    filed = [group["representative"]["facets"].get("cancer") for group in json.loads(done.stdout)["groups"]
             if group["tier"] == "whole_phrase"]
    assert filed[0] == chapter
    assert {"소세포폐암": "비소세포폐암", "호지킨림프종": "비호지킨림프종"}.get(chapter) not in filed


@pytest.mark.parametrize(("typed", "opposite"), [
    ("소세포폐암 키트루다", "비소세포폐암"), ("소세포폐암 면역항암제", "비소세포폐암"), ("소세포성 폐암 방사선", "비소세포폐암"),
    ("호지킨림프종 면역항암제", "비호지킨림프종"), ("비소세포폐암 면역항암제", "소세포폐암")])
def test_similar_rows_never_come_from_the_opposite_cancer(typed, opposite):
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    done = subprocess.run([sys.executable, "-m", "drug_criteria.cli.search", "--no-open", "--json", "--site", site, typed],
                          text=True, capture_output=True)
    assert done.returncode == 0, done.stderr[-1000:]
    assert opposite not in [group["representative"]["facets"].get("cancer") for group in json.loads(done.stdout)["groups"]
                            if group["tier"] == "semantic"]


def test_a_published_cancer_typed_apart_is_the_same_cancer():
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    rows = json.loads((Path(site) / "search-index.json").read_text(encoding="utf-8"))
    names = {part.strip() for row in rows for part in criterion_facets(row).get("cancer", "").split("/")}
    for name in sorted(name for name in names if re.fullmatch("[가-힣]+암", name)):
        assert parse_query(f"{name[:-1]} 암 항암제")["query"] == f"{name} 항암제"


@pytest.mark.parametrize("typed", ["유방암", "유방암 항암제", "폐암", "위암 항암제", "간암 1차", "대장암", "대장암 1차", "백혈병 항암제"])
def test_a_cancer_leads_with_the_drugs_filed_under_it(typed):
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    done = subprocess.run([sys.executable, "-m", "drug_criteria.cli.search", "--no-open", "--json", "--site", site, typed],
                          text=True, capture_output=True)
    assert done.returncode == 0, done.stderr[-1000:]
    assert json.loads(done.stdout)["groups"][0]["representative"]["target"].startswith("hira_onc:")


def test_every_criterion_of_the_word_file_that_is_published_can_be_found():
    """The words of a criterion bring it back, and words of a criterion that left the site are ignored."""
    criteria, coverage = sample()
    words = {"criteria": {"b": ["연골주사"], "gone": ["옛말"]}, "names": {"관절강": ["무릎속"]}, "answers": {"도가니": ["gone", "b"], "옛말": ["gone"]}}
    _, files = criteria_slices(criteria, coverage, words)
    load = lambda number: json.loads(files[f"{SLICE_ROOT}find/{number}.json"])
    at = json.loads(files[f"{SLICE_ROOT}keys.json"])["keys"].index("b")
    assert [find(query, load)[:1] for query in ("연골주사", "무릎속", "도가니", "옛말")] == [[at], [at], [at], []]


def test_a_broad_word_is_quick_on_the_day_the_page_opens_on():
    site = os.environ.get("CRITERIA_SLICE_SITE")
    if not site:
        pytest.skip("published site only")
    assert json.loads((Path(site) / f"{SLICE_ROOT}heads.json").read_text(encoding="utf-8"))["day"] == opening_day(site)


def test_words_written_for_another_regimen_are_not_used():
    """A regimen's key ends in its number in the book, and the number can pass to another regimen."""
    criteria, coverage = sample()
    words = {"criteria": {"b": ["쿼카별빛"], "gone": ["옛말"]}, "names": {}, "answers": {}, "titles": {"b": ["다른 요법"]}}
    title = next(item["title"] for item in json.loads(criteria) if item["key"] == "b")
    for titles, found in ((words["titles"], 0), ({"b": [title]}, 1)):
        given = {**words, "titles": titles}
        _, files = criteria_slices(criteria, coverage, given)
        assert len(find("쿼카별빛", lambda number: json.loads(files[f"{SLICE_ROOT}find/{number}.json"]))) == found
        silent, unused = word_gaps(criteria, given)
        assert "b" not in silent and unused == (["gone"] if found else ["b", "gone"])


def test_a_broad_word_loads_only_the_criteria_that_lead(tmp_path):
    """Titles decide the first rows, so the texts of the rest wait for the full index."""
    day = "20260303"
    rows = [row(f"k{number:03}", f"무릎 치료 {'가' * (number % 7)}" if number % 3 else f"기준 {number}", "무릎 환자 자71", series="mohw_benefit",
                sequence=f"{number}:r{number}", effective_date=f"2025{1 + number % 12:02}01") for number in range(200)]
    members = [{"item_id": item["key"], "revision_id": f"r{number}", "valid_from": item["effective_date"], "valid_to": "20260101" if number % 5 == 0 else None,
                "unverified_from": None, "proof": [{"checked_through": day}], "kind": "operative"} for number, item in enumerate(rows)]
    rows += [row(f"onc{number:03}", f"요법 {number}", "", series="hira_onc", class_header="Ⅰ. 항암요법 › 주요 암종별 항암요법 › 9. 유방암(Breast Cancer) › 1. 고식적",
                 notice_checked_through=day) for number in range(120)]
    view = {"schema_version": 1, "build_id": "x", "as_of": day, "sources": [], "benefit_members": members, "date_members": [], "response_feed_runs": [[0, 200], [1, 120]]}
    _, files = criteria_slices(json.dumps(rows, ensure_ascii=False).encode(), json.dumps(view).encode())
    (tmp_path / "files.json").write_text(json.dumps({path.removeprefix(SLICE_ROOT): json.loads(body) for path, body in files.items()}))
    script = ("const core=require(process.argv[1]),files=JSON.parse(require('node:fs').readFileSync(process.argv[2])),asked=new Set();"
              "let gone='';const load=async path=>{asked.add(path);if(path===gone)throw Error(path);return files[path]};"
              "(async()=>{const show=async plain=>{asked.clear();const found=await core.criterionSlices([process.argv[3]],'',load,plain);"
              "return [[...new Set(found.raw.map(row=>row.key))],[...asked].filter(path=>path.startsWith('blocks/')).length]};"
              "console.log(JSON.stringify([await show({day:process.argv[4]}),await show(null),await show({day:'20250601'}),(gone='past.json',await show({day:'20250601'}))]))})()")

    def shown(word):
        return json.loads(subprocess.run(["node", "-e", script, str(ASSETS / "search-core.js"), str(tmp_path / "files.json"), word, day],
                                         capture_output=True, text=True, check=True).stdout)
    (lead, few), (everything, many), (then, fewer), unread = shown("유방암")
    assert len(lead) == 10 and few <= 10 < many
    # Without the titles of other days everything is read on another day.
    assert len(then) == 10 and fewer <= 10 and unread == [everything, many]
    (lead, few), (everything, many), (then, fewer), unread = shown("무릎")
    began = {item["key"]: item["effective_date"] for item in rows}
    assert len(then) == 10 and fewer <= 10 and unread == [everything, many] and max(map(began.get, then)) <= "20250601"
    ended = {member["item_id"] for member in members if member["valid_to"]}
    titled = [item for item in rows if "무릎" in item["title"] and item["key"] not in ended]
    order = sorted(titled, key=lambda item: (len(item["title"].replace(" ", "")), -int(item["effective_date"]), item["key"]))
    assert set(lead) == {item["key"] for item in order[:10]} and few <= 10 < many and len(everything) == 200
    # No title says it: the texts decide, so everything is read.
    (lead, few), (everything, many), *_ = shown("환자")
    assert len(lead) == len(everything) == 200 and few == many
    # A text that names a code comes before a title that writes it, and the file has no texts.
    (lead, few), (everything, many), *_ = shown("자71")
    assert len(lead) == len(everything) == 200 and few == many
