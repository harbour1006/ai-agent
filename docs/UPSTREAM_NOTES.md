# 上游（中国移动 MoMA）事实记录

> 本文件是上游行为的**唯一事实来源**，放在项目的 `docs/UPSTREAM_NOTES.md`。
> 每条信息带来源标签：
> - **[实测]**：负责人 2026-11-26 用真实 Key 实际调用得到的结果
> - **[文档]**：官方文档的声明，尚未实测验证
> - **[待确认]**：需要询问客户经理或做实验才能确定，**智能体不得自行假设**
>
> 凡是实测或文档的新发现，更新本文件并注明日期。

## 1. 地址与鉴权

- [文档] 按量调用：`https://zhenze-huhehaote.cmecloud.cn/v1/chat/completions`
- [文档] TPM 预留：`https://moma.cmecloud.cn/v1/chat/completions`，需使用控制台里的专属模型 code
- [文档] DeepSeek-V4.1-Flash-1017（企业版）：`https://vip.moma.cmecloud.cn/v1/chat/completions`
- [文档] 官方说明旧地址长期保留但不再更新，新地址为 `zhenze-*.cmecloud.cn` 一类
- [文档] 鉴权：`Authorization: Bearer <API_KEY>`；可选自定义请求头 `enableReasoningContent: 1`（文档称仅部分 distill 模型支持）
- [文档] `model` 必须使用文档中的标准模型名称，非法或自定义名称会失败
- [待确认] 实测 A/B/C 三次调用实际用的地址和请求里的 `model` 名称（响应里的 model 是 `deepseek-v4.1-flash`，若请求名与此不同，说明存在别名映射，需弄清按哪个计费）
- [待确认] 首批上架的 DeepSeek 模型，除 DeepSeek-V4.1-Flash 外，其余模型的限流额度文档未给出

## 2. 流式响应（stream=true）

实测模型 `deepseek-v4.1-flash`，分别在不带和带 `stream_options.include_usage` 的情况下各测一次，行为一致。

- [实测] `Content-Type: text/event-stream;charset=utf-8`，分块传输，`cache-control: no-cache`
- [实测] **每一个数据块都带 `usage`，并且是累计值**：`completion_tokens` 逐块递增，`prompt_tokens` 保持不变
- [实测] 因此：**不能把各块的 usage 相加**，必须以**最后一个数据块**（紧邻 `data: [DONE]` 之前）的 usage 为准
- [实测] 最后一块带 `finish_reason`，其 usage 额外包含 `prompt_tokens_details`（含 `cached_tokens`、`cache_creation_input_tokens`、`cache_read_input_tokens`、`cache_write_tokens` 等，本次测试均为 0）
- [实测] 没有 OpenAI 风格的"末尾单独一块 usage（choices 为空）"；加不加 `stream_options` 没有可见区别
- [实测] 以 `data: [DONE]` 结束
- [实测] 思考内容出现在 `delta.reasoning_content`，即使没有传 `enableReasoningContent` 头；本次测试 50 个 token 全部用于思考，`content` 为空，`finish_reason` 为 `length`
- [实测] `completion_tokens` **包含**思考 token（本次 completion_tokens=50，reasoning_tokens=50）；`max_tokens` 同样限制思考部分
- [实测] 数据块里有上游自带的额外字段：`sla_metrics`、`u_trace_id`、`system_fingerprint`

数据块形态示例（已截断、脱敏）：

```
data: {"choices":[{"delta":{"reasoning_content":"...","role":"assistant"},"index":0}],"created":0,"id":"<id>","model":"deepseek-v4.1-flash","object":"chat.completion.chunk","sla_metrics":{"ts_us":0,"ttft_ms":0},"system_fingerprint":"","u_trace_id":"<trace-id>","usage":{"completion_tokens":6,"completion_tokens_details":{"reasoning_tokens":6},"prompt_tokens":37,"total_tokens":43}}

...最后一块：choices[0] 带 "finish_reason":"length"，usage 里多出 "prompt_tokens_details":{"cached_tokens":0,...}

data: [DONE]
```

