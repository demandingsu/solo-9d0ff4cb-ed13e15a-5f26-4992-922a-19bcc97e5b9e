"""换件依据单（外发证据）生成与复核逻辑。

业务规则（与需求逐条对应）
--------------------------
排查得出唯一故障 F 后，维修员勾选若干“可外发”的已保存读数作为候选范围 U。
设备方拿到依据单后，使用**同一张故障表**、按引擎**原有的读数匹配规则**
（``planner.evaluate_readings``：NFKC / 大小写 / 数字归一后逐格相等）核对：

- 看全依据单 S 时，候选故障必须只剩 F；
- 漏看 S 中任意一条（S 去掉该条）时，候选故障仍必须只剩 F。

称满足上述条件的 S 为“抗漏看依据单”。本模块在 U 的全部子集中枚举条数
最少的 S（检查项最多 10 项，2^10 量级，直接枚举即可得到精确最优）。

单调性：若 S 满足条件，则任何 S 的超集也满足（读数越多候选集只会缩小，
且 F 与所有已保存读数相容）。因此“用尽全部勾选读数 U 仍不满足”等价于
“U 自身过不了抗漏看校验”，此时列出在“看全 / 漏看某一条”情形下仍可能
混入的其他故障，不出单。

本模块不依赖 Flask，可单独测试。
"""

from __future__ import annotations

import hashlib
import json
from itertools import combinations

from .planner import evaluate_readings


