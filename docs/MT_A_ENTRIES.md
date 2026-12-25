# MT-A 入口盘点（0010 身份边界，未切换业务库）

下表列出 8F 原入口和 MT-A 拦截点。S 指经批准且全部经营存量归属可证明的唯一自营隔离副本；无法证明时，连 S 的经营入口也关闭。A/B 只开放身份。测试列为覆盖位置，执行结果见 [交接索引](PROJECT_STATUS.md)。路径相同的写请求还需事务内复核会话、范围、状态和 CSRF。

| 入口 | 当前身份 / 依据 | MT-A 目标 | 测试位置（tests/） |
|---|---|---|---|
| `/healthz`、`/api/auth/csrf`、`login` | 匿名、全局登录标识 | 只返回必要字段，校验作用域和停用状态；失败不枚举 | test_web_auth |
| `/api/auth/me`、`logout`、`change-password`、`/api/{admin,console}/workspace` | 会话；旧 admin 工作区按非客户判断 | 每次按角色正向列举，平台无企业和租户、租户人员一租户、企业用户双绑定 | test_web_auth |
| `/api/platform/*`（新增） | 无 | 仅独立平台会话，目标租户限批准的管理动作，不继承经营权限 | test_tenants、frontend/e2e/tenants.spec.ts |
| `/api/auth/{activate,reset-password}` | 匿名持链接者 | 复核目标、用途、企业和租户；首邀持有人验证见 D-068 方案 A，链接与本机码分离 | test_web_admin |
| `/api/admin/{users,invitations}` 及重发、撤销、重置、停启 | 超管、运营（仅客户） | 同域人员限定后分页、查目标及写入；运营仅 S 的本企业范围邀请，首管权限不走此入口 | test_web_admin |
| `/api/admin/{overview,customers,customer-options,api-keys,model-options,catalog}`、企业策略 | 三管理角色按字段裁剪，写按动作收窄 | S 原权限；开户同事务锚定；人员页禁止顺带取全库客户选项 | test_admin_operations、test_catalog、test_console |
| `/api/admin/{funds,ledger,holds,orders,payment-callbacks,usage,reports,reconciliation,upstream-balances,audit}` | 管理会话；资金写、对账写、审计限超管/财务 | S 原权限且复核联表、操作者和历史事件；无法分域的审计封闭，含上传和统计 | test_funds、test_insights |
| `/api/console/*` 经营接口 | 客户会话 | S 同企业，取会话企业而非参数 | test_console |
| `/v1/{models,chat/completions,topups,balance}` 及订单查询 | 虚拟 Key | S 已核实企业；新准入及排队出闸复核，已转发按原归属收尾 | test_admission、test_payment_service |
| `/mock/checkout/*`、`/payments/mock/notify` | 模拟收银、签名通知 | 仅隔离模拟；停用禁新支付，可验证迟到通知绑定原订单，不从浏览器取租户 | test_payment_service |
| `gwctl user` | 本机声明操作人，全局首管/唯一超管 | 初始化仅平台；恢复显式平台或租户，禁止无范围恢复 | test_identity_cli |
| `gwctl customer/key/models/usage/balance/ledger/topup/payments/audit/reconcile/report/upstream`、`scripts/reconcile.py` | 本机 CLI，部分可全查 | 仅受控 S 绑定，审计按 S 过滤，无域历史封存；禁止经网页调用 | test_admin_operations、test_payment_report、test_insights |
| `app/main.py` 启动恢复、冻结清扫、`topups.monitor` | 单实例后台 | 先验证原归属，未知则保护冻结和日志并拒绝回收；不能用作预检 | test_journal、test_payment_service |
| `gwctl mt-preflight` | 新增，本机隔离副本 | 独立只读连接、显式日志、仅汇总，不参与恢复 | test_mt_preflight |
| `gwctl mt-apply` | 本机停写的批准副本 | 核验清单、日志和数据库水位后同事务映射，禁止多主体自动认领 | test_mt_preflight |

## 只读预检手工验收

1. 仅在停写的授权 **0009 隔离副本**操作。通过受控环境注入 `MT_REPLICA_URL`，不读取 `.env` 中业务库地址。仅接受 `postgresql+asyncpg` 数字回环地址或 `sqlite+aiosqlite` 已存在文件，无 URL 查询参数。库名或文件主名必须以 `_test` 或 `_rehearsal` 结尾，与 `--environment test` 或 `rehearsal` 一致。名称不是授权证明。使用只读账号，同水位日志副本单独指定，不启动服务。SQLite 仅供开发测试。
2. `uv run python scripts/gwctl.py mt-preflight --environment test --journal <日志副本路径> --dry-run`。仅向受控终端输出 JSON，禁止提交报告。检查 22 表行数、主键与内容摘要、索引数量、外键孤儿数、状态分组、身份和资金异常计数。`unmapped_*` 为尚未映射总数，非已批准对象。PostgreSQL 检查只追加触发器名称和启用事件，不证明函数内容正确。摘要仅同后端同版本静态副本比较，非审批清单。
3. 退出 0 表示完成扫描且未发现列入退出条件的异常，**不表示可切换**；1 为连接、结构、版本或读取失败；2 为日志缺失、损坏、待重放、孤儿、账号标识冲突、Key 归属冲突、账户差异、未清冻结、跨企业账本引用或缺少预期触发器。报告中的未撤销会话、未用链接含过期项。冻结、订单、未归属和库外证据仍须人工核对，不能只看退出码。预检不创建缺失日志，不改权限，不自动认领或修复。
4. 无副本时运行 `env -u TEST_DATABASE_URL DATABASE_URL=sqlite+aiosqlite:///:memory: RUN_LIVE_TESTS=0 ALERT_WEBHOOK_URL='' MOCK_PAYMENT_ENABLED=false uv run pytest -q tests/test_mt_preflight.py`，使用临时 SQLite；核对重复结果、文件内容和权限不变、写请求失败及异常退出码。映射应用与预检是独立权限，禁止在业务库执行。

