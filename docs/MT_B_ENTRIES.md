# MT-B 入口、归属与副本演练（0011）

范围：[任务](../MT-B-TASKS.md) §2～4、D-071。仅隔离演练；[启动与手验](../README.md)、[回归记录](PROJECT_STATUS.md)。S = 本机进程显式绑定且已核验的自营副本，A/B = 已启用、完成首邀且本机演练集合点名的外部租户。未点名时保留 MT-A 人员管理，不开放企业管理。`enterprise_open` 不意味着 `business_open`。仅后者能用旧经营路径。无平台代登录、无用户选租户。

## 入口清单

`app/core/tenancy.py` 解析本机副本、主体和授权；`app/api/auth/sessions.py` 按 FastAPI 路由模板列举例外，不按路径前缀放行子资源。会话读时重验，写时在事务内检查会话、Origin、CSRF、角色和对象；角色不符 403、域外对象与不存在 404、无效会话或 Key 401、参数错误 400、修订/幂等冲突 409。拒绝传入经营 `tenant_id`，不使用 Host 或租户请求头授权。列表先限制范围，再联表、筛选、分页、计算总数。下列 `admin`、`console`、`auth`、`platform` 均位于 `/api`；测试文件在 `tests/`。

| 入口（含子路由及写操作） | 可信范围、操作与拒绝 | 主要实现及测试 |
|---|---|---|
| `/healthz`、`auth/csrf`、`auth/login` | 匿名；账号登录后重新取租户、角色和企业状态，登录失败不区分原因 | `auth/`、`test_web_auth` |
| `auth/me`、退出、改密、三个 `workspace` | 账号只进入本工作区。企业名称来自会话；能力仅用于呈现 | `sessions.py`、`test_web_auth`、`test_mt_b` |
| `platform/tenants` 列表、详情、创建、改名、停启、首邀 | 平台身份，仅租户管理、账号/会话/链接影响数；无经营对象。不可从网页设置已核验自营 | `platform.py`、`test_tenants` |
| `auth/activate`、`auth/reset-password` | 受邀目标、用途、链接、租户状态及同域企业；首邀另核本机码，失效统一拒绝 | `invitations.py`、`test_tenants`、`test_web_admin`、`test_mt_b` |
| `admin/users`、`invitations`、重发、撤销、重置、停启 | 租户管理员管本域；运营仅管已开通的本租户企业账号。权限未开时不从人员页读企业。全局登录唯一冲突按 D-071 统一不可用 | `admin/__init__.py`、`test_web_admin`、`test_mt_b` |
| `admin/customers`、详情、创建、停启、`customer-options` | 管理员及运营本域；财务仅列表、详情，A/B 返回 ID、名称、状态和创建时间。创建与零账户、回执、审计同事务。停用撤销本企业会话及未消费链接 | `reads.py`、`writes.py`、`admin_queries.py`、`repo.Management`、`test_admin_operations`、`test_mt_b` |
| `admin/model-options`、`api-keys` 列表、签发、更新、吊销、企业 `access-policy` | 管理员及运营；策略仅管理员修改，财务无权。S 保留原目录和通配规则。A/B 仅授权 ID，禁止通配，无集合不新增授权；不能以另一租户 ID 查询或重放 | `access_policy.py`、`admin_operations.py`、`test_console`、`test_mt_b` |
| `console/key-summary`、`api-keys` 列表/详情/签发/吊销 | 仅会话企业；摘要按策略与演练集合交集展示。自助默认关，管理员、CLI 和同企业成员共用名额。成功重放无明文 | `console.py`、`test_mt_b`、`test_console` |
| `admin/overview`、企业和 Key 的 `/usage`、`catalog` 读写 | 仅 S，角色裁剪；库存、近期企业、有效授权、消费和用量限 S。A/B 不得读取目录或发布 | `overview.py`、`catalog.py`、`test_overview`、`test_catalog` |
| `admin/funds` 及预览、提交、`ledger`、`holds`、`orders`、`payment-callbacks` | 仅 S，写及回调按原财务权限；限定 S 企业，混库隐藏无法关联原订单的通知。A/B 仅开户，不准消费或调账 | `funds.py`、`test_funds`、`test_mt_b` |
| `admin/usage`、`reports/operations`、`audit`、`reconciliation` 批次/上传/复核、`upstream-balances` | 仅 S 的旧业务范围；用量联表按企业与 Key 双校验，审计匹配 `identity_scope`。采购、日账文件、快照仍只服务已验证单主体，不按任意租户 ID 分摊 | `insights.py`、`test_insights`、`test_daily` |
| `console/overview`、`balance`、`models`、`guide`、`usage`、`ledger`、`holds`、`orders` 与模拟下单/收银 | 仅 S 已认证企业本身；A/B 默认拒绝，不以空报表、零余额代替拒绝 | `console.py`、`test_console`、`test_mt_b` |
| `/v1/models`、`chat/completions`、`balance`、`topups` 及订单 | 仅虚拟 Key；用全局唯一摘要、Key 与企业同域、有效 S、策略准入，出队复核。A/B 无转发、预扣和扣款。支付相关路由仅在隔离模拟启用时挂载 | `repo.py`、`test_admission`、`test_billing`、`test_mt_b` |
| `/mock/checkout/*`、`/payments/mock/notify`、`topups.monitor` | 仅隔离模拟。已核验原 S 订单与交易、签名等同验；停用禁新付款，已付款晚到仍幂等收尾，不从浏览器推断租户 | `payments.py`、`test_checkout`、`test_payment_service` |
| 启动重放、定时回收、重试、告警 | 本机 S 原范围；重放校验请求、冻结企业、Key 和历史用量，归属错误保护冻结、日志及告警。清扫查询与释放分别限制 S；不重发、不重定价。A/B 不创建结算、采购告警或调度 | `main.py`、`billing.py`、`test_journal`、`test_mt_b_settlement` |
| `gwctl user`、`mt-preflight`、`mt-apply` | 平台初始化、独立码与恢复仍按 [MT-A](MT_A_ENTRIES.md)，旧工具只认 `0009` 审批契约 | `identity.py`、`test_identity_cli`、`test_mt_preflight` |
| `gwctl --tenant <代码> customer ...`、`key ...` | 目标代码必须显式指定且与本机授权交集非空。CLI 不持网页会话，`--operator` 仅经办声明；共用 `Management`、锁和策略。A/B 不加载 YAML 或 S 目录 | `gwctl.py`、`test_keys`、`test_audit`、`test_mt_b` |
| `gwctl balance/ledger/usage/models/topup/payments/audit/report/upstream/reconcile`、`scripts/reconcile.py` | 只接受已核验 S 的受控命令；对象限定 S，非企业业务表靠唯一 S 业务写源及迁移核验。`balance verify` 只报 S，全库核验仅限隔离测试/预检。停用禁新命令 | `gwctl.py`、`operations.py`、`test_billing`、`test_reports`、`test_payment_report`、`test_daily` |
| `gwctl mt-b-preflight`、`mt-b-apply` | 无默认 URL，独立水位和审批。见下节 | `mt_enterprise.py`、`test_mt_b_migration` |
| 浏览器缓存、草稿、历史导航、慢请求 | `no-store`，按身份和能力重建页面，退出及会话切换隔离旧请求。一次性明文不入 URL 或持久化。客户、Key、控制台按权限查询 | `App.tsx`、`api.ts`、`App.test.tsx`、`frontend/e2e/` |

