# 18 项基线外回归失败：最小修复任务书（DeepSeek）

> 任务编号：`UI-REGRESSION-20261227-1`
>
> 日期：2026-12-27
>
> 工作目录：`E:\superTrader`
>
> 性质：前端启动标记校正 + 既有测试锚点适配；**不是前端重构，不是策略调整，不并入 OSC-PIT-REBUILD-1-FIX3**
>
> 触发证据：`.agent_tmp/kimi_regression_isolation_1612_full_20261227.log`
>
> 当前全量：3421 项，43 个唯一失败／46 个失败事件；基线内 24，基线外新增 19。本文处理其中 18 个真实失败；剩余 1 项为 `production_tree_write_isolation`，必须通过静止验收窗口解决。

---

## 1. 裁决与最小范围

18 项失败已经归因成三组：

| 组别 | 数量 | 根因 | 最小处置 |
|---|---:|---|---|
| 前端启动版本串 | 14 | `web/index.html` 已引用 `app.js?v=20261227a`，但 `web/app.js` 仍上报 `app_boot_20261224e` | 只把启动标记改为 `app_boot_20261227a` |
| 自动盘逐股盈亏面板 | 1 | 面板 HTML 仍存在；新增的 `switchAutoStrategy()` 已按策略分发加载，旧测试仍要求第一个 `if (tab === "auto")` 后 400 字符内直接出现 `loadAutoPnl();`，形成误报 | 保留现有生产分发逻辑，强化测试以验证 auto tab → 策略分发 → OSC 分支加载账单 |
| 持仓体检表列结构 | 3 | 新增板块轮动 9 列资金槽表也含 `>占总资金`，且位于持仓体检表之前；旧测试用首个同名表头定位，误把 9 列新表当作 21 列体检表 | 给体检测试改用唯一锚点，保留新表和原体检查表的生产 HTML |

**关键结论：后 4 项不得通过删除板块轮动表、恢复旧自动盘分支或修改生产表格来迎合测试。应修正测试定位，并加强行为约束。**

---

## 2. 允许修改的文件

只允许：

1. `web/app.js`
   - 仅允许修改 `_reportSlow("app_boot_20261224e", 0)` 这一处版本标记；
   - 目标为 `_reportSlow("app_boot_20261227a", 0)`；
   - 不改任何业务函数、轮询、TTL、数据口径、表格模板或策略分发。
2. `tests/phase3/test_auto_stock_pnl.py`
   - 仅适配 `test_账单面板挂在自动盘页` 的加载路径断言；
   - 必须增强为完整链路断言，不得简单删除 `loadAutoPnl` 检查。
3. `tests/phase3/test_table_columns_20261030.py`
   - 为持仓体检表增加唯一锚点常量；
   - 修正所有本意定位体检表的 `_hdr_span(">占总资金")`／`_cols(">占总资金", ...)`，不只修当前报错的三处。
4. 新建整改结果文档：
   - `doc/solutions/2026-12-27_UI-REGRESSION-20261227-1_整改结果.md`

禁止修改：

- `web/index.html`、`web/style.css`；
- `gui.py`、`core/`、`execution/`、`decision.py`、`executor.py`、`prescreen.py`、`hooks.py`；
- `scripts/run_regression.py`、`core/data_kernel/test_isolation.py`；
- 任何策略参数、信号、权重、预算、槽位、委托、账本、通知或研究产物；
- 既有回归基线、skip、expectedFailure、审计例外和依赖环境。

若实际修复必须超出以上范围，停止并报告原因，不得自行扩大。

---

## 3. 详细整改要求

### A. 启动版本串：修生产标记，不改 14 个测试

当前事实：

```text
web/index.html: app.js?v=20261227a
web/app.js:     app_boot_20261224e
```

修复后必须满足：

```python
m = re.search(r'app\.js\?v=(\d{8}[a-z])', index_html)
assert m.group(1) == "20261227a"
assert f'app_boot_{m.group(1)}' in app_js
assert "app_boot_20261224e" not in app_js
```

不得把 14 个测试改成忽略版本串。该标记用于确认 WebView2 实际加载了新 JS，不是可删除的装饰字段。

### B. 自动盘逐股盈亏：修测试链路，不改生产分支

当前生产事实：

- `index.html` 中 `id="tab-auto"`、`id="auto-pnl"`、`id="autoPnlBody"` 均存在且位置正确；
- auto tab 分支调用 `switchAutoStrategy(_autoStrategy, true)`；
- `switchAutoStrategy("osc", true)` 路径调用 `loadAutoPnl()`；
- `switchAutoStrategy("sector_rotation", true)` 路径调用 `loadSectorRotationAuto(true)`；
- `doLoad === false` 时不加载。