## 3. 非流式响应

- [实测] `Content-Type: application/json; charset=utf-8`
- [实测] usage 字段：`prompt_tokens`、`completion_tokens`、`total_tokens`、`completion_tokens_details.reasoning_tokens`、`prompt_tokens_details.cached_tokens`
- [实测] 非流式的 usage 明细字段比流式少（只有 `reasoning_tokens` 与 `cached_tokens`）
- [实测] `message.content` 为空、`message.reasoning_content` 有内容、`finish_reason` 为 `length`

## 4. 响应头与请求 ID

- [实测] `x-modelverse-request-id`、`x-trace-id` 与响应体里的 `u_trace_id` 是**同一个 UUID**
- [实测] `x-request-id` 是另一个值；响应体里的 `id` 又是另一个值
- [实测] 其他上游头：`x-envoy-upstream-service-time`、`req-cost-time`、`req-arrive-time`、`resp-start-time`、`server: nginx` 等
- 约定：网关把 `x-modelverse-request-id` 记为"上游请求 ID"，写入账本
- [待验证] 它是否等于用量明细接口里的 `requestId`（负责人实验 E1）
- 约定：这些上游头**不得**原样返回给客户（见 PRD 第 8 节）

## 5. 错误响应

均为 [文档]，各状态码的真实 body 还需实测补充。

| 状态码 | 场景 | body 格式 |
|---|---|---|
| 400 | 请求参数错误 | `{"state":"Error","errorCode":"BAD_REQUEST","errorMessage":"..."}`（文档示例是"路由配置保存"，参数错误的真实格式待确认） |
| 401 | API Key 为空或非法 | `{"error":{"message":"...","type":"invalid_authentication_error"}}` |
| 403 | 认证失败 / 无权限 / 免费额度已用完 / 未订购模型或资源包 | 同上，message 里可能含**订购地址** |
| 404 | 模型不存在 | `{"error":{"message":"Model Not Found","type":"not_found_error"}}` |
| 405 | 请求方法不允许 | `{"state":"Error","errorCode":"Method Not Allowed",...}` |
| 429 | 请求限流 | Spring 风格：`{"timestamp":...,"status":429,"error":"Too Many Requests","message":"...","path":"..."}` |
| 429 | 配额耗尽（Quota Exceeded） | **格式未给出** |
| 502 / 503 / 504 | 网关错误 / 依赖异常 / 推理超时 | `{"state":"Error","errorCode":"...","errorMessage":"..."}` |

- 结论：上游错误至少有三种 body 格式，网关必须统一转换为 OpenAI 风格后再返回客户。
- [待确认] **余额不足时上游具体返回什么**：可能是 403（"免费额度已用完"或"暂未订购该模型或资源包"类）或 429 Quota Exceeded，文档没有说明。
- [待确认] 是否有账户余额查询接口、低余额提醒。

## 6. 限流与并发

- [文档] 并发：**40 并发**，维度为"用户 ID（主账号、子账号）+ 模型"
- [文档] TPM / RPM（按模型）：
  - GLM-5.3-Flash、GLM-5.3：500 万 TPM，250 RPM
  - DeepSeek-V4.1-Flash、DeepSeek-V4.1-Flash-1017：1000 万 TPM，300 RPM
- [文档] 政企客户可联系客户经理扩容，5 个工作日内完成；扩容后若实际用量没有提升，会被下调
- [待确认] TPM / RPM 的统计维度（文档只在并发项里写了维度）
- [待确认] 同一主账号下的子账号（RAM 用户）是否各自拥有独立限额，以及用于多客户分摊是否被允许
- [待确认] 扩容上限；其他 DeepSeek 模型的限额

## 7. 模型与请求参数

