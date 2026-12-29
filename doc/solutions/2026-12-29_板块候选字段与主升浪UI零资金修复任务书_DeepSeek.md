# 2026-12-29 板块候选字段与主升浪 UI／零资金修复任务书（DeepSeek）

## 0. 任务信息

- 执行人：DeepSeek
- 工作目录：`E:\superTrader`
- 优先级：P1
- 任务性质：先取证、后最小修复；三个工作包可独立修改、独立测试、独立交付
- 结果文件：`E:\superTrader\doc\solutions\2026-12-29_板块候选字段与主升浪UI零资金修复结果_DeepSeek.md`
- 今日复盘：`E:\superTrader\doc\review\dailyReview\20261229\复盘.md`
- 今日 UI 链路原始证据：`E:\superTrader\doc\review\dailyReview\20261229\evidence\ui_chain_post1535.json`
- 今日 UI 链路摘要：`E:\superTrader\doc\review\dailyReview\20261229\evidence\ui_chain_summary_post1535.json`

开工前必须先读 `E:\superTrader\AGENTS.md`，并遵守其中的 GUI 性能纪律与回归窗口要求。本任务书给出的行号用于定位，应以当前工作区实际代码为准，不得机械按行号覆盖。

## 1. 背景与目标

2026-12-29 复盘发现三个相互独立的问题：

1. 板块轮动当日扫描已成功，但 scan 产物没有 `launch_signals／offensive_signals／fail_reasons`，UI 因字段缺失将参考候选展示为空。
2. 主升浪 UI 在页面跨天保持打开时，可能仍停留在旧 followup 日期，不能自动呈现新日期数据。
3. 主升浪独立模拟账户返回 `account_ok=true`，但总资金和现金均为 0；现有代码无法区分真实零资金、字段未识别和账户异常，并存在买入队列被当作已消费的风险。

目标不是“让 UI 看起来有数字”，而是：

- 保留字段缺失与真实空列表的语义差异。
- 保留真实 0 与资金未知／不可用的语义差异。
- 让运行版本、scan 写入、后端读取和 UI 展示形成可验证链路。
- 资金不可信时禁止买入且不得消费 pending；不得妨碍纯卖队列。
- 不通过手工补造历史产物、伪造账户资金或重启冒称代码修复。

## 2. 已核实的现场事实

### 2.1 板块轮动

- 2026-12-29 15:35:00 出现 `sched_scan_enter`。
- 15:35:43 出现 `scan_ok` 与 `sched_scan_finish(ok=true)`，耗时 43,625 ms。
- 当日 Top3：光通信、华为产业链、商业航天。
- 漏斗为 `4,975 → 124 → 94 → 8 → 0 → 1`。
- 防御候选为 3 条，最终保留 1 条；pending 买为 **601665 齐鲁银行**，卖为空，`consumed_on=null`，不能写成已成交。
- 当日原始 sector scan 只包含：
  `version／as_of／generated_at／entry／exit_rule／sentiment／top_boards／signals／diagnostics`。
- 当日原始 scan 缺少 `launch_signals／offensive_signals／fail_reasons`。缺字段不等于这些候选的真实数量为 0。
- 当前工作区的 `strategies/sector_rotation_ma5.py` 已存在参考候选生成与返回逻辑：
  - 约 377 行：创建 `launch_signals`。
  - 约 424～490 行：生成 `fail_reasons` 并追加 launch 候选。
  - 约 503～504 行：`generate_signals()` 返回 `launch_signals`。
  - 约 864 行：防御覆盖前保存 `offensive_signals = list(res.get("signals") or [])`。
  - 约 893～894 行：写入 `n_offensive` 和 `res["offensive_signals"]`。
- `execution/auto/gm_main_sector_rotation.py` 约 589 行调用 `run_scan()`，约 663 行通过 `{k: v for k, v in res.items() if k != "config"}` 写 scan，按当前源码应保留新增字段。
- `core/sector_rotation_ui.py` 约 216～221、260～274 行在字段缺失时使用空数组，同时给出 `launch_present=false／offensive_present=false`。
- `web/app.js` 约 9259～9303 行已能区分“旧版扫描缺字段”和真实空列表，并提出重启提示；该区分不得删除。
- 生产进程约 09:04 启动，而相关字段的工作区改动约 10:26 才出现。运行版本与工作区源码存在时间错位证据，但实际加载文件、模块路径和哈希仍需核实。

