# 回归环境隔离修复任务书：GM 测试导入与当日冷缓存写入（交付 DeepSeek）

- 日期：2026-12-27
- 工作目录：`E:\superTrader`
- 任务编号：`REGRESSION-ISOLATION-20261227-1`
- 任务性质：**独立测试基建修复**，不并入 `OSC-PIT-REBUILD-1-FIX3`
- 关联事项：解除 `OSC-PIT-REBUILD-1-FIX2` 的最终全量回归签收阻断
- 授权范围：GM 离线测试导入隔离、当日冷缓存写者归因、测试根目录重定向、冷／热启动隔离演练与必要回归测试
- 未授权范围：OSC 研究重建、策略参数调整、生产缓存语义重构、真实或模拟委托、生产进程启停、依赖安装、Git 提交或推送

---

## 0. 执行原则与完成定义

本任务解决两个不同但会共同污染验收结论的问题：

1. 声称为“离线、mock GM”的板块轮动测试，在 mock 生效前直接导入真实 `gm.api`，使没有 GM SDK 的解释器在测试发现阶段失败。
2. 当日生产缓存尚未生成时，部分既有测试沿真实 GUI／趋势计算调用链写入、改写或清理 `E:\superTrader` 生产缓存；预热后复跑虽然可以通过，但并未修复首次冷缓存运行的隔离缺陷。

必须遵守：

> **先归因、再隔离；先证明冷启动首轮安全，再接受热缓存与全量通过。预热后通过不等于冷启动隔离已修复。**

最终完成状态必须同时满足：

- GM 目标测试在当前无 GM SDK 的托管 Python 中真实执行，不再于 discovery／import 阶段失败。
- 每个冷缓存变化均有“测试 ID → 调用链 → 实际写函数 → 生产路径”的证据，并完成最小隔离。
- 独立沙箱中的冷启动首轮与热启动第二轮均通过；真实生产树前后 `created/deleted/modified` 均为 0。
- fast 与全量回归退出码均为 0，基线外新增失败为 0，`production_tree_write_isolation` 通过。
- 不删测试、不 skip、不降低断言、不扩大基线或生产树审计例外。

---

## 1. 已确认事实与当前验收阻断

### 1.1 FIX2 当前状态

对 `doc/research/2026-12-26_OSC-PIT-REBUILD-1-FIX2_整改结果与增量裁决.md` 的独立增量验收已确认：

- F5.1、F7.1、DOC-1、DOC-2 整改项通过。
- 独立验收检查 21／21 通过；OSC 专项 116 项通过；结构预取专项 5／5 通过。
- 10 份核心 CSV 与 FIX1 逐字节一致，生产关键代码哈希不变。
- 快速回归 95 项、0 失败、退出码 0。
- 当前托管 Python 全量回归：3414 条，25 个唯一失败／28 个失败事件，基线内 24、**基线外新增 1**，退出码 1。

唯一基线外失败：

```text
phase3.test_gm_main_sector_rotation
ModuleNotFoundError: No module named 'gm'
```

本次全量中 `test_struct_prefetch_equivalence` 与 `production_tree_write_isolation` 均通过，但这只说明该轮已有缓存的热运行结果；不能据此关闭冷缓存问题。

当前托管环境记录：

```text
Python 3.12.16
pandas 3.0.2
numpy 2.4.4
```

独立验收日志：`.agent_tmp/kimi_osc_pit_fix2_full_regression_20261227.log`。

因此，FIX2 当前只能记为“整改项通过，最终全量签收 `BLOCKED_ENVIRONMENT`”。本任务完成后才重新签收，不在本任务中改动 FIX2 研究数据或裁决。

### 1.2 GM 导入失败根因

`tests/phase3/test_gm_main_sector_rotation.py` 的文件说明明确写明“单元测试（离线，mock GM 原语）”，但第 15 行直接执行：

```python
from execution.auto import gm_main_sector_rotation as M
```

