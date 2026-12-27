import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import unescape
from urllib.parse import unquote

from drug_criteria.contracts.mfds_permits import PERMIT_DETAIL_URL


MANIFEST_PATH = "coverage/source-editions.json"
LEGACY_AUDIT_PATH = "coverage/stage5-sources.json"
AUDIT_NAME = "stage5-source-audit.json"
RELEASE_NAME = "stage5-release.json"
RELEASE_POINTER = "coverage/release-receipt.json"
REVIEWED_CLAIMS_PATH = "coverage/reviewed-claims.json"
REVIEWED_CLAIMS_SCRIPT = "coverage/reviewed-claims.js"
REVIEWED_CLAIM_FIELDS = frozenset({"kind", "label", "scope", "source", "unit", "value"})

def valid_reviewed_claim(claim):
    if (not isinstance(claim, dict) or not REVIEWED_CLAIM_FIELDS <= claim.keys()
            or claim.keys() - REVIEWED_CLAIM_FIELDS - {"group", "related_source", "item"}):
        return False

    def citation(source):
        if not isinstance(source, list) or len(source) != 6:
            return False
        notice, attachment, checksum, table, row, url = source
        return (isinstance(notice, str) and re.fullmatch(r"[0-9]{4}-[0-9]+", notice)
                and type(attachment) is int and attachment > 0
                and isinstance(checksum, str) and re.fullmatch(r"[0-9a-f]{64}", checksum)
                and all(type(number) is int and number >= 0 for number in (table, row))
                and isinstance(url, str) and re.fullmatch(r"https://www\.law\.go\.kr/admRulInfoP\.do\?admRulSeq=[0-9]+", url))

    value = claim["value"]
    return (all(isinstance(claim[key], str) and claim[key] for key in ("kind", "scope", "label"))
            and isinstance(claim.get("group", ""), str)
            and ("item" not in claim or isinstance(claim["item"], str) and bool(claim["item"]))
            and (claim["unit"] is None or isinstance(claim["unit"], str))
            and (value is None or type(value) is int and value > 0
                 or isinstance(value, list) and bool(value) and all(isinstance(item, str) and item for item in value))
            and bool(citation(claim["source"]))
            and ("related_source" not in claim or bool(citation(claim["related_source"]))))


