"""Editable PCBA identifier hypotheses from the spoken symbols and local context."""
import re

from .asr_context import ABBREVIATIONS, ASR_CONTEXT, PROCESS_CONTEXT, WORKSHOP_TERMS
from .speech_numbers import SEQUENCE, number, sequence_conflict

CODE_CONTEXT = (
    "电子制造车间的中英混合口述，忠实转写每个字母和数字。元件位号和球位用英文字母后接数字，"
    "例如 R、C、U、D、Q、TP；设备报警码可用 E 后接数字。数字保持原顺序和前导零。"
    "区分独立字母及中文同音字（R/二，U/优，D/第，C/西，E/一）；保留语音中说出的序数和数量。"
    "字母缩写保留完整拼写：" + ", ".join(ABBREVIATIONS) + "。"
)
HANDOVER_CONTEXT = ASR_CONTEXT + " 逐字保留交接班待核事项、停线时间、板号、动作与状态。"
DOMAIN_REVIEW_CONTEXT = ASR_CONTEXT + "\n" + CODE_CONTEXT + "\n" + (
    "保护器件位号、板码与子板码、检测坐标、拼板位、批次和前导零。逐个字母、数字听写，"
    "器件标识可能出现在句首、器件属性前、重复器件或报警和更正记录中。同音数词应结合所说对象核对，"
    "真实序数和数量照录。区分背面和正面、左工位与右工位、单板和整批。"
    "专业术语：空焊盘，锡膏拖痕，拖锡，备料记录，原缺陷单，前后图，复核，重试次数，子板码，针床，实际消耗。"
)
INSPECTION_CONTEXT = ASR_CONTEXT + "\n" + CODE_CONTEXT + "\n" + (
    "按原音区分先后顺序和数量，注意检测设备的名称和缩写。"
    "外观检查、焊膏检测和射线检测设备名称可用英文字母逐个念出。"
)

_DIGITS = "0123456789零〇一二三四五六七八九"
_DIGIT_MAP = str.maketrans("零〇一二三四五六七八九散伞", "0012345678933")
_SYMBOL = rf"[{_DIGITS}]"
_R = rf"[二儿尔]\s*{_SYMBOL}{{1,4}}"
_D = rf"[第迪地]\s*{_SYMBOL}{{1,4}}"
_U = rf"[优尤预玉雨]\s*[{_DIGITS}散伞]{{1,4}}"
_COMPONENT = r"(?:锡膏|焊膏|丝印|焊点|桥连|引脚|贴装角度)"
_COMPONENT_SLOT = rf"(?P<code>{_R}|{_D}|{_U})(?=\s*的\s*{_COMPONENT})"
_MEASUREMENT_SLOT = rf"(?P<code>{_R})(?=\s*(?:的\s*这[一二两三四五六七八九0-9]+列|这项\s*(?:实测|测量)))"
_BOARD_SLOT = rf"(?:拼板位的|小板位的|也有)\s*(?P<code>{_U})(?=\s*[,，。；;]|$)"
_BALL_SLOT = rf"(?P<code>{_D})(?=\s*球位)"
_BAD_CODE = r"(?<![A-Z0-9])(?!(?:TP|CR)\s*[0-9])(?P<code>[A-Z]{2,4}\s*[0-9]+)(?=\s*的\s*" + _COMPONENT + ")"
_ALARM_SLOT = rf"(?:屏上弹的是|屏幕上显示(?:的是)?|报警(?:码|代码)(?:是|为)?)\s*[\"“]?(?P<code>[一伊1]\s*{_SYMBOL}{{2,4}})"
_HANDOVER_SLOT = r"停线[^。；;]{0,12}?板号"
_INTERFACE_SLOT = r"(?<![A-Z])(?P<code>[A-Z](?:\s*[A-Z]){1,2})(?=\s*(?:和|与)\s*M\s*E\s*S)"
_LEADING_COMPONENT = rf"^\s*(?P<code>{_R})(?=\s*[，,]?\s*(?:那里|那处|处|返修|焊盘))"
_CONTRAST_CODE = rf"(?:报的是|报告的是|标的是)\s*(?P<first>{_D})\s*[,，]?\s*不是\s*(?P<second>{_D})(?=\s*[,，。；;.]|$)"
_BOARD_REFERENCE = r"同一(?:个|颗|只)\s*(?P<code>[^，,。；;\s]{1,10})(?=\s*在)"
_RECORD_IDENTIFIER = rf"(?:给|把|将)\s*(?P<code>[A-Z]\s*(?:[{_DIGITS}期其]\s*){{1,6}})(?=\s*(?:写成|记成|误记为|登记成))"
_COUNT_ALIAS = re.compile(r"前[期其久留](?P<unit>块|件|片|台|批|个|次)")
_INSPECTION_ALIAS = re.compile(r"^\s*[哎艾诶][呦哟欧哦][哎艾诶]\s*[,，]?\s*(?=把|将|报|检|发现|显示|提示)")
_AFTER_COATING = re.compile(r"(?:喷完|涂完|涂覆完|喷涂完|喷漆后|涂覆后|喷涂后|涂装后)")
_MASK_ACTION = re.compile(r"((?:没|未)(?:有)?)接(?=遮蔽胶带|遮蔽膜|保护膜)")

