"""换件依据单（最小抗漏看子集）纯逻辑测试。"""

import itertools
import json
import os
import random

import pytest

from app.engine import normalize_table
from app.evidence import (
    build_preview,
    candidate_ids,
    state_fingerprint,
    verify_robust,
)
from app import load_table_file

DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "data", "black_screen.json")


def sample():
    with open(DATA_PATH, encoding="utf-8") as fh:
        return normalize_table(json.load(fh))


# ---------- 样例表上的具体结论 ----------

def test_f3_three_unique_indicators_yield_minimum_pair():
    t = sample()
    readings = {"C1": "不亮", "C2": "全无", "C3": "无声"}
    # 乱序传入也应按表顺序稳定输出
    r = build_preview(t, readings, ["C3", "C1", "C2"])
    assert r["feasible"] is True
    assert r["selected_count"] == 3
    assert r["item_count"] == 2
    assert r["scope"] == ["C1", "C2", "C3"]
    # 表顺序下第一个可行组合是 (C1,C2)，两条各自都唯一指向 F3
    assert [x["check_id"] for x in r["sheet"]["readings"]] == ["C1", "C2"]
    assert r["sheet"]["fault_id"] == "F3"
    assert r["sheet"]["readings"][0]["value"] == "不亮"
    assert r["sheet"]["readings"][1]["value"] == "全无"


def test_sheet_json_has_only_required_keys():
    t = sample()
    r = build_preview(t, {"C1": "不亮", "C2": "全无"}, ["C1", "C2"])
    sheet = r["sheet"]
    assert set(sheet.keys()) == {"fault_id", "readings"}
    assert all(set(item.keys()) == {"check_id", "value"} for item in sheet["readings"])


def test_f3_sheet_survives_any_single_missing_reading():
    """需求核心自测：看全或漏看任意一条，都只剩 F3（直接用原核对规则）。"""
    t = sample()
    r = build_preview(t, {"C1": "不亮", "C2": "全无", "C3": "无声"},
                      ["C1", "C2", "C3"])
    pairs = {x["check_id"]: x["value"] for x in r["sheet"]["readings"]}
    fid = r["sheet"]["fault_id"]

    assert candidate_ids(t, pairs) == [fid]
    for omit in pairs:
        rest = {k: v for k, v in pairs.items() if k != omit}
        assert candidate_ids(t, rest) == [fid], f"漏看 {omit} 后不再唯一"


def test_f7_pair_also_robust():
    t = sample()
    r = build_preview(t, {"C2": "蓝灯闪烁", "C3": "异响或狂转"}, ["C2", "C3"])
    assert r["feasible"] is True
    assert r["item_count"] == 2
    assert [x["check_id"] for x in r["sheet"]["readings"]] == ["C2", "C3"]
    for row in r["verification"]["missing_one"]:
        assert row["ok"] is True
        assert row["candidate_ids"] == ["F7"]


def test_f1_indispensable_c5_makes_robust_sheet_impossible_only_f2_confusable():
    t = sample()
    readings = {"C5": "E07 未检测到系统盘", "C6": "卡在Logo", "C7": "停在启动界面"}
    r = build_preview(t, readings, ["C5", "C6", "C7"])
    assert r["feasible"] is False
    # 漏看 C5 后 F1/F2 无法区分；漏看 C6/C7 不影响唯一性
    assert r["confusable_fault_ids"] == ["F2"]
    by_omit = {m["omitted_check_id"]: m for m in r["verification"]["missing_one"]}
    assert by_omit["C5"]["candidate_ids"] == ["F1", "F2"]
    assert by_omit["C5"]["ok"] is False
    assert by_omit["C6"]["ok"] is True
    assert by_omit["C7"]["ok"] is True


def test_f1_with_only_c5_lists_every_other_fault():
    t = sample()
    r = build_preview(t, {"C5": "E07 未检测到系统盘"}, ["C5"])
    assert r["feasible"] is False
    assert r["confusable_fault_ids"] == ["F2", "F3", "F4", "F5", "F6", "F7"]


def test_f4_c8_indispensable_means_f5_confusable():
    t = sample()
    # C8=无信号 把 F3/F4 留出，C1=绿常亮 排除 F3 -> 唯一 F4
    readings = {"C8": "无信号", "C1": "绿常亮"}
    r = build_preview(t, readings, ["C8", "C1"])
    assert r["feasible"] is False
    # 漏看 C8：F5（与 F4 仅 C8 不同）等故障混入；混淆清单必须含 F5
    assert "F5" in r["confusable_fault_ids"]
    omits = {m["omitted_check_id"]: m for m in r["verification"]["missing_one"]}
    assert "F5" in omits["C8"]["extra_fault_ids"]