PRODUCT_PERMIT_GRANTS = (
    ("hira-product-catalogue", "code", "exact_route"),
    ("mfds", "item", "permit-detail"),
)
HIRA_LINK_SERIES = {"hira_onc": "hira-oncology", "hira_guideline": "hira-guideline"}
SOURCE_POLICY = {
    "version": 4,
    "mohw_benefit": {
        "reuse": "저작권법 제7조제2호",
        "roles": {"title": ["lexical", "result_label"], "assignment": ["exact_route"],
                  "proof": ["date_state", "result_label"], "body": ["lexical", "snippet", "download"],
                  "claim": ["typed_evidence"], "reviewed_alias": ["reviewed_exact_alias"], "heading": ["result_label"], "link": ["result_label"],
                  "table": ["snippet"], "citation": ["lexical"]},
    },
    "mohw_drug": {"reuse": "저작권법 제7조제2호", "roles": {
        "title": ["lexical", "result_label", "term_posting", "passage"],
        "heading": ["lexical", "snippet", "term_posting", "passage", "result_label"],
        "body": ["lexical", "snippet", "download", "vocabulary", "term_posting", "passage"],
        "proof": ["date_state", "result_label"], "alias": ["lexical", "result_label", "term_posting"],
        "link": ["result_label"], "table": ["snippet"], "citation": ["lexical"],
    }},
    "mohw_notice": {"reuse": "저작권법 제7조제2호", "roles": {
        "title": ["lexical", "result_label"], "body": ["lexical", "snippet", "download"],
        "table": ["snippet", "download"], "proof": ["result_label"], "link": ["result_label"],
    }},
    "reviewed_qa": {"reuse": "검토된 공개 질의응답", "roles": {
        "title": ["lexical", "result_label"], "body": ["lexical", "snippet", "download"],
        "table": ["snippet", "download"], "proof": ["result_label"], "link": ["result_label"],
        "attribution": ["result_label", "download"],
    }},
    "mohw_relation": {"reuse": "저작권법 제7조제2호", "roles": {
        "endpoint": ["relation"], "attributes": ["relation"], "locator": ["relation"], "quote": ["relation"],
        "interval": ["relation"], "candidate": ["relation"],
    }},
    "hira_relation": {"reuse": "공식 출처 링크", "roles": {
        "endpoint": ["relation"], "locator": ["relation"], "interval": ["relation"], "candidate": ["relation"],
    }},
    "hira_faq": {"reuse": "공식 출처 링크", "roles": {
        "title": ["result_label"], "link": ["result_label"], "faq-link": ["target-display"],
    }},
    "hira_drug": {"reuse": "검토된 약제 기준 스냅샷", "roles": {
        "title": ["lexical", "result_label", "term_posting", "passage"],
        "heading": ["lexical", "snippet", "term_posting", "passage", "result_label"],
        "body": ["lexical", "snippet", "download", "vocabulary", "term_posting", "passage"],
        "alias": ["lexical", "result_label", "term_posting"], "link": ["result_label"],
        "proof": ["result_label"], "table": ["snippet"], "citation": ["lexical"],
    }},
    "hira_onc": {"reuse": "공식 출처 링크", "roles": {
        "title": ["lexical", "result_label"], "link": ["result_label"], "alias": ["lexical", "result_label"],
        "classification": ["result_label"], "proof": ["result_label"], "empty": ["result_label"],
        "citation": ["lexical"],
    }},
    "hira_guideline": {"reuse": "공식 출처 링크", "roles": {
        "title": ["lexical", "result_label"], "link": ["result_label"], "classification": ["result_label"],
        "proof": ["result_label"], "empty": ["result_label"], "citation": ["lexical"],
    }},
    "mfds": {"reuse": "이용허락범위 제한 없음 (제품 허가정보 API)",
             "url": "https://www.data.go.kr/data/15095677/openapi.do",
             "owner": "식품의약품안전처", "attribution": "의약품안전나라 품목허가",
             "field_grants": {"alias": ("lexical", "criterion-search", "reviewed-alias")},
             "roles": {
        "alias": ["lexical", "target-name"], "permit-display": ["target-display"],
        "item": ["permit-detail"], "revision": ["permit-detail"], "usage": ["permit-detail"],
    }},
    "hira-product-catalogue": {"reuse": "공공누리 제1유형 (출처표시), 제3자 권리 포함 (저작권 표시)",
                               "url": "https://www.data.go.kr/data/15054445/openapi.do",
                               "owner": "건강보험심사평가원", "attribution": "약가기준정보조회",
                               "field_grants": {"code": ("lexical", "criterion-search", "coded-citation")},
                               "roles": {
        "code": ["lexical", "exact_route"], "product-display": ["target-display"], "name": ["target-name"],
    }},
    "3074384": {"reuse": "제3자 권리 포함", "roles": {"code": ["exact_route"], "name": ["exact_route", "browse"],
                                               "link": ["result_label"]}},
    "15021028": {"reuse": "제3자 권리 포함", "roles": {"code": ["exact_route"], "link": ["result_label"]}},
    "15074794": {"reuse": "제3자 권리 포함", "roles": {}},
    "15077713": {"reuse": "공공누리 제1유형", "url": "https://www.data.go.kr/data/15077713/fileData.do",
                 "roles": {"statistics": ["exact_route", "detail"]}},
    "43592": {"reuse": "저작권법 제7조제2호", "url": "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288992",
              "roles": {"notice": ["exact_route", "detail"]}},
    "36723": {"owner": "보건복지부", "reuse": "저작권법 제7조제2호", "url": "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288582",
              "roles": {"notice": ["exact_route"], "procedure_name": ["query_rewrite", "result_label"]}},
    "36368": {"reuse": "저작권법 제7조제2호", "url": "https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288848",
              "roles": {"notice": ["exact_route"]}},
    "moiety-synonyms": {"reuse": "저장소 검토 성분 동의어", "roles": {"alias": ["target-name"]}},
}
REPOSITORY_FIXTURE_FIELDS = {"hira-product-catalogue": frozenset({
    "mdsCd", "itmNm", "gnlNmCd", "injcPthNm", "unit", "nomNm", "chgBfMdsCd", "chgAfMdsCd", "meftDivNo",
    "mnfEntpNm", "adtStaDd", "payTpNm",
})}
REPOSITORY_API_FIXTURE_FIELDS = {"hira-products/lipitor.xml": frozenset({
    "adtStaDd", "chgBfMdsCd", "gnlNmCd", "injcPthNm", "itmNm", "mdsCd", "meftDivNo",
    "mnfEntpNm", "mxCprc", "nomNm", "payTpNm", "sbstPsblTpNm", "spcGnlTpNm", "unit",
})}
REPOSITORY_SNAPSHOT_FIELDS = {"hira-product-catalogue": frozenset({
    "adtStaDd", "chgAfMdsCd", "chgBfMdsCd", "gnlNmCd", "injcPthNm", "itmNm", "lprcEssAddcCuprc", "lprcEssTpNm",
    "mdsCd", "meftDivNo", "mnfEntpNm", "mxCprc", "nomNm", "optCpmdImplTpNm", "payTpNm", "sbstPsblTpNm",
    "sellEptDd", "spcGnlTpNm", "unit",
})}
SCOPED_ROLES = {"15077713": "statistics", "43592": "notice", "36723": "notice", "36368": "notice"}


