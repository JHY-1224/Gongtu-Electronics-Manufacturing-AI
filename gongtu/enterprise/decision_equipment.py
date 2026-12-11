"""Scoped diagnostic analysis on time series, equipment states and sampled waveforms."""

from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
from math import ceil
from statistics import mean
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, model_validator

from ..contracts import Contract, EventTime, Identity, Remark
from ..workflow import Conflict
from .decision_math import DECISION_VERSION, correlation, distribution, number, scalar, source_ref
from .decision_process import TimeRange
from .equipment import Number, Operations, utc_event
from .queue import encoded
from .security import audit, utcnow
from .traceability import fields

STATE_CODES = {"FAN", "MOTOR", "ALARM"}
ALARM_RANK = {"info": 1, "minor": 2, "major": 3, "critical": 4}


class EquipmentQuery(TimeRange):
    equipment_id: Identity
    registry: Literal["gateway", "ledger"] = "gateway"
    point_id: Identity | None = None
    baseline_since: EventTime | None = None
    baseline_until: EventTime | None = None
    maintenance_ref: Identity | None = None
    rolling_size: int = Field(default=3, ge=2, le=50)
    cadence_s: Number | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def baseline_bounds(self):
        if bool(self.baseline_since) != bool(self.baseline_until):
            raise ValueError("基线需要完整起止时间")
        if self.baseline_since and (
            self.baseline_since >= self.baseline_until or self.baseline_until >= self.since or
            self.baseline_until - self.baseline_since > timedelta(days=31)
        ):
            raise ValueError("基线须早于分析窗，且时长不超过 31 天")
        return self


class SignalBase(Contract):
    point_id: Identity
    source: Identity
    event_id: Identity
    occurred_at: EventTime
    received_at: EventTime
    unit: Identity
    quality: Literal["good", "uncertain", "bad"]
    source_ref: Remark

    @model_validator(mode="after")
    def receipt(self):
        if self.received_at < self.occurred_at:
            raise ValueError("来源接收时间不得早于采样时间")
        return self


class BooleanSignal(SignalBase):
    kind: Literal["boolean"]
    value: bool = Field(strict=True)


class EnumSignal(SignalBase):
    kind: Literal["enum"]
    value: Identity


class Waveform(SignalBase):
    kind: Literal["waveform"]
    sample_rate_hz: Number = Field(gt=0, le=1_000_000)
    offsets_s: list[Number] = Field(min_length=32, max_length=16384)
    samples: list[Number] = Field(min_length=32, max_length=16384)

    @model_validator(mode="after")
    def timing(self):
        if len(self.offsets_s) != len(self.samples) or self.offsets_s[0] != 0:
            raise ValueError("波形须提供从零起的逐点采样偏移")
        delta = Decimal(1) / self.sample_rate_hz
        tolerance = max(Decimal("1E-8"), delta / 1000)
        for i, offset in enumerate(self.offsets_s[1:],1):
            if offset <= self.offsets_s[i-1] or abs(offset - delta*i) > tolerance:
                raise ValueError("采样时间与采样率不一致，频谱要求无缺口的等间隔波形")
        elapsed = Decimal(str((self.received_at - self.occurred_at).total_seconds()))
        if elapsed + Decimal("0.000001") < self.offsets_s[-1]:
            raise ValueError("波形接收时间不得早于最后一个采样点")
        return self


Signal = Annotated[BooleanSignal | EnumSignal | Waveform, Field(discriminator="kind")]


def timed_signal(rows, unit):
    """One measured value per timestamp. Conflicts stay visible as a data gap."""
    counters = Counter({"missing":0,"low_quality":0,"wrong_unit":0,"duplicates":0,"timestamp_conflicts":0,"late":0,"setpoint":0})
    indexed = defaultdict(list)
    rejected = defaultdict(list)
    for row in rows:
        if row.get("late"):
            counters["late"] += 1
        raw = number(row["value"])
        if row.get("value_type", "measured") != "measured":
            counters["setpoint"] += 1
            continue
        if row["unit"] != unit:
            counters["wrong_unit"] += 1
            rejected[row["time"]].append((None, row))
            continue
        if raw is None or row["quality"] == "missing":
            counters["missing"] += 1
            raw = None
        elif row["quality"] != "good":
            counters["low_quality"] += 1
            raw = None
        indexed[row["time"]].append((raw, row))
    for time, members in rejected.items():
        indexed.setdefault(time, members)
    sequence = []
    for time, members in sorted(indexed.items()):
        unique = {value for value,row in members}
        if len(unique) == 1:
            counters["duplicates"] += len(members) - 1
            value = members[0][0]
        else:
            counters["timestamp_conflicts"] += 1
            value = None
        sequence.append({"time":time,"value":value,"sources":[row["reference"] for v,row in members]})
    return sequence, dict(counters)


