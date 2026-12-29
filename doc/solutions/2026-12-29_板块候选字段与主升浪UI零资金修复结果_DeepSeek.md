# 2026-12-29 板块候选字段与主升浪 UI／零资金修复结果（DeepSeek）

## 0. 交付结论

- 任务书：`doc/solutions/2026-12-29_板块候选字段与主升浪UI零资金修复任务书_DeepSeek.md`
- 开工前已读 `AGENTS.md`；全程未停止／重启生产策略，未关闭 GUI，未发起真实 GM 调用，未下单，未改写 2026-12-29 现场产物，未 commit/push。
- 三个工作包均**完成离线修复与离线测试**；生产重启、下一次真实扫描、真实账户只读取证、真实浏览器实测均**未执行**（原因见各包与总表），不得表述为“生产已恢复”。

---

## 工作包 A：板块轮动参考候选字段链路

### A.1 根因证据

**已证实（运行版本错位）：**

| 对象 | 路径 | SHA-256 | mtime |
|---|---|---|---|
| 工作区策略 | `strategies/sector_rotation_ma5.py` | `36942a02ad7bcb9d406e518cc568364844605767496466d2cf076119924c19f0` | 2026-12-29 10:26:01 |
| 驱动 writer | `execution/auto/gm_main_sector_rotation.py` | `9b38c7d6a40fb07c1c14e9c0ba6fa6002838b8d9c62514b37dab5541f31be20f` | 2026-12-28 15:51:02 |
| 生产部署壳 | `C:\Users\Lenovo\.gszq\projects\842bcd59-013d-11f2-a35e-98fa9b8df5e7\main.py` | `51a6c11b4807b252fdf94360a6623678588e8c24e84396d0acb23b49dbe87d0a` | 2026-12-27 15:44:40 |
| UI 数据层 | `core/sector_rotation_ui.py` | `775ba4c3544c14559b9d9feedf16e5e3f70457b0bdf346d6bfbc751db1c0ee8a` | 2026-12-29 10:23:35 |

- 部署壳通过 `importlib.util.spec_from_file_location` 加载 `E:\superTrader\execution\auto\gm_main_sector_rotation.py`；后者在模块顶部 `from strategies.sector_rotation_ma5 import (..., run_scan)`，启动时一次性加载策略模块。
- `Get-CimInstance Win32_Process` 只读核查：板块轮动生产进程 **PID 16172** 创建于 **2026-12-29 09:04:09**，命令行指向上述部署壳（token 已省略，不写入证据）；**早于** `strategies/sector_rotation_ma5.py` 的 mtime **10:26:01**。
- 因此运行进程内存中加载的是 10:26 之前、尚未含 `launch_signals／offensive_signals` 的旧模块；15:35:43 的 `t_io/state/sector_rotation_ma5/scan_latest.json` 实测 keys 仅为：
  `version/as_of/generated_at/entry/exit_rule/sentiment/top_boards/signals/diagnostics`，与旧版本完全一致。
- 工作区当前策略：`generate_signals()` 已返回 `launch_signals`（含逐项 `fail_reasons`），`run_scan()` 在防御覆盖前保存 `offensive_signals = list(res.get("signals") or [])`，覆盖后写 `res["offensive_signals"]` 与 `n_offensive`；顺序上不会把防御结果误当进攻候选。
- 驱动 writer：`_write_json(sdir / "scan_latest.json", {k: v for k, v in res.items() if k != "config"})`，**无字段白名单**，新增字段可原样透传。
- `core/sector_rotation_ui.py` 已保留 `offensive_present/launch_present` 字段缺失判定；`web/app.js` 已有“旧版扫描缺字段” vs “真实空列表”的区分，本次未改 UI 语义。

**尚未证实／边界：** 未向生产进程注入 introspection，未读取其内存模块对象；以上由启动命令、启动时刻、源码 mtime、部署壳加载路径与 15:35 产物结构共同证明版本错位。

### A.2 修改文件清单

