# 阶段 1：最小代理

> 开始前先读 `PRD.md`、`AGENTS.md` 和 `docs/UPSTREAM_NOTES.md`。本阶段只做下列范围，范围之外的功能不要做。

## 目标

做一个单上游、OpenAI 兼容的透传代理：官方 OpenAI SDK 只需修改 `base_url` 和 `api_key`，就能通过本网关调用 MoMA 上的 DeepSeek 模型，流式与非流式均正常；上游的内部信息不外泄；错误统一为 OpenAI 风格。同时用探测脚本补充尚未验证的上游行为。

## 范围

做：
- `POST /v1/chat/completions` 透传，支持 `stream: true/false`
- `GET /healthz`
- 临时单一网关 Key 鉴权（仅供开发，阶段 2 会被虚拟 Key 取代）
- 上游地址配置（按模型到地址的映射，首批只配 DeepSeek 一组）
- 响应头处理、错误统一转换
- 结构化请求日志，含 usage 抽取（仅观测，不入账）
- 贴合真实形态的假上游与测试
- 探测脚本（部分未验证的上游行为）

不做：
- 数据库、虚拟 Key、计费、扣费、充值
- 并发闸门（阶段 2）
- 多上游、重试、故障转移
- `/v1/messages`（接口文档尚未提供）
- 任何管理接口或页面

> **阶段 1 的服务不得公网部署**。临时静态 Key 只用于本地或内网开发。

## 行为要求

1. **透传**：请求体原样转发，不改写 `messages`、`model` 等字段。转发时用上游 Key 替换客户端的 `Authorization`，不得把客户端 Key 转给上游。白名单透传请求头 `enableReasoningContent`。
2. **非流式**：成功时状态码和 body 原样返回。
3. **流式**：以 `text/event-stream` 逐块转发，不缓冲整个流；保留 `data: [DONE]`；设置 `Cache-Control: no-cache` 与 `X-Accel-Buffering: no`。每块的 JSON（含累计 usage、`reasoning_content`、`sla_metrics` 等）一律原样转发。
4. **响应头**：只回传必要头（如 `Content-Type`、`Cache-Control`），**不回传**上游内部头（`x-modelverse-request-id`、`x-trace-id`、`x-request-id`、`x-envoy-*`、`req-*`、`resp-*`、`server` 等）。网关为每个请求生成自己的 ID，通过 `x-request-id` 返回给客户。
5. **错误统一转换**（对外一律 OpenAI 风格 `{"error":{"message","type","code"}}`，消息用我们自己的措辞）：

   | 上游返回 | 对外 | 日志 |
   |---|---|---|
   | 400 / 404 / 405 | 原状态码 | INFO，记录上游 body（脱敏后） |
   | 400 且 `code` 为 `model_not_found`（我方模型配置问题） | **503** | **ERROR 并标记 `upstream_config_error`**（告警） |
   | 401 | **503** | **ERROR 并标记 `upstream_account_issue`**，不得返回上游任何文字 |
   | 403（消息含"免费额度已用完"或"暂未订购"，关键词可配置） | **503** | **ERROR 并标记 `upstream_quota_exhausted`** |
   | 403（其他） | **503** | **ERROR 并标记 `upstream_account_issue`** |
   | 429（限流） | 429，`type: rate_limit_error` | WARN |
   | 429（配额耗尽，用可配置的匹配规则识别） | **503** | ERROR，标记 `upstream_quota_exhausted` |
   | 502 / 503 / 504 | 原状态码 | WARN |
   | 连接失败 / 超时 | 502 / 504 | WARN |

   - 上游错误体有四种格式（见 `UPSTREAM_NOTES` 第 5 节与 E4 实测：`{"error":{...}}`、`state/errorCode/errorMessage`、Spring 429、顶层 `{"message","type","code":<数字>}`），解析逻辑要全部支持，并且**解析失败时有兜底**。
   - 401 / 403 对外统一 503，不暴露具体原因；所有对外错误消息都去除形如 `(request_id: …)` 的片段。
   - 流式已经开始输出后上游才出错：无法再改状态码，结束该流并记录日志。
   - "配额耗尽"的真实格式未知，匹配规则放进配置，默认只匹配文档里出现过的关键词。
6. **超时**（初始值，写入配置，可调）：连接 5 秒；非流式总超时 300 秒；流式不设总超时，但相邻两块数据之间空闲超过 60 秒视为超时。
7. **客户端断开**：必须关闭上游连接（取消上游请求），并在日志中记录 `client_disconnected` 以及断开时已见到的最后一块 usage。
8. **日志字段**：`request_id`（网关生成）、`upstream_request_id`（取响应头 `x-modelverse-request-id`，其次 `x-request-id`；都没有记 null）、`upstream_header_request_id`（原始 `x-request-id`）、`upstream_body_id`（响应体 `id`）、`requested_model`、`upstream_model`（实际发给上游的模型名）、`upstream_model_reported`（响应里的 `model`）、`response_model`、`stream`、`status`、`upstream_status`、`latency_ms`、`ttfb_ms`、`finish_reason`、`usage`（输入 / 输出 / 思考 / 缓存命中 / 总计）、`error`（如有）。禁止记录 Key、提示词与输出内容。
9. **usage 抽取**：
   - 非流式：取响应 JSON 的 `usage`。
   - 流式：持续记录**最近一个含 usage 的块**（累计值），流结束时作为最终 usage。**严禁累加。**
   - 解析失败不得影响转发，只记一条告警日志。