### 2.2 主升浪研究／正式信号与 UI

- 主升浪 15:35:55 已生成当日 scan／pending／followup。
- 研究池 592、根信号 21、质量通过 69、研究买点 2：**002819 东方中科、003040 楚天龙**。
- `comp=25.0 < 45`，正式 `signals=[]`、pending 买卖均空是闸门结果，不等于研究层无候选。
- 不得通过降低 comp 45、修改选股阈值或绕过闸门来制造正式候选。
- `web/app.js` 约 8849～8858 行 `_mwSyncFollowupDates()` 在旧选择仍存在于日期列表时优先保留旧选择，不会自动切换到 `latest`。
- 约 8999 行 `renderMainWaveAuto()` 仅在 `!_mwFollowupCur` 时加载 followup。
- 约 9002～9021 行 `loadMainWaveFollowup()` 使用 60 秒前端缓存。
- 约 18211～18216 行 auto 页每 10 秒只调用 `loadMainWaveAuto(false)`。
- 上述是源码静态定位，**尚未做浏览器跨天点击实测**，交付时必须把静态证据和实测证据分开陈述。

### 2.3 主升浪独立模拟账户

- 账户标识：`main-wave-ma5-v0.1`。
- strategy id：`f07270e0-0286-11f2-8941-98fa9b8df5e7`。
- 当前 live 状态：`account_ok=true`、`total_capital=0.0`、现金 0、持仓 0。
- 这些字段不足以证明账户真实资金就是 0，也不足以排除账户绑定或 SDK schema 解析问题。
- `execution/auto/gm_main_main_wave.py` 当前相关逻辑：
  - 约 169～187 行 `parse_cash()`：仅识别数字，或 dict 中 `available／available_cash／cash`；nav 仅识别 `nav／account_nav`，且只接受大于 0 的值。
  - 约 190～199 行 `compute_total_capital()`：`available` 使用 `or 0.0`，无有效 nav 时返回现金＋持仓市值；缺字段可能被静默转成 0。
  - 约 202～222 行 `_account_snapshot()`：只要未抛异常就返回 `ok=true`，即使现金 schema 未识别、总资金为 0。
  - 约 652～664、738～758 行：init 和 on_bar 会把该快照写入 live_status。
  - 约 386～388 行：`execute_open_orders()` 对 `total_capital<=0` 只追加 `buy_abort_capital` 和 skipped。
  - 约 456～465 行：后续仍可能把 pending 标为已消费并写 `open_executed`，存在“未实际买入却消费买队列”的风险。
- 根因尚未证实。候选方向包括真实零资金、账户绑定错误、SDK 返回 schema 未识别、状态写入问题；未取得证据前不得单选其一宣称已定位。

## 3. 工作包 A：板块轮动参考候选字段链路

### A1. 先核实运行版本，不要盲目重写策略

1. 只读检查生产启动入口、部署壳、模块搜索路径以及实际可能加载的 `sector_rotation_ma5.py` 路径。
2. 对“工作区文件”和“部署／启动实际引用文件”分别记录：
   - 绝对路径；
   - 文件 SHA-256；
   - 文件 mtime；
   - 包含 `launch_signals／offensive_signals／fail_reasons` 的关键函数是否存在。
3. 如可从不注入代码、不扰动进程的现有日志／启动信息判断加载路径，可引用；不得向生产进程注入 introspection，不得为了取证调用真实 GM。
4. 核对 `run_scan()` 返回值到 `scan_latest` 的完整透传链路，重点检查部署版本是否在 writer 前丢弃字段。
5. 当前工作区代码若已经正确，不得为了制造 diff 而重写；应提交 writer 透传回归测试、版本错位证据和生产验收步骤。

### A2. 最小修复要求

