# 决策与假设记录

> 每条记录：编号、日期、内容、理由、状态。状态说明："已定" 表示按阶段文档或 PRD 默认处理；"待确认" 表示需要负责人决定，在此之前按记录的方式实现。

## 阶段 1（2026-11-26）

### D-001 UPSTREAM_NOTES 文件整理 — 已定
- 第一版放在 `doc/UPSTREAM_NOTES.md`，含 63 处 U+2011（不间断连字符）。当时已移到 `docs/`，并把这些字符换成 ASCII `-`。
- 2026-11-26 负责人提供了重写后的版本（放在仓库根目录，无 U+2011），已移到 `docs/UPSTREAM_NOTES.md`，**整体替换**旧版。正文未改动，只在末尾追加了"附：抓包细节补充"一节（标明由智能体整理）。

### D-002 模型路由 — 待确认（阶段 4 起请求体还会注入 `max_tokens`，见 D-039）
- （2026-11-27 起改由 `config/models.yaml` 配置，见 D-020；原 `MODEL_ROUTES` 环境变量已移除。）对外模型 id **不区分大小写**匹配（`DeepSeek-V4.1-Flash` 与 `deepseek-v4.1-flash` 是同一个 id）。只要对外 id 与 `upstream_model` 相同（忽略大小写），请求体中的 `model` 就原样转发，不改写。
- 未配置的模型由网关直接返回 404 `model_not_found`，不转发上游。
- 请求体不是 JSON 返回 400 `invalid_json`；缺少 `model` 返回 400 `missing_model`。这两种情况网关无法路由，因此不转发。

### D-003 响应头用白名单 — 已定
不维护"上游内部头"黑名单，只输出我方的头：`Content-Type`、`Content-Length`（非流式）、`Cache-Control`、`X-Accel-Buffering`（流式）和 `x-request-id`。上游的 `x-request-id` 同样被丢弃，由网关自己的 ID 取代。网关 ID 格式为 `req_<32 位十六进制>`。
生产运行建议加 `--no-server-header`，避免暴露 uvicorn 的 `server` 头。

### D-004 阶段文档未列出的上游状态码 — 已定（STAGE-2-TASKS.md 确认）
- 其他 4xx（如 413、422）：保留原状态码，使用通用文案，日志 WARN。
- 500 及其他非预期状态（含 1xx / 3xx）：对外 502，日志 WARN。
- 连接超时（`ConnectTimeout`）归为"超时"，返回 504；连接被拒等连接失败返回 502。

### D-005 流式输出开始后上游出错 — 已定（阶段 2 起改为补发错误事件，见 D-027）
阶段 1 的做法是：干净地结束流，不补 `[DONE]`。阶段 2 按 STAGE-2-TASKS.md 改为补发一条错误事件和 `[DONE]`，详见 D-027。日志 `outcome` 仍记为 `upstream_stream_error`、`upstream_idle_timeout` 或 `upstream_stream_incomplete`，并附上最后一块 usage。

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

### D-013 重试与连接池 — 已定
不重试。并发闸门已在阶段 2 实现（D-024）。httpx 连接池默认上限 100 个连接，不承担限流职责。注意：如果以后配置的多个闸门容量之和超过 100，等待连接池的请求会在 `CONNECT_TIMEOUT` 后以 504 失败，届时需要调大连接池。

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

## 阶段 2（2026-11-27）

STAGE-2-TASKS.md 中"已决定的事项"表按原样执行，不再逐条重复：
- 单实例、内存实现，限流和闸门都写成接口；
- PostgreSQL + SQLAlchemy + Alembic；
- Key 格式；
- 默认 RPM 60、并发 5；
- 闸门默认 32，排队超时 30 秒；
- 流式中途出错补发错误事件；
- 非预期状态码的处理；
- 告警：ERROR 日志 + 可选 Webhook；
- 不使用子账号；
- 响应体继续透传。

以下是实现中的具体决定，其中负责人确认计划时未提出异议的默认做法标为"已定（默认）"。

