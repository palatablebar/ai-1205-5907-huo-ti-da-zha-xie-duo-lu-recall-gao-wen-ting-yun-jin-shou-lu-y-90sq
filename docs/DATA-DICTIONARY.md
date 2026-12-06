# 数据字典：`crab_cold_recall`

## 1. 蟹塘库存对象 (`CrabPondProfile`)

| 字段名 | 类型 | 说明 | 示例 |
| --- | --- | --- | --- |
| `pond_id` | `string` | 蟹塘唯一编号 | `"YCH-EAST-01"` |
| `title` | `string` | 商品与塘口展示标题 | `"阳澄湖东湖核心围网 公4.0两母3.0两 8只中秋礼盒"` |
| `lake_origin` | `string` | 产区湖区名称 | `"阳澄湖"` |
| `sub_area` | `string` | 细分养殖圩区 | `"东湖巴城"` |
| `male_liang` | `float` | 公蟹单只规格（两） | `4.0` |
| `female_liang` | `float` | 母蟹单只规格（两） | `3.0` |
| `box_count` | `int` | 单盒装蟹只数 | `8` |
| `gift_tier` | `string` | 礼盒档位 | `"尊享礼盒"` / `"商务礼盒"` / `"家常尝鲜"` |
| `cold_chain_grade` | `float` | 冷链履约等级 `[0, 1]` | `1.0` |
| `dissolved_oxygen_mg_l` | `float` | 塘口溶氧浓度 (mg/L) | `7.4` |
| `water_temp_c` | `float` | 塘口表层水温 (°C) | `24.2` |
| `daily_quota_boxes` | `int` | 当日剩余可发盒数配额 | `260` |
| `transit_hours_by_city` | `map<string, float>` | 至各目的城市直达预计耗时（小时） | `{"上海": 6.0}` |
| `hist_clicks` | `int` | 历史曝光点击次数 | `420` |
| `hist_impressions` | `int` | 历史曝光次数 | `1500` |
| `hist_pos` | `int` | 历史平均展示位次（>=1） | `1` |

## 2. 检索意图对象 (`CrabQueryIntent`)

| 字段名 | 类型 | 说明 |
| --- | --- | --- |
| `trace_id` | `string` | 单次检索追踪号 |
| `raw_query` | `string` | 经 NFKC 规范化后的原始检索文本 |
| `normalized_tokens` | `list<string>` | 产区词、领域词与汉字二元组切分结果 |
| `lake_preference` | `string \| null` | 解析出的偏好湖区 |
| `male_liang` / `female_liang` | `float \| null` | 校验通过的公/母蟹两重，超界 `[1.5, 7.0]` 置空并记异常 |
| `box_count` | `int \| null` | 校验通过的单盒只数，超界 `[2, 24]` 置空并记异常 |
| `eval_time_utc` | `string` | 统一转换后的 ISO-8601 UTC 评估时间 |
| `domain_signal_strength` | `float` | 生鲜蟹类领域信号强度 `[0.0, 1.0]` |
| `degraded` | `bool` | 是否存在退化异常标记 |
| `anomalies` | `list<IntentAnomaly>` | 异常编码、字段名、原值与说明 |

## 3. 禁售拦截单 (`BlockOrder`)

| 字段名 | 类型 | 说明 |
| --- | --- | --- |
| `block_order_id` | `string` | 拦截单编号 (`blk-...`) |
| `trace_id` | `string` | 关联查询追踪号 |
| `pond_id` | `string` | 被拦截蟹塘编号 |
| `dest_city` | `string` | 履约目的城市 |
| `winning_rule_id` | `string` | 优先级仲裁胜出的禁售规则 ID |
| `winning_priority` | `int` | 胜出规则数值优先级 |
| `block_reason` | `string` | 拦截原因编码（如 `OVERHEAT_EMBARGO`、`OXYGEN_STARVATION_BLOCK`、`NEW_CITY_DATA_GAP_BLOCK`） |
| `matched_rule_ids` | `list<string>` | 全部命中的规则列表（按优先级降序） |
| `risk_flags` | `list<string>` | 风险标记（门控/融合/台账同口径）：`NEW_CITY_DEFAULT_PROFILE`（新城 28℃/30h 默认裁决）、`HEATWAVE_WINDOW_HIT`（命中高温停运窗）、`HEAT_ADVISORY_ICE_PACK_RISK`（有预报且运时已配未超限，带冰放行）、`TRANSIT_DEFAULT_USED`（运时回退 30h 默认值） |
| `config_hash` | `string` | 裁决时绑定的禁售策略哈希 |

## 4. 策略版本与台账表 (SQLite WAL)

| 表名 | 主键 | 核心列 |
| --- | --- | --- |
| `crab_policy_revisions` | `revision` | `config_hash`, `payload_json`, `status`, `created_at_utc`, `note` |
| `crab_policy_active_head` | `singleton_id` | `active_revision`, `config_hash`, `updated_at_utc` |
| `crab_recall_ledger_entries` | `trace_id` | `query_text`, `dest_city`, `config_hash`, `policy_revision`, `fusion_status`, `free_energy` |
| `crab_block_orders` | `block_order_id` | `trace_id`, `pond_id`, `winning_rule_id`, `block_reason`, `config_hash`, `risk_flags_json` |
| `crab_policy_sync_events` | `event_id` | `subscriber_name`, `revision`, `config_hash`, `synced_at_utc` |

## 5. 策略载荷新增字段 (`crab_embargo_policies.json`)

| 字段名 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `new_city_default_temp_c` | `float` | `28.0` | 新城（无气温预报且无运时配置）召回裁决默认气温（℃） |
| `new_city_default_transit_hours` | `float` | `30.0` | 新城/缺运时回退使用的默认活发运时（小时） |
| `embargo_cities[].(city,window_start_utc,window_end_utc)` | 复合键 | — | 同城多窗以 `(city, start, end)` 唯一标识并存，全部窗口纳入 `config_hash` 指纹 |
| 规则 `P8_NEW_CITY_DATA_GAP` | `rule` | priority=70 | 新城缺依据保守拦截，`block_reason=NEW_CITY_DATA_GAP_BLOCK` |
