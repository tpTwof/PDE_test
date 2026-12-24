import re

EMPTY = "在你可访问的资料中未找到依据"
STAGES = "申请|受理|审核|执行|验证|归档"
TYPES = "手册|台账|指引|操作流程|实施方案"
NUMBER = r"(?:RLZY|CWB)-\d+-\d+"
TOPICS = {
    "考勤": r"考勤|打卡|出勤|签到|漏卡|补卡",
    "报销": r"报销|垫|报账|发票|报帐|差旅费|报费用",
}
ALIASES = {
    "申请": "第一步|首步|开头|提交|发起|起步|最先|一开始|递交|交给谁",
    "受理": "第二步|接件",
    "审核": "第三步|审查",
    "执行": "第四步",
    "验证": "第五步",
    "归档": "第六步|最后一步|存档",
}


def match(pattern, text, default=""):
    m = re.search(pattern, text)
    return m[0] if m else default


def split(q, prev):
    q = q.upper()
    topics = [(m.start(), t) for t, p in TOPICS.items() if (m := re.search(p, q))]
    if len(topics) > 1:
        (_, a), (pos, b) = sorted(topics)
        left, right = q[:pos], q[pos:]
        cut = max([left.rfind(x) for x in "和与及、，？"])
        if cut >= 0:
            left, right = left[:cut], q[cut + 1 :]
        phase = match(STAGES, q)
        return [
            (s if match(STAGES, s) else s + phase, t)
            for s, t in [(left, a), (right, b)]
        ]
    if topics:
        return [(q, topics[0][1])]
    if (
        prev
        and not match(NUMBER, q)
        and match("工厂|两江|那份|版本|未标|换成|" + STAGES, q)
    ):
        old, topic = prev
        if match("工厂|两江|版本|那份|未标", q):
            old = re.sub(NUMBER + "|两江|未标|未注明|无工厂|普通版|不带|没标", "", old)
        if match(STAGES, q):
            old = re.sub(STAGES, "", old)
        return [(q + " " + old, topic)]
    return [(q, "")]