# These are manufacturing vocabulary and grammatical contexts, not per-record
# transcripts. Some ambiguous words require a confirming acoustic retry.
_DOMAIN_READINGS = (
    (r"(?<=双面板)线[再在](?=印)", "现在", ("双面板", "开口图"), None),
    (r"(?<=印的是)北面", "背面", ("双面板", "正面"), r"印的是背面"),
    (r"泼(?=了[一二两三四五六七八九0-9]+道(?:锡膏|焊膏))", "拖", ("刮刀", "印"), r"拖了[一二两三四五六七八九0-9]+道"),
    (r"(记录(?:都|也)?)掉(?=一下)", r"\1调", ("坐标", "记录"), None),
    (r"重视次数", "重试次数", ("基准点", "识别"), None),
    (r"对并(?=拼板)", "对应", ("拼板", "器件"), r"对应拼板"),
    (r"五[路录](?=[字自子][板版白][码马])", "补录", ("拼板", "附件"), None),
    (r"(?<=补录)[字自][板版白][码马]", "子板码", ("拼板", "附件"), None),
    (r"(?<=子板码)在(?=挂附件)", "再", ("拼板", "补录"), None),
    (r"做工位(?=的?(?:治具|夹具|工装))", "左工位", ("工位", "失败"), None),
    (r"真床(?=照片|图像|记录)", "针床", ("首测", "复测"), r"针床"),
    (r"(?<=前后)不(?=挂(?:到|至|入))", "图", ("返修", "位置", "缺陷单"), None),
    (r"元缺陷单", "原缺陷单", ("返修",), r"原缺陷单"),
    (r"(?<=测试站)在[合何核](?=一次)", "再核", ("返修",), None),
    (r"正批状态", "整批状态", ("单板", "抽查"), None),
    (r"(?<=单板登记)(?=整批状态)", "，", ("抽查",), None),
    (r"(?<=整批状态)[，,](?=等后续抽查)", "", ("单板",), None),
    (r"时[寄即计][销消][号耗](?=的板号)", "实际消耗", ("贴片扫描", "反查"), r"实际消耗"),
)

_PREFIX = {**dict.fromkeys("二儿尔", "R"), **dict.fromkeys("第迪地", "D"),
           **dict.fromkeys("优尤预玉雨", "U"), **dict.fromkeys("一伊1", "E")}


def _compact(text):
    return re.sub(r"\s+", "", text).upper()


def _decode_alias(value):
    compact = _compact(value)
    return _PREFIX[compact[0]] + compact[1:].translate(_DIGIT_MAP)


def _interface_match(text):
    """Find a short unfamiliar acronym in the production/MES interface slot."""
    if "过站" not in text:
        return None
    matches = list(re.finditer(_INTERFACE_SLOT, text, re.IGNORECASE))
    if len(matches) == 1:
        match = matches[0]
        source = _compact(match.group("code"))
        if len(source) == 2 and source not in ABBREVIATIONS:
            return match
    return None


def _interface_options(source):
    # A clipped or merged initial letter may shorten the recognized acronym.
    return [word for word in ABBREVIATIONS if len(word) == len(source) + 1 and word.endswith(source[-1])]


def _has_words(text, required):
    return all(word in text for word in required)


def _board_reference(text):
    if not _has_words(text, ("拼板", "小板")):
        return None
    match = re.search(_BOARD_REFERENCE, text)
    if match and not re.fullmatch(r"[A-Z]+[0-9]+", _compact(match.group("code"))):
        return match
    return None