而 `execution/auto/gm_main_sector_rotation.py` 第 31 行直接执行：

```python
from gm.api import *
```

被测模块导入时还会创建 `_SDK_POOL = ThreadPoolExecutor(max_workers=1, ...)`。因此，无 `gm` SDK 的解释器在任何 `mock.patch` 生效前就失败；这不是策略断言失败，而是离线测试夹具的导入隔离失败。

### 1.3 当日冷缓存的生产树变化证据

DeepSeek 第一次全量日志 `.agent_tmp/osc_pit_fix2_full_regression_20261227.log` 记录：

```text
created:
  t_io/cache/stock_tags/2026-12-27.json
  t_io/cache/trend30_slot/2026-12-27_1530.json

deleted:
  t_io/cache/stock_tags/2026-12-26.json
  t_io/cache/trend30_slot/2026-12-25_1530.json

modified:
  execution/auto/gmcache/backtrace.jsonl
  execution/auto/logs/strategy_20261227.log
  t_io/cache/sector_box.json
  t_io/logs/auto_backtrace.jsonl

external_concurrent:
  t_io/state/quote_bus.json
```

当时存在 OSC 实盘进程，故该次全量不能作为干净的全量验收证据；其中策略日志／回执可与外部生产进程相关。但是，`stock_tags`、`trend30_slot`、`sector_box` 的缓存变化不能未经逐测试核实就全部归因给该外部进程。

第二次预热后的日志 `.agent_tmp/osc_pit_fix2_full_regression_20261227b.log` 为 3396 条、3 个基线内失败、基线外 0、退出码 0。**该日志只能作为热缓存对照，不是本任务的冷启动关闭证据。**

### 1.4 静态代码已定位的高风险链路

以下是修复入口与优先复验对象，不替代单测试运行归因：

| 缓存 | 优先测试／入口 | 静态调用链与风险 |
|---|---|---|
| `stock_tags` | `tests.phase3.test_pb_position_structure.TestOfflineTagPath.test_offline_does_not_fall_back_to_network` | `_stock_tags_one(..., offline=True)` → `_tags_disk_put()`；真实 `_TAGS_DISK_DIR` 未重定向。`_tags_disk_put` 可创建当日 JSON，并清理非当日 JSON，恰好具有“创建今日、删除昨日”的副作用。 |
| `trend30_slot` | `tests.phase3.test_tag_batch_speed` 及所有间接进入 `analysis.trend30.adapter.get_trend30` 的用例 | `get_trend30()` → `_snap_add()` → `_snap_flush()`；真实 `_SNAP_DIR` 未重定向时可写当前 slot，并只保留最近 2 个 slot，既能创建新文件也能删除旧文件。该模块已有 `_snap_add` 隔离示例，但仍须排查其它间接调用者和 pending flush。 |
| `sector_box` | `tests.phase3.test_sector_rank_consistency` | `load_sector_constellation()` → `load_sector_box()` → 后台 `_compute_sector_box()` → 写 `_SECTOR_BOX_FP`。该测试未见 `_SECTOR_BOX_FP` 重定向或 `sector-box` 后台线程收尾，冷当日缓存时可启动真实后台计算并改写生产缓存。 |

补充事实：

- `tests/phase3/test_market_beacon.py` 已示范隔离 `gui._tags_disk_put`、`analysis.trend30.adapter._snap_add`，并在恢复 mock 前等待相关后台任务退出；可复用其“等待后再恢复”的纪律，但不能据此认定其它模块已隔离。
- `tests/phase3/test_gui_tags_nonblocking.py` 只桩掉 `_stock_tags_one` 等外部依赖，不应仅凭文件名认定其写盘；必须按实际调用链核实。
- `execution/auto/gmcache/backtrace.jsonl`、`execution/auto/logs/strategy_20261227.log`、`t_io/logs/auto_backtrace.jsonl` 与当时生产进程并存；本任务不凭时间相关性把它们归入测试写者，也不借本任务修改 OSC 生产运行。