- 保证一次真实扫描的 scan JSON 明确包含：
  - `launch_signals`：数组；真实无候选时为 `[]`；
  - `offensive_signals`：数组；真实无候选时为 `[]`；
  - `fail_reasons`：使用当前策略既有结构，不改变语义。
- 防御正式 `signals` 的生成、排序和下单语义不得变化。
- `offensive_signals` 必须在防御结果覆盖前保存，不能反过来把防御最终结果当成进攻候选。
- writer 不得通过字段白名单意外丢弃上述字段。
- UI 必须继续区分：
  - 字段缺失：旧版／不完整 scan，数量显示未知或不可判定，并保留重启／版本提示；
  - 字段存在且为 `[]`：真实为 0；
  - 字段存在且非空：展示真实参考候选。
- 不得把研究候选、进攻参考候选混入正式下单信号。
- 不得手工改写 2026-12-29 的 scan 来补字段；历史产物继续作为现场证据保留。

### A3. 可选小项：防御候选全集

今日防御子策略有 3 条候选、最终持久化 1 条。如果 owner 需要 UI 展示“防御候选全集”，可新增独立的参考字段保存过滤／排序前的 3 条候选，但必须：

- 与正式 `signals`、最终选中项和 pending 完全分离；
- 不改变防御排序、风控和下单结果；
- 在结果文档说明字段定义及候选被最终过滤的原因；
- 若不在本次实现，明确列为未解决项，不得声称已提供防御全集。

### A4. 定向测试

复用并补充：

- `tests/phase3/test_sector_rotation_ma5.py`
- `tests/phase3/test_sector_rotation_ui.py`
- `tests/phase3/test_gm_main_sector_rotation.py`

至少覆盖：

1. 策略返回 launch／offensive／fail_reasons。
2. 防御覆盖前后的 offensive 候选不丢失、不串用。
3. 沙箱 driver 扫描后，scan_latest 实际持久化上述字段及内容。
4. 字段存在且为空时，UI 数据层返回真实空数组且 `present=true`。
5. legacy 缺字段时，`present=false`，不得伪造真实 0。
6. 所有 driver 测试重定向到临时目录并使用 SDK 桩，真实 GM 调用数为 0。

建议定向命令：

```bash
python -m unittest tests.phase3.test_sector_rotation_ma5 tests.phase3.test_sector_rotation_ui tests.phase3.test_gm_main_sector_rotation
```

记录实际执行命令、完整退出码和失败明细；不能只粘贴“通过”。

### A5. 生产验收边界

代码修复与生产重启是两个阶段。DeepSeek 本任务内不得自行停止或重启生产策略。代码与离线测试完成后，向 owner 提交单独维护窗口步骤：

1. owner 授权并退出／重启对应策略进程。
2. 核对新进程加载文件路径和哈希。
3. 等下一次真实生产扫描自然生成新 scan，不手工补造。
4. 验证 scan 字段存在、UI `present=true`，参考候选内容与 scan 一致。
5. 若字段存在且为空，按真实 0 展示；若仍缺字段，继续查实际加载链路，不得再次只以“需要重启”收尾。

若未获生产维护窗口，结果必须写“离线修复／测试已完成，生产重启与下一次扫描未验收”，不得写“生产已恢复”。

## 4. 工作包 B：主升浪 followup UI 跨天与迟到文件刷新

### B1. 预期交互

在不改变 auto 10 秒轮询、后端既有 TTL 语义的前提下，完成最小前端修复：

1. **自动跟随模式**：页面原本跟随最新日期时，新 `latest` 出现应自动切换到新日期，并强制重读该日期 followup，不能被 60 秒旧缓存继续挡住。
2. **历史查看模式**：用户明确选择历史日期后，10 秒轮询不得强行跳回最新；可显示“已有新日期”的轻量提示，并保留用户当前选择。
3. 用户从历史日期主动切回最新时，应加载最新数据。
4. 首次加载只发必要请求；latest 变化只触发一次必要的数据刷新，避免 render／poll／cache 互相触发重复请求。
5. 处理异步竞态：用户切换日期后，较早发出的旧日期响应不得覆盖新选择。可使用请求序号、日期比对或等效方式。
6. 无文件、无数据、请求失败继续显示可读状态，不得把缺文件或失败写成 0 条候选。
7. 保持现有 DOM id、样式和其他主升浪面板行为；不重写整个 app.js，不引入大型框架。

