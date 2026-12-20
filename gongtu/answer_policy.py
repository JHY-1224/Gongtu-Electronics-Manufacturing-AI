"""Short, complete answers for interactive engineering questions."""

import re

BRIEF = (
    "第一句直接回答问题。通常用一至三句中文说清结论、依据和必要的下一步，"
    "多个子问逐项答全，保留关键对象、数值、单位和限制条件。"
    "缺证据就说明缺什么，不虚构现场事实。除非明确要求，不写标题、背景、示例、表格或追问。答完即停。"
)


def brief_system(system: str) -> str:
    return system.rstrip() + "\n" + BRIEF


_NUMERALS = r"[0-9零〇一二两三四五六七八九十]"
_SPOKEN_TIME = re.compile(
    rf"{_NUMERALS}+点(?:{_NUMERALS}+(?!{_NUMERALS})|半)"
    r"(?!\s*(?:伏|安|欧|毫|千|微|纳|兆|米|克|秒|度|摄氏|瓦|帕|赫|分贝|[%％℃°ΩA-Za-z]))"
)
_TIME_CUE = re.compile(r"点(?:半|[0-9零〇一二两三四五六七八九十]+分(?!贝))|时刻|时间|凌晨|早上|上午|中午|下午|晚上|昨晚")
_DURATION_QUESTION = re.compile(r"(?:多少|几)\s*(?:个)?(?:秒|分钟|小时|钟头)|多久|多长时间|时长|相隔多长")


_SHORT_OUTPUT = re.compile(
    r"只(?:要|需)?(?:说|写|给|报|列|答|输出|告诉)|拟.{0,12}标题|写一(?:句|条)|念一遍|"
    r"(?:只看|单看|仅考虑)(?:数量|读数|数值|尺寸)|哪[个颗件块台].{0,16}哪[个颗件块台].{0,4}(?:没|未)"
)
_REVERSE = re.compile(r"从晚到早|由晚到早|从后往前|由后往前|倒序|逆序|从新到旧")
_JUDGMENT = re.compile(r"(?:可以|能|可否|应该|算|有没有|要不要)[^，。？!?]{0,24}(?:吗|么|呢|要求|关系)[？?。]?$")
_QUANTITY = re.compile(r"(?:多少|几个|几块|几件|几号|几张|几次)[^，。？!?]{0,8}[？?。]?$")
_SIGNATURE = re.compile(r"签[字名核]|签了|签栏|补签|待核实|未签|没签|栏空")
_TITLE = re.compile(r"(?:拟|起|取|写)(?:一?个)?(?:简短的?)?[^，。？！\n]{0,8}标题[。？！?!]?$")


def binding_history(text: str) -> bool:
    return bool(re.search(r"追溯|历史", text) and re.search(r"条码|标签|绑定|改绑|解绑", text))


