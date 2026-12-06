# 技术规约：`crab_cold_recall`

## 1. 设计目标与约束

本项目面向中秋礼盒活体大闸蟹检索与冷链履约场景，在仅使用 Python 3.11 标准库的约束下，完成从检索意图解析、多路异构召回、高温/断氧禁售门控、分数校准融合与 OOD 拒识，到 SQLite WAL 乐观锁策略更新及审计台账落盘的完整工程实现。

## 2. 系统架构与有向无环图（DAG）

```mermaid
flowchart LR
    M1["M1: crab_intent_parser"] --> M2["M2: lake_origin_recall"]
    M1 --> M3["M3: weight_tier_recall"]
    M1 --> M4["M4: heatwave_embargo_gate"]
    M2 --> M4
    M3 --> M4
    M1 --> M5["M5: crab_rank_fusion"]
    M2 --> M5
    M3 --> M5
    M4 --> M5
    M1 --> M7["M7: crab_recall_ledger"]
    M4 --> M7
    M5 --> M7
    M6["M6: embargo_policy_store"] --> M2
    M6 --> M4
    M6 --> M7
    CORE["core/crab_wal_db.py"] --> M6
    CORE --> M7
```

所有跨模块依赖仅通过对方包的 `__init__.py`、`contracts.py` 或 `service.py` 暴露的数据契约与服务接口进行，禁止跨包引用私有算法模块。

## 3. 核心状态机与履约规则

### 3.1 融合状态输出分类

1. **`OOD_REJECTED`**：`domain_signal_strength < ood_min_domain_signal` 或 Helmholtz 自由能 $E(x) > \text{ood\_energy\_threshold}$ 时触发，直接拒绝非生鲜异域查询。
2. **`EMPTY_RECALL`**：生鲜领域查询在索引为空或无任何候选召回时返回空保护结果，不产生除零或空序列异常。
3. **`ALL_EMBARGO_BLOCKED`**：候选塘口全部被高温停运或断氧规则拦截时，返回降级建议并保留完整 `BlockOrder` 列表。
4. **`SHIPPABLE`**：存在至少一个可活发塘口，输出经 Z-Score + RRF + IPS 纠偏排序及 max-shift Softmax 概率分布的推荐列表。

### 3.2 高温停运禁售裁决优先级

当单个塘口同时命中多条禁售规则时，门控器按 `(priority DESC, rule_id ASC)` 裁决胜出规则：

- `P1_EXTREME_HEATWAVE` (priority=100) -> `BLOCK` (`OVERHEAT_EMBARGO`)
- `P5_CIRCUIT_BREAKER_HOLD` (priority=95) -> `BLOCK` (`CIRCUIT_BREAKER_BLOCK`)
- `P2_OXYGEN_DEFICIT` (priority=90) -> `BLOCK` (`OXYGEN_STARVATION_BLOCK`)
- `P3_WATER_TEMP_SPIKE` (priority=85) -> `BLOCK` (`WATER_TEMP_OVERHEAT_BLOCK`)
- `P4_TRANSIT_DURATION_CAP` (priority=80) -> `BLOCK` (`TRANSIT_TIMEOUT_BLOCK`)
- `P8_NEW_CITY_DATA_GAP` (priority=70) -> `BLOCK` (`NEW_CITY_DATA_GAP_BLOCK`)
- `P6_HEAT_ADVISORY_ICEPACK` (priority=60) -> `ALLOW_WITH_ICE_PACK`
- `P7_QUOTA_SHORTFALL` (priority=50) -> `BLOCK` (`QUOTA_EXCEEDED_BLOCK`)

### 3.2.1 同城多高温窗并存与版本指纹

- 同一城市允许同时挂载任意数量的半开 UTC 高温停运窗，策略存储以复合键 `(city, window_start_utc, window_end_utc)` 归并窗口；为同城补录第二窗时保留旧窗，禁止按城市覆盖。
- 全部窗口（含 `forecast_temp_c`、`reason_note`）均参与确定性 `config_hash` 计算，任一窗口新增、删除或修改都会改变指纹并失效 M2/M4/M7 订阅缓存；门控对同城全部窗口逐一裁决，评估时刻落入任一窗口即触发 `P1_EXTREME_HEATWAVE`。
- 发布与回滚前对全部窗口执行合法性校验：时间戳必须可解析为 UTC，且严格满足 `window_end_utc > window_start_utc`；倒置窗、缺字段窗或同 `(city, start, end)` 重复窗抛出 `InvalidEmbargoWindowError`，整单拒收。异常在 `BEGIN IMMEDIATE` 事务内触发回滚，不写入新修订、不广播，旧版本与三个订阅方的 `config_hash` 指纹保持不变；HTTP 接口映射为 `422 UNPROCESSABLE_ENTITY`。

### 3.2.2 新城默认参数与保守拦截

- 当目的城市既无 `city_ambient_temps_c` 气温预报、塘口 `transit_hours_by_city` 也无该城运时（且未命中任何预报窗口），判定为**新城**：召回裁决按默认气温 `new_city_default_temp_c=28.0`℃、默认运时 `new_city_default_transit_hours=30.0` 小时进行，保证可计算、不抛异常。
- 新城同时命中 `P8_NEW_CITY_DATA_GAP` 保守拦截规则（缺乏热浪判断依据时宁拦勿漏），结果为 `BLOCK / NEW_CITY_DATA_GAP_BLOCK`，并在评估记录、拦截单与门控批量结果上打 `NEW_CITY_DEFAULT_PROFILE` 风险标记。
- 当城市具备预报且塘口已配运时：运时未超 `max_live_transit_hours` 且气温处于 `[advisory_temp_c, heatwave_temp_c)` 加冰区间，则按 `P6_HEAT_ADVISORY_ICEPACK` 带冰放行并打 `HEAT_ADVISORY_ICE_PACK_RISK` 风险标记；运时超限仍由 `P4_TRANSIT_DURATION_CAP` 拦截。
- 运时缺失但其它依据充分的非新城场景，运时回退 30h 默认值并打 `TRANSIT_DEFAULT_USED` 标记，保持可观测。
- 风险标记在 M4 门控、M5 融合排序项（`FusedPondItem.risk_flags` / `FusionOutcome.city_risk_flags`）与 M7 台账（`crab_block_orders.risk_flags_json`）之间同口径贯通，排序与台账使用完全一致的标记集合。

### 3.3 SQLite WAL 持久化与原子快照

- 数据库连接初始化开启 `PRAGMA journal_mode=WAL`、`PRAGMA synchronous=NORMAL`、`PRAGMA busy_timeout=5000`。
- 策略发布、回滚与熔断切换均在 `BEGIN IMMEDIATE` 事务中校验 `expected_revision == actual_revision`；若版本不匹配立即回滚并抛出 `OptimisticLockConflictError`（HTTP 409）。
- 策略快照与台账导出均采用 `tempfile.mkstemp` + `fsync` + `os.replace` 原子写入。
