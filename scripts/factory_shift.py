"""Check an authorized factory export offline before a shadow shift acceptance run."""

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from PIL import Image

from .gongtu_readiness.data_audit import checked_path
from .gongtu_readiness.model_files import digest


def event_time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("事件时间须含时区")
    return stamp


def unique_index(records, key, name):
    result = {}
    for record in records:
        ident = key(record)
        if not ident or ident in result:
            raise ValueError(f"{name}身份缺失或重复")
        result[ident] = record
    return result


def product_key(row):
    key = tuple(row[name] for name in ("factory_id", "line_id", "work_order_id", "product_sn", "board_id"))
    if any(not isinstance(value, str) or not value.strip() for value in key):
        raise ValueError("工厂、产线、工单、SN 和板号必须完整")
    return key


def check_shift(directory):
    shift = json.loads(checked_path(directory, "shift.json").read_text(encoding="utf-8"))
    origin = shift["data_origin"]
    if origin not in {"synthetic", "factory_export"} or not shift["authorization_ref"].strip():
        raise ValueError("须登记数据来源和批准使用的授权记录编号")
    since, until = (event_time(shift[key]) for key in ("since", "until"))
    if since >= until:
        raise ValueError("班次开始时间须早于结束时间")
    lines = set(shift["authorized_lines"])
    if not lines:
        raise ValueError("未登记本次授权产线")
    people = unique_index(shift["people"], lambda row: row["id"], "操作者")
    def scope(actor_id, line_id, role):
        user = people.get(actor_id)
        if not user or line_id not in user["lines"] or role not in user["roles"]:
            raise ValueError(f"人员未声明当前产线的{role}职责")

    boards = unique_index(shift["boards"], product_key, "单板")
    if not boards or any(key[0] != shift["factory_id"] or key[1] not in lines for key in boards):
        raise ValueError("班次单板为空或超出授权工厂/产线")
    events = unique_index(shift["events"], lambda row: row["id"], "事件")
    covered = {key: set() for key in boards}
    counts = Counter()
    checked_images = set()
    scope_denied = 0
    for ident, row in events.items():
        key = product_key(row)
        if key not in boards or not since <= event_time(row["time"]) < until:
            raise ValueError(f"事件 {ident} 超出授权单板或时窗")
        kind = row["kind"]
        if kind not in {"inspection", "review", "repair", "retest", "hold", "release", "access_denied"}:
            raise ValueError(f"未登记的班次事件类型：{kind}")
        counts[kind] += 1
        if kind == "access_denied":
            actor = people.get(row["actor"])
            if not actor or key[1] in actor["lines"] or row["http_status"] not in (403, 404):
                raise ValueError("跨产线拒绝证据不符合声明的账号范围")
            scope_denied += 1
            continue
        role = {"review": "reviewer", "hold": "quality", "release": "release"}.get(kind, "operator")
        scope(row["actor"], key[1], role)
        required = {"review": "inspection", "retest": "repair", "release": "hold"}.get(kind)
        if required:
            previous = events.get(row.get("ref"))
            if (not previous or previous["kind"] != required or product_key(previous) != key or
                    event_time(previous["time"]) >= event_time(row["time"])):
                raise ValueError(f"{kind} 缺少时间在先且同板匹配的 {required} 证据")
            if kind in {"review", "release"} and previous["actor"] == row["actor"]:
                raise ValueError(f"{kind} 须由独立授权人完成")
            if kind == "release":
                retest = events.get(row.get("retest_ref"))
                if (not retest or retest["kind"] != "retest" or product_key(retest) != key or
                        retest.get("result") != "pass" or not event_time(previous["time"]) <
                        event_time(retest["time"]) < event_time(row["time"])):
                    raise ValueError("候选放行记录缺少隔离后同板通过的复测")
        if kind == "inspection":
            stage = row["stage"]
            covered[key].add(stage)
            original = row.get("original")
            if stage in {"AOI", "AXI"} and not original:
                raise ValueError(f"{stage} 检测缺少供应商原件凭据")
            if original:
                path = checked_path(directory, original["path"])
                if not re.fullmatch(r"[0-9a-f]{64}", original["sha256"]) or digest(path) != original["sha256"]:
                    raise ValueError(f"检测原件摘要不符：{ident}")
                if stage in {"AOI", "AXI"}:
                    with Image.open(path) as image:
                        image.verify()
                checked_images.add(original["sha256"])

    missing = Counter(stage for key, row in boards.items() for stage in set(row["required_stages"]) - covered[key])
    uncovered_scenarios = sorted(set(("inspection", "review", "repair", "retest", "hold", "release", "access_denied")) - counts.keys())
    return {"scope": "offline_export_contract", "data_origin": origin, "boards": len(boards),
            "event_counts": dict(counts), "unique_originals_verified": len(checked_images),
            "uncovered_scenarios": uncovered_scenarios, "missing_stage_counts": dict(missing),
            "cross_line_denial_receipts": scope_denied,
            "declared_export_complete": not missing and not uncovered_scenarios,
            "production_signoff": False, "live_system_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    result = check_shift(args.directory.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["declared_export_complete"] else 2)
