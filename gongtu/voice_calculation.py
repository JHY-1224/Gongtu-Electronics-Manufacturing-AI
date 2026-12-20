"""Closed-form calculations for unambiguous, confirmed spoken questions."""

import re
import unicodedata
from decimal import Decimal

from .speech_numbers import INTEGER, SEQUENCE, number, sequence_conflict

_DIGIT = "[一二两三四五六七八九]"
_HUNDREDS = rf"{_DIGIT}百(?:{_DIGIT}十{_DIGIT}?|零{_DIGIT})?"
_THOUSANDS = rf"{_DIGIT}千(?:{_HUNDREDS}|零{_DIGIT}(?:十{_DIGIT}?)?)?"
_VALUE = rf"[+正负-]?(?:{INTEGER}|{_HUNDREDS}|{_THOUSANDS})(?:[点.][零〇一二三四五六七八九0-9]{{1,8}})?"

# Exponents relative to a common unit within each dimension.
_GROUPS = (
    {"牛米": 0, "牛厘米": -2, "牛毫米": -3, "N·m": 0, "N·cm": -2, "N·mm": -3},
    {"米": 0, "厘米": -2, "毫米": -3, "微米": -6, "m": 0, "cm": -2, "mm": -3, "μm": -6},
    {"伏": 0, "伏特": 0, "毫伏": -3, "V": 0, "mV": -3},
    {"安": 0, "安培": 0, "毫安": -3, "A": 0, "mA": -3},
    {"欧": 0, "欧姆": 0, "千欧": 3, "兆欧": 6, "Ω": 0, "kΩ": 3, "MΩ": 6},
    {"克": 0, "千克": 3, "毫克": -3},
    {"摄氏度": 0, "°C": 0}, {"%": 0},
)
_UNIT = "(?:" + "|".join(re.escape(u) for group in _GROUPS for u in group) + ")"
_CONVERSION = re.compile(
    rf"(?:请把|把|将)?({_VALUE})({_UNIT})(?:等于|相当于|是|换算成|换成|折合)(?:多少|几)({_UNIT})"
)
_LABEL = (r"(?:(?:万用表|电压表|电流表|电阻表|仪表|图纸|清单|规格书|维修手册|手册|标签|铭牌|屏幕|设备|量具)?"
          r"(?:上)?(?:读到|读数为?|显示|测得|实测|标称|标的是|写的是|标为|为|是))?")
_EQUALITY = re.compile(
    rf"{_LABEL}({_VALUE})({_UNIT})(?:和|与|,|。){_LABEL}"
    rf"({_VALUE})({_UNIT})[,。]?(?:这?两个|这?两项|两者)?(?:数值|读数|阻值|电压|电流|长度|扭矩)?"
    r"(?:是否)?(?:一样|相同|相等|一致)(?:吗|么)?$"
)
_RANGE = re.compile(
    rf"(?:规定|要求|允许|范围|区间|限值|规格|标准|公差)(?:范围|区间)?(?:是|在|为|从|:)?"
    rf"({_VALUE})({_UNIT})?(?:到|至|~)({_VALUE})({_UNIT})(?:之间)?[,。]?"
    rf"(?:测出来|测得|实测|读数|测量值|实际值)(?:值)?(?:是|为|:)?({_VALUE})({_UNIT})"
    r"[,。]?(?:是否|有没有|算不算)?(?:落|处)?在(?:规定|给定|这个|该)?(?:范围|区间)(?:里|内)?(?:吗|么)?$"
)
_CLOCK = re.compile(
    rf"(凌晨|早上|上午|中午|下午|晚上|晚间|昨晚|今晚)?({INTEGER})(点|时|:)(半|{INTEGER}分?)"
)
_DURATION = re.compile(r"(?:请问)?(?:总共|一共|共|相隔|间隔|历时|耗时|时长|持续)?(?:用了|用时|为|是|有|了)?(?:几|多少)(分钟|秒钟?|小时)$")
_LEADING_ZEROS = re.compile(
    r"[\u4e00-\u9fff]{0,12}(?:尾号|尾码|编号|编码|序列号)(?:是|为|写的是|标为|:)"
    r"([零〇一二三四五六七八九0-9]{2,24})[,。](?:打印|抄写|录入|转录|导出|显示)?(?:时|后)?"
    r"(?:漏掉|省略|删除|去掉|丢失)了?(?:所有|全部)(?:的)?前导零[,。](?:一共)?(?:漏掉|漏|省略|删除|去掉|丢失|少)了?(?:多少|几)个零"
)