### B2. 实现提示，而非指定唯一方案

- 明确记录当前是“跟随 latest”还是“用户固定历史日期”，不要仅用 `_mwFollowupCur` 非空来判断。
- `_mwSyncFollowupDates()` 应能识别 latest 变化，但不能覆盖显式历史选择。
- 对 latest 变化的数据加载，扩展现有加载函数的显式强制刷新选项，或采用等效的最小缓存失效方式；不要全局关闭缓存。
- `renderMainWaveAuto()`、轮询和日期下拉事件之间要避免重复加载。
- 每次异步返回时校验请求对应的日期／选择版本。
- 若修改轮询周期、TTL 或缓存服务语义，必须同步 `tests/phase3/test_architecture_guards.py::_TTL_REGISTRY` 与相关注释；若未修改，不得做无关登记变更。

### B3. 定向测试

现有 `tests/phase3/test_main_wave_ui.py` 主要覆盖 Python 后端和核心规则，不足以证明 JS 跨天行为。复用 `tests/phase3/th_ui_harness.js` 的“提取函数＋DOM 桩”方式新增轻量 Node 测试，建议文件：

`tests/phase3/test_main_wave_followup_ui.js`

不必引入大型依赖。至少覆盖：

1. 初次加载 latest=A，展示 A。
2. 自动跟随时 latest 从 A 变为 B，自动切到 B，并强制请求 B；旧缓存不能阻止更新。
3. 用户显式选择 A 后 latest 变为 B，仍停留 A，可出现新日期提示。
4. 用户再切回 latest，展示 B。
5. A 的请求晚于 B 返回时，不得用 A 覆盖 B。
6. latest 连续多次轮询不变时，不发生额外强制刷新。
7. followup 文件缺失、接口失败时显示未知／无数据／失败原因，不显示伪造的 0。
8. 不破坏既有主升浪后端测试。

建议命令（以实际新增测试文件名为准）：

```bash
node tests/phase3/test_main_wave_followup_ui.js
python -m unittest tests.phase3.test_main_wave_ui
```

### B4. 浏览器实测要求

当前只有静态定位。若环境允许，在不操作生产账户、不点击交易按钮的前提下做只读 UI 验证，并记录步骤和结果；至少验证：

- 同日迟到 followup 文件出现后的刷新；
- 模拟 latest 跨日期变化；
- 历史日期不被轮询强制跳走；
- 快速切换日期时旧响应不覆盖新选择。

若无法做真实浏览器验证，明确写“仅完成 Node DOM 桩测试，未做浏览器实测”，不得以静态代码审阅替代实测。

## 5. 工作包 C：主升浪账户资金解析与 pending 防误消费

### C1. 先做根因分类，不得直接填默认资金

先整理现有日志、脱敏状态产物和已有终端证据，回答：

1. strategy id 与独立模拟账户的绑定是否一致。
2. 当前能取得的原始 cash／nav／positions 返回结构包含哪些字段名和类型。
3. 是确实返回数值 0，还是字段缺失、嵌套层级不同、字段名未识别或 SDK 对象未被当前解析器支持。
4. live_status 中的 0 是解析结果、fallback，还是实际账户值。

离线阶段不得为取证发起真实 GM 调用。若缺少真实返回结构，结果中列出“尚需 owner 在授权窗口执行的只读取证步骤”，不得假装已确认根因。输出证据须脱敏：不得暴露 token、完整资金账号、凭证或其他敏感字段。

### C2. 资金状态必须显式区分

采用最小、可兼容的状态设计，至少区分：

- 查询成功且资金字段可解析、总资金大于 0：可进入既有买入资金检查；
- 查询成功且真实总资金为 0：明确的零资金状态，禁止买入；
- 查询成功但 schema／必需字段未知：资金未知或不可用，禁止买入；
- 查询异常：查询失败，禁止买入；
- 纯卖队列：不得因买入资金不可用而被无关阻断。

