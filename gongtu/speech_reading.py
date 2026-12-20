"""Render identifiers, quantities and sentence boundaries for spoken replies."""

import re

_LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "诶", "比", "西", "迪", "伊", "艾弗", "吉", "艾尺", "艾", "杰", "开", "艾勒",
    "艾姆", "恩", "欧", "皮", "丘", "阿尔", "艾斯", "提", "优", "维",
    "达布留", "艾克斯", "歪", "泽德",
), strict=True))
_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")
_IDENTIFIER = re.compile(
    r"(?<![A-Za-z0-9])(?=[A-Z0-9-]*[0-9])[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*"
    r"(?![A-Za-z0-9-]|[.][0-9])"
)
_POSITION_AFTER_ID = re.compile(
    r"(?P<identifier>" + _IDENTIFIER.pattern + r")\s*"
    r"(?P<position>[0-9零一二两三四五六七八九十百]+)\s*(?:号\s*)?(?P<kind>引脚|脚|焊盘)"
)
_UNITS = {
    "mA": "毫安", "A": "安培", "mV": "毫伏", "V": "伏特",
    "mΩ": "毫欧", "kΩ": "千欧", "MΩ": "兆欧", "Ω": "欧姆",
    "µm": "微米", "μm": "微米", "um": "微米", "mm": "毫米",
    "°C": "摄氏度", "℃": "摄氏度", "MPa": "兆帕", "kPa": "千帕",
    "kHz": "千赫兹", "Hz": "赫兹", "ms": "毫秒", "W": "瓦特",
}
_UNIT_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(?P<amount>[-+−±＋－]?[ \t]*[0-9]+(?:\.[0-9]+)?)[ \t]*"
    r"(?P<unit>" + "|".join(map(re.escape, _UNITS)) + r")(?![A-Za-z0-9])"
)
_PERCENT = re.compile(r"(?<![A-Za-z0-9.])([+−±＋-]?[0-9]+(?:\.[0-9]+)?)\s*[%％]")
_LARGE_MEASUREMENT = re.compile(
    r"(?<![A-Za-z0-9.])([1-9][0-9]{2,3})(?=[ \t]*(?:[毫千兆]?欧(?:姆)?|毫?伏(?:特)?|毫?安(?:培)?|"
    r"毫米|厘米|微米|牛米|牛厘米|牛毫米|摄氏度|千?赫兹|毫秒|瓦特)(?![A-Za-z0-9]))"
)
_PER_ITEM = re.compile(
    r"(×\s*)?(?<![A-Za-z0-9.])([0-9]+(?:\.[0-9]+)?)\s*(块|片|件|个|颗|只|次)\s*[/／]\s*"
    r"(拼板|板|盒|箱|盘|包|袋|台|小时|分钟)(?![/／A-Za-z0-9]|号|面|材|位|卡)"
)
_SIGNS = {"+": "正", "＋": "正", "-": "负", "−": "负", "－": "负", "±": "正负"}
_CITATION_CONTEXT = re.compile(
    r"(?P<verb>依据|根据|参照|按)\s*(?:\[K[0-9]+\]\s*)+"
    r"(?P<subject>规则|要求|规定|提示)?\s*[,，]?"
)
_AXIS_BREAK = re.compile(r"([XY]\s*(?:方向|轴)[^，,；;。\n]*?)[，,；;]\s*(?=[XY]\s*(?:方向|轴))")
_EVIDENCE_NEGATION = re.compile(r"因为?[\s]*未(?=提供|收到|取得|获取|确认|给出|录入|提交|找到|完成)")
_FOLLOWING_NUMBER = re.compile(r"\s*[0-9零〇一二三四五六七八九十百千两]")
_CLOCK_TIME = re.compile(r"(?<![A-Za-z0-9:.：])([01][0-9]|2[0-3])[:：]([0-5][0-9])(?![A-Za-z0-9:.：])")
_RATIO_LABEL = re.compile(r"(?:配比|比例|比值|比率)\s*(?:为|是|[:：=])?\s*$")
_RETRIEVE_EVIDENCE = re.compile(r"调出(?!库)(?=[^，。！？；,;\n]{0,32}(?:照片|截图|图像|记录|日志|报告|数据|曲线|文件))")
_PENDING_REVIEW = re.compile(r"(?<![等有留])待复判")
_SOLDER_PASTE_DOUBT = re.compile(
    r"(?:仍挂有|仍有|还有)\s*(" + _IDENTIFIER.pattern + r")\s*(?:的\s*)?锡膏高度疑点"
)
_PHOTO_WITH_ID = re.compile(r"带板号的(全景图|照片|图像|图片)")
_ADJACENT_PART = re.compile(
    r"(" + _IDENTIFIER.pattern + r")\s*旁(?:边)?(?:的)?(?=电阻|电容|电感|二极管|芯片)"
)
_COMPARED_IDS = re.compile(
    r"(" + _IDENTIFIER.pattern + r")\s*(?:与|和)\s*(清单|工单|图纸|丝印|记录)\s*(?=" + _IDENTIFIER.pattern + r")"
)
_MASK_REMOVAL = re.compile(r"((?:尚未|还没|未|没)(?:有)?)揭(?:开|掉|下|除)?(?=遮蔽胶带|保护膜|遮蔽膜)")
_NEGATED_RESULT = re.compile(
    r"^不能(?:将|把)([^，。？！；,\n]{1,45}?(?:结果|数据|读数|记录|测量值|实测值))"
    r"(直接)?(作为|当作|当成)"
)

