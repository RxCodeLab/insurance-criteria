"""The criterion fields that phrase search reads, in the browser's order."""
from drug_criteria.contracts.site_series import notice_heading


def date_label(effective_date: str) -> str:
    return f"{effective_date[:4]}-{effective_date[4:6]}-{effective_date[6:8]}" if effective_date else ""


def class_display(record: dict) -> str:
    display = record.get("classDisplay")
    return display if isinstance(display, str) else ""


def phrase_fields(record: dict) -> tuple[str, ...]:
    baseline_date = record.get("baseline_date") or ""
    return (
        record["title"], record["body"], record.get("class_header") or "", date_label(record["effective_date"]),
        record["effective_date"], notice_heading(record), record.get("aliases") or "", record.get("series_label") or "",
        baseline_date, date_label(baseline_date), class_display(record),
    )
