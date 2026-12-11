"""Board-level process metrics and reviewed specification windows."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, model_validator

from ..contracts import Contract, EventTime, Identity, Remark
from ..mock.fixtures import DEMO
from ..workflow import Conflict
from .decision_math import DECISION_VERSION, correlation, distribution, individuals_chart, number, rate, scalar, source_ref
from .equipment import Number
from .operations_api import reflow_summary
from .queue import encoded
from .security import audit, utcnow
from .source_adapters import utc
from .traceability import STAGES, fields

PROCESS_STAGES = ("PRINT", "SPI", "PLACE", "REFLOW", "AOI", "AXI", "ICT", "FCT")
DETECTION_STAGES = ("SPI", "AOI", "AXI", "ICT", "FCT")
ProcessStage = Literal["PRINT", "SPI", "PLACE", "REFLOW", "AOI", "AXI", "ICT", "FCT"]
WINDOW_KEYS = ("model_id", "step", "equipment_id", "recipe_revision", "feature", "unit")
PAGE_SIZE = 25
MAX_PRODUCTS = 1000


class TimeRange(Contract):
    since: EventTime
    until: EventTime

    @model_validator(mode="after")
    def bounds(self):
        if self.until <= self.since or self.until - self.since > timedelta(days=31):
            raise ValueError("分析时间窗须为正向且不超过 31 天")
        return self


class ProcessQuery(TimeRange):
    work_order: Identity | None = None
    batch: Identity | None = None
    sn: Identity | None = None
    board_id: Identity | None = None
    stage: ProcessStage | None = None
    compare_work_order: Identity | None = None
    compare_batch: Identity | None = None

    @model_validator(mode="after")
    def scope(self):
        if not any((self.work_order, self.batch, self.sn, self.board_id)):
            raise ValueError("请提供工单、批次、SN 或板号")
        if self.compare_work_order and (not self.work_order or self.sn or self.board_id or self.batch or
                                        self.compare_work_order == self.work_order):
            raise ValueError("比较时请填写两个不同工单")
        if self.compare_batch and (not self.batch or self.sn or self.board_id or self.work_order or
                                   self.compare_work_order or self.compare_batch == self.batch):
            raise ValueError("批次比较需要两个不同批次，且不与工单或单板条件混用")
        return self


class ProcessWindow(Contract):
    model_id: Identity
    step: ProcessStage
    equipment_id: Identity
    recipe_revision: Identity
    feature: Identity
    unit: Identity
    lower: Number | None = None
    upper: Number | None = None
    expected_revision: int = Field(ge=0, strict=True)
    effective_from: EventTime
    spec_document_id: Identity
    spec_version: int = Field(ge=1, strict=True)
    spec_locator: Identity
    environment: Literal["demo", "production"]
    review_reason: Remark
    capability_basis: Remark | None = None
    max_interval_s: Number | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.lower is None and self.upper is None:
            raise ValueError("至少指定一个规格限")
        if self.lower is not None and self.upper is not None and self.lower >= self.upper:
            raise ValueError("规格下限必须小于上限")
        return self


def board_link(trace):
    item = fields(trace["product"])
    return {key: item[key] for key in ("sn", "board_id", "work_order", "model_id", "line_id", "batch")}


def judgment(items):
    states = {fields(row)["machine_result"] for row in items}
    if "fail" in states:
        return "fail"
    return "pass" if states == {"pass"} else "unknown"


def passes(trace, stage):
    """Use the authoritative stage passage id to group multiple views and locations."""
    events = sorted((event for event in trace["events"] if fields(event)["step"] == stage),
                    key=lambda event: event["event_time"])
    by_event = defaultdict(list)
    for row in trace["inspections"]:
        if fields(row)["stage"] == stage:
            by_event[fields(row)["process_event_id"]].append(row)
    if not events:
        return "unknown", "unknown", [], 0
    first = events[0]
    last = events[-1]
    first_records = by_event[fields(first)["process_event_id"]]
    if len(events) > 1 and events[1]["event_time"] == first["event_time"]:
        first_result, first_records = "unknown", []
    else:
        first_result = judgment(first_records)
    last_result = ("unknown" if len(events) > 1 and events[-2]["event_time"] == last["event_time"]
                   else judgment(by_event[fields(last)["process_event_id"]]))
    return first_result, last_result, first_records, max(0, len(events) - 1)


def overall(states):
    if "fail" in states:
        return "fail"
    return "pass" if states and all(state == "pass" for state in states) else "unknown"


def tally(states):
    count = Counter(states)
    return rate(count["pass"], count["pass"] + count["fail"], count["unknown"]) | {"failed": count["fail"]}


def window_key(identity):
    return hashlib.sha256(encoded(identity).encode()).hexdigest()


def verified_capability(points, chart, review):
    missing = []
    values = [point["value"] for point in points]
    if not review or not review["body"].get("capability_basis"):
        missing.append("缺少经审核的独立抽样和受控条件记录")
    if len(values) < 50 or None in values or len({point["board_id"] for point in points}) != len(values):
        missing.append("需至少 50 块独立单板各一项有效测量")
    if (chart["status"] != "exploratory" or chart["outside_i"] or chart["outside_mr"] or
            chart["pairs"] != len(values) - 1):
        missing.append("个体图或移动极差尚不足以支持该组受控测量")
    if not review or any(review["body"][bound] is None for bound in ("lower", "upper")):
        missing.append("需同一修订的双侧工艺规格")
    if missing:
        return {"status": "withheld", "reasons": missing}

    from scipy.stats import shapiro

    p_value = float(shapiro([float(value) for value in values]).pvalue)
    if p_value < 0.05:
        return {"status": "withheld", "reasons": ["正态性筛查未通过"], "shapiro_p": p_value}
    center = chart["center"]
    sigma = chart["within_sigma"]
    low, high = (float(review["body"][name]) for name in ("lower", "upper"))
    return {"status": "calculated", "cp": (high - low) / (6 * sigma),
            "cpk": min(high - center, center - low) / (3 * sigma), "shapiro_p": p_value,
            "window_revision": review["revision"]}


class ProcessAnalysis:
    def __init__(self, traces, knowledge, demo_rules):
        self.traces, self.knowledge, self.demo_rules = traces, knowledge, demo_rules
        self.store = traces.sources.store

    def approve_window(self, actor, body):
        identity = body.model_dump(include=set(WINDOW_KEYS) | {"environment"})
        scope = window_key(identity)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            document = self.knowledge._document(db, body.spec_document_id)
            row = self.knowledge._version(db, body.spec_document_id, body.spec_version)
            self.knowledge._visible_version(actor, document, row)
            metadata = json.loads(row["metadata"])
            if (row["state"] != "published" or row["approved_by"] is None or
                    metadata.get("kind") not in {"document", "inspection_report"} or
                    metadata.get("process_ref") != body.step or metadata.get("device_ref") != body.equipment_id or
                    metadata.get("product_model") != body.model_id or metadata.get("recipe_revision") != body.recipe_revision):
                raise Conflict("规格须引用已审核且绑定相同产品、工序、设备及配方的发布文档")
            if not db.execute("SELECT 1 FROM knowledge_chunks WHERE document_id=? AND version=? AND locator=?",
                              (body.spec_document_id, body.spec_version, body.spec_locator)).fetchone():
                raise Conflict("找不到规格文档中的指定原文位置")
            # Demo assets are already typed and namespaced by the upstream contract.
            if body.environment == "demo":
                if (not db.execute(
                        "SELECT 1 FROM source_records WHERE source='mes' AND resource='models' AND record_id=?",
                        (body.model_id,),
                    ).fetchone() or not db.execute(
                        "SELECT 1 FROM source_records WHERE source='mes' AND resource='equipment' AND record_id=?",
                        (body.equipment_id,),
                    ).fetchone()):
                    raise Conflict("DEMO 规格需对应已同步的产品型号与工序设备")
            previous = db.execute("SELECT coalesce(max(revision),0) FROM decision_process_windows WHERE scope_key=?",
                                  (scope,)).fetchone()[0]
            if previous != body.expected_revision:
                raise Conflict("工艺规格已经更新")
            revision = previous + 1
            payload = body.model_dump(mode="json", exclude={"expected_revision"}) | {"effective_from": utc(body.effective_from)}
            db.execute("INSERT INTO decision_process_windows VALUES(?,?,?,?,?,?,?)",
                       (scope, revision, encoded(payload), body.spec_document_id, body.spec_version, actor["username"], utcnow()))
            audit(db, actor["username"], "decision.window_approved", scope,
                  {"revision": revision, "scope": identity, "knowledge": body.spec_document_id})
        return {"scope_key": scope, "revision": revision, "scope": identity}

    def windows(self, actor):
        with self.store.connect() as db:
            rows = db.execute("SELECT * FROM decision_process_windows ORDER BY created_at DESC,revision DESC LIMIT 200")
            return [dict(row) | {"body": json.loads(row["body"])} for row in rows
                    if self.window_visible(db, actor, row)]

    def window_visible(self, db, actor, row):
        doc = self.knowledge._document(db, row["knowledge_id"])
        version = self.knowledge._version(db, row["knowledge_id"], row["knowledge_version"])
        if version["state"] != "published" or doc["active_version"] != row["knowledge_version"]:
            return False
        if actor is None:
            return json.loads(version["metadata"]).get("visibility", "shared") == "shared"
        try:
            self.knowledge._visible_version(actor, doc, version)
            return True
        except KeyError:
            return False

    def rows(self, query, snapshot):
        result, number_of_pages = [], 0
        page = 1
        while True:
            data = self.traces.products(query.since, query.until, work_order=query.work_order, batch=query.batch,
                                        sn=query.sn, board_id=query.board_id, page=page, page_size=PAGE_SIZE, snapshot=snapshot)
            if data["total"] > MAX_PRODUCTS:
                raise HTTPException(422, "范围超过 1000 板，请按工单或批次缩小范围")
            result.extend(data["traces"])
            number_of_pages += 1
            if not data["has_more"]:
                break
            page += 1
        identities = [tuple(board_link(row)[key] for key in ("work_order", "sn", "board_id")) for row in result]
        counts = Counter(identities)
        ambiguous = [list(identity) for identity, count in counts.items() if count > 1]
        canonical = [row for row, identity in zip(result, identities, strict=True) if counts[identity] == 1]
        return canonical, ambiguous, number_of_pages

    def run(self, query, actor=None, *, snapshot=None, compact=False):
        if snapshot is None:
            with self.store.connect() as db:
                snapshot = self.traces.snapshot(db)
        report = self.summarize(query, actor, snapshot, compact=compact)
        comparison = None
        if query.compare_work_order:
            comparison = {"work_order": query.compare_work_order, "compare_work_order": None}
            report["comparison_grain"] = "two_independent_orders_no_pooling"
        elif query.compare_batch:
            comparison = {"batch": query.compare_batch, "compare_batch": None}
            report["comparison_grain"] = "two_independent_batches_no_pooling"
        if comparison:
            report["comparison"] = self.summarize(query.model_copy(update=comparison), actor, snapshot, compact=True)
        return report

    def summarize(self, query, actor, snapshot, *, compact):
        traces, ambiguous, pages = self.rows(query, snapshot)
        entries, initial, latest = [], defaultdict(list), defaultdict(list)
        repairs, retests = 0, []
        measurement_groups, annotations, duplicates = defaultdict(list), defaultdict(list), 0
        defect_trend, defects, agreement = defaultdict(Counter), Counter(), Counter()
        reflow_events = []
        for trace in traces:
            board = board_link(trace)
            route = fields(trace["route"])["steps"] if trace["route"] else []
            expected = [stage for stage in DETECTION_STAGES if stage in route]
            first_on_board, latest_on_board, missing = [], [], []
            for stage in expected:
                first, last, start_rows, duplicates_count = passes(trace, stage)
                initial[stage].append(first)
                latest[stage].append(last)
                first_on_board.append(first)
                latest_on_board.append(last)
                if first == "unknown":
                    missing.append(stage)
                if duplicates_count:
                    duplicates += duplicates_count
                for row in start_rows:
                    f = fields(row)
                    if stage == "AOI":
                        disposition = f.get("review")
                        machine = f["machine_result"]
                        date = row["event_time"][:10]
                        defect_trend[date]["initial_events"] += 1
                        if machine == "fail":
                            defect_trend[date]["device_alarms"] += 1
                        if disposition == "confirmed_defect":
                            defect_trend[date]["human_confirmed"] += 1
                            defects[f.get("defect") or "uncategorized"] += 1
                        agreement[(machine, disposition or "unreviewed")] += 1
                        annotations[(board["sn"], board["board_id"], f["side"], f["location"])].append((f, row))
                    if not query.stage or stage == query.stage:
                        self.add_samples(measurement_groups, row, board, stage, f.get("measurement_checks", []))
            for event in trace["events"]:
                details = fields(event)
                step = details["step"]
                if step in PROCESS_STAGES and details.get("measurements") and (not query.stage or step == query.stage):
                    self.add_samples(measurement_groups, event, board, step, details["measurements"])
            if not query.stage or query.stage == "REFLOW":
                if profile := self.reflow(trace, snapshot, actor):
                    reflow_events.append(profile)
                    if profile["status"] == "measured":
                        result = profile["result"]
                        for name, unit, measure in (("peak_temperature", "degC", "peak_c"),
                                                    ("time_above_liquidus", "s", "time_above_liquidus_s"),
                                                    ("heating_rate", "degC/s", "max_heating_c_per_s"),
                                                    ("cooling_rate", "degC/s", "max_cooling_c_per_s")):
                            key = (board["model_id"], "REFLOW", profile["equipment_id"], profile["recipe_revision"],
                                   name, unit, None, None)
                            measurement_groups[key].append({"value": number(result[measure]), "time": result["to"],
                                "board_id": board["board_id"], "sn": board["sn"], "side": None, "location": None,
                                "record": profile["pass_reference"], "max_gap_s": profile["max_sample_gap_s"]})
            repairs += bool(trace["repairs"])
            for repair in trace["repairs"]:
                attempts = sorted((row for row in trace["retests"] if fields(row)["repair_id"] == repair["source_record_id"]),
                                  key=lambda row: row["event_time"])
                terminal = {fields(item)["result"] for item in attempts if item["event_time"] == attempts[-1]["event_time"]} if attempts else set()
                retests.append(next(iter(terminal)) if len(terminal) == 1 and terminal <= {"pass", "fail"} else "unknown")
            entries.append(board | {"first_pass": overall(first_on_board), "latest_observed": overall(latest_on_board),
                                    "missing_stages": missing, "route_missing": not route,
                                    "has_inspection": bool(trace["inspections"]),
                                    "has_passage": bool(trace["events"]),
                                    "repair_count": len(trace["repairs"]), "retest_count": len(trace["retests"]),
                                    "record": source_ref(trace["product"])})
        groups, associations = [], []
        with self.store.connect() as db:
            db.execute("BEGIN")
            for key, group in sorted(measurement_groups.items(), key=lambda pair: str(pair[0])):
                measured = self.group(db, actor, key, group, compact=compact)
                groups.append(measured)
                if key[1] in {"SPI", "PRINT", "PLACE"} and key[6] and key[7] and key[4]:
                    relations = self.association(group, annotations)
                    associations.append({"scope": measured["scope"], **relations})
        reviewed_alarms = agreement[("fail", "confirmed_defect")] + agreement[("fail", "false_call")]
        by_stage = [{"stage": stage, "first_pass": tally(initial[stage]), "observed_yield": tally(latest[stage])}
                    for stage in DETECTION_STAGES if stage in initial and (not query.stage or stage == query.stage)]
        selection = query.model_dump(mode="json", exclude_none=True)
        return dict(DEMO, calculation_version=DECISION_VERSION, scope=selection, snapshot=snapshot, pages=pages,
                    population={"boards": len(entries), "any_passage": sum(row["has_passage"] for row in entries),
                                "ambiguous_identities": ambiguous, "additional_passages": duplicates,
                                "any_checked": sum(row["has_inspection"] for row in entries)},
                    boards=entries, first_pass=tally([board["first_pass"] for board in entries]),
                    observed_yield=tally([board["latest_observed"] for board in entries]), stage_yield=by_stage,
                    repaired_boards=rate(repairs, len(entries)), retest_pass=tally(retests),
                    aoi_defects=[{"category": name, "confirmed_events": n} for name, n in defects.most_common()],
                    aoi_trend=[{"utc_day": day, **counts} for day, counts in sorted(defect_trend.items())],
                    visual_review={"false_call_rate": rate(agreement[("fail", "false_call")], reviewed_alarms,
                                                            sum(n for (machine, decision), n in agreement.items() if machine == "fail"
                                                                and decision not in {"confirmed_defect", "false_call"})),
                                   "cross_tab": [{"machine": a, "human": b, "count": n} for (a,b),n in sorted(agreement.items())]},
                    parameters=groups, associations=associations, reflow=reflow_events,
                    definitions={"board_yield": "按单板已知结论为分母，阶段实际过站首次或末次独立统计",
                                 "repair_rate": "记录到同板返修的板数 / 可辨认的工单板数",
                                 "retest_yield": "按每张返修单末次有效复测计数",
                                 "causal_status": "需独立核验", "empty": "缺测与未知状态单列"})

    @staticmethod
    def add_samples(groups, row, board, step, measures):
        f = fields(row)
        if not isinstance(measures, list):
            return
        for value in measures:
            if not isinstance(value, dict):
                continue
            name, unit = value.get("feature"), value.get("unit")
            if not isinstance(name, str) or not isinstance(unit, str) or not name or not unit:
                continue
            recipe = f.get("recipe_revision")
            key = (board["model_id"], step, f["equipment_id"], recipe if isinstance(recipe,str) else None,
                   name, unit, f.get("side"), f.get("location"))
            groups[key].append({"value": number(value.get("value")), "time": row["event_time"],
                                "board_id": board["board_id"], "sn": board["sn"], "record": source_ref(row),
                                "side": f.get("side"), "location": f.get("location")})

    def group(self, db, actor, key, points, *, compact):
        scope = dict(zip(WINDOW_KEYS, key[:6], strict=True))
        scope.update(side=key[6], location=key[7])
        by_event = {(item["record"]["source"], item["record"]["resource"], item["record"]["id"]): item for item in points}
        ordered = sorted(by_event.values(), key=lambda row: (row["time"], row["board_id"], row["record"]["id"]))
        values = [row["value"] for row in ordered]
        duplicates = len(points) - len(ordered)
        ambiguous_times = len({row["time"] for row in ordered}) < len(ordered)
        chart = ({"status": "ambiguous_timestamps"} if ambiguous_times else individuals_chart(values))
        windows = []
        if scope["recipe_revision"]:
            rule_id = window_key({name: scope[name] for name in WINDOW_KEYS} | {"environment": "demo"})
            windows = [dict(row) | {"body": json.loads(row["body"])} for row in db.execute(
                "SELECT * FROM decision_process_windows WHERE scope_key=? ORDER BY revision DESC", (rule_id,),
            ) if self.window_visible(db, actor, row)]
        spans = {}
        outcomes = Counter()
        checked = []
        for item in ordered:
            matching = next((row for row in windows if row["body"]["effective_from"] <= item["time"]), None)
            result = "unavailable"
            if matching is not None:
                spans[matching["revision"]] = matching
                v = item["value"]
                low, high = (number(matching["body"][name]) for name in ("lower", "upper"))
                max_interval = number(matching["body"].get("max_interval_s"))
                if max_interval and item.get("max_gap_s") is not None and item["max_gap_s"] > float(max_interval):
                    result = "insufficient_sampling"
                elif v is not None:
                    result = "below_lower" if low is not None and v < low else "above_upper" if high is not None and v > high else "within_limits"
            outcomes[result] += 1
            checked.append(dict(item, value=scalar(item["value"]), specification_result=result,
                                window_revision=matching["revision"] if matching else None))
        spec = [{"revision": r, "lower": x["body"]["lower"], "upper": x["body"]["upper"], "environment": "demo",
                 "effective_from": x["body"]["effective_from"], "reviewer": x["reviewer"],
                 "source": {"id": x["knowledge_id"], "version": x["knowledge_version"], "locator": x["body"]["spec_locator"]}}
                for r, x in sorted(spans.items())]
        eligible = (next(iter(spans.values())) if len(spans) == 1 and not outcomes["unavailable"]
                    and not outcomes["insufficient_sampling"] else None)
        capacity = verified_capability(ordered, chart, eligible)
        if compact:
            chart = {k: v for k, v in chart.items() if k != "moving_ranges"}
        return {"scope": scope, "statistics": distribution([v for v in values if v is not None]),
                "missing": sum(v is None for v in values), "duplicates": duplicates, "spc": chart,
                "specification": spec, "window_counts": dict(outcomes), "capability": capacity,
                "trend": [] if compact else checked, "sample_references": [row["record"] for row in checked],
                "anomalies": [row for row in checked if row["specification_result"] in {"below_lower","above_upper"}]}

    @staticmethod
    def association(group, annotations):
        pairs, refs = [], []
        per_board = Counter((item["sn"], item["board_id"]) for item in group)
        for item in group:
            if item["value"] is None or per_board[(item["sn"], item["board_id"])] != 1:
                continue
            records = annotations.get((item["sn"], item["board_id"], item["side"], item["location"]), [])
            if len(records) != 1:
                continue
            outcome, record = records[0]
            if outcome.get("review") == "confirmed_defect":
                defect = 1
            elif outcome.get("review") == "false_call" or outcome["machine_result"] == "pass":
                defect = 0
            else:
                continue
            pairs.append((item["value"], Decimal(defect)))
            refs.append({"process": item["record"], "quality": source_ref(record), "outcome": defect})
        return correlation(pairs) | {"pairs": refs, "matching": "same_board_side_location_first_stage",
                                     "outcome_basis": "confirmed_defect_vs_machine_pass_or_false_call",
                                     "causal_status": "需独立核验"}

    def reflow(self, trace, snapshot, actor):
        board = board_link(trace)
        passages = [row for row in trace["events"] if fields(row)["step"] == "REFLOW"]
        if len(passages) != 1:
            return None
        passage = passages[0]
        p = fields(passage)
        following = min((row["event_time"] for row in trace["events"] if row["event_time"] > passage["event_time"]), default=None)
        if not following:
            return None
        history = self.traces.equipment(p["equipment_id"], datetime.fromisoformat(passage["event_time"]),
                                        datetime.fromisoformat(following), "BOARD_TEMP", snapshot=snapshot)
        device = history["asset"]
        if not device or any(fields(device).get(key) != p.get(key) for key in ("equipment_id","line_id","station_id")):
            return None
        samples = [row for row in history["measurements"] if all(fields(row).get(key) == p.get(key)
                   for key in ("equipment_id","board_id","sn","work_order","line_id","batch"))
                   and row["event_time"] < following and fields(row)["unit"] == "degC"]
        source = [source_ref(row) for row in samples]
        points = [{"value": fields(row)["value"], "occurred_at": row["event_time"], "event_id": row["source_record_id"],
                   "quality": fields(row)["quality_code"], "value_type": "measured"} for row in samples]
        series = {"point":{"point_id":"BOARD_TEMP","thermal_scope":"board","unit":"degC"},"samples":points,"truncated":False}
        rules = self.demo_rules
        try:
            result = reflow_summary(series, Decimal(rules["liquidus_c"]))
        except HTTPException as error:
            return {"board":board,"equipment_id":p["equipment_id"],"status":"insufficient","reason":error.detail,
                    "source":source}
        times = [datetime.fromisoformat(item["occurred_at"]) for item in points]
        max_gap = max((b - a).total_seconds() for a, b in zip(times, times[1:]))
        return dict(DEMO, board=board, equipment_id=p["equipment_id"], status="measured", result=result,
                    source=source, curve=points, pass_reference=source_ref(passage), demo_liquidus_version=rules["version"],
                    recipe_revision=p["recipe_revision"] if isinstance(p.get("recipe_revision"),str) else None,
                    max_sample_gap_s=max_gap)
