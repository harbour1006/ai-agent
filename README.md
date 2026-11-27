# 模型网关（阶段 1：最小代理）

OpenAI 兼容的透传代理：客户端只需修改 `base_url` 与 `api_key`，即可通过本网关调用 MoMA 上的 DeepSeek 模型（流式 / 非流式）。需求见 `PRD.md`，阶段范围见 `STAGE-1-TASKS.md`，上游事实见 `docs/UPSTREAM_NOTES.md`，决策记录见 `docs/DECISIONS.md`。

> **阶段 1 不得公网部署。** 临时静态网关 Key 仅用于本地或内网开发，阶段 2 由虚拟 Key 取代。

## 环境准备

需要 Python 3.12 与 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync
cp .env.example .env   # 然后在 .env 中填入真实的 UPSTREAM_API_KEY 与自定的 GATEWAY_API_KEY
```

所有配置均来自环境变量（或 `.env`），说明见 `.env.example`：

| 变量 | 说明 | 默认 |
|---|---|---|
| `UPSTREAM_API_KEY` | 上游 MoMA Key，必填 | — |
| `GATEWAY_API_KEY` | 临时网关 Key，必填 | — |
| `MODELS_FILE` | 模型配置文件路径（见下文） | `config/models.yaml` |
| `CONNECT_TIMEOUT` | 连接超时（秒） | 5 |
| `NON_STREAM_TIMEOUT` | 非流式总超时（秒） | 300 |
| `STREAM_IDLE_TIMEOUT` | 流式相邻两块之间的空闲超时（秒） | 60 |
| `QUOTA_EXHAUSTED_PATTERNS` | 识别"上游配额耗尽"429 的关键词（JSON 数组，不区分大小写） | `["Quota Exceeded"]` |
| `FORBIDDEN_QUOTA_PATTERNS` | 403 中表示"额度用完 / 未订购"的关键词（JSON 数组） | `["免费额度已用完", "暂未订购"]` |
| `LOG_UPSTREAM_ERROR_BODY_MAX_CHARS` | 日志中上游错误体（脱敏后）的最大长度 | 2000 |

对外模型在 `config/models.yaml` 中配置：`id` 是客户在 `model` 里传的值（不区分大小写）；`upstream_model` 是发给上游的模型名，省略时与 `id` 相同；`upstream_url` 是上游地址。只有两者不同时，网关才改写请求体的 `model` 字段。

> 如果本机设置了 `HTTP(S)_PROXY`，网关访问上游也会走代理（httpx 默认行为）。注意 httpx 不认 `NO_PROXY` 里 `127.*` 这类通配写法。

## 运行

```bash
uv run uvicorn app.main:app --reload                 # 开发
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-server-header
```

只监听本机或内网地址。

## 调用示例

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="<API_KEY>")  # GATEWAY_API_KEY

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
- `GET /healthz`：健康检查，无需鉴权。

每个响应都带网关自己的 `x-request-id`，排查问题时用它在日志中检索。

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
- 流式已开始输出后上游出错或空闲超时：结束该流（不补 `[DONE]`），记日志。
- 客户端断开：取消上游请求，日志记 `client_disconnected` 及断开时最后一块的累计 usage。

## 日志

每个请求一行 JSON（logger `gateway.access`，事件 `chat_completion`），字段：`request_id`、`upstream_request_id`（`x-modelverse-request-id`，其次 `x-request-id`）、`upstream_header_request_id`（原始 `x-request-id`）、`upstream_body_id`（响应体 `id`）、`requested_model`、`upstream_model`（实际发给上游的模型名）、`upstream_model_reported`（响应里的 `model`）、`response_model`、`stream`、`status`、`upstream_status`、`latency_ms`、`ttfb_ms`、`finish_reason`、`usage`（`prompt_tokens` / `completion_tokens` / `reasoning_tokens` / `cached_tokens` / `total_tokens`）、`outcome`、`error`、`tag`，上游出错时另有 `upstream_error_format`、`upstream_error_code`、`upstream_error_body`（脱敏、截断）。

- usage 仅供观测，不入账。流式取**最后一个带 usage 的块**，**不累加**。上游有两种形态：每块都带累计 usage，或者只有最后一块（`choices: []`）带 usage。
- `cached_tokens`：先取 `prompt_cache_hit_tokens`，其次 `prompt_tokens_details.cached_tokens`，都没有记 0。
- 不记录任何 Key、提示词或模型输出。

## 测试与检查

```bash
uv run pytest            # 全部使用 tests/fake_upstream，不会调用真实上游
uv run ruff check .
uv run ruff format .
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
app/            main.py 入口、config.py 配置、api/ 路由、core/ 代理/错误/usage/日志、upstream/ 渠道
config/         models.yaml 对外模型配置
tests/          fake_upstream/ 假上游、fixtures/ 上游形态夹具（captured/ 为真实抓包回放）、test_*.py
scripts/        probe_upstream.py
docs/           UPSTREAM_NOTES.md、DECISIONS.md、captures/ 原始抓包
```