## 隔离副本映射演练（非生产操作）

- `scripts/mt_preflight.py` 验证目标并只读扫描，不能启动 Web 服务代替预检。`scripts/mt_apply.py` 只支持已停写的本机 `0009` 单一经营主体副本；`mt-apply` 不回退读取 `DATABASE_URL`。不得将生产连接或真实收款数据交给测试。通过只读预检只是必要条件，不是迁移许可。核验备份可恢复、停写及调度关闭、通知水位、日志独占与未处理订单情况；多主体、孤儿、未清冻结、待重放、未知经营归属时不切换。
- 审批文件由独立人员在受控位置生成，不能提交仓库。`version` 固定 `mt-a-1`、`revision` 固定 `0009`、`environment` 与命令一致、`source` 和 `snapshot` 取预检报告。`approved_by`、`evidence` 填审批人和依据编号，`approved_at`、`expires_at` 使用带时区的有效时间；`sole_owner_verified`、`callbacks_reconciled`、`backup_verified` 仅在实际核验后才可为布尔真。`tenant_id` 为经批准的新 UUID，`code`、`name` 为自营代码和名称。`customers` 为全部企业 UUID 数组，`users` 每项为 `id`、原 `role`、原 `customer_id`（管理员为 null），全量一一对应，至少一个有效原租户管理员。预检摘要不含成员明细，不能从它自动推定清单。
- 审批人从独立渠道交付批准文件的 SHA-256 摘要。该摘要用于匹配原字节，**不是电子签名或独立审批准入系统**。仅获授权的本机操作人使用 `uv run python scripts/gwctl.py mt-apply --environment test --journal <日志副本> --manifest <审批文件> --approved-digest <已批准摘要> --operator <经办人> --apply`。不得将现场重新计算的摘要冒充审批。`applied` 表示该副本已在事务中完成身份映射，`already_applied` 仅代表同一批准回执已存在；失败退出 1，冻结现场检查水位、回执与数据库版本，不能盲目重试。
- 初次应用复核快照、日志、触发器和映射；失败回滚。同一清单重复或并发执行不重复创建；切换后旧会话和未消费链接撤销，租户停用，原经营管理员仍为租户角色。独立初始化平台管理员后才可启用租户。核实 22 表历史、逐企业账户/冻结、订单、原 Key、价格及审计保护，详见[迁移规范](MULTI_TENANT_MIGRATION.md)。旧无域审计不显示，不修改旧行。新增身份或业务写入后不得直接降级覆盖，保全增量并前向修复；空库才允许演练降级。

## 受控命令和异常处理

1. 空白隔离库使用明确指定的本机数据库环境，`uv run alembic upgrade head` 只建 `0010` 结构，不认领非空库。`uv run python scripts/gwctl.py user bootstrap-platform --username platform --email platform@example.org --operator local` 隐藏输入两次口令，仅初始化一次。没有平台身份时不能用原 `super_admin` 代替。首次邀请与独立码操作见 [README](../README.md)。
2. `user recover-admin` 必须用 `--platform` 或 `--tenant <代码>` 二选一，另加 `--username <目标>`、`--operator <经办人>`、`--reason <审批编号>`。提示时输入目标用户名和两次新密码。只有本域唯一有效管理员可用；有多位时由其他有效管理员按本域规则重置。零有效时经额外核验才可加 `--restore-inactive`，确认文字为 `platform/用户名` 或 `租户代码/用户名`。从未激活的首管只能重发首邀。恢复不启用租户，原会话及未用链接失效。密钥、口令、链接、核验码不得进入命令参数、日志、录屏或工单。
3. `MT_ISOLATED_TENANT_ID` 必须通过**进程环境**显式提供已核验的自营 UUID，不使用 `.env` 自动推断。只支持独立 SQLite 文件（文件主名以 `_test` 或 `_rehearsal` 结尾）及本机数字回环 PostgreSQL 同后缀库，无 URL 查询参数。数据库中的 `self_operated`、`legacy_verified`、`onboarded`、租户状态和企业锚点仍须通过验证。旧 `gateway_demo`、`portal.sqlite3` 不作为已核验副本，禁止改名绕过；本机演示脚本仅构造独立的合成测试主体。
4. 受控经营 CLI 与网页不是相同的权限系统。CLI 依赖本机账户和变量注入权限，`--operator` 是声明而非身份认证。平台无经营审计读取权，未绑定、错绑或停用拒绝原经营 CLI。原结算恢复与模拟晚到通知按原归属收尾，无法匹配请求/企业/Key 时保护冻结、告警，不能删除日志或手动释放冻结。MT-B 前仍须处理经营表完整归属与多主体历史，不能开放外部租户经营。
