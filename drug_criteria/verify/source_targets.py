import re
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import urlsplit

from drug_criteria.contracts.mfds_permits import PERMIT_DETAIL_URL
from drug_criteria.contracts.source_authorization import (
    HIRA_BOOK, SOURCE_POLICY, TARGET_ROW_POLICY, content_hash, require_source_role,
)



class TargetFields(HTMLParser):
    def __init__(self, row_sections):
        super().__init__()
        self.row_sections = {name: [] for name in row_sections}
        self.relation_links = Counter()
        self.sections = set()
        self.section = None
        self.row = None
        self.in_meta = False
        self.in_main = False
        self.in_heading = False
        self.heading = []
        self.headings = 0

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if len(attrs) != len(attributes):
            raise ValueError("약제 대상의 HTML 속성이 중복되었습니다.")
        if tag == "main":
            self.in_main = True
        elif tag == "h1" and self.in_main:
            self.headings += 1
            self.in_heading = True
        elif tag == "section" and self.in_main:
            self.section = attrs.get("id")
            if self.section in self.sections:
                raise ValueError("약제 대상의 공개 구역이 중복되었습니다.")
            self.sections.add(self.section)
        elif tag == "li" and self.section in self.row_sections:
            if self.row is not None or "data-target-row" not in attrs:
                raise ValueError("약제 대상의 출처 행을 해석할 수 없습니다.")
            self.row = [[], [], [], None]
        elif self.row is not None and tag == "p" and attrs.get("class") == "meta":
            self.in_meta = True
        elif self.row is not None and tag == "span" and "data-coverage-state" in attrs:
            if self.row[3] is not None:
                raise ValueError("약제 대상의 날짜 상태가 중복되었습니다.")
            self.row[3] = {key[5:]: value for key, value in attrs.items()
                           if key.startswith("data-") and key != "data-coverage-state"}
        if tag == "a" and (href := attrs.get("href")):
            try:
                address = urlsplit(href)
            except ValueError:
                raise ValueError("약제 대상의 원천 주소를 해석할 수 없습니다 (targets/drug/).") from None
            if HIRA_BOOK.fullmatch(address.path) or (self.section in ("target-regimens", "target-relations") and (address.scheme or address.netloc)):
                self.relation_links[href] += 1
            if self.row is not None:
                self.row[2].append(href)

    def handle_endtag(self, tag):
        if tag == "main":
            self.in_main = False
        elif tag == "h1":
            self.in_heading = False
        elif tag == "section":
            self.section = None
        elif tag == "p":
            self.in_meta = False
        elif tag == "li" and self.row is not None:
            heading, meta, links, status = self.row
            fields = [" ".join("".join(heading).split()), " ".join("".join(meta).split()), links, status]
            self.row_sections[self.section].append(content_hash(fields))
            if self.section == "target-permits":
                official = re.escape(PERMIT_DETAIL_URL) + r"[0-9]{9}"
                if len(links) != 1 or re.fullmatch(official, links[0]) is None:
                    raise ValueError("약제 대상 품목 허가의 공식 위치가 올바르지 않습니다.")
            self.row = None

    def handle_data(self, data):
        if self.in_heading:
            self.heading.append(data)
        if self.row is not None:
            self.row[int(self.in_meta)].append(data)


def verify_targets(site, paths, authorizations):
    actual = {path for path in paths if path.startswith("targets/drug/") and path.endswith(".html")}
    if actual != authorizations.keys():
        raise ValueError("약제 대상 페이지의 인가 목록이 누락되었습니다.")
    for page_number, (path, authority) in enumerate(sorted(authorizations.items()), 1):
        locator = f"targets/drug/, 파일 {page_number}"
        if authority["rows"].keys() != TARGET_ROW_POLICY.keys():
            raise ValueError("약제 대상의 출처 구역 인가가 누락되었습니다.")
        page = TargetFields(authority["rows"])
        page.feed((site / path).read_text(encoding="utf-8"))
        page.close()
        if page.headings != 1 or content_hash(["target-label", "".join(page.heading)]) != authority["heading"]:
            raise ValueError(f"약제 대상 제목이 인가 목록과 일치하지 않습니다 ({locator}).")
        if page.relation_links - Counter(authority["relation_links"]):
            raise ValueError(f"약제 대상의 근거 링크가 인가한 판본과 쪽수에 일치하지 않습니다 ({locator}).")
        expected = {}
        for section, rows in authority["rows"].items():
            source, transform = TARGET_ROW_POLICY[section]
            expected[section] = []
            for digest, use, applied, evidence in rows:
                require_source_role(source, transform, "target-display")
                if (use != "target-display" or applied != transform or len(evidence) != 1
                        or len(evidence[0]) != 6 or evidence[0][0] != source or not all(evidence[0])):
                    raise ValueError(f"약제 대상 행에 원천 판본 또는 사용처가 없습니다 ({locator}).")
                expected[section].append(digest)
        if {key: sorted(rows) for key, rows in page.row_sections.items()} != expected:
            raise ValueError(f"약제 대상의 약가·허가·FAQ 필드가 인가 목록과 일치하지 않습니다 ({locator}).")


