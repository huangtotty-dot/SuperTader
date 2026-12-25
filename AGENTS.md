# AGENTS.md

## 全量回归运行纪律（2026-12-25，owner 拍板方案 A）

背景：`doc/review/2026-12-25_生产树审计GUI运行时例外补全评审建议.md`（含逐文件写入者核实与方案影响分析）。

1. **回归窗口 = 工作区静止 + GUI 退出**：`python scripts/run_regression.py`（含 `--fast`）只在无并行改码、无其他会写本工作区的并行任务（含排查脚本自身的 tmp 日志）、且 GUI 主循环已退出时执行。GUI 在线时生产树审计（production_tree_write_isolation）会把 GUI 运行时写入（thread_cpu／pushes_*／breadth_daily／chart_payload 等）误报为测试污染，2026-12-25 已两次实测。
2. **在线误报的处置**：若仅有 production_tree_write_isolation 失败且文件清单全为 GUI 运行时文件，判定为环境误报——停 GUI 后重跑确认；**不收入基线、不改审计例外清单**（例外扩大=对测试违规写生产树的漏检，尤其 per-symbol 缓存目录）。
3. 并行改码期间的回归结论一律视为无效证据：发现代码/测试文件 mtime 落在回归窗口内时，先停并行工作再重跑，不据半途版本下结论（2026-12-25 实测 12 个"全量红、单独绿"全部由此产生）。

## GUI 性能三条铁律（2026-11-22）

背景：`doc/solutions/2026-11-22_UI实时性深度诊断与架构优化.md` 第五节。11 月的 UI 卡顿病全是"新代码绕过老纪律"，故把纪律从注释变成闸门。守卫测试：`tests/phase3/test_architecture_guards.py`（静态源码断言，离线秒级）。

1. **TTL ≠ 轮询周期**：新端点必须声明服务周期（TTL 或 SWR 语义），并注册进守卫测试的 `_TTL_REGISTRY`（端点 / gui.py TTL 定位 / app.js 轮询定位 / 豁免理由）。TTL 落在危险带 `(0.8×周期, 周期]` 即相位病——每拍穿透缓存打网络（同型已复发 3 次：P1-9 → mw_head_stats → sentiment_live）。
2. **js_api 调用线程禁止同步网络与秒级重算**：统一 SWR 模板——旧值立返 + 后台单飞刷新。裸 `urlopen` 必须为 0（出网一律 `core.market_data.http_pool.pooled_get`，keep-alive 复用）；`requests.get/post` 新增会被基线拦下。
3. **行情消费必走 QuoteBus**：新增 `TencentProvider()` 直实例化会被守卫测试拦下。合法位置仅限 bus 本体与已登记的 fail-open 回退（同函数体必须带 `quote_bus` 引用）。

### 新端点 checklist

1. 声明服务周期，登记进 `tests/phase3/test_architecture_guards.py` 的 `_TTL_REGISTRY`（含前端轮询周期定位）。
2. TTL 与前端轮询满足：`TTL > 周期`（隔拍命中）或 `TTL ≤ 0.8×周期`（拍内去重）或登记 SWR 豁免理由。
3. 调用线程零同步网络、零秒级重算：旧值立返 + 后台单飞；出网走 `pooled_get`。
4. 实时行情走 `core.market_data.quote_bus.get_quotes`，不新增 `TencentProvider()` 直实例化。
5. 合并前跑 `python scripts/run_regression.py --fast`（静态守卫层五件套，秒级），全绿才合；等价替代：`python -m unittest tests.phase3.test_architecture_guards tests.phase3.test_http_pool_shared`。全量回归用 `python scripts/run_regression.py`（失败集 ⊆ 脚本顶部既存基线 ⇒ 退出码 0，基线外新失败 ⇒ 1）。
