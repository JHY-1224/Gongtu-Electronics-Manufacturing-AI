"""Closed-form answers for explicit, single-population questions in PCBA chat."""

from decimal import Decimal, ROUND_HALF_UP
import re
import unicodedata

from .enterprise.decision_math import rate


def _count(label, unit):
    # Support both "通过 20 块" and "20 块通过". Delimiters keep categories apart.
    return rf"(?:(?:{label})[为有]?([0-9]{{1,8}}){unit}?|([0-9]{{1,8}}){unit}(?:{label}))"


_AOI = (
    ("total", _count("机器报警|报警|总报警", "条")),
    ("reviewed", _count("(?:已|已经)?(?:人工)?复判", "条")),
    ("positive", _count("(?:人工)?(?:确认为?|判为)?(?:真缺陷|缺陷|不良)", "条")),
    ("negative", _count("(?:人工)?(?:被|已)?排除|误报", "条")),
    ("pending", _count("待判|未复判|待复判", "条")),
)
_FIRST = (
    ("total", _count("首检|共|总计", "块")),
    ("positive", _count("(?:首检)?通过|合格", "块")),
    ("negative", _count("未通过|不合格|失败|未过", "块")),
    ("pending", _count("待判|未知|未判", "块")),
)


def _format(counts, alarm):
    title = "报警排除率" if alarm else "首检通过率"
    missing = "缺少明确的已判数量或分类计数，暂不能计算" + title + "。"
    conflict = "计数不一致，请核对总数、已判分类和待判数量后再计算。"
    pos, neg = counts.get("positive"), counts.get("negative")
    known = counts.get("reviewed")
    if known is not None and any(x is not None and x > known for x in (pos, neg)):
        return conflict
    if pos is not None and neg is not None:
        if known is not None and pos + neg != known:
            return conflict
        known = pos + neg
    total, pending = counts.get("total"), counts.get("pending")
    if total is not None and (pos or 0) + (neg or 0) + (pending or 0) > total:
        return conflict
    if known is None and total is not None and pending is not None:
        known = total - pending
    if known is not None and pos is not None and neg is None:
        neg = known - pos
    if known is not None and neg is not None and pos is None:
        pos = known - neg
    if known is not None and total is not None:
        if total < known or (pending is not None and pending + known != total):
            return conflict
        pending = total - known
    if known == 0:
        if pos or neg:
            return conflict
        return f"已判分母为 0，{title}未定义。" + (f"待判 {pending}。" if pending is not None else "")
    num = neg if alarm else pos
    if known is None or num is None:
        return missing
    if not 0 <= num <= known:
        return conflict
    result = rate(Decimal(num), Decimal(known), pending)
    percent = (result["ratio"] * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    label = format(percent, "f").rstrip("0").rstrip(".")
    unit = "条" if alarm else "块"
    suffix = f"待判 {pending} {unit}。" if pending is not None else "待判数量未提供。"
    return f"{title}为 {num} ÷ {known} = {label}%，分母为已判的 {known} {unit}。{suffix}"


def metric_answer(question: str) -> str | None:
    """Decline mixed questions, approximate counts, instructions and free-form math."""
    if not question or len(question) > 200 or re.search(r"\d\s+\d", question):
        return None
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", question)).upper()
    alarm = "排除率" in text or "排除比例" in text
    first = bool(re.search("首检通过率|首次通过率|首过率", text))
    if alarm == first or not re.search("[0-9]", text):
        return None
    if alarm and "报警" not in text and "AOI" not in text:
        return None
    labels = _AOI if alarm else _FIRST
    counts = {}
    asked = False
    for part in filter(None, re.split(r"[,。;、?!]", text)):
        if re.fullmatch(r"请?(?:求|给出|计算|算一下|帮我算|怎样报告)?(?:AOI)?(?:设备|机器)?(?:报警|已复判报警的)?"
                        r"(?:排除率|排除比例|首次通过率|首检通过率|首过率)(?:是多少|多少|怎么算|和待判数|并列出未知数)?", part):
            asked = True
            continue
        if re.fullmatch("分母(?:和待判数)?|待判数|剩下的在排队|其余待判", part):
            continue
        part = re.sub("^(?:当班|本批|今天)?(?:某?AOI(?:机)?(?:有|共计|共|发出)?|其中)?", "", part)
        part = re.sub(r"^首检(?:共|有)?([0-9]+)块(?:可辨认)?板$", r"首检\1块", part)
        part = re.sub(r"^(?:共|共计)?([0-9]+)条(?:机器)?报警$", r"报警\1条", part)
        part = re.sub(r"^报警共(?:计)?", "报警", part)
        for name, pattern in labels:
            hit = re.fullmatch(pattern, part)
            if hit and name not in counts:
                counts[name] = int(hit[1] or hit[2])
                break
        else:
            return None
    return _format(counts, alarm) if asked and counts else None
