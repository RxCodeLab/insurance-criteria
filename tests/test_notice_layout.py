"""The search results lay out criterion text exactly as the criterion pages do."""
import json
import re
import subprocess
from html import unescape
from pathlib import Path

from drug_criteria.site.presentation.body import body_lines, contents_items, contents_label, lines_html

HELPERS = Path(__file__).with_name("search-ui-helpers.js")
NODE = """
const {page}=require(process.argv[1]);
const input=JSON.parse(require('node:fs').readFileSync(0));
const {run}=page();
console.log(run(`JSON.stringify(${JSON.stringify(input)}.map(parts=>{
  const lines=bodyLines(parts),contents=contentsItems(lines).map(([line,depth])=>[contentsLabel(line),depth]);
  const text=parts.map((_,part)=>linesNode(lines.filter(line=>line.part===part)).textContent);
  return {text,contents,lines:lines.map(line=>[line.kind,line.indent,line.rank,line.marker?.[2]??null,Boolean(line.heading)])};
}))`));
"""


def browser_layout(bodies):
    result = subprocess.run(["node", "-e", NODE, str(HELPERS)], input=json.dumps(bodies), capture_output=True,
                            text=True, check=True)
    return json.loads(result.stdout)


def page_layout(parts):
    lines = body_lines(*parts)
    text = [unescape(re.sub(r"<[^>]+>", "", lines_html([line for line in lines if line["part"] == part])))
            for part in range(len(parts))]
    assert text == list(parts)
    return {"text": text, "contents": [[contents_label(line), depth] for line, depth in contents_items(lines)],
            "lines": [[line["kind"], line["indent"], line["rank"], line["marker"][2] if line["marker"] else None, bool(line.get("heading"))]
                      for line in lines]}


BODIES = [
    ["1. 아래와 같은 기준으로 인정함.\n- 아   래 -\n 가. 건선\n  1) 투여대상\n     가)와 나)를 모두 충족하는 경우\n ※ 각주\n\n"
     " 나. 관절염\n  1) 투여대상\n     3개월 이상\n 다. 신속한 변경이 필요한 경우에는 각 단계에서 명시한 기간에 해당하지 않더라도 투여소견을 첨부하여 인정함.\n",
     "  2) 평가방법\n   가) 12주 후 평가함.\r\n   나) 다음 중 하나 이상\r"],
    ["\u3000가)\u00a0첫째 항목임.\n나)\u3000둘째 항목임.\n주) 비고\n* 각주"],
    ["가.\ufeff투여대상\r\n  1) 대상"], ["가.\u0085투여대상\n  1) 대상"],
    ["1. 기준\n 가. 건선\n  1) 대상\n     성인\n 나. 관절염\n  1) 대상\n     성인\n 다. 척추염\n  1) 대상\n     성인\n2. 금기환자\n 가. 결핵\n 나. 심부전\n"],
    ["1. 기준 ~ 가\u2028나\n 가. 하위"], ["모두 만족" + "\U0001f600" * 11 + "하지 않음"],
    ["번호가 없는 짧은 기준"], ["", "표 다음 문장임."], [""],
]


def test_search_results_and_criterion_pages_share_one_text_layout():
    assert browser_layout(BODIES) == [page_layout(parts) for parts in BODIES]


def test_lines_sit_where_the_notice_puts_them():
    """Vutrisiran: both conditions apply to stages 1 and 2, though they are set deeper than "2)". Bimekizumab: "나)" follows
    "가)" after a "1)" to "4)" list. Neither is settled by numbering, so only the source's indent places a line."""
    text = ("가. 투여대상\n  1) 1단계 환자\n  2) 2단계 환자\n- 다 음 -\n    1) 조직검사 확인\n    2) 유전자검사 확인\n"
            "나. 평가\n 가) 투여대상\n  1) 건선\n 나) 평가방법\n\u3000 가) 12주 후\n")
    lines = [line for line in body_lines(text) if line["kind"] == "item"]
    assert [line["indent"] for line in lines] == [0, 2, 2, 4, 4, 0, 1, 2, 1, 3]
    assert 'style="--in:4"' in lines_html(lines) and "data-level" not in lines_html(lines)


def test_contents_stay_away_when_numbering_restarts():
    assert contents_items(body_lines("가. 건선\n 1) 대상\n나. 관절염\n 1) 대상\n가. 척추염\n 1) 대상\n나. 장염\n 1) 대상\n")) == []


def test_emphasis_leaves_out_a_negated_condition():
    markup = lines_html(body_lines("두 조건을 모두 만족하지 못한 경우\n두 조건을 모두 만족하는 경우\n"))
    assert markup.count("notice-logic") == 1 and "모두 만족하지 못한" in markup



def test_a_requirement_is_no_heading_for_the_next_one():
    """Zolgensma: 1) to 3) are all required, though the notice sets 2) one space deeper."""
    lines = body_lines("다음을 모두 만족하는 경우\n 1) 유전자적 진단\n  2) SMA 1형 환자\n 3) 생후 12개월 미만\n")
    assert not any(line.get("heading") for line in lines)
