# EOD `mas`、复盘 GBK 与板块轮动 15:35 调度修复结果

- **执行人**：DeepSeek
- **日期**：2026-12-28
- **任务书**：`doc/solutions/2026-12-28_EOD_mas_GBK与板块轮动1535调度修复任务书_DeepSeek.md`
- **证据目录**：`t_io/validation/eod_mas_gbk_srot1535_20261228/evidence/`

---

## 1. 修改范围（严格限于三个工作包）

| 文件 | 变更目的 |
|---|---|
| `scripts/experiment/h_hypothesis_daily.py` | 恢复被 `2881723` 误删、H4 仍使用的 `mas()`；复用现有 `cache_bars()` 的 as_of/forming 截断 |
| `tests/phase3/test_h_hypothesis_mas.py`（新增） | H4/mas 专项回归：窗口边界、as_of/forming、空缓存、真实 `run()` 入口 |
| `t_io/validation/daily_review/daily_review.py` | 进程入口最小控制台编码处理：stdout/stderr 重配置 UTF-8 + 窄范围回退；不改业务 I/O、不宽泛吞异常 |
| `tests/phase3/test_daily_review_gbk.py`（新增） | 子进程级 GBK/cp936 测试：α/β 存在/缺失两分支、业务失败非零、UTF-8 产物、沙箱隔离 |
| `execution/auto/gm_main_sector_rotation.py` | 仅补结构化调度/扫描/事件失败留痕；不改扫描时点、缓存新鲜度门禁、候选/买卖规则 |
| `tests/phase3/gm_main_sector_rotation_driver.py` | 扩展离线隔离用例：注册成功/部分失败、回调进入/跳过/异常、扫描成功/失败/陈旧、on_bar 去重 |
| `tests/phase3/test_gm_main_sector_rotation.py` | 更新预期 driver 用例数（3→13）并纳入新增调度/落盘断言 |
| `doc/solutions/2026-12-28_EOD_mas_GBK与板块轮动1535调度修复结果_DeepSeek.md` | 本结果说明 |

未恢复任何 OSC/H2 代码；未修改生产交易参数、门禁、订单、账本、持仓、TP20 规则；未扩大 `production_tree_write_isolation` 例外或失败基线。

---

## 2. 工作包 A：恢复 EOD H4 所需 `mas()`

### 根因
提交 `2881723af8e8f2c063140e1af1edd858a6ac8229` 清理 OSC/H2 时误删 `mas()`，但 `scripts/experiment/h_hypothesis_daily.py:329` 的 H4 仍调用 `mas(code, as_of, root)`，EOD run `20261228T153542_0355d55f` 的 `hypothesis` 阶段报 `NameError: name 'mas' is not defined`，`sector_ingest` 被依赖阻断为 `not_run`。

### 恢复内容
在 `sent_series()` 前恢复原函数，复用现有 `cache_bars(code, as_of, base)`：

```python
def mas(code, as_of, base=None):
    rows = cache_bars(code, as_of, base)
    if not rows:
        return {}, None, None
    closes = [r["close"] for r in rows]
    return ({n: round(sum(closes[-n:]) / n, 2) for n in (5, 21, 34, 55)
             if len(closes) >= n}, closes[-1], rows[-1]["date"])
```

`cache_bars()` 已经按日期排序、剔除 `as_of` 之后数据与 `forming` 行，不引入未来函数或实时接口。

### 专项测试
命令：
```bash
python -m unittest tests.phase3.test_h_hypothesis_mas -v
```
结果：退出码 0，`Ran 4 tests ... OK`（日志：`evidence/test_h_hypothesis_mas.log`）
- `test_mas_full_windows`：60 根缓存 → MA5/21/34/55 全部正确，无多余窗口
- `test_mas_insufficient_and_empty`：30 根只出 MA5/21；缺文件/无效收盘返回 `({}, None, None)`
- `test_mas_windows_and_asof_forming_cutoff`：future（as_of 后）与 forming 行均不参与，日期/收盘/均线正确（23 根 → MA5=21.0、MA21=13.0）
- `test_run_h4_uses_mas_and_missing_sample_no_crash`：真实 `run()` 进入 H4，有缓存样本 `ready`，缺样本 `status=missing`，无 `NameError`

