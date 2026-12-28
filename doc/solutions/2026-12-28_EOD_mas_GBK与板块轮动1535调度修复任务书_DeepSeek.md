# EOD `mas`、复盘 GBK 与板块轮动 15:35 调度修复任务书

- **执行人**：DeepSeek
- **委托日期**：2026-12-28
- **工作目录**：`E:\superTrader`
- **优先级**：P0（EOD 研究链与复盘子进程失败）；P1（15:35 调度可观测性及有证据的根因修复）
- **任务性质**：最小修复、离线复现、证据闭环；不是策略调参或功能重构。
- **开工前先读**：`AGENTS.md`，尤其“全量回归运行纪律”和“GUI 性能三条铁律”。

## 一、交付目标

按本任务书分别完成以下三个独立工作包，不能用一次“整体测试通过”掩盖其中任一项：

1. **A：恢复 EOD H4 所需 `mas()`**，消除 `NameError`，保持历史数据口径，不恢复已移除的 OSC/H2 研究代码。
2. **B：修复 `daily_review.py` 在 GBK 控制台输出摘要时的崩溃**，保证业务异常仍以非零退出；验收覆盖 α/β 文件存在和不存在两分支。
3. **C：查清板块轮动 15:35 无执行留痕的断点**。先以只读证据和离线复现区分进程、注册、回调、跳过、异常和落盘问题，再决定是否改代码；补齐可审计的注册／触发／跳过／结果留痕。

每个工作包都须提交：**修改文件清单、最小 diff、根因证据、隔离测试、原始命令与输出、未解决项**。禁止只口头描述修复结论。

## 二、现场事实与边界

### 2.1 EOD `mas`：已定位的明确代码回归

- EOD run id：`20261228T153542_0355d55f`。
- 证据：`t_io/validation/eod_research_chain/latest.json`，`status=failed`、`data_status=failed`。
- `hypothesis` 阶段错误：`NameError: name 'mas' is not defined`；下游 `sector_ingest` 因依赖未就绪未运行。
- 当前调用点：`scripts/experiment/h_hypothesis_daily.py:329`：
  ```python
  ma, close, day = mas(code, as_of, root)
  ```
- 已通过 `git show 2881723 -- scripts/experiment/h_hypothesis_daily.py` 确认：提交 `2881723af8e8f2c063140e1af1edd858a6ac8229`（2026-12-28 15:33:22）删除 OSC/H2 代码时误删了仍被 H4 使用的 `mas()`。

历史原实现（仅恢复此函数，不恢复 OSC/H2）：

```python
def mas(code, as_of, base=None):
    rows = cache_bars(code, as_of, base)
    if not rows:
        return {}, None, None
    closes = [r["close"] for r in rows]
    return ({n: round(sum(closes[-n:]) / n, 2) for n in (5, 21, 34, 55)
             if len(closes) >= n}, closes[-1], rows[-1]["date"])
```

- 必须沿用 `cache_bars(code, as_of, base)` 的历史时点截断和排除 forming 数据的口径；不得改用未来数据、实时接口或不限定日期的缓存。
- `tests/phase3/test_composite_temp_versioning.py` 当前只放 dummy 假说脚本，无法捕获这次回归；需要补真正覆盖 H4／`mas` 的专项测试，而不是修改断言绕过错误。

### 2.2 GBK：已定位失败点，产物与退出状态要分开判断

- 证据：`t_io/logs/daily_review_2026-12-28.log`（非 UTF-8，读取时需按实际编码转换，不要把乱码当新错误）。
- 日志包含：`[child] daily_review.py exit=1`、`[child] forward_tracker.py exit=0`，以及：
  ```text
  UnicodeEncodeError: 'gbk' codec can't encode character '\u26aa'
  ```
- 失败点：`t_io/validation/daily_review/daily_review.py:957`：
  ```python
  print(f"α/β: {'已落盘' if (BASE / f't_io/metrics/equity_daily_{DATE}.json').exists() else '⚪ 未落盘'}")
  ```
