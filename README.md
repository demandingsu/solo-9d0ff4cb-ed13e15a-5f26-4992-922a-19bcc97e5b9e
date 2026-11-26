# 展厅播放器黑屏排查台（Flask + 极小极大推荐）

展厅播放器黑屏后，重启会清掉黑屏当下的面板代码、指示灯等现场读数。
本项目是一个数据驱动的 Flask 排查网页：载入 JSON 故障表（随附“展厅播放器
黑屏”样例，7 种故障、8 项检查），维修员录入实测读数、最多登记一次重启，
网页用极小极大决策 DP 推荐下一步，使**查明故障的最坏剩余耗时最短**。

## 功能与对应需求

| 需求 | 实现 |
| --- | --- |
| Flask 排查页 + 载入 JSON 故障表 + 黑屏样例 | 服务端从 `data/black_screen.json` 载入；页面可再上传自己的 JSON；`GET /api/table/sample` 下载样例 |
| 最多 8 故障 / 10 检查 | 载入时强校验数量上限、id 唯一、预期读数矩阵完整 |
| 各故障在每项检查的预期读数、检查耗时、阶段、重启耗时 | 页面矩阵逐格列出；检查带 `重启前/重启后` 徽标与耗时；顶部/侧栏显示重启耗时 |
| 录入实测读数 | 每行输入框 + 预期值 `datalist`，可自由输入；回车/失焦保存 |
| 最多登记一次重启 | `POST /api/restart` 第二次返回 `409 RESTART_LIMIT`，页面按钮随之消失 |
| 推荐下一步，最坏剩余耗时最短 | `app/planner.py` 在 `(候选故障集合, 已做检查掩码, 是否已重启)` 状态上做极小极大 DP |
| 后续检查随读数调整 | 每录入一条即重新计算；推荐卡还可展开“不同读数后的下一步”预案；测试按推荐策略对每种故障仿真 |
| 重启也计时 | DP 把 `restart_seconds` 计入最坏耗时；侧栏有已发生耗时、最坏总耗时和重启正计时 |
| 重启后不能补做重启前检查 | 前端禁用未录入的 pre 行；后端对“重启后首次写入 pre 检查”返回 `409 PRE_CHECK_MISSED` |
| 更正旧读数保留重启状态和其他读数 | 读数按检查 id 局部 `PUT`，案例状态在服务端；清空/更正均不影响其他键与重启标记 |
| 只剩一种故障报结果 | 绿色结果卡，给出故障编号、名称与处置建议 |
| 读数与所有故障不符提示核对 | 红色提示卡，指出哪些取值不在任何故障预期中，或说明是组合矛盾；对应输入框标红 |
| 无法保证查明时列出分不清的故障组 | 按“当前仍可达的未做检查”的预期读数签名做等价分类，输出大小 ≥2 的组（样例中立刻重启会得到 3 组） |
| 申请换件的最小抗漏看依据单 | 唯一故障后勾选可外发的已保存读数，服务端枚举**条数最少**子集，保证设备方用同一故障表按原规则“看全或漏看任意一条”都只剩该故障；做不到则列出仍混淆的故障、暂不出单；下载 JSON 仅含 `fault_id` 与入单的 `check_id/value`；表/读数/勾选范围变化即判预览失效并停用旧单下载（见下节） |
| Docker Compose 启动 | `Dockerfile` + `docker-compose.yml` + `/healthz` 健康检查 |

## 快速开始

### 方式一：Docker Compose（推荐现场使用）

```bash
docker compose up --build
# 打开 http://localhost:8000
# 若 8000 被占用： HOST_PORT=8080 docker compose up
```

Compose 以只读方式挂载 `./data`。替换 `data/black_screen.json` 后
`docker compose restart`（或 `up --build`）即可换表。

### 方式二：本地 Python 运行

```bash
python3 -m pip install -r requirements.txt
python3 wsgi.py                 # 或 gunicorn -w 1 --threads 8 -b 0.0.0.0:8000 wsgi:application
```

运行测试：

```bash
python3 -m pip install pytest
python3 -m pytest               # 54 passed
python3 scripts/smoke.py        # 需先在 8000 端口启动服务；42 项 HTTP 断言
```

可选的真实浏览器端到端自测（覆盖“漏读一条”和“预览后改值”两项人工自测，
会真实触发下载并校验文件）：

```bash
python3 -m pip install playwright && python3 -m playwright install chromium
python3 scripts/ui_evidence_demo.py http://127.0.0.1:8000/
```

