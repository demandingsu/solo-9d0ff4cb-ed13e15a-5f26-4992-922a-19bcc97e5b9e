#!/usr/bin/env python3
"""对运行中的服务做端到端 HTTP 冒烟测试（标准库实现，无需 requests）。

用法：
    python3 scripts/smoke.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000
"""

import json
import sys
import time
import urllib.error
import urllib.request
import http.cookiejar

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
PASS, FAIL = 0, 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {extra}")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8")
            try:
                return e.code, json.loads(raw)
            except json.JSONDecodeError:
                return e.code, {"raw": raw}

    def call_raw(self, method, path, body=None):
        """返回 (status, 原始文本, 响应头)，用于校验下载文件本身。"""
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=10) as r:
                return r.status, r.read().decode("utf-8"), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8"), dict(e.headers)


def wait_health():
    for _ in range(40):
        try:
            with urllib.request.urlopen(BASE + "/healthz", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def main():
    print(f"== smoke against {BASE} ==")
    if not wait_health():
        print("服务未就绪，放弃")
        sys.exit(2)

    # ---- 会话 A：完整最优流程，最终定位 F5 ----
    a = Client()
    st, body = a.call("GET", "/api/state")
    check("GET /api/state 200", st == 200)
    an = body["analysis"]
    check("初始保证可查明", an["guaranteed"] is True)
    check("初始推荐 C2", an["recommendation"]["check"]["id"] == "C2", str(an["recommendation"]))
    check("初始最坏剩余 175s", an["worst_remaining_seconds"] == 175, str(an["worst_remaining_seconds"]))

    for cid, val in [("C2", "蓝常亮"), ("C4", "OSD正常弹出"), ("C5", "无代码")]:
        st, body = a.call("PUT", f"/api/readings/{cid}", {"value": val})
        check(f"录入 {cid} -> 200", st == 200, str(body))

    check("三条读数后候选 F4/F5", body["analysis"]["candidate_ids"] == ["F4", "F5"],
          str(body["analysis"]["candidate_ids"]))
    check("此时推荐重启", body["analysis"]["recommendation"]["kind"] == "restart")

    st, body = a.call("POST", "/api/restart")
    check("登记重启 200", st == 200)
    check("重启耗时计入已用时间", body["spent_seconds"] == 10 + 25 + 30 + 90, str(body["spent_seconds"]))

    st2, _ = a.call("POST", "/api/restart")
    check("第二次重启 409", st2 == 409)

    st, body = a.call("PUT", "/api/readings/C1", {"value": "绿常亮"})
    check("重启后补做未录过的 C1 被拒(409)", st == 409 and body.get("code") == "PRE_CHECK_MISSED")

    # 更正已录入的 C5（提交相同值），重启状态与其他读数必须保留
    st, body = a.call("PUT", "/api/readings/C5", {"value": "无代码"})
    check("更正旧读数 200", st == 200)
    check("更正后重启状态保留", body["state"]["restarted"] is True)
    check("更正后其他读数保留",
          body["state"]["readings"].get("C2") == "蓝常亮"
          and body["state"]["readings"].get("C4") == "OSD正常弹出")

    st, body = a.call("PUT", "/api/readings/C8", {"value": "识别成功"})
    check("录入 C8 后唯一查明 F5",
          body["analysis"]["status"] == "single"
          and body["analysis"]["candidate_ids"] == ["F5"],
          str(body["analysis"].get("candidate_ids")))

    st, body = a.call("POST", "/api/reset")
    check("重置后无读数且未重启",
          st == 200 and body["state"]["readings"] == {} and body["state"]["restarted"] is False)

    # ---- 会话 B：立刻重启 -> 三个歧义组 ----
    b = Client()
    st, body = b.call("POST", "/api/restart")
    groups = [[f["id"] for f in g] for g in body["analysis"]["ambiguous_groups"]]
    check("立刻重启返回 3 个歧义组",
          groups == [["F1", "F2"], ["F3", "F4"], ["F5", "F6"]], str(groups))
    check("立刻重启不保证查明", body["analysis"]["guaranteed"] is False)

    # ---- 会话 C：读数无匹配 ----
    c = Client()
    st, body = c.call("PUT", "/api/readings/C2", {"value": "彩虹色跑马灯"})
    check("离奇读数返回 none", st == 200 and body["analysis"]["status"] == "none")

    # ---- 无状态分析：合成小表精确断言 ----
    tiny = {
        "restart_seconds": 2,
        "faults": [{"id": "A"}, {"id": "B"}],
        "checks": [
            {"id": "p", "phase": "pre", "seconds": 1000, "expected": {"A": "x", "B": "y"}},
            {"id": "q", "phase": "post", "seconds": 1, "expected": {"A": "u", "B": "v"}},
        ],
    }
    st, body = c.call("POST", "/api/analyze", {"table": tiny})
    aa = body["analysis"]
    check("无状态分析推荐重启且最坏 3s",
          st == 200 and aa["recommendation"]["kind"] == "restart"
          and aa["worst_remaining_seconds"] == 3, str(aa))

    # ---- 会话 D：换件依据单 F3（最小条数 + 漏看一条仍唯一） ----
    d = Client()
    for cid, val in [("C1", "不亮"), ("C2", "全无"), ("C3", "无声")]:
        st, body = d.call("PUT", f"/api/readings/{cid}", {"value": val})
        check(f"[依据单] 录入 {cid} 200", st == 200, str(body))
    check("[依据单] 三条读数唯一 F3",
          body["analysis"]["candidate_ids"] == ["F3"],
          str(body["analysis"]["candidate_ids"]))
    check("[依据单] /api/state 带指纹",
          isinstance(body.get("fingerprint"), str) and len(body["fingerprint"]) == 64)

    scope = ["C1", "C2", "C3"]
    st, prev = d.call("POST", "/api/evidence/preview", {"check_ids": scope})
    check("[依据单] 预览 200 且 feasible", st == 200 and prev.get("feasible") is True, str(prev))
    check("[依据单] 条数最少 = 2", prev.get("item_count") == 2, str(prev.get("item_count")))
    sheet = prev.get("sheet") or {}
    check("[依据单] sheet 顶层只含 fault_id/readings",
          set(sheet.keys()) == {"fault_id", "readings"}, str(sheet.keys()))
    check("[依据单] 每条只含 check_id/value",
          all(set(x.keys()) == {"check_id", "value"} for x in sheet.get("readings", [])))
    token = prev.get("token")
    check("[依据单] 预览签发 token", bool(token))

    st, raw, hdrs = d.call_raw("POST", "/api/evidence/download",
                               {"token": token, "check_ids": scope})
    check("[依据单] 下载 200 且 attachment",
          st == 200 and "attachment" in hdrs.get("Content-Disposition", "")
          and "evidence-F3.json" in hdrs.get("Content-Disposition", ""),
          f"{st} {hdrs.get('Content-Disposition')}")
    try:
        downloaded = json.loads(raw)
        check("[依据单] 下载文件内容形状正确且与预览一致",
              set(downloaded.keys()) == {"fault_id", "readings"}
              and downloaded == sheet)
    except json.JSONDecodeError:
        check("[依据单] 下载文件是合法 JSON", False, raw[:120])

    # 设备方拿同一故障表按原规则核对：看全 / 漏看任意一条
    pairs = {x["check_id"]: x["value"] for x in sheet["readings"]}
    st, an = d.call("POST", "/api/analyze", {"readings": pairs})
    check("[漏看自测] 看全依据单 -> 只剩 F3",
          an["analysis"]["candidate_ids"] == ["F3"], str(an["analysis"]["candidate_ids"]))
    for omit in list(pairs):
        rest = {k: v for k, v in pairs.items() if k != omit}
        st, an = d.call("POST", "/api/analyze", {"readings": rest})
        check(f"[漏看自测] 漏看 {omit} -> 仍只剩 F3",
              st == 200 and an["analysis"]["candidate_ids"] == ["F3"],
              str(an["analysis"]["candidate_ids"]))

    # 预览后改值 -> 旧单下载必须被拒（409 EVIDENCE_STALE）
    st, changed = d.call("PUT", "/api/readings/C3", {"value": "运转正常"})
    check("[改值自测] 改值后指纹变化",
          changed.get("fingerprint") != prev.get("state_fingerprint"))
    st, bad = d.call("POST", "/api/evidence/download",
                     {"token": token, "check_ids": scope})
    check("[改值自测] 预览后改值，旧单下载 409 EVIDENCE_STALE",
          st == 409 and bad.get("code") == "EVIDENCE_STALE"
          and "readings_changed" in bad.get("reasons", []),
          f"{st} {bad}")

    # 改回原值 -> 指纹一致，旧 token 恢复可下载
    d.call("PUT", "/api/readings/C3", {"value": "无声"})
    st, _, _ = d.call_raw("POST", "/api/evidence/download",
                          {"token": token, "check_ids": scope})
    check("[改值自测] 改回原值后可重新下载", st == 200, str(st))

    # 勾选范围与预览不一致 -> 409 且 selection_changed
    st, bad = d.call("POST", "/api/evidence/download",
                     {"token": token, "check_ids": ["C1", "C2"]})
    check("[勾选自测] 范围变化后旧单下载 409 selection_changed",
          st == 409 and bad.get("code") == "EVIDENCE_STALE"
          and "selection_changed" in bad.get("reasons", []), f"{st} {bad}")

    # ---- 会话 E：F1 的 C5 不可替代 -> 不可出单，混淆 F2 ----
    e = Client()
    e.call("PUT", "/api/readings/C5", {"value": "E07 未检测到系统盘"})
    e.call("POST", "/api/restart")
    e.call("PUT", "/api/readings/C6", {"value": "卡在Logo"})
    e.call("PUT", "/api/readings/C7", {"value": "停在启动界面"})
    st, prev1 = e.call("POST", "/api/evidence/preview",
                       {"check_ids": ["C5", "C6", "C7"]})
    check("[不可出单] F1 预览 feasible=false 且混淆清单恰为 F2",
          st == 200 and prev1.get("feasible") is False
          and prev1.get("confusable_fault_ids") == ["F2"]
          and not prev1.get("token"), str(prev1.get("confusable_fault_ids")))

    print(f"\n结果：{PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
