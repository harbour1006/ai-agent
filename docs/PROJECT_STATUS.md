# 河北OPC Token平台｜新会话交接

**交接基线：8F 已提交 `81a7916`，仍为单经营主体。MT-0 文档基线 `9760357`；[MT-A 任务](../MT-A-TASKS.md) 自动化验收通过，工作区未提交，待负责人人工验收。** 以本地 `git status -sb` 和 `git log -1 --oneline` 为准；不要假设已推送或业务库已迁移。此页是索引，不代替原始要求。

## 接手顺序

1. 阅读根目录 `AGENTS.md`、`PRD.md`、`docs/UPSTREAM_NOTES.md`、当前阶段任务文档，再按需看 `docs/DECISIONS.md` 和 `STAGE-8-TASKS.md`。上游事实以 UPSTREAM_NOTES 为准。无需加载历史聊天或 `original.txt`。
2. 核实工作区已有修改并保留。默认单智能体，中文简报；当前先读 [MT-0 任务](../MT-0-TASKS.md) 和 [多租户总体设计](MULTI_TENANT_DESIGN.md)，再读 [迁移规范](MULTI_TENANT_MIGRATION.md) 和 [MT-A 任务](../MT-A-TASKS.md)，当前授权限 MT-A 开发与隔离测试。不得自动提交、推送、部署或操作业务库。
3. 子阶段交付后更新本页。计划、未验证行为和实际测试结果分开记录。

## 新旧架构不可混淆

- [PRD v0.3](../PRD.md) 与 D-065～067 定义目标，不是现状。平台管理经营租户，经营租户各自采购、统一定价、向下游企业收款。`customers` 仍是企业，`users` 是操作人，不能直接当成租户。企业内多账号共享资源，企业间余额独立。先前甲乙数据相同已确认是配置问题。
- 8F 已有四角色、管理端 `/admin`、企业 `/console`、受限自助 Key 和企业共享限流。当前模型、价格及管理身份仍属单经营主体。目标新增 `/platform`，独立平台身份只看批准汇总，自营另设租户管理员，不自动提升旧 `super_admin`。用户名和邮箱全局唯一，一个账号一个工作区。
- [MT-A 任务](../MT-A-TASKS.md) 只含主体、身份、企业锚点、邀请恢复、盘点与过渡封锁。六项建议及 D-068 方案 A 已确认，新增 `0010`。启用身份不等于开放经营。当前只支持日账文件自动比对，不支持在线拉取；充值仅隔离模拟。

## MT-A 验证与交接（2026-12-25，未提交）

- `app/api/platform.py`、`app/core/tenancy.py`、`scripts/identity.py`、`frontend/src/Platform.tsx`。首管链接和独立本机码分离（D-068）。平台、租户、企业工作区分离；外部租户仅开放身份和人员管理。只有本机核验的自营副本可保留旧经营入口。参见 [入口盘点与恢复](MT_A_ENTRIES.md)、[手动步骤](../README.md)。
- `scripts/mt_preflight.py` 及 `mt_apply.py` 仅用于停写的获批 `0009` 本机副本。预检零业务写入；演练合成双企业旧库、22 表原字段核对、旧链接撤销、重复应用、独立备份还原、故障回滚及非空降级拒绝。未操作业务库。原暂停前支付测试曾因配置顺序尝试默认连接；本轮始终显式使用内存库兜底和独立测试库，禁止复用 `.env` 业务连接。
- 独立本机 PostgreSQL 16 全量连续三轮各 **574 通过、1 跳过**（仅 live），退出码 0；另跑三轮首邀与登录停用竞争、并发映射和零管理员恢复专项，均通过。Ruff 检查与格式通过。
- SQLite 全量 **559 通过、16 跳过**（15 项 PostgreSQL 专项及 live）；冻结安装、类型、ESLint、生产构建通过。Vitest 并行时曾有会话失效用例超时，最终单 worker **84/84**，Playwright **12/12**（Chromium headless shell 1248，15173/18088）。主包 807.69 kB 仍有体积提示，脱敏截图 `var/preview/mt-a/platform-{1360,390}.png` 不入库。
- 额外本机演练：甲乙各自激活运营和财务，列表分页及跨域搜索隔离；自营停用后在途继续结算、队列返回 401 且零收费解冻；两次已核验的迟到模拟通知仅入账一次。网页新建的自营主体即使配置其 UUID 也不能启用经营。
- 负责人验收后再单独审核 MT-B；需解决经营表复合归属、旧无域历史与多主体映射，未完成前不得按旧库经营。MT-G、MT-H 不自动启动。

## 修改前先定位