---

## 2. 可复用的既有隔离范式

优先参考以下驱动，不另造与仓库风格冲突的全局补丁：

- `tests/phase3/gm_main_hook_driver.py`
- `tests/phase3/gm_main_hb_cache_driver.py`
- `tests/phase3/gm_main_pending_recon_driver.py`
- `tests/phase3/gm_main_order_status_driver.py`

其关键设计是：

1. 驱动文件不命名为 `test_*.py`，避免 unittest discovery 直接执行。
2. 在独立子进程中构造 `types.ModuleType("gm.api")`，补齐所需常量与函数，再导入真实策略模块。
3. 假下单、假终端和假网络必须 fail-closed；测试不得触达真实 GM 终端。
4. 用结构化结果（例如一行 `RESULT <json>`）把子进程结果交回父测试断言。
5. 不把 `gm.api` 假桩永久留在全量回归的同一解释器进程中，避免污染其它测试。

生产树守卫 `core/data_kernel/test_isolation.py` 是回归前后的文件元数据审计，不是操作系统沙箱。`_IGNORED_DIRS`、`_EXTERNAL_RUNTIME_FILES` 与精确匹配规则必须原样保留；不得通过扩大豁免掩盖本任务缺陷。

---

## 3. 工作包 E1：GM 离线导入隔离

### 3.1 目标

使 `tests.phase3.test_gm_main_sector_rotation` 在没有 GM SDK 的托管 Python 中可发现、可导入、可真实执行，并保留原有全部业务断言。

### 3.2 实施要求

1. 优先采用“非 `test_*.py` 驱动＋独立子进程＋进程内假 `gm.api`”的既有模式。建议新增 `tests/phase3/gm_main_sector_rotation_driver.py`，由现有测试模块负责启动子进程并断言结果。
2. 在导入真实 `execution/auto/gm_main_sector_rotation.py` 前安装假件。假件至少覆盖导入及被测路径实际需要的符号，例如 `OrderSide_Buy`、`OrderSide_Sell`、`order_volume`、`current`、`subscribe`；以实际导入和执行结果为准，不用盲目复制无关 SDK 表面。
3. 测试所需的 `order_volume/current/subscribe` 可以由记录型假实现驱动；真实下单、订阅、网络、终端发现／连接路径必须默认抛错并计数，确保未授权调用必失败。
4. `SUPERTRADER_ROOT`、`DEFAULT_ROOT`、pending、slot ledger、事件及任何派生写入均重定向到独立 `TemporaryDirectory`；不得写 `t_io/state/sector_rotation_ma5/`。
5. 子进程必须正常退出并清理临时目录；导入时创建的 `_SDK_POOL` 必须显式关闭。需要处理“后台调用卡住时线程池非 daemon 线程可能阻止进程退出”的风险，但不得为此改变生产下单或超时语义。
6. 不在测试模块顶层向共享 `sys.modules` 永久写入 GM 假桩；不将假件放进会被生产导入的公共模块。
7. 不通过把真实 SDK 安装进托管 Python 来“修复”本项；不新增 `requirements` 依赖。
8. 保留并真实执行现有解析、代码／symbol 转换、5 槽、20% 总资金上限、100 股整手、先卖后买、跳过已持仓、pending 防重复消费等断言。不得删测试、skip、expectedFailure 或加入基线。

### 3.3 必增回归断言

- 无 `gm` SDK 时子进程仍能导入真实策略模块并输出成功结果。
- 所有原测试路径均执行，不能用“导入成功”替代原业务断言。
- 未授权真实 GM 调用次数为 0。
- 临时 pending／ledger 已生成在沙箱内；生产对应文件元数据不变。
- 子进程退出码、stdout／stderr、超时和临时目录清理均有明确断言或错误报告。
- 测试结束后无本项遗留的可存活工作线程／句柄；以 `-W error::ResourceWarning` 复验。