def examine(sequence, window, lower, upper, cadence):
    history, consecutive = deque(maxlen=window), 0
    previous_time, previous = None, None
    result = []
    max_run, elapsed_gaps, outside = 0, 0, 0
    for item in sequence:
        time = datetime.fromisoformat(item["time"])
        elapsed = Decimal(str((time-previous_time).total_seconds())) if previous_time else None
        gap = bool(cadence and elapsed and elapsed > cadence * Decimal("1.5"))
        if gap:
            elapsed_gaps += 1
            history.clear()
            consecutive = 0
        value = item["value"]
        change = (value-previous)/elapsed if value is not None and previous is not None and elapsed and not gap else None
        condition = "outside" if value is not None and ((lower is not None and value < lower) or
                                                          (upper is not None and value > upper)) else "within"
        if value is None:
            condition = "missing"
            history.clear()
            consecutive = 0
        else:
            history.append(value)
            if lower is None and upper is None:
                condition = "no_applicable_limit"
            if condition=="outside":
                consecutive += 1
                outside += 1
                max_run = max(max_run, consecutive)
            else:
                consecutive = 0
        result.append(dict(item,value=scalar(value),limit_status=condition,rate_per_second=scalar(change),
                           rolling_mean=scalar(mean(history)) if len(history)==window else None,
                           rolling_count=len(history),sampling_gap=gap,run_length=consecutive))
        previous, previous_time = value, time
    return result, {"outside":outside,"longest_violation_run":max_run,"cadence_gaps":elapsed_gaps}


