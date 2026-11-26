#!/usr/bin/env python3
"""真实浏览器端到端自测：换件依据单（勾选 / 最小条数 / 漏看一条 / 预览后改值）。

这是**可选**的 Playwright 自测，不属于 pytest 套件（tests/ 下的接口与逻辑
测试已覆盖同样的断言）。运行前：

    pip install playwright
    python -m playwright install chromium
    # 并已在本机 8000 端口启动服务（docker compose up 或 python wsgi.py）

用法：
    python scripts/ui_evidence_demo.py [BASE_URL] [OUT_DIR]

默认 BASE_URL=http://127.0.0.1:8000/，OUT_DIR 为系统临时目录下的
evidence-ui-demo-*；脚本会保存截图与真实下载的 evidence-F3.json。

脚本覆盖需求中点名的两项人工自测：
1. 漏读一条：下载后在浏览器上下文里调 /api/analyze，看全 + 逐条漏看都必须 [F3]；
2. 预览后改值：改 C3 -> 出现失效提示、下载按钮 disabled、服务端旧 token 409。
"""

import json
import os
import sys
import tempfile

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000/"
if not BASE.endswith("/"):
    BASE += "/"
OUT = sys.argv[2] if len(sys.argv) > 2 else tempfile.mkdtemp(prefix="evidence-ui-demo-")
SHOT = os.path.join(OUT, "shots")
DLDIR = os.path.join(OUT, "downloads")
os.makedirs(SHOT, exist_ok=True)
os.makedirs(DLDIR, exist_ok=True)

FAILS = []