- 生产代码：**无修改**（工作区策略／驱动／UI 代码已具备所需字段和语义，不为制造 diff 重写）。
- 仅补回归测试：
  - `tests/phase3/gm_main_sector_rotation_driver.py`：新增沙箱扫描持久化 `launch_signals／offensive_signals／fail_reasons` 及 pending 不混入参考候选的用例。
  - `tests/phase3/test_gm_main_sector_rotation.py`：接入新驱动用例；驱动用例总数 13→14。
  - `tests/phase3/test_sector_rotation_ui.py`：新增字段存在且为空数组时 `present=true`、真实 `0`，区别于旧版缺字段用例。
  - `tests/phase3/test_sector_rotation_ma5.py`：弱势区用例补断言 `launch_signals` 存在且为 `[]`。

### A.3 最小 diff（测试）

```python
# tests/phase3/gm_main_sector_rotation_driver.py（新增离线用例）
latest = json.loads((sdir / "scan_latest.json").read_text(encoding="utf-8"))
self.assertEqual(latest.get("offensive_signals"), res["offensive_signals"])
self.assertEqual(latest.get("launch_signals"), res["launch_signals"])
self.assertEqual(latest["launch_signals"][0]["fail_reasons"],
                 res["launch_signals"][0]["fail_reasons"])
pending = json.loads((sdir / "pending.json").read_text(encoding="utf-8"))
self.assertEqual([x["code"] for x in pending["buy"]], ["601398"])  # 仅防御正式 signals
```

```python
# tests/phase3/test_sector_rotation_ui.py（新增用例）
d["offensive_signals"] = []
d["launch_signals"] = []
v = U.build_view(self.root, now=self.now)
self.assertTrue(v["scan"]["offensive_present"])
self.assertTrue(v["scan"]["launch_present"])
self.assertEqual(v["scan"]["offensive_signals"], [])
self.assertEqual(v["scan"]["launch_signals"], [])
```

### A.4 隔离测试

- 驱动子进程在临时沙箱 `gm_srot_smoke_*` 中执行，假 `gm.api` 注入，未授权真实 GM 调用计数必须为 0；测试前后比对生产 `t_io/state/sector_rotation_ma5/` 元数据不变。
- 真实执行命令与结果：
  ```bash
  python -m unittest tests.phase3.test_sector_rotation_ma5 tests.phase3.test_sector_rotation_ui tests.phase3.test_gm_main_sector_rotation
  ```
  退出码 **0**；`Ran 51 tests in 2.751s` / `OK`。
- 静态守卫：
  ```bash
  python -m unittest tests.phase3.test_architecture_guards tests.phase3.test_http_pool_shared
  ```
  退出码 **0**；`Ran 37 tests in 5.723s` / `OK`。
- 全量 `python scripts/run_regression.py`（含 `--fast`）：**未执行**。原因：GUI 进程 PID 7572 于 16:20:26 在线、两个生产策略进程亦在线，不满足 AGENTS 的“GUI 已退出、工作区静止”窗口；未自行关闭 GUI。

### A.5 语义验收

- 缺字段 ≠ 真实 0：旧版缺字段时 `offensive_present/launch_present=False`（原有测试保留）；字段存在且为 `[]` 时 `present=True`、`n=0`、数组为 `[]`。
- 参考候选 ≠ 正式下单信号：驱动用例断言 `pending.buy` 只取 `signals`；策略端到端用例中弱势区 `signals=[]` 而 `offensive_signals` 非空，以及防御 `signals` 与 `offensive_signals=[]` 两向均不串用。
- 防御覆盖前保存：`run_scan()` 先捕获 `offensive_signals` 再执行 `weak_paused` 防御覆盖，未反向把防御结果当进攻候选。

### A.6 未解决项与生产验收步骤

- **未解决项**：
  1. 生产重启与下一次真实扫描未执行：当前进程仍加载旧模块，`scan_latest.json` 仍为旧结构，UI 仍显示“旧版扫描缺字段”。
  2. 可选小项 A3「防御候选全集（3 条过滤前候选）」**未实现**：未新增独立参考字段，UI 仍只展示正式 `signals` 的 3→1 结果；不声称已提供防御全集。