## 换件依据单（外发证据）规则

排查状态为唯一故障 `F` 后，排查页结果卡下方出现“📦 换件依据单”面板，
列出全部已保存读数供勾选“可外发”范围 `U`。服务端 `app/evidence.py`：

1. 用与排查引擎**完全相同**的 `planner.evaluate_readings` 归一匹配规则
   计算候选故障，不另搞一套；
2. 先校验用尽 `U` 时“看全 `U`”和“`U` 漏掉任意一条”是否都只剩 `F`。
   由于读数越多候选集只缩不增、且 `F` 与每条已保存读数相容，若 `U`
   过不了，任何子集都过不了 —— 此时返回 `feasible=false`，按
   “看全 / 漏看某条”各情形取并集，列出仍可能混淆的其他故障，不签发
   下载 token、页面不出下载按钮；
3. `U` 可行时，按条数从小到大枚举子集（检查 ≤10，组合数可忽略），
   第一个通过同样抗漏看校验的即**条数最少**依据单，同条数按故障表中
   检查顺序稳定取前。

样例表上的结论（可用于演示）：

- **F3 电源适配器故障**：C1=不亮、C2=全无、C3=无声 各自都唯一指向 F3，
  三条全勾时最小单为 **C1+C2**（漏看任一条，另一条仍唯一锁定 F3）；
- **F7 播放器系统死机**：最小单为 **C2+C3**（蓝灯闪烁 / 异响或狂转）；
- F1/F2（只差 C5 E07/E08）、F4/F5（只差 C8）、F5/F6（只差 C4）等
  存在“不可替代的关键一条”，漏看该条就会放回相邻故障，因此**任何
  可外发组合都无法满足抗漏看**，页面如实列出 F2 等混淆对象并暂不出单。

下载文件 `evidence-<故障编号>.json` 的全部内容只有两个顶层字段：

```json
{
  "fault_id": "F3",
  "readings": [
    {"check_id": "C1", "value": "不亮"},
    {"check_id": "C2", "value": "全无"}
  ]
}
```

**一致性 / 防旧单误用**：`/api/state` 与预览都带故障表、已保存读数的
SHA-256 指纹；预览还记录当时的勾选范围与一次性下载 token。之后：

- 更换/恢复故障表、录入/更正/清空读数 → 指纹变化；
- 勾选/取消勾选 → 勾选范围变化；

页面立即显示“预览已失效，请重新生成；旧单下载已停用”，下载按钮
`disabled` 并把旧预览置灰。即使绕过页面直接请求，`POST /api/evidence/download`
也会重新比对指纹与（请求体中的）当前 `check_ids`，不一致返回
`409 EVIDENCE_STALE`；token 不存在（重启/换表/重置）返回
`404 EVIDENCE_TOKEN_NOT_FOUND`。

## JSON 故障表格式

```json
{
  "title": "展厅播放器黑屏故障排查表",
  "restart_seconds": 90,
  "faults": [
    {"id": "F1", "name": "系统存储松动", "hint": "重新插拔 SSD"}
  ],
  "checks": [
    {
      "id": "C5",
      "name": "重启前面板故障代码",
      "phase": "pre",
      "seconds": 30,
      "detail": "黑屏当下查看，重启后会被清掉",
      "options": ["E07", "E08", "无代码"],
      "expected": {"F1": "E07", "F2": "E08"}
    },
    {
      "id": "C6",
      "name": "重启后开机 Logo",
      "phase": "post",
      "seconds": 60,
      "expected": {"F1": "卡在Logo", "F2": "卡在Logo"}
    }
  ]
}
```

- `phase`：`pre`/`重启前` 或 `post`/`重启后`（也接受 `before`/`after` 等写法）。
- `expected` 必须覆盖每个故障；读数比较做 NFKC、去空白、英文大小写不敏感与
  纯数字等价（`12.0` 与 `12` 相同）。
- 兼容中文键名（`故障/检查/阶段/耗时/预期读数/重启耗时` 等）以及
  “故障为行、检查为列”的矩阵写法（`faults[].readings`）。
- 限制：故障 ≤ 8、检查 ≤ 10（校验报错会逐条中文列出）。

## 推荐算法说明

状态由“仍一致的候选故障 + 已完成检查掩码 + 是否已重启”唯一确定。每个状态的
合法动作：

1. 做一项当前阶段允许、且对候选集有区分度的未做检查，代价为其 `seconds`，
   随后按不同预期读数进入不同子状态，取各分支最坏值；
