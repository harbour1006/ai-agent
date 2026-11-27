# 决策与假设记录

> 每条记录：编号、日期、内容、理由、状态。状态说明："已定" 表示按阶段文档或 PRD 默认处理；"待确认" 表示需要负责人决定，在此之前按记录的方式实现。

## 阶段 1（2026-11-26）

### D-001 UPSTREAM_NOTES 文件整理 — 已定
- 第一版放在 `doc/UPSTREAM_NOTES.md`，含 63 处 U+2011（不间断连字符）。当时已移到 `docs/`，并把这些字符换成 ASCII `-`。
- 2026-11-26 负责人提供了重写后的版本（放在仓库根目录，无 U+2011），已移到 `docs/UPSTREAM_NOTES.md`，**整体替换**旧版。正文未改动，只在末尾追加了"附：抓包细节补充"一节（标明由智能体整理）。

### D-002 模型路由 — 待确认
- （2026-11-27 起改由 `config/models.yaml` 配置，见 D-020；原 `MODEL_ROUTES` 环境变量已移除。）对外模型 id **不区分大小写**匹配（`DeepSeek-V4.1-Flash` 与 `deepseek-v4.1-flash` 是同一个 id）。只要对外 id 与 `upstream_model` 相同（忽略大小写），请求体中的 `model` 就原样转发，不改写。
- 未配置的模型由网关直接返回 404 `model_not_found`，不转发上游。
- 请求体不是 JSON 返回 400 `invalid_json`；缺少 `model` 返回 400 `missing_model`。这两种情况网关无法路由，因此不转发。

### D-003 响应头用白名单 — 已定
不维护"上游内部头"黑名单，只输出我方的头：`Content-Type`、`Content-Length`（非流式）、`Cache-Control`、`X-Accel-Buffering`（流式）和 `x-request-id`。上游的 `x-request-id` 同样被丢弃，由网关自己的 ID 取代。网关 ID 格式为 `req_<32 位十六进制>`。
生产运行建议加 `--no-server-header`，避免暴露 uvicorn 的 `server` 头。

### D-004 阶段文档未列出的上游状态码 — 待确认
- 其他 4xx（如 413、422）：保留原状态码，使用通用文案，日志 WARN。
- 500 及其他非预期状态（含 1xx / 3xx）：对外 502，日志 WARN。
- 连接超时（`ConnectTimeout`）归为"超时"，返回 504；连接被拒等连接失败返回 502。

### D-005 流式输出开始后上游出错 — 待确认
当前做法：干净地结束对客户端的流，不补发 `data: [DONE]`，也不插入错误事件。日志 `outcome` 记为 `upstream_stream_error`、`upstream_idle_timeout` 或 `upstream_stream_incomplete`（上游正常关闭但没有 `[DONE]`），并附上最后一块 usage。
客户端可以通过"缺少 `[DONE]` / `finish_reason`"判断流被截断。备选方案有两种：中断连接，让 SDK 抛出异常；或发送一条 OpenAI 风格的错误事件。请负责人决定。

### D-006 流式请求在输出前出错 — 已定
上游对流式请求返回非 2xx 时，尚未向客户端输出任何内容。网关读取错误体后，按非流式同样的规则转换，状态码可以正常修改。

### D-007 客户端断开 — 已定
- 流式和非流式都监听客户端断开；断开时取消上游请求（关闭上游连接）。
- 日志 `outcome=client_disconnected`。若尚未回复，`status` 记为 499（nginx 惯例，仅用于日志）；若已开始流式输出，`status` 为 200。
- 断开检测由网关自己实现（`app/core/proxy.py`），不依赖 Starlette 中随 ASGI spec 版本变化的行为。当前 Starlette 1.10 在 spec ≥ 2.4 时不会主动检测断开。