- 当前脚本先写 Markdown／JSON，再打印控制台摘要。因此这是“产物可能已写出，但摘要打印令子进程 rc=1”，**不得描述成整日无产物**。
- `core/eod_review.py` 当日已撤销占位并等待 600 秒重试；该背景只用于验收调度状态，不要求重写调度器。

### 2.3 15:35 调度：已确认结果缺失，具体根因尚未证明

截至 2026-12-28 15:35 后：

- `t_io/state/sector_rotation_ma5/scan_latest.json` 不存在。
- `t_io/state/sector_rotation_ma5/pending.json` 不存在。
- `last_scan_as_of=null`。
- 因而 Top3、诊断漏斗、候选全集和 pending 买卖队列均为 **NA（无有效扫描结果）**，不能写成“0 信号”或“无操作”。
- `heartbeat.json` 最后时间为 **15:20:59**，虽写 `running=true`，但远超过 180 秒新鲜度阈值；不能据此认定进程仍存活。
- `live_status.json` 最后时间为 15:00:59，账户 500,000 元全现金、0 持仓。这是当时账户快照，不是调度根因。
- 当日 `events.jsonl` 仅有：09:16:39 `init`、09:30:59 `date_reset`、09:30:59 `open_no_pending`；没有 `scan_ok`、`scan_stale`、`scan_error`、`sched_scan_error` 或 `schedule_error`。
- `execution/auto/gm_main_sector_rotation.py` 当前事实：
  - `SCAN_SLOTS=((15,35),(16,5),(16,35),(17,5))`。
  - `init()` 使用 `schedule(schedule_func=_sched_scan, date_rule="1d", time_rule=...)` 注册；注册异常应写 `schedule_error`。
  - `_sched_scan()` 在 `_srot_disabled` 或当日已扫描成功时提前返回；成功路径目前只有日志，无完整进入／跳过／结束事件。
  - `run_daily_scan()` 仅在缓存 `as_of==today` 时写 scan／pending；缓存陈旧应追加 `scan_stale`。
  - `on_bar()` 在 t≥15:05 还有扫描兜底。
  - `_append_event()` 当前吞掉写入异常（约 161–170 行），因此“没有事件”也不能自动等同于“没有调用”。

**不得在缺乏证据时直接改扫描时点、缓存新鲜度门禁、候选规则或订单逻辑。**

### 2.4 独立问题：EOD 运行中输入变化

- 同一 EOD run 还报告 `inputs_changed_during_run`，`inputs_stable=false`。
- `input_diff.json` 记录 12 个 `t_io/cache/daily_kline/*.json` 哈希变化。
- 不得把它与 `mas` 混为一个根因，也不得扩大审计例外或既存失败基线。
- `mas` 修复后的 EOD 验收必须在输入稳定窗口执行；若仍变化，保持失败判定并保存证据，不能通过放宽稳定检查取得“成功”。

### 2.5 不要误伤已成功的 TP20 旁路

- `t_io/validation/sector_rotation_tp20/records/2026-12-28.json` 已确认 `status=ok`、`written=true`。
- 当日前向日 1／60、入场 0、闭环 0／30、退出日 0／15，是有效无入场记录。
- 不因 EOD 整链失败而重写、删除或伪改 TP20 结果。

## 三、工作包 A：最小恢复 `mas()` 并补回归测试

### 必须完成

1. 在 `scripts/experiment/h_hypothesis_daily.py` 中恢复上述 `mas()`，放置位置须保证调用前已定义，并保持现有函数签名与返回结构。
2. **只恢复 `mas()` 及其必要依赖**。现有 `cache_bars()` 等辅助已存在则复用，不复制第二套缓存读取逻辑。
3. 增加专项测试，至少覆盖：
   - H4 入口调用真实 `mas()`，不再出现未定义名称。
   - 有效缓存分别满足／不满足 MA5、MA21、MA34、MA55 窗口时，均值、收盘价和数据日期正确；不足窗口不得伪造均线。
   - 空缓存／无有效行返回 `({}, None, None)`，H4 对缺失样本记 `missing` 而非崩溃。
   - as_of 之后的数据不参与计算，forming 行不参与计算；避免未来函数。
   - 测试数据全部位于临时目录，不读取或改写生产缓存来“造通过”。
