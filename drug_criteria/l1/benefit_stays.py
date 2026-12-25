"""A court or the appeals commission stayed an amendment. For those days the wording before it applies, or none does."""
import re

from drug_criteria.contracts.notice_links import notice_sequence, notice_url
from drug_criteria.l1.benefit_records import SERIES, flag_uncertainty, make_revision

FIELDS = {"notice_no", "items", "from", "until", "prior_applies", "post", "finding", "reviewed_on"}


def checked_stays(claims):
    for claim in claims:
        days = [claim["from"], *([claim["until"]] if claim["until"] else []), claim["reviewed_on"]]
        if (not FIELDS <= claim.keys() <= FIELDS | {"effect", "lift_post"} or not claim["items"]
                or bool(claim["until"]) != bool(claim.get("lift_post"))
                or any(not re.fullmatch(r"[0-9]{8}", day) for day in days) or days != sorted(days)
                or any(not re.fullmatch(rf"{SERIES}:[0-9a-f]{{24}}", item) for item in claim["items"])
                or any(not notice_sequence(f"mohw-{claim[post]}") for post in ("post", "lift_post") if claim.get(post))):
            raise ValueError("집행정지 검토 목록의 형식을 확인할 수 없습니다")
    return claims


def part(edition, start, end, **stay):
    source = dict(edition["source"], **({"stay": stay} if stay else {}))
    identity = {"제목": edition["title"], "path": edition["path"]}
    return dict(make_revision(edition["item_id"], identity, start, edition["text"], edition["action"], source), valid_to=end)


def without_doubt(edition):
    return dict(edition, source={key: value for key, value in edition["source"].items()
                                 if key not in {"end_unknown", "unverified_from"}})


def stay_edition(history, at, claim):
    """The history with the stayed edition cut to the days it applied.

    A later amendment is read against the edition before it. When that edition was stayed, a doubt about its end
    belongs to the wording that applied instead, and clauses taken from it are not certain."""
    edition, prior = without_doubt(history[at]), history[at - 1] if at else None
    doubt = history[at]["source"].get("unverified_from")
    begins, ends = edition["valid_from"], edition["valid_to"]
    stops = max(begins, claim["from"])
    lifted = claim["until"] if claim["until"] and (not ends or claim["until"] < ends) else None
    resumes = lifted or ends
    record = {"notice_no": claim["notice_no"], "from": claim["from"], "until": claim["until"],
              "url": notice_url(f"mohw-{claim['post']}"), **({"effect": claim["effect"]} if claim.get("effect") else {}),
              **({} if claim["until"] else {"checked": claim["reviewed_on"]})}
    before, pieces = history[:at], []
    if begins < stops:
        pieces.append(part(edition, begins, stops))
    if not claim["prior_applies"]:
        gap = part(dict(edition, text="", action="삭제"), stops, resumes, state="stayed", **record)
        pieces.append(gap)
    elif prior and begins == stops:
        before[-1] = dict(prior, valid_to=resumes, source=dict(prior["source"], stay=dict(record, state="prior")))
    elif prior:
        pieces.append(part(prior, stops, resumes, state="resumed", **record))
    if lifted:
        pieces.append(part(edition, lifted, ends, state="lifted", **dict(record, url=notice_url(f"mohw-{claim['lift_post']}"))))
    rows = before + pieces
    if doubt and rows:
        flag_uncertainty(rows[-1], max(doubt, rows[-1]["valid_from"] or doubt))
    following = history[at + 1:]
    if (following and following[0]["valid_from"] >= stops and not lifted
            and following[0]["source"].get("clause_evidence", {}).get("notice_no") == claim["notice_no"]):
        flag_uncertainty(following[0], following[0]["valid_from"])
    rows += following
    for index, row in enumerate(rows):
        row["supersedes"] = rows[index - 1]["revision_id"] if index else None
    return rows


def flag_waiting(histories, posts):
    """A stay, or its end, that nobody has read yet: from that day the criteria of the notices it names are not certain."""
    for post in posts:
        for history in histories.values():
            for row in history:
                notices = {row["source"].get("notice_no"), row["source"].get("stay", {}).get("notice_no")}
                if notices & set(post["stay_of"]) and row["valid_from"] and (not row["valid_to"] or row["valid_to"] > post["registered"]):
                    flag_uncertainty(row, max(post["registered"], row["valid_from"]))


def apply_stays(histories, claims, outcomes, observations):
    for claim in checked_stays(claims):
        for identifier in claim["items"]:
            history = histories.get(identifier) or []
            at = next((index for index, row in enumerate(history) if row["source"]["notice_no"] == claim["notice_no"]
                       and row["valid_from"] and row["action"] != "baseline"), None)
            if at is None or history[at]["valid_to"] and history[at]["valid_to"] <= claim["from"]:
                raise ValueError(f"집행정지된 개정을 이력에서 찾을 수 없습니다 (제{claim['notice_no']}호, {identifier})")
            stayed = history[at]
            rows = stay_edition(history, at, claim)
            if rows:
                histories[identifier] = rows
            else:
                del histories[identifier]
            kept = {row["revision_id"] for row in rows}
            if stayed["revision_id"] in kept:
                continue
            observations.append(dict(stayed, supersedes=None, source=dict(
                stayed["source"], partial=True, unresolved=["집행정지로 적용되지 않은 개정"], observation_kind="stayed_amendment")))
            for outcome in outcomes.values():
                if outcome.get("revision_id") == stayed["revision_id"]:
                    outcome.update(outcome="unresolved", reason="집행정지로 적용되지 않음")
                    outcome.pop("revision_id")
