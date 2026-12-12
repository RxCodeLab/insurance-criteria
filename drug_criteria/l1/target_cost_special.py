from drug_criteria.l1.copay_exception import LEVEL, UNVERIFIED_WINDOWS, exception_on


SPECIAL_FIELDS = ("copay_rate", "target", "registration_period", "listed_codes")


def special_target(ledger, code, windows=UNVERIFIED_WINDOWS):
    boundaries = {ledger.covered_from, ledger.covered_until}
    editions = {edition.id: edition for edition in ledger.editions}
    for edition in ledger.editions:
        boundaries.add(edition.effective_date)
        boundaries.update(event.effective_date for event in edition.events if event.effective_date)
    for (value, _), window in windows.items():
        if value == code:
            boundaries.update((window.start, window.end))
    days = sorted(day for day in boundaries if ledger.covered_from <= day <= ledger.covered_until)
    result = []

    def proof(locator):
        edition = editions[locator.edition_id]
        return [edition.notice, locator.attachment, locator.sha256, locator.table, locator.row, locator.column,
                edition.url]

    for start, end in zip(days, days[1:]):
        projected = exception_on(ledger, start, code=code, windows=windows)
        scopes = {row["scope"] for row in projected["rows"]}
        for segment in ledger.replay(start) if scopes else ():
            identity = segment.key.identity
            if identity.level != LEVEL or identity.value != code or identity.scope not in scopes:
                continue
            fields = {field.name: [field.value, proof(field.evidence)] for field in segment.assignments
                      if field.name in SPECIAL_FIELDS and not field.uncertainty}
            fields["code"] = [code, proof(segment.evidence)]
            last = next((entry for entry in reversed(result) if entry[0] == identity.scope), None)
            if last and last[2] == start and last[3] == fields:
                last[2] = end
            else:
                result.append([identity.scope, start, end, fields])
    return result
