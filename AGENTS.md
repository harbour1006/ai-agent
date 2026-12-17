# AGENTS.md

本文件给开发智能体阅读。开始任何工作前，先读 `PRD.md`、`docs/UPSTREAM_NOTES.md` 和当前阶段的任务文档（如 `STAGE-1-TASKS.md`）。

## 项目简介

一个对外提供的模型 API 网关：客户用虚拟 Key 调用，网关转发到上游（中国移动 MoMA 按量 API），按实际 usage 计量计费，客户预付充值。详见 `PRD.md`。

## 技术栈（默认假设，变更须记录到 docs/DECISIONS.md）

- Python 3.12，FastAPI，httpx（异步），pydantic-settings
- 数据库（阶段 2 起）：PostgreSQL，SQLAlchemy 2.x + Alembic
- 缓存 / 限速（阶段 2 起）：Redis
- 依赖管理：uv；代码检查：ruff；测试：pytest + pytest-asyncio
- 后台前端（阶段 8）：React + TypeScript
- 部署：Docker / Docker Compose

## 目录结构（约定）

```
app/
  main.py            # FastAPI 入口
  config.py          # 配置（pydantic-settings，读环境变量）
  api/               # 路由（对外接口、后续的管理接口）
  core/              # 代理、计量、计价、账本等核心逻辑
  upstream/          # 上游渠道抽象与 MoMA 实现（模型到上游地址的映射走配置）
  db/                # 模型与迁移（阶段 2 起）
tests/
  fake_upstream/     # 假上游服务，测试专用，必须贴合真实形态
  fixtures/          # 来自 UPSTREAM_NOTES 的真实响应形态夹具
scripts/
  probe_upstream.py  # 手动探测真实上游，默认不在测试中运行
docs/
  DECISIONS.md       # 决策与假设记录
  UPSTREAM_NOTES.md  # 上游事实（唯一来源）
```

## 常用命令（脚手架创建后保持一致）

```
uv sync                 # 安装依赖
uv run uvicorn app.main:app --reload   # 本地运行
uv run pytest           # 运行测试
uv run ruff check .     # 代码检查
uv run ruff format .    # 格式化
```

## 工作方式

1. 先读 `PRD.md`、`docs/UPSTREAM_NOTES.md` 与当前阶段文档，再用你自己的话给出实现计划，等待确认后再写代码。
2. 一次只做当前阶段；阶段文档之外的功能不要做，发现需要时写进 `docs/DECISIONS.md` 并提问。
3. 遇到标注"[待确认]"的内容，不要猜，提问；或按 PRD 第 13 节的默认处理并记录。
4. 每完成一个任务：先运行测试和 ruff，再汇报改动与结果。
5. 上游行为以 `docs/UPSTREAM_NOTES.md` 为准；没有记录就写探测脚本或提问，不要凭经验假设（尤其不要套用 OpenAI 官方的行为）。

## 编码红线（违反视为缺陷）

- **流式 usage**：上游每个数据块都带**累计** usage。只能取**最后一块**，**严禁累加**各块 usage。必须有测试覆盖。
- **金额**：只用整数微元或 `Decimal`，严禁 float。每条明细只取整一次，规则见 `PRD.md` 第 7 节。
- **账本**：只追加，不修改、不删除；修正用冲正记录。
- **幂等**：同一内部请求 ID 只能入账一次；支付回调必须幂等。
- **并发**：额度 / 余额的扣减必须原子化（数据库事务或原子操作），并写并发测试。
- **上游并发闸门**：每个上游账号加模型的并发不得超过配置上限（默认 32）。
- **密钥**：任何 Key 不得写入代码、日志、测试快照、文档。示例一律使用 `<API_KEY>`。上游 Key 与上游用量接口凭据只从环境变量读取。
- **日志**：默认不记录提示词和模型输出明文；必须脱敏 `Authorization` 等敏感头。
- **上游信息不外泄**：不得把上游内部响应头（`x-modelverse-request-id`、`x-trace-id`、`x-envoy-*`、`req-*`、`resp-*` 等）或上游错误里的订购地址、内部提示返回给客户。上游请求 ID 只写账本和日志。
- **错误统一**：所有对外错误都转换为 OpenAI 风格；上游 401 / 403 / 配额耗尽属于我方账号问题，对外返回 503 并告警。规则见 `PRD.md` 第 8 节。
- **流式**：不得缓冲整个流再返回，按事件逐个转发。阶段 3 起响应按 `docs/DECISIONS.md` D-034 改写（`id`、`model`，删除上游自带字段），其余内容保持与上游一致；解析不了的数据块不得原样放行，按流式出错处理。
- **重试**：只能在尚未向客户端输出内容时重试；已开始流式输出不得重试。
- **时间**：统一使用 UTC 存储；价格分时按 Asia/Shanghai 判断。
- **透传原则**：请求体在不必要时不改写（包括模型 ID、messages）；唯一的例外是客户没传 `max_tokens` 时按 D-039 注入，其余字节不变。响应体只做 D-034 规定的改写，不做其他改动。

## 测试约定

- 测试一律使用 `tests/fake_upstream`，**不得调用真实 MoMA**。
- 假上游和夹具必须贴合 `docs/UPSTREAM_NOTES.md` 里的真实形态：每块带累计 usage、真实响应头、三种错误格式、思考内容在 `reasoning_content`。不得自行发明与实测不符的形态。
- 真实联调用例用 `@pytest.mark.live` 标记，默认跳过；需要人工提供环境变量后才运行。
- 计量与计价相关代码必须有边界用例（零 token、超大 token、缓存 token、缺失 usage、流中断、日夜分界）。

## 上游接口约定

详见 `docs/UPSTREAM_NOTES.md`，不在本文件重复。要点：
- 已实测：流式与非流式的 usage 形态、响应头与请求 ID。
- 文档声明、尚未验证：错误体真实内容、缓存字段、限流统计维度。
- `/v1/messages` 的接口文档尚未提供，阶段 6 之前不要实现。

## 完成标准（Definition of Done）

- 阶段文档中的验收标准全部满足
- `uv run pytest` 与 `uv run ruff check .` 全部通过
- 没有遗留的密钥、调试输出、临时文件
- 新增的假设或决策已记录到 `docs/DECISIONS.md`
- 汇报中列出：做了什么、没做什么、发现的问题与待确认事项