### EOD 新 run
在确认定向测试通过、停 GUI/main、无并行缓存写入后执行：
```bash
python -m core.eod_research_chain --date 2026-12-28
```
- 退出码：0（stdout 保存于 `evidence/eod_rerun_stdout.json`，stderr 空）
- 新 run id：**`20261228T155235_1706263d`**
- `status=succeeded`，`data_status=ready`，`inputs_stable=true`，`error=null`
- 各阶段：`eod_cache succeeded` → `breadth ready` → `composite ready` → `sector_rotation_tp20_shadow ok` → `sector_rotation_strong_weak40_shadow no_action(scan_missing)` → **`hypothesis ready`** → `sector_ingest not_requested`（未提供当日 recap，不虚构入库）

### 输入稳定（独立结论）
`evidence/after_latest.json` 对应新 run；其 `input_diff_path` 的 `input_diff.json`：
`{"added":[],"removed":[],"hash_changed":[],"change_count":0,"unchanged_count":15736,"code_version_changed":false,"status":"captured"}`。本次重跑处于稳定窗口，未放宽任何审计规则。

### TP20 旁路
- 实际路径为 `t_io/validation/sector_rotation_tp20_shadow/records/2026-12-28.json`（任务书写的 `sector_rotation_tp20` 少 `_shadow`）。
- 重跑后记录：`status=ok`、`written=true`、`as_of=2026-12-28`、`entries=[]`（0 入场/0 闭环）、`new_entry_keys=[]`、`production_change_authorized=false`；未被误删或伪改（副本：`evidence/after_tp20_shadow_2026-12-28.json`）。

---

## 3. 工作包 B：修复 `daily_review.py` GBK 摘要输出

### 根因
`daily_review.py` 先写 Markdown/JSON，再在 `print` 摘要时输出 `⚪`；Windows GBK/cp936 控制台无法编码 `\u26aa` → `UnicodeEncodeError`，子进程 rc=1（产物可能已写出，并非整日无产物）。

### 最小方案
在进程入口、任何打印前对 `sys.stdout`/`sys.stderr` 调用：
- 优先 `stream.reconfigure(encoding="utf-8", errors="replace")`；
- 若流无 `reconfigure`，尝试用其 `buffer` 包为 UTF-8 `TextIOWrapper`；
- 流为 `None` 或包装失败时窄范围返回/保留原流，不让配置本身崩溃。

Markdown/JSON 仍显式 `encoding="utf-8"`、`ensure_ascii=False`；未使用 `errors=ignore`，未吞业务异常；未加宽泛 `except` 改变退出码。

### 子进程测试
命令：
```bash
python -m unittest tests.phase3.test_daily_review_gbk -v
```
结果：退出码 0，`Ran 5 tests ... OK`（日志：`evidence/test_daily_review_gbk.log`）
- 环境探针确认 `PYTHONIOENCODING=gbk`、`PYTHONUTF8=0` 下 `sys.stdout.encoding` 确为 `gbk/cp936`（非 UTF-8 环境假通过）
- α/β 文件**不存在**：rc=0，输出可 UTF-8 解码并含 `⚪ 未落盘`，无 `UnicodeEncodeError`/Traceback；`daily_review_{date}.json`、`kpi_{date}.json` 可解析，报告追加 `α/β 未落盘`
- α/β 文件**存在**：rc=0，输出含 `α/β: 已落盘`，无编码/Traceback；`alpha_beta_file` 存在，报告含 `α/β 收益日统计`，双 JSON 可解析
- 业务失败（缺持仓证据）：仍返回 **rc=2**，输出 `insufficient_data`，不生成 JSON
- 无 `reconfigure`/`None` 流助手单测通过
- 所有写入均在临时沙箱；生产输出文件（`daily_review_{date}.json`、`kpi_{date}.json`、`doc/每日复盘/{date}_复盘.md`）元数据前后不变

### 生产真实重跑
命令（真实 GBK 默认控制台、非测试环境）：
```bash
python t_io/validation/daily_review/daily_review.py --date 2026-12-28
```
- 退出码：**0**（日志：`evidence/daily_review_rerun_stdout.log`，3673 字节；`daily_review_rerun_stderr.log` 0 字节）
- 输出按 UTF-8 成功解码；α/β 摘要为 `α/β: ⚪ 未落盘`（当前 `t_io/metrics/equity_daily_2026-12-28.json` 不存在），无 Traceback/UnicodeEncodeError
- `t_io/validation/daily_review/daily_review_2026-12-28.json`、`kpi_2026-12-28.json` 均为可解析 JSON