class EvidenceError(ValueError):
    """依据单请求不合法。

    status / code 供路由直接转成 HTTP 响应。
    """

    def __init__(self, message, code="EVIDENCE_INVALID", status=400, extra=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = dict(extra or {})


# ---------------------------------------------------------------------------
# 指纹：故障表 / 已保存读数的一致性凭据（预览后任何改动都会改变指纹）
# ---------------------------------------------------------------------------

def _sha256_of(obj) -> str:
    blob = json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def table_fingerprint(table) -> str:
    return _sha256_of(table)


def readings_fingerprint(readings) -> str:
    # 只认非空读数，与案例存储保持一致（空值本就会被移除）。
    clean = {str(k): str(v) for k, v in (readings or {}).items()
             if v is not None and str(v).strip() != ""}
    return _sha256_of(clean)


def state_fingerprint(table, readings) -> str:
    return _sha256_of({
        "table": table,
        "readings": {str(k): str(v) for k, v in (readings or {}).items()
                     if v is not None and str(v).strip() != ""},
    })


# ---------------------------------------------------------------------------
# 候选故障 / 抗漏看校验（复用原规则，不另搞一套匹配）
# ---------------------------------------------------------------------------

def candidate_ids(table, readings_subset) -> list:
    """按引擎原规则，返回给定读数子集下仍成立的故障编号（表内顺序）。"""
    _, _, cand_idx, _, _ = evaluate_readings(table, readings_subset)
    return [table["faults"][i]["id"] for i in cand_idx]


def verify_robust(table, entries, target_fid) -> dict:
    """校验 entries=[(check_id, value), ...] 是否满足“看全 / 漏看任意一条
    都只剩 target_fid”。

    返回结构化结果：
    ``{"ok": bool, "check_ids": [...], "full": {...}, "missing_one": [...]}``
    """
    check_ids = [cid for cid, _v in entries]
    full_ids = candidate_ids(table, dict(entries))
    full = {
        "candidate_ids": full_ids,
        "ok": full_ids == [target_fid],
    }

    missing_one = []
    all_ok = full["ok"]
    for i, (omit_cid, _v) in enumerate(entries):
        rest = dict(entries[:i] + entries[i + 1:])
        ids = candidate_ids(table, rest)
        row = {
            "omitted_check_id": omit_cid,
            "remaining_check_ids": [cid for j, (cid, _v) in enumerate(entries) if j != i],
            "candidate_ids": ids,
            "extra_fault_ids": [x for x in ids if x != target_fid],
            "ok": ids == [target_fid],
        }
        all_ok = all_ok and row["ok"]
        missing_one.append(row)

    return {
        "ok": all_ok,
        "check_ids": check_ids,
        "full": full,
        "missing_one": missing_one,
    }


# ---------------------------------------------------------------------------
# 输入规整与当前唯一故障
# ---------------------------------------------------------------------------

def current_single_fault(table, readings):
    """全部已保存读数下是否唯一指向某故障。

    返回 (target_fid_or_None, candidate_ids, status)，status 与
    planner.analyze 的 none/single/ready 口径一致。
    """
    ids = candidate_ids(table, readings or {})
    if len(ids) == 0:
        return None, ids, "none"
    if len(ids) == 1:
        return ids[0], ids, "single"
    return None, ids, "ready"


def _fault_brief(table, fid):
    f = next(f for f in table["faults"] if f["id"] == fid)
    return {"id": f["id"], "name": f["name"], "hint": f.get("hint", "")}


def normalize_selection(table, readings, raw_ids) -> list:
    """把请求中的 check_ids 规整为表顺序、去重后的 id 列表，并校验每条
    都是“当前已保存的读数”。不合法抛 EvidenceError(400)。
    """
    if not isinstance(raw_ids, list) or not raw_ids:
        raise EvidenceError(
            "请先勾选至少一条可外发的已保存读数，再生成依据单。",
            code="EMPTY_SELECTION", status=400)

    by_id = {c["id"]: c for c in table["checks"]}
    saved = {k: v for k, v in (readings or {}).items()
             if v is not None and str(v).strip() != ""}

    ids = []
    problems = []
    seen_raw = set()
    for x in raw_ids:
        cid = str(x)
        if cid in seen_raw:
            continue
        seen_raw.add(cid)
        if cid not in by_id:
            problems.append(f"检查项 {cid} 不在当前故障表中")
            continue
        if cid not in saved:
            problems.append(f"检查项 {cid} 还没有已保存的读数，不能勾选外发")
            continue
        ids.append(cid)

    if problems:
        raise EvidenceError(
            "勾选的读数无效：" + "；".join(problems),
            code="INVALID_SELECTION", status=400,
            extra={"problems": problems})

    # 统一按故障表中检查项的顺序排列，保证结果确定。
    order = [c["id"] for c in table["checks"]]
    ids.sort(key=lambda cid: order.index(cid))
    return ids


# ---------------------------------------------------------------------------
# 构造预览（可行 -> 最小条数依据单；不可行 -> 混淆故障清单）
# ---------------------------------------------------------------------------

def build_preview(table, readings, raw_ids) -> dict:
    """生成依据单预览。纯函数，不写任何服务端状态。

    成功时返回可直接 JSON 化的预览 dict（feasible=True 时含仅含
    fault_id/readings 的最小外发 sheet）。
    当前排查不是唯一故障时抛 EvidenceError(409, FAULT_NOT_UNIQUE)。
    """
    target_fid, all_ids, status = current_single_fault(table, readings)
    if target_fid is None:
        if status == "none":
            msg = "当前读数与所有故障都不符，请先核对读数；得出唯一故障后才能生成换件依据单。"
        else:
            msg = ("当前仍有多种候选故障 [{}]，请继续排查至唯一故障后再生成换件依据单。"
                   .format(", ".join(all_ids)))
        raise EvidenceError(msg, code="FAULT_NOT_UNIQUE", status=409,
                            extra={"candidate_ids": all_ids, "status": status})

    scope = normalize_selection(table, readings, raw_ids)
    saved = {k: str(v).strip() for k, v in readings.items()
             if v is not None and str(v).strip() != ""}
    scope_entries = [(cid, saved[cid]) for cid in scope]

    fp_table = table_fingerprint(table)
    fp_readings = readings_fingerprint(readings)
    fp_state = state_fingerprint(table, readings)

    base = {
        "feasible": False,
        "target_fault": _fault_brief(table, target_fid),
        "scope": scope,
        "selected_count": len(scope),
        "table_fingerprint": fp_table,
        "readings_fingerprint": fp_readings,
        "state_fingerprint": fp_state,
    }

    # 先看“用尽全部勾选读数 U”能否抗漏看；不能则任何子集都不可能。
    scope_report = verify_robust(table, scope_entries, target_fid)
    if not scope_report["ok"]:
        union_extra = []
        seen = set()
        for fid in scope_report["full"]["candidate_ids"]:
            if fid != target_fid and fid not in seen:
                seen.add(fid)
                union_extra.append(fid)
        for row in scope_report["missing_one"]:
            for fid in row["extra_fault_ids"]:
                if fid not in seen:
                    seen.add(fid)
                    union_extra.append(fid)
        # 按故障表顺序输出
        order = [f["id"] for f in table["faults"]]
        union_extra.sort(key=lambda fid: order.index(fid))
        base.update({
            "verification": scope_report,
            "confusable_fault_ids": union_extra,
            "confusable_faults": [_fault_brief(table, fid) for fid in union_extra],
        })
        return base

    # U 可行：按条数从小到大枚举，第一个通过抗漏看校验的即条数最少。
    best = None
    best_report = None
    m = len(scope_entries)
    for k in range(1, m + 1):
        for idxs in combinations(range(m), k):
            sub = [scope_entries[i] for i in idxs]
            report = verify_robust(table, sub, target_fid)
            if report["ok"]:
                best = sub
                best_report = report
                break
        if best is not None:
            break

    # 理论上不会发生：scope_report 已通过，k=m 必然命中。
    if best is None:  # pragma: no cover - 防御性
        base.update({"verification": scope_report, "confusable_fault_ids": [],
                     "confusable_faults": []})
        return base

    sheet = {
        "fault_id": target_fid,
        "readings": [{"check_id": cid, "value": val} for cid, val in best],
    }
    base.update({
        "feasible": True,
        "sheet": sheet,
        "item_count": len(best),
        "verification": best_report,
    })
    return base