2. 未重启时可重启，代价 `restart_seconds`，之后未做的 pre 检查永久不可用、
   post 检查解锁；
3. 停止并接受当前歧义。

递推：`V(s)=min_a [cost(a)+max_o V(s_o)]`，单故障状态 `V=0`。状态空间至多
`2^8 × 2^10 × 2`，带记忆化后毫秒级完成。

为了在“无法保证查明”时仍给出合理的尽力推荐，停止动作的代价设为
`BIG·(|C|-1)`，其中 `BIG = 全部检查与重启耗时之和 + 1`，大于任何真实路径耗时。
因此：

- 只要存在保证唯一查明的策略，DP 选出的就是**最坏剩余耗时精确最小**的策略，
  此时 `guaranteed=true`、`worst_remaining_seconds` 即所求秒数；
- 不存在保证策略时，优化目标退化为“先最小化最坏情况下残留的分不清故障数，
  再优化耗时”，页面会明确警示并列出等价故障组，不谎称能查明。

“能否保证查明”与静态等价分类完全一致：未重启时所有未做检查仍可达
（pre 现在做、post 重启后做）；已重启时只剩未做的 post 检查。测试用 300 张
随机表校验了该不变量。

## HTTP API

页面使用有状态接口（签名 cookie 中的 `case_id` 关联服务端内存案例）：

- `GET  /api/state`：当前表、状态与完整分析
- `PUT  /api/readings/<check_id>`，body `{"value": "..."}`：录入/更正一条读数
- `DELETE /api/readings/<check_id>`：清空一条（`touched` 保留，仍可更正）
- `POST /api/restart`：登记唯一一次重启
- `POST /api/reset`：清空本案例（保留故障表）
- `POST /api/table/load`：载入自定义 JSON（JSON 对象或 multipart `file`）
- `GET  /api/table/sample`：下载当前服务端表文件
- `POST /api/analyze`（别名 `/api/recommend`）：无状态分析，
  body `{"table": {...可选...}, "readings": {"C2": "..."}, "restarted": false}`
- `POST /api/evidence/preview`：依据单预览，
  body `{"check_ids": ["C1", "C2", ...]}`。当前不是唯一故障返回
  `409 FAULT_NOT_UNIQUE`；勾选了未保存/不存在的检查返回
  `400 INVALID_SELECTION`。成功时可行单含 `token`、最小 `sheet`
  （仅 `fault_id/readings`）与逐条漏看复核 `verification`；不可行时
  `feasible=false` + `confusable_faults`，不签发 token。
- `POST /api/evidence/download`：body `{"token": "...", "check_ids": [...]}`
  （`check_ids` 可选，用于严格比对勾选范围）；一致时以附件下载最小
  JSON，不一致 `409 EVIDENCE_STALE`，token 失效 `404 ...NOT_FOUND`。
- `GET /api/evidence/download/<token>`：同一文件的直接链接（只比对
  故障表+读数指纹；勾选范围一致性由页面停用按钮保证）。

## 已知限制 / 未完成项（如实说明）

- 开发沙箱内**没有 Docker daemon / socket，也无 root 与可用 user namespace**，
  因此 **`docker compose up --build` 未能在本机真正执行**；已用 PyYAML 校验
  `docker-compose.yml`（含 `${HOST_PORT:-8000}` 插值），并用与 Dockerfile
  `CMD` 完全相同的 gunicorn 命令（`-w 1 --threads 8`）在宿主机跑通
  42 项真实 HTTP 冒烟。有 Docker 的机器上按上文命令即可启动；本次新增功能
  没有增加任何 Python/系统依赖。
- 案例状态与依据单 token 保存在**进程内存**（单 worker 多线程），重启容器会
  丢失排查进度并使旧 token 失效（下载接口返回 404，页面提示重新生成）；
  面向单展厅/单人使用足够，多副本部署需换共享存储或改用无状态接口。
- 已用 Playwright + headless Chromium 做过真实浏览器验证（勾选、blob 下载、
  漏看一条复核、预览后改值/改勾选范围的停用与 409），脚本见
  `scripts/ui_evidence_demo.py`；该脚本依赖可选的 Playwright，未纳入 pytest。
- 读数匹配为归一化精确匹配（含大小写/数字宽容），未实现模糊匹配与量纲换算。
- “抗漏看”目前只保证**漏掉恰好一条**入单读数仍唯一；漏掉两条及以上不在
  需求保证范围内（条数最少的两元素单在漏掉一条后只剩一条读数）。
