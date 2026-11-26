"""换件依据单 HTTP 接口测试：预览、下载形状、漏看一条、预览后改值失效。"""

import json

import pytest

from app import create_app


@pytest.fixture()
def client():
    app = create_app()
    app.config.update(TESTING=True)
    with app.test_client() as c:
        yield c


def _make_f3_case(client):
    """录入 C1/C2/C3，唯一查明 F3（电源适配器）。"""
    for cid, val in [("C1", "不亮"), ("C2", "全无"), ("C3", "无声")]:
        r = client.put(f"/api/readings/{cid}", json={"value": val})
        assert r.status_code == 200
    body = client.get("/api/state").get_json()
    assert body["analysis"]["candidate_ids"] == ["F3"]
    return body


def test_state_contains_fingerprints(client):
    j = client.get("/api/state").get_json()
    assert isinstance(j.get("fingerprint"), str) and len(j["fingerprint"]) == 64
    assert j["table_fingerprint"] != j["readings_fingerprint"]


def test_preview_requires_unique_fault(client):
    r = client.post("/api/evidence/preview", json={"check_ids": ["C1"]})
    assert r.status_code == 409
    assert r.get_json()["code"] == "FAULT_NOT_UNIQUE"


def test_preview_rejects_bad_selection(client):
    _make_f3_case(client)
    r = client.post("/api/evidence/preview", json={"check_ids": ["C4"]})  # 未录入
    assert r.status_code == 400
    assert r.get_json()["code"] == "INVALID_SELECTION"
    r2 = client.post("/api/evidence/preview", json={"check_ids": []})
    assert r2.status_code == 400


def test_full_evidence_flow_download_shape_and_missing_one(client):
    _make_f3_case(client)
    r = client.post("/api/evidence/preview",
                    json={"check_ids": ["C1", "C2", "C3"]})
    assert r.status_code == 200
    p = r.get_json()
    assert p["feasible"] is True
    assert p["item_count"] == 2
    token = p["token"]
    assert token

    # 下载的 JSON 必须且只能含 fault_id + 每条 check_id/value
    d = client.post("/api/evidence/download",
                    json={"token": token, "check_ids": ["C1", "C2", "C3"]})
    assert d.status_code == 200
    cd = d.headers.get("Content-Disposition", "")
    assert "attachment" in cd and "evidence-F3.json" in cd
    sheet = json.loads(d.get_data(as_text=True))
    assert set(sheet.keys()) == {"fault_id", "readings"}
    assert sheet["fault_id"] == "F3"
    assert len(sheet["readings"]) == 2
    assert all(set(x.keys()) == {"check_id", "value"} for x in sheet["readings"])

    # 设备方视角：用同一故障表的无状态分析按原规则核对
    def analyze(readings):
        rr = client.post("/api/analyze", json={"readings": readings})
        assert rr.status_code == 200
        return rr.get_json()["analysis"]["candidate_ids"]

    pairs = {x["check_id"]: x["value"] for x in sheet["readings"]}
    assert analyze(pairs) == ["F3"]                       # 看全
    for omit in pairs:                                    # 漏看任意一条
        assert analyze({k: v for k, v in pairs.items() if k != omit}) == ["F3"]


def test_download_blocked_after_reading_change_and_works_again_when_reverted(client):
    _make_f3_case(client)
    p = client.post("/api/evidence/preview",
                    json={"check_ids": ["C1", "C2", "C3"]}).get_json()
    token = p["token"]

    # 预览后改值（把 C3 改成别的读数；旧单范围含 C3）
    r = client.put("/api/readings/C3", json={"value": "运转正常"})
    assert r.status_code == 200
    changed_fp = r.get_json()["fingerprint"]
    assert changed_fp != p["state_fingerprint"]

    d = client.post("/api/evidence/download",
                    json={"token": token, "check_ids": ["C1", "C2", "C3"]})
    assert d.status_code == 409
    j = d.get_json()
    assert j["code"] == "EVIDENCE_STALE"
    assert "readings_changed" in j["reasons"]

    # 改回原值后指纹一致，旧 token 恢复可下载（内容与预览一致）
    client.put("/api/readings/C3", json={"value": "无声"})
    d2 = client.post("/api/evidence/download",
                     json={"token": token, "check_ids": ["C1", "C2", "C3"]})
    assert d2.status_code == 200


def test_download_blocked_when_selection_scope_changes(client):
    _make_f3_case(client)
    p = client.post("/api/evidence/preview",
                    json={"check_ids": ["C1", "C2", "C3"]}).get_json()
    token = p["token"]

    # 页面当前只勾选 C1/C2（勾选范围与预览不一致）
    d = client.post("/api/evidence/download",
                    json={"token": token, "check_ids": ["C1", "C2"]})
    assert d.status_code == 409
    j = d.get_json()
    assert j["code"] == "EVIDENCE_STALE"
    assert "selection_changed" in j["reasons"]

    # 不带 check_ids 的原始调用方仍受读数指纹保护，可下载
    d2 = client.post("/api/evidence/download", json={"token": token})
    assert d2.status_code == 200


def test_unknown_token_404(client):
    r = client.post("/api/evidence/download", json={"token": "nope"})
    assert r.status_code == 404
    assert r.get_json()["code"] == "EVIDENCE_TOKEN_NOT_FOUND"


def test_get_download_link_and_stale(client):
    _make_f3_case(client)
    p = client.post("/api/evidence/preview",
                    json={"check_ids": ["C1", "C2"]}).get_json()
    token = p["token"]

    r = client.get(f"/api/evidence/download/{token}")
    assert r.status_code == 200
    assert "attachment" in r.headers.get("Content-Disposition", "")
    assert json.loads(r.get_data(as_text=True))["fault_id"] == "F3"

    # 改值后 GET 直链同样被服务端拒绝
    client.put("/api/readings/C1", json={"value": "绿常亮"})
    r2 = client.get(f"/api/evidence/download/{token}")
    assert r2.status_code == 409
    assert r2.get_json()["code"] == "EVIDENCE_STALE"


def test_table_reload_invalidates_old_token(client):
    _make_f3_case(client)
    token = client.post("/api/evidence/preview",
                        json={"check_ids": ["C1", "C2"]}).get_json()["token"]
    tiny = {
        "faults": [{"id": "A"}, {"id": "B"}],
        "checks": [{"id": "p", "expected": {"A": "x", "B": "y"}}],
    }
    assert client.post("/api/table/load", json=tiny).status_code == 200
    d = client.post("/api/evidence/download", json={"token": token})
    assert d.status_code == 404  # 换表等于新案例，旧 token 已不存在


def test_infeasible_f1_lists_f2_and_has_no_token(client):
    # C5=E07 已唯一 F1；再加 C6/C7（post，需先重启）
    assert client.put("/api/readings/C5",
                      json={"value": "E07 未检测到系统盘"}).status_code == 200
    client.post("/api/restart")
    client.put("/api/readings/C6", json={"value": "卡在Logo"})
    client.put("/api/readings/C7", json={"value": "停在启动界面"})

    r = client.post("/api/evidence/preview",
                    json={"check_ids": ["C5", "C6", "C7"]})
    assert r.status_code == 200
    p = r.get_json()
    assert p["feasible"] is False
    assert p["confusable_fault_ids"] == ["F2"]
    assert "token" not in p

    # 不可行时尝试下载自然没有 token
    d = client.post("/api/evidence/download", json={"token": None})
    assert d.status_code == 404
