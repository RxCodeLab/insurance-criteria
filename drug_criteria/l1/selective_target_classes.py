from collections import defaultdict

from drug_criteria.l1.selective_benefit import CODE_LEVEL_FROM, STATED_FIELDS, code_events, unstated_interval


def without_stayed_rates(spans, stay):
    """While a court stays a rate change, the rate before it applies."""
    changed = [span for span in spans if span[3]["copay_rate"][1][0] == stay["notice_no"]]
    before = [span for span in spans if changed and span[2] == changed[0][1]]
    if len(before) != 1 or str(before[0][3]["copay_rate"][0]).removesuffix("%") != stay["rate"]:
        raise ValueError(f"집행정지된 본인부담률의 변경 전 값을 확인할 수 없습니다 ({stay['code']})")
    result = []
    for scope, start, end, fields in spans:
        first, last = max(start, stay["from"]), min(end, stay["until"] or end)
        if fields["copay_rate"][1][0] != stay["notice_no"] or first >= last:
            result.append([scope, start, end, fields])
            continue
        applied = {**fields, "copay_rate": before[0][3]["copay_rate"]}
        result += [[scope, *days, values] for *days, values in ((start, first, fields), (first, last, applied), (last, end, fields))
                   if days[0] < days[1]]
    return result


def selective_target_classes(ledger, stays=()):
    first = max(ledger.covered_from, CODE_LEVEL_FROM["material_class"])
    boundaries = {first, ledger.covered_until}
    for edition in ledger.editions:
        for event in edition.events:
            if event.key.level != "material_class":
                continue
            boundaries.add(event.effective_date or edition.effective_date)
            boundaries.update(field.value for field in event.patch if field.name in STATED_FIELDS and field.value)
    days = sorted(day for day in boundaries if first <= day <= ledger.covered_until)
    editions = {edition.id: edition for edition in ledger.editions}
    keys = {event.key.value for edition in ledger.editions for event in edition.events
            if event.key.level == "material_class"}
    histories = {code: code_events(ledger, "material_class", code) for code in keys}
    result = defaultdict(list)
    for start, end in zip(days, days[1:]):
        for segment in ledger.replay(start):
            key = segment.key.identity
            if key.level != "material_class" or unstated_interval(histories[key.value], start):
                continue
            fields = {}
            for field in segment.assignments:
                if field.name not in {"copay_rate", "code_name", "printed_code", "list_group"} or field.uncertainty:
                    continue
                locator = field.evidence
                edition = editions[locator.edition_id]
                fields[field.name] = [field.value, [edition.notice, locator.attachment, locator.sha256,
                                                     locator.table, locator.row, locator.column, edition.url]]
            if "copay_rate" not in fields or "printed_code" not in fields:
                continue
            spans = result[key.value]
            scope = key.scope
            match = next((span for span in reversed(spans) if span[0] == scope), None)
            if match and match[2] == start and match[3] == fields:
                match[2] = end
            else:
                spans.append([scope, start, end, fields])
    for stay in stays:
        result[stay["code"]] = without_stayed_rates(result[stay["code"]], stay)
    return dict(result)