### D-023 准入顺序与错误码 — 已定
- **准入顺序**：Key 鉴权 → 模型路由（404 `model_not_found`）→ 白名单（403 `model_not_allowed`）→ RPM（429 `rate_limit_exceeded`）→ Key 并发（429 `concurrency_limit_exceeded`）→ 上游闸门（排队超时 429 `server_busy`）。任何一步不通过都不转发。
- **401**：缺失、格式错误、未知、已吊销、客户已停用，一律返回同一个 401 `invalid_api_key`，响应体逐字节相同（有测试）。阶段 1 的 `missing_api_key` 和临时 `GATEWAY_API_KEY` 已删除。
- **429 的 `type`** 都是 `rate_limit_error`，便于 OpenAI SDK 统一抛出 `RateLimitError`；由 `code` 区分原因。客户自身的限制是 `rate_limit_exceeded` / `concurrency_limit_exceeded`，我方繁忙是 `server_busy`，上游限流是 `upstream_rate_limited`。上游 429 若命中配额关键词，仍按 D-021 转为 503。
- **`Retry-After`**：`rate_limit_exceeded` 取窗口内最早一次请求离开窗口所需的秒数（向上取整）；`server_busy` 取 `SERVER_BUSY_RETRY_AFTER_SECONDS`（默认 5）；`concurrency_limit_exceeded` 为 1。
- **文案**：错误消息仍用英文，与阶段 1 一致。`rate_limit_exceeded` 的消息明确写出 "requests-per-minute limit"（即"调用频率超过限制"），以便与上游限流区分。

### D-024 并发闸门与排队 — 已定
- **维度**：`upstream_account : (gate_group 或 upstream_model 的小写)`。`gate_group` 可选，用于让几个模型共用一个闸门。
  - 背景：大部分请求实际由 `-1017` 处理（D-019），上游的 40 并发按哪个模型名统计尚不清楚。
  - 默认：按我们发出的 `upstream_model` 计数。
- **容量**：每个模型可用 `max_concurrency` 覆盖，否则取 `GATE_DEFAULT_CONCURRENCY=32`。
- **不允许插队**：有人排队时，释放出的槽位直接交给下一个等待者，新来的请求不能抢占。
- **排队顺序**：等待者按客户分组，客户之间轮流取，同一客户内先进先出。
- **超时与取消**：排队超时或被取消（客户端断开）时，请求离开队列。如果在那一刻刚好交到槽位，就把槽位转交给下一个人，不会泄漏（有专门测试）。
- **客户端在排队时断开**：网关能检测到并让出队列位置。
- **释放**：每个请求持有一个 `Admission` 对象，包含 Key 并发计数和闸门槽位，`release()` 可重复调用、只生效一次。
  - 非流式：在处理函数的 `finally` 里释放。
  - 流式：交给响应对象，在它带屏蔽的收尾逻辑里释放。正常结束、客户端断开、上游断流、空闲超时、异常都会经过这里。
- **调小容量**：配置改小时，先收缩再服务排队者。

### D-025 Key 级并发与吊销 — 已定（默认）
- **超过 Key 自身并发上限**：直接返回 429 `concurrency_limit_exceeded`，不排队。排队只用于上游闸门已满的情况。计数包括持有槽位和正在排队的请求。
- **吊销**：每次请求都按哈希查库，不缓存，因此立即生效。排过队的请求在转发前再查一次，期间被吊销的返回 401，且不转发（有测试）。已经在进行中的请求不中断。
- **`last_used_at`**：每个 Key 最多每 60 秒写一次（`LAST_USED_UPDATE_INTERVAL_SECONDS`），写入失败只记 WARN，不影响请求。
- **白名单**：`allowed_models` 为空表示不允许任何模型，`*` 表示所有已配置的模型，比较不区分大小写。gwctl 签发时必须给出至少一项。
- **RPM 计数**：凡是通过鉴权和白名单的请求都计入（包括之后排队超时或上游出错的）；被 RPM 拒绝的请求本身不计入。

### D-026 数据层 — 已定
- **主键**：UUID。
- **字段类型**：时间用 `timestamptz`（UTC）；`allowed_models` 在 PostgreSQL 上用 `text[]`。
- **约束**：`status`、`rpm_limit > 0`、`concurrency_limit > 0` 都有 CHECK 约束；`key_hash` 有唯一索引。
- **迁移**：放在 `app/db/migrations`（Alembic，异步），从 `DATABASE_URL` 读取地址。测试会在 PostgreSQL 上检查模型与迁移没有偏差（`alembic check`），并做一次 downgrade / upgrade 往返。
- **本地数据库**：`docker-compose.yml` 只启动一个 PostgreSQL 16 供开发和测试，绑定在 `127.0.0.1:55432`，其中的密码是本地一次性值，不是真实凭据。不包含网关的部署。
- **测试数据库**：设置了 `TEST_DATABASE_URL` 时在真实 PostgreSQL 上运行（推荐，本阶段已通过）；否则用临时 SQLite。两者差异：
  - SQLite 上 `allowed_models` 存为 JSON；
  - SQLite 不保留时区；
  - SQLite 上跳过偏差检查；
  - SQLite 并发语义不同（但本阶段的计数都在内存里，不依赖数据库并发）。