### 3.4 E1 专项命令

```bash
python -m unittest tests.phase3.test_gm_main_sector_rotation -v
python -W error::ResourceWarning -m unittest tests.phase3.test_gm_main_sector_rotation -v
```

---

## 4. 工作包 E2：冷缓存写者归因与最小隔离

### 4.1 先做逐文件归因，不直接凭文件名改测试

对第一次全量日志中的每个缓存变化建立证据表：

| 生产路径 | 测试 ID | 调用链 | 写／删函数 | 触发条件 | 修复位置 | 单测试复验 |
|---|---|---|---|---|---|---|
| `stock_tags/<today>.json` | 待实测确认 | 待填写 | 待填写 | 待填写 | 待填写 | 待填写 |
| `stock_tags/<previous>.json` | 待实测确认 | 待填写 | 待填写 | 待填写 | 待填写 | 待填写 |
| `trend30_slot/<today_slot>.json` | 待实测确认 | 待填写 | 待填写 | 待填写 | 待填写 | 待填写 |
| `trend30_slot/<old_slot>.json` | 待实测确认 | 待填写 | 待填写 | 待填写 | 待填写 | 待填写 |
| `sector_box.json` | 待实测确认 | 待填写 | 待填写 | 待填写 | 待填写 | 待填写 |

归因方法约束：

- 从 §1.4 的优先测试开始，使用单测试＋`ProductionTreeGuard` 元数据对照；不得删除、改名、移动或预热真实生产缓存来制造复现或通过。
- 如需在临时诊断中记录写者，可用计数桩／包装器记录调用栈并转写沙箱；诊断产物只放 `.agent_tmp`。
- 后台线程必须在 after 快照之前结束，否则“未捕获”不代表无写入。
- 一项测试不能解释全部文件时继续拆分，不把未归因项草率写成“外部并发”。
- 生产日志／回执与外部进程并存的项目单列，不纳入缓存修复的猜测性归因。

### 4.2 修复策略：优先修夹具与缓存根目录

1. **标签缓存**：把 `gui._TAGS_DISK_DIR` 重定向到测试临时根目录；保存并恢复 `_TAGS_DISK`、锁保护状态与相关内存缓存。若测试只关心日线来源，可像既有测试一样桩掉 `_tags_disk_put`，但必须证明没有延迟后台写者。
2. **30min 快照**：重定向 `analysis.trend30.adapter._SNAP_DIR` 到临时目录，或按测试契约只隔离 `_snap_add`；同时保存／恢复 `_CACHE`、`_RAW`、`_SNAP_PENDING`、`_SNAP_LOADED`、`_SNAP_AT` 等实际涉及状态。必须验证 slot 文件创建／淘汰逻辑若属于被测对象，则只在沙箱内测试，不能简单 no-op 后宣称覆盖。
3. **板块箱体**：重定向 `Api._SECTOR_BOX_FP` 到临时文件，隔离 `_SECTOR_BOX_MEM/_SECTOR_BOX_RUN`，并在恢复前等待 `sector-box` 线程退出；必要时让 `_compute_sector_box` 返回确定性的合成 rows，使 SWR 调度仍被真实执行但不触网、不读全池生产数据。
4. 测试替换只针对外部副作用，不得替代被测的 SWR、缓存命中、状态复位、slot 淘汰或业务解析逻辑本身。
5. 所有后台工作都要在恢复 mock／全局状态前收尾；`setUp/tearDown` 或 `setUpClass/tearDownClass` 要覆盖异常路径，避免后续模块被延迟写入污染。
6. 若归因发现更多测试或更多缓存文件，必须按同一协议补齐，不能仅修 §1.4 三个示例便停止。

### 4.3 生产代码改动闸门

本任务不要求修改生产缓存实现，首选测试夹具修复。只有“生产路径无法由测试注入、且证据表明必须增加最小注入点”时才允许修改生产代码，并须：

