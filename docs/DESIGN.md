# 系统设计文档 · 活体大闸蟹多路召回与高温停运禁售履约联动（`crab_cold_recall`）

## 1. 系统定位与架构概览

- **领域**：AI/ML - 搜索与推荐
- **工程实现约束**：仅使用 Python 3.11 标准库，零第三方运行时依赖
- **业务对象与输出**：对象：中秋礼盒活体大闸蟹多路检索请求与高温停运禁售表；结果：校准融合可活发蟹塘池与超温/断氧禁售拦截单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| `crab_intent_parser` | 公母两重/湖区/只数意图解析与退化异常标记 | 模块门面 `service.py` | `src/crab_cold_recall/crab_intent_parser/contracts.py`, `src/crab_cold_recall/crab_intent_parser/intent_extractor.py`, `src/crab_cold_recall/crab_intent_parser/service.py` | `tests/test_crab_intent_parser.py` |
| `lake_origin_recall` | 阳澄湖/固城湖/兴化产区词法 BM25 召回与策略哈希绑定 | 模块门面 `service.py` | `src/crab_cold_recall/lake_origin_recall/contracts.py`, `src/crab_cold_recall/lake_origin_recall/lake_bm25_recall.py`, `src/crab_cold_recall/lake_origin_recall/service.py` | `tests/test_lake_origin_recall.py` |
| `weight_tier_recall` | 公母两重与礼盒规格 8 维向量余弦相似度召回 | 模块门面 `service.py` | `src/crab_cold_recall/weight_tier_recall/contracts.py`, `src/crab_cold_recall/weight_tier_recall/spec_vec_recall.py`, `src/crab_cold_recall/weight_tier_recall/service.py` | `tests/test_weight_tier_recall.py` |
| `heatwave_embargo_gate` | 显式优先级裁决与半开 UTC 高温停运时间窗拦截 | 模块门面 `service.py` | `src/crab_cold_recall/heatwave_embargo_gate/contracts.py`, `src/crab_cold_recall/heatwave_embargo_gate/embargo_evaluator.py`, `src/crab_cold_recall/heatwave_embargo_gate/service.py` | `tests/test_heatwave_embargo_gate.py` |
| `crab_rank_fusion` | Z-Score/RRF 融合、IPS 纠偏、max-shift Softmax、空集保护与自由能 OOD 拒识 | 模块门面 `service.py` | `src/crab_cold_recall/crab_rank_fusion/contracts.py`, `src/crab_cold_recall/crab_rank_fusion/calibrated_fusion.py`, `src/crab_cold_recall/crab_rank_fusion/service.py` | `tests/test_crab_rank_fusion.py` |
| `embargo_policy_store` | SQLite WAL `BEGIN IMMEDIATE` 乐观锁策略更新、回滚与跨模块哈希广播 | 模块门面 `service.py` | `src/crab_cold_recall/embargo_policy_store/contracts.py`, `src/crab_cold_recall/embargo_policy_store/policy_wal_store.py`, `src/crab_cold_recall/embargo_policy_store/service.py` | `tests/test_embargo_policy_store.py` |
| `crab_recall_ledger` | 召回池、禁售拦截单、同步事件持久化及原子 JSON 快照导出 | 模块门面 `service.py` | `src/crab_cold_recall/crab_recall_ledger/contracts.py`, `src/crab_cold_recall/crab_recall_ledger/recall_journal.py`, `src/crab_cold_recall/crab_recall_ledger/service.py` | `tests/test_crab_recall_ledger.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 | `heatwave_embargo_gate` | 多条禁售/加冰规则同时命中时，按 `(-priority, rule_id)` 显式裁决，杜绝规则列表顺序敏感或低优先级 `ALLOW_WITH_ICE_PACK` 覆盖硬禁运 | `src/crab_cold_recall/heatwave_embargo_gate/embargo_evaluator.py:56` | `tests/test_heatwave_embargo_gate.py::TestHeatwaveEmbargoGate::test_explicit_priority_arbitration_order_independent` |
| 版本生效时间窗重叠控制 | `heatwave_embargo_gate` | 高温停运城市时间窗强制归一化为 UTC 并采用半开区间 `start <= t < end`，确保左端点生效、右端点准时解除 | `src/crab_cold_recall/heatwave_embargo_gate/embargo_evaluator.py:32` | `tests/test_heatwave_embargo_gate.py::TestHeatwaveEmbargoGate::test_half_open_window_start_inclusive` |
| 同城多窗并存与全窗指纹 | `embargo_policy_store` / `heatwave_embargo_gate` | 窗口以复合键 `(city, start, end)` 归并，补录第二窗不覆盖旧窗；全部窗口字段进入确定性 `config_hash`，门控逐窗裁决，落入任一窗即拦截 | `src/crab_cold_recall/embargo_policy_store/policy_wal_store.py:60` | `tests/test_embargo_policy_store.py::TestEmbargoPolicyStore::test_same_city_second_window_coexists_without_losing_first` |
| 倒置窗整单拒收与旧版保留 | `embargo_policy_store` | 发布/回滚前校验 `window_end_utc > window_start_utc` 及重复窗，非法窗抛 `InvalidEmbargoWindowError`，`BEGIN IMMEDIATE` 事务回滚，不产生新修订、不广播，旧版本与 M2/M4/M7 订阅方指纹不变（HTTP 422） | `src/crab_cold_recall/embargo_policy_store/policy_wal_store.py:64` | `tests/test_embargo_policy_store.py::TestEmbargoPolicyStore::test_inverted_window_rejects_whole_publish_and_preserves_old_revision` |
| 新城默认裁决与保守拦截 | `heatwave_embargo_gate` | 无预报且无运时的新城按 28℃/30h 默认参数可计算裁决，并由 `P8_NEW_CITY_DATA_GAP` 保守拦截；有预报且运时已配未超限则带冰放行并打 `HEAT_ADVISORY_ICE_PACK_RISK` | `src/crab_cold_recall/heatwave_embargo_gate/embargo_evaluator.py:76` | `tests/test_heatwave_embargo_gate.py::TestHeatwaveEmbargoGate::test_new_city_without_forecast_or_transit_uses_28c_30h_defaults_and_blocks` |
| 风险标记排序/台账同口径 | `crab_rank_fusion` / `crab_recall_ledger` | 门控产出的 `risk_flags` 同时写入融合排序项、融合结果与 SQLite `crab_block_orders.risk_flags_json`，排序与台账共享同一标记集合 | `src/crab_cold_recall/crab_recall_ledger/recall_journal.py:92` | `tests/test_crab_recall_ledger.py::TestCrabRecallLedger::test_block_order_risk_flags_persisted_with_same_semantics_as_gate` |
| 并发更新乐观锁冲突拦截 | `embargo_policy_store` | 基于 SQLite WAL + `BEGIN IMMEDIATE` 与 `expected_revision` 乐观锁更新高温城市和死蟹赔付阈值，防止并发写丢失更新 | `src/crab_cold_recall/embargo_policy_store/policy_wal_store.py:153` | `tests/test_embargo_policy_store.py::TestEmbargoPolicyStore::test_stale_expected_revision_raises_optimistic_lock_conflict` |
| 极端得分数值溢出稳定性 | `crab_rank_fusion` | 融合概率归一化使用 max-shift Softmax，避免未校准大分数引发 `exp` 上溢或极小负分导致除零 | `src/crab_cold_recall/crab_rank_fusion/calibrated_fusion.py:46` | `tests/test_crab_rank_fusion.py::TestCrabRankFusion::test_max_shift_softmax_avoids_overflow_and_underflow` |
| 空集与零正样本安全评测 | `crab_rank_fusion` | 空召回集与全量被禁售拦截场景显式返回 `EMPTY_RECALL` / `ALL_EMBARGO_BLOCKED`，规避 `max()` 空序列或 Z-Score 除零崩溃 | `src/crab_cold_recall/crab_rank_fusion/calibrated_fusion.py:131` | `tests/test_crab_rank_fusion.py::TestCrabRankFusion::test_empty_recall_guard_prevents_crash` |
| 置信度校准与分布外拒识 | `crab_rank_fusion` | 基于 Helmholtz 自由能 `-T*logsumexp(logits/T)` 与领域信号阈值识别非生鲜 OOD 查询并触发 `OOD_REJECTED` | `src/crab_cold_recall/crab_rank_fusion/calibrated_fusion.py:60` | `tests/test_crab_rank_fusion.py::TestCrabRankFusion::test_free_energy_ood_rejects_non_fresh_queries` |
| 多路异构分数融合与位置纠偏 | `crab_rank_fusion` | 通过通道内 Z-Score + RRF 消除 BM25 与余弦相似度量纲失衡，并采用裁剪版 IPS 纠偏历史展示位次偏差 | `src/crab_cold_recall/crab_rank_fusion/calibrated_fusion.py:34` | `tests/test_crab_rank_fusion.py::TestCrabRankFusion::test_zscore_rrf_calibrates_heterogeneous_bm25_and_vec_scales` |
| 版本与参数变更缓存自动失效 | `embargo_policy_store` | 策略发布与回滚生成不可变 `config_hash` 并同步广播至 M2/M4/M7，保证候选召回、门控裁决与台账版本一致 | `src/crab_cold_recall/embargo_policy_store/service.py:92` | `tests/test_embargo_policy_store.py::TestEmbargoPolicyStore::test_broadcasts_config_hash_to_all_three_subscribers` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