- **gwctl**：只需要 `DATABASE_URL`，不需要上游 Key。

### D-027 流式中途出错的错误事件 — 已定
- **触发情况**：上游断流、空闲超时，以及上游正常关闭但没有发 `[DONE]`。
- **做法**：在已转发的上游事件之后，追加 `data: {"error":{"message","type":"api_error","code"}}` 和 `data: [DONE]`。（阶段 3 起只转发完整事件，上游在事件中间断开时，残缺的那一半直接丢弃，错误事件紧接着前一个完整事件，见 D-034。）
- **`code` 取值**：空闲超时为 `upstream_timeout`，其他为 `upstream_stream_error`。
- **客户端已断开时**：不追加。
- 这是网关在上游 SSE 数据之外唯一会追加的内容。阶段 3 起，上游发来解析不了的数据块（`upstream_bad_chunk`）也按这里的方式结束。

### D-028 告警 — 已定
- **触发标记**：`upstream_account_issue`、`upstream_quota_exhausted`、`upstream_config_error`。
- **ERROR 日志**：每次都写一条（logger `gateway.alert`）。
- **Webhook**：配置了 `ALERT_WEBHOOK_URL` 时，在后台推送企业微信机器人的 `text` 消息。
  - 不阻塞请求，超时 5 秒，失败只记 WARN（只记异常类型，因为异常信息里可能带有 URL）。
  - 同一类标记 `ALERT_DEDUP_SECONDS`（默认 300 秒）内最多推送一次。
  - 消息只含标记、请求 ID、模型名、上游状态码和上游请求 ID，不含任何上游原文。
  - URL 按密钥处理，不进日志；`ALERT_WEBHOOK_URL=`（空值）表示关闭。
- 具体通道由负责人以后决定。

### D-029 多个上游账号的配置 — 已定
- `UPSTREAM_API_KEY` 是 `default` 账号的 Key；其他账号用 `UPSTREAM_API_KEYS`（JSON 对象）配置，由 `models.yaml` 的 `upstream_account` 引用。
- 启动时检查：每个模型引用的账号都必须配置了 Key。
- 目前只配置一个账号，不做账号间的选择或切换。

### D-030 测试环境 — 已定
- **Docker 权限**：Docker Desktop 的 WSL 集成已开启（2026-11-27），但当前登录会话还没有生效 docker 组权限，需要用 `sg docker -c "docker compose up -d"` 或重新登录。
- **测试的数据库辅助**：在独立线程里运行自己的事件循环，因为异步测试里已经有一个正在运行的循环。
- **live 测试**：在临时 SQLite 里迁移、签发一个 Key 后，再访问真实上游。

## 阶段 3（2026-12-17）

STAGE-3-TASKS.md 中"已决定的事项"表按原样执行：
- 售价：输入 2、缓存命中 0.04、输出 8（元 / 百万 token），全天统一价；
- 计价公式：((输入 − 缓存命中) × 2 + 缓存命中 × 0.04 + 输出 × 8) ÷ 1,000,000；思考 token 已含在输出里，不重复计费；
- 估算系数：中日韩字符每个 0.5 token、其他字符每个 0.25 token，向下取整；
- 各种结束情况的计费规则见 D-032；
- 金额用 `NUMERIC` / `Decimal`，不用浮点数。

STAGE-3 与 PRD 有四处冲突，负责人确认"全部按默认来做"（2026-12-17），即 D-031 至 D-033 和 D-032 中的第 4 点。其中第 4 点（中途断流的收费）已同步修改到 PRD §7.12；其余三处仍是 PRD 与实现的差异。

### D-031 金额精度与取整 — 阶段 4 起由 D-038 取代
- 每条记录的 `amount` / `cost_amount` 存为 `NUMERIC(20, 8)`（元），计算后**只取整一次**：保留 8 位小数、四舍五入。单价不超过 2 位小数时，这一步实际上不改变数值。实测样例为 `0.00038768` 元。
- PRD §7.6 要求"每条明细四舍五入到整数微元"（这个样例会变成 `0.000388` 元）。按负责人决定，**取整到微元推迟到阶段 4 扣余额时再做**，届时须定义扣费时的取整规则（逐条取整还是汇总后取整），并修改 PRD 或在本文件补充说明。
- 单价存为 `NUMERIC(12, 6)`（元 / 百万 token）。`models.yaml` 用 YAML BaseLoader 读取，所有数字都按字符串交给 `Decimal`，从不经过浮点数。