4. 修复后，在输入稳定且符合第五节纪律时重跑 EOD；`hypothesis` 成功且依赖链状态与产物一致，才可勾掉本项。

### 禁止

- 恢复 OSC/H2 代码或重新引入无关研究功能。
- 用 `try/except NameError`、空 H4 结果、dummy 脚本或跳过测试掩盖回归。
- 修改 `inputs_stable` 审计规则，或把新增失败加入基线。

## 四、工作包 B：修复 GBK 摘要输出并保留真实失败语义

### 必须完成

1. 在 `t_io/validation/daily_review/daily_review.py` 的进程入口采用最小、显式的控制台编码处理：优先安全地将 `stdout`／`stderr` 重配置为 UTF-8；对无 `reconfigure` 或流为 `None` 的环境做窄范围保护。也可提出等价最小方案，但须说明为何满足以下全部验收。
2. 程序自身必须处理，不依赖操作员手工设 `PYTHONIOENCODING=utf-8`、改系统区域设置或换终端。
3. Markdown／JSON 继续明确以 UTF-8 写出，内容不替换、不丢字；`ensure_ascii=False` 的既有语义不变。
4. 只允许对**控制台显示编码**做必要降级（例如无法转 UTF-8 时对单个不可编码符号使用 replace）；不得对整个脚本或业务 I/O 使用 `errors=ignore`，不得吞掉文件、JSON、数据解析等业务异常。
5. 业务失败仍必须非零退出，不能为追求 rc=0 使用宽泛 `except`。
6. 增加子进程级专项测试，显式构造 GBK／cp936 输出流环境（不能靠 UTF-8 环境假通过），覆盖：
   - α/β 指标文件**存在**，打印“已落盘”分支，rc=0。
   - α/β 指标文件**不存在**，触发 `⚪ 未落盘` 原故障分支，rc=0。
   - 控制台字节可按声明编码读取，无 `UnicodeEncodeError`／Traceback。
   - 两份 UTF-8 JSON 可解析，报告及 α/β 路径／状态一致。
   - 生产状态目录在测试前后元数据不变，测试只写临时沙箱。

如现有顶层脚本不利于沙箱测试，可只增加必要的依赖注入／入口封装；不得借此重写复盘流程。

## 五、工作包 C：15:35 调度排查与最小留痕修复

### 第一步：只读定位，先回答断点在哪一层

按下列顺序保存带时间戳的命令、输出与结论，不得从“进程活着”直接跳到“SDK 未触发”：

1. **进程层**：核对掘金终端及该 strategy id 的实际进程、启动／退出记录、终端错误输出；解释 15:20:59 后心跳停止及陈旧 `running=true`。若无法访问终端，只写“无法核实”，不要猜。
2. **注册层**：核对 `init()` 是否完整执行，四次 `schedule()` 是否真正注册；对照启动日志和 `schedule_error`，区分未注册、部分注册、注册后进程退出。
3. **回调层**：确认 15:35 是否进入 `_sched_scan()`；是否因 backtest／disabled、当日 done 标记或其他条件提前返回。
4. **执行层**：若进入回调，确认 `run_daily_scan()` 的返回、异常、缓存 as_of、诊断和耗时；区分 `scan_error` 与 `cache_stale`。
5. **落盘层**：核对 `events.jsonl` 写入权限／异常吞噬、状态根目录是否一致；检查心跳线程是否因状态读取或其他异常停止。

**在第一步形成证据前，不修改生产调度规则，不重启生产策略。**

### 第二步：离线复现与最小改造

复用现有隔离设施：