def voice_scope(transcript: str) -> str:
    """Apply the same task and evidence constraints to both passes."""
    checks = []
    if re.search(r"近|旁|边|附近|周围", transcript) and re.search(r"一句.*描述|缺陷描述|外观描述", transcript):
        checks.append("用完整的一句话保留原有相对位置和参照物，明确是附近还是物体本身。不要把位置拆成孤立关键词。")
    if re.search(r"只说|只写|只列", transcript) and re.search(r"差别|差异|不同", transcript):
        checks.append("仅写所问的不同项，删除共同点和解释。")
    if re.search(r"缺料|缺货|没货", transcript) and re.search(r"仓库|库存|盘点", transcript):
        checks.append("设备报警只表明设备端情况，仓库结存需核对库存记录或实物盘点，不能用报警记录代替库存。")
    if re.search(r"清洗|清空|清理|维修", transcript) and re.search(r"断言|断定|推断|证明", transcript):
        checks.append("判断先前状态只查变化前同一对象的直接记录。不能推断其他记录不存在，不能使用下游其他对象的检测结果证明。")
    if _REVERSE.search(transcript) and "发现" in transcript:
        checks.append("保留‘发现’这一事件和它的对象，发现异常的时间不同于异常发生时间。")
    if _SHORT_OUTPUT.search(transcript):
        checks.append("严格按限定格式只给所求内容，直接写成品，省去前言、建议、待办和追问。")
        if re.search(r"多[出了]|少[了的]|差额|差几|相差", transcript):
            checks.append("比较数量时先按同一对象相减，只输出一句‘谁比谁多或少了多少个什么’。"
                          "明确差额、量词与对象，禁止只列两边的原始数量。")
    if _REVERSE.search(transcript):
        checks.append("已给出事件先后关系时，直接列出逆序结果，最晚的排在第一位，最早的排在最后一位。不要复述正序或让用户自己排序。")
    if _JUDGMENT.search(transcript):
        checks.append("仅回答所问判断和理由。证据不足时指出一项直接相关的核实方法，优先查原始记录。"
                      "不要增写假设的公司制度、未提到的字段、生产操作、变更或维修方案。限两句话。")
    elif _QUANTITY.search(transcript):
        checks.append("只答所求数量、单位和必要的计算依据，明确差异方向。不要追加操作建议、追问或修改记录的要求。")
    if re.search(r"哪[个颗件块台一]|念一遍|复述", transcript) and not re.search(r"怎么|如何|下一步|提醒|还要", transcript):
        checks.append("按所问直接列明对象与状态。未做过的动作不代表接下来应该做，不要追加操作要求或让用户复述。")
    if _SIGNATURE.search(transcript):
        checks.append("签名只能证明对应栏的记录状态。执行情况不明时写待核实，先查实际执行证据，不能要求补签或补填完成。")
    if binding_history(transcript):
        checks.append("区分追溯历史和当前有效状态。保留旧记录及变更过程供追溯，失效的关系不再作为当前有效关系。"
                      "只说应如何保留，不能声称系统已经保存。其他业务的参考条款不能作为变更依据。"
                      "不添加原文未提供的位号、时间或其他登记字段。")
    if re.search(r"清洗|清空|清理|清除|重置|覆盖", transcript) and re.search(r"还原|证明|反推|推断", transcript):
        checks.append("区分改变前和改变后的证据。后来的残留物或影像不能还原此前的具体状态，"
                      "要找变化前同一对象的直接记录。删除草稿中未经提供的设备机制、去除程度或间接推定。")
    if re.search(r"标识|标签|印着|写着", transcript) and re.search(r"发给|发料|领用|投产|上线", transcript):
        checks.append("若物料标识互相矛盾，明确核实前暂停发放或使用，核实冲突的来源，不能凭任一标签认定实际成分。")
    if re.search(r"遮挡|挡住|遮住|看不[到清]|不可见|看不见|未检查", transcript):
        checks.append("不可见区域只能记为无法判读，既不能判为缺陷也不能判为通过。询问能否通过时，说明需恢复可见性后补检。")
    if re.search(r"照片|图像|画面|图片", transcript) and re.search(r"盖住|遮住|挡住|遮挡|遮蔽", transcript):
        checks.append("只根据图像可见性回答。被遮住的部分无法判读，判断需补充可清楚看到该处的图像或复检。"
                      "不推测电气性能、检测数据或记录是否存在，不指定拆卸、去胶、返修或其他处理工艺。")
    if re.search(r"范围[内里]|区间[内里]|在范围|在区间", transcript):
        checks.append("有明确范围和同单位实测值时，比较上下界并保留测点的范围结论，不用待确认替代。端点是否包含不明确时说明条件。")
    if re.search(r"没找到|没给|没有|不清楚|缺少|未提供", transcript) and re.search(r"限值|判定区间|合格范围|规格上下限", transcript):
        checks.append("如果缺少判定边界，核实动作应明确查适用的规格标准或程序限值。单凭测量基准值不能替代判定边界。")
    if re.search(r"尾码|编号|条码|编码|序列号", transcript) and re.search(r"前导零|几个零|保留.*零|原样抄", transcript):
        checks.append("把标识当作字符串。只按字符位置说明前导零和原样写法，不推断物品数量差异。")
    if re.search(r"不超过|不高于|不低于|不少于|至多|至少", transcript) and _JUDGMENT.search(transcript):
        checks.append("明确的非严格不等式包含等号。直接回答本项是否越过边界，禁止把明确的边界改成需要再次确认。")
    if re.search(r"校验失败|验证失败|校验未通过", transcript):
        checks.append("失败的是验证步骤。仅凭验证未通过不能判定具体哪一步出错，也不能声称写入内容必然错误；应以重新验证的结果为准。")
    return "".join("\n" + check for check in checks)