### D-032 计费规则细则 — 已定
| 结束情况 | token 来源 | 向客户收费 | 标记 `needs_reconcile` |
|---|---|---|---|
| 正常结束，有 usage | 上游 usage（取最后一个带 usage 的块） | 是 | 否 |
| 正常结束，没有 usage | 估算，记 ERROR（`usage_missing_estimated`） | 是 | 是 |
| 流式已开始转发后客户端断开 | 已见到的上游 usage；没有就估算 | 是 | 是 |
| 非流式客户端断开；流式在上游响应头之前断开 | 已见到的 usage，没有就不记 | 否（金额 0） | 是 |
| 上游返回错误状态；连不上上游 | 无 | 否 | 否 |
| 上游超时、中途断流、数据块解析不了、非流式响应体解析不了 | 已见到的 usage，没有就不记 | 否 | 是 |
| 排队超时、排队时 Key 被吊销、排队时客户端断开 | 无 | 否 | 否 |
| 网关自身异常 | 已见到的 usage，没有就不记 | 否 | 是（若已转发） |

- **PRD §7.12 已同步修改**（2026-12-17，负责人同意）：原文是"中途中断时按最后一块 usage 计量"，现改为与本表一致。**上游**中途断流不向客户收费；**客户端**中途断开时，如果已经见到上游 usage（形态一每块都带累计值），按这个**真实 usage** 收费，否则按估算（形态二在结束前没有 usage，见 E3）。
- **`cost_amount`**：只要记录里有 token（无论来自上游还是估算），就按成本价计算，用于估计上游可能向我们收的钱，与是否向客户收费无关。
- **只有到达闸门的请求才写记录**：鉴权、模型不存在、白名单、RPM、Key 并发这几步被拒绝的请求不写（它们从未进入转发流程）。
- **写入时机**：与释放闸门槽位在同一处，即非流式在 `finally` 里、流式在带屏蔽的收尾逻辑里，在任务被取消时也能写完。
- **每个请求只写一条**：`request_id` 有唯一索引，`Meter` 内部也有防重复写入的标志。
- **写库失败**：响应照常返回；记一条 ERROR（`usage_record_write_failed`，带全部计费字段），并发出同名告警。（阶段 4 起写用量记录与扣费合并为一个结算事务，写库失败改记 `settlement_failed` 并自动重试，见 D-041。）

### D-033 双价格表与日夜分时 — 已定（与 PRD §6、§7.4、§7.5 的差异）
- **双价格表**：按 PRD §7.5 一并实现。每个模型配置售价 `price_*` 和成本价 `cost_*` 两组单价，记录里两组单价和两个金额（`amount`、`cost_amount`）都保存。成本价暂取 UPSTREAM_NOTES §8 的白天价（2 / 0.04 / 8），目前与售价相同，即毛利为 0，售价请负责人确认。
- **日夜分时**：本阶段**不做**（STAGE-3 明确排除）。PRD 阶段 3 的验收标准里"夜间用例"一项推迟。上游的夜间时段仍待确认，在此之前成本价按白天价计算，会**高估**夜间成本。
- **价格版本**：PRD §7.7 要求记录价格版本号。这里改为在每条记录上直接保存所用的六个单价（STAGE-3 的做法），改价不影响历史记录。

### D-034 响应改写 — 已定（取代阶段 1 的"原样转发"）
- **改写内容**（非流式响应体和流式的每个数据块）：
  - `id` 改为 `chatcmpl-<网关请求 ID 去掉 req_ 前缀>`，例如 `chatcmpl-0123…`；
  - `model` 改为客户请求的模型名（形态二返回的 `-1017` 不再出现）；
  - 删除 `u_trace_id`、`sla_metrics`、`system_fingerprint`；
  - 其余字段和字段顺序不变，按上游的紧凑格式（不转义中文、无空格）重新序列化。用五份真实抓包验证过：除上述字段外，输出与上游逐字节相同。
- **流式**：每收到一个完整事件就改写并发出，两次网络读取之间只保留当前未完成的那一行和那一个事件，不缓冲整个流。注释行（`:` 开头）原样保留，`data: [DONE]` 原样保留。
- **不原样放行**：以下情况按流式出错处理（outcome `upstream_bad_chunk`），即补发错误事件和 `[DONE]`：
  - JSON 解析不了，或解析结果不是对象；
  - 出现 `data:` 以外的字段（如 `event:`、`id:`），因为它们可能携带上游 ID；
  - 流中出现上游的 `{"error": …}` 对象，因为里面可能有上游原文；
  - 单行超过 1 MB。
- **非流式**：响应体解析不了时对外返回 502 `upstream_bad_response`，不转发原文。
- **日志**：仍记录上游原始的 `id`（`upstream_body_id`）和 `model`（`upstream_model_reported`），日志在改写之前读取这些值。
- 这改变了 AGENTS.md 里"SSE 数据保持与上游一致""解析失败不得影响转发""响应体不改写"三条红线，AGENTS.md 已同步修改。

