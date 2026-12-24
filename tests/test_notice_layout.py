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
  return {text,contents,lines:lines.map(line=>[line.kind,line.level,line.marker?.[2]??null,Boolean(line.heading)])};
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
            "lines": [[line["kind"], line["level"], line["marker"][2] if line["marker"] else None, bool(line.get("heading"))]
                      for line in lines]}


BODIES = [
    ["1. 아래와 같은 기준으로 인정함.\n- 아   래 -\n 가. 건선\n  1) 투여대상\n     가)와 나)를 모두 충족하는 경우\n ※ 각주\n\n"
     " 나. 관절염\n  1) 투여대상\n     3개월 이상\n 다. 신속한 변경이 필요한 경우에는 각 단계에서 명시한 기간에 해당하지 않더라도 투여소견을 첨부하여 인정함.\n",
     "  2) 평가방법\n   가) 12주 후 평가함.\r\n   나) 다음 중 하나 이상\r"],
    ["\u3000가)\u00a0첫째 항목임.\n나)\u3000둘째 항목임.\n주) 비고\n* 각주"],
    ["가.\ufeff투여대상\r\n  1) 대상"], ["가.\u0085투여대상\n  1) 대상"],
    ["1. 기준\n 가. 건선\n  1) 대상\n     성인\n 나. 관절염\n  1) 대상\n     성인\n 다. 척추염\n  1) 대상\n     성인\n2. 금기환자\n 가. 결핵\n 나. 심부전\n"],
    ["번호가 없는 짧은 기준"], ["", "표 다음 문장임."], [""],
]


def test_search_results_and_criterion_pages_share_one_text_layout():
    assert browser_layout(BODIES) == [page_layout(parts) for parts in BODIES]


NESTED = ("  나) 투여 유지\n  다) 투여 유지 기준\n     (가) 다음의 경우 2년간 지속 투여를 인정하며 이후 재평가함\n"
          "         1) 유전자 변이가 확인된 경우\n         2) 재발할 가능성이 높은 경우\n     (나) 그 외의 경우\n  라) 투여 중단\n")


def test_a_list_that_starts_over_under_an_item_stays_under_it():
    lines = body_lines(NESTED)
    assert [line["level"] for line in lines] == [0, 0, 1, 2, 2, 1, 0]
    assert [lines[number]["parent"] for number in (3, 4)] == [2, 2]


def test_emphasis_leaves_out_a_negated_condition():
    markup = lines_html(body_lines("두 조건을 모두 만족하지 못한 경우\n두 조건을 모두 만족하는 경우\n"))
    assert markup.count("notice-logic") == 1 and "모두 만족하지 못한" in markup


def test_a_list_that_starts_over_without_evidence_is_not_put_under_the_previous_item():
    """MERS criterion: the second drug's "1) 대상 환자" is one space further in than "3) 투여기간" but is not part of it."""
    lines = body_lines("  1) 투여대상\n  3) 투여기간: 7∼14일\n ․baricitinib 제제를 투여 시 인정함\n   1) 대상 환자\n     가) 중환자실\n   2) 용법\n")
    assert [line["level"] for line in lines if line["kind"] == "item"] == [0, 0, 0, 1, 0]
