"""PCBA speech context and conservative machine-transcript terminology normalization."""

import hashlib
import re

ABBREVIATIONS = (
    "PCB", "PCBA", "SMT", "SPI", "AOI", "AXI", "BGA", "ICT", "FCT", "MES", "QMS", "BOM", "DNP",
)
TERMS = (
    "锡膏", "焊膏", "刮刀", "回位", "钢网", "锡膏体积", "锡膏高度", "焊膏面积",
    "首件图", "首件照片", "首件号", "封装图", "丝印", "来料方向", "板型",
    "飞达", "飞达站位", "料带", "吸嘴", "链速值", "配方单", "进炉时间", "导出时间",
    "焊点", "少锡", "侧光", "板边", "反光", "轮廓图", "复测", "复检", "复判", "待复判",
    "球位", "切片", "投影", "斜角图", "桥连", "引脚", "翘起", "位号", "夹具", "治具",
    "空载校验", "确认帧", "测试针", "测试点", "通信超时", "待机电流", "吸取异常",
    "板号", "板码", "拼板码", "拼板位", "小板位", "元件位号", "前导零",
    "停线时间", "留置", "过站补传", "消息编号", "去重", "缺陷单", "工位日志", "补证",
    "微米", "百分比", "千欧", "毫安",
)

DOMAIN_RULES = (
    "电子制造PCBA产线中文语音。逐字记录实际听到的话，不回答问题、不补充未说出的信息。"
    "专业英文缩写按字母转写。器件位号通常是 R、C、U、D、Q 等字母加数字，测试点常用 TP，"
    "设备报警码可用 E 加数字。仅记录音频实际出现的字母、数字及顺序。"
    "保留时刻的几点几分、前导零、小数、符号、单位、否定、轮次和待办状态，按实际停顿断句。"
)

PROCESS_VOCABULARY = (
    "车间语音，逐字按实际听到的内容记录。"
    "工位设备和材料：电阻表、电源、拨码开关、焊锡丝、钢网、炉温曲线、贴片机、供料器、原始日志、扭矩扳手、扭力记录、扭矩单位、牛毫米、牛厘米、牛米、摄氏度。"
    "包装物料：螺丝袋、物料袋、料带、卷盘、装箱单、内袋码、外箱码、箱签、称重、无铅、含铅。"
    "生产检测：针脚编号、小板、露铜、上端、下端、拍近照、拍照、点胶、核实之前、复检、疑似划伤、只数、贴标、板边、电子元件、图纸标注、扫码、下载程序、校验。"
    "保留完整的跨日、凌晨、时分信息。"
)
WORKSHOP_TERMS = (
    "生产现场口述，按原话写，不作答。相关词汇有焊盘、阻焊层、焊点、铜箔、标称厚度、"
    "元件清单、物料编码、首件、首件检验、排针、线束、贴片机、机台、转料、旧件、新件、"
    "扫码枪、通道编号、料带、点胶、万用表、兆欧、微安、扭力、牛毫米。"
    "按音频逐个写清编号和小数点后的数字，保留相邻重复的数字，不猜测。"
)
PROCESS_CONTEXT = PROCESS_VOCABULARY + " " + DOMAIN_RULES + " 专业术语：" + ", ".join(ABBREVIATIONS + TERMS)
ASR_CONTEXT = WORKSHOP_TERMS + " " + PROCESS_CONTEXT
ASR_CONTEXT_SHA256 = hashlib.sha256(ASR_CONTEXT.encode()).hexdigest()

_RULES = (
    (r"(?<=刮刀)回味", "回位", ()),
    (r"手[建件见]图", "首件图", ("印刷", "拼板")),
    (r"手[建件见]照片", "首件照片", ("封装图",)),
    (r"白料方向", "来料方向", ("封装图",)),
    (r"受件号", "首件号", ("飞达", "AOI")),
    (r"锡膏体[，,、\s]*及", "锡膏体积", ("SPI",)),
    (r"([A-Z]+\s*[0-9零一二三四五六七八九十]+\s*的\s*[0-9零一二三四五六七八九十]+)角(?=\s*锡膏)", r"\1脚", ("SPI",)),
    (r"空在校验", "空载校验", ("夹具",)),
    (r"(?<=夹具后)不上(?=[，,]?\s*多(?:了|出))", "图上", ("亮线", "焊点")),
    (r"确认针(?=[，,。；]|$)", "确认帧", ("FCT", "收到")),
    (r"(?<=测试针)[盒合](?=板上)", "和", ("测试点",)),
    (r"DOI(?=\s*外观)", "AOI", ("AXI",)),
    (r"附件(?=\s*(?:再|补)?拍)", "复检", ("焊点",)),
    (r"查[的得]盗版号", "查得到板号", ("MES", "拼板码")),
    (r"板号(?=缺陷单)", "板号，", ("MES", "拼板码")),
    (r"小半位", "小板位", ("拼板码",)),
    (r"图影里", "投影里", ("透视",)),
    (r"防[Nn][相像向]|方恩相", "方向", ("透视",)),
    (r"(第[二2]次通过)\s*(两轮测试)[，,]\s*(结果)", r"\1。\2\3", ("FCT", "第一次")),
)


def normalize_terms(text):
    """Return the editable machine transcript and transparent replacements."""
    corrections = []
    for pattern, replacement, required in _RULES:
        if not all(word.casefold() in text.casefold() for word in required):
            continue

        def replace(match):
            revised = match.expand(replacement)
            if match.group(0) != revised:
                corrections.append({"source": match.group(0), "replacement": revised})
            return revised

        text = re.sub(pattern, replace, text, flags=re.IGNORECASE)
    return text, corrections