class EquipmentAnalysis:
    def __init__(self, traces, demo_rules, images, knowledge):
        self.traces, self.rules, self.images, self.knowledge = traces, demo_rules, images, knowledge
        self.store = traces.sources.store
        self.operations = Operations(self.store)

    def save_signal(self, actor, equipment, signal):
        body = signal.model_dump(mode="json") | {"occurred_at": utc_event(signal.occurred_at),
                                                "received_at": utc_event(signal.received_at)}
        digest = hashlib.sha256(encoded(body).encode()).hexdigest()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            point = self.operations._point(db, equipment, signal.point_id)
            if point.get("value_kind","continuous") != signal.kind or point["unit"] != signal.unit:
                raise Conflict("测点类型或单位与已登记定义不符")
            if signal.kind=="enum" and signal.value not in point.get("enum_values",[]):
                raise Conflict("状态未在该测点的枚举定义中")
            old=db.execute("SELECT id,equipment_id,digest FROM decision_device_signals WHERE source=? AND event_id=?",
                           (signal.source,signal.event_id)).fetchone()
            if old:
                if old["equipment_id"]!=equipment or old["digest"]!=digest:
                    raise Conflict("相同来源事件已绑定其他证据")
                return {"id":old["id"],"sha256":digest,"replayed":True}
            ident=uuid4().hex
            db.execute("INSERT INTO decision_device_signals VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (ident,equipment,signal.point_id,signal.source,signal.event_id,body["occurred_at"],
                        signal.kind,encoded(body),digest,actor["username"],utcnow()))
            audit(db,actor["username"],"decision.device_signal_recorded",ident,{"equipment_id":equipment,"kind":signal.kind})
            return {"id":ident,"sha256":digest,"replayed":False}

    def get_signal(self, equipment, ident):
        with self.store.connect() as db:
            row=db.execute("SELECT * FROM decision_device_signals WHERE id=? AND equipment_id=?",(ident,equipment)).fetchone()
            if not row:
                raise KeyError(ident)
            return dict(row) | {"body":json.loads(row["body"])}

    def spectrum(self,equipment,ident):
        import numpy as np

        row=self.get_signal(equipment,ident)
        if row["kind"]!="waveform":
            raise HTTPException(422,"仅通过已归档等间距采样波形生成频谱")
        wave=Waveform.model_validate(row["body"])
        if wave.quality!="good":
            raise HTTPException(422,"波形质量尚不足以进行频谱分析")
        values=np.asarray(wave.samples,dtype=float)
        center=values-values.mean()
        weights=np.hanning(len(values))
        amplitudes=np.abs(np.fft.rfft(center*weights))*2/weights.sum()
        if len(values)%2==0:
            amplitudes[-1]/=2
        amplitudes[0]/=2
        freq=np.fft.rfftfreq(len(values),d=1/float(wave.sample_rate_hz))
        bins=range(1,len(freq))
        peaks=sorted((i for i in bins if amplitudes[i]>0 and amplitudes[i]>=amplitudes[i-1]
                      and (i==len(freq)-1 or amplitudes[i]>=amplitudes[i+1])),
                     key=lambda i:-amplitudes[i])[:8]
        bucket=max(1,ceil(len(freq)/512))
        display=[i+int(np.argmax(amplitudes[i:i+bucket])) for i in range(0,len(freq),bucket)]
        def bin_values(indices):
            return [{"frequency_hz":float(freq[i]),"amplitude":float(amplitudes[i])} for i in indices]
        return {"calculation_version":DECISION_VERSION,"equipment_id":equipment,"point_id":row["point_id"],
                "source_id":ident,"original_sha256":row["digest"],"source":wave.source_ref,"unit":wave.unit,
                "sample_rate_hz":float(wave.sample_rate_hz),"samples":len(values),"start":row["occurred_at"],
                "frequency_resolution_hz":float(wave.sample_rate_hz)/len(values),
                "rms":float(np.sqrt(np.mean(values**2))),"method":"detrended_hann_single_sided",
                "peaks":bin_values(peaks),"spectrum":bin_values(display),"frequency_bins":len(freq)}

    def gateway_data(self,query,snapshot):
        if query.point_id=="BOARD_TEMP":
            raise HTTPException(422, "实板温度须通过同板追溯分析")
        trace=self.traces.equipment(query.equipment_id,query.since,query.until,query.point_id,snapshot=snapshot)
        if not trace["asset"]:
            raise HTTPException(404,"网关没有唯一的设备档案")
        def measurements(rows):
            return [fields(row) | {"code":fields(row)["measurement_code"],"time":row["event_time"],
                                  "quality":fields(row)["quality_code"],"reference":source_ref(row)} for row in rows
                    if fields(row)["measurement_code"]!="BOARD_TEMP"]
        baseline=[]
        if query.baseline_since:
            history=self.traces.equipment(query.equipment_id,query.baseline_since,query.baseline_until,
                                          query.point_id,snapshot=snapshot)
            baseline=measurements(history["measurements"])
        convert=lambda rows:[fields(row)|{"time":row["event_time"],"reference":source_ref(row)} for row in rows]
        valid={rule["measurement_code"]:rule|{"version":self.rules["version"],"environment":"demo"}
               for rule in self.rules["rules"] if rule["equipment_id"]==query.equipment_id}
        return (fields(trace["asset"]),measurements(trace["measurements"]),baseline,convert(trace["alarms"]),
                convert(trace["statuses"]),convert(trace["maintenance"]),valid, {}, {},set())

    def ledger_data(self,query):
        device=self.operations.details(query.equipment_id)
        points=[row for row in device["points"] if not query.point_id or row["point_id"]==query.point_id]
        raw, baseline, truncated, spec, cadence, declared, states=[] ,[],set(),{}, {},{}, []
        def playback(point,a,b):
            name=point["point_id"]
            data=self.operations.playback(query.equipment_id,name,a,b)
            if data["truncated"]:
                truncated.add(name)
            return [row|{"code":name,"time":row["occurred_at"],"reference":{
                "source":row["source"],"id":row["event_id"],"url":f"/api/platform/equipment/{query.equipment_id}/points/{name}/history"}}
                for row in data["samples"]]
        with self.store.connect() as db:
            for point in points:
                code=point["point_id"]
                if point.get("value_kind","continuous")!="continuous":
                    continue
                declared[code]=point["unit"]
                cadence[code]=number(point.get("expected_interval_s"))
                raw.extend(playback(point,query.since,query.until))
                if query.baseline_since:
                    baseline.extend(playback(point,query.baseline_since,query.baseline_until))
                candidates=db.execute(
                    "SELECT * FROM equipment_limits l WHERE equipment_id=? AND point_id=? "
                    "AND version=(SELECT max(version) FROM equipment_limits WHERE id=l.id) ORDER BY id",
                    (query.equipment_id,code),
                ).fetchall()
                if len(candidates)==1:
                    row=candidates[0]
                    spec[code]=json.loads(row["body"])|{"id":row["id"],"version":row["version"],"unit":point["unit"],
                                                       "environment":"workspace","starts_at":row["created_at"]}
            alarms=[self.operations._alarm(db,row["id"]) for row in db.execute(
                "SELECT id FROM alarm_events WHERE equipment_id=? AND occurred_at BETWEEN ? AND ? ORDER BY occurred_at",
                (query.equipment_id,utc_event(query.since),utc_event(query.until)),
            )]
            signals=db.execute(
                "SELECT id,point_id,kind,body,digest FROM decision_device_signals "
                "WHERE equipment_id=? AND (? IS NULL OR point_id=?) AND occurred_at BETWEEN ? AND ? ORDER BY occurred_at",
                (query.equipment_id,query.point_id,query.point_id,utc_event(query.since),utc_event(query.until)),
            )
            for row in signals:
                value=json.loads(row["body"])
                states.append({key:value[key] for key in ("kind","occurred_at","quality","source","source_ref","received_at")}|
                    {"id":row["id"],"point_id":row["point_id"],"sha256":row["digest"],"value":value.get("value"),
                     "waveform_samples":len(value["samples"]) if row["kind"]=="waveform" else None})
        maintenance=[row|{"time":row["completed_at"],"reference":{"id":row["work_order"]}} for row in device["maintenance"]
                     if row["confirmed"]]
        for alarm in alarms:
            alarm.update(time=alarm["occurred_at"],reference={"id":alarm["id"],"url":f"/api/platform/alarms/{alarm['id']}"})
        return device,raw,baseline,alarms,states,maintenance,spec,cadence,declared,truncated

    def run(self,query,actor=None,*,snapshot=None,compact=False):
        if query.registry=="gateway":
            if snapshot is None:
                with self.store.connect() as db:
                    snapshot=self.traces.snapshot(db)
            data=self.gateway_data(query,snapshot)
        else:
            data=self.ledger_data(query)
        device,raw,baseline,alarms,states,maintenance,spec,cadence,declared,truncated=data
        reading_groups,reference_groups=defaultdict(list),defaultdict(list)
        for row in raw:
            if row["code"] in STATE_CODES and query.registry=="gateway":
                states.append({key:row[key] for key in ("code","quality","value","time","reference")})
            else:
                reading_groups[row["code"]].append(row)
        for row in baseline:
            reference_groups[row["code"]].append(row)
        anchor=next((row for row in maintenance if query.maintenance_ref in
                    (row.get("work_order_ref"),row.get("work_order"),row["reference"].get("id"))),None) if query.maintenance_ref else None
        if query.maintenance_ref and not anchor:
            raise HTTPException(404,"未找到该设备已确认的维修回执")
        output, paired = {}, {}
        for code in sorted(set(reading_groups)|set(declared)|({query.point_id} if query.point_id and query.point_id not in STATE_CODES else set())):
            rows=reading_groups[code]
            units={row["unit"] for row in rows}
            expected_unit=declared.get(code) or (spec.get(code) or {}).get("unit")
            if expected_unit is None and len(units)==1:
                expected_unit=next(iter(units))
            timeline,quality=timed_signal(rows,expected_unit)
            observed=[item["value"] for item in timeline if item["value"] is not None]
            limit=spec.get(code)
            # Local rules created after the selected measurements have no historical effect.
            if limit and limit.get("starts_at") and limit["starts_at"]>utc_event(query.since):
                limit=None
            lower,upper=(number(limit.get(key)) if limit else None for key in ("lower","upper"))
            trend, indicators=examine(timeline,query.rolling_size,lower,upper,query.cadence_s or cadence.get(code))
            reference,_=timed_signal(reference_groups[code],expected_unit)
            reference_values=[item["value"] for item in reference if item["value"] is not None]
            drift=None
            if observed and reference_values:
                summary=distribution(reference_values)
                diff=scalar(mean(observed)-mean(reference_values))
                standardized = diff/summary["sample_stddev"] if len(reference_values)>=8 and summary["sample_stddev"] else None
                drift={"baseline":summary,"difference_from_reference":diff,"reference_deviation":standardized,
                       "state": "unusual_vs_baseline" if standardized is not None and abs(standardized)>=3 else "comparison_only",
                       "basis":"descriptive_reference_comparison"}
            repair=None
            if anchor:
                boundary=anchor["time"]
                before=distribution([row["value"] for row in timeline if row["value"] is not None and row["time"]<boundary])
                after=distribution([row["value"] for row in timeline if row["value"] is not None and row["time"]>boundary])
                repair={"anchor":anchor["reference"],"before":before,"after":after,
                        "state":"comparable" if before["count"] and after["count"] else "insufficient_on_either_side"}
            paired[code]={row["time"]:row["value"] for row in timeline if row["value"] is not None}
            output[code]=dict(indicators,unit=expected_unit,quality=quality,statistics=distribution(observed),limit=limit,
                              baseline=drift,maintenance_comparison=repair,truncated=code in truncated,
                              sample_references=[item["reference"] for item in rows],
                              baseline_references=[item["reference"] for item in reference_groups[code]],
                              points=[row for row in trend if row["limit_status"] in {"outside","missing"}] if compact else trend)
        associations=[]
        keys=sorted(paired)
        for i,first in enumerate(keys):
            for second in keys[i+1:]:
                times=sorted(paired[first].keys()&paired[second].keys())
                value=correlation([(paired[first][when],paired[second][when]) for when in times])
                if value["n"]:
                    associations.append({"points":[first,second],"timestamps":times,"basis":"exact_same_device_timestamps",**value})
        alarm_counts=Counter(row.get("alarm_code") or row.get("code") for row in alarms)
        open_alarms=[row for row in alarms if row.get("handling_status")!="resolved"]
        severity=max((ALARM_RANK.get(row.get("severity"),0) for row in open_alarms), default=0)
        outside=sum(metrics["outside"] for metrics in output.values())
        missing=sum(not metrics["statistics"]["count"] for metrics in output.values())
        drift_count = sum((metrics["baseline"] or {}).get("state")=="unusual_vs_baseline" for metrics in output.values())
        if severity>=3 or outside:
            priority="review_alert"
        elif open_alarms or drift_count:
            priority="review_alarm"
        elif not output or missing or truncated:
            priority="collect_evidence"
        else:
            priority="routine_review"
        semantic={"registry":query.registry,"environment":"demo" if query.registry=="gateway" else "workspace",
                  "is_production":False if query.registry=="gateway" else None}
        thermal=[]
        if actor and not compact:
            catalog=self.images.catalog(actor,{"equipment_id":query.equipment_id,"image_type":"thermal",
                                               "since":query.since,"until":query.until},limit=25)
            thermal=[{"id":row["id"],"original_url":f"/api/platform/knowledge-center/images/{row['id']}/original",
                      "review":row["review"],"data_basis":"image_only_requires_radiometric_calibration"} for row in catalog]
        cards = {}
        if all(device.get(key) for key in ("manufacturer", "model", "firmware_version")):
            for code in alarm_counts:
                matches = self.knowledge.search(code, limit=3, actor=actor, filters={
                    "manufacturer":device["manufacturer"],"equipment_model":device["model"],
                    "source_version":device["firmware_version"],"alarm_code":code,"kind":"alarm_card",
                })
                if matches:
                    cards[code] = matches
        return dict(semantic, calculation_version=DECISION_VERSION, scope=query.model_dump(mode="json",exclude_none=True),
                    equipment=device, snapshot=snapshot, points=output, state_records=states, equipment_alarms=alarms,
                    alarm_frequency={"records":len(alarms),"by_code":dict(alarm_counts),
                                     "window_hours":(query.until-query.since).total_seconds()/3600},
                    confirmed_maintenance=maintenance, thermal_evidence=thermal, associations=associations,
                    applicable_alarm_knowledge=cards,
                    priority={"status":priority,"alarm_severity_rank":severity,"out_of_window_readings":outside,
                              "points_without_measurement":missing,"open_alarm_count":len(open_alarms),
                              "points_with_reference_deviation":drift_count,
                              "basis":"ordered_by_observed_alarms_approved_limits_and_evidence_gaps"})
