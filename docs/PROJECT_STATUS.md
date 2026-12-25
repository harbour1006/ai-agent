# 河北OPC Token平台｜新会话交接

**当前：[MT-B](../MT-B-TASKS.md) 已获开发授权（含演练模型集合及邀请冲突方案 A），本地候选 `0011`，待负责人验收。** MT-A 已验收提交 `e8c022f`，本批未提交。 D-070 已确认批次安排。先核实本地 `git status -sb` 与 `git log -1 --oneline`，保留已有修改及未跟踪文档；不要假设已推送、业务库已迁移或其他克隆有本地文档。

## 接手顺序

1. 先读 [AGENTS](../AGENTS.md)、[PRD](../PRD.md)、[上游事实](UPSTREAM_NOTES.md)、[MT-0](../MT-0-TASKS.md)、[总体设计](MULTI_TENANT_DESIGN.md)、[迁移规范](MULTI_TENANT_MIGRATION.md)、[MT-A 入口](MT_A_ENTRIES.md)、[MT-B 原文](../MT-B-TASKS.md)。[决策](DECISIONS.md) 按需查 D-052～056、D-063～071，不重复加载历史聊天和完整日志。
2. 本批接手读 [MT-B 入口、迁移与 RLS](MT_B_ENTRIES.md) 和 [README 演练](../README.md)。六项方案及邀请冲突已确认，不重复征询。下一步仅限本批验收、反馈及修复；未经负责人验收不可进入 MT-C+MT-D。未授权提交、推送、部署、业务库操作或真实调用。

## 新旧架构不可混淆

- [PRD v0.3](../PRD.md) 与 D-065～067 定义目标，不是现状。平台管理经营租户，经营租户各自采购、统一定价、向下游企业收款。`customers` 仍是企业，`users` 是操作人，不能直接当成租户。企业内多账号共享资源，企业间余额独立。先前甲乙数据相同已确认是配置问题。
- 8F 已有四角色、管理端 `/admin`、企业 `/console`、受限自助 Key 和企业共享限流。模型、价格与实际调用仍仅支持经核验的自营；管理身份已分域。MT-A 已新增 `/platform`，独立平台身份只看批准汇总，自营另设租户管理员，不自动提升旧 `super_admin`。用户名和邮箱全局唯一，一个账号一个工作区。
- [MT-A 任务](../MT-A-TASKS.md) 只含主体、身份、企业锚点、邀请恢复、盘点与过渡封锁。六项建议及 D-068 方案 A 已确认，新增 `0010`。启用身份不等于开放经营。当前只支持日账文件自动比对，不支持在线拉取；充值仅隔离模拟。

## MT-A 已验收基线（2026-12-25，`e8c022f`，非本轮重跑）

- `app/api/platform.py`、`app/core/tenancy.py`、`scripts/identity.py`、`frontend/src/Platform.tsx`。首管链接和独立本机码分离（D-068）。平台、租户、企业工作区分离；MT-A 时外部租户仅开放身份和人员管理。只有本机核验的自营副本可保留旧经营入口。参见 [入口盘点与恢复](MT_A_ENTRIES.md)、[手动步骤](../README.md)。
- `scripts/mt_preflight.py` 及 `mt_apply.py` 仅用于停写的获批 `0009` 本机副本。预检零业务写入；演练合成双企业旧库、22 表原字段核对、旧链接撤销、重复应用、独立备份还原、故障回滚及非空降级拒绝。未操作业务库。原暂停前支付测试曾因配置顺序尝试默认连接；本轮始终显式使用内存库兜底和独立测试库，禁止复用 `.env` 业务连接。
- 独立本机 PostgreSQL 16 全量连续三轮各 **574 通过、1 跳过**（仅 live），退出码 0；另跑三轮首邀与登录停用竞争、并发映射和零管理员恢复专项，均通过。Ruff 检查与格式通过。
- SQLite 全量 **559 通过、16 跳过**（15 项 PostgreSQL 专项及 live）；冻结安装、类型、ESLint、生产构建通过。Vitest 并行时曾有会话失效用例超时，最终单 worker **84/84**，Playwright **12/12**（Chromium headless shell 1248，15173/18088）。主包 807.69 kB 仍有体积提示，脱敏截图 `var/preview/mt-a/platform-{1360,390}.png` 不入库。
- 额外本机演练：甲乙各自激活运营和财务，列表分页及跨域搜索隔离；自营停用后在途继续结算、队列返回 401 且零收费解冻；两次已核验的迟到模拟通知仅入账一次。网页新建的自营主体即使配置其 UUID 也不能启用经营。

