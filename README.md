# 模型网关（阶段 2：虚拟 Key 与限流）

OpenAI 兼容的透传代理：客户端只需修改 `base_url` 与 `api_key`，即可通过本网关调用 MoMA 上的 DeepSeek 模型（流式 / 非流式）。客户使用网关签发的 Key，按 Key 限制模型、频率和并发；网关对上游有并发闸门和公平排队。需求见 `PRD.md`，阶段范围见 `STAGE-1-TASKS.md`、`STAGE-2-TASKS.md`，上游事实见 `docs/UPSTREAM_NOTES.md`，决策记录见 `docs/DECISIONS.md`。

> **尚不得公网部署**（PRD 第 5 节的前置条件未关闭）。

## 环境准备

需要 Python 3.12 与 [uv](https://docs.astral.sh/uv/)。

还需要 PostgreSQL。本地开发可用仓库里的 `docker-compose.yml`，它只启动一个监听 `127.0.0.1:55432` 的数据库，不部署网关：

```bash
uv sync
docker compose up -d                 # 本地 PostgreSQL
cp .env.example .env                 # 填入真实的 UPSTREAM_API_KEY 和 DATABASE_URL
uv run alembic upgrade head          # 建表 / 升级（读取 DATABASE_URL）
```

所有配置均来自环境变量（或 `.env`），说明见 `.env.example`：

| 变量 | 说明 | 默认 |
|---|---|---|
| `UPSTREAM_API_KEY` | `default` 上游账号的 MoMA Key | — |
| `UPSTREAM_API_KEYS` | 其他上游账号的 Key（JSON 对象，账号 → Key），供 `models.yaml` 的 `upstream_account` 引用 | `{}` |
| `DATABASE_URL` | PostgreSQL 地址（`postgresql+asyncpg://…`），必填 | — |
| `MODELS_FILE` | 模型配置文件路径（见下文） | `config/models.yaml` |
| `CONNECT_TIMEOUT` | 连接超时（秒） | 5 |
| `NON_STREAM_TIMEOUT` | 非流式总超时（秒） | 300 |
| `STREAM_IDLE_TIMEOUT` | 流式相邻两块之间的空闲超时（秒） | 60 |
| `QUOTA_EXHAUSTED_PATTERNS` | 识别"上游配额耗尽"429 的关键词（JSON 数组，不区分大小写） | `["Quota Exceeded"]` |
| `FORBIDDEN_QUOTA_PATTERNS` | 403 中表示"额度用完 / 未订购"的关键词（JSON 数组） | `["免费额度已用完", "暂未订购"]` |
| `LOG_UPSTREAM_ERROR_BODY_MAX_CHARS` | 日志中上游错误体（脱敏后）的最大长度 | 2000 |
| `GATE_DEFAULT_CONCURRENCY` | 每个"上游账号 + 模型"的并发闸门（上游上限 40） | 32 |
| `QUEUE_TIMEOUT_SECONDS` | 排队超时，超时返回 429 `server_busy` | 30 |
| `SERVER_BUSY_RETRY_AFTER_SECONDS` | `server_busy` 的 `Retry-After` | 5 |
| `LAST_USED_UPDATE_INTERVAL_SECONDS` | 每个 Key 的 `last_used_at` 最多多久写一次 | 60 |
| `ALERT_WEBHOOK_URL` | 可选告警 Webhook（企业微信机器人格式），留空即关闭；URL 含令牌，按密钥对待 | 空 |
| `ALERT_DEDUP_SECONDS` | 同一类告警的 Webhook 最短间隔 | 300 |

对外模型在 `config/models.yaml` 中配置：
- `id`：客户在 `model` 里传的值（不区分大小写）；
- `upstream_model`：发给上游的模型名，省略时与 `id` 相同。只有两者不同时，网关才改写请求体的 `model` 字段；
- `upstream_url`：上游地址；
- 可选 `upstream_account`（默认 `default`）、`max_concurrency`（覆盖默认闸门）、`gate_group`（几个模型共用一个闸门）。

> 如果本机设置了 `HTTP(S)_PROXY`，网关访问上游也会走代理（httpx 默认行为）。注意 httpx 不认 `NO_PROXY` 里 `127.*` 这类通配写法。

## 运行

```bash
uv run uvicorn app.main:app --reload                 # 开发
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-server-header
```

只监听本机或内网地址。

## 客户与 Key 管理（gwctl）

没有 HTTP 管理接口，全部通过命令行（读取 `DATABASE_URL`）：

```bash
uv run python scripts/gwctl.py customer create --name "Acme"
uv run python scripts/gwctl.py customer list
uv run python scripts/gwctl.py key issue --customer <customer_id> --name prod \
    --models deepseek-v4.1-flash --rpm 60 --concurrency 5      # 明文 Key 只打印这一次
uv run python scripts/gwctl.py key list [--customer <customer_id>]
uv run python scripts/gwctl.py key update <key_id> --rpm 120 --models deepseek-v4.1-flash
uv run python scripts/gwctl.py key revoke <key_id>             # 立即生效
uv run python scripts/gwctl.py customer disable <customer_id>   # 该客户所有 Key 立即失效
```

- Key 格式为 `gw-` + 32 位 URL 安全随机串。数据库只存 SHA-256 哈希、前 8 位和后 4 位。
- `--models` 用逗号分隔，`*` 表示所有已配置的模型；白名单为空时不允许任何模型。
- 默认限额：每分钟 60 次，并发 5。

## 调用示例

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="<API_KEY>")  # gwctl 签发的 Key

