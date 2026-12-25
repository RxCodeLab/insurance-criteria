"""Benefit notices the law centre does not list, found on the Ministry's own notice board."""
import re
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from drug_criteria.contracts.notice_links import board_post
from drug_criteria.infra.attachment_urls import validate_attachment_urls
from drug_criteria.infra.common import LAW_ATTACHMENT_FORMAT_RANK, attachment_role, http_get
from drug_criteria.parsing.benefit import effective_rules
from drug_criteria.parsing.documents import ExtractionError, RhwpVersionError, extract_document
from drug_criteria.parsing.hira_dates import notice_no
from drug_criteria.sources.law.drug import format_for_name, validate_payload
from drug_criteria.sources.law.mohw import board_files, board_url, detail_dates, effective_dates, plain


STEM = "요양급여의 적용기준 및 방법에 관한 세부사항"
RULE_NAME = STEM + "(보험급여)"
EXTRA_FORMATS = frozenset({"xlsx"})
# The day after the notice of the first whole rule (2017-173) was issued.
FIRST_DAY = "20170927"
DRUG_DEPARTMENT = "보험약제과"
NOTICE_NUMBER = r"제?\s*20\d{2}\s*[-–]\s*\d+\s*호"
SHOWN_PAGE = re.compile(r'class="current">\s*페이지\s*<strong>(\d+)</strong>\s*/\s*<b>(\d+)</b>')


def letters(text):
    """Korean letters alone, without 의: file names print 요양급여 적용기준 for 요양급여의 적용기준."""
    return re.sub(r"[^가-힣]|의", "", text)


RULE_LETTERS = letters(STEM)


def listed_rows(html):
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.S):
        post = re.search(r"[?;&]list_no=(\d+)", row)
        if post:
            fields = {label: plain(value) for label, value in
                      re.findall(r'data-label="([^"]+)"[^>]*>(.*?)</td>', row, re.S)}
            yield {"post": post[1], "number": fields["발령번호"], "registered": fields["등록일"].replace("-", ""),
                   "title": re.sub(r"^(?:새글\s*)?\[고시]\s*", "", fields["제목"])}


def rule_posts(get=http_get):
    """Every post since FIRST_DAY whose title names this rule, as the board lists them."""
    posts, page, last = {}, 1, 1
    while page <= last:
        html = get(board_url(act="list", keyField="TITLE", keyWord="세부사항", nPage=page)).decode("utf-8")
        shown, rows = SHOWN_PAGE.search(html), list(listed_rows(html))
        if not shown or int(shown[1]) != page or not rows:
            raise ValueError("복지부 고시 목록을 확인할 수 없습니다")
        last = int(shown[2])
        posts.update({row["post"]: row for row in rows})
        if all(row["registered"] < FIRST_DAY for row in rows):
            break
        page += 1
    return sorted((row for row in posts.values() if row["registered"] >= FIRST_DAY and RULE_LETTERS in letters(row["title"])),
                  key=lambda row: (row["registered"], int(row["post"])))


def unreviewed_stays(stays, get=http_get):
    """Posts on a court stay, or its end, since the day of the last review, with the notices each one names.
    Those on the drug price list stay out."""
    reviewed = max((stay["reviewed_on"] for stay in stays), default=FIRST_DAY)
    read = {stay.get(name) for stay in stays for name in ("post", "lift_post")}
    html = get(board_url(act="list", keyField="TITLE", keyWord="집행정지", nPage=1)).decode("utf-8")
    waiting = [row for row in listed_rows(html) if row["registered"] >= reviewed and row["post"] not in read
               and not re.search(r"약제\s*급여\s*목록", row["title"])]
    return [dict(row, stay_of=sorted(set(map(notice_no, re.findall(NOTICE_NUMBER, article(post_page(row["post"], get)))))))
            for row in waiting]


def article(html):
    """A post without the menus and the neighbouring posts around it."""
    body = re.search(r'<article class="board_view">(.*?)</article>', html, re.S)
    if not body:
        raise ValueError("복지부 고시 게시글의 본문을 확인할 수 없습니다")
    return plain(body[1])