---

## 4. 工作包 C：板块轮动 15:35 调度排查与留痕

### 4.1 分层定位（只读证据）

| 层级 | 结论 | 证据 |
|---|---|---|
| 进程层 | **根因：进程在 15:20:59 左右被外部终止，活不到 15:35** | `heartbeat.json` 最后 `ts=2026-12-28 15:20:59`、`phase=收盘确认/等待15:35扫描`、`running=true`；`live_status.json` 最后 15:00:59；15:35 后进程已不存在。本会话在此前为全量回归准备执行过 `taskkill /PID 11348`（板块轮动 project main.py，`--strategy_id=842bcd59…`），该操作日志显示成功终止 PID 11348；未保存终端 stdout/退出码。 |
| 注册层 | 无注册失败证据；旧版缺少成功事件，无法从旧事件逐槽证明 | `events.jsonl` 有 09:16:39 `init`、09:30:59 `date_reset`、`open_no_pending`；无 `schedule_error`；旧 `init()` 在单个 try 内循环注册 4 个 slot；终端 `main.log` 在 15:20~15:35 无相关错误（仅 09:16/12:27 请求日志） |
| 回调层 | 未进入 15:35 回调（进程已终止）；非 disabled/done 提前返回所致 | 旧 `events.jsonl` 无 `sched_scan_*`；进程 15:20:59 后无心跳；`_srot_disabled` 仅 backtest 置真，`_srot_scan_done_today` 尚未设置 |
| 执行层 | 无扫描执行；非扫描异常/缓存陈旧业务路径 | 无 `scan_ok`/`scan_stale`/`scan_error`/`sched_scan_error`；`scan_latest.json`、`pending.json` 不存在；`last_scan_as_of=null` |
| 落盘层 | 旧版 `_append_event()` 吞异常，无法仅凭“无事件”证明未调用；但事件文件存在且可读，已有 init/open_no_pending 落盘 | `events.jsonl` 可读；旧 `_append_event` 为 `except: pass`；终端 `main.log` 无相关写入异常证据 |

**C 结论**：断点在**进程层**——策略进程被外部终止（本会话此前回归准备终止 PID 11348，时间与最后心跳 15:20:59 吻合），因此 15:35 调度回调未发生；**不是**扫描时点、缓存新鲜度门禁、候选规则或订单逻辑故障。因终端未保留该时段的退出/控制台记录，无法从 `.gszq/logs` 独立复核终止原因；下一次生产窗口应依据新增 `schedule_registered` / `sched_scan_enter` / `sched_scan_finish` 事件验证真实回调链。未重启/未伪造 `scan_latest`/`pending`；NA 不写成 0 信号。

### 4.2 最小留痕改造
`execution/auto/gm_main_sector_rotation.py`：
- `init()`：四个 `SCAN_SLOTS` 逐槽 `try/except`；成功追加 `schedule_registered`（含 `strategy_id/slot/time_rule`），失败追加 `schedule_error`（含 `slot/time_rule/error_type/error`）且继续尝试后续槽位；汇总日志明确 `failed=... registered=...`
- `_sched_scan()`：
  - 进入：`sched_scan_enter`（`local_now/context_now/today/slot`）
  - 提前返回：`sched_scan_skip`（`reason=disabled|already_done`, `today`, `slot`）
  - 结束：`sched_scan_finish`（`ok/reason/cache_as_of/signals/pending_sell/today/slot/elapsed_ms`）
  - 异常：`sched_scan_error`（`error_type/error/today/slot/elapsed_ms`）
- `run_daily_scan()`：`scan_ok` 增 `reason=ok`、`cache_as_of`；`scan_error` 增 `reason=scan_error`、`cache_as_of=null`、`diagnostics=null`、`error_type`；`scan_stale` 增 `reason=cache_stale`、保留 `cache_as_of/diagnostics`；陈旧数据仍不写 `pending.json`/`scan_latest.json`
- `_append_event()`：写失败改为非递归 `_log` 告警，不再静默且不触发订单/改变扫描结果
- `_heartbeat_loop()`：`stop_event` 触发时追加 `heartbeat_exit`；不把陈旧心跳当存活
- 未改 `SCAN_SLOTS`、扫描门禁、候选/买卖/订单逻辑