### D-008 转发给上游的请求头 — 已定
只发送 `Authorization: Bearer <上游 Key>`、`Content-Type: application/json`、`Accept-Encoding: identity`（UPSTREAM_NOTES 第 2 节建议，保证转发字节与上游一致），以及白名单中的 `enableReasoningContent`。其他客户端头一律丢弃，包括 Cookie、`X-Forwarded-For`、`OpenAI-Organization` 等。

### D-009 日志 — 已定
- 每个请求一行 JSON，写到 stderr。
- 上游错误体先做脱敏（`Bearer xxx`、`sk-xxx`、URL 替换为 `<URL>`），再截断到 `LOG_UPSTREAM_ERROR_BODY_MAX_CHARS`。脱敏后的内容只写入 `upstream_error_body` 字段。这是上游文字唯一会出现的位置，订购地址等 URL 不会进入日志。
- 400 / 404 / 405 用 INFO，并记录上游 body；429、5xx、连接失败用 WARN；401 / 403 / 配额耗尽用 ERROR 并打 `tag`。
- 网关内部异常只记录异常类型，不记录 message 和堆栈，因为它们可能夹带请求内容。
- `httpx` 的日志级别调到 WARNING。httpcore 的 DEBUG 日志会包含上游响应头（不含 Key），生产环境不要开启 DEBUG。

### D-010 usage 观测口径 — 已定（仅观测，不入账）
- 日志中的 `usage` 是规范化后的字段：`prompt_tokens`、`completion_tokens`、`reasoning_tokens`（取自 `completion_tokens_details`）、`cached_tokens`（取自 `prompt_tokens_details`）、`total_tokens`。字段缺失或类型不对时记为 `null`。
- 流式：每次遇到带 usage（必须是对象）的块，就**替换**当前值，绝不累加；不带 usage 或 usage 为 null 的块保留前值。
- `cached_tokens` 只做记录。在实验 E2 得出结论前，不用于任何计价。

### D-011 假上游中的推断形态 — 部分已由抓包确认
2026-11-26 拿到 out_A / out_B / out_C 原始抓包后：
- **已确认，夹具已按实测修正**：SSE 帧格式（`data: ...\n\n`，LF）；`Content-Type` 精确值（`text/event-stream;charset=utf-8`、`application/json; charset=utf-8`）；最后一块的形态（带 `finish_reason`、`delta` 里有文本、`prompt_tokens_details` 含 8 个字段）；每块 `delta` 都带 `role`；每块包含多个 token；完整的上游响应头名称；非流式响应体字段（没有 `prefill_time`）。
- **仍是推断**，在 `tests/fixtures/upstream.py` 中标注 `[inferred]`：
  1. 流式正文出现在 `delta.content`，正常结束时 `finish_reason` 为 `stop`。抓包都在思考阶段达到 `max_tokens`，没有出现正文。
  2. 各错误示例的具体文案和 Content-Type。格式已按新版笔记第 5 节对齐：400 / 405 / 5xx 为 BaseResult 格式；401 / 403 / 404 为 `{"error":{"message","type"}}`，**没有 `code` 字段**，网关解析时以 `type` 代替；429 为 Spring 格式。
  3. 配额耗尽 429 的 body：笔记明确"格式未给出"，夹具假定为 Spring 格式加 `Quota Exceeded`。
  4. 非 JSON 错误体（如 nginx 错误页），仅用于验证解析兜底。

### D-012 响应体透传 — 已定（阶段 1），需在对外上线前决定
按 PRD 第 13 节默认处理，响应体原样透传，包括 `sla_metrics`、`u_trace_id`、`prefill_time`、`system_fingerprint`。
**注意：** `u_trace_id` 与 `x-modelverse-request-id` 的值相同；抓包 out_C 进一步表明，**非流式响应体的 `id` 也等于上游请求 ID**。透传响应体等于把上游请求 ID 返回给了客户，与 AGENTS.md "上游请求 ID 只写账本和日志"相冲突。（2026-11-27：形态二的响应体 `id` 为 `chatcmpl-…`，与 `x-request-id` 不同，也没有 `u_trace_id`；但形态一仍会出现（实测 40 次中 5 次，12.5%），问题依旧存在。）阶段 1 按 PRD 执行；对外上线前需要决定是否剔除这些字段。