def verify_target_routes(site, files, grants, authorizations, read_json):
    index_path = "targets/index.json"
    routes = {path for path in files if path.startswith("targets/codes/")}
    if index_path not in files:
        if routes or grants is not None or authorizations:
            raise ValueError("약제 대상 조회 색인이 누락되었습니다.")
        return
    if grants is None:
        raise ValueError("약제 대상 조회 인가 목록이 누락되었습니다.")
    index = read_json((site / index_path).read_bytes())
    if index.keys() != {"version", "targets", "names", "shards"} or type(index["version"]) is not int or index["version"] != 1:
        raise ValueError("약제 대상 조회 색인에 인가되지 않은 필드가 있습니다.")
    targets = index["targets"]
    for key, (path, label, level) in targets.items():
        if (path not in authorizations or level not in {"성분", "복합 성분"}
                or content_hash(["target-label", label]) != authorizations[path]["heading"]
                or grants["targets"].get(key) != content_hash([path, label, level])):
            raise ValueError("약제 대상 조회 경로가 인가 목록과 일치하지 않습니다.")
    if (targets.keys() != grants["targets"].keys() or len(targets) != len(authorizations)
            or {item[0] for item in targets.values()} != authorizations.keys()):
        raise ValueError("약제 대상 조회 범위가 인가 목록과 일치하지 않습니다.")
    shards = index["shards"]
    if routes != {f"targets/codes/{prefix}.json" for prefix in shards}:
        raise ValueError("약제 대상 코드 조각이 인가한 경로와 일치하지 않습니다.")
    codes = set()
    for prefix, digest in shards.items():
        path = f"targets/codes/{prefix}.json"
        if files[path][0] != digest:
            raise ValueError("약제 대상 코드 조각의 지문이 일치하지 않습니다.")
        for code, rows in read_json((site / path).read_bytes()).items():
            if not re.fullmatch(r"[a-z0-9]{9}", code) or code[:3] != prefix or code in codes:
                raise ValueError("약제 대상 코드가 인가한 조각과 일치하지 않습니다.")
            evidence = grants["codes"].get(code, ())
            if len(rows) != len(evidence):
                raise ValueError("약제 대상 코드가 검토한 원천과 일치하지 않습니다.")
            for row, (digest, purpose, transform, origins) in zip(rows, evidence, strict=True):
                scheme, level, target, day = row
                if (target not in targets or (scheme, level) not in {("약가기준 보험코드", "제품"), ("주성분코드", "성분")}
                        or (day and (level != "제품" or not re.fullmatch(r"[0-9]{8}", day)))):
                    raise ValueError("약제 대상 코드에 인가되지 않은 연결이 있습니다.")
                source, edition, artifact, locator, owner, credit = origins[0] if len(origins) == 1 else ("",) * 6
                field = "insurance_code" if level == "제품" else "ingredient_code"
                if (purpose != "target-code" or transform != "code-to-target" or digest != content_hash(row)
                        or source != "hira-product-catalogue" or not edition or not re.fullmatch(r"[a-f0-9]{64}", artifact)
                        or len(locator) != 2 or locator[1] != field or not owner
                        or (field == "insurance_code" and locator[0].lower() != code)
                        or credit != SOURCE_POLICY[source]["reuse"] or "exact_route" not in SOURCE_POLICY[source]["roles"]["code"]):
                    raise ValueError("약제 대상 코드의 원천 판본 또는 사용처가 인가 목록과 일치하지 않습니다.")
            codes.add(code)
    if codes != grants["codes"].keys():
        raise ValueError("약제 대상 코드가 검토한 원천과 일치하지 않습니다.")
