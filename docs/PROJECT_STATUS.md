# 河北OPC Token平台｜新会话交接

**交接基线：8B 已提交（`6c509c9`），下一步 8C 仍待审核。** 以本地 `git status -sb` 和 `git log -1 --oneline` 为准；不要假设已推送或业务库已迁移。此页是索引，不代替原始要求。

## 接手顺序

1. 阅读根目录 `AGENTS.md`、`PRD.md`、`docs/UPSTREAM_NOTES.md`、当前阶段任务文档，再按需看 `docs/DECISIONS.md` 和 `STAGE-8-TASKS.md`。上游事实以 UPSTREAM_NOTES 为准。无需加载历史聊天或 `original.txt`。
2. 核实工作区已有修改并保留。默认单智能体，中文简报；若负责人明确批准 `STAGE-8C-TASKS.md` 的合并方案并授权开发，则直接按其执行，否则只讨论草稿。不得自动提交、推送、部署或操作业务库。
3. 子阶段交付后更新本页。计划、未验证行为和实际测试结果分开记录。

## 已完成与未完成

| 阶段 | 可复用能力 |
|---|---|
| 1–2 | 单上游 MoMA、OpenAI 兼容对话、虚拟 Key、模型白名单、滑动 RPM、单实例内存并发闸门与公平队列 |
| 3–4 | 两种 usage、响应改写、双价计量、预扣、结算、只追加账本、人工调账 |
| 5 | **仅模拟**充值与订单，独立演示库、假上游、失败结算本地日志重放。未接真实收款、发票、退款 |
| 6 | 暂缓 `/v1/messages`，见 D-048，不阻塞 8C |
| 7 | **离线**导出对账、审计、毛利与上游余额估算；不是实时账单。见 D-049～051 |
| 8A–8B | 网页会话、邀请、四角色、运营首页、客户与 Key 管理、幂等及审计。见 D-052～056 |

后续：8C 模型、渠道与价格 → 8D 资金与订单 → 8E 报表及对账 → 8F 客户自助 → 8G 官网文档 → 8H 集成验收。阶段 9 再做多实例、故障转移等。不得把模拟验收当作公网或真实支付上线许可。

## 修改前先定位

- 后端 Python 3.12、uv、FastAPI、异步 httpx、SQLAlchemy、Alembic。入口 `app/main.py`，数据库迁移文件最新 `0007`（不是实际库状态）。`scripts/gwctl.py` 是运营 CLI。
- 当前模型来源：`app/config.py`、`config/models.yaml`、`config/models.demo.yaml`；检查 `MODELS`、`MODELS_FILE` 和测试注入。8C 必查 `app/upstream/base.py`、`app/api/models.py`、`app/api/admin/{reads,writes}.py`、`app/core/admin_operations.py`，避免模型列表、Key 授权与实际路由使用不同来源。
- 调用路径：`app/core/proxy.py` → `billing.py` 预扣 → `gate.py` → 流式/非流式转发 → `metering.py`、`pricing.py`、`app/db/repo.py` 结算。`app/core/journal.py` 恢复时不得按新价格重算。`margin.py` 报表读历史金额。注意 `gwctl` 模型校验及 `upstream_balance.py` 也有配置依赖。
- 前端 `frontend/`：React 19、TypeScript、Vite、Ant Design 5、TanStack Query、ECharts、pnpm 10.15.1。`src/App.tsx` 路由及权限导航、`api.ts` 请求封装、`ApiKeys.tsx` 模型选择；沿用现有中文界面。启动步骤见 README 阶段 8A/8B。8A 的空模型配置不适合业务演示。

## 不可破坏的约束

- SSE 只取最后一个带 usage 的块，可能每块累计，也可能仅末尾 `choices: []`；思考与缓存不重复计算。上游断流不收客户费用；客户端断开规则见 D-032。响应改写见 D-034。
- 单价为元/百万 token，最多两位小数；用量金额精确到 8 位小数元，结算逐笔四舍五入一次到微元。预扣向上取整。冻结、扣费、用量、幂等、失败恢复见 D-038～047。审计、账本只追加。
- 闸门默认 32，不能借别名或新建渠道绕过共享上限。上游有两种响应形态，不按返回名 `-1017` 自动调价。日夜成本时段、形态一对账 ID、缓存隔离及断开实际账单仍待确认。
- 网页会话和模型 Key 独立；角色与字段在后端裁剪。上游 Key 仅从环境注入。不要读取、打印或复制 `.env` 的密钥，不把凭据、提示词或输出写入日志、截图和仓库。

## 上次验收基线（8B，非本轮重跑）

- PostgreSQL 三轮各 **513 通过、1 跳过**；SQLite **503 通过、11 跳过**；Vitest **33 通过**，Playwright **3 通过**。Ruff、类型、ESLint、构建通过；主包仍有体积提示。数量用于识别丢失测试，不替代新阶段验收。
- 根目录：`uv sync`、`uv run ruff check .`、`uv run ruff format --check .`、`uv run pytest -q`。默认临时 SQLite。**测试会删除并重建 TEST_DATABASE_URL 指定的库**，使用前核实是专用本机 `*_test`，不得复用业务库。关闭 live、外部 Webhook，测试只用假上游。
- `frontend/`：`pnpm install --frozen-lockfile`、`pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build`、`pnpm test:e2e`。无全局 pnpm 时用 `npx --yes pnpm@10.15.1`；浏览器环境与脱敏截图说明见 README。不要提交 `var/` 或构建产物。