- **生产验收步骤（需 owner 授权维护窗口）**：
  1. owner 授权后重启板块轮动策略进程（PID 16172 对应项目），核对新进程启动命令、启动时间和加载文件路径；记录重启后 `strategies/sector_rotation_ma5.py` 哈希仍为工作区版本。
  2. 等待下一次真实生产扫描自然生成新 `scan_latest.json`，不手工补造。
  3. 验证新 scan 含 `launch_signals`、`offensive_signals` 及 `launch_signals[].fail_reasons`，内容与策略输出一致；`pending.buy` 仍只来自正式 `signals`。
  4. 核对 UI 数据层 `launch_present/offensive_present=True`；字段存在且为空数组时显示真实 0；非空时展示参考候选且与 scan 一致。
  5. 若仍缺字段，继续查实际加载链路（进程模块路径／启动时间／部署壳缓存），不得再次只以“需要重启”收尾。

---

## 工作包 B：主升浪 followup UI 跨天与迟到文件刷新

### B.1 根因证据（静态已证实，浏览器实测未做）

- 原 `web/app.js` `_mwSyncFollowupDates()`：只要旧 `sel.value` 仍在日期列表中就优先保留旧值，`latest` 变化时不会切回最新。
- 原 `renderMainWaveAuto()` 末尾仅 `if (!_mwFollowupCur) loadMainWaveFollowup(false)`：已有旧 followup 时不再检查 latest 变化，也不强制刷新。
- 原 `loadMainWaveFollowup()` 使用 60 秒前端缓存且无请求序号／日期校验；`renderMainWaveFollowup()` 会把下拉框强制改回响应日期，存在旧响应覆盖新选择风险。
- 原 `switchAutoStrategy()` 同时调 `loadMainWaveAuto(true)` 和 `loadMainWaveFollowup(false)`，与渲染路径可能重复拉取。
- 修改后：现有 auto 10s 轮询、后端 `_MW_FOLLOWUP_TTL=30s`、前端 `MAIN_WAVE_FOLLOWUP_CACHE_MS=60000` 均未改；未改动 `_TTL_REGISTRY` 相关常量。

### B.2 修改文件清单

- `web/app.js`：
  - 新增 followup 状态：`_mwFollowupMode`（`latest`/`history`）、`_mwFollowupLatest`、`_mwFollowupReqSeq`、`_mwFollowupInflight`。
  - `_mwSyncFollowupDates` 改为按模式维护选择，并在历史模式显示「已有新日期」提示。
  - 新增 `_mwFollowupOnAutoPayload(d)`，放在 `renderMainWaveAuto` 的 `sig === _mwAutoSig` 去重**之前**，确保 latest 变化/迟到文件不会被提前 return 吃掉。
  - 新增 `onMainWaveFollowupDateChange`、`switchMainWaveFollowupToLatest`；用户选回最新日期即恢复 auto 跟随。
  - `loadMainWaveFollowup` 支持显式 `force` 与 `{date}` 选项；请求序号 + 返回时选择校验防竞态；同日期在途请求合并；`available=false`/失败不写 60s 缓存，下一次轮询可重试。
  - `renderMainWaveFollowup` 不再把历史查看日期写回 select，也不把历史日期当 latest。
  - `switchAutoStrategy` 去掉重复的 `loadMainWaveFollowup(false)` 调用，由 auto 载荷统一触发首次/新日期加载。
  - 版本串更新 `app_boot_20261229h`。
- `web/index.html`：
  - `mwFollowupDate` 的 `onchange` 改为 `onMainWaveFollowupDateChange()`。
  - 新增轻量提示元素 `<span id="mwFollowupNewDateHint">`（保留原有 DOM id／样式，不改其他面板）。
  - `app.js?v=20261229h` 与版本串对齐。
- 新增 `tests/phase3/test_main_wave_followup_ui.js`（Node DOM 桩，提取 app.js 真实函数执行）。

### B.3 最小 diff（关键逻辑）