def _missing_number(text):
    match = SEQUENCE.search(text)
    if not match or not re.fullmatch(r"[,。]?(?:漏写|漏|缺|少)了?(?:几|哪一?)号", text[match.end():]):
        return None
    if not re.fullmatch(r"[\u4e00-\u9fff]{0,18}", text[:match.start()]) or re.search(
        r"奇数|偶数|跳|间隔|不连续|重复|倒序|步长|每隔|不按|不从", text
    ):
        return None
    if sequence_conflict(match):
        return "相邻编号与给出的范围或顺序不一致，请先核对原记录，暂不能确定漏写的编号。"
    if match[3] is None or any(v.startswith(("0", "零", "〇")) and len(v) > 1 for v in match.groups()):
        return None
    low, high, count, first, second = map(number, match.groups())
    if low < high and high - low == count and second - first == 2:
        return f"按连续编号计算，{first} 号和 {second} 号之间漏写了 {first + 1} 号。"
    return None


def _format(value):
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _convert(amount, source, target):
    for group in _GROUPS:
        if source in group and target in group:
            return number(amount).scaleb(group[source] - group[target])
    return None


def _minutes(clock, period):
    hour = int(number(clock[2]))
    if clock[3] == ":" and not re.fullmatch(r"[0-9]{1,2}:[0-9]{2}", "".join(clock.groups()[1:])):
        return None
    minute = 30 if clock[4] == "半" else int(number(clock[4].removesuffix("分")))
    if hour > 23 or minute > 59:
        return None
    if period in ("下午", "晚上", "晚间", "昨晚", "今晚", "中午"):
        if not 1 <= hour <= 12 or (period == "中午" and hour != 12):
            return None
        if hour == 12 and period not in ("中午", "下午"):
            return None
        hour = hour % 12 + 12
    elif period and hour >= 12:
        return None
    return hour * 60 + minute


def _duration_answer(text, unit, *, pause=0):
    clocks = list(_CLOCK.finditer(text))
    if len(clocks) != 2:
        return None
    start, end = clocks
    prefix = text[:start.start()]
    if re.search(r"[0-9零〇一二两三四五六七八九十百千万时分秒:点]|今早|今夜|夜里|傍晚|午夜|早晨|黄昏|下午|上午|昨晚|晚间|上周|下周|未|没|是否|请|吗|怎么|多久", prefix):
        return None
    between = text[start.end():end.start()]
    tail = text[end.end():]
    if not re.fullmatch(r"(?:(?:开始)?(?:供电|运行|工作|加热|保温)|开始|启动|开机|进站|开门|开启|开工|起)?[,。]?(?:到|至)?(?:次日|翌日|第二天|隔天)?", between):
        return None
    if not re.fullmatch(r"(?:结束|停止|停机|出站|关门|关闭|完工|止)?[,。]?(?:开门|运行|试验|测试|供电|工作|加热|保温)?", tail):
        return None
    if not re.search(r"到|至|开始|启动|开机|进站|开门|开启|开工|起", between):
        return None
    next_day = bool(re.search(r"次日|翌日|第二天|隔天", between))
    overnight = bool(re.search(r"跨夜|跨天|跨日|过夜", text))
    period = end[1]
    if not period and not (next_day or overnight) and end[3] != ":" and int(number(end[2])) < 12:
        period = start[1]
    a, b = _minutes(start, start[1]), _minutes(end, period)
    if a is None or b is None or (overnight and not next_day and b >= a):
        return None
    elapsed = b - a + (1440 if next_day or overnight else 0) - pause
    if elapsed < 0 or (unit == "小时" and elapsed % 3):
        return None
    value = Decimal(elapsed) / 60 if unit == "小时" else elapsed * (60 if unit.startswith("秒") else 1)
    return f"共 {_format(value)} {unit}。"