## 0010 来源的 23 张应用表

`0011` 不创建后续采购或资金业务表。分类是目前保护方式，不是 C～F 已完成的声明。标为 S 专用的历史必须有原审批证据，不能因为只有一组记录就视为 S。库外日志、文件、配置引用和维护窗口额外核验。

| # | 表 | 本批实际保护与下一责任 |
|---|---|---|
| 1 | `tenants` | A 直接锚点；启停、首管与已核验标志分开，B 不变更自营标志 |
| 2 | `customers` | A/B 直接，固定租户，租户及企业 ID 组合唯一；替换插入检查，禁止重绑 |
| 3 | `users` | A/B 直接，角色约束、企业复合外键、账号全局唯一 |
| 4 | `user_sessions` | 继承不可重绑用户；切换撤销，访问重验 |
| 5 | `user_invitations` | 继承目标用户及用途，核对发起域、平台首邀例外；切换撤销未用链接 |
| 6 | `admin_idempotency_records` | 继承不可重绑操作者，新摘要加入租户；本批动作重放复查同域资源，原 S 摘要兼容，不清历史 |
| 7 | `api_keys` | B 非空租户列、同域复合引用、不可重绑、租户前缀索引；摘要全局唯一。D 才接外部调用 |
| 8 | `customer_policies` | B 同上，企业主键不变，未配置不自动创建，不删除限额 |
| 9 | `customer_balances` | 继承企业，A/B 只可为零；非零变动仅原 S；E 复核 |
| 10 | `balance_holds` | S 继承企业，B 限写与恢复；E 负责完整资金链 |
| 11 | `ledger_entries` | S 继承企业，B 保护新插入；原只追加、扣费、充值、冲正唯一约束不变。E 历史映射 |
| 12 | `usage_records` | S 继承企业，B 验 Key 同企；D/F 再固定采购与价格证据 |
| 13 | `topup_orders` | S 继承企业，允许原网页订单无 Key；E 补收款主体证据 |
| 14 | `mock_payment_transactions` | 隔离模拟，交叉验证原订单、企业和商户；未关联不得入账。E |
| 15 | `payment_callbacks` | 原事件只追加；可信关联随 S 订单，不可信事件不分派给 A/B。E |
| 16 | `model_channels` | 原已核准 S 专用；不从租户参数映射。C |
| 17 | `model_gate_groups` | 原物理池不复制，不因 A/B 获授权而建池。C |
| 18 | `gateway_models` | 原 S 目录独占；演练集合不写此表。D |
| 19 | `model_price_versions` | 继承旧模型、原价只追加；无授权集合价格。D |
| 20 | `reconciliation_runs` | S 原环境、业务范围及文件，禁止把混合账拆分到新租户。F |
| 21 | `reconciliation_findings` | 随原批次，预检企业和 Key 引用。F |
| 22 | `upstream_balance_snapshots` | 原 S 证据，不将未知历史绑定新账号。F |
| 23 | `audit_events` | 只追加；新事件显式域，旧无域封存，平台回执独立。F 再扩展经营审计 |