整改 `test_账单面板挂在自动盘页`：

1. 保留原有 HTML 位置和唯一性断言，不得弱化。
2. 提取 auto tab 分支，断言调用 `switchAutoStrategy(_autoStrategy, true)`。
3. 以 `function switchAutoStrategy(key, doLoad)` 起点和下一个顶层函数终点提取完整函数体，不再使用“分割后 400 字符”的脆弱窗口。
4. 在完整函数体内同时断言：
   - `if (doLoad === false) return;`
   - 板块轮动分支：`loadSectorRotationAuto(true);`
   - OSC 分支：`loadAutoStatus();`、`loadAutoPnl();`、`loadOscDay(true);`
5. 同时提取 `function initAutoStrategyTabs()`，断言初始化使用 `switchAutoStrategy(_autoStrategy, false)`；结合 `doLoad === false` 的提前返回，验证“初始仅切换不加载”和“主动切到 OSC 才加载账单”两个语义仍在。不得只检查函数名存在于全文件。
6. 不修改生产 `switchAutoStrategy()`，不强迫板块轮动分支额外请求 OSC 账单。

### C. 持仓体检表：使用唯一锚点，消除假失败和假通过

新增唯一锚点，例如：

```python
_OB_TOTAL_CAP_ANCHOR = (
    '<th class="num" title="持仓市值（数量×现价）/ 总资金'
    '（现有总资金=持仓市值+可用现金）">占总资金'
)
```

该完整 `<th ...>` 锚点在 `app.js` 中仅出现一次。不能只写“持仓市值（数量×现价）/ 总资金”这段文字，因为体检表的 body 单元格也使用同一 title；必须带 `<th class="num" title=...>` 和 `>占总资金`，确保 `_hdr_span()` 从表头本身定位。板块轮动资金槽表没有该锚点。

至少修正以下四处：

1. `TestRemovedColumns.test_体检表删四个超买指标`
2. `TestUp30Column.test_每张表列数与colspan一致`
3. `TestChg5Column.test_两张表都有表头与单元格`
4. `TestChg5Column.test_体检表列与建仓表对齐`

要求：

- `_hdr_span()` 的通用实现可保留，但上述调用必须传 `_OB_TOTAL_CAP_ANCHOR`；
- 保留 21 列、`${UP30_TH}`、`${CHG5_TH}`、“池／突破／时机条件”及错误行 `colspan="21"` 的全部原断言；
- 不得把 21 改成 9，不得删除列检查，不得把断言改成“任选一个表即可”；
- 不得改生产板块轮动 9 列资金槽表；
- 修正后，新表仍在原体检表之前时，测试必须准确定位原体检表。

---

## 4. 18 项失败映射

### 4.1 A 组：一处启动标记修复后应全部通过的 14 项

1. `phase3.test_alert_stream.TestAlertStreamWiring.test_版本串一致`
2. `phase3.test_bar_replay.TestReplayWiring.test_版本串一致`
3. `phase3.test_candle_patterns.TestPatternWiring.test_版本串一致`
4. `phase3.test_chart_open_perf.TestChartOpenPerf.test_frontend_cache_busted_and_boot_marked`
5. `phase3.test_data_window.TestDataWindowWiring.test_版本串一致`
6. `phase3.test_kline_palette.TestKlinePalette.test_版本串一致`
7. `phase3.test_linkage_ranking_20261206.TestLinkageRanking.test_前端展示残差列与版本串`
8. `phase3.test_market_beacon_change.TestMarketBeaconChangeWiring.test_版本串一致`
9. `phase3.test_mw_crosshair.TestMwCrosshairWiring.test_版本串一致`
10. `phase3.test_obj_template_magnet.TestTemplateMagnetWiring.test_版本串一致`
11. `phase3.test_obj_tree_panel.TestObjTreeWiring.test_版本串一致`
12. `phase3.test_screener_presets.TestScreenerPresetWiring.test_版本串一致`
13. `phase3.test_sidebar_summary_collapse.TestSidebarSummaryWiring.test_版本串一致`
14. `phase3.test_stock_boards_20261206.TestStockBoards.test_前端版本串与缓存已接`

### 4.2 B 组：自动盘面板 1 项

- `phase3.test_auto_stock_pnl.TestAutoStockPnl.test_账单面板挂在自动盘页`

### 4.3 C 组：体检表锚点 3 项