```js
function _mwFollowupOnAutoPayload(d) {
  const prevLatest = _mwFollowupLatest;
  const want = _mwSyncFollowupDates(dates, latest || prevLatest || "");
  const latestChanged = !!(latest && latest !== prevLatest);
  if (_mwFollowupMode === "latest") {
    const cur = _mwFollowupCur;
    const need = latestChanged || !cur || cur.date !== want || !cur.available;
    if (need) loadMainWaveFollowup(latestChanged || !cur, { date: want, source: "auto" });
  } else if (!_mwFollowupCur || _mwFollowupCur.date !== current) {
    loadMainWaveFollowup(false, { date: current, source: "auto_history" });
  }
}
```

```js
const reqSeq = ++_mwFollowupReqSeq;
const d = await apiCall("load_main_wave_followup", date);
if (reqSeq !== _mwFollowupReqSeq) return d;              // 旧响应晚到不覆盖
const selNow = document.getElementById("mwFollowupDate");
if (selNow && selNow.value && selNow.value !== date) return d;
renderMainWaveFollowup(d, date);
```

### B.4 隔离测试

- `node tests/phase3/test_main_wave_followup_ui.js`：退出码 **0**，共 **22** 项断言通过。覆盖：
  - 初次 latest=A 展示 A 且只请求一次；
  - 自动跟随 A→B 强制请求 B；
  - 用户固定历史 A 后 latest=B 仍停留 A、出现提示、不额外请求；
  - 从历史切回 latest 展示 B；
  - A 请求晚于 B 返回不覆盖 B；
  - latest 多次轮询不变不额外请求；
  - 缺文件/接口失败显示可读状态、不伪造 0；
  - 同日迟到 followup 文件下一次轮询刷新；
  - 60s 缓存内普通读取不重复请求、force 刷新绕过旧缓存；
  - 源码接线守门（auto 去重前同步、无重复无条件 followup 调用）。
- `python -m unittest tests.phase3.test_main_wave_ui`：退出码 **0**，`Ran 4 tests in 0.104s` / `OK`。
- 静态守卫 37 项通过（命令同 A.4）。
- **浏览器实测：未做**。原因：环境 GUI 正在在线运行（PID 7572），任务禁止关闭 GUI／操作生产账户，本任务未进行真实浏览器点击验证；以上为 **Node DOM 桩** 实测，不是浏览器实测。静态定位与实测证据已分开。

### B.5 语义验收

- 静态定位 ≠ 浏览器实测：Node DOM 桩已验证真实 JS 函数逻辑，但浏览器行为仍待 owner 授权窗口验证。
- 跟随 latest ≠ 强制跳出历史查看：`_mwFollowupMode` 显式记录模式；history 模式轮询只更新提示不切日期，选回最新才恢复 auto。
- 缺文件／失败不显示成 0：不可用/异常只渲染“无后续股记录/读取失败”文案，摘要清空，不出现“0 只”。

### B.6 未解决项与生产验收步骤

- **未解决项**：真实浏览器／WebView2 实测未做；GUI 需重启后才能加载新 JS（版本串 `20261229h` 用于避免缓存）。
- **生产验收步骤**（owner 授权后）：
  1. 重启 GUI，确认页面加载 `app.js?v=20261229h`。
  2. 只读观察：当前 latest 正常展示；模拟/等待新日期 followup 出现，自动跟随切到新日期并刷新；同一天迟到文件出现后 10s 轮询能刷新。
  3. 手动选择历史日期，等待跨天/新 latest，确认仍停留历史日期且出现提示，未被轮询强制跳走；再切回最新日期正常展示。
  4. 快速切换日期，确认先发后到的旧响应不覆盖新选择。
  5. 不点击任何交易按钮、不操作生产账户。

---

## 工作包 C：主升浪账户资金解析与 pending 防误消费

### C.1 根因证据（已证实部分 / 待证实部分）

**已证实的现场事实：**

- 生产主升浪进程 **PID 6300** 创建于 **2026-12-29 09:04:15**，命令行指向 `C:\Users\Lenovo\.gszq\projects\f07270e0-0286-11f2-8941-98fa9b8df5e7\main.py`（token 已省略）。
- 部署壳 SHA-256 `a2dcfafeb6e24f93736a8f07daa60fccbe76184c440b644cbc09c0e2f51b0611`（mtime 2026-12-28 14:48:59），常量 `_STRATEGY_ID = "f07270e0-0286-11f2-8941-98fa9b8df5e7"`，与 `t_io/state/main_wave/live_status.json` 及进程命令行字段一致；部署壳加载 `E:\superTrader\execution\auto\gm_main_main_wave.py`。
- 当前 `live_status.json`（ts `2026-12-29 15:01:01.114000+08:00`）实测：
  `account_ok=true`、`total_capital=0.0`、`cash={"available":0.0,"nav":null}`、`positions={}`。