- 后端 Python 3.12、uv、FastAPI、异步 httpx、SQLAlchemy、Alembic。入口 `app/main.py`，数据库迁移文件最新 `0010`（不是实际库状态）。`scripts/gwctl.py` 是运营 CLI。
- `MODEL_CONFIG_SOURCE` 默认 `yaml`（兼容旧配置，网页只读）；数据库模式必须先显式导入，切换与回退见 README 8C。`app/core/catalog.py` 负责统一目录、服务器端点校验、初始化和版本，`app/api/admin/catalog.py` 提供角色裁剪的目录与发布操作。不擅自转换实际库。
- 调用路径：`app/core/proxy.py` → `billing.py` 预扣 → `gate.py` → 流式/非流式转发 → `metering.py`、`pricing.py`、`app/db/repo.py` 结算。`app/core/journal.py` 恢复时不得按新价格重算。`margin.py` 报表读历史金额。注意 `gwctl` 模型校验及 `upstream_balance.py` 也有配置依赖。
- 前端 `frontend/`：React 19、TypeScript、Vite、Ant Design 5、TanStack Query、ECharts、pnpm 10.15.1。`src/App.tsx` 路由及权限导航、`api.ts` 请求封装、`ApiKeys.tsx` 模型选择；沿用现有中文界面。`Catalog.tsx`、`CatalogEditor.tsx` 为 8C 页面。启动与首管核验见 README 开头 MT-A，后文 8F 及更早命令仅供历史参考。

- 身份重点：`app/api/auth/`、`app/api/admin/__init__.py`、`app/core/invitations.py`、`app/db/models.py`、`scripts/identity.py`。检查全局最后管理员保护、角色反向判断、登录和邀请范围、旧审计及后台任务，不能只改导航。客户端入口 `app/api/console.py`、`frontend/src/Console.tsx`，企业限额 `app/api/access_policy.py`。
- [迁移规范](MULTI_TENANT_MIGRATION.md) 覆盖 22 张表及库外日志。网关启动会重放结算和回收冻结，不可用于只读预检。未确认的经营归属不得默认迁入自营。历史阶段只按需查阅；MT-A 核对 D-052～056、D-063～069。

## 不可破坏的约束

- SSE 只取最后一个带 usage 的块，可能每块累计，也可能仅末尾 `choices: []`；思考与缓存不重复计算。上游断流不收客户费用；客户端断开规则见 D-032。响应改写见 D-034。
- 单价为元/百万 token，最多两位小数；用量金额精确到 8 位小数元，结算逐笔四舍五入一次到微元。预扣向上取整。冻结、扣费、用量、幂等、失败恢复见 D-038～047。审计、账本只追加。
- 闸门默认 32，不能借别名或新建渠道绕过共享上限。上游有两种响应形态，不按返回名 `-1017` 自动调价。日夜成本时段、形态一对账 ID、缓存隔离及断开实际账单仍待确认。
- 网页会话和模型 Key 独立；角色与字段在后端裁剪。上游 Key 仅从环境注入。不要读取、打印或复制 `.env` 的密钥，不把凭据、提示词或输出写入日志、截图和仓库。

## 8F 已验证基线（`81a7916`，非本轮重跑）

- PostgreSQL 16 连续三轮各 **557 通过、1 跳过**（live）；SQLite **543 通过、15 跳过**；Vitest **77/77**、Playwright **11/11**；Ruff、类型、ESLint、构建通过。Vite 主入口约 805 kB 有体积提示。双企业隔离通过不代表多租户验收。
- 历史风险：资金回滚/负余额确认曾偶发失败，复跑未复现。读取请求体断连已按 499 处理；200 并发测试通过同步真实预扣覆盖余额不足。不得放宽并发和金额断言。
- 根目录：`uv sync`、`uv run ruff check .`、`uv run ruff format --check .`、`uv run pytest -q`。默认临时 SQLite。**测试会删除并重建 TEST_DATABASE_URL 指定的库**，使用前核实是专用本机 `*_test`，不得复用业务库。关闭 live、外部 Webhook，测试只用假上游。
- `frontend/`：`pnpm install --frozen-lockfile`、`pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build`、`pnpm test:e2e`。无全局 pnpm 时用 `npx --yes pnpm@10.15.1`；旧验收用 WSL Chromium headless shell 1248，重查 `CHROMIUM_PATH`；备用 `PORTAL_ALT_PORTS=1` 使用 15174/18089，不接管已有服务。不要提交 `var/` 或构建产物。

## 后续路线

后续建议：MT-A 身份 → MT-B 数据隔离 → MT-C 独立采购 → MT-D 定价路由 → MT-E 资金订单 → MT-F 报表、离线对账与隔离验收 → 另审 8G 官网文档、8H 集成验收。MT-G 在线自动对账、MT-H 真实上游联调与验收分别延期，不自动启动。阶段 9 再做多实例、故障转移等。不得把模拟验收当作公网或真实支付上线许可。