可增加 `capital_status／capital_reason／capital_ok` 等明确字段，也可采用等效命名，但必须保持 UI、live_status 和执行层语义一致：

- 不得再把缺字段静默转成真实 0。
- 不得仅凭 `account_ok=true` 就认定“资金可交易”。若保留它表示查询成功，执行层和健康展示必须另看资金有效状态。
- UI／状态文本需区分“真实零资金”和“资金未知／解析失败”。
- 真实 0 必须原样展示；未知不得显示成 0。
- 不用默认 50 万元、其他账户资金或前收数据补齐。
- 不自行修改 strategy id、真实账户绑定或资金数值。若最终证实账户真实零资金，代码只负责准确展示与禁止买入，账户初始化交由 owner 处理。

### C3. pending 与执行语义

当存在待买队列且资金为真实 0、未知、不可用或查询失败时：

1. 不发起买入委托。
2. 记录明确的 `buy_abort_capital` 或等效诊断，包含资金状态／原因，但不记录敏感信息。
3. 对应 pending 买项必须保持未消费，不得写 `consumed_on`。
4. 不得写入表示已成功执行的 `open_executed`；如确需记录本次中止，使用与成交明确区分的既有诊断／skipped 结构。
5. 后续资金恢复有效时，未消费 pending 能按既有规则重新接受检查，不重复下单。
6. 纯卖队列应按原逻辑处理，不因为现金未知或 0 而被误伤。
7. 不改变 comp、买点、仓位计算规则或其他交易阈值。

### C4. 定向测试

新增或扩展主升浪账户离线测试；若新建，建议：

`tests/phase3/test_gm_main_main_wave_account.py`

所有 GM／SDK 必须使用桩，所有输出重定向到临时目录。至少覆盖：

1. 数字现金和当前支持的 dict schema 正常解析。
2. 真实现金 0、nav 0、无持仓时，识别为“真实零资金”，不是未知。
3. 现金字段缺失时识别为未知，不得 fallback 为真实 0。
4. 未知 dict／对象 schema 不得被当成真实 0。
5. 有效 nav 的总资金计算保持原语义。
6. 无有效 nav 时，现金＋持仓市值计算正确。
7. 持仓市值非 0 时，不得仅因可用现金 0 就误判总资金为 0。
8. 有待买、资金真实 0：委托数 0，pending 未消费，无虚假 `open_executed`。
9. 有待买、资金未知／查询失败：同上。
10. 纯卖队列在买入资金无效时仍按既有卖出路径处理。
11. 资金恢复后 pending 可重试，且桩断言不会重复下单。
12. init 与 on_bar 写出的 live_status 对真实 0、未知、查询失败给出不同状态。
13. 测试中的真实 GM 调用数为 0，生产目录元数据不变。

命令按实际测试文件调整并原样记录，例如：

```bash
python -m unittest tests.phase3.test_gm_main_main_wave_account
python -m unittest tests.phase3.test_main_wave_ui
```

### C5. 生产验收边界

- 离线测试不能证明真实账户已修复。
- 若根因需要真实 SDK schema 或账户绑定证据，给出 owner 授权的只读核验步骤，不自行调用。
- 生产恢复后首次状态刷新应验证账户标识、资金状态和 live_status 一致。
- 若真实资金为 0，正确验收结果是“显示零资金并禁止买入、pending 不被误消费”，不是伪造一个正数。
- 若真实资金非 0，需证明原始返回字段、解析值和 UI 值一致后，才可认定 schema 修复完成。

## 6. 三个工作包共同禁止项

1. 不启动、停止或重启生产策略；不关闭 GUI；不发起真实 GM 调用；不下单、撤单或改单。
2. 不修改交易阈值、comp 45、选股规则、扫描时点、缓存新鲜度、TP20 记录、其他账户前收／收益，不恢复旧 T。
3. 不修改主升浪正式信号闸门来制造候选，不把研究买点当正式买点。
4. 不手工补造 2026-12-29 的 scan、pending、followup、live_status 或成交记录，不覆盖现场证据。
5. 不用默认资金、其他账户资金或硬编码候选掩盖问题。
6. 不扩大回归失败基线，不扩大生产树审计例外，不删除既有架构守卫。
7. 不做无关重构、格式化整文件、批量改名或引入大型依赖。
8. 不处理本次范围外的 EOD `inputs_changed_during_run` 和 TP20 记录问题；它们不是这三个工作包的附带修复项。
9. 不执行 git commit／push／reset／rebase 等仓库变更操作。