_QUANTITY_TEXT = r"(?:[0-9]+(?:\.[0-9]+)?)[ \t]*(?:毫克|千克|克|件|颗|个|片|块|毫米|厘米|米|毫安|安|毫伏|伏|秒|分钟|小时)?"
_DIFFERENCE_RATIO = re.compile(
    rf"[（(]\s*({_QUANTITY_TEXT})\s*[-−]\s*({_QUANTITY_TEXT})\s*[）)]\s*÷\s*({_QUANTITY_TEXT})(?=\s*=)"
)


def _clear_terms(text):
    # Arithmetic grouping must survive speech normalization. A standalone
    # dash could indicate a range or part number, so require a full formula.
    text = _DIFFERENCE_RATIO.sub(r"先用\1减去\2，所得的差再除以\3", text)
    text = re.sub(r"(测试架|测试台|工位|治具)([甲乙丙丁])(?![乙丙丁类级方])", r"编号为\2的\1", text)
    text = re.sub(r"(?<![插安编])排针(?=中间|左端|右端|两侧|最|第)", "成排插针的", text)
    text = re.sub(r"同板(?=位号|编号|焊点|引脚)", "同一块电路板上的", text)
    if "吸取元件" in text or "吸取零件" in text:
        text = re.sub(r"(?<!真空)吸嘴(?=用|主要|的作用|负责)", "真空吸嘴", text)
    if re.search(r"(?:称为|叫作|叫做)[“「]?桥连[”」]?(?:或|又称)[“「]?连锡", text) and not re.search(r"未|没|不|无|否", text):
        text = re.sub(r"(?<!焊锡)桥连", "焊锡桥连", text)
        text = text.replace("连锡", "连锡，也就是焊锡把相邻焊点连在了一起")
    return text

# Acoustically clearer descriptions of common manufacturing terms. These
# substitutions affect playback only and preserve the engineering object.
_SPOKEN_TERMS = (
    ("螺丝袋", "装螺丝的包装袋"),
    ("露出铜", "露出金属铜"),
    ("露铜", "露出金属铜"),
    ("板厚变化", "板子的厚度变化"),
    ("炉温曲线", "过炉时的温度曲线"),
    ("直接记成", "直接记录为"),
    ("热历程", "温度随时间的变化过程"),
    ("焊锡丝", "焊接用的锡丝"),
    ("外袋标识", "外包装袋上的标识"),
    ("外袋铅标识", "外包装袋上关于是否含铅的标识"),
    ("包装箱尾码", "包装箱上的末尾编码"),
    ("内袋码", "内包装袋的编码"),
    ("外箱码", "外包装箱的编码"),
    ("轮显状态", "轮流显示的状态"),
    ("不可见区域", "无法看到的区域"),
    ("生产计数数据", "生产数量的统计数据"),
    ("供料器料位记录", "供料设备的料位记录"),
    ("点胶路径", "点涂胶水的路径"),
    ("胶线状态", "胶水形成的线条状态"),
    ("锡膏罐", "盛放印刷用糊状焊锡材料的罐子"),
    ("锡膏拖锡现象", "印刷用的糊状焊锡材料出现拖痕，也就是材料被拉出一道痕迹"),
    ("锡膏印刷", "使用糊状焊锡材料印刷"),
    ("拖锡缺陷", "拖痕，也就是材料被拉出一道痕迹"),
    ("钢网底面", "印刷用钢制模板的底面"),
    ("首件单", "第一块板的首件记录单"),
    ("适用限值", "适用的判定限值，也就是允许的数值边界"),
    ("吸取真空值", "吸取时的真空读数"),
    ("子板码", "子板的身份编码"),
    ("左工位", "左侧工位"),
    ("右工位", "右侧工位"),
    ("治具编号", "工装夹具编号"),
    ("治具", "工装夹具"),
    ("首测", "第一次测试"),
    ("针床照片", "测试探针床的照片"),
    ("遮蔽胶带揭除的时限要求", "移除遮蔽胶带的规定时间"),
    ("遮蔽胶带揭除", "移除遮蔽胶带"),
    ("返修已完成", "返修作业已完成，维修工作已经结束"),
    ("返修完成", "返修作业已经完成，维修工作已经结束"),
    ("该板", "这块板"),
)