def check(name, cond, extra=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        FAILS.append(name)


def save_reading(page, cid, value):
    loc = page.locator(f"#input-{cid}")
    loc.wait_for(state="visible", timeout=8000)
    with page.expect_response(
        lambda r: f"/api/readings/{cid}" in r.url and r.status == 200,
        timeout=8000,
    ):
        loc.fill(value)
        loc.dispatch_event("change")
    page.wait_for_timeout(120)


def run_f3(page):
    errors = []
    page.on("pageerror", lambda e: errors.append(f"uncaught: {e}"))

    def _on_console(m):
        if m.type != "error":
            return
        text = m.text
        # 脚本随后会故意用旧 token 请求一次下载并断言 409，
        # 浏览器会把这条预期的 409 资源记录成 console error，需排除。
        if "status of 409" in text or "status of 404" in text:
            return
        errors.append(f"console: {text}")

    page.on("console", _on_console)

    print("== F3：排查 -> 勾选 -> 生成最小依据单 -> 漏看自测 -> 预览后改值 ==")
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_selector("#input-C1", timeout=10000)

    save_reading(page, "C1", "不亮")
    save_reading(page, "C2", "全无")
    save_reading(page, "C3", "无声")
    page.wait_for_selector(".hero-green", timeout=8000)
    check("页面出现唯一故障结果卡",
          "只剩一种故障" in page.locator("#banner-slot").inner_text())
    check("结果为 F3",
          "F3" in page.locator(".fault-result .fid").first.inner_text())

    card = page.locator("#evidence-card")
    card.wait_for(state="visible")
    page.screenshot(path=os.path.join(SHOT, "01-f3-evidence-card.png"))

    page.click("#btn-evidence-all")
    check("全选后勾选 3 条",
          page.locator("input[data-evidence-check]:checked").count() == 3)

    with page.expect_response(
        lambda r: "/api/evidence/preview" in r.url and r.status == 200
    ) as ri:
        page.click("#btn-evidence-generate")
    page.wait_for_selector(".ev-preview.is-fresh", timeout=8000)
    preview = ri.value.json()
    token = preview["token"]

    ids = [t.inner_text()
           for t in page.locator(".ev-sheet-table tbody .check-id").all()]
    check("依据单恰好 2 条且为 C1/C2（条数最少）", ids == ["C1", "C2"], str(ids))

    verify_text = page.locator(".ev-verify").inner_text()
    check("页面列出看全唯一", "看全 2 条" in verify_text and "[F3]" in verify_text)
    miss_items = page.locator(".ev-verify li.ev-ok").all_inner_texts()
    check("页面列出两条漏看复核且均仍只剩 F3",
          sum("漏看" in x and "[F3]" in x for x in miss_items) == 2,
          str(miss_items))
    card.screenshot(path=os.path.join(SHOT, "02-preview-min2.png"))

    # 真实下载（fetch -> blob -> 临时 <a download>，Playwright 可捕获）
    with page.expect_download(timeout=8000) as di:
        page.click("#btn-evidence-download")
    download = di.value
    fname = download.suggested_filename
    path = os.path.join(DLDIR, fname)
    download.save_as(path)
    check("下载文件名为 evidence-F3.json", fname == "evidence-F3.json", fname)

    sheet = json.load(open(path, encoding="utf-8"))
    check("下载 JSON 顶层仅 fault_id/readings",
          set(sheet) == {"fault_id", "readings"}, str(set(sheet)))
    check("下载 JSON 条目仅 check_id/value",
          all(set(x) == {"check_id", "value"} for x in sheet["readings"]))
    check("下载 JSON 内容正确", sheet == {
        "fault_id": "F3",
        "readings": [{"check_id": "C1", "value": "不亮"},
                     {"check_id": "C2", "value": "全无"}],
    }, json.dumps(sheet, ensure_ascii=False))
    print("    下载内容:", json.dumps(sheet, ensure_ascii=False))

    # 设备方视角：同一服务、同一默认故障表上按原规则核对
    miss_result = page.evaluate(
        """async (sheet) => {
          const post = async (readings) => {
            const r = await fetch('/api/analyze', {
              method: 'POST', headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({readings})
            });
            return (await r.json()).analysis.candidate_ids;
          };
          const pairs = Object.fromEntries(
            sheet.readings.map(x => [x.check_id, x.value]));
          const out = [{omit: null, ids: await post(pairs)}];
          for (const x of sheet.readings) {
            const rest = {...pairs}; delete rest[x.check_id];
            out.push({omit: x.check_id, ids: await post(rest)});
          }
          return out;
        }""", sheet)
    check("浏览器内设备方复核：看全+每种漏看均为 [F3]",
          all(r["ids"] == ["F3"] for r in miss_result),
          json.dumps(miss_result, ensure_ascii=False))
    print("    漏看复核:", json.dumps(miss_result, ensure_ascii=False))

    # ---- 预览后改值：提示重新生成 + 停用旧单下载 ----
    save_reading(page, "C3", "运转正常")
    page.wait_for_selector("#ev-stale-box", timeout=8000)
    stale_text = page.locator("#ev-stale-box").inner_text()
    check("出现失效提示且说明读数变化", "已保存读数" in stale_text,
          stale_text.replace("\n", " | "))
    check("旧单下载按钮已停用",
          page.locator("#btn-evidence-download").is_disabled())

    # 绕过禁用按钮直接打接口：服务端也必须凭旧 token + 当前范围拒绝旧单
    stale_resp = page.evaluate(
        """async ({token, scope}) => {
          const r = await fetch('/api/evidence/download', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({token, check_ids: scope})
          });
          const j = await r.json().catch(() => ({}));
          return {status: r.status, code: j.code, reasons: j.reasons || []};
        }""", {"token": token, "scope": ["C1", "C2", "C3"]})
    check("服务端对预览后改值的旧单返回 409 EVIDENCE_STALE/readings_changed",
          stale_resp.get("status") == 409
          and stale_resp.get("code") == "EVIDENCE_STALE"
          and "readings_changed" in stale_resp.get("reasons", []),
          json.dumps(stale_resp, ensure_ascii=False))
    page.screenshot(path=os.path.join(SHOT, "03-stale-after-change.png"))

    # 改回 -> 恢复；再改勾选范围 -> 同样停用
    save_reading(page, "C3", "无声")
    page.wait_for_selector("#ev-stale-box", state="detached", timeout=8000)
    check("改回原值后下载恢复可用",
          not page.locator("#btn-evidence-download").is_disabled())

    page.uncheck('input[data-evidence-check="C2"]')
    page.wait_for_selector("#ev-stale-box", timeout=5000)
    check("取消勾选后提示勾选范围不一致",
          "勾选" in page.locator("#ev-stale-box").inner_text())
    check("范围变化时下载停用",
          page.locator("#btn-evidence-download").is_disabled())

    with page.expect_response(
        lambda r: "/api/evidence/preview" in r.url and r.status == 200
    ):
        page.click("#btn-evidence-generate")
    page.wait_for_selector(".ev-preview.is-fresh", timeout=8000)
    ids2 = [t.inner_text()
            for t in page.locator(".ev-sheet-table tbody .check-id").all()]
    check("重新生成后按新范围出单 C1/C3", ids2 == ["C1", "C3"], str(ids2))

    bad = [e for e in errors if "favicon" not in e]
    check("页面无 JS 报错", not bad, " || ".join(bad[:3]))


def run_f1_impossible(browser):
    print("== F1：C5 不可替代 -> 不可出单并列出 F2 ==")
    ctx = browser.new_context(viewport={"width": 1500, "height": 950})
    pg = ctx.new_page()
    pg.goto(BASE, wait_until="networkidle")
    pg.wait_for_selector("#input-C5")

    save_reading(pg, "C5", "E07 未检测到系统盘")
    pg.wait_for_selector(".hero-green", timeout=8000)
    pg.click("#btn-restart-side")
    pg.wait_for_timeout(400)
    save_reading(pg, "C6", "卡在Logo")
    save_reading(pg, "C7", "停在启动界面")

    pg.locator("#evidence-card").wait_for(state="visible")
    pg.click("#btn-evidence-all")
    with pg.expect_response(lambda r: "/api/evidence/preview" in r.url):
        pg.click("#btn-evidence-generate")
    pg.wait_for_selector(".ev-preview.is-impossible", timeout=8000)
    txt = pg.locator(".ev-preview.is-impossible").inner_text()
    check("提示暂不出单", "暂不出单" in txt)
    check("混淆故障包含 F2", "F2" in txt)
    check("不可出单时没有下载按钮",
          pg.locator("#btn-evidence-download").count() == 0)
    pg.screenshot(path=os.path.join(SHOT, "04-f1-impossible-f2.png"),
                  full_page=True)
    ctx.close()


def main():
    print(f"BASE={BASE}\nOUT={OUT}")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
        ctx = browser.new_context(
            viewport={"width": 1500, "height": 950}, accept_downloads=True)
        page = ctx.new_page()
        try:
            run_f3(page)
        finally:
            ctx.close()
        try:
            run_f1_impossible(browser)
        finally:
            browser.close()

    print(f"\n截图/下载目录：{OUT}")
    print(f"UI 自测结果：{len(FAILS)} failed")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