_DURATION_FACTORS = {"秒": 1, "秒钟": 1, "分钟": 60, "小时": 3600}
_TIME_PAIR = re.compile(
    rf"(?:[\u4e00-\u9fff]{{0,12}}(?:时间|时长|用时|计时|周期))?(?:是|为|:)?"
    rf"({_VALUE})(秒钟?|分钟|小时)[,。和与](?:设备|计时器|仪表|工艺卡|作业书|系统)?"
    rf"(?:上|界面|屏幕)?(?:写的是|显示|读数为|设为|标的是|为|是)?({_VALUE})(秒钟?|分钟|小时)"
    r"[,。]?(?:两边|两项|两者|两个时长|时间)?(?:是否)?(?:一致|一样|相等|相同)(?:吗|么)?"
)
_WITH_PAUSE = re.compile(
    rf"([^,。]+(?:[,。][^,。]+)?)[,。](?:中间|期间)?(暂停|休息|中断)了?({INTEGER})分钟[,。]"
    r"(?:扣掉|扣除|减去)\2(?:时间)?(?:后)?(?:实际|净)?(?:工作|运行|加热|用时|生产)了?(?:几|多少)分钟"
)
_DISTANCE = re.compile(
    rf"(?:两次|两组|两个)[\u4e00-\u9fff]{{0,12}}分别(?:为|是)({_VALUE})({_UNIT})(?:和|与|、)({_VALUE})\2"
    rf"[,。]哪一?(?:个|次|组)(?:数值|读数)?更接近({_VALUE})\2"
)
_LIMIT = re.compile(
    rf"(?:[\u4e00-\u9fff]{{0,10}}的)?(厚度|宽度|长度|直径|电压|电流|阻值|偏差|温度)(?:要求|必须|规定)"
    rf"(大于|小于|高于|低于|不小于|不大于|不低于|不高于)({_VALUE})({_UNIT})[,。]"
    rf"(?:实测|测得|实际值)(?:值)?(?:是|为|正好|恰好)?({_VALUE})\4[,。]?(?:(?:单看|仅看)\1)?"
    r"(?:是否)?(?:符合要求|达标|满足要求)(?:吗|么)?"
)
_COUNT = rf"(?:{INTEGER}|{_HUNDREDS}|{_THOUSANDS})"
_SPARES = re.compile(
    rf"(?:每|一)(块|台|套|片)([\u4e00-\u9fff]{{1,8}}?)(?:需用|用|需要|装)({_COUNT})(颗|个|只|件|片|根)"
    rf"([\u4e00-\u9fff]{{1,8}})[,。](?:备料时|备料|整批|整单)?(?:还要|需要|要|再)?(?:额外|另外)"
    rf"(?:预留|留|备|多备)({_COUNT})\4[,。](?:做|生产|装配|组装)({_COUNT})\1(\2|板|机器|设备)?"
    r"(?:总共|一共|合计)(?:需备|备|需要|需|要)多少\4"
)