## 只读检查与同水位应用

只在获准停写的本机合成副本，使用独立权限及配套日志。先停止调度，排空在途，核验原 S 证据、备份还原、回调投递与重试。禁止用应用启动做预检。未清冻结、未完成重放、损坏日志、跨域或孤儿、单企余额/冻结差异、缺失保护、无法证明的经营历史均不得放行。待付款订单、历史无域事件、账号及库外文件须人工复核，不能把扫描成功当成审批。

1. `0009` 先走 [MT-A 22 表链](MT_A_ENTRIES.md) 到 `0010`，用独立人员重新审批 B。`MT_REPLICA_URL` 仅进程注入，数字回环 PostgreSQL 或已存在的 SQLite 文件，库名/文件主名须与 `--environment test|rehearsal` 的 `_test|_rehearsal` 后缀匹配，禁止 URL 查询参数。不要把连接串和实际清单放在仓库。
2. `uv run python scripts/gwctl.py mt-b-preflight --environment test --journal <同水位日志副本> --dry-run`。PostgreSQL 只读可重复读事务；SQLite 只读文件及 `query_only`。退出 0 完成扫描且无自动阻断，2 有阻断，1 参数、结构、连接或读取异常。报告含 `source`、`snapshot`、按表摘要和风险数，不输出凭据或明细。
3. 独立审批文件是严格 JSON 对象，不允许重复字段。`version=mt-b-1`、`revision=0010` 均为字符串，`environment`、`source`、`snapshot` 与该报告一致；`approved_by`、`evidence`、带时区 `approved_at`、`expires_at`，`backup_verified`、`callbacks_reconciled`、`stopped` 均须为布尔真；`tenant_id` 为稳定的已核准 S UUID（无企业可为空），`customers` 为全部企业 UUID 不重复数组。单独安全交付原文件 SHA-256，摘要不等同签名，不可临场自批。
4. `uv run python scripts/gwctl.py mt-b-apply --environment test --journal <同水位日志副本> --manifest <批准文件> --approved-digest <独立批准摘要> --operator <经办人> --apply`。事务锁下重核摘要、水位和映射，增加约束、核对原字段与主键集合、撤销旧会话和未用链接、写平台回执。退出 0 的 `applied` 表示完成，`already_applied` 只确认同一审批回执；1 停止并核查。无记录的空库可直接建结构；非空禁止普通 `upgrade head` 认领。新旧程序不得并行。
5. 保留切换水位及逐企业核验。未写入且无外部增量才可经授权配套还原；已写入或无法证明则拒绝降级、保全增量前向修复。禁止改历史金额、清防重、手工解冻或停用追加保护。验收见 `test_mt_b_migration.py`：两次审批、静态复检、过期/变化/错映射、DDL 后故障回滚、并发应用、重复执行和非空降级。外部备份、恢复时间和真实回调保障仍需现场审批，不以测试替代。

## RLS 评估

本批不启用 PostgreSQL RLS。普通业务查询由应用限制范围，外键和触发器防止组合错误与非法写入，但**不能防止数据库高权限账号直接读全库**。现有迁移、CLI、恢复和单应用连接角色未按职责拆分，表所有者、超级用户和 `BYPASSRLS` 可绕过策略；登录和 Key 定位前没有租户上下文。不得将会话级变量留在连接池。若后续采用，先分离迁移/运行角色、限制引导查询，逐事务 `SET LOCAL`，无上下文拒绝并验证 `FORCE ROW LEVEL SECURITY`；覆盖池复用、回滚、任务、跨域 CLI、迁移和停用后原归属恢复。SQLite 不能证明 RLS 生效。演练授权不允许第二主体经营。