### D-035 用量记录表 — 已定
- **字段**：STAGE-3 规定的字段，加上：
  - `upstream_model_reported`：上游报告的模型名，PRD §7.9 / §7.10 要求同时记录请求名和返回名；
  - 成本侧字段 `cost_input`、`cost_cached`、`cost_output`、`cost_amount`（D-033）。
- **类型**：token 列用 `BIGINT`。`reasoning_tokens` 可以为空：上游没有给出，或者是估算值时为空。
- **`upstream_request_id`**：取上游原始的 `x-request-id`。E1 已确认形态二的这个值就是用量明细的 `requestId`；形态一的对应关系仍待确认。没有到达上游的请求，这一列为空。
- **索引**：`request_id` 唯一索引；`(customer_id, started_at)` 和 `upstream_request_id` 各一个普通索引。
- **不保存**提示词、模型输出和 Key（有测试检查整个数据库导出中不出现这些内容）。
- **SQLite 回退环境**：`NUMERIC` 底层按浮点存储，金额精度只在 PostgreSQL 上有保证。汇总查询在 SQLite 上会把结果统一取整到 8 位小数。

### D-036 估算器与对账脚本 — 已定（导出结构按 2026-12-17 样例修订）
- **估算器**：流式过程中只累计每个块的中日韩字符数和其他字符数，不保存任何文本。
  - 输入：只统计 `messages` 中的文本，包括字符串内容、`type: text` 的分段、工具调用的参数。不统计图片、`tools` 定义和系统参数，所以估算结果**偏低**。
  - 输出：统计 `content`、`reasoning_content` 和工具调用参数。
- **对账脚本**：真实 API Explorer 成功响应为 `state=OK`，记录在 `body.data[]`，外层 `requestId` 是查询 ID，不能当作用量。时间按北京时间转 UTC。脱敏夹具 `tests/fixtures/upstream_detail/detail_2026-12-17.json` 的两笔记录均在原对账验证中匹配。以下时间窗口及宽松字段兼容仅用于原脚本，阶段 7 正式日账另见 D-050。
- **对账规则**：
  - 缓存按 `implicitlyCacheTokens + explicitCacheTokens` 与我方 `cached_tokens` 比较；
  - 输出按 `completionTokens` 比较。若不一致但恰好等于 `completionTokens + thinkTokens`，报告中会特别注明，用于验证第 9 节"明细 `completionTokens` 不含思考"的说法；
  - 估算记录单独列出，匹配到上游明细时同时显示上游的真实数字，可用来衡量估算偏差；
  - 没有到达上游、也不需要对账的记录（如排队超时）不算"只有我方有"。
- **时间窗口**：默认取导出文件自身的时间范围前后各加 10 分钟；也可以用 `--from` / `--to` 指定北京时间的日期。
- 依赖新增 `tzdata`，保证在没有系统时区数据的镜像里也能使用 `Asia/Shanghai`。

### D-037 仍未做或推迟的事项
- 分时段定价、按客户的售价表、价格版本号（D-033）。
- 取整到微元（D-031，阶段 4）。
- 上游总 RPM 限速、TPM 限速（STAGE-3 明确排除）。
- 缓存的隔离维度未确认（UPSTREAM_NOTES E2）。在确认前按"所有客户可能共享缓存"对待，意味着客户 A 的缓存命中可能来自客户 B 的提示，计费上客户 A 会享受缓存价。是否需要在请求中加入隔离手段，请负责人决定。

## 阶段 4（2026-12-17）

STAGE-4-TASKS.md 的 10 项"已决定的事项"由负责人确认全部按建议执行，以下记录实现细节。负责人确认计划时另外同意了 6 个默认做法（`max_completion_tokens` 的处理、非法 `max_tokens`、价格精度、结算重试、冻结回收、只在 PostgreSQL 上跑的测试），分别写在下列各条。

### D-038 金额单位与取整 — 已定（取代 D-031，与 PRD §7.6 一致）
- 余额、冻结和账本一律用**整数微元**（`BIGINT`）。
- 结算时把 `usage_records.amount`（8 位小数的元）**四舍五入到整数微元，每条只取整一次**，例如实测样例 `0.00038768` 元扣 388 微元。金额为 0 的请求不写扣费记录。
- **单价最多 2 位小数**（元 / 百万 token），否则网关拒绝启动。这样 8 位小数的 `amount` 一定是精确值，唯一的一次取整就是到微元那一步。
- 预扣金额**向上**取整到微元，保证预扣不会偏少。

