"""The search results lay out criterion text exactly as the criterion pages do."""
import json
import subprocess
from pathlib import Path

from drug_criteria.site.presentation.body import body_lines, contents_items, contents_label

HELPERS = Path(__file__).with_name("search-ui-helpers.js")
NODE = """
const {page}=require(process.argv[1]);
const input=JSON.parse(require('node:fs').readFileSync(0));
const {run}=page();
console.log(run(`JSON.stringify(${JSON.stringify(input)}.map(parts=>{
  const lines=bodyLines(parts),contents=contentsItems(lines).map(contentsLabel);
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
    return {"text": list(parts), "contents": [contents_label(line) for line in contents_items(lines)],
            "lines": [[line["kind"], line["level"], line["marker"][2] if line["marker"] else None, bool(line.get("heading"))]
                      for line in lines]}


BODIES = [
    ["1. 아래와 같은 기준으로 인정함.\n- 아   래 -\n 가. 건선\n  1) 투여대상\n     가)와 나)를 모두 충족하는 경우\n ※ 각주\n\n"
     " 나. 관절염\n  1) 투여대상\n     3개월 이상\n 다. 신속한 변경이 필요한 경우에는 각 단계에서 명시한 기간에 해당하지 않더라도 투여소견을 첨부하여 인정함.\n",
     "  2) 평가방법\n   가) 12주 후 평가함.\r\n   나) 다음 중 하나 이상\r"],
    ["\u3000가)\u00a0첫째 항목임.\n나)\u3000둘째 항목임.\n주) 비고\n* 각주"],
    ["번호가 없는 짧은 기준"], ["", "표 다음 문장임."], [""],
]


def test_search_results_and_criterion_pages_share_one_text_layout():
    assert browser_layout(BODIES) == [page_layout(parts) for parts in BODIES]