# ---------- 输入校验 / 前置条件 ----------

def test_preview_requires_unique_fault():
    from app.evidence import EvidenceError
    t = sample()
    # 空读数：7 个候选
    with pytest.raises(EvidenceError) as ei:
        build_preview(t, {}, ["C1"])
    assert ei.value.code == "FAULT_NOT_UNIQUE"
    assert ei.value.status == 409

    # 离奇读数：0 候选
    with pytest.raises(EvidenceError) as ei2:
        build_preview(t, {"C2": "彩虹跑马灯"}, ["C2"])
    assert ei2.value.code == "FAULT_NOT_UNIQUE"


def test_preview_rejects_unsaved_or_unknown_checks():
    from app.evidence import EvidenceError
    t = sample()
    readings = {"C1": "不亮", "C2": "全无"}  # 已唯一 F3
    with pytest.raises(EvidenceError) as ei:
        build_preview(t, readings, ["C3"])  # 未保存
    assert ei.value.code == "INVALID_SELECTION"
    with pytest.raises(EvidenceError):
        build_preview(t, readings, ["NOPE"])  # 不存在
    with pytest.raises(EvidenceError) as ei2:
        build_preview(t, readings, [])
    assert ei2.value.code == "EMPTY_SELECTION"


def test_fingerprint_changes_with_table_or_reading():
    t = sample()
    fp1 = state_fingerprint(t, {"C1": "不亮"})
    fp2 = state_fingerprint(t, {"C1": "绿常亮"})
    fp3 = state_fingerprint(t, {"C1": "不亮", "C2": "全无"})
    assert fp1 != fp2 and fp1 != fp3
    # 稳定性：相同输入得到相同指纹
    assert state_fingerprint(t, {"C1": "不亮"}) == fp1


# ---------- 随机表不变量：最小性 / 抗漏看 / 不可行判定 ----------

def _random_table(rng, nf, nc):
    faults = [{"id": f"F{i}", "name": f"故障{i}"} for i in range(nf)]
    checks = []
    for j in range(nc):
        k = rng.randint(1, 3)
        expected = {f"F{i}": f"v{rng.randrange(k)}" for i in range(nf)}
        checks.append({"id": f"C{j}", "name": f"检查{j}",
                       "phase": rng.choice(["pre", "post"]),
                       "seconds": rng.randint(0, 30), "expected": expected})
    return normalize_table({"faults": faults, "checks": checks})


def test_random_tables_minimum_and_robust_invariants():
    rng = random.Random(424242)
    feasible_cases = 0
    for _case in range(400):
        nf = rng.randint(2, 8)
        nc = rng.randint(2, 9)
        t = _random_table(rng, nf, nc)
        fid = t["faults"][rng.randrange(nf)]["id"]
        # 以某故障为真值，保存它的全部（或随机部分）读数，保证 fid 相容
        readings = {c["id"]: c["expected"][fid] for c in t["checks"]
                    if rng.random() < 0.85}
        if len(readings) < 2:
            continue
        ids = candidate_ids(t, readings)
        if ids != [fid]:
            continue  # 本案例现场尚未唯一查明，不属于本功能输入

        chosen = list(readings.keys())
        r = build_preview(t, readings, chosen)
        scope_entries = [(cid, readings[cid]) for cid in r["scope"]]
        scope_report = verify_robust(t, scope_entries, fid)

        if not r["feasible"]:
            # 不可行 <=> 用尽勾选范围自身过不了抗漏看校验
            assert scope_report["ok"] is False
            # 混淆清单必须包含所有失败情形里的额外故障
            union = set(r["confusable_fault_ids"])
            for row in scope_report["missing_one"]:
                assert set(row["extra_fault_ids"]) <= union
            continue

        feasible_cases += 1
        sheet = r["sheet"]["readings"]
        sids = [x["check_id"] for x in sheet]
        vals = {x["check_id"]: x["value"] for x in sheet}

        # 1) 出单内容确实抗漏看
        rep = verify_robust(t, [(k, vals[k]) for k in sids], fid)
        assert rep["ok"] is True

        # 2) 条数精确最小：不存在更短的抗漏看子集
        for k in range(1, len(sids)):
            for sub_ids in itertools.combinations(sids, k):
                sub = [(cid, vals[cid]) for cid in sub_ids]
                assert verify_robust(t, sub, fid)["ok"] is False, \
                    f"存在更短可行子集 {sub_ids}"

        # 3) 下载 JSON 形状
        assert set(r["sheet"]) == {"fault_id", "readings"}

    assert feasible_cases > 20  # 随机种子下应覆盖到足够多可行案例