- 单列修改理由、调用链和最小 diff；不得顺手重构缓存层。
- 保持生产默认路径、TTL、SWR、QuoteBus、forming bar、slot、保留份数、日期键与字段语义不变。
- 默认生产运行不得依赖测试环境变量；测试根目录必须只在测试生命周期生效。
- 不新增 js_api 调用线程同步网络或秒级重算；不新增 `TencentProvider()` 直实例化；出网仍走既有连接池。
- 提供生产默认路径与测试重定向路径的行为等价证明及生产关键文件前后哈希。

### 4.4 严格禁止

- 不修改 `scripts/run_regression.py` 的 `BASELINE`，不执行 `--update-baseline`。
- 不修改 `core/data_kernel/test_isolation.py` 的 `_IGNORED_DIRS`、`_EXTERNAL_RUNTIME_FILES`、`_DAILY_TRADER_LOG` 或其它豁免规则。
- 不把缓存文件加入“外部运行时”列表，不将它们移出审计根目录来规避检查。
- 不删除、跳过、标记预期失败或弱化原断言；不缩短超时来让慢后台“看起来消失”。
- 不预先运行生产 GUI、相关页面或缓存生成脚本来制造热缓存通过。
- 不删除、移动、备份后恢复或改写真实生产缓存来模拟冷启动。
- 不借本任务修改 OSC／板块轮动的信号、槽位、预算、买卖、委托、账户、通知、权重或研究结论。

---

## 5. 工作包 E3：真正的冷启动／热启动隔离演练

### 5.1 新增可重复演练脚本

新增独立脚本：

```text
scripts/experiment/regression_cold_cache_isolation_20261227.py
```

脚本不得命名为 `test_*.py`，避免被 unittest discovery 收录；若脚本会调用全量回归，更必须防止递归发现与执行。

脚本可以使用 `tempfile.TemporaryDirectory` 建立独立沙箱，使用 `core.data_kernel.test_isolation.capture_production_tree/diff_production_tree` 或 `ProductionTreeGuard` 记录真实 `E:\superTrader` 的前后元数据。脚本自身日志与 JSON 结果只写 `.agent_tmp`。

### 5.2 冷启动与热启动定义

- **冷启动首轮**：沙箱内目标缓存根目录不存在或为空；不得从真实生产缓存复制“预热”结果。每个目标缓存首次访问都必须走真实未命中／后台调度路径，外部数据由确定的合成数据或受控假件提供。
- **热启动第二轮**：沿用首轮沙箱生成的缓存，再次执行相同目标用例，验证命中、无重复后台写者、状态恢复和结果一致。
- **生产树零变化**：两轮前后真实 `E:\superTrader` 的 `created/deleted/modified` 均为空，`read_errors` 为空；`external_concurrent` 若为非空，本轮环境不静止，结果不得用于最终签收。

不能将“运行一次真实全量让缓存生成，再跑第二次”当作冷启动验收。真实缓存必须保持原状，只在旁边观察其元数据。

### 5.3 至少覆盖的场景

1. `stock_tags`：冷缓存 `offline=True` 单票标签路径，验证沙箱当日文件生成、非当日清理只在沙箱发生；生产当日／历史文件均不变。
2. `trend30_slot`：冷缓存计算与 flush，验证当前 slot 生成和保留最近 2 个 slot 的淘汰行为只在沙箱发生；第二轮命中不重复取数。
3. `sector_box`：冷缓存触发 SWR 后台计算，等待完成后沙箱文件存在；第二轮命中；`sector-box` 线程与 `_SECTOR_BOX_RUN` 均复位。
4. GM 板块轮动：无 GM SDK 冷进程执行目标测试；pending／ledger 仅写沙箱，真实 GM 调用为 0。
5. 后台异常路径：至少覆盖一个后台异常后 running 标志复位、桩与目录恢复，不留下延迟生产写入。