def _focused_review(text: str) -> str:
    if re.search(r"按更正后|以更正后|按纠正后|以最后.{0,4}为准", text) and re.search(r"写|复述|记录", text):
        return "找出说话人最后明确更正的事实，直接写成一句记录。删除被撤回的旧说法，不并列，不提更正过程，不增加原因。"
    if re.search(r"一句|简短|一行", text) and re.search(r"报修摘要|故障摘要|异常摘要|维修摘要", text):
        return "用一句陈述句给出可直接填写的摘要，只含原话中的设备、位置或编号、观察到的正常和异常现象。去掉请字句、指令和后续处理。"
    if re.search(r"从最后.{0,8}往前|由最后.{0,8}向前", text) and not re.search(r"排查|检索|建议|怎么查", text):
        return "按发生时间倒序只列出现象，用顿号分隔。不要写先后标签、排查步骤、建议或指令。"
    if re.search(r"只(?:念|说|报|读|列)(?:出)?颜色", text) and re.search(r"左.{0,2}右|右.{0,2}左|上下|下上", text):
        return "分别读清给定的方向和要求的方向。方向相反时将原列表逐个反转，方向相同时保持顺序。只输出要求顺序下的颜色名称，用顿号分隔，去掉物品、方位和指令。"
    if re.search(r"相机|镜头|画面", text) and re.search(r"先查|优先检查|优先排查", text):
        return "只说优先排查的成像环节和一项验证办法。根据重复现象提出排查优先级，不能排除任何未经核实的来源，不能断言具体部件故障。"
    if re.search(r"卡住|卡顿|死机|冻结|无响应", text) and re.search(r"证明|断定|代表|说明", text):
        return "区分界面显示、后台记录和真实状态。画面停顿不等于已丢数据，也不能证明设备状态。用可能性说明证据限制，建议核对独立来源。"
    if re.search(r"设定温度|目标温度|温度设定值", text) and re.search(r"实测|测量结果", text):
        return "区分设定值与实际测量。回答所问判断，复述需要实测的部件，核对该部件本身的测量结果。不要改用其他对象的数据，不推荐操作工艺。"
    if re.search(r"位号|编码|编号|料号|序列号", text) and re.search(r"什么区别|有何区别|有什么不同", text):
        return "只解释两个标识分别用来定位或识别什么。保留两个术语，指明各自标识的对象，不要断言它们有无对应关系。"
    return ""


