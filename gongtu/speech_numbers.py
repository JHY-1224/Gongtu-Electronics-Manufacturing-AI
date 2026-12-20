"""Small, explicit spoken numbers shared by transcription checks and arithmetic."""

import re
from decimal import Decimal


_DIGITS = str.maketrans("零〇一二两三四五六七八九负正", "001223456789-+")
INTEGER = r"(?:[0-9]{1,9}|[一二三四五六七八九]?十[一二三四五六七八九]?|[零〇]?[零〇一二两三四五六七八九])"
SEQUENCE = re.compile(
    rf"(?:编号|序号|号码)(?:是|为)?从({INTEGER})(?:排)?(?:到|至)了?({INTEGER})"
    rf"[,，]?(?:(?:实际|一共)?(?:只有|只写了|有|共)({INTEGER})个(?:数字|号|编号)[,，]?)?"
    rf"({INTEGER})号?的?后[面边]?(?:直接)?就?是({INTEGER})号?(?![0-9零〇一二两三四五六七八九十百千])"
)


def number(value):
    """Decode a token matched by the integer or signed decimal grammar."""
    value = value.translate(_DIGITS).replace("点", ".")
    if re.search("[十百千]", value):
        integer, point, fraction = value.lstrip("+-").partition(".")
        total = 0
        digit = 0
        for token in integer:
            if token.isdigit():
                digit = int(token)
            else:
                total += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[token]
                digit = 0
        value = ("-" if value.startswith("-") else "") + str(total + digit) + point + fraction
    return Decimal(value)


def sequence_conflict(match):
    low, high, first, second = map(number, match.group(1, 2, 4, 5))
    return low < high and not (low <= first < second <= high)