- [文档] DeepSeek-V4.1-Flash：上下文 1M，推荐最大输入 1M，推荐最大回复 384K，不支持联网搜索，地址为呼和浩特资源池
- [文档] DeepSeek-V4-Flash-0731：上下文 1M，推荐最大输入 616K，推荐最大回复 384K
- [文档] deepseek-v3.2：上下文 128K，推荐最大输入 64K，推荐最大回复 64K
- [文档] 旧规格 DeepSeek-V4-Flash 于 9 月 30 日下架，建议改用 V4-Flash-0731 或 V4.1-Flash
- [文档] `max_tokens` 默认 2048（不同模型可能不同）
- [文档] `messages` 规则：只有 `messages[0]` 允许是 `system`；最后一条必须是 `user`
- [待验证] 违反上述规则时上游如何响应（早期示例里 system 排在 user 之后）
- [文档] `enable_search` 联网搜索仅呼和浩特资源池支持；首批不做

## 8. 成本价（上游价格，单位：元 / 百万 tokens）

均为 [文档]。

| 模型 | 输入 | 输出 | 缓存命中 | 夜间输入 | 夜间输出 | 夜间缓存命中 |
|---|---|---|---|---|---|---|
| DeepSeek-V4.1-Flash | 2 | 8 | 0.04 | 1 | 4 | 0.02 |
| DeepSeek-V4-Flash-0731 | 2 | 8 | 0.04 | 1 | 4 | 0.02 |
| DeepSeek-V4.1-Flash-1017（企业版，"闲时"） | 2 | 8 | 0.04 | 1 | 4 | 0.02 |
| DeepSeek-V3 / V3-0324 / V3.1 / V3.2 | 2 | 8 | — | — | — | — |
| DeepSeek-R1 / R1-0528 | 4 | 16 | — | — | — | — |

- 其余蒸馏模型（输入输出同价）：R1-Distill-Llama-8B 0.42；Qwen-14B 0.7；Qwen-32B 1.26；Llama-70B 4.13；V2-Lite-Chat 1.33。
- [待确认] "夜间 / 闲时"的具体时间段。同一份价格表中只有 Hy3 注明"0 到 8 点为夜间"，DeepSeek 的没有写。
- [待验证] 缓存命中的 token 记在哪个字段（`prompt_tokens_details.cached_tokens` 或 `cache_read_input_tokens`），以及 `prompt_tokens` 是否已包含缓存命中的 token（负责人实验 E2）。
- 注：省节点自营模型仅限本省政企账号订购；合作模型（如 qwen、zhipu、kimi 等）有各自价格表，首批不涉及。

## 9. 用量查询接口（OpenAPI）

均为 [文档]，域名 `ecloud.10086.cn`。

**明细**：`POST https://ecloud.10086.cn/api/openapi-maas/model/usages/detail`
- 请求参数：`beginTime`、`endTime`（必填，格式 `yyyy-MM-dd HH:mm:ss`，跨度不超过 14 天，结束时间不含）；可选 `inferenceNames`、`apiKeyNames`、`ramUserNames`、`requestId`（精确匹配）、`invokeType`（2=API 调用）、`statusTypes`、`pageNo`、`pageSize`（1 到 100）
- 返回：`requestId`、`inferenceName`（模型名称）、`apiKeyName`、`startTime`、`totalTokens`、`promptTokens`、`completionTokens`（**不含思考**）、`thinkTokens`、`noThinkTokens`、`implicitlyCacheTokens`、`explicitCacheTokens`、`cacheCreationInputTokens`、`firstTokenCostTime`、`statusCode`、`callResult`
- **不含金额**

**统计**：`POST https://ecloud.10086.cn/api/openapi-maas/model/usages/statistics`
- 按模型聚合，过滤条件与明细类似（无 `requestId`），跨度不超过 14 天
- 返回：总 / 输入 / 输出 / 付费 token、`thinkTokens`、`totalCalls`、`successfulCalls`、`failedCalls`、缓存 token 等

待确认：
- [待确认] 接口鉴权方式（文档提到 OpenAPI SDK 自动签名，推测为 AccessKey 签名，需向客户经理确认并拿到凭据）
- [待确认] 明细数据的保留期限、查询延迟
- [待确认] 账单金额（元）如何获取，这两个接口都不返回金额
- [待验证] 字段口径差异：对话接口的 `completion_tokens` **包含**思考 token，而明细接口的 `completionTokens` **不含**思考、另有 `thinkTokens`。对账时需要映射，并实测验证（负责人实验 E1）