- 旧解析器 `parse_cash` 仅在 raw 为可转数值或 dict 中 `available/available_cash/cash` 存在数值时才会把 `available` 设为数字；若 schema 未识别应序列化为 `None`，不是 `0.0`。因此现有产物说明**旧解析器至少识别到了数值 0.0**（不是纯缺字段 fallback 0 的形态）。
- 旧代码缺陷静态已核实：
  - `compute_total_capital` 对 `available` 使用 `or 0.0`，缺字段可静默变 0；
  - `_account_snapshot` 只要无异常即 `ok=true`，不区分 schema 未知与真实零；
  - `execute_open_orders` 在 `avail is None` 时**提前 return**，纯卖腿也会被阻断；
  - `total_cap <= 0` 只追加 skipped，随后仍写 `pending.consumed_on` 和 `open_executed`，存在买队列被误消费风险。

**尚未证实／根因边界：**

- 工作区未发现该策略 GM 终端原始 stdout/stderr 日志，也未取得 `context.account().cash()` 的原始返回对象／字段名／类型；离线阶段禁止真实 GM 调用。
- 现有证据无法区分：① 独立模拟账户确实零资金／未入金；② SDK/账户绑定返回了数值 0；③ 上游把该字段置 0 的初始化问题。根因**待证实**，需 owner 在授权只读窗口采集原始 `cash/positions` schema（脱敏，不暴露 token／完整资金账号）。
- 代码修复不依赖猜根因：无论真实零、schema 未知还是查询失败，均按显式状态准确展示并禁止买入。

### C.2 修改文件清单

- `execution/auto/gm_main_main_wave.py`：
  - `parse_cash` 返回 `{available, nav, schema_ok, reason}`，未识别 schema 保持 `None`；保留数字／`available`/`available_cash`/`cash` 兼容。
  - `compute_total_capital` 在 `available` 缺失／未识别时返回 `None`（不再 `or 0.0` 静默造 0）；有效 nav 语义不变；无有效 nav 时现金＋持仓市值语义不变。
  - 新增 `CAPITAL_OK/ZERO/UNKNOWN/ERROR`、`_capital_status_of`、`_account_status_fields`；`_account_snapshot` 返回 `capital_status/capital_reason/capital_ok`，未知时 `total_capital=None`。
  - `execute_open_orders`：
    - 先处理卖腿，纯卖队列不被买入资金无效阻断；
    - 有买单且 `capital_ok=False`（zero/unknown/error）时：0 买入委托、记录 `buy_abort_capital`（含 `capital_status/capital_reason/codes/sold`）、不写 `consumed_on`、不写 `open_executed`；若卖腿已成交，仅从剩余 `pending.sell` 移除已卖代码，`pending.buy` 原样保留；
    - 账户查询失败时除既有 `open_abort_account` 外，有待买也记 `buy_abort_capital`；
    - 纯卖队列（无待买）仍按既有路径处理并消费 pending；
    - 资金恢复后未消费 pending 可重新进入检查，按既有槽位／限价规则下单，消费后二次调用不重复下单。
  - `init` 与 `on_bar` 写入的 `live_status` 统一带 `capital_status/capital_reason/capital_ok`；未知/失败 `total_capital=None`，真实零保留 `0.0`；查询失败也写 `account_ok=false` 状态（不再只打日志）。
- `core/main_wave_ui.py`：
  - 新增 `_capital_view`：显式状态透传；旧版 live_status 无 `capital_status` 且 total>0 视为 ok，total=0/缺失视为 **unknown**（不冒充真实 0）；unknown/error 时 `total_capital/cash_available=None`。
  - 输出 `account.capital_status/capital_reason/capital_ok`。