resp = client.chat.completions.create(
    model="deepseek-v4.1-flash",
    messages=[{"role": "user", "content": "你好"}],
)

for chunk in client.chat.completions.create(
    model="deepseek-v4.1-flash",
    messages=[{"role": "user", "content": "你好"}],
    stream=True,
):
    print(chunk.choices[0].delta.content or "", end="")
```

```bash
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer <API_KEY>" -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"你好"}],"stream":true}'
```

接口：

- `POST /v1/chat/completions`：透传，支持 `stream: true/false`；请求头 `enableReasoningContent` 白名单透传。
- `GET /v1/models`：列出当前 Key 可用的模型。
- `GET /healthz`：健康检查，无需鉴权。

每个响应都带网关自己的 `x-request-id`，排查问题时用它在日志中检索。

## 准入与限流

每个请求依次经过下面几步，任何一步不通过都不会转发给上游：

| 检查 | 不通过时 |
|---|---|
| Key 有效（未吊销、客户未停用），每次查库，不缓存 | 401 `invalid_api_key`（无效、吊销、缺失一律相同） |
| 模型已配置 | 404 `model_not_found` |
| 模型在该 Key 的白名单内 | 403 `model_not_allowed` |
| 该 Key 每分钟请求数（滑动窗口） | 429 `rate_limit_exceeded`，带 `Retry-After` |
| 该 Key 同时进行中的请求数 | 429 `concurrency_limit_exceeded` |
| 上游并发闸门（每个"上游账号 + 模型"）：满了就排队，按客户轮流取，同一客户内先进先出 | 排队超时：429 `server_busy`，带 `Retry-After` |

- 排过队的请求在转发前会再查一次 Key，期间被吊销的请求返回 401。
- 闸门槽位在任何情况下都会释放：正常结束、流式结束、客户端断开（包括排队中断开）、上游出错、超时、异常。
- 上游自己返回 429（普通限流）时，对外为 429 `upstream_rate_limited`。
- 当前限流与闸门是单实例内存实现，多实例时需要换成 Redis 实现（阶段 9）。

## 行为摘要

- 请求体按原始字节转发，不改写；客户端的 `Authorization` 被替换为上游 Key。
- 成功响应原样返回（含上游扩展字段 `sla_metrics`、`u_trace_id`、`reasoning_content` 等）；流式逐块转发，不缓冲。
- 只回传 `Content-Type`（流式另加 `Cache-Control: no-cache`、`X-Accel-Buffering: no`）与 `x-request-id`，上游响应头一律不回传。
- 错误统一为 OpenAI 风格 `{"error":{"message","type","code"}}`，文案是我方措辞：

  | 上游 | 对外 |
  |---|---|
  | 400 / 404 / 405 | 原状态码 |
  | 400 且 `code=model_not_found`（我方模型配置问题） | 503（日志 ERROR，`tag=upstream_config_error`） |
  | 401 | 503（日志 ERROR，`tag=upstream_account_issue`） |
  | 403 含"免费额度已用完"或"暂未订购" | 503（日志 ERROR，`tag=upstream_quota_exhausted`） |
  | 403 其他 | 503（日志 ERROR，`tag=upstream_account_issue`） |
  | 429 限流 | 429 `rate_limit_error` |
  | 429 配额耗尽（按 `QUOTA_EXHAUSTED_PATTERNS` 识别） | 503（日志 ERROR，`tag=upstream_quota_exhausted`） |
  | 502 / 503 / 504 | 原状态码 |
  | 500 及其他非预期状态 | 502 |
  | 连接失败 / 超时 | 502 / 504 |

- 对外错误消息中形如 `(request_id: …)` 的片段一律去除。
- 流式已开始输出后上游出错、空闲超时或没有发 `[DONE]` 就结束：补发一条 `data: {"error":{...}}` 事件和 `data: [DONE]`，然后结束，并记日志。
- 上游账号问题（`upstream_account_issue`、`upstream_quota_exhausted`）和配置问题（`upstream_config_error`）：记 ERROR 日志；若配置了 `ALERT_WEBHOOK_URL`，另在后台推送企业微信消息（同一类 5 分钟内最多一次）。
- 客户端断开：取消上游请求，日志记 `client_disconnected` 及断开时最后一块的累计 usage。

## 日志

每个请求一行 JSON（logger `gateway.access`，事件 `chat_completion`），字段：`request_id`、`customer_id`、`key_id`、`queue_wait_ms`、`gate_outcome`（`passed` / `queued` / `timeout`，未到闸门为 null）、`upstream_request_id`（`x-modelverse-request-id`，其次 `x-request-id`）、`upstream_header_request_id`（原始 `x-request-id`）、`upstream_body_id`（响应体 `id`）、`requested_model`、`upstream_model`（实际发给上游的模型名）、`upstream_model_reported`（响应里的 `model`）、`response_model`、`stream`、`status`、`upstream_status`、`latency_ms`、`ttfb_ms`、`finish_reason`、`usage`（`prompt_tokens` / `completion_tokens` / `reasoning_tokens` / `cached_tokens` / `total_tokens`）、`outcome`、`error`、`tag`，上游出错时另有 `upstream_error_format`、`upstream_error_code`、`upstream_error_body`（脱敏、截断）。

- usage 仅供观测，不入账。流式取**最后一个带 usage 的块**，**不累加**。上游有两种形态：每块都带累计 usage，或者只有最后一块（`choices: []`）带 usage。
- `cached_tokens`：先取 `prompt_cache_hit_tokens`，其次 `prompt_tokens_details.cached_tokens`，都没有记 0。
- 不记录任何 Key、提示词或模型输出。

## 测试与检查

```bash
uv run pytest            # 全部使用 tests/fake_upstream，不会调用真实上游；数据库默认用临时 SQLite
uv run ruff check .
uv run ruff format .