## 10. 余额与付费模式

- 负责人确认：**统一预付费**（我们对上游预付，客户对我们预付）
- [待确认] 上游余额不足时的返回（见第 5 节）
- [待确认] 上游资源包与按量计费同时存在时的扣费顺序

## 11. `/v1/messages`（Anthropic 风格）

- 接口文档**尚未提供**，阶段 6 之前补充
- 已知：工具接入页面给出的地址为 `https://moma.cmecloud.cn/v1/messages`

## 12. 实验状态

| 编号 | 内容 | 执行人 | 状态 |
|---|---|---|---|
| E1 | 用 `x-modelverse-request-id` 在用量明细接口按 requestId 查询，核对 token、模型名、字段口径 | 负责人 | 2026-12-17 已做（形态二），见下方"E1 实测"；形态一的对账 ID 未验证 |
| E2 | 同一长提示连续发两次，观察缓存命中字段，并与明细接口的缓存字段对照 | 负责人 | 2026-12-17 已做，见下方"E2 实测" |
| E3 | 流式中途断开，对比我方收到的最后一块 usage 与明细接口记录的 token | 负责人 | 2026-12-17 已做，见下方"E3 实测"；是否扣费待确认 |
| E4 | messages 顺序规则违反时的上游响应；各类错误的真实 body | 智能体（探测脚本） | 阶段 1 |
| E5 | 余额不足时的真实返回 | 负责人 + 客户经理 | 待定 |

## 附：抓包细节补充（智能体据 out_A / out_B / out_C 整理，2026-11-26）

以下内容逐字节核对原始抓包得出，未改动上面各节。原始抓包在 `docs/captures/`，其响应体同时作为测试夹具保存在 `tests/fixtures/captured/`。

- [实测] **非流式**响应体的 `id` 与 `u_trace_id`、`x-modelverse-request-id` **相同**（out_C：`68c38e8d-…`）；**流式**数据块的 `id` 是另一个值（out_A：`0bc7fa62…`）。第 4 节"响应体里的 `id` 又是另一个值"只对流式成立。
- [实测] 流式**每一块**的 `delta` 都带 `"role":"assistant"`，不只是第一块。
- [实测] 一块通常包含多个 token：out_A 的 `completion_tokens` 依次为 1, 6, 9, 12, 14 … 49, 50（共 19 块）；out_B 共 23 块。
- [实测] 最后一块（带 `finish_reason`）的 `delta` 里仍然有文本，不是空块。
- [实测] SSE 帧格式：`data: <JSON>\n\n`，换行为 LF；只有 `data:` 行，没有 `event:`、`id:` 或注释行。
- [实测] 非流式响应体没有 `sla_metrics`、`system_fingerprint` 字段；早期笔记里的 `prefill_time` 实际并不存在（数值 1811 来自响应头 `x-envoy-upstream-service-time` / `req-cost-time`）。
- [实测] 完整响应头还包括：`Server: nginx`、`strict-transport-security`、`x-cors-version`、`Vary: Accept-Encoding`（仅非流式）、`Connection: keep-alive`、`Transfer-Encoding: chunked`（两种响应都是分块传输）。
- [待确认] 形态一的流式正文是否在 `delta.content`：三次抓包都在思考阶段就达到 `max_tokens`，没有出现 `content`。（2026-11-27 补充：形态二的 out_D 已确认正文在 `delta.content`，见下节对比表。）

## 两种响应形态对比（2026-11-27）

同一地址 `zhenze-huhehaote`、同样请求 `model=deepseek-v4.1-flash`，上游会返回两种不同形态。形态一来自抓包 out_A / out_B / out_C；形态二来自抓包 out_D / out_E 以及 E4 探测里的多数响应。原始抓包见 `docs/captures/`。**网关不得假设只有一种形态。**