def rule_files(html, post):
    """The post's copies of the notice itself; question sheets, forms and guides stay out."""
    return [(ordinal, url, name) for ordinal, (url, name) in sorted(board_files(html, post).items())
            if (fmt := format_for_name(name)) in LAW_ATTACHMENT_FORMAT_RANK or fmt in EXTRA_FORMATS
            if RULE_LETTERS in letters(name) and attachment_role(name) not in {"qa", "transition", "reason"}]


def post_page(post, get=http_get):
    return get(board_url(act="view", list_no=post)).decode("utf-8")


def board_attachments(item, get=http_get):
    post = board_post(item["행정규칙일련번호"])
    return rule_files(post_page(post, get), post)


def post_number(row, html):
    """The number printed in the list, or in a file name when the list says something else."""
    if number := notice_no(row["number"]):
        return number
    named = {number for _, _, name in rule_files(html, row["post"]) if (number := notice_no(name))}
    return named.pop() if len(named) == 1 else None


def effective_day(html, post, get=http_get):
    """First day in force. The post often leaves it out, so the notice text decides."""
    issued, effective = detail_dates(html)
    files = sorted((LAW_ATTACHMENT_FORMAT_RANK[fmt], ordinal, url, fmt) for ordinal, url, name in rule_files(html, post)
                   if (fmt := format_for_name(name)) in LAW_ATTACHMENT_FORMAT_RANK)
    with TemporaryDirectory() as staged:
        for _, _, url, fmt in files:
            path = Path(staged) / f"notice.{fmt}"
            payload = get(url)
            validate_attachment_urls(payload)
            path.write_bytes(payload)
            validate_payload(path, fmt)
            try:
                text = extract_document(path, fmt, annex=False)
            except RhwpVersionError:
                raise
            except ExtractionError:
                continue
            printed = [rule["effective"] for rule in effective_rules(text) if rule["default"]]
            if days := printed or sorted(effective_dates(" ".join(text.split()), issued) or effective):
                return days[0]
    raise ValueError(f"복지부 고시의 시행일을 확인할 수 없습니다 ({post})")


def same_notice(item, versions):
    """The law centre has listed a notice of 30 December under the next year's number, and the board has printed the
    number of an earlier year. So the day has to agree too: the two print it up to a month apart."""
    def days_apart(version):
        return abs((parse_day(version["발령일자"]) - parse_day(item["발령일자"])).days)

    return any(version["발령번호"] == item["발령번호"] and days_apart(version) <= 45 or version["발령일자"] == item["발령일자"]
               and version["발령번호"].split("-")[-1] == item["발령번호"].split("-")[-1] for version in versions)


def parse_day(text):
    return datetime.strptime(text, "%Y%m%d")


def read_post(row, html):
    department = re.search(r"<strong>담당부서</strong>\s*<span>([^<]+)", html)
    if not department:
        raise ValueError(f"복지부 고시의 담당부서를 확인할 수 없습니다 ({row['post']})")
    record = {**row, "department": plain(department[1])}
    if re.search(r"고시\s*아님", row["number"]) or re.search(r"집행\s*정지", row["title"]):
        return record
    if not (number := post_number(row, html)):
        raise ValueError(f"복지부 고시의 발령번호를 확인할 수 없습니다 ({row['post']})")
    issued = set(detail_dates(html)[0])
    if len(issued) != 1:
        raise ValueError(f"복지부 고시의 발령일을 확인할 수 없습니다 ({row['post']})")
    return {**record, "발령번호": number, "발령일자": issued.pop()}


def board_versions(versions, known, get=http_get):
    """Version records for the benefit notices the law centre leaves out, and what each post turned out to be.

    `known` holds the posts read on earlier runs, so a night reads only the new ones."""
    known = {row["post"]: {field: value for field, value in row.items() if field != "stay_of"} for row in known}
    posts, missing = [], []
    for row in rule_posts(get):
        record = known.get(row["post"])
        if not record or any(record[field] != row[field] for field in row):
            record = read_post(row, post_page(row["post"], get))
        if "발령번호" in record and record["department"] != DRUG_DEPARTMENT and not same_notice(record, versions):
            if "시행일자" not in record:
                record = {**record, "시행일자": effective_day(post_page(row["post"], get), row["post"], get)}
            missing.append({"행정규칙일련번호": f"mohw-{row['post']}", "행정규칙명": RULE_NAME,
                            **{field: record[field] for field in ("시행일자", "발령일자", "발령번호")}})
        posts.append(record)
    return missing, posts