## 任务拆分

**T1.1 项目脚手架**
- 按 `AGENTS.md` 创建目录与 uv 项目，配置 ruff 与 pytest。
- 用 pydantic-settings 读取环境变量：`UPSTREAM_API_KEY`、`GATEWAY_API_KEY`、超时参数、模型到上游地址的映射（首批 `deepseek-v4.1-flash` 对应 `https://zhenze-huhehaote.cmecloud.cn/v1/chat/completions`，**以 `UPSTREAM_NOTES` 为准**）、配额耗尽匹配规则。
- 提供 `.env.example`（只含 `<API_KEY>` 占位）和 `.gitignore`（忽略 `.env`）。
- 把 `docs/UPSTREAM_NOTES.md` 放入仓库。

**T1.2 假上游服务与夹具（`tests/fake_upstream`、`tests/fixtures`）**
必须严格贴合 `UPSTREAM_NOTES`：
- 非流式：带 `usage`（含 `reasoning_tokens`、`cached_tokens`）、`reasoning_content`。
- 流式：**每块带累计 usage**，最后一块带 `finish_reason` 与 `prompt_tokens_details`，以 `data: [DONE]` 结束；响应头含 `x-modelverse-request-id`、`x-trace-id` 等上游头。
- 错误：三种 body 格式（OpenAI 风格、`state/errorCode/errorMessage`、Spring 风格 429）各至少一例；403 的 message 里要带"订购地址"字样用来验证不泄露。
- 其他场景：响应延迟、流中途断开、检测上游连接是否被客户端取消。

**T1.3 代理核心**
- 用 httpx.AsyncClient 与 FastAPI StreamingResponse 实现透传，遵守行为要求 1、2、3、4、6、7。

**T1.4 临时鉴权与错误转换**
- 校验 `Authorization: Bearer <GATEWAY_API_KEY>`，失败返回 401（OpenAI 风格）。
- 实现行为要求 5。

**T1.5 日志与 usage 抽取**
- 实现行为要求 8 与 9。必须有测试证明：流式累计 usage 取的是最后一块，而不是累加结果。

**T1.6 探测脚本（需人工执行，部分实验由负责人手动完成，见下）**
编写 `scripts/probe_upstream.py`，用环境变量里的真实 Key 向上游发起少量低成本请求，把脱敏后的结果写入 `docs/UPSTREAM_NOTES.md`（实测部分）：
- **E4a**：`messages` 把 `system` 放在 `user` 之后、`assistant` 结尾等违规组合，记录上游的状态码与 body。
- **E4b**：各类错误的真实 body：错误 Key、不存在的模型、非法参数（如 `max_tokens` 为负数）、空 messages。
- 脚本不得打印或保存 Key；结果里凡是推断而非实测的内容要明确标注。

**T1.7 测试与收尾**
- 覆盖全部行为要求，并补充 README 的运行说明。

## 负责人需要手动完成的实验（不是智能体的任务）

完成后把结果写入 `docs/UPSTREAM_NOTES.md` 第 12 节，并更新第 4、8、9 节对应条目：
- **E1**：用 `x-modelverse-request-id` 在用量明细接口按 `requestId` 查询，核对 token 数、`inferenceName`（计费用的是哪个模型名）、字段口径（对话接口的 `completion_tokens` 与明细接口的 `completionTokens` + `thinkTokens` 的关系）。
- **E2**：同一段较长提示连续发两次，观察缓存命中出现在哪个字段，并与明细接口的缓存字段对照。
- **E3**：发起一次较长的流式请求，中途断开，对比我方收到的最后一块 usage 与明细接口记录的 token。

## 验收标准

- [ ] 使用官方 OpenAI Python SDK，仅改 `base_url` 与 `api_key`，非流式和流式调用均成功（假上游自动化验证；真实上游人工验证一次）。
- [ ] 流式输出的每个数据块与上游逐条一致，`[DONE]` 保留，首字节没有被缓冲。
- [ ] 日志中流式最终 usage 等于最后一块的累计值（有测试证明没有累加）。
- [ ] 响应头中没有任何上游内部头，且带有网关自己的 `x-request-id`。
- [ ] 三种上游错误格式都被转换成 OpenAI 风格；上游 401 / 403 对外为 503；响应与日志里不出现上游订购地址等上游文字（日志除外：仅脱敏后记录于专用字段）。
- [ ] 客户端中途断开后，假上游检测到连接被取消，日志有 `client_disconnected`。
- [ ] 响应和日志中不出现任何 Key、提示词或输出内容。
- [ ] 探测脚本已实现，且对 E4 的结果已写入 `docs/UPSTREAM_NOTES.md`（区分实测与推断）。
- [ ] `uv run pytest` 与 `uv run ruff check .` 全部通过。

## 完成后汇报

请列出：已完成的任务、未完成或被阻塞的事项、探测发现的与 PRD 假设不一致之处、建议在阶段 2 前需要负责人做出的决策。