def _identifier_words(identifier, *, next_to_part=False):
    pieces = []
    for token in re.findall(r"[A-Z]+|[0-9]+|-", identifier):
        if token == "-":
            pieces.append("连字符")
        elif token.isascii() and token.isdigit():
            digits = token.translate(_DIGITS)
            pieces.append("数字" + re.sub(r"(?<=(.))(?=\1)", "、", digits))
        else:
            pieces.append("字母" + "、".join(_LETTERS[c] for c in token))
            if token == "C" and next_to_part:
                pieces.append("英文字母表第三位")
            if token == "E":
                pieces.append("英文字母表第五位")
            if token == "J":
                pieces.append("英文字母表第十位")
            if token == "M":
                pieces.append("英文字母表第十三位")
            if token == "TP":
                pieces.append("两个英文字母分别是第二十位和第十六位")
    return "，".join(pieces)


def _read_identifier(match):
    spoken = _identifier_words(match[0], next_to_part=match.string.startswith("，旁边的", match.end()))
    return spoken + "。" if _FOLLOWING_NUMBER.match(match.string, match.end()) else spoken


def _read_position(match):
    category = "焊盘编号" if match["kind"] == "焊盘" else "引脚编号"
    return f'{_identifier_words(match["identifier"])}。{category}是{match["position"]}号，'


def _spoken_amount(amount, unit, prefix=""):
    amount = amount.strip()
    sign = _SIGNS.get(amount[0], "")
    if sign:
        amount = amount[1:].strip()
    return sign + prefix + amount + unit


def _count(value):
    digits = "零一二三四五六七八九"
    if value >= 100:
        parts = []
        for place, label in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
            n, value = divmod(value, place)
            if n:
                parts.append(digits[n] + label)
            elif parts and value and parts[-1] != "零":
                parts.append("零")
        return "".join(parts)
    tens, ones = divmod(value, 10)
    if not tens:
        return digits[ones]
    return (digits[tens] if tens > 1 else "") + "十" + (digits[ones] if ones else "")


def _read_percent(match):
    amount = match[1]
    sign = _SIGNS.get(amount[0], "")
    whole, point, fraction = (amount[1:] if sign else amount).partition(".")
    # Avoid a language switch in the middle of a multi-digit percentage.
    if 2 <= len(whole) <= 4 and not whole.startswith("0"):
        whole = _count(int(whole))
    if point:
        whole = whole.translate(_DIGITS) + "点" + fraction.translate(_DIGITS)
    return sign + "百分之" + whole


def _read_rate(match):
    operator, amount, item, basis = match.groups()
    prefix = ""
    if operator:
        left = match.string[:match.start()].rstrip()
        prefix = "，" if left.endswith(basis) else "乘以"
    return f"{prefix}每{basis}{amount}{item}"


def _read_clock_time(match):
    if _RATIO_LABEL.search(match.string, 0, match.start()):
        return match[0]
    hour, minute = (int(part) for part in match.groups())
    hour_text = "两" if hour == 2 else _count(hour)
    minute_text = "零" + _count(minute) if minute < 10 else _count(minute)
    return f"{hour_text}点{minute_text}分"