| 项目 | 形态一 | 形态二 |
|---|---|---|
| 响应 `model` | `deepseek-v4.1-flash` | `deepseek-v4.1-flash-1017` |
| `x-modelverse-request-id` / `x-trace-id` | 有，两者与 `u_trace_id` 相同 | **无** |
| `x-request-id` | 有，与响应体任何字段都不同 | 有，是**唯一**的请求 ID 头 |
| 响应体 `id` | 流式：32 位十六进制；非流式：等于 `u_trace_id` | `chatcmpl-<uuid>`，流式各块相同 |
| `u_trace_id` | 有 | 无 |
| `Content-Type` | `text/event-stream;charset=utf-8` / `application/json; charset=utf-8` | `text/event-stream` / `application/json`（不带 charset） |
| 流式 usage | **每块都带累计值** | **只在最后一块**，该块 `choices: []` |
| 带 `finish_reason` 的块 | 最后一块，同时带文本和 usage | 倒数第二块（`delta.content` 为空），usage 单独成块 |
| `delta.role` | 每块都有 | 只在第一块 |
| 流式正文 | 抓包中没有出现（都在思考阶段达到上限） | 思考结束后出现在 `delta.content` |
| `sla_metrics`、`system_fingerprint` | 流式有 | 无 |
| `prompt_tokens_details` | 流式最后一块 8 个字段；非流式只有 `cached_tokens` | 只有 `cached_tokens` |
| `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` | out_A/B/C 中没有；E4 中一个形态一响应（system_after_user）有 | 有 |
| `completion_tokens_details` | 流式 7 个字段；非流式只有 `reasoning_tokens` | 只有 `reasoning_tokens` |
| 非流式 `choices[].logprobs` | out_C 中没有；E4 形态一响应有 `null` | `null` |
| 抓包协议 | HTTP/1.1，带 `strict-transport-security` | HTTP/2（经代理），没有 `strict-transport-security` |

网关的处理（见 `docs/DECISIONS.md` D-018 到 D-020）：
- usage 一律取**最后一个带 usage 的块**。这对两种形态都成立，严禁累加。
- 缓存命中：先取 `prompt_cache_hit_tokens`，其次 `prompt_tokens_details.cached_tokens`，都没有记 0。
- 上游请求 ID：先取 `x-modelverse-request-id`，其次 `x-request-id`。另外单独记录原始 `x-request-id` 和响应体 `id`。
- 响应中实际的 `model` 记入日志字段 `upstream_model_reported`。

### 形态分布统计（2026-11-27）

- [实测] 来源：`docs/captures/backend_check_101453.tsv`，同一地址共 46 次请求：
  - 请求 `deepseek-v4.1-flash` 40 次：**35 次（87.5%）**返回 `deepseek-v4.1-flash-1017`（形态二，非流式 26 次、流式 9 次），**5 次（12.5%）**返回原名 `deepseek-v4.1-flash`（形态一，非流式 4 次、流式 1 次）；
  - 显式请求 `deepseek-v4.1-flash-1017` 3 次、大小写不同的 `DeepSeek-V4.1-Flash` 3 次：都被接受，全部返回 `-1017`；
  - 形态一响应都带 `x-modelverse-request-id`，形态二响应都不带。
- [待确认] 两种形态按哪个模型计费、单价是否相同（`-1017` 在第 8 节价格表中是"企业版 / 闲时"）；用量明细接口里的 `inferenceName` 是哪一个（E1）；形态二的 `x-request-id` 能否在明细接口按 `requestId` 查到。


### E1 实测（2026-12-17，非流式，模型 deepseek-v4.1-flash）
- 响应头 x-request-id 等于用量明细的 requestId；本次响应没有 x-modelverse-request-id。
- 明细 inferenceName 为 deepseek-v4.1-flash（响应体 model 带 -1017）。
- promptTokens=1830（含缓存命中 1792），completionTokens=30（含思考），thinkTokens=0。
- [实测] 对话接口的 `prompt_tokens` **包含**缓存命中部分；`completion_tokens` **包含**思考。明细里的 `completionTokens` 与对话接口相同，`thinkTokens` 为 0。（第 9 节"明细 `completionTokens` 不含思考"的文档说法，本次未得到印证：思考数为 0 时无法区分。）
- 待确认：账单实际单价档位。
- [待确认] 形态一（带 `x-modelverse-request-id`）的响应，明细 `requestId` 对应的是 `x-modelverse-request-id` 还是 `x-request-id`。

