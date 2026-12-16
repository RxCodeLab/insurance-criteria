REVIEWED_CELLS = {
    "f9f0963e3b28811d": ("2026-144", 1, "ac6f5c26de0f39b60a482036c90caa3a83ec74827efdec0b337bb75f82cd3371", 4, 4),
    "bfdc1ac50b785697": ("2025-23", 3, "63174ad682caa2a64ef57672c9ca6ff567f29da3efe2355a3ce4395f4810935b", 6, 6),
    "9b092549b9c0a395": ("2022-204", 1, "9c7493a2e1afa8cfe3dec5f0893ee45bff81a83088087a88de21ad13e2d8ad1d", 10, 15),
    "8732d8065f91e8cb": ("2022-248", 1, "4bee906aa2e89193082c61bd3e8f5b3a9d2bbcfdb98bfbfeab3d823d0374e953", 2, 4),
}
TAVI_NEW = "f9f0963e3b28811d"
TAVI_OLD = "bfdc1ac50b785697"
SEEG_OLD = "9b092549b9c0a395"
SEEG_NEW = "8732d8065f91e8cb"


def verified_cell(member, identifier):
    notice, ordinal, checksum, table, row = REVIEWED_CELLS[identifier]
    if member["revision_id"] != identifier or member.get("notice_number") != notice:
        return None
    for proof in member["proof"]:
        locator = proof.get("locator", {}).get("new", {})
        if (proof.get("attachment_ordinal") == ordinal and proof.get("attachment_sha256") == checksum
                and locator.get("table") == table and locator.get("rows") == [row, row]):
            return [notice, ordinal, checksum, table, row, member["official_url"]]
    return None


def reviewed_claims(coverage):
    cells = {member["revision_id"]: cell for member in coverage["benefit_members"]
             if member["revision_id"] in REVIEWED_CELLS
             and (cell := verified_cell(member, member["revision_id"])) is not None}
    result = {}

    def claim(identifier, kind, value, unit, scope, label, source=None):
        result.setdefault(identifier, []).append({"kind": kind, "value": value, "unit": unit, "scope": scope,
                                                  "label": label, "source": cells[source or identifier]})

    if TAVI_NEW in cells and TAVI_OLD in cells:
        claim(TAVI_NEW, "copay", 80, "%", "child_service", "주1 행위 본인부담률 80%")
        claim(TAVI_NEW, "age_minimum", 80, "세", "age_branch", "80세 이상")
        claim(TAVI_NEW, "sts_above", 8, "%", "sts_branch", "STS 점수 8% 초과")
        claim(TAVI_NEW, "team_reference", None, None, "team_branch_excluding_ma5", "전원 동의 분기 · 참조 조항 확인 불가 · 마.5 제외")
        claim(TAVI_NEW, "frequency", 1, "회", "first_procedure", "최초 시술 1회", TAVI_OLD)
        claim(TAVI_NEW, "quantity", 1, "개", "protection_device", "방어기구 1개 별도 산정", TAVI_OLD)
        claim(TAVI_NEW, "quantity", 1, "개", "guide_wire", "가이드 와이어 1개 별도 산정", TAVI_OLD)
    for identifier in (SEEG_OLD, SEEG_NEW):
        if identifier not in cells:
            continue
        claim(identifier, "price_divisor", 4, None, "cable_actual_acquisition", "Cable · 실구입가를 4로 나누어 산정")
        claim(identifier, "excluded_combination", ["Cortical Electrode", "Foramen ovale Electrode", "Depth Electrode"],
              None, "seeg", "Cortical Electrode, Foramen ovale Electrode, Depth Electrode 병용 불가")
        if identifier == SEEG_NEW:
            claim(identifier, "frequency", 1, "회", "guiding_stylet_per_surgery", "Guiding Stylet · 수술당 1회 인정")
    return result


ALIAS_ITEMS = {
    "티눈제거술": "mohw_benefit:ff0a7fc98e0d73713add247a",
    "SEEG": "mohw_benefit:86a46d2b60af8092bfc736dd",
    "SEEG 전극": "mohw_benefit:86a46d2b60af8092bfc736dd",
}
SEEG_ITEM = ALIAS_ITEMS["SEEG"]
WART_ITEM = "mohw_benefit:c67d0fc73193b8ccc0294fdf"
TAVI_ITEMS = frozenset({"mohw_benefit:8af4d66ebb22ad3522d1c136", "mohw_benefit:0ebc4b61a2ae0aae6b158ebc"})