- `web/app.js`：
  - `renderMainWaveAuto` 显示资金状态徽标：`资金有效` / `真实零资金（禁止买入）` / `资金未知（禁止买入）` / `账户读取失败`；未知/失败不显示 0；真实零显示 0。
  - 版本串 `app_boot_20261229h`。
- `web/index.html`：`app.js?v=20261229h`。
- 新增 `tests/phase3/test_gm_main_main_wave_account.py`（离线，假 `gm.api` + 临时目录 + 生产目录元数据前后比对）。

### C.3 最小 diff（关键逻辑）

```python
# parse_cash：schema 未识别不伪造 0
return {"available": None, "nav": None, "schema_ok": False,
        "reason": reason if avail is None else "ok"}

# _account_snapshot
status, reason = _capital_status_of(cash, positions, prices, total_raw)
total = total_raw if status in (CAPITAL_OK, CAPITAL_ZERO) else None
return {"ok": True, ..., "total_capital": total,
        "capital_status": status, "capital_reason": reason,
        "capital_ok": bool(status == CAPITAL_OK)}
```

```python
# execute_open_orders：资金不可交易禁止买入且不消费 pending 买项
if not cap_ok or cap_status != CAPITAL_OK:
    result["ok"] = False
    result["error"] = "capital_" + str(cap_status or CAPITAL_UNKNOWN)
    result["buy_aborted"] = True
    result["skipped"].append("buy_abort_capital:" + str(cap_status or CAPITAL_UNKNOWN))
    _append_event({"event": "buy_abort_capital", "date": today, ..., "codes": codes, ...})
    if sold_codes:
        pending["sell"] = [c for c in (pending.get("sell") or [])
                           if str(c).split("_")[0] not in sold_codes]
        _write_json(pfp, pending)
    return result
```

### C.4 隔离测试

- 命令：
  ```bash
  python -m unittest tests.phase3.test_gm_main_main_wave_account
  ```
  退出码 **0**；`Ran 15 tests in 0.810s` / `OK`。测试全部在 `mw_acct_test_*` 临时目录＋进程内假 `gm.api` 运行，每例 tearDown 断言生产 `t_io/state/main_wave/` 元数据未变；假 SDK 未授权真实调用。
- 覆盖任务书 C4 13 项：数字/dict 解析；真实现金 0+无持仓→zero；现金字段缺失→unknown 且 total=None；未知 dict/对象 schema 不当 0；有效 nav 语义；无 nav 时现金+持仓市值；持仓市值非 0 且现金 0→ok 不误判零；待买+真实零→0 委托、pending 未消费、无 open_executed；待买+未知/查询失败→同上；纯卖队列在资金未知/持仓无法估值时仍卖出；混合队列卖腿成交+买腿中止+pending 买保留；资金恢复后 pending 重试且只下一次单；init/on_bar live_status 三态区分；真实 GM 调用数 0。
- 关联测试：
  - `python -m unittest tests.phase3.test_main_wave_ui` 退出码 **0**，4 tests OK（含新增 UI 资金四态语义测试在 C 文件中的 `TestMainWaveUiCapitalSemantics` 也随 C 命令通过）。
  - `node tests/phase3/test_main_wave_followup_ui.js` 退出码 **0**，22 项通过。
  - 静态守卫 37 tests OK。
- 全量 `python scripts/run_regression.py`：**未执行**（GUI 在线 PID 7572 + 两策略进程在线，不满足窗口）。

### C.5 语义验收

- 真实 0 ≠ 未知：`CAPITAL_ZERO`（`total_capital=0.0, capital_ok=false`）与 `CAPITAL_UNKNOWN`（`total_capital=None, reason=available_missing`）在 live_status、UI 数据层、UI 徽标、执行层均分开。
- 查询成功 ≠ 资金可交易：`account_ok=true` 仍可配 `capital_status=unknown/zero`、`capital_ok=false`；执行层必须看 `capital_ok/capital_status`。
- 中止买入 ≠ 已消费／已成交：资金无效中止路径不写 `consumed_on`、不写 `execution`、不发 `open_executed`，仅写 `buy_abort_capital`；pending.buy 原样保留。
- 纯卖队列不误伤：卖腿先于买入资金判断执行；买队列为空时资金无效仍完成卖出与既有消费流程。
- 未改动 comp 45、买点、仓位计算、交易阈值。