### D-013 阶段 1 未做的限制 — 已定
不重试、不做并发闸门（阶段 2）。httpx 连接池默认上限 100 个连接，大于上游 40 并发，阶段 1 不能依赖它限流。

### D-014 测试运行方式 — 已定
假上游和网关都在测试进程内以真实 uvicorn 监听本地随机端口，以便真实检验流式不缓冲、客户端断开和上游取消。测试用的 Key 每次运行随机生成，测试会断言它们不出现在响应和日志中。

### D-015 工具链 — 已定
- 用 uv 官方安装脚本将 uv 安装到 `~/.local/bin`（已获负责人同意）。
- 主要依赖版本以 `uv.lock` 为准，目前为 FastAPI 0.165、Starlette 1.10、httpx 0.28、uvicorn 0.54、pydantic-settings 2.16。

### D-016 真实抓包作为测试夹具 — 已定
- 原始抓包 out_A 到 out_E 移到 `docs/captures/`，纳入 git（负责人 2026-11-27 指示）。其中没有 Key，只有响应头、上游请求 ID 和模型输出。
- 响应体按原字节另存到 `tests/fixtures/captured/`：`stream_a.sse`、`stream_b_include_usage.sse`、`nonstream_c.json`、`stream_d.sse`、`nonstream_e.json`。out_D / out_E 经代理抓取，开头多一段 `HTTP/1.1 200 Connection established`，已去掉。
- 每份抓包的响应头和期望结果（usage、各类 ID、模型名、`finish_reason`）写在 `tests/fixtures/upstream.py` 的 `CAPTURES` 中。假上游原样回放，测试（`tests/test_captured.py`）验证四点：
  - 网关逐字节转发，`Content-Type` 与上游完全一致；
  - 日志 usage 等于最后一个带 usage 的块：A/B/C 为 37/50/87，D 为 37/51/88，E 为 37/56/93；
  - 各项 ID 字段正确；
  - OpenAI SDK 能正常解析。

### D-017 探测脚本写入 UPSTREAM_NOTES 的方式 — 已定
新版笔记不再有 "E4a / E4b" 占位小节，原来按标题替换的写法会失效。现改为写入脚本专用区块：用 `<!-- probe:E4 start -->` 和 `<!-- probe:E4 end -->` 包住，第一次运行追加到文末，以后运行原位替换。负责人维护的各节不会被改动。确认后的结论需要手工搬到第 5、7、12 节。

## 阶段 1 收尾 T1.8（2026-11-27）

### D-018 messages 顺序限制实测不生效，网关不校验、不改写 — 已定
E4a 实测（UPSTREAM_NOTES 的 E4 区块）：system 在 user 之后、system 在末尾、assistant 结尾、开头连续两条 system，上游**全部返回 200**。文档里"只有 `messages[0]` 允许是 system、最后一条必须是 user"的规则，实际并不强制执行。
网关对 `messages` 不做任何校验或改写，原样透传；如果上游哪天开始拒绝，返回的 400 由错误转换处理。

### D-019 上游存在两种响应形态，网关不得假设单一形态 — 已定
2026-11-27 负责人对同一地址（`zhenze-huhehaote`）做了 46 次请求，记录在 `docs/captures/backend_check_101453.tsv`，以该文件为准：
- 请求 `model=deepseek-v4.1-flash` 共 40 次：35 次（87.5%）响应的 `model` 为 `deepseek-v4.1-flash-1017`（没有 `x-modelverse-request-id`，`id` 为 `chatcmpl-…`），5 次（12.5%）为原名 `deepseek-v4.1-flash`；
- 显式请求 `deepseek-v4.1-flash-1017` 3 次、大小写不同的 `DeepSeek-V4.1-Flash` 3 次，都被接受，并且全部返回 `-1017`。