- `tests/phase3/test_gm_main_sector_rotation.py`
- `tests/phase3/gm_main_sector_rotation_driver.py`

现有 driver 已在独立子进程注入假 `gm`／`gm.api`，把 `SUPERTRADER_ROOT`／`DEFAULT_ROOT`／pending／slot_ledger／events 重定向到 `TemporaryDirectory`，未授权真实 SDK 调用会抛错，并校验线程和沙箱清理。扩展此设施，不要在共享回归进程中污染 `sys.modules`，不要连接真实终端。

至少补齐以下离线用例：

1. `init()` 对四个时点逐一注册，记录成功；mock 第一次或中途注册失败时，明确记录失败时点和已注册集合，不能报“全部成功”。
2. 直接以固定时间调用 `_sched_scan()`：验证确实进入回调、调用一次扫描并记录结果。
3. `_srot_disabled=True`、当日已 done 两个提前返回分支：记录明确 `reason`，测试不会误扫描。
4. 扫描成功、业务失败、异常抛出、缓存 `as_of` 陈旧四种结果：事件类型、原因、cache_as_of、诊断与实际文件状态一致；陈旧数据不得生成 pending。
5. `on_bar()` 兜底时点的去重行为保持，不因新增留痕造成重复扫描或重复 pending。
6. 保持未授权 GM 调用数为 0、沙箱自动清理、SDK 池关闭、生产目录元数据不变。

### 留痕的最低要求

在证据支持的最小范围内，补充结构化事件，建议至少包含：

- 注册结果：`schedule_registered`／`schedule_error`，含 strategy id、slot、time_rule 和错误。
- 回调进入：`sched_scan_enter`，含本地时间、context.now、today、扫描槽位（能取得时）。
- 提前返回：`sched_scan_skip`，含 `disabled`／`already_done` 等明确原因。
- 回调结束：`sched_scan_finish` 或复用现有结果事件，含 ok、reason、cache_as_of、耗时和必要诊断。
- 异常：保留 `sched_scan_error`，含异常类型和足够定位的信息；不能只写“失败”。
- 心跳停止／退出若能在现有生命周期内可靠捕获，应记录停止原因；不能把历史陈旧心跳继续解释为存活。

事件新增应兼容现有 JSONL 读取方，避免高频重复刷屏；异常要可追踪，但不要为留痕另起无 TTL 的同步网络调用。`_append_event()` 的失败处理如需调整，应提供日志或其他不递归的告警路径，且不得让事件写入失败触发订单或改变扫描业务结果。

### 调度工作包完成定义

- **有根因证据**：指出断点层级、对应证据、最小修复及离线复现通过。
- **暂时无根因证据**：明确列出已排除项、无法核实项及下一次生产观察所需日志；只交付留痕和测试改进，不冒称修复调度。
- 无论哪种情况，都不得把 NA 写成 0 信号，不得伪造 scan／pending 或用陈旧缓存下单。

## 六、严格禁止项与生产红线

1. 不修改生产交易参数、门禁阈值、订单、账本、持仓和 TP20 既有有效记录。
2. 不自动启动、停止或重启掘金生产策略；不发起真实 GM 调用，不下单。
3. 不顺手重构主升浪策略、板块选股规则、买卖规则、扫描时点或缓存新鲜度标准。
4. 不伪造扫描／pending／回测结果，不用陈旧缓存生成当日待执行队列。
5. 不扩大 `production_tree_write_isolation` 例外，不扩大既存失败基线；不恢复 OSC/H2。
6. 除本任务列明的最小代码与测试文件外，不做无关格式化、批量改名或大范围重构。发现额外问题只记录，不夹带修复。
7. 不覆盖既有现场证据；原始日志、重跑输出和诊断另存到本任务的证据目录。

## 七、验证与回归纪律（必须原文遵守）

### 7.1 定向测试

新增专项测试之外，建议执行：

