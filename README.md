# superTrader — OSC 自动交易与监控研究平台

本目录当前承载一条自动交易策略（超跌跳空确认，OSC），以及独立的市场监控、GUI、S1／IC 数据链和收盘后研究链。旧镜像做 T、开盘强制对齐、OGR、Renko／B7FF 与 S1 日频执行器均已退场；历史报告仅作证据存档，不是现行运行说明。

## 一、当前架构

| 进程／链路 | 入口 | 职责 |
|---|---|---|
| 市场监控与任务编排 | `main.py` | 持仓扫描、监控告警、盘前／盘中／盘后钩子；不执行 auto 委托 |
| OSC 自动交易 | `execution/auto/gm_main.py` | 09:31 预筛、10:00 买卖、14:50 风控；掘金自动委托唯一策略入口 |
| GUI | `gui.py` + `web/app.js` | 只读展示与人工操作接口；GUI 调用线程不得同步访问网络或做秒级重算 |
| 选股猎手 | `stock_hunter/main.py` | 概念、行业与选股研究管线，由 GUI 或脚本按需调用 |
| EOD 研究链 | `core/eod_research_chain.py` | 收盘后 DAG、输入版本幂等、核心研究与只读影子结算 |
| S1／IC 数据链 | `scripts/s1_daily_runner.py`、`core/s1_daily_scheduler.py` | 面板、scores／nav 一致性和 IC 调权门禁；不是已退役的 S1 日频交易执行器 |

### 自动交易包

`execution/auto/oversold_gap_confirm/` 是 OSC 策略实现：`prescreen` 负责预筛，`decision` 负责信号判定，`executor` 负责预算与计划，`gateway` 负责柜台适配，`hooks` 负责时间窗编排，`runtime` 负责运行时状态。

`execution/auto/framework/` 只保留通用归属锁、服务和网关。`gm_main.py` 是宿主，不应重新长出策略内部规则。

### 数据与控制面

- `core/market_data/`：行情 Provider、QuoteBus 与质量元数据。实时行情消费统一走 QuoteBus；旧字典接口只保留给兼容与展示。
- `core/data_kernel/`：Manifest、输入指纹、ReadyGate、并行对比与访问注册表。旧状态文件在迁移期内可能是兼容投影，不能冒充独立真源。
- `core/eod_research_chain.py`：核心主链和可选影子臂分别声明依赖；影子失败不得拖垮核心主链。
- `core/osc_*_shadow.py`：独立前向研究记录，只写各自验证目录，不得改委托、现金、账本、持仓、官方净值或生产参数。

## 二、目录边界

| 目录 | 当前用途 |
|---|---|
| `core/` | 生产监控、数据层、EOD 与现行影子模块 |
| `analysis/` | 指标、趋势与共振等分析算法 |
| `execution/` | OSC 自动交易宿主、策略包和通用执行框架 |
| `stock_hunter/` | 选股猎手代码及其运行数据 |
| `scripts/` | 正式运维入口、回测和研究驱动脚本 |
| `scripts/experiment/` | 有日期与实验语义的研究脚本；不是生产入口 |
| `data_cleaning/` | 行业／概念分类与历史数据整理证据 |
| `tests/` | 架构守卫、集成测试和冒烟测试 |
| `t_io/` | 运行状态、行情缓存、账本、成交与研究产物；整体不入库，仅明确放行的源码例外可跟踪 |
| `doc/` | 方案、验收与历史研究证据；历史文档不代表当前架构 |

## 三、冗余与保留原则

1. 生产无引用不自动等于可删：正式运维入口、定时任务、动态加载模块和研究复现脚本必须另行核对。
2. 已退场策略的执行代码、专属探针、失效测试和死分支应整链删除，不留“开关制复活”路径。
3. 历史报告、自然样本、成交与账本证据默认保留，不能为减少文件数而删除审计证据。
4. `backup/`、`tmp/`、`.pytest_cache/`、`__pycache__/` 和 `*.pyc` 是可再生或一次性本地产物，不入库，可定期清理。
5. 研究结论未晋级不等于研究证据是垃圾；是否删除研究输入与输出应服从数据保留策略，而不是只看导入图。

## 四、架构硬约束

- 出网统一走 `core.market_data.http_pool.pooled_get`，不得新增裸 `urlopen` 或绕开连接池。
- 实时行情统一走 `core.market_data.quote_bus.get_quotes`；禁止新增 `TencentProvider()` 直实例化，登记的 fail-open 回退除外。
- 新 GUI 端点必须声明 TTL／SWR 语义并登记架构守卫，避免 TTL 与前端轮询形成相位穿透。
- 测试不得写生产根目录；生产调权不得绕开 ReadyGate。
- 只读影子不得产生委托，不得补写历史自然样本，不得把测试样本当生产绩效。

## 五、验证

```bash
# 快速架构守卫：合并前运行
python scripts/run_regression.py --fast

# 全量回归：失败集须位于脚本顶部既存基线内
python scripts/run_regression.py
```

运行回归前须停止并行改码和写入工作区的任务，并退出 GUI、暂停 `main.py` 监控和 `watcher.py`，完成后恢复；否则生产树写入隔离检查可能把正常运行写入误判为测试污染。不得为追求“全绿”扩大白名单或把新失败塞入基线。

## 六、已退场链

旧镜像做 T、OPEN_ALIGN、OGR、Renko／B7FF 和 S1 日频执行链均已删除。相关历史研究文档可以继续作为决策证据，但不得照旧文档恢复源码、探针、生产开关或委托入口。退场守卫见 `tests/phase3/test_legacy_chain_retired.py` 与 `tests/phase3/test_t_era_removed.py`。