### D-039 `max_tokens` 注入与预扣算法 — 已定
- **注入**：客户没传 `max_tokens` 时，网关在请求体里加上 `max_tokens = default_max_tokens`（`models.yaml`，默认 2048，即上游文档声明的默认值）。
  - 写法是在开头的 `{` 后面插入 `"max_tokens":2048,`，请求体其余字节**完全不变**。
  - 只有在本来就要重新序列化时（模型名需要改写，或客户传了 `"max_tokens": null`），才把这个字段写进重新序列化的结果。
  - 这改变了阶段 1 的"请求体不改写"，AGENTS.md 的透传原则已同步修改。
- **客户传了 `max_tokens`**：
  - 正整数：原样保留，预扣按这个值计算（即使超过上游上限 393216，上游会返回 400，这时不收费）；
  - 不是正整数（负数、字符串等）：网关不校验、不改写，由上游返回 400；预扣按默认值计算。
- **`max_completion_tokens`**（OpenAI 的新参数名，上游文档没有提到）：原样保留，仍然注入 `max_tokens`；它若是正整数且比 `max_tokens` 大，预扣按它计算。
- **预扣金额** = 请求体字符数 × 输入价 + `max_tokens` × 输出价（单位都是微元）：
  - 把整个请求体的字符数当作输入 token 上限，一定偏大，可以覆盖 tools 定义和 JSON 结构；
  - 输入一律按全价计算，不考虑缓存；
  - `max_tokens` 已包含思考部分（UPSTREAM_NOTES §2），所以输出不会超过它。

### D-040 预扣、结算与余额不足 — 已定
- **准入顺序**：Key 鉴权 → 模型 → 白名单 → RPM → Key 并发 → **预扣** → 上游闸门。排队等待期间钱处于冻结状态。
- **预扣**：一条带条件的原子 `UPDATE`（`balance - reserved >= 金额` 才增加冻结额），同一事务里写入冻结记录。
- **余额不足**：返回 **402**，`type` 和 `code` 都是 `insufficient_quota`，不转发，不写用量记录。访问日志里记录当时的可用余额 `available_micro`。余额为负时同样返回 402。
- **结算**：在阶段 3 写用量记录的同一个位置进行，**一个事务**内完成五件事：解除冻结（冻结记录标为 settled）、扣余额、写扣费记录（金额大于 0 时）、写用量记录。`request_id` 在用量记录表和账本里都有唯一索引，重复结算会被识别为"已结算"，不会重复扣费。
- **实际费用超过预扣**（例如客户传了很小的 `max_tokens`，而上游返回的 usage 更大）：按实际金额全额结算，余额可以变为负数。
- **访问日志**：改为在结算之后才写出，这样能带上 `hold_micro`、`charged_micro`、`balance_after_micro`。在预扣之前就被拒绝的请求（402、401、429 等）仍然立即写出。
- **阶段 4 上线前的用量记录不补扣**。迁移时为每个现有客户开一个余额为 0 的账户；之后新建的客户在同一事务里自动开户。

### D-041 结算失败重试与冻结回收 — 已定（**仅适用于单实例**）
- **结算失败**（如数据库短暂不可用）：响应照常返回；记 ERROR `settlement_failed`（带全部计费字段和 `charge_micro`），并发出同名告警。然后在内存里重试：初始间隔 0.5 秒，每次翻倍，最长 60 秒，总共 10 分钟（`SETTLEMENT_RETRY_*`）。因为结算是幂等的，重试不会重复扣费。仍然失败时记 ERROR 并告警 `settlement_abandoned`，冻结交给回收任务处理。**网关进程在重试期间退出，这笔扣费会丢失**，只能依据日志人工补扣（`gwctl balance debit`）。
- **冻结回收**：
  - 网关启动时释放**所有**仍处于 held 状态的冻结（单实例，重启后不可能还有本进程的请求在进行）；
  - 运行中每 60 秒检查一次，释放创建超过 60 秒、且不属于本进程正在进行的请求的冻结；
  - 每次释放都记 ERROR `stale_hold_released`；
  - 很长的流式请求不会被误释放，因为判断依据是"是否还在进行"，而不是时长。
- **多实例时（阶段 9）这个设计必须改**：另一个实例在进行中的请求，在本实例看来就是"不在进行中"，会被误释放。
- 如果冻结已经被回收，结算时就只扣实际金额，不会再减一次冻结额。