### C.6 未解决项与生产验收步骤

- **未解决项**：
  1. 真实账户根因未证实：需 owner 在授权只读窗口打印该策略 `account().cash()` / `positions()` 原始返回的**字段名与类型**（脱敏，勿含 token/完整资金账号/凭证），确认是真实零还是 schema／绑定问题。
  2. 生产策略进程（PID 6300）仍运行旧代码，live_status 目前仍是旧格式；新代码需重启后生效。
  3. GUI（PID 7572）仍运行旧前端/后端缓存；重启后新 UI 才能显示资金状态徽标；当前旧 live_status（无 capital_status 且 total=0）在新 UI 数据层会显示“资金未知”，不会冒充 0，这是预期保守行为。
- **生产验收步骤（需 owner 授权）**：
  1. owner 授权维护窗口重启主升浪策略进程，核对启动命令、时间、部署壳与 `execution/auto/gm_main_main_wave.py` 哈希。
  2. 观察下一次状态刷新：核对 `live_status` 的 `strategy_id`、`account_ok`、`capital_status`、`capital_reason`、`capital_ok`、`total_capital/cash` 一致。
  3. 若真实为 0：验收结果为 UI 显示“真实零资金（禁止买入）”、买入队列不委托且不消费 pending；不得为让 UI 有数字而伪造资金。
  4. 若真实非 0：核对原始返回字段名/类型、解析结果、UI 数值三者一致后，才认定 schema 修复；否则继续按只读证据排查。
  5. 验证有 pending 买且资金无效时 `consumed_on=null`、无 `open_executed`；资金恢复后能按既有规则重试；纯卖腿照常执行。

### C.7 验收 4.3 补修：真实 on_bar 恢复重试（2026-12-29 追加）

- 缺陷：`on_bar` 进入买入窗口先写 `context._mw_executed_today = today`，`execute_open_orders()` 因 zero／unknown／error 返回 `buy_aborted` 后未复位，导致同一买入窗口后续 bar 不再重试。
- 最小修补（`execution/auto/gm_main_main_wave.py` 仅 `on_bar` 一处）：
  - 保留“进入执行前先标记”的防异常重复下单机制；
  - `execute_open_orders()` 明确返回 `buy_aborted=true` 或 `error=account_snapshot_failed`（下单前失败、确定未发起任何委托）时，复位 `context._mw_executed_today = None`，并记录 `open_retry_allowed` 诊断事件；
  - 混合队列卖腿已成交时，`execute_open_orders()` 已从 `pending.sell` 移除 sold_codes，重试不会重复卖出；
  - 未知异常（可能已部分下单）保持 `_mw_executed_today=today`，仅写 `open_exec_error`，不盲目复位。
- 新增真实 `on_bar` 集成测试（`tests/phase3/test_gm_main_main_wave_account.py`，5 项）：
  - 09:31 零资金中止 → 09:32 恢复 → 买入 1 次、pending 消费、后续 bar 不重复；
  - 09:31 未知资金中止 → 09:32 恢复 → 买入 1 次、pending 消费、后续 bar 不重复；
  - 账户快照失败（未下单）→ 资金恢复后可重试买入 1 次；
  - 混合队列卖腿成交 → 资金恢复后买入 1 次且不重复卖出；
  - 未知异常保守中止不复位、后续 bar 不再调用执行。
- 补修验证（2026-12-29 追加执行）：
  ```bash
  python -m unittest tests.phase3.test_gm_main_main_wave_account tests.phase3.test_main_wave_ui
  # 退出码 0；Ran 24 tests in 2.705s；OK（账户 20 + UI 4）
  python .agent_tmp/accept_mw_capital_retry_20261229.py
  # 退出码 0；ACCEPTANCE_RETRY_ON_BAR=PASS
  # {"buy_orders_after_recovery_on_bar": 1, "consumed_on_after_recovery": "2026-12-29", ...}
  node tests/phase3/test_main_wave_followup_ui.js
  # 退出码 0；共通过 22 项
  python -m unittest tests.phase3.test_architecture_guards tests.phase3.test_http_pool_shared
  # 退出码 0；Ran 37 tests；OK
  ```
