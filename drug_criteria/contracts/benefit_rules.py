"""Ministry notices that print their whole rule at every amendment: which annexes hold criteria, and how each divides."""
import re

HOME_CARE, DEVICES, TRANSPLANT, HEART = "37221", "28462", "28453", "65226"

# rule: the name of the notice, the path a criterion of it stands under, and for each annex that holds criteria
# (words of its title, how it divides).
#   rows      one criterion for each row of the table, named in the first column
#   groups    one criterion for each group of rows that share the first column
#   headings  one criterion for each numbered heading
#   whole     the annex is one criterion
BENEFIT_RULES = {
    HOME_CARE: ("요양비의 보험급여 기준 및 방법", ("요양비",), (
        (r"요양비 지급 대상자", "rows"),
        (r"요양비 지급기준", "whole"),
        (r"요양비의 적용기준 및 방법에 관한 세부사항", "whole"),
        (r"자가도뇨 소모성 재료 요양비 지급대상 상병", "whole"),
        (r"인공호흡기 요양비 지급대상 상병", "whole"),
    )),
    DEVICES: ("장애인보조기기 보험급여 기준 등 세부사항", ("장애인보조기기",), (
        (r"보험급여 지급 대상자 기준", "headings"),
        (r"내구연한 및 기준액", "groups"),
        (r"급여 대상 보장구 및 보험급여의 세부기준", "whole"),
        (r"처방.{0,2}검수확인 전문의의 전문과목", "whole"),
        (r"보청기 적합관리 급여", "whole"),
    )),
    TRANSPLANT: ("조혈모세포이식의 요양급여에 관한 기준", ("행위", "조혈모세포이식"), (
        (r"요양급여 대상자 일반기준", "whole"),
        (r"요양급여의 대상자 기준|요양급여 대상자 질병별 기준", "whole"),
        (r"선별급여대상자 요양급여비용 산정방법", "whole"),
    )),
    HEART: ("심실 보조장치 치료술의 요양급여에 관한 기준", ("행위", "심실 보조장치 치료술"), (
        (r"심실 보조장치 치료술 요양급여 기준", "whole"),
        (r"치료술용 치료재료 요양급여 기준", "whole"),
    )),
}
# The amendment that dropped an annex with criteria: (rule, its place above) -> notice. Any other annex that goes missing
# stops the collection.
ENDED_ANNEXES = {(HOME_CARE, 2): "2015-193", (DEVICES, 2): "2011-127"}
# Annexes whose text on the law centre's page is not the one in the official file (rule, notice, annex). The page kept the
# text of an earlier edition; each file continues the ones before and after it. Any other difference stops the collection.
REVIEWED_DIFFERENCES = {
    *((HOME_CARE, notice, annex) for notice in ("2016-258", "2018-90", "2018-138", "2018-149", "2018-316", "2020-274", "2021-2")
      for annex in ("5", "6")),
    (DEVICES, "2018-137", "2"),
}
# The law centre prints no addendum for this notice. Any other notice without one stops the collection.
UNPRINTED_ADDENDA = {"2010-14"}
RULE_DOMAINS = {"요양비": "요양비", "장애인보조기기": "보조기기", "행위": "행위"}


def annex_division(rule, title):
    """The number of the annex among those that hold criteria, and how it divides."""
    title = " ".join(title.split())
    return next(((index, how) for index, (pattern, how) in enumerate(BENEFIT_RULES[rule][2])
                 if re.search(pattern, title)), None)