def require_source_role(source, role, use):
    if not isinstance(source, str) or use not in SOURCE_POLICY.get(source, {}).get("roles", {}).get(role, ()):
        raise ValueError("원천 역할에 해당하는 게시 인가가 없습니다.")


def require_product_permit_grant():
    for source, role, permission in PRODUCT_PERMIT_GRANTS:
        require_source_role(source, role, permission)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def content_hash(value):
    return sha256(encoded(value)).hexdigest()


@dataclass(frozen=True)
class FieldGrant:
    source: str
    edition: str
    artifact: str
    locator: object
    owner: str
    attribution: str
    uses: frozenset[str]
    transforms: frozenset[str]

    def evidence(self):
        if (not all((self.source, self.edition, self.locator, self.owner, self.attribution))
                or not re.fullmatch(r"[a-f0-9]{64}", self.artifact)):
            raise ValueError("게시 필드의 출처, 판본, 위치 또는 귀속 문구가 누락되었습니다.")
        return [self.source, self.edition, self.artifact, self.locator, self.owner, self.attribution]


def search_join_grant(source, role, row, edition, locator):
    policy = SOURCE_POLICY[source]
    permission, use, transform = policy["field_grants"][role]
    require_source_role(source, role, permission)
    return FieldGrant(source, edition, content_hash(row), locator, policy["owner"], policy["attribution"],
                      frozenset({use}), frozenset({transform}))


def compile_field(value, *, use, transform, grants):
    if not transform or not grants or not all(use in grant.uses and transform in grant.transforms for grant in grants):
        raise ValueError("게시 필드의 사용처 또는 변환이 원천 인가 범위를 벗어났습니다.")
    return [content_hash(value), use, transform, [grant.evidence() for grant in grants]]


_NOTICE_PROOF = {"key", "class_no", "notice_number", "effective_date", "sequence", "action", "source_name"}
_BOOK_PROOF = _NOTICE_PROOF | {"attachment_ordinal", "baseline_date", "book_pages", "end_unknown", "link_only",
                              "notice_label", "series", "series_label", "status", "valid_to"}