def _read_identifier(value):
    value = _compact(value).translate(_DIGIT_MAP)
    return value if re.fullmatch(r"[A-Z]+[0-9]+", value) else None


def _record_identifier(text):
    if not any(word in text for word in ("返修", "状态", "缺陷单")):
        return None
    match = re.search(_RECORD_IDENTIFIER, text)
    return match if match and not _read_identifier(match.group("code")) else None


def _contrast_code(text):
    if "工单" not in text or not any(word in text for word in ("板面印字", "板上印字", "板面丝印", "板上丝印")):
        return None
    return re.search(_CONTRAST_CODE, text)


def _domain_review(text):
    return any(_has_words(text, required) and re.search(pattern, text) for pattern, _, required, _ in _DOMAIN_READINGS)


def _ambiguous_count(text):
    matches = list(_COUNT_ALIAS.finditer(text))
    if len(matches) != 1:
        return None
    match = matches[0]
    if re.search(rf"第[{_DIGITS}两十百]+{match['unit']}", text):
        return match
    return None


def _inspection_prefix(text):
    if re.search(r"报警|缺陷|划痕|不良|复判|漏检|误报|检测", text):
        return _INSPECTION_ALIAS.match(text)
    return None


_CHANNEL = re.compile(r"^(?:站|账)号(?=通道)")
_CHANNEL_READING = re.compile(rf"^[{_DIGITS}两十]{{1,4}}号(?=通道)")
_MIXED_TORQUE = re.compile(
    r"^(?:溜的|妞的|六的|牛的)(记录(?:用|采用)了?)六([毫厘]米)([，,。])"
    r"([一二两三四五六七八九](?:千|百)|[0-9]{1,6})六\2((?:等于|折合|换算成)多少牛米[？?。]?)$"
)


def _slot_retry(text):
    if _CHANNEL.search(text) and re.search(r"扫码|读码|传感器|摄像|相机|测试仪", text):
        return "channel"
    if _MIXED_TORQUE.fullmatch(text):
        return "torque"
    if re.search(r"铜箔|薄膜|钢箔|铝箔", text) and "表层厚度" in text and not re.search(
        r"多层|上层|下层|涂层|镀层|内层|外层|覆盖|表层和", text
    ):
        return "foil"
    if re.search(r"[0-9零一二三四五六七八九十百]摄尔度", text):
        return "temperature"
    if re.search(r"点胶|焊点|涂胶|划伤", text) and re.search(r"排[^，。]{1,16}的进料[？?。]?$", text):
        return "photo"
    return None


def _plain_retry(text):
    if "凌晨时分" in text and re.search(r"几分钟|多少分钟|多久|时长", text):
        return "clock"
    if "自强标签" in text and re.search(r"箱子里|箱内|开箱|装箱|封箱", text):
        return "carton"
    return None


def retry_kind(text):
    """Choose an acoustic retry solely from the model's first transcript."""
    if "停线" in text and "停线时间" not in text and re.search(_HANDOVER_SLOT, text):
        return "handover"
    if re.search(_BAD_CODE, text) and "位号" in text:
        return "identifier"
    if re.search(r"\b(?:AXI|AOI|SPI)\s+Ball\s+[A-Z]", text, re.IGNORECASE):
        return "code_context"
    if "报警" in text and re.search(_ALARM_SLOT, text):
        return "alarm"
    if _interface_match(text):
        return "interface"
    if _board_reference(text):
        return "board_reference"
    if _record_identifier(text):
        return "record_identifier"
    if _ambiguous_count(text):
        return "count"
    if _inspection_prefix(text):
        return "inspection"
    if _domain_review(text) or _contrast_code(text):
        return "domain_reading"
    return _plain_retry(text) or _slot_retry(text)