## 7. 测试与回归纪律

### 7.1 定向测试

- 所有测试使用临时目录和 SDK／DOM 桩。
- 测试前后记录相关生产产物的路径与元数据；不得因测试改写生产目录。
- 结果文档逐项列出真实执行命令、退出码、用例数和失败明细。
- 若某条建议命令因实际文件名改变而调整，写出调整后的真实命令。
- 未执行的测试必须写“未执行＋原因”，不能写成通过。

### 7.2 静态守卫与全量回归

`python scripts/run_regression.py`（包括 `--fast`）只能同时满足以下条件时运行：

- 工作区静止，无并行改码；
- 无其他会写本工作区的并行任务；
- GUI 主循环已经退出。

不得自行退出 GUI 来制造窗口。GUI 在线或存在并行写入时，明确记录“未运行及原因”。

满足窗口时，可执行：

```bash
python scripts/run_regression.py --fast
```

以及按任务需要执行：

```bash
python scripts/run_regression.py
```

等价静态守卫定向命令：

```bash
python -m unittest tests.phase3.test_architecture_guards tests.phase3.test_http_pool_shared
```

回归期间发现代码／测试文件 mtime 落在窗口内，结论无效，应先报告，不据半途版本下结论。若只有 `production_tree_write_isolation` 失败且清单全为 GUI 运行时文件，按 `AGENTS.md` 判定环境误报并在合法窗口重跑；不得收入基线或扩大审计例外。

## 8. 交付要求

完成三个工作包后，创建：

`E:\superTrader\doc\solutions\2026-12-29_板块候选字段与主升浪UI零资金修复结果_DeepSeek.md`

每个工作包必须独立包含：

1. **根因证据**：已证实／未证实分开；附路径、哈希、字段结构或测试证据。
2. **修改文件清单**：逐个说明修改目的；未改代码也要明确说明。
3. **最小 diff**：只展示相关改动，不粘贴整份大文件。
4. **隔离测试**：真实命令、退出码、用例数、临时目录／SDK 桩说明。
5. **语义验收**：
   - A：缺字段≠真实 0；参考候选≠正式下单信号。
   - B：静态定位≠浏览器实测；跟随 latest≠强制跳出历史查看。
   - C：真实 0≠未知资金；查询成功≠资金可交易；中止买入≠已消费／已成交。
6. **未解决项**：生产重启、下一次真实扫描、真实账户只读取证、浏览器实测等未完成事项必须单列。
7. **生产验收步骤**：只给步骤和实际结果，不在未授权时执行。

结果文档末尾增加总表：

| 工作包 | 根因状态 | 代码修改 | 离线测试 | 生产验收 | 遗留风险 |
|---|---|---|---|---|---|
| A 板块候选字段 | 已证实／待证实 | 文件或“无” | 命令与退出码 | 已做／未做及原因 | 明确列出 |
| B 主升浪 UI 跨天 | 已证实／待证实 | 文件或“无” | 命令与退出码 | 已做／未做及原因 | 明确列出 |
| C 主升浪零资金 | 已证实／待证实 | 文件或“无” | 命令与退出码 | 已做／未做及原因 | 明确列出 |

## 9. 最终验收口径

只有同时满足以下条件，才可把对应工作包标为“离线修复完成”：

- 根因有证据，或清楚说明根因仍待何项生产只读证据；
- 修改最小且不越过禁止项；
- 定向测试真实执行并通过；
- 资金／字段／UI 状态没有混淆未知与真实 0；
- 没有真实 GM 调用、生产写入或队列误消费；
- 未把代码修复、生产重启和生产扫描验收混为一谈。

生产重启、真实账户状态、下一次生产扫描或浏览器行为若未实际验证，一律标为“待生产／待浏览器验收”，不得宣称全部恢复。