SEARCH_PROOF_FIELDS = {
    "mohw_benefit": _NOTICE_PROOF | {"addendum", "attachment_name", "attachment_ordinal", "date_note", "end_unknown", "enacted_by", "notice_issued",
                                   "notice_label", "partial", "series", "series_label", "source_position", "status",
                                   "stay", "unverified_from", "valid_to"},
    "mohw_drug": _NOTICE_PROOF | {"attachment_ordinal", "coverage_ordinal", "stay", "valid_to"},
    "hira_drug": _NOTICE_PROOF | {"attachment_ordinal", "attribution", "valid_to"},
    "hira_onc": _BOOK_PROOF | {"date_note", "notice_checked_through", "notice_deleted", "notice_earlier_unknown",
                             "notice_intervals", "partial", "unverified_from"},
    "hira_guideline": _BOOK_PROOF,
    "mohw_notice": {"effective_date", "notice_number", "sequence", "ordinal", "role"},
    "reviewed_qa": {"effective_date", "notice_number", "sequence", "ordinal", "role", "attribution", "publisher",
                    "has_source_figure", "source_ordinal"},
}
SEARCH_FIELDS = {
    **{field: ("proof", "result_label", "metadata") for fields in SEARCH_PROOF_FIELDS.values() for field in fields},
    "title": ("title", "result_label", "copy"),
    "class_header": ("heading", "result_label", "class-heading"),
    "body": ("body", "snippet", "body-limit"),
    "truncated": ("body", "snippet", "body-limit"),
    "aliases": ("alias", "lexical", "reviewed-alias"),
    "table_views": ("table", "snippet", "table-view"),
    "page_path": ("link", "result_label", "local-link"),
    "annex_path": ("link", "result_label", "local-link"),
    **{name: ("link", "result_label", "official-link")
       for name in ("hira_url", "source_url", "source_page", "notice_url", "notice_history")},
    "cited_codes": ("citation", "lexical", "coded-citation"),
}
BOOK_SEARCH_FIELDS = {
    **{field: rule for field, rule in SEARCH_FIELDS.items() if rule[0] in ("title", "link", "proof", "alias", "citation")},
    "class_header": ("classification", "result_label", "class-heading"),
    "body": ("empty", "result_label", "body-limit"),
}
SEARCH_USES = {True: "criterion-search", False: "document-search"}
SEARCH_SOURCES = {
    "criterion-search": {"mohw_benefit", "mohw_drug", "hira_drug", "hira_onc", "hira_guideline"},
    "document-search": {"mohw_notice", "reviewed_qa"},
}
TARGET_ROW_POLICY = {
    "target-products": ("hira-product-catalogue", "product-display"),
    "target-permits": ("mfds", "permit-display"),
    "target-faq": ("hira_faq", "faq-link"),
}
MFDS_PUBLIC_ITEM_FIELDS = (
    "schema_version", "complete", "item_seq", "item_name", "entp_name", "permit_date",
    "cancel_date", "status", "main_item_ingr", "main_item_ingr_eng", "edi_code", "atc_code",
    "source_url", "history_fetched_at", "class_no",
)
MFDS_PUBLIC_REVISION_FIELDS = (
    "revision_id", "content_sha256", "ee_text", "ee_doc_id", "first_observed_at",
    "last_observed_at", "normalizer_version", "official_revision_date",
)


HIRA_BOOK = re.compile(r"/ebooksc/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.pdf")