### D-042 账本与人工调账 — 已定
- **账本只追加**：仓储层不提供修改或删除账本的方法；在 PostgreSQL 上用触发器 `ledger_entries_append_only` 拒绝 `UPDATE` / `DELETE`（有测试）。`TRUNCATE` 不受触发器限制，只在测试清理数据时使用。
- **记录类型**：`charge`（请求扣费，负数）、`credit`（人工入账，正数）、`debit`（人工扣减，负数）、`reversal`（冲正，与原记录金额相反）。每条记录都保存记账后的余额 `balance_after_micro`。
- **冲正规则**：每条记录只能冲正一次（`reverses_entry_id` 唯一）；冲正记录本身不能再冲正。
- **gwctl 命令**：
  - `balance show / credit / debit / verify`
  - `ledger list / reverse`

  入账和扣减都必须填写原因和操作人；金额按元输入，用 Decimal 解析，必须为正数且最多 6 位小数，拒绝 `NaN`、`Infinity`。人工扣减允许把余额扣成负数（这是操作员的决定）。
- **一致性**：`gwctl balance verify` 逐个客户检查两件事：余额 = 账本合计，冻结额 = held 冻结记录合计。

### D-043 测试 — 已定
- **每个测试结束时**，`db` fixture 都会运行一次 `balance verify`，所以阶段 1–3 的所有端到端路径也同时验证了账目一致。
- **只在 PostgreSQL 上运行**：两个并发测试（多个 Key 同时请求、余额只够一部分）和账本只追加的触发器测试，在 SQLite 上跳过。
- **测试客户**：默认充值 1000 元，保证普通测试不会被 402 拒绝；余额不足的场景单独设置余额。
- **`test_no_slot_leak_after_100_failures[upstream_timeout]`**：阶段 4 每个请求多了数据库写入，整套测试运行时 0.05 秒的空闲超时偶尔连响应头都等不到（原因同上一次修复：httpx 的读超时也包括等响应头）。改为空闲超时 0.3 秒、假上游静默 1 秒，超时仍然发生在两个数据块之间，断言不变。

## 阶段 5（2026-12-17）：仅模拟

### D-045 范围及隔离 — 已定
负责人反馈公司已明确授权和合规事项，确认人、日期、依据与限制待负责人补充。该反馈不是正式收款或公网开放许可。按确认的阶段任务，本期不接真实支付；真实渠道、商户主体、退款、税务、发票和协议在收款前另定，不等于完成 PRD §6 的真实支付和发票范围。

默认关闭。仅 development/test 明确开启；本机专用演示库、回环地址假上游、独立随机签名密钥，测试使用独立库。演示服务只绑定本机，禁用代理转发；库名和本机地址是配置保护，不得把演示库改名、克隆进业务环境或把真实服务代理到本地。收银台链接凭证绑定订单且受订单到期时间限制，放在 URL fragment 而非服务器访问路径。每笔 1 至 50000 元，最多两位小数，整数微元入账。

### D-046 支付与核对 — 已定
模拟平台付款独立提交；HMAC-SHA256 校验原始通知，再和订单、商户、币种、金额、交易号及模拟交易核对。审计只追加摘要、处理结果与核验后的白名单字段，不存签名、令牌或任意原文。客户下单可用幂等键。成功回调与查单统一锁订单再锁模拟交易，入账与更新余额、订单同一事务，充值订单外键唯一。关单前查单，30 分钟未付关闭；关闭后核验通过的晚到付款仍记一次并 WARN。每分钟扫描超过一分钟的待支付订单。三方核对按北京时间付款日，跨日回查，冲正按自身记账日单列；不自动改账。有充值流水拒绝降级 0004。

### D-047 单实例结算恢复 — 取代 D-041 对失败结算直接回收的约定
失败结算先将计费字段白名单写入 0600 本地追加文件并 fsync，再后台重试；成功追加完成标记。启动先保护未完成 ID、按原请求 ID 幂等重放，再回收无主冻结。重试耗尽不再自动解冻待重放款项。逐行校验发现损坏或无法读取时告警并暂停全部冻结回收；完整可校验记录可重放。写入失败仍保留内存重试及本进程保护。仅适用于单实例、单库独占持久目录，不覆盖首次刷盘前崩溃、文件丢失和多实例。恢复不重发模型请求。

### D-048 暂缓阶段 6，优先阶段 7 — 已定（2026-12-17）

负责人确认阶段 5 模拟版完成后先做对账与审计。沿用 PRD §6 的阶段编号，不删除第二协议需求。现有 `/v1/chat/completions` 用量、资金账本和模拟支付记录已足以开展核对，不以 `/v1/messages` 为前置条件。取得上游接口文档且有明确客户需求后，由负责人决定何时恢复阶段 6。

本决定只调整执行顺序，不授权真实收款、上线或自动调账。阶段 7 业务方案的后续确认见 D-049。