### 5.4 演练输出

输出 `.agent_tmp/regression_cold_cache_isolation_20261227.json`，至少包含：

- Python／pandas／numpy 版本、平台、命令、开始结束时间、退出码。
- 每轮测试 ID、子进程 PID、线程名、沙箱根目录和实际写路径。
- 每个生产路径变化对应的归因表。
- 冷／热两轮 `created/deleted/modified/read_errors/external_concurrent`。
- 沙箱内预期文件存在性、后台线程清零、mock 恢复、临时目录清理结果。
- 真实 GM／网络／终端调用计数为 0 的证据。

---

## 6. 统一验收命令与硬门槛

### 6.1 回归窗口

严格遵守根目录 `AGENTS.md`：

- fast／full 均只在工作区静止、无并行改码、无并行写工作区任务、GUI 主循环退出时执行。
- 若存在 OSC／板块轮动等生产进程会写本工作区，也必须在报告中如实记录并确保最终全量窗口无生产写入；不得让本任务脚本擅自终止生产进程。
- 回归期间不得编辑代码或运行其它会写工作区的排查脚本。
- 若只有外部运行时误报，按既有纪律在静止窗口重跑；不收入基线、不扩例外。

### 6.2 命令

```bash
python -m unittest tests.phase3.test_gm_main_sector_rotation -v
python -W error::ResourceWarning -m unittest tests.phase3.test_gm_main_sector_rotation -v
python -m unittest tests.phase3.test_pb_position_structure.TestOfflineTagPath tests.phase3.test_tag_batch_speed tests.phase3.test_sector_rank_consistency -v
python -W error::ResourceWarning -m unittest tests.phase3.test_gui_tags_nonblocking tests.phase3.test_market_beacon -v
python scripts/experiment/regression_cold_cache_isolation_20261227.py
python scripts/run_regression.py --fast
python scripts/run_regression.py
```

若 E2 归因增加其它写者，必须把对应专项测试追加到命令与报告，不得用上述列表限定排查范围。

### 6.3 通过条件

| 验收项 | 硬条件 |
|---|---|
| GM 离线导入 | 无 GM SDK 下真实执行并通过；无 discovery／import 错误 |
| 原板块轮动契约 | 全部原断言保留并通过；无删测／skip／基线豁免 |
| 冷缓存逐文件归因 | 5 个缓存 created/deleted/modified 项均有证据；新增写者同样登记 |
| 沙箱冷启动首轮 | 目标未命中路径真实执行、后台收尾完成、生产树 0 写入 |
| 沙箱热启动第二轮 | 缓存命中、结果一致、生产树 0 写入、无延迟后台任务 |
| 资源清理 | 无本项遗留线程、句柄、子进程和临时目录；ResourceWarning 复验通过 |
| 快速回归 | 退出码 0，失败 0 |
| 全量回归 | 退出码 0，基线外新增 0，实际总数与失败数完整记录 |
| 生产树守卫 | `production_tree_write_isolation` 通过，created/deleted/modified 均 0 |
| 生产行为 | 默认缓存、SWR、TTL、策略、账户及 OSC 研究产物零行为变化 |
| 安全边界 | 未改基线／豁免、未装依赖、未委托、未提交 Git |

任何硬条件未满足均只能交付 `BLOCKED` 或 `PARTIAL`，不得写 `DONE_APPLIED`。

---

## 7. 允许与禁止修改范围

### 7.1 优先允许

- `tests/phase3/test_gm_main_sector_rotation.py`
- 新增 `tests/phase3/gm_main_sector_rotation_driver.py`（或同模式等价文件）
- 经归因确认的相关测试夹具，优先包括：
  - `tests/phase3/test_pb_position_structure.py`
  - `tests/phase3/test_tag_batch_speed.py`
  - `tests/phase3/test_sector_rank_consistency.py`