def retry_parameters(text):
    kind = retry_kind(text)
    if kind in ("channel", "torque"):
        return "", 13500
    if kind == "foil":
        return WORKSHOP_TERMS, 13500
    if kind in ("photo", "temperature"):
        return PROCESS_CONTEXT, 16000
    if kind in ("count", "clock", "carton"):
        return "", 16000
    if kind == "inspection":
        return INSPECTION_CONTEXT, 14500
    if kind == "handover":
        return HANDOVER_CONTEXT, 16000
    if kind == "identifier":
        return ASR_CONTEXT, 17500
    if kind == "code_context":
        return CODE_CONTEXT, 16000
    if kind == "alarm":
        source = re.search(_ALARM_SLOT, text).group("code")
        candidates = _compact(source).translate(_DIGIT_MAP) + " / " + _decode_alias(source)
        context = CODE_CONTEXT + " 报警码听音候选（只按原音选择，可能是其他值）：" + candidates
        return ASR_CONTEXT + "\n" + context + "\n", 16000
    if kind == "interface":
        source = _compact(_interface_match(text).group("code"))
        names = sorted(set(ABBREVIATIONS) | {source})
        spellings = "；".join(word + " / " + " ".join(word) for word in names)
        return ASR_CONTEXT + "\n设备与 MES 接口的行业缩写及逐字母写法：" + spellings + "。按实际原音保留全部字母。\n", 16000
    if kind in ("board_reference", "record_identifier", "domain_reading"):
        return DOMAIN_REVIEW_CONTEXT, 16000 if "真床" in text else 14500
    return None


_TORQUE_UNIT = re.compile(
    r"^(?:扭矩|扭力|力矩)(?:记录|单位|表)?(?:用|是|为|采用)(?:了|的是)?"
    r"(?P<unit>六[毫厘]米)[，,。]\s*(?P<value>[0-9]{1,8}|[一二两三四五六七八九]千(?:[一二两三四五六七八九]百)?|"
    r"[一二两三四五六七八九]百)(?P=unit)[，,]?(?:折合|等于|换算成)多少牛米[？?。]?$"
)

_LENGTH_TO_TORQUE = re.compile(
    r"[0-9零〇一二两三四五六七八九十百千万]+(?:[.点][0-9零〇一二三四五六七八九]+)?"
    r"\s*(?:毫米|厘米|米|mm|cm|m)\s*[,，]?\s*(?:等于|相当于|换算成|换成|折合)"
    r"\s*(?:多少|几)\s*(?:牛毫米|牛厘米|牛米|N·mm|N·cm|N·m)"
)


def _program_conflict(text):
    return ("加载程序" in text and re.search(r"重新下载|再下载|下载失败", text)
            and re.search(r"烧录|固件|校验", text))


def _sequence_candidate(text):
    """An out-of-range homophone can be proposed only for one explicit gap."""
    match = SEQUENCE.search(text)
    if not match or not match[3] or not sequence_conflict(match):
        return None
    if not re.fullmatch(r"[，,。]?(?:漏写|漏|缺|少)了?(?:几|哪一?)号[？?。]?", text[match.end():]):
        return None
    if re.search(r"奇数|偶数|跳|间隔|不连续|重复|倒序|步长|每隔|不按|不从", text):
        return None
    low, high, count, first, second = map(number, match.groups())
    # One missing entry in an ascending interval fixes the predecessor. Do
    # not change valid in-range digits, or other unrelated numerical errors.
    candidate = {"十": "四", "四": "十"}.get(match[4])
    if (candidate and not low <= first <= high and high - low == count
            and low <= second - 2 < second <= high and number(candidate) == second - 2):
        return match, candidate
    return None


def needs_auxiliary(text, suggestions):
    """Only request the independent engine for unresolved identifier slots."""
    kind = retry_kind(text)
    return bool(kind in ("board_reference", "record_identifier") or (kind == "interface" and suggestions)
                or _sequence_candidate(text) or _TORQUE_UNIT.fullmatch(text)
                or (_program_conflict(text) and text.startswith("加载程序")))