def voice_revision_request(transcript: str) -> str:
    """Ask for a final comparison of a spoken-answer draft with the transcript."""
    # For constrained requests, return the deliverable itself. A generic
    # handover review can turn a correction or sequencing request into a task.
    directive = _focused_review(transcript)
    if directive:
        return directive + "\n只输出简短成品。\n语音稿原文\n" + transcript
    if re.search(r"只(?:说|写|列|给出)(?:执行)?(?:日期|时间|时刻)(?:的)?(?:不同|差异|差别)[。？！?!]?$", transcript):
        return ("按原话顺序仅输出两个日期或时刻，用顿号分隔。禁止输出标题、字段名、相同项或建议。"
                f"\n语音稿原文\n{transcript}")
    if _TITLE.search(transcript):
        return (
            "只输出一行标题正文，保留给出的标识和现象。删除草稿里的请求、引号、标题前缀、办理指令和解释，"
            "不要复述拟标题的要求，也不要推断原因或维修动作。"
            f"\n语音稿原文\n{transcript}"
        )
    if _SIGNATURE.search(transcript) and _JUDGMENT.search(transcript) and not _SHORT_OUTPUT.search(transcript):
        return (
            "根据原话只回答所问状态能否成立，并说明依据。核实动作只说需要查哪项实际执行证据。"
            "删除草稿中任何要求补录签名、补填、改写或代办的语句。保留已签和未签的区别，不能推断未签就没做。"
            f"\n语音稿原文\n{transcript}{voice_scope(transcript)}"
        )
    if (_SHORT_OUTPUT.search(transcript) or (re.search(r"按.{0,12}顺序复述", transcript) and not re.search(r"再查|然后查|并且", transcript))) or (
        _REVERSE.search(transcript) and "先" in transcript and not re.search(r"查|调取|检索", transcript)
    ):
        return (
            "只校订草稿中的事实错误、缺项和多余内容。保留正确的简短结论原句，逐项满足原话限定。"
            "差异只写差额和对象。排序只写排好序的项目，用顿号分隔。不要添加执行声明、核对要求或解释。"
            f"\n语音稿原文\n{transcript}{voice_scope(transcript)}"
        )
    image_review = ""
    if any(term in transcript for term in ("反光", "曝光", "阴影", "眩光")) and any(
        term in transcript for term in ("复判", "待核", "疑似", "报警")
    ):
        image_review = (
            "\n成像干扰只是一条待核线索。写成‘设备报某缺陷，成像干扰待排除，登记待复判’，"
            "保留原缺陷名称和位号。删掉‘误判、误报、已排除’等确认结论，不能把疑点写成复判结果。"
        )
    source_checks = []
    if "最新" in transcript and any(word in transcript for word in ("签核", "审批", "签审")):
        source_checks.append(
            "原话要求查最新签核或审批时，保留‘查最新的记录并核对适用版本’。"
            "除非原话指定查某个版本，不得把任一份文件显示的版本设为查询条件。"
        )
    if "首件" in transcript and any(word in transcript for word in ("混", "分开", "隔离")):
        source_checks.append(
            "涉及首件标识与其他工单分开时，用肯定式写清动作，例如‘首件号与上一单分开，避免混用’。"
            "不要把原话里的‘别混’改成‘别隔离’，也不要省略要分开的对象。"
        )
    if "文件名" in transcript and any(word in transcript for word in ("末尾", "尾字", "后缀")):
        source_checks.append(
            "文件名末尾差一位指字符串末尾的字符不同。"
            "如果原话只要求登记或排序，答复只写登记对象、文件名差异和口述指定的排序依据，写完立即结束。"
            "即使草稿或参考卡出现验收标准、适用限值、同板位号或板号核对，"
            "只要语音原稿没有提出这些动作，就整句删除，不要换一种说法保留。"
        )
    if "标定" in transcript and any(word in transcript for word in ("重扫", "复扫", "重测")):
        source_checks.append(
            "把已经完成的标定与之后要做的重扫、重测和保存动作分别核对。"
            "原稿只说完成标定，随后说用某板重扫一次或单独存结果时，"
            "用‘请重扫一次，并单独保存结果’的待办表达。"
            "除非原稿明确说重扫或保存已经完成，否则删去草稿中这些动作前的‘已’。"
        )
    if _DURATION_QUESTION.search(transcript):
        source_checks.append(
            "问题要求计算时长。先核实起止条件是否齐全，齐全时按要求的时间单位给出时长，"
            "复算并保留草稿中正确的计算结果和单位。仅复述起止时刻或要求用户再核对不足以回答问题。"
            "缺少必要时间时明确说明缺项，不猜数值。"
        )
    elif _TIME_CUE.search(transcript) and len(_SPOKEN_TIME.findall(transcript)) >= 2:
        source_checks.append(
            "逐一核对两个时刻分别对应什么事件。时刻文字直接从下方语音原稿复述，"
            "优先保留原文的中文几点几分读法，小时、分钟及前导零一项都不得更改。"
            "原文的‘点’保留为中文时刻的‘点’，不能改成小数点，也不能把时刻写成多少分钟的时长。"
            "忽略草稿中的错误时刻，最后逐字核对两处时刻及其对应事件。"
        )
    if re.search(r"拆(?:过|封|开)|开封|未拆|没拆", transcript) and re.search(r"领错|混用|混料|拿错|区分", transcript):
        source_checks.append(
            "防止物料混用时，优先按原话中实际存在的状态差异进行标识、分区存放和领用核对。"
            "明确写出各物料的开封状态及区分方法。不要假定未提供的批号、日期可以区分它们。"
        )
    if re.search(r"恢复|消失|重现", transcript) and re.search(r"认定|确定|肯定|证明|断定", transcript):
        source_checks.append(
            "现场操作后现象变化仅说明时间关系。回答能否认定故障时，明确证据边界，"
            "所有未验证的故障部位或原因仅列为待排查项。删去草稿中‘表明某处存在异常’等定性结论。"
        )
    if re.search(r"拍照|留图|取证", transcript) and re.search(r"写成|记作|判为|定为|算作|登记为", transcript):
        source_checks.append(
            "用户在询问取证和缺陷定性之间如何选择。记录可见现象，先保留影像并核查工艺要求。"
            "证据不足时只登记待核，删除草稿中要求按某种缺陷登记或判定的动作，拍照本身也不能确认缺陷。"
        )
    if re.search(r"公差|上下各偏|允许偏差|正负|±", transcript) and re.search(r"上限|下限|越限|超差|超标", transcript):
        source_checks.append(
            "询问测量是否越限时，先确认原话是否给出了标称值、公差、实测值和可比单位。"
            "条件齐全时，复算相应界限并直接回答实测点是否越限，保留草稿中正确的判定和数值依据。"
            "禁止用‘请确认是否越限’替代结论。仅在必要数据缺失时说明还缺什么。"
        )
    if "待办" in transcript and "复判" in transcript and re.search(r"\b[A-Z]+[0-9]+\b", transcript, re.ASCII):
        source_checks.append(
            "在分列检测复判和报告待办时，字母加数字的器件位号按原文直接对应检测对象。"
            "例如‘某位号的 AXI 复判’中的位号是器件位置标识；"
            "不要给它增加‘系统、软件、设备’等类别。各待办按各自板号登记，未经提供的板号保持待核。"
        )
    if any(word in transcript for word in ("记录", "坐标", "图纸", "日志", "报告", "数据")) and re.search(r"调(?:一?下|出来|取|出)", transcript):
        source_checks.append(
            "口述要求把坐标、记录、日志或图纸调一下时，‘调’是调取相关资料供核查。"
            "完整列出要调取的资料，除非原话明确要求实际调整设备参数或修改记录，禁止把查阅改写为调整、更新或执行操作。"
        )
    if re.search(r"(?:分别|各自|单独)(?:记(?:录|下)?|登记)", transcript):
        source_checks.append(
            "分别或单独记录的要求应逐项保留各对象和记录动作。"
            "只在原话明确已经记录时复述完成状态，裸动词表达的要求写成‘请分别记录’。"
        )
    if transcript.count("时间") >= 2 and any(word in transcript for word in ("更换", "换", "低值", "高值", "异常", "报警")):
        source_checks.append(
            "要求关联两个事件的时间时，先复述原话中的前置事件、异常现象及明确次数，"
            "再写清需要核对的是哪两个事件的时间。不得省略异常背景或擅自认定因果关系。"
        )
    if re.search(r"查|调取|检索", transcript) and re.search(r"按[^。！？；\n]{0,32}(?:时间|时序|顺序)[^。！？；\n]{0,8}(?:排|排序|整理)", transcript):
        source_checks.append(
            "口述要求查询多份记录或版本后排序时，必须列全查询对象并保留原话指定的排序依据，"
            "尤其区分实际生效时间、录入时间和导出时间。即使缺少原始记录无法代办查询，仍保留查询及排序两项待办。"
        )
    source_review = "".join("\n" + check for check in source_checks)
    return (
        "上面的回答是待核对的草稿。现在逐句对照下面的语音稿，重写为可立即播报的一至三句。"
        "保留口述中的工序、器件类别、位号、位置、读数单位、数量、动作状态和先后次序，"
        "尤其恢复草稿漏掉的现场交接细节和已明确要求的动作。"
        "口述中的‘先、请、需、待’表示待办，请用‘请’或‘需’写这些动作；"
        "草稿里的‘已核对、已记录、已执行、已上传’不能证明任何事情已做过。"
        "题面说实际发生过的事情可以复述，题面没有给出的阈值、根因或合格结论应删掉。"
        "能查看、能打开只表示可用，不能写成已查看或已打开。设备初判或反光疑点待复判时，"
        "不要定性为误报。口误或记录更正只更正记录，不表示设备或工件已修正。"
        "口述明确给出记录到几位小数时，除读数外还要写出这一精度。"
        "需要判定但没有适用限值时，保留实测值并说明判定待核。"
        "核对是内部步骤。删掉模板化的核对转写、追问和多余待办，不假设原话有未提及的字段或动作。"
        "只输出最终答复，不解释核对过程。\n\n"
        f"语音稿原文\n{transcript}"
        f"{image_review}{source_review}{voice_scope(transcript)}"
    )