1. `phase3.test_table_columns_20261030.TestChg5Column.test_两张表都有表头与单元格`
2. `phase3.test_table_columns_20261030.TestChg5Column.test_体检表列与建仓表对齐`
3. `phase3.test_table_columns_20261030.TestUp30Column.test_每张表列数与colspan一致`

注意：C 组还必须同步修正当前未报错、但同样误用首个 `>占总资金` 的 RSI/KDJ/CCI/BOLL 删除检查，避免继续产生“检查了错误表格却通过”的假阳性。

---

## 5. 验收命令

### 5.1 目标回归

```bash
python -m unittest \
  tests.phase3.test_alert_stream \
  tests.phase3.test_bar_replay \
  tests.phase3.test_candle_patterns \
  tests.phase3.test_chart_open_perf \
  tests.phase3.test_data_window \
  tests.phase3.test_kline_palette \
  tests.phase3.test_linkage_ranking_20261206 \
  tests.phase3.test_market_beacon_change \
  tests.phase3.test_mw_crosshair \
  tests.phase3.test_obj_template_magnet \
  tests.phase3.test_obj_tree_panel \
  tests.phase3.test_screener_presets \
  tests.phase3.test_sidebar_summary_collapse \
  tests.phase3.test_stock_boards_20261206 \
  tests.phase3.test_auto_stock_pnl \
  tests.phase3.test_table_columns_20261030 -v
```

硬门槛：

- 退出码 0；
- 本文列出的 18 个原失败全部转为通过；
- 这些模块的既有其他测试不得新增失败；
- 不得新增 skip／expectedFailure 来取得通过。

### 5.2 快速守卫

```bash
python scripts/run_regression.py --fast
```

要求退出码 0、基线外新增 0。

### 5.3 全量回归

必须先满足第 6 节静止窗口要求。为避免超大输出干扰执行，stdout／stderr 只写日志，结束后输出摘要：

```bash
log=.agent_tmp/ui_regression_fix_full_20261227.log
python scripts/run_regression.py > "$log" 2>&1
rc=$?
tail -n 140 "$log"
exit $rc
```

硬门槛：

- 脚本退出码 0；
- 基线外新增 0；
- `production_tree_write_isolation` 通过；
- `created/deleted/modified/read_errors/external_concurrent` 全为 0；
- 日志必须包含完整“回归汇总”，不得只凭目标测试通过宣称全量通过。

---

## 6. 静止窗口硬要求

此前多轮全量均被另一项板块轮动工作写入，最近一次新增 33 个文件。因此：

1. 从目标回归到全量结束，暂停其他代理、编码工具、IDE 自动任务、GUI／生产主循环及板块轮动回测对 `E:\superTrader` 的写入。
2. “没有 Python 进程”不是充分条件；其他代理或编辑器也能写文件。
3. 不删除、移动或隐藏其他任务已经生成的文件来规避审计。
4. 回归前后记录并比对：

```bash
sha256sum web/app.js web/index.html web/style.css \
  tests/phase3/test_auto_stock_pnl.py \
  tests/phase3/test_table_columns_20261030.py \
  scripts/run_regression.py core/data_kernel/test_isolation.py
```

除本任务事先声明的两个测试文件和 `app.js` 外，回归执行期间这些文件不得变化。

如全量期间再次出现工作区写入，标记 `BLOCKED_ENVIRONMENT`，不得改基线或放宽审计。

---

## 7. 禁止事项

- 禁止 `--update-baseline` 或手工编辑 BASELINE；
- 禁止删除、跳过、弱化 18 项测试；
- 禁止把“修复测试锚点”扩大成修改生产表格或策略分发；
- 禁止安装／升级／降级依赖；
- 禁止执行真实或模拟委托、修改账本或 KILL_SWITCH；
- 禁止修改 OSC 研究样本、proxy_replay 状态、恢复门槛或生产裁决；
- 禁止提交或推送 Git，除非 owner 另行明确要求。

---

## 8. 交付报告必须包含

1. 三处允许文件的精确 diff 摘要和 SHA256；
2. 14＋1＋3 项原失败的逐项 PASS 映射；
3. 自动盘新断言如何验证完整调用链，而非只检查全文件包含函数名；
4. 体检表唯一锚点及四处调用修正清单；
5. 目标回归、fast、full 的命令、退出码、耗时和日志路径；
6. 全量基线内／基线外数字及生产树五类审计值；
7. 明确声明未改基线、未改生产表格、未改策略行为、未动 OSC 数据；
8. 若任何硬门槛未满足，只能报告 `PARTIAL` 或 `BLOCKED_ENVIRONMENT`，不得自签 `DONE_APPLIED`。

最终 `DONE_APPLIED` 仍需 Kimi 独立复核后签收。