def _specific_calculation(text):
    # Match the entire request before allowing exceptions to the general
    # ambiguity filter (an explicit pause, two measurements, or one batch).
    if re.search(r"约|大概|近似|不确定|可能|不要|如果|假如|不含|另有|未确认|扣除后|不计|改为|原来|以前|不是|旧版|作废|估算|不包括|至少|至多|不到|超过|[?!;]", text):
        return None
    if m := _TIME_PAIR.fullmatch(text):
        left, right = (number(m[i]) * _DURATION_FACTORS[m[i+1]] for i in (1, 3))
        if min(left, right) >= 0:
            relation = "一致" if left == right else "不一致"
            return f"时间{relation}。换成秒分别为 {_format(left)} 秒和 {_format(right)} 秒。"
    if m := _WITH_PAUSE.fullmatch(text):
        if not re.search(r"暂停|中断|休息|扣除|减去|除去|另外|停电|断电|扣掉", m[1]):
            return _duration_answer(m[1], "分钟", pause=int(number(m[3])))
    if m := _DISTANCE.fullmatch(text):
        first, second, target = (number(m[i]) for i in (1, 3, 4))
        a, b = abs(first - target), abs(second - target)
        if a == b:
            return f"两者一样接近，与目标值都相差 {_format(a)} {m[2]}。"
        which = "第一个" if a < b else "第二个"
        return f"{which}读数更接近。两者与目标值分别相差 {_format(a)} {m[2]}和 {_format(b)} {m[2]}。"
    if m := _LIMIT.fullmatch(text):
        key, op, bound, unit, reading = m.groups()
        dimensions = dict(厚度=1, 宽度=1, 长度=1, 直径=1, 电压=2, 电流=3, 阻值=4, 温度=6)
        if key in dimensions and unit not in _GROUPS[dimensions[key]]:
            return None
        a, b = number(reading), number(bound)
        meets = a < b if op.endswith(("小于", "低于")) else a > b
        if op.startswith("不"):
            meets = not meets
        verdict = "符合" if meets else "不符合"
        return f"实测{key}为 {_format(a)} {unit}，{verdict}{key}{op} {_format(b)} {unit}的要求。"
    if m := _SPARES.fullmatch(text):
        if (m[8] and not m[2].endswith(m[8])) or re.search(
            r"不|多|少|各|每|另|或|一|两|[二三四五六七八九十]", m[2] + m[5]
        ):
            return None
        per, extra, qty = (int(number(m[i])) for i in (3, 6, 7))
        if min(per, qty) > 0:
            return f"总共需要 {qty * per + extra} {m[4]}{m[5]}，其中正常用量 {qty * per} {m[4]}，额外预留 {extra} {m[4]}。"
    return None


def confirmed_calculation(question: str) -> str | None:
    """Handle a single request. Leave other questions to the normal review path."""
    if len(question) > 180 or re.search(r"\d\s+\d", question):
        return None
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", question)).rstrip("?。!").replace("−", "-")
    if exact := _specific_calculation(text.removeprefix("请问")):
        return exact
    if re.search(r"[?!;、]|(?:大约|约|将近|差不多|可能|不含|不计|不包括|扣除|除去|暂停|中断|休息|"
                 r"严格|开区间|不含端点|不确定|不清楚|未确认|不要|别算|至少|至多|超过|不到|近似|如果|还是|分别|并且|另外)", text):
        return None
    # Only a non-numeric background may precede the conversion question.
    text = text.removeprefix("请问")
    if match := _LEADING_ZEROS.fullmatch(text):
        code = match[1]
        significant = code.lstrip("0零〇")
        if significant and len(significant) < len(code):
            return f"编号开头少了 {len(code) - len(significant)} 个零。"
    clause = re.split(r"[,。]", text)[-1]
    if match := _CONVERSION.fullmatch(clause):
        if re.search(r"[0-9零〇一二两三四五六七八九十]|请|多少|如何|怎么|是否|吗|不是|并|再", text[:-len(clause)]):
            return None
        amount, source, target = match.groups()
        if (result := _convert(amount, source, target)) is not None:
            return f"{_format(number(amount))} {source}等于 {_format(result)} {target}。"
    if match := _EQUALITY.fullmatch(text):
        amount, source, other, target = match.groups()
        if (result := _convert(amount, source, target)) is not None:
            conversion = f"{_format(number(amount))} {source}等于 {_format(result)} {target}"
            if result == number(other):
                return f"数值相同。{conversion}。"
            return f"数值不同。{conversion}，另一个值为 {_format(number(other))} {target}。"
    if match := _RANGE.search(text):
        prefix = text[:match.start()]
        if not re.fullmatch(r"[\u4e00-\u9fff]{0,16}", prefix) or re.search(r"不|未|没|请|问|或|和|与|旧|原|另", prefix):
            return None
        lo, u1, hi, u2, actual, u3 = match.groups()
        if (u1 and u1 != u2) or u2 != u3:
            return None
        lower, upper, value = map(number, (lo, hi, actual))
        if lower > upper or value in (lower, upper):
            return None
        verdict = "在给定范围内" if lower < value < upper else "低于下限" if value < lower else "高于上限"
        return f"实测 {_format(value)} {u3}，{verdict}。给定范围为 {_format(lower)} 至 {_format(upper)} {u2}。"
    if match := _DURATION.search(text):
        return _duration_answer(text[:match.start()], match[1])
    return _missing_number(text)
