from collections import defaultdict

from drug_criteria.l1.selective_benefit import CODE_LEVEL_FROM, STATED_FIELDS, code_events, unstated_interval


def selective_target_classes(ledger):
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
    return dict(result)