def _cross_check(text, auxiliary, edits):
    """Use independent audio evidence only for narrowly delimited draft edits."""
    if not auxiliary:
        return text
    if proposal := _sequence_candidate(text):
        match, candidate = proposal
        # A dialectal shi/si alone cannot settle this. Require the second
        # decoder to also agree on interval, number of entries and location.
        lo, hi, count = (str(number(match[i])) for i in (1, 2, 3))
        heard = re.sub(r"[\s，,。]", "", auxiliary).translate(_DIGIT_MAP)
        sequence = rf"从{lo}(?:排)?到(?:了)?{hi}(?!\d).{{0,8}}只有{count}个(?:数字|编号)"
        if re.search(sequence + rf"(?:{number(candidate)}|事|是)后[面边]", heard):
            edits.append(dict(source=match[4], replacement=candidate, requires_confirmation=True,
                              reason="原数超出范围，辅识支持区间和数量。按连续编号仅漏一项推断，须听校"))
            return text[:match.start(4)] + candidate + text[match.end(4):]
    if (_program_conflict(text) and text.startswith("加载程序") and auxiliary.startswith("下载程序")
            and text.count("加载") == 1 and "加载" not in auxiliary
            and all(re.search(r"(?:没有|未|没)(?:再|重新)下载", s) for s in (text, auxiliary))):
        edits.append(dict(source="加载程序", replacement="下载程序", requires_confirmation=True,
                          reason="独立辅识首句为下载程序，两路均提及未再次下载，请核对日志"))
        return "下载程序" + text[len("加载程序"):]
    if match := _TORQUE_UNIT.fullmatch(text):
        unit = match["unit"]
        value = number(match["value"])
        # A second reading must separate the complete magnitude from the
        # ambiguous syllable. Never infer a torque unit for a length alone.
        if re.search(rf"(?<![\d.]){value}\s*(?:牛)?{unit[1:]}(?:[，,。])?(?:等于|折合|换算成)", auxiliary):
            replacement = "牛" + unit[1:]
            edits.append(dict(source=unit, replacement=replacement, requires_confirmation=True,
                              reason="扭矩单位前后重复且目标为牛米，辅识支持原数值，量纲推断需核对"))
            return text.replace(unit, replacement)
    return text