### E2 实测（2026-12-17，模型 deepseek-v4.1-flash）
- [实测] 同一段长提示（`prompt_tokens` 共 1830）连续发两次：第 1 次缓存命中 0，第 2 次命中 1792。
- [实测] 结合 E1：`prompt_tokens` 已包含命中部分，未命中部分 = `prompt_tokens` − 命中数。
- [待确认] 缓存的隔离维度（按上游账号、按 Key 还是全局）。确认前按"所有客户可能共享缓存"对待：一个客户的请求可能命中另一个客户写入的缓存。


### E3 实测（2026-12-17，流式，模型 deepseek-v4.1-flash，收到 40 块后主动断开）
- 请求带 include_usage，断开前的数据块没有 usage。
- 用量明细有记录（requestId b2d95302-9d3c-969c-8662-ac88ceade707），statusCode 200，各项 token 为 0。
- 待确认：延迟后复查、账单是否扣费。


<!-- probe:E4 start -->
## E4 探测结果（脚本生成，勿手改）

### E4a messages 顺序违规

> [实测] 2026-11-27 01:55 UTC，模型 deepseek-v4.1-flash，由 `scripts/probe_upstream.py` 生成；body 已脱敏、截断。

#### valid_baseline：对照组：system 在首位、user 结尾（合法）

- [实测] HTTP 状态码：`200`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`unparsed`

```
{"id":"chatcmpl-770c611d-35b1-4b68-b315-f7254c7049f8","choices":[{"index":0,"message":{"role":"assistant","reasoning_content":"We","content":""},"finish_reason":"length","logprobs":null}],"created":1795744543,"model":"deepseek-v4.1-flash-1017","object":"chat.completion","usage":{"prompt_tokens":37,"completion_tokens":1,"total_tokens":38,"prompt_tokens_details":{"cached_tokens":0},"completion_tokens_details":{"reasoning_tokens":1},"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":37}}
```

#### system_after_user：system 位于 user 之后、user 结尾