## MT-B 候选（2026-12-25，未提交）

- `app/core/tenancy.py`、`app/api/auth/sessions.py`、`app/db/repo.py`、`app/db/migrations/versions/0011_enterprise.py`：S 的经营兼容与 A/B 企业管理分离，按工作区及角色限权。受控演练允许同名企业、企业账号、Key、策略、受限自助和显式 CLI。A/B 不能转发、冻结、扣款或访问 S 目录、资金和经营报表。未配置 `MT_B_TENANTS` 默认不开放。`gwctl --tenant <代码>` 仅能选择本机已授权范围；企业和 Key 命令必填。全局唯一账号组合冲突按 D-071 审计及限流。
- `scripts/mt_enterprise.py`：旧 22 表审批和 `0010` 的 23 表审批分开。独立 PostgreSQL 16 合成双企业演练：`pg_dump`/`pg_restore` 到另一空测试库，23 表摘要及风险一致，正负余额、Key、策略原值保持，旧会话和链接撤销，重复应用只返回已有回执（退出 0）。还原库再加入 A/B，S 停用后两轮原结算重放、无主冻结回收、迟到模拟通知仅一次入账，S 原 1,500,000 微元 + 1,000,000 − 474 = 2,499,526，冻结归零，A/B 零余额无流水，全库一致（退出 0）。不代表业务库迁移或外部灾备验收。
- 浏览器演练：平台独立首邀核验后外部企业入口 403；本机加载授权后可开户，移除授权并重载返回 403。桌面/窄屏脱敏截图 `var/preview/mt-b/enterprise-{1360,390}.png` 不入库。RLS 未启用；未按域改造的模型、采购、支付、对账和快照仍限原核验 S，禁止多主体真实经营。

### MT-B 本轮回归记录（2026-12-25）

最终候选在本机数字回环独立 PostgreSQL 16 新建临时集群、专用 `mtb_test` 上串行执行，逐轮重建测试库。默认业务连接显式兜底内存 SQLite，禁用 live、外部告警和真实支付，仅本机假上游及隔离模拟。已关闭该临时实例并移除本轮合成副本，未操作业务库。

| 项目 | 本轮结果 | 退出码 |
|---|---|---|
| PostgreSQL 全量第 1 / 2 / 3 轮 | 每轮 **581 通过、1 跳过**（仅 live），373.75 / 360.50 / 346.05 秒 | 0 / 0 / 0 |
| 临时 SQLite 全量 | **564 通过、18 跳过**（17 项依赖 PostgreSQL 的并发、锁、触发器和迁移检查，另 1 项 live） | 0 |
| Ruff check / format --check、Git 空白检查 | 均通过 | 0 / 0 / 0 |
| pnpm 10.15.1 离线冻结安装 / TypeScript / ESLint | 均通过 | 0 / 0 / 0 |
| Vitest 单 worker / 生产构建 | **92/92**，主包 808.85 kB（gzip 261.22 kB），仍有体积提示 | 0 / 0 |
| Playwright 全量 / 脱敏截图 | **13/13**，含新企业场景；`var/preview/mt-b/{platform,enterprise}-{1360,390}.png` | 0 |

修复历史（不计入最终三轮）：定向 SQLite 先后因独立测试应用未初始化邀请限流器、CLI 兼容参数、合成旧用户缺少非空密码占位失败（各退出 1），分别补齐并复测。开发期 Ruff 行长及导入问题已修复。前期 PostgreSQL 全量 573 通过、2 失败、1 跳过（退出 1）：用量联表起点不明确导致 503、旧首页单测未显式传自营范围；首轮 Playwright 11 通过、2 失败（退出 1）同为用量加载。明确用量联表起点、分页计数共用同一过滤查询，测试补入 S 作用域；专项通过后从零执行最终回归。未放宽历史断言。人工负责人验收、真实环境验证不包含在上述结果中。

## 修改前先定位