def prepare_spoken_answer(text):
    """Normalize only spoken text. The displayed answer stays as generated."""
    text = _clear_terms(text)
    text = re.sub(r"^#{1,6} +", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = _CITATION_CONTEXT.sub(
        lambda m: m["verb"] + "相关" + m["subject"] if m["subject"] else "", text
    )
    text = re.sub(r"\[K[0-9]+\]", "", text)
    # Keep negation next to the verb, away from possible utterance-onset clipping.
    text = _NEGATED_RESULT.sub(r"\1不能\2\3", text)
    text = _EVIDENCE_NEGATION.sub("因为没有", text)
    text = _AXIS_BREAK.sub(r"\1。", text)
    text = _CLOCK_TIME.sub(_read_clock_time, text)
    text = _RETRIEVE_EVIDENCE.sub("调取", text)
    text = _PENDING_REVIEW.sub("等待复判", text)
    text = _SOLDER_PASTE_DOUBT.sub(r"仍有 \1 的测量疑点。疑点是印刷用的糊状焊锡材料的高度", text)
    text = text.replace("锡膏高度", "锡膏的高度").replace("丝印白线", "丝网印刷的白线")
    text = re.sub(r"丝印(?=\s*(?:[A-Z]+[0-9]|位号|编号|字符|字样))", "丝网印刷标记", text)
    text = _COMPARED_IDS.sub(r"\1，以及\2上的 ", text)
    text = _ADJACENT_PART.sub(r"\1，旁边的", text)
    text = _MASK_REMOVAL.sub(r"\1撕下", text)
    text = text.replace("补记人工误报", "补记人工确认的设备误报警")
    text = _PHOTO_WITH_ID.sub(r"\1，图中需要能看到板号", text)
    if re.search(r"绑定|条码|标签", text):
        text = re.sub(r"(第[一二三四五六七八九十0-9]+)袋(?=[的，。、；]|$)", r"\1个包装袋", text)
    text = re.sub(r"(起点|终点)(?:处)?(?:的)?近照", r"\1位置的近距离照片", text)
    text = re.sub(r"栏已签(?=[，。；,;]|$)", "栏已经签字", text)
    text = re.sub(r"(?<!程序)烧录成功", "程序烧录成功", text)
    text = re.sub(r"(?<=[，,])以完成|以完成(?=判定|核实|核对|验证)", "以便完成", text)
    text = re.sub(r"(" + _IDENTIFIER.pattern + r")\s*(未换|已换)(?=[、，。；,;]|$)",
                  lambda m: m[1] + (" 还没有更换" if m[2] == "未换" else " 已经更换"), text)
    for source, spoken in _SPOKEN_TERMS:
        text = text.replace(source, spoken)
    text = _UNIT_PATTERN.sub(lambda m: _spoken_amount(m["amount"], _UNITS[m["unit"]]), text)
    # Preserve unary signs on Chinese-unit readings. A dash between two
    # positive bounds or a subtraction operator is not a unary sign.
    text = re.sub(
        r"(^|实测|测得|读数|偏差|范围|为|是|至|到|[，,。；;：（(])([ \t]*)([+＋±−－-])[ \t]*"
        r"(?=\d+(?:\.\d+)?[ \t]*(?:(?:至|到)[ \t]*[+＋±−－-]?\d+(?:\.\d+)?[ \t]*)?"
        r"(?:毫米|微米|厘米|米|伏|毫伏|安|毫安|摄氏度|欧|牛米|牛厘米|牛毫米))",
        lambda m: m[1] + m[2] + _SIGNS[m[3]], text)
    text = _LARGE_MEASUREMENT.sub(lambda m: _count(int(m[1])), text)
    text = _PERCENT.sub(_read_percent, text)
    text = _PER_ITEM.sub(_read_rate, text)
    text = text.replace("少锡", "焊接材料不足，也就是用锡偏少")
    if re.search(r"位号(?:是|标识|指|用于|用来|代表|表示|：|为)", text):
        text = re.sub(r"(?<!元件)位号", "元件位号", text)
    else:
        text = text.replace("位号", "位置标识")
    text = _POSITION_AFTER_ID.sub(_read_position, text)
    return _IDENTIFIER.sub(_read_identifier, text).strip()