```bash
python -m unittest tests.phase3.test_gm_main_sector_rotation tests.phase3.test_sector_rotation_ma5 tests.phase3.test_sector_rotation_tp20_shadow tests.phase3.test_eod_research_chain tests.phase3.test_eod_review -v
```

同时单独列出并执行新增的 H4／`mas` 测试与 GBK 子进程测试。若某测试模块实际不存在或与本修改无关，报告精确错误和替代覆盖，不得静默删去。

所有测试必须写临时目录；定向测试同样不得污染生产缓存、状态、日志、账本或持仓。

### 7.2 全量回归窗口

`python scripts/run_regression.py`（包括 `--fast`）只能在以下条件同时满足时执行：

- 工作区静止，无并行改码。
- 无其他会写本工作区的并行任务，包括排查脚本自身的 tmp 日志。
- GUI 主循环已退出。

原因：GUI 在线时生产树审计会把 thread_cpu、pushes_*、breadth_daily、chart_payload 等 GUI 运行时写入误报为测试污染。

- 若仅 `production_tree_write_isolation` 失败且清单全为 GUI 运行时文件，判为环境误报；停 GUI 后重跑确认。**不收入基线、不改审计例外。**
- 若发现代码／测试文件 mtime 落在回归窗口内，此次回归结论无效；停止并行工作后重跑，不能引用半途版本的结果。
- 合并前可跑 `python scripts/run_regression.py --fast`；等价静态守卫替代为：
  ```bash
  python -m unittest tests.phase3.test_architecture_guards tests.phase3.test_http_pool_shared
  ```
- 全量回归为 `python scripts/run_regression.py`。失败集 ⊆ 脚本顶部既存基线时退出码 0；基线外新失败退出码 1。必须保存实际退出码及失败集，不得只截取尾部“OK”。
- **无法创造静止且 GUI 退出的窗口时，明确写“未运行”及原因；不得声称全绿。**

### 7.3 EOD 真实重跑

1. 先确认修复代码与定向测试已完成、工作区静止、GUI 退出、无并行缓存写入。
2. 保存重跑前 `latest.json`、run id 和相关状态；使用项目既有 EOD 入口，不自建旁路伪产物。
3. 重跑后检查新 run id、各阶段状态、`inputs_stable`、`input_diff.json`、报告时间与 JSON 可解析性。
4. 若仍出现 `inputs_changed_during_run`，保持该次失败并记录；在稳定窗口另行重跑，不放宽审计。
5. 核对 `daily_review.py` 子进程 rc=0，且不是“产物存在但摘要崩溃”。
6. 确认成功的 TP20 旁路记录未被误改。

## 八、最终交付格式

在仓库内提交一份执行结果说明（文件名可定为 `doc/solutions/2026-12-28_EOD_mas_GBK与板块轮动1535调度修复结果_DeepSeek.md`），并附实际代码和测试，至少包含：

| 项目 | 必须回答 |
|---|---|
| 修改范围 | 文件、函数、行级目的；是否严格限于三个工作包 |
| A `mas` | 根因、恢复内容、H4／缓存时点测试、EOD 新 run id 与阶段结果 |
| B GBK | 控制台方案、两分支子进程结果、UTF-8 产物校验、业务失败仍非零的证据 |
| C 调度 | 进程／注册／回调／执行／落盘逐层结论；已证实根因或明确未证实 |
| 留痕 | 新增事件 schema 示例、去重及兼容性、离线触发证据 |
| 输入稳定 | 重跑时 `inputs_stable` 与输入 diff 结论，独立报告 |
| 验证 | 每条原始命令、退出码、完整日志路径；未运行项及原因 |
| 隔离 | 临时目录、真实 GM 调用为 0、生产目录元数据不变、无线程泄漏 |
| 未解决项 | 需 owner 在下次生产窗口观察或提供终端证据的具体事项 |

**验收底线：两项明确报错必须有可复现的修复测试；调度若缺生产证据，可以保留“根因未证实”，但不能用推测代替定位，也不能以新增日志冒充调度已恢复。**
