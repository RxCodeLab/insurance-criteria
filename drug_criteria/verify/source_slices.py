"""Checks the sliced criteria files against the approved index and coverage, without using their builder.

Word-pair lists, finder scores and answers, and the dates of heads.json are checked for form and range, and against the build that names
all files. tests/test_criteria_slices.py compares them byte for byte on the
built site before upload (update.yml).
"""
import json
import re
from hashlib import sha256
from itertools import accumulate

ROOT = "search-slices/"
PAIR_FILES = 1024
CRITERIA_PER_BLOCK = 8
MEMBER_FIELDS = ("benefit_members", "date_members")


def _postings(bucket, name, count):
    for value, gaps in bucket[name].items():
        positions = [step - 1 for step in accumulate(gaps)]
        if not gaps or any(type(gap) is not int or gap < 1 for gap in gaps) or positions[-1] >= count:
            raise ValueError("나눈 급여기준 검색 자료의 위치가 올바르지 않습니다.")
        yield value, positions


def verify_search_slices(site, files, read_json):
    published = {path for path in files if path.startswith(ROOT)}
    home = (site / "index.html").read_text(encoding="utf-8") if "index.html" in files else ""
    pins = re.findall(r'<meta name="search-slices"[^>]*>', home)
    if not published and not pins:
        return published
    criteria, coverage = (site / "search-index.json").read_bytes(), (site / "coverage/phase1.json").read_bytes()
    rows, view = read_json(criteria), read_json(coverage)
    # The build the home page names. The last check works it out from the files.
    build = "".join(re.findall(r'data-build="([0-9a-f]{12})"', "".join(pins)))
    content = {path: read_json((site / path).read_bytes()) for path in published}
    numbers = {kind: sorted(int(path.removeprefix(f"{ROOT}{kind}/").removesuffix(".json"))
                            for path in published if path.startswith(f"{ROOT}{kind}/")) for kind in ("pairs", "blocks", "find")}
    if (pins != [f'<meta name="search-slices" content="{ROOT}" data-build="{build}" data-revisions="{len(rows)}">']
            or any(file["build"] != build for file in content.values())
            or numbers["pairs"] != list(range(PAIR_FILES)) or numbers["find"] != list(range(PAIR_FILES))
            or numbers["blocks"] != list(range(-(-len({row["key"] for row in rows}) // CRITERIA_PER_BLOCK)))
            or len(published) != sum(map(len, numbers.values())) + 6):
        raise ValueError("나눈 급여기준 검색 자료의 판본 또는 파일 목록이 일치하지 않습니다.")
    scope = {key: value for key, value in view.items() if key not in {*MEMBER_FIELDS, "response_feed_runs"}}
    if content[f"{ROOT}scope.json"] != {"build": build, "coverage": scope}:
        raise ValueError("나눈 급여기준 검색 자료의 수록 범위가 일치하지 않습니다.")
    feeds = [code for code, count in view["response_feed_runs"] for _ in range(count)]
    members = {}
    for field in MEMBER_FIELDS:
        for member in view.get(field, ()):
            members.setdefault(member["item_id"], []).append(member)
    criteria_count, seen, codes, keys = 0, set(), [], []
    for number in numbers["blocks"]:
        block = content[f"{ROOT}blocks/{number}.json"]
        if block.keys() != {"build", "criteria"} or (
                len(block["criteria"]) != CRITERIA_PER_BLOCK and number != numbers["blocks"][-1]):
            raise ValueError("나눈 급여기준 검색 자료의 형식이 올바르지 않습니다.")
        for entries, dated in block["criteria"]:
            key = entries[0][2]["key"]
            if dated != members.get(key, []) or any(
                    index in seen or row["key"] != key or row != rows[index] or feed != feeds[index]
                    for index, feed, row in entries):
                raise ValueError("나눈 급여기준 검색 자료가 전체 색인과 일치하지 않습니다.")
            seen.update(index for index, _, _ in entries)
            codes.append({code for _, _, row in entries for code in row.get("cited_codes", ())})
            keys.append(key)
            criteria_count += 1
    if len(seen) != len(rows) or criteria_count != len({row["key"] for row in rows}):
        raise ValueError("나눈 급여기준 검색 자료에 빠지거나 겹친 개정이 있습니다.")
    first = {}
    for row in rows:
        first.setdefault(row["key"], (row.get("series", ""), row["class_no"], row["key"]))
    # The browser numbers the criteria by series, class and key.
    if content.get(f"{ROOT}keys.json") != {"build": build, "keys": keys} or keys != sorted(first, key=first.get):
        raise ValueError("나눈 급여기준 검색 자료의 기준 순서가 일치하지 않습니다.")
    heads = content[f"{ROOT}heads.json"]
    titles = {}
    for number in numbers["blocks"]:
        for entries, dated in content[f"{ROOT}blocks/{number}.json"]["criteria"]:
            titles[entries[0][2]["key"]] = ({row["title"] for _, _, row in entries} | {member.get("title_display") for member in dated},
                                            {row.get("aliases") or "" for _, _, row in entries}, {row.get("class_header") or "" for _, _, row in entries},
                                            entries[0][2].get("page_path"))
    if heads.keys() != {"build", "day", "classes", "heads", "words"} or not re.fullmatch(r"\d{8}", heads["day"]) or len(heads["heads"]) != criteria_count or any(
            head[0] not in titles[key][0] or head[1] not in titles[key][1] or heads["classes"][head[2]] not in titles[key][2]
            for key, head in zip(keys, heads["heads"])) or [
            key for _, key in sorted((head[5], key) for key, head in zip(keys, heads["heads"]))] != sorted(keys):
        raise ValueError("나눈 급여기준 검색 자료의 제목 목록이 전체 색인과 일치하지 않습니다.")
    past = content[f"{ROOT}past.json"]
    if past.keys() != {"build", "classes", "heads"} or len(past["heads"]) != criteria_count or any(
            not spans or len(spans[0]) != 6 or [span[0] for span in spans] != sorted({span[0] for span in spans}) or any(
                len(span) not in (3, 6) or len(span) == 6 and (
                    span[3] not in titles[key][0] or span[4] not in titles[key][1] or past["classes"][span[5]] not in titles[key][2]) for span in spans)
            for key, spans in zip(keys, past["heads"])):
        raise ValueError("나눈 급여기준 검색 자료의 날짜별 제목 목록이 전체 색인과 일치하지 않습니다.")
    pages = content.get(f"{ROOT}pages.json", {})
    if pages.keys() != {"build", "pages"} or len(pages["pages"]) != criteria_count or any(
            page != [key] if titles[key][3] is None else f"criteria/{page}.html" != titles[key][3]
            for key, page in zip(keys, pages["pages"])):
        raise ValueError("나눈 급여기준 검색 자료의 페이지 주소가 전체 색인과 일치하지 않습니다.")
    if (words := heads["words"]) is not None or "search-lookup.json" in files:
        lookup, at = read_json((site / "search-lookup.json").read_bytes()), {key: position for position, key in enumerate(keys)}
        places = lambda targets: sorted(at[key] for key in {lookup["targets"][target][0] for target in targets} if key in at)
        if words != {"scoring": lookup["scoring"], "generic": lookup["generic"], "formless": places(lookup["formless"]),
                     "forms": {name: places(targets) for name, targets in lookup["forms"].items()}}:
            raise ValueError("나눈 급여기준 검색 자료의 낱말 규칙이 유사 기준 조회와 일치하지 않습니다.")
    drugs = content[f"{ROOT}drugs.json"]
    if drugs.keys() != {"build", "drugs"}:
        raise ValueError("나눈 급여기준 검색 자료의 형식이 올바르지 않습니다.")
    for _ in _postings(drugs, "drugs", criteria_count):
        pass
    for number in numbers["find"]:
        bucket = content[f"{ROOT}find/{number}.json"]
        if bucket.keys() != {"build", "pieces", "answers"} or any(
                len(gaps) != len(scores) or any(type(score) is not int or not 1 <= score <= 1020 for score in scores)
                for gaps, scores in bucket["pieces"].values()) or any(
                not found or any(type(position) is not int or not 0 <= position < criteria_count for position in found)
                for found in bucket["answers"].values()):
            raise ValueError("나눈 급여기준 검색 자료의 찾기 파일이 올바르지 않습니다.")
        for _ in _postings({"pieces": {piece: gaps for piece, (gaps, _) in bucket["pieces"].items()}}, "pieces", criteria_count):
            pass
    posted = [set() for _ in codes]
    for number in numbers["pairs"]:
        bucket = content[f"{ROOT}pairs/{number}.json"]
        if bucket.keys() != {"build", "pairs", "codes"} or any(len(pair) != 2 for pair in bucket["pairs"]):
            raise ValueError("나눈 급여기준 검색 자료의 형식이 올바르지 않습니다.")
        for _ in _postings(bucket, "pairs", criteria_count):
            pass
        for code, positions in _postings(bucket, "codes", criteria_count):
            for position in positions:
                posted[position].add(code)
    if posted != codes:
        raise ValueError("나눈 급여기준 검색 자료의 코드 연결이 전체 색인과 일치하지 않습니다.")
    digest = sha256(sha256(criteria).digest() + sha256(coverage).digest())
    for path in sorted(published):
        payload = {name: value for name, value in content[path].items() if name != "build"}
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        digest.update(sha256(path.encode()).digest() + sha256(encoded.encode()).digest())
    if digest.hexdigest()[:12] != build:
        raise ValueError("나눈 급여기준 검색 자료의 판본 또는 파일 목록이 일치하지 않습니다.")
    return published