def carries_booklet(value):
    if isinstance(value, dict):
        return any(carries_booklet(key) or carries_booklet(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(carries_booklet(item) for item in value)
    if not isinstance(value, str):
        return False
    previous = None
    while previous != value:
        previous, value = value, unescape(unquote(value))
    return re.search(r"[/\\]+ebooksc[/\\]+", unicodedata.normalize("NFKC", value), re.IGNORECASE) is not None


def require_booklet_fields(row, source):
    permitted = {"hira_url", "source_url"} if isinstance(source, str) and source in HIRA_LINK_SERIES and row.get("link_only") is True else set()
    if any(carries_booklet(key) or (key not in permitted and carries_booklet(value))
           for key, value in row.items()):
        raise ValueError("심평원 책자 위치가 링크 자료의 원천과 일치하지 않습니다.")


@dataclass(frozen=True)
class ArtifactGrant:
    family: str
    pattern: str
    owner: str
    grant: str
    decoder: str = ""


ARTIFACT_GRANTS = (
    ArtifactGrant("search", r"(?:search|documents)-index\.json", "검색 색인", "fields", "search"),
    ArtifactGrant("search-slices", r"search-slices/(?:scope|keys|heads|pages|drugs|past|(?:pairs|blocks|find)/[0-9]+)\.json", "검색 색인", "fields", "search-slices"),
    ArtifactGrant("lookup", r"search-lookup\.json", "유사 기준 조회", "fields", "lookup"),
    ArtifactGrant("response-origins", r"coverage/search-response-origins\.json", "진료일 검색 판본", "fields", "lookup"),
    ArtifactGrant("source-editions", r"coverage/source-editions\.json", "출처 인가", "fields", "source-editions"),
    ArtifactGrant("release-pointer", r"coverage/release-receipt\.json", "출처 인가", "fields", "release-pointer"),
    ArtifactGrant("exact", r"targets/stage4b\.json", "정확 조회", "fields", "exact"),
    ArtifactGrant("exact-shards", r"targets/(?:exact|material-history|class-members|procedure-statistics|selective|browse-rows|browse-pages|browse-directory|routes)/[a-f0-9]{64}\.json", "정확 조회", "fields", "exact"),
    ArtifactGrant("target-routes", r"targets/(?:index|codes/[a-z0-9]{3})\.json", "약제 대상", "fields", "target-routes"),
    ArtifactGrant("target-page", r"targets/drug/[a-z0-9-]+\.html", "약제 대상", "fields-and-pin", "target-page"),
    ArtifactGrant("coverage-json", r"coverage/phase1\.json", "원장 수록 범위", "pinned"),
    ArtifactGrant("reviewed-claims", r"coverage/reviewed-claims\.json", "검토 산정 근거", "fields", "reviewed-claims"),
    ArtifactGrant("reviewed-claims-script", r"coverage/reviewed-claims\.js", "검토 산정 근거", "pinned"),
    ArtifactGrant("coverage-page", r"coverage/index\.html", "원장 수록 범위", "pinned"),
    ArtifactGrant("annex-pages", r"criteria/annex-[a-f0-9]{16}\.html", "공식 고시 별지", "pinned"),
    ArtifactGrant("criterion-pages", r"criteria/(?!annex-)[^/]+\.html", "급여기준 원장", "pinned"),
    ArtifactGrant("catalog", r"catalog/index\.html", "급여기준 원장", "pinned"),
    ArtifactGrant("changes", r"changes/(?:index\.html|atom\.xml)", "급여기준 이력", "pinned"),
    ArtifactGrant("home", r"index\.html", "사이트 홈", "pinned"),
    ArtifactGrant("crawler", r"(?:robots\.txt|sitemap\.xml)", "사이트 경로", "pinned"),
    ArtifactGrant("static", r"(?:404\.html|favicon\.ico|favicon-32\.png|apple-touch-icon\.png|og\.png|table-view\.js|revision-diff\.js)", "사이트 자산", "pinned"),
    ArtifactGrant("exact-shells", r"targets/(?:material|material-class|procedure|selective-material)\.html", "정확 조회", "pinned"),
    ArtifactGrant("exact-scripts", r"targets/stage4b-(?:core|page)\.js", "정확 조회", "pinned"),
    ArtifactGrant("mfds-index", r"mfds/(?:search-index|(?:blocks|grams)/[0-9]+)\.json", "식품의약품안전처", "pinned"),
    ArtifactGrant("permit-labels", r"mfds/labels/(?:index|cards|[a-f0-9]{64})\.json", "식품의약품안전처", "fields-and-pin", "permit-labels"),
    ArtifactGrant("mfds-items", r"mfds/items/[0-9]{9}\.json", "식품의약품안전처", "fields-and-pin", "mfds-items"),
    ArtifactGrant("product-index", r"search-products(?:|/codes/[a-z0-9]{3}|/names/[0-9]+|/groups/[a-f0-9]{64})\.json", "약가기준정보조회·의약품안전나라", "fields-and-pin", "product-index"),
)
ARTIFACT_PATTERNS = tuple((re.compile(grant.pattern), grant) for grant in ARTIFACT_GRANTS)
COVERAGE_CONTRACT_FIELDS = {"response_spec": "ranking_spec.json"}
RESPONSE_PAGE_SPEC = {"date_adapter": ("uncovered_member_state",), "filters": ("criterion_feeds",), "labels": ("feeds",)}
LOOKUP_RESPONSE_ORIGIN_FIELDS = ("source", "artifact_sha256", "attachment_ordinal")
RESPONSE_ORIGINS_PATH = "coverage/search-response-origins.json"
RESPONSE_DEFAULT_META = '<meta name="search-response" content="dated">'


RESPONSE_COVERAGE_FIELDS = frozenset({"response_feed_runs", "response_index_sha256", "response_origins_sha256", "response_spec"})


def response_build_id(build_id, fields):
    return content_hash([build_id, {key: fields[key] for key in sorted(RESPONSE_COVERAGE_FIELDS)}])


def response_page_spec(spec):
    return {**{section: {key: spec[section][key] for key in keys} for section, keys in RESPONSE_PAGE_SPEC.items()},
            "sha256": content_hash(spec)}


def response_feed_runs(origins, feeds):
    runs = []
    for origin in origins:
        code = feeds.index(origin["source"]) if origin and origin["source"] in feeds else -1
        if runs and runs[-1][0] == code:
            runs[-1][1] += 1
        else:
            runs.append([code, 1])
    return runs


def artifact_grant(path):
    for pattern, grant in ARTIFACT_PATTERNS:
        if pattern.fullmatch(path):
            return grant
    raise ValueError("게시 사용처에 대한 인가가 없는 경로입니다.")


def field_policy_digest():
    return content_hash({
        "search_sources": {purpose: sorted(sources) for purpose, sources in SEARCH_SOURCES.items()},
        "search_fields": SEARCH_FIELDS, "book_search_fields": BOOK_SEARCH_FIELDS,
        "search_proof_fields": {source: sorted(fields) for source, fields in SEARCH_PROOF_FIELDS.items()},
        "target_row_policy": TARGET_ROW_POLICY,
        "coverage_contract_fields": COVERAGE_CONTRACT_FIELDS, "response_page_spec": RESPONSE_PAGE_SPEC,
        "lookup_response_origin_fields": LOOKUP_RESPONSE_ORIGIN_FIELDS,
        "mfds_item_fields": MFDS_PUBLIC_ITEM_FIELDS, "mfds_revision_fields": MFDS_PUBLIC_REVISION_FIELDS,
        "product_permits": ["permits", "product-permit-link", PRODUCT_PERMIT_GRANTS, PERMIT_DETAIL_URL],
        "artifacts": [(item.family, item.pattern, item.owner, item.grant, item.decoder) for item in ARTIFACT_GRANTS],
    })


def target_row_fields(parts):
    heading, meta, links, status = parts
    return [" ".join(heading.split()), " ".join(meta.split()), links, status]


def public_sources(value):
    sources = {(row["source"], row["edition"], row["publisher"], row["attribution"], row["reuse"])
               for row in value["receipts"].values()}
    return {"version": 3, **{key: value[key] for key in ("build_id", "policy_sha256", "criteria_sha256")},
            "field_policy_sha256": field_policy_digest(),
            "sources": [dict(zip(("source", "edition", "publisher", "attribution", "reuse"), row))
                        for row in sorted(sources, key=encoded)]}


def permit_label_fields(item, usage):
    """Publish observation dates and verbatim label text, never inferred effective dates."""
    require_source_role("mfds", "revision", "permit-detail")
    require_source_role("mfds", "usage", "permit-detail")

    def observations(records, field):
        observed = []
        for record in records:
            if record.get(field) and record.get("first_observed_at"):
                stamp = datetime.fromisoformat(record["first_observed_at"].replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    raise ValueError("허가사항 관측 시각에 시간대가 없습니다.")
                observed.append([stamp.astimezone(timezone(timedelta(hours=9))).isoformat(), record[field]])
        return sorted(observed, reverse=True)

    return {"item_seq": item["item_seq"], "name": item["item_name"], "status": item.get("status", ""),
            "efficacy": observations(item.get("revisions", ()), "ee_text"),
            "usage": observations(usage, "text")}


def card_links(routes):
    links = {key: {**{k: v for k, v in route.items() if k in ("label", "target", "successors")},
                   **({} if route.get("digest") else {"unlinked": True})}
             for key, route in routes.items()}
    return encoded(links)