- 本次补修仍为离线测试（假 GM、临时目录），未调用真实账户、未重启生产策略。

---

## 7. 统一测试与回归记录

| 命令 | 退出码 | 用例数/结果 |
|---|---:|---|
| `python -m unittest tests.phase3.test_sector_rotation_ma5 tests.phase3.test_sector_rotation_ui tests.phase3.test_gm_main_sector_rotation` | 0 | 51 tests / OK |
| `node tests/phase3/test_main_wave_followup_ui.js` | 0 | 22 项通过 |
| `python -m unittest tests.phase3.test_main_wave_ui` | 0 | 4 tests / OK |
| `python -m unittest tests.phase3.test_gm_main_main_wave_account` | 0 | 20 tests / OK（含 5 项 on_bar 集成） |
| `python -m unittest tests.phase3.test_gm_main_main_wave_account tests.phase3.test_main_wave_ui` | 0 | 24 tests / OK |
| `python .agent_tmp/accept_mw_capital_retry_20261229.py` | 0 | ACCEPTANCE_RETRY_ON_BAR=PASS |
| `python -m unittest tests.phase3.test_architecture_guards tests.phase3.test_http_pool_shared` | 0 | 37 tests / OK |
| `node --check web/app.js` | 0 | 语法通过 |
| `python scripts/run_regression.py` / `--fast` | 未执行 | GUI 进程 PID 7572 在线、生产策略进程在线，不满足 AGENTS 回归窗口；未关闭 GUI |

生产产物元数据：测试全部使用临时目录／沙箱；C 测试每条用例前后断言 `t_io/state/main_wave/` 元数据不变；A 驱动测试断言 `t_io/state/sector_rotation_ma5/` 元数据不变。未手工改写 2026-12-29 的 scan／pending／followup／live_status／成交记录。

---

## 8. 总表

| 工作包 | 根因状态 | 代码修改 | 离线测试 | 生产验收 | 遗留风险 |
|---|---|---|---|---|---|
| A 板块候选字段 | 已证实：生产进程 09:04 启动早于策略源码 10:26 改动，旧模块在内存；writer/UI 工作区代码已具备透传与非空语义 | 生产代码无修改；仅补 4 个测试文件（策略/驱动/UI 回归） | 51 tests / 退出码 0；静态守卫 37 / 0 | 未做：需 owner 授权重启 PID 16172 对应策略并等自然扫描 | 当前生产 scan 仍缺字段；防御候选全集 A3 未实现 |
| B 主升浪 UI 跨天 | 静态已证实：旧选择优先保留、只在无 _mwFollowupCur 时加载、60s 缓存与无竞态校验；真实浏览器行为未实测 | `web/app.js`、`web/index.html`（模式 latest/history、force 刷新、请求序号、提示、去重、版本 20261229h） | Node DOM 桩 22 项 / 0；test_main_wave_ui 4 / 0；守卫 37 / 0 | 未做：仅 Node DOM 桩，未做真实浏览器实测；GUI 未重启 | 真实 WebView2 行为待授权窗口实测 |
| C 主升浪零资金 | 部分证实：live_status 0.0 来自旧解析器可识别数值（非 None fallback），但真实零 vs 账户/SDK 返回 0 未证实，缺原始 SDK schema；on_bar 恢复重试已按验收 4.3 补修 | `execution/auto/gm_main_main_wave.py`、`core/main_wave_ui.py`、`web/app.js`、`web/index.html`、新增离线测试（含 5 项 on_bar 集成） | test_gm_main_main_wave_account 20 / 0；合并 24 / 0；探针 ACCEPTANCE_RETRY_ON_BAR=PASS；Node 22 / 0；守卫 37 / 0 | 未做：需 owner 授权只读原始 cash/positions schema 并在维护窗口重启主升浪进程 | 真实账户根因待证实；生产仍运行旧进程；旧 live_status 在 UI 保守显示未知而非 0 |