### 4.3 离线复现与测试
命令：
```bash
python -m unittest tests.phase3.test_gm_main_sector_rotation -v
```
结果：退出码 0，`Ran 16 tests ... OK`（日志：`evidence/test_gm_main_sector_rotation.log`）
driver 实际执行 13 个用例全部通过（1 个子进程内 unittest suite，父测试 16 条含隔离断言）：
- `TestScheduling`：4 槽全部注册成功；第 2 槽失败时记录 3 个 registered + 1 个 `schedule_error`（slot=16:05）且不报“全部成功”
- `TestSchedScanCallbacks`：进入回调调用一次并 finish；`disabled`/`already_done` 跳过且不扫描；异常写 `sched_scan_error(error_type=RuntimeError)`
- `TestRunDailyScanResults`：成功写 pending+scan_latest 且事件含 diagnostics；业务异常写 scan_error 无 pending；陈旧写 scan_stale 无 pending 且 cache_as_of=旧日期；`on_bar` 同槽兜底只扫描一次
- 隔离：未授权真实 GM 调用 0；假 `gm/gm.api`；临时沙箱清理；SDK 池关闭；线程 0；生产 `t_io/state/sector_rotation_ma5/` 元数据不变

---

## 5. 验证命令与退出码

| 命令 | 退出码 | 结果/日志 |
|---|---:|---|
| `python -m unittest tests.phase3.test_h_hypothesis_mas -v` | 0 | 4 tests OK / `evidence/test_h_hypothesis_mas.log` |
| `python -m unittest tests.phase3.test_daily_review_gbk -v` | 0 | 5 tests OK / `evidence/test_daily_review_gbk.log` |
| `python -m unittest tests.phase3.test_gm_main_sector_rotation -v` | 0 | 16 tests OK（driver 13）/ `evidence/test_gm_main_sector_rotation.log` |
| 定向组合（gm_main_sector_rotation, sector_rotation_ma5, sector_rotation_tp20_shadow, sector_rotation_strong_weak40_shadow, eod_review, h_hypothesis_mas, daily_review_gbk, daily_review_asof, composite_temp_versioning） | 0 | 全部通过 / `evidence/targeted_tests.log` |
| `python -m unittest tests.phase3.test_eod_research_chain` | 1 | 模块不存在：该测试文件在 OSC 清理提交中已删（`ModuleNotFoundError`，日志 `evidence/missing_eod_research_chain_test.log`）；由新增 H4 mas + `test_eod_review` + `test_composite_temp_versioning` + 实际 EOD 重跑替代覆盖 |
| `python -m core.eod_research_chain --date 2026-12-28` | 0 | run `20261228T155235_1706263d` succeeded/ready/inputs_stable=true / `evidence/eod_rerun_stdout.json` |
| `python t_io/validation/daily_review/daily_review.py --date 2026-12-28` | 0 | 输出 UTF-8 解码正常，无 Traceback / `evidence/daily_review_rerun_stdout.log` |
| `python scripts/run_regression.py`（静止窗口，日志写 `.agent_tmp/`） | **0** | 总 2038 条；失败 2（均基线内：weekly MACD 历史快照漂移）；基线外新增 **0**；`✅ 通过：失败集 ⊆ 基线` / `evidence/regression_full_pass.log` |

---

## 6. 隔离与未解决项

- 所有新增测试均在 `TemporaryDirectory` 沙箱；driver 在独立子进程中注入假 GM，未授权真实 GM 调用数 0；线程清理、SDK 池关闭、沙箱清理均通过；生产状态目录元数据不变。
- EOD 重跑与 daily_review 真实重跑只在 GUI 退出、工作区静止窗口执行；EOD `inputs_stable=true`、`change_count=0`。
- **未解决/需下一次生产窗口观察**：
  1. 板块轮动策略目前已被外部停止；本任务按红线未重启。下一次启动后需查看 `events.jsonl` 是否出现 `schedule_registered ×4` 及 15:35 `sched_scan_enter/finish`，以确认真实回调链；
  2. 旧版 2026-12-28 15:20:59 终止的终端 stdout/退出码未留存（`.gszq/logs/20261228T091540/main.log` 无该时段记录），无法独立复核终止发起者；本会话操作日志显示为此前回归准备 `taskkill` 了 PID 11348；
  3. 工作区存在本任务之前未上传的本地 commit `2881723` 与后续主升浪排序/星轨等工作树改动；`git push origin main` 曾受自动模式拦截，未在本任务中推送。