- 后端 Python 3.12、uv、FastAPI、异步 httpx、SQLAlchemy、Alembic。入口 `app/main.py`，数据库迁移文件最新 `0011`（不是实际库状态）。`scripts/gwctl.py` 是运营 CLI。
- `MODEL_CONFIG_SOURCE` 默认 `yaml`（兼容旧配置，网页只读）；数据库模式必须先显式导入，切换与回退见 README 8C。`app/core/catalog.py` 负责统一目录、服务器端点校验、初始化和版本，`app/api/admin/catalog.py` 提供角色裁剪的目录与发布操作。不擅自转换实际库。
- 调用路径：`app/core/proxy.py` → `billing.py` 预扣 → `gate.py` → 流式/非流式转发 → `metering.py`、`pricing.py`、`app/db/repo.py` 结算。`app/core/journal.py` 恢复时不得按新价格重算。`margin.py` 报表读历史金额。注意 `gwctl` 模型校验及 `upstream_balance.py` 也有配置依赖。
- 前端 `frontend/`：React 19、TypeScript、Vite、Ant Design 5、TanStack Query、ECharts、pnpm 10.15.1。`src/App.tsx` 路由及权限导航、`api.ts` 请求封装、`ApiKeys.tsx` 模型选择；沿用现有中文界面。`Catalog.tsx`、`CatalogEditor.tsx` 为 8C 页面。启动与首管核验见 README 开头 MT-B，后文 8F 及更早命令仅供历史参考。

- 身份重点：`app/api/auth/`、`app/api/admin/__init__.py`、`app/core/invitations.py`、`app/db/models.py`、`scripts/identity.py`。检查全局最后管理员保护、角色反向判断、登录和邀请范围、旧审计及后台任务，不能只改导航。客户端入口 `app/api/console.py`、`frontend/src/Console.tsx`，企业限额 `app/api/access_policy.py`。
- [迁移规范](MULTI_TENANT_MIGRATION.md) 覆盖 `0009` 的 22 张应用表及库外日志，`0010` 另含 `tenants`。网关启动会重放结算和回收冻结，不可用于只读预检。未确认的经营归属不得默认迁入自营。历史阶段只按需查阅；MT-B 变更还包括 `app/db/admin_queries.py`、`app/core/admin_operations.py`、`app/api/auth/sessions.py` 和 `frontend/src/App.tsx` 中的分域及能力开关。

## 不可破坏的约束

- SSE 只取最后一个带 usage 的块，可能每块累计，也可能仅末尾 `choices: []`；思考与缓存不重复计算。上游断流不收客户费用；客户端断开规则见 D-032。响应改写见 D-034。
- 单价为元/百万 token，最多两位小数；用量金额精确到 8 位小数元，结算逐笔四舍五入一次到微元。预扣向上取整。冻结、扣费、用量、幂等、失败恢复见 D-038～047。审计、账本只追加。
- 闸门默认 32，不能借别名或新建渠道绕过共享上限。上游有两种响应形态，不按返回名 `-1017` 自动调价。日夜成本时段、形态一对账 ID、缓存隔离及断开实际账单仍待确认。
- 网页会话和模型 Key 独立；角色与字段在后端裁剪。上游 Key 仅从环境注入。不要读取、打印或复制 `.env` 的密钥，不把凭据、提示词或输出写入日志、截图和仓库。

## 验证环境

- 隔离回归显式设置 `DATABASE_URL=sqlite+aiosqlite:///:memory:` 兜底、`RUN_LIVE_TESTS=0`、`ALERT_WEBHOOK_URL=''`，不继承业务凭据或真实副本配置。先确认测试环境安全，绝不从应用启动入口做只读预检。
- 根目录：`uv sync`、`uv run ruff check .`、`uv run ruff format --check .`、`uv run pytest -q`。默认临时 SQLite。**测试会删除并重建 TEST_DATABASE_URL 指定的库**，使用前核实是专用本机 `*_test`，不得复用业务库。关闭 live、外部 Webhook，测试只用假上游。
- `frontend/`：`pnpm install --frozen-lockfile`、`pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build`、`pnpm test:e2e`。无全局 pnpm 时用 `npx --yes pnpm@10.15.1`；旧验收用 WSL Chromium headless shell 1248，重查 `CHROMIUM_PATH`；备用 `PORTAL_ALT_PORTS=1` 使用 15174/18089，不接管已有服务。不要提交 `var/` 或构建产物。

## 后续路线

**MT-B → MT-C+MT-D → MT-E+MT-F**。每批建议新会话，独立任务、审核授权、开发、验收和交接；保留全部安全、并发、资金测试，每批独立本机 PostgreSQL 连续三轮全量通过，失败修复后重新计数。SQLite、Ruff、前端完整验证与脱敏手工验收不省略。MT-F 前不开放第二租户实际经营；MT-G 在线拉账、MT-H 真实联调继续延期，8G/8H 另审。
