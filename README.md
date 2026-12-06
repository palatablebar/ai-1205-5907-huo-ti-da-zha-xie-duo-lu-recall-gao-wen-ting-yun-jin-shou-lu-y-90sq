> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 活体大闸蟹多路召回与高温停运禁售履约联动 (`crab_cold_recall`)

基于 Python 3.11 标准库实现的活体大闸蟹多路召回、冷链履约禁售网关、校准融合排序与 SQLite WAL 策略同步服务（零第三方依赖）。

## 系统组成与模块结构

`src/crab_cold_recall/` 采用严格无环有向图（DAG）组织 7 个独立子包与核心 WAL 持久化层：

1. **`crab_intent_parser`**（M1）：解析公/母两重（如 `公4.0两 母3.0两`）、产区湖区（阳澄湖/固城湖/兴化/太湖/洪泽湖/高邮湖）、礼盒只数与 ISO-8601 UTC 时间戳，记录退化异常标记与领域信号强度。
2. **`lake_origin_recall`**（M2）：产区词法 Okapi BM25 召回路，绑定禁售策略 `config_hash` 并按需过滤/标记停运湖区。
3. **`weight_tier_recall`**（M3）：基于公母两重、礼盒只数、礼盒档位与冷链等级的 8 维规格向量余弦相似度召回路。
4. **`heatwave_embargo_gate`**（M4）：显式优先级裁决多条高温/溶氧/水温/时效/配额/新城数据缺口规则与半开 UTC 高温停运时间窗 `start <= t < end`（同城多窗并存、逐窗拦截），生成超温/断氧/新城禁售拦截单（`BlockOrder`），并对新城默认裁决（28℃/30h）、带冰放行等场景输出贯通排序与台账的风险标记。
5. **`crab_rank_fusion`**（M5）：对 BM25 与向量两路异构分数执行 Z-Score + RRF 校准融合与 IPS 位置纠偏、数值稳定 max-shift Softmax、空召回集与全拦截保护，以及 Helmholtz 自由能 OOD 拒识非生鲜查询；排序项携带与门控同口径的 `risk_flags`。
6. **`embargo_policy_store`**（M6）：基于 SQLite WAL `BEGIN IMMEDIATE` 乐观锁更新高温停运城市（同城多窗按 `(city,start,end)` 复合键并存、全窗纳入 `config_hash`）与死蟹理赔熔断阈值；倒置/重复窗口整单拒收并回滚，保留旧版本与订阅方指纹；同步广播 `config_hash` 至 `lake_origin_recall`、`heatwave_embargo_gate` 与 `crab_recall_ledger`。
7. **`crab_recall_ledger`**（M7）：将召回池结果、禁售拦截单与策略同步审计事件写入 SQLite WAL，并支持 `tempfile + os.replace` 原子 JSON 快照导出。

## 快速运行

### 运行单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 运行 CLI 子命令

```bash
# 中秋活蟹召回与策略版本同步演示
PYTHONPATH=src python3 -m crab_cold_recall.cli demo

# 脏数据、半开时间窗边界、OOD 拒识、乐观锁冲突与熔断回滚演练
PYTHONPATH=src python3 -m crab_cold_recall.cli degraded

# 单条召回查询
PYTHONPATH=src python3 -m crab_cold_recall.cli recall \
  --query "阳澄湖 公4.0两 母3.0两 8只 中秋礼盒" \
  --city "上海" \
  --boxes 2 \
  --at "2026-09-14T08:00:00Z"
```

### 启动 HTTP 服务与 Docker Compose

```bash
# 本地启动标准库 ThreadingHTTPServer
PYTHONPATH=src CRAB_PORT=18707 python3 -m crab_cold_recall.server

# Docker Compose 一键部署（宿主机默认映射 18707 -> 容器 8000）
docker compose up --build -d
```

## HTTP API 路由

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/healthz` | 活性检查、SQLite WAL 模式与当前 `config_hash` |
| `GET` | `/routes` | 已注册接口清单 |
| `POST` | `/api/v1/crab/recall` | 执行 M1→M2/M3→M4→M5→M7 全链路召回与禁售拦截 |
| `POST` | `/api/v1/crab/embargo/update` | 乐观锁更新高温城市/阈值并广播 `config_hash`（冲突返回 409；倒置/重复高温窗整单拒收返回 422，旧版本与订阅方指纹保留） |
| `POST` | `/api/v1/crab/embargo/rollback` | 乐观锁回滚至历史策略版本 |
| `GET` | `/api/v1/crab/ledger/recent` | 查询近期召回台账与禁售拦截单 |