- [实测] HTTP 状态码：`200`
- [实测] Content-Type：`application/json; charset=utf-8`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-modelverse-request-id, x-request-id, x-trace-id`
- [推断] 网关解析的错误格式：`unparsed`

```
{"choices":[{"finish_reason":"length","index":0,"message":{"content":"","reasoning_content":"We","role":"assistant"},"logprobs":null}],"created":1795744544,"id":"9452000f4a4c9650cc2175f322ea4dcd","model":"deepseek-v4.1-flash","object":"chat.completion","system_fingerprint":"","u_trace_id":"ee0a78db-3119-4469-b03e-af0774ed0068","usage":{"completion_tokens":1,"completion_tokens_details":{"accepted_prediction_tokens":0,"audio_tokens":0,"image_tokens":0,"reasoning_tokens":1,"rejected_prediction_tokens":0,"text_tokens":0,"video_tokens":0},"prompt_tokens":43,"prompt_tokens_details":{"audio_tokens":0,"cache_creation_input_tokens":0,"cache_read_input_tokens":0,"cache_write_tokens":0,"cached_tokens":0,"image_tokens":0,"text_tokens":0,"video_tokens":0},"total_tokens":44,"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":43}}
```

#### system_last：system 位于末尾

- [实测] HTTP 状态码：`200`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`unparsed`

```
{"id":"chatcmpl-9d5ffca6-1238-409e-ab0d-8dd7f6039a99","choices":[{"index":0,"message":{"role":"assistant","reasoning_content":"We","content":""},"finish_reason":"length","logprobs":null}],"created":1795744544,"model":"deepseek-v4.1-flash-1017","object":"chat.completion","usage":{"prompt_tokens":38,"completion_tokens":1,"total_tokens":39,"prompt_tokens_details":{"cached_tokens":0},"completion_tokens_details":{"reasoning_tokens":1},"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":38}}
```

#### assistant_last：assistant 结尾

- [实测] HTTP 状态码：`200`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`unparsed`

```
{"id":"chatcmpl-5909063c-2963-473a-8e20-92462f3deb7f","choices":[{"index":0,"message":{"content":"(","role":"assistant"},"finish_reason":"length","logprobs":null}],"created":1795744545,"model":"deepseek-v4.1-flash-1017","object":"chat.completion","usage":{"prompt_tokens":37,"completion_tokens":1,"total_tokens":38,"prompt_tokens_details":{"cached_tokens":0},"completion_tokens_details":{"reasoning_tokens":0},"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":37}}
```

#### two_systems_first：开头连续两条 system

- [实测] HTTP 状态码：`200`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`unparsed`

```
{"id":"chatcmpl-6390bb0c-b30d-4ab3-a48b-20deb8d74e08","choices":[{"index":0,"message":{"role":"assistant","reasoning_content":"We","content":""},"finish_reason":"length","logprobs":null}],"created":1795744545,"model":"deepseek-v4.1-flash-1017","object":"chat.completion","usage":{"prompt_tokens":41,"completion_tokens":1,"total_tokens":42,"prompt_tokens_details":{"cached_tokens":0},"completion_tokens_details":{"reasoning_tokens":1},"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":41}}
```

### E4b 各类错误的真实 body

> [实测] 2026-11-27 01:55 UTC，模型 deepseek-v4.1-flash，由 `scripts/probe_upstream.py` 生成；body 已脱敏、截断。

#### wrong_key：错误的 API Key

- [实测] HTTP 状态码：`401`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-api-key, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`openai`
- [推断] 网关对外状态码：`503`，日志标记：`upstream_account_issue`

```
{"error":{"code":"401","message":"token expired or incorrect"}}
```

#### missing_key：不带 Authorization 头

- [实测] HTTP 状态码：`401`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`openai`
- [推断] 网关对外状态码：`503`，日志标记：`upstream_account_issue`

```
{"error":{"code":"1001","message":"Authentication parameter not received in Header, unable to authenticate"}}
```

#### unknown_model：不存在的模型

- [实测] HTTP 状态码：`400`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`openai`
- [推断] 网关对外状态码：`400`，日志标记：`None`

```
{"error":{"code":"model_not_found","message":"The requested model is not available on this endpoint.","param":"model","type":"invalid_request_error"}}
```

#### negative_max_tokens：max_tokens 为 -1

- [实测] HTTP 状态码：`400`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`openai`
- [推断] 网关对外状态码：`400`，日志标记：`None`

```
{"error":{"message":"Invalid max_tokens value, the valid range of max_tokens is [1, 393216] (request_id: 96c36d0a-599b-9357-bb52-aa2c4f661025)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
```

#### empty_messages：messages 为空数组

- [实测] HTTP 状态码：`400`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`unparsed`
- [推断] 网关对外状态码：`400`，日志标记：`None`

```
{"message":"Validation: The 'messages' field cannot be empty. At least one message is required.","type":"Bad Request","code":400}
```

#### malformed_json：请求体不是合法 JSON

- [实测] HTTP 状态码：`400`
- [实测] Content-Type：`application/json`
- [实测] 响应头（仅名称）：`content-type, req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time, x-request-id`
- [推断] 网关解析的错误格式：`openai`
- [推断] 网关对外状态码：`400`，日志标记：`None`

```
{"error":{"code":"invalid_request_body","message":"request body must be a JSON object","param":null,"type":"invalid_request_error"}}
```

#### wrong_method：GET 请求

- [实测] HTTP 状态码：`404`
- [实测] Content-Type：`None`
- [实测] 响应头（仅名称）：`req-arrive-time, req-cost-time, resp-start-time, server, x-cors-version, x-envoy-upstream-service-time`
- [推断] 网关解析的错误格式：`unparsed`
- [推断] 网关对外状态码：`404`，日志标记：`None`

```

```
<!-- probe:E4 end -->