# 在真实 PostgreSQL 上跑（推荐；会删除并重建 URL 中指定的那个库）：
docker compose up -d
TEST_DATABASE_URL=postgresql+asyncpg://gateway:gateway-dev@127.0.0.1:55432/gateway_test uv run pytest
```

真实上游联调用例（`@pytest.mark.live`）默认跳过，人工运行：

```bash
RUN_LIVE_TESTS=1 UPSTREAM_API_KEY=<API_KEY> uv run pytest -m live
```

## 上游探测脚本

用于补充 `docs/UPSTREAM_NOTES.md` 中尚未实测的行为（E4a 非法 messages 顺序、E4b 各类错误体）。会发出约 12 个低成本请求（`max_tokens: 1`）。

```bash
UPSTREAM_API_KEY=<API_KEY> uv run python scripts/probe_upstream.py                 # 输出到终端
UPSTREAM_API_KEY=<API_KEY> uv run python scripts/probe_upstream.py --write-notes   # 写入 UPSTREAM_NOTES 末尾的脚本专用小节
```

脚本不会打印或保存 Key，上游回显的 Key 也会被遮蔽；结果中实测内容与网关推断内容分别标注。

## 目录

```
app/            main.py 入口、config.py 配置、api/ 路由、core/ 代理/鉴权/限流/闸门/告警/错误/usage/日志、
                upstream/ 渠道、db/ 表与迁移
config/         models.yaml 对外模型配置
tests/          fake_upstream/ 假上游、fixtures/ 上游形态夹具（captured/ 为真实抓包回放）、test_*.py
scripts/        probe_upstream.py、gwctl.py
docs/           UPSTREAM_NOTES.md、DECISIONS.md、captures/ 原始抓包
```
