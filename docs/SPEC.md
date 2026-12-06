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
- `P6_HEAT_ADVISORY_ICEPACK` (priority=60) -> `ALLOW_WITH_ICE_PACK`
- `P7_QUOTA_SHORTFALL` (priority=50) -> `BLOCK` (`QUOTA_EXCEEDED_BLOCK`)

### 3.3 SQLite WAL 持久化与原子快照

- 数据库连接初始化开启 `PRAGMA journal_mode=WAL`、`PRAGMA synchronous=NORMAL`、`PRAGMA busy_timeout=5000`。
- 策略发布、回滚与熔断切换均在 `BEGIN IMMEDIATE` 事务中校验 `expected_revision == actual_revision`；若版本不匹配立即回滚并抛出 `OptimisticLockConflictError`（HTTP 409）。
- 策略快照与台账导出均采用 `tempfile.mkstemp` + `fsync` + `os.replace` 原子写入。
