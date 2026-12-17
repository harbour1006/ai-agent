# 阶段 3：计量与计价

> 开始前先读 `PRD.md`、`AGENTS.md`、`docs/UPSTREAM_NOTES.md`、`docs/DECISIONS.md`。阶段 2 已提交（"stage 2 complete"）。本阶段只做下列范围。
> 如本文与 `PRD.md` 冲突，先停下来向负责人说明，不要自行取舍。

## 目标

每个转发给上游的请求都留下一条用量记录并算出金额，可按客户汇总、可与上游明细逐条对账；同时去掉响应体里的上游信息。**本阶段只记账，不做余额、扣费、充值。**

## 范围

做：用量记录表与迁移、价格配置、计价、断开时估算、响应体改写、用量查询命令、对账脚本。

不做：余额与扣费、充值、发票、管理页面、分时段定价、TPM 限速、上游总 RPM 限速（上游默认 300 RPM，另行安排）、`/v1/messages`、多实例。

## 第 0 步：先记录实测结果

把以下内容写入 `docs/UPSTREAM_NOTES.md`（均为 2026-12-17 实测，模型 `deepseek-v4.1-flash`）：

- 响应头 `x-request-id` 等于用量明细的 `requestId`；本次没有 `x-modelverse-request-id`。
- 明细 `inferenceName` 为 `deepseek-v4.1-flash`，响应体 `model` 为 `deepseek-v4.1-flash-1017`。
- `prompt_tokens` 含缓存命中部分；`completion_tokens` 含思考。明细里 `completionTokens` 相同，`thinkTokens` 为 0。
- 缓存：同一长提示第 1 次命中 0，第 2 次命中 1792（共 1830）。
- 流式收到 40 块后主动断开：收到的块没有 `usage`；明细有记录，状态 200，token 全为 0。账单是否扣费**待确认**。
- 缓存隔离维度**待确认**，确认前按"所有客户可能共享缓存"对待。

## 已决定的事项（记入 `docs/DECISIONS.md`）

| 事项 | 决定 |
|---|---|
| 售价（元 / 百万 token） | 输入 2，缓存命中 0.04，输出 8。全天统一价 |
| 计价公式 | ((输入 − 缓存命中) × 2 + 缓存命中 × 0.04 + 输出 × 8) ÷ 1,000,000 |
| 思考 token | 已含在输出里，**不得重复相加** |
| 客户端中途断开（流式） | 取消上游；按估算计费，标记 `estimated` |
| 估算系数 | 中日韩字符每个 0.5 token，其他字符每个 0.25 token，向下取整，写进配置。目的是宁可少算 |
| 估算范围 | 输入按请求里的文本估算，按未命中价；输出按已转发的 `content`、`reasoning_content`、工具调用参数估算 |
| 上游出错或中途断流 | 不向客户收费，记录留作对账 |
| 上游返回错误状态、排队超时、未转发 | 金额 0 |
| 非流式请求客户端断开 | 客户没收到内容，金额 0，标记待对账 |
| 正常结束但没有 `usage` | 按估算计费，标记 `estimated`，记 ERROR |
| 金额类型 | `NUMERIC` / `Decimal`，禁止浮点数 |

## 数据表

`usage_records`：`id`、`request_id`（唯一）、`upstream_request_id`、`customer_id`、`key_id`、`model`、`stream`、`started_at`（UTC）、`finished_at`、`outcome`、`prompt_tokens`、`cached_tokens`、`completion_tokens`、`reasoning_tokens`、`usage_source`（`upstream` / `estimated` / `none`）、`price_input`、`price_cached`、`price_output`、`amount`、`needs_reconcile`。

- 单价随记录保存，改价不影响历史记录。
- `upstream_request_id` 取上游原始 `x-request-id`（日志字段 `upstream_header_request_id`）。
- 不保存提示词和模型输出。

## 任务拆分

**T3.1 价格配置**：在 `config/models.yaml` 为每个模型增加三项单价。缺少单价时启动失败。

**T3.2 计价**：纯函数，输入 token 数和单价，返回 `Decimal`。缓存命中大于输入时按输入截断并记 ERROR。

**T3.3 记录写入**：每个进入转发流程的请求写且只写一条。正常结束、流式结束、客户端断开、上游错误、超时、异常都要覆盖；断开时的写入不能被任务取消打断。写库失败不影响响应，记 ERROR（带全部计费字段）并告警。

**T3.4 估算器**：流式过程中只累计字符数，不缓存文本。

**T3.5 响应改写**（非流式和流式每一块，含错误事件）：
- `id` 改为网关生成的 `chatcmpl-<request_id>`；
- `model` 改为客户请求的模型名；
- 删除 `u_trace_id`、`sla_metrics`、`system_fingerprint`；
- 其他字段不变，保持逐块转发、不缓冲。解析不了的数据块不原样放行，按流式出错处理。
- 日志仍记录上游原始 `id` 和 `model`。
- 这改变了阶段 1 的"原样转发"，记入 `DECISIONS.md`。

**T3.6 查询命令**：`gwctl usage summary --customer <id> --from <日期> --to <日期>`，输出请求数、各类 token、金额、估算笔数。日期按北京时间理解。

**T3.7 对账脚本**：`scripts/reconcile.py <明细.json>`。输入为负责人从 API Explorer 导出的用量明细返回体（不处理 AK/SK）。按 `requestId` 匹配，列出：两边 token 不一致的、只有一边有的、估算记录。时间统一换算后再比较。

## 必须有的测试

- 计价：用实测数据（输入 1830、命中 1792、输出 30）得到 `0.00038768`
- 思考 token 没有被重复计费
- 流式取最后一个 `usage`，不累加
- 断开、超时、上游错误、排队超时、异常：各写且只写一条，金额符合上表
- 断开 100 次后记录数正确，闸门槽位无泄漏
- 响应中不出现上游 `id`、模型名后缀、`u_trace_id`、`sla_metrics`、`system_fingerprint`
- 写库失败时响应仍正常返回，且有 ERROR 日志
- 官方 OpenAI SDK 能解析改写后的流式与非流式响应

## 验收标准

- [ ] 真实上游调用后，`usage_records` 的 token 与上游明细一致（人工验证一次）
- [ ] 所有测试与 `uv run ruff check .` 通过，迁移可在 PostgreSQL 上执行
- [ ] 日志和数据库里没有密钥、提示词或模型输出
- [ ] README、`DECISIONS.md`、`UPSTREAM_NOTES.md` 已更新

## 完成后汇报

已完成与未完成事项；与 PRD 不一致之处；估算值与上游明细的偏差（如有样本）；下一阶段前需要负责人决定的事项。