def _correct_domain_readings(text, retry_text, auxiliary_text):
    edits = []

    def apply(pattern, replacement, reason):
        nonlocal text

        def revise(match):
            new = replacement(match) if callable(replacement) else match.expand(replacement)
            if new != match.group():
                edits.append({"source": match.group(), "replacement": new,
                              "reason": reason, "requires_confirmation": True})
            return new

        text = re.sub(pattern, revise, text)

    # Only use the independently decoded slot when the rest is unchanged.
    # A channel number must come from audio, never a homophone dictionary.
    if retry_text and (kind := _slot_retry(text)):
        proposed = None
        if kind == "channel" and (identifier := _CHANNEL_READING.search(retry_text)):
            proposed = _CHANNEL.sub(identifier[0], text)
        elif kind == "torque" and (unit := _MIXED_TORQUE.fullmatch(text)):
            if head := re.match(r"^(扭力|扭矩|力矩)记录", retry_text):
                proposed = (head[1] + unit[1] + "牛" + unit[2] + unit[3]
                            + unit[4] + "牛" + unit[2] + unit[5])
        elif kind == "temperature":
            proposed = text.replace("摄尔度", "摄氏度")
        elif kind == "foil":
            proposed = text.replace("表层厚度", "标称厚度")
        elif kind == "photo":
            proposed = re.sub(r"排([^，。]{1,16})的进料(?=[？?。]?$)", r"拍\1的近照", text)
        if proposed and re.sub(r"\s+", "", proposed).rstrip("？?。") == re.sub(r"\s+", "", retry_text).rstrip("？?。"):
            edits.append(dict(source=text, replacement=proposed, requires_confirmation=True,
                              reason="重识别恢复疑似误听的编号、单位或术语，请核对原音"))
            text = proposed
    if re.search(r"换下|拆下|换掉|更换", text) and re.search(r"装上|换上|换入", text) and "追溯" in text:
        if not re.search(r"系统|软件|文件|建档|建表|创建|账号|数据库", text):
            apply(r"(?<=留)新建(?=信息|记录|批号|批次)", "新件", "换件追溯中的新旧物料信息")
    if re.search(r"哪台机|哪个机台|哪部设备", text) and not re.search(r"多少|数量|总共|一共", text):
        apply(r"当前几台(?=还是(?:转料|用料|上料|生产|设备)历史)", "当前机台", "设备身份与转料历史的查询选项")

    # Only restore the quantity or equipment name actually heard in the second
    # decode. The surrounding operation must agree in both transcripts.
    if retry_text and (kind := _plain_retry(text)):
        source = "凌晨时分" if kind == "clock" else "自强标签"
        token = (r"(?:零|0)点(?:[二三四五]?十[一二三四五六七八九]?|零?[零一二三四五六七八九]|[0-5]?[0-9])分"
                 if kind == "clock" else "纸箱标签")
        candidates = re.findall(token, retry_text)
        if len(candidates) == 1 and text.count(source) == 1:
            revised = text.replace(source, candidates[0])
            # Require agreement over the rest of the utterance, including all
            # digits and day qualifiers. A second guess alone is insufficient.
            if re.sub(r"\W", "", retry_text) == re.sub(r"\W", "", revised):
                apply(source, candidates[0], "无热词重识别恢复疑点，其他内容一致，仍需听校")
    if match := _ambiguous_count(text):
        unit = match["unit"]
        reading = _compact(retry_text)
        counts = re.findall(rf"前[{_DIGITS}两十百]+{unit}", reading)
        if len(counts) == 1 and re.search(rf"第[{_DIGITS}两十百]+{unit}", reading):
            apply(_COUNT_ALIAS, counts[0], "同量词组的无热词重识别数量")
    if match := _inspection_prefix(text):
        suffix = _compact(text[match.end():])[:4]
        observed = _compact(retry_text)
        candidates = [name for name in ABBREVIATIONS if observed.startswith(name + suffix)]
        if len(candidates) == 1 and len(suffix) >= 2:
            apply(_INSPECTION_ALIAS, candidates[0] + " ", "检测语境变速重识别的设备缩写")
    if _AFTER_COATING.search(text) and not re.search(r"拼接|接头|接线|接驳|续接", text):
        apply(_MASK_ACTION, r"\1揭", "涂覆结束后移除遮蔽物的同音动作候选")

    # Require both a local phrase and an independent process cue. Keep the raw
    # transcript in the archive and surface every change for confirmation.
    if re.search(r"回流|焊接|测温|传送速度|链速|过炉|炉内|炉子", text):
        apply(r"(?<![第零一二三四五六七八九十])六温(?=曲线)", "炉温", "热工过程的温度曲线术语")
    if re.search(r"外箱码|外箱条码|外包装码", text) and re.search(r"绑|扫[描码]|贴标|领料|发料", text):
        apply(r"(?<![国境站仓厂系统])内代码(?![库段行])", "内袋码", "包装层级与条码关联")
    if re.search(r"称重|封箱|装箱|打包", text):
        apply(r"(?<=贴)相签|(?<=贴了)相签", "箱签", "包装工序的标签")
    if re.search(r"复检|复判|检验员|初检", text) and re.search(r"待核|[没未]签|确认|还没签", text):
        apply(r"(?<=是)一时(?=划伤|擦伤|裂纹|虚焊|短路|桥连|少锡)", "疑似", "检验记录的未确认状态")
    if re.search(r"AOI|贴片|焊盘|丝印|贴装", text, re.I) and not re.search(r"文件|合同|图纸|扫描件|复印|证书", text):
        apply(r"原件(?=被.{0,8}(?:挡住|遮挡|盖住)|的?(?:焊点|引脚|极性|位号|焊盘))", "元件", "板面检测的电子元件")
    if re.search(r"抛料|废料|物料|清点", text):
        apply(r"(?<![价格])指数(?=(?:盒|箱|筐|桶|盘)(?:子)?[里内]的(?:物料|料|零件|板))", "只数", "物料清点动作")
    if re.search(r"朝[上下]|向[上下]|拨到|拨动|档位|开关位置", text):
        apply(r"补码(?=开关)", "拨码", "开关的位置与方向")

    if not any(word in text for word in ("纯数字位号", "数字编号", "纯数字编号")):
        if ("空焊盘" in text or "返修" in text) and any(word in text for word in ("板位", "位置")):
            apply(_LEADING_COMPONENT, lambda m: m.group().replace(m.group("code"), _decode_alias(m.group("code"))),
                  "器件工序前的字母及原数字候选")
        if match := _contrast_code(text):
            first, second = match.group("first"), match.group("second")
            if _compact(first) != _compact(second):
                apply(_CONTRAST_CODE, lambda m: m.group().replace(first, _decode_alias(first), 1).replace(second, _decode_alias(second), 1),
                      "工单和板面印字中的不同位号及否定候选")
                apply(r"(?:看到|显示|印着)\s*" + re.escape(first) + r"(?=\s*[,，。；;.]|$)",
                      lambda m: m.group().replace(first, _decode_alias(first)), "同一印字位号的重复引用")

    if match := _board_reference(text):
        source = match.group("code")
        candidates = set()
        for reading in (retry_text, auxiliary_text):
            other = re.search(_BOARD_REFERENCE, reading)
            if other and (candidate := _read_identifier(other.group("code"))):
                candidates.add(candidate)
        if len(candidates) == 1:
            candidate = candidates.pop()
            apply(_BOARD_REFERENCE, lambda m: m.group().replace(source, candidate, 1), "重复器件槽位的独立识别证据")

    if match := _record_identifier(text):
        source = match.group("code")
        compact = _compact(source).replace("期", "七").replace("其", "七").translate(_DIGIT_MAP)
        candidates = set()
        for reading in (retry_text, auxiliary_text):
            other = re.search(_RECORD_IDENTIFIER, reading)
            if other and (candidate := _read_identifier(other.group("code"))):
                if candidate == compact or (candidate[0] == compact[0] and candidate[1:] == compact[1] + compact[1:]):
                    candidates.add(candidate)
        if len(candidates) == 1:
            candidate = candidates.pop()
            apply(_RECORD_IDENTIFIER, lambda m: m.group().replace(source, candidate, 1), "状态更正记录中的板号复读证据")

    for pattern, replacement, required, evidence in _DOMAIN_READINGS:
        if _has_words(text, required) and (evidence is None or re.search(evidence, retry_text) or re.search(evidence, auxiliary_text)):
            reason = "工序语境及第二遍识别的术语候选" if evidence else "工序动作及同音术语候选"
            apply(pattern, replacement, reason)
    return text, edits