### D-049 阶段 7 业务规则 — 已确认（2026-12-18）

负责人确认 `STAGE-7-TASKS.md` 六项建议：使用完整离线导出；外部定时器每天北京时间 09:00 核对昨日（默认关闭）；差异分级并按批次汇总通知；按实际扣费减消费冲正及历史估算成本计算估算毛利，排除充值；人工上游余额快照与可选阈值；`gwctl` 关键写操作记录操作人及只追加审计。仅核对、报告、告警与人工复核，不自动改账，不直连 OpenAPI。

### D-050 日账来源与幂等（2026-12-18）

- 使用北京时间自然日、UTC 半开区间，以全日同范围导出与最后发布的 `manifest.json` 为输入。清单是操作人对查询范围的声明，文件无法独立证明未筛选。每日入口不接受只有单笔查询的样本。`scripts/reconcile.py` 仍可临时核对，不写正式批次。
- 归一化摘要不含外层查询 ID、分页方式、私有字段。以数据库隔离环境，按日期串行化同日运行；同一日期最新批次输入、规则、核对结果都相同则复用。迟到、补录或本地核对结果变化生成链接前一批次的新版本。批次、发现与审计在同一事务提交。未完成与零差异分开，数据库不可用时不保证能保存失败批次。
- 只在提交后发送差异汇总，连续相同差异不重复推送。外部 Webhook 不是事务参与者，提交后进程立即退出或渠道故障可能漏通知，以批次为准。复核是追加审计事件，不会更改原始差异或自动修改账本。
- 形态二采用 `usage_records.upstream_request_id`（原始 `x-request-id`）；形态一对应关系、思考与缓存口径未完全证实，保留原值并复核。邻日只按 ID 回查本地记录，跨日未配对先复核。模型分组是导出明细聚合，未验证统计接口。模拟支付核对仅演示库显式启用时附加。

### D-051 经营口径与审计（2026-12-18）

- 实收消费按 charge 入账日，按消费冲正自身入账日抵减；成本按请求发起日汇总记录保存的历史成本。成本缺失或无法关联的流水需核实，不把充值计作收入。`BILLING_EFFECTIVE_AT` 取部署记录的带时区时间，不推测历史起点。余额验证为运行时全库一致性检查，不是历史余额重建。
- 上游快照仅适用于可确认全部历史归属同一账号的库；站外调用、未入库用量及夜间价格差异可能导致偏差。阈值仅在执行估算命令时检查，不停服。模拟与业务必须分库，不能复制混用。
- `gwctl` 关键写命令新增必填 `--operator`；成功审计随业务变更提交，PostgreSQL 拒绝普通 UPDATE/DELETE。操作人是声明标识，非登录认证。复核理由只能写非敏感结论。阶段 8 需接入真实身份与访问控制。

### D-052 阶段 8A 网页身份与会话（2026-12-18）

用户与模型 Key 分离，固定 super_admin、operator、finance、customer 四角色。客户用户只绑定一个客户。首次初始化及唯一有效超级管理员恢复仅本机 CLI，操作权限依赖服务器及数据库权限。网页登录名规范化，邮箱只作登录标识。Argon2id 在受限线程池执行，密码 12～128 字符。会话及一次性链接只存摘要；Cookie 为 HttpOnly、SameSite Strict、路径 /api，HTTPS 启用 Secure。显式配置的本机开发源允许 HTTP；写操作同时验证 Origin 与 CSRF。空闲 30 分钟或绝对 12 小时失效；15 分钟登录失败账号 5 次、来源 30 次限制，单实例内存计数。网页审计主体由服务端取得，未登录事件记匿名来源，保留 CLI 声明操作人。

### D-053 邀请与停用（2026-12-18）

邀请制，激活 24 小时，重置 30 分钟；凭证通过片段交付，人工安全转交。重置时进入 reset_required，旧会话和密码无效。停用网页用户后重启用需重新重置或邀请；不动模型 Key。客户主体停用撤销全部关联会话与链接，重启用不恢复它们。关键变更和成功审计同事务。PostgreSQL 用事务级管理员锁协调并发管理操作，SQLite 用立即写事务作开发回退。

### D-054 前端工程（2026-12-18）

单独 frontend/ 使用 React 19、TypeScript、Vite、Ant Design 5、React Router、TanStack Query、CSS Modules、pnpm 10.15.1。品牌默认河北OPC Token平台。Vitest 组件测试与 Playwright 本机联调；不提供自助注册、短信、邮件、真实收款或公网部署。8B 前仍由 CLI 创建客户主体，页面仅管理登录账号，不提供虚拟 Key 与资金操作。