- 必要的新隔离专项测试与非 `test_*.py` 驱动
- 新增 `scripts/experiment/regression_cold_cache_isolation_20261227.py`
- 本任务整改报告及 `.agent_tmp` 验收日志

### 7.2 条件允许

- `gui.py`
- `analysis/trend30/adapter.py`
- 其它生产模块

仅在满足 §4.3 的证据闸门、属于最小测试根目录注入点且行为不变时允许；否则不得修改。

### 7.3 禁止修改

- `scripts/run_regression.py` 的基线或失败判定
- `core/data_kernel/test_isolation.py` 的审计范围或豁免
- `execution/auto/gm_main_sector_rotation.py` 的策略信号、5 槽、20% 上限、执行窗口、下单和账户语义；E1 原则上不需要修改此文件
- OSC 生产代码、配置、账本、订单、现金、持仓、通知、影子臂、研究 run、冻结输入、FIX1／FIX2 裁决
- KILL_SWITCH、生产权重、数据层 ReadyGate／Manifest 语义
- 依赖清单与解释器环境

不得提交或推送 Git；不得执行真实或模拟委托。

---

## 8. DeepSeek 交付物与整改报告

必须新增：

```text
doc/solutions/2026-12-27_回归环境隔离_整改结果与验收.md
```

报告至少包含：

1. **最终状态**：`DONE_APPLIED / PARTIAL / BLOCKED`，并明确 FIX2 是否具备重新最终签收条件。
2. **修改文件清单与最小 diff 摘要**：测试夹具、驱动、脚本、条件性生产注入点分别列出。
3. **GM 假桩结构**：子进程模型、覆盖符号、fail-closed 函数、原断言执行结果、线程池与临时目录清理。
4. **逐缓存写者归因表**：测试 ID、完整调用链、写／删函数、触发条件、修复位置、单测试前后元数据。
5. **冷／热两轮证据**：沙箱为空的首轮与复用沙箱的第二轮；真实生产树三轮（专项／冷／热）变化均为 0。
6. **专项与全量实测**：解释器及依赖版本、实际命令、测试总数、通过／失败数、基线内外失败、耗时、退出码、日志路径。
7. **生产零行为变更证明**：生产代码是否改动；如改动，列默认路径哈希、行为等价测试和 SWR／TTL／QuoteBus 纪律检查。
8. **安全声明**：未扩大基线／豁免，未删除或预热真实缓存，未安装依赖，未修改策略或 OSC 研究结论，未执行委托，未提交 Git。
9. **未解决事项**：任何未归因写者、外部进程干扰、跳过项或环境阻断必须明确列出，不得隐藏。

最终汇总表：

| 项目 | 结果 |
|---|---|
| E1 GM 离线导入隔离 | 待填写 |
| 原板块轮动断言保留 | 待填写 |
| E2 五类缓存变化归因 | 待填写 |
| 测试夹具与后台收尾 | 待填写 |
| E3 冷启动首轮生产零写入 | 待填写 |
| E3 热启动第二轮生产零写入 | 待填写 |
| ResourceWarning／线程清理 | 待填写 |
| fast 回归 | 待填写 |
| 全量回归与基线外新增 | 待填写 |
| production_tree_write_isolation | 待填写 |
| 生产零行为变化 | 待填写 |
| 最终状态 | 待填写 |

---

## 9. 本任务与 FIX2 的签收关系

本任务只修复回归环境，不重做 OSC 机制研究，也不改变此前 FIX2 结论：

- `production_change_authorized=false`
- `production_ready=false`
- `canary_not_authorized=true`
- `recovery_eligible=false`
- 全部 380 笔仍为 `proxy_replay`，账户累计未解释差额仍为 `UNRECONCILED`

只有本任务硬门槛全部满足，并由独立验收复核通过后，才可把 FIX2 从“整改项通过、最终签收阻断”更新为“整改及全量环境验收通过”。这不等于恢复 OSC 生产或 canary。