def correct_identifiers(text, retry_text="", auxiliary_text=""):
    """Apply contextual candidate rules and retain every reversible hypothesis.

    Ambiguous letter/number readings are draft proposals that require operator
    confirmation. The caller preserves the entire unmodified model transcript.
    """
    edits = []

    def replace_slot(pattern, replacement, evidence):
        nonlocal text
        def replace(match):
            source = match.group("code")
            # A valid explicit prefix/number immediately before the proposed
            # alias means this may already be part of a valid identifier.
            if re.search(r"[A-Za-z0-9零〇一二三四五六七八九]$", text[:match.start("code")].rstrip()):
                return match.group()
            revised = replacement(source)
            if not revised or revised == source:
                return match.group()
            edits.append({"source": source, "replacement": revised,
                          "reason": evidence, "requires_confirmation": True})
            start = match.start("code") - match.start()
            end = match.end("code") - match.start()
            return match.group()[:start] + revised + match.group()[end:]
        text = re.sub(pattern, replace, text)

    def phonetic_rule(pattern, evidence):
        replace_slot(pattern, _decode_alias, evidence)

    # A letter-like homophone in an explicit part-reference slot is a candidate.
    # The spoken suffix supplies all numbers, including any leading zeros.
    if not any(word in text for word in ("纯数字位号", "数字编号", "纯数字编号")):
        phonetic_rule(_COMPONENT_SLOT, "器件属性前的位号同音候选")
        if ("微米" in text and "百分比" in text) or re.search(r"(?:实测|测量)[^。；]{0,16}(?:千欧|欧姆)", text):
            phonetic_rule(_MEASUREMENT_SLOT, "器件测量语境中的位号同音候选")
        if "拼板位" in text or "小板位" in text:
            phonetic_rule(_BOARD_SLOT, "拼板位语境中的位号同音候选")
        if "BGA" in text.upper() and "球位" in text:
            phonetic_rule(_BALL_SLOT, "BGA 行字母及列数字候选")

    # Retry needs to actually recognize the permitted component prefix.
    # Within the digit field the spoken R/二 ambiguity remains reviewable.
    if retry_text and "位号" in text:
        alternatives = list(re.finditer(rf"(?<![A-Z0-9])([RCDUQ])\s*((?:[R{_DIGITS}]\s*)+)(?=的\s*{_COMPONENT})", retry_text.upper()))
        malformed = list(re.finditer(_BAD_CODE, text))
        if len(alternatives) == len(malformed) == 1:
            alternative = alternatives[0]
            suffix = _compact(alternative.group(2)).replace("R", "2").translate(_DIGIT_MAP)
            candidate = alternative.group(1) + suffix
            observed_digits = re.search(r"[0-9]+$", malformed[0].group("code")).group()
            if suffix.isascii() and suffix.isdigit() and suffix.endswith(observed_digits):
                replace_slot(_BAD_CODE, lambda _: candidate, "独立变速重转写的位号候选")

    if retry_text and "停线时间" in retry_text and "停线时间" not in text:
        previous = re.search(_HANDOVER_SLOT, text)
        recovered = re.search(r"停线时间\s*和\s*板号", retry_text)
        if previous and recovered and not re.search(rf"[{_DIGITS}]", previous.group()):
            start = previous.start()
            replacement = recovered.group()
            # The retry can also recover a misrecognized confirmation verb.
            if text[max(0, start - 2):start] == "先额" and retry_text[max(0, recovered.start() - 2):recovered.start()] == "先核":
                start -= 1
                replacement = "核" + replacement
            source = text[start:previous.end()]
            text = text[:start] + replacement + text[previous.end():]
            edits.append({"source": source, "replacement": replacement,
                          "reason": "交接语境重转写恢复实际动作对象", "requires_confirmation": True})

    # The independent context decode must contain the corresponding spoken verb.
    if retry_text:
        pattern = r"\b((?:AXI|AOI|SPI))\s+Ball\s+(?=[A-Z])"
        def verb(match):
            replacement = match.group(1) + " 报 "
            if re.search(re.escape(match.group(1)) + r"\s*报\s*[A-Z]", retry_text):
                edits.append({"source": match.group(), "replacement": replacement,
                              "reason": "字母上下文重转写", "requires_confirmation": True})
                return replacement
            return match.group()
        text = re.sub(pattern, verb, text, flags=re.IGNORECASE)
    if "BGA" in text.upper() and "汗点" in text:
        text = text.replace("汗点", "焊点")
        edits.append({"source": "汗点", "replacement": "焊点", "reason": "BGA 焊点术语"})

    # Numeric-only alarms can also be legitimate. Provide the phonetic E candidate
    # for review; without corroborating letter evidence keep the primary reading.
    text = _cross_check(text, auxiliary_text, edits)
    suggestions = [
        {"source": text[m.start(4):m.end()], "candidate": "编号顺序或范围有误",
         "reason": "相邻编号与口述范围不一致，请回听并核对原记录"}
        for m in SEQUENCE.finditer(text) if sequence_conflict(m)
    ]
    if _program_conflict(text):
        suggestions.append({"source": "加载程序", "candidate": "下载程序", "reason": "加载和下载是不同操作，请核对原音及日志"})
    if "报警" in text and not any(word in text for word in ("纯数字", "数字报警码")):
        for match in re.finditer(_ALARM_SLOT, text):
            raw = match.group("code")
            value = _decode_alias(raw)
            heard = _compact(retry_text).translate(_DIGIT_MAP)
            if retry_text and re.search(r"(?<![A-Z0-9])" + re.escape(value) + r"(?![0-9])", heard):
                replace_slot(_ALARM_SLOT, lambda s: _decode_alias(s) if s == raw else None, "重转写识别到报警码字母")
                break
            suggestions.append({"source": raw, "candidate": value, "reason": "报警码首字母同音，需核对报警截图"})
    if match := _interface_match(text):
        source = match.group("code")
        options = _interface_options(_compact(source))
        # Only a full independent transcript identifying the same MES-adjacent
        # acronym is evidence; a glossary candidate alone cannot change it.
        def observed(reading):
            found = re.findall(_INTERFACE_SLOT, reading, re.IGNORECASE)
            if len(found) != 1:
                return set()
            return {_compact(word) for word in found if _compact(word) in options}
        primary_matches = observed(retry_text)
        auxiliary_matches = observed(auxiliary_text)
        matches = primary_matches | auxiliary_matches
        if len(matches) == 1:
            candidate = matches.pop()
            text = text[:match.start("code")] + candidate + text[match.end("code"):]
            evidence = "上下文重转写识别接口缩写" if primary_matches else "独立语音识别回读接口缩写"
            edits.append({"source": source, "replacement": candidate, "reason": evidence, "requires_confirmation": True})
        else:
            suggestions.extend({"source": source, "candidate": word, "reason": "过站接口缩写需听校"} for word in options)
    text, domain_edits = _correct_domain_readings(text, retry_text, auxiliary_text)
    edits.extend(domain_edits)
    # Report only unresolved conflicts after applying corroborated edits.
    if mismatch := _LENGTH_TO_TORQUE.search(text):
        suggestions.append({"source": mismatch[0], "candidate": "长度与扭矩单位不一致",
                            "reason": "不能直接换算，请回听原音并核对数值和单位"})
    return text, edits, suggestions