详见 UPSTREAM_NOTES 的"两种响应形态对比"。
网关的对应处理：
- **usage**：流式持续记录最近一个带 usage 的块（形态二只有最后那个 `choices: []` 的块带 usage），绝不累加。
- **缓存命中**：先取 `prompt_cache_hit_tokens`，其次 `prompt_tokens_details.cached_tokens`，都没有记 0（此前缺失时记 null）。
- **上游请求 ID**：`upstream_request_id` 先取 `x-modelverse-request-id`，其次 `x-request-id`，都没有记 null，不报错。另外单独记录 `upstream_header_request_id`（原始 `x-request-id`）和 `upstream_body_id`（响应体或数据块的 `id`）。
- **模型名**：`upstream_model_reported` 记录响应里实际的 `model`。`response_model` 为阶段文档行为 8 要求的字段，值与它相同，保留。
- **Content-Type**：形态二不带 charset。网关改为以响应头方式原样回传，不再经 Starlette 的 `media_type` 处理，否则会被自动补上 `; charset=utf-8`。
- **待确认**：计费按哪个模型名、单价是否相同（`-1017` 在价格表中是"企业版 / 闲时"）；形态二的 `x-request-id` 能否用于用量明细对账（E1）。

### D-020 对外模型 id 与上游模型名拆分（`config/models.yaml`）— 已定
- 每个模型配置 `id`（客户在 `model` 中传的值，不区分大小写）、`upstream_model`（发给上游的名字，省略时与 `id` 相同）和 `upstream_url`。文件路径可通过环境变量 `MODELS_FILE` 覆盖。
- 只有当 `upstream_model` 与客户请求的 `model` 不同（忽略大小写）时，网关才改写请求体中的 `model`：重新序列化整个 JSON，只改 `model` 一个字段，其余字段的值不变，但空白和数字的写法可能变化（如 `1.50` 变成 `1.5`）。默认配置下两者相同，请求体按原字节转发。
- 日志新增 `upstream_model`（实际发给上游的名字），以及 `upstream_model_reported`（响应里的 `model`）。

### D-021 错误转换补充 — 已定
- **第四种错误格式**（E4b 实测）：顶层 `{"message","type","code":<数字>}`，日志中 `upstream_error_format` 记为 `flat`。
- 所有对外错误消息统一用正则去除形如 `(request_id: …)` 的片段（兼容全角括号和冒号），在生成错误响应的统一出口处理。
- **上游 400 且 `code` 为 `model_not_found`**：这是我方模型配置问题，对外返回 503，日志 ERROR 并标记 `upstream_config_error`。"告警"目前就是这条 ERROR 日志，告警通道仍待定。
- **403 参与关键词匹配**：消息含"免费额度已用完"或"暂未订购"时标记 `upstream_quota_exhausted`，其他 403 标记 `upstream_account_issue`。对外一律 503，不暴露原因。关键词可用 `FORBIDDEN_QUOTA_PATTERNS` 配置。STAGE-1-TASKS.md 的错误映射表已同步更新，行为 8 的日志字段列表也一并更新。
- 网关返回给客户的 400 文案去掉了"以及 messages 顺序"的提示（见 D-018）。

### D-022 测试不经过本机 HTTP 代理 — 已定
2026-11-27 起，开发环境设置了 `HTTP(S)_PROXY`，而 `NO_PROXY` 中的 `127.*` 写法 httpx 不认，测试流量因此被代理转发（代理还会加上 `connection: close`）。`tests/conftest.py` 现在在 `NO_PROXY` 前面加上 `127.0.0.1,localhost`，只对测试进程生效。其他主机仍走代理，因此 live 测试依然可以通过代理访问真实上游。
生产环境的网关照常遵循 `HTTPS_PROXY` 等环境变量（httpx 默认行为）。
