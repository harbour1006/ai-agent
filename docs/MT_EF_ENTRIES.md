# MT-E + MT-F｜经营入口与验收记录

## E → F 关卡（2026-12-26 北京时间 00:20，基于 f5c7f5b 的工作区，0014）

接入 F 之前，独立回环 PostgreSQL 16 `mtef_test`，仅本机合成数据、假上游、模拟收银，`Operating.reports=False`，仅开启资金及订单；普通进程拒绝接管 EF 库，A/B 不使用 CD 临时账户。显式内存库兜底，live 和外部告警关闭。下列为定向验证，不替代完整回归。

- `uv run --offline pytest -q tests/test_{mt_e,mt_ef_migration,funds,checkout,billing,journal,mt_cd_migration,payment_service,payment_report,migrations}.py`：102 通过，退出 0。前期另跑原隔离、目录、支付、迁移和结算 74 通过（0）。临时 SQLite `test_mt_ef_migration` 和 `test_mt_e` 8 通过（0）。覆盖跨域访问与直接 SQL、企业双账号、Key 查询/下单分别授权、402、双价实扣、冻结、调账、并发冲正、不同商户签名、轮换与停用后迟到回调、查单竞争、审计回滚、故障重放、CLI 及 31 表审批水位与中断恢复。
- 首次 SQLite 500 而非 402（退出 1）修正企业范围 JOIN；审计故障注入指向错误模块导致预期 500 实际 200（两库退出 1），改为注入实际账本调用点；旧 S 跨会话同参并发回执受新增预览限制影响（PG 退出 1），保留旧模式原规则，EF 预览另绑会话，未削弱原断言。Ruff 初检修正导入、行长和测试夹具格式；最终检查、格式均 0。前端冻结安装、类型、ESLint、定向 Vitest 104/104 均 0；初次类型缺模拟标识（2）、单测未匹配图标按钮名称（1），修复后通过。

## EF 的授权与入口

[任务与权限矩阵](../MT-EF-TASKS.md) · [本机手验](../README.md) · [回归与修复](PROJECT_STATUS.md) · D-075。仅面向获准停写的本机合成库，模拟收款不代表上线或实际商户许可。单实例，未经单独授权不得接入真实商户、真实服务和生产数据。

`tests/portal_server.py` 的 `PORTAL_EXERCISE=ef` 启动一个明确注入 `Operating` 的本地实例，生成本次独立的模拟商户签名材料，使用应用的 `customer_balances`、`balance_holds`、`ledger_entries`、`usage_records`，而不是 CD 测试钱包。普通启动和 CD 驱动不得接管已有经营范围的库。EF 要求专用 `*_test`、数据库目录、假上游、无外部 Webhook、完整匹配的采购主体与租户集合、指定的独占 `ef-settlement.jsonl`；不接受 B 演练集合。S 的旧入口仍然需要已核验自营绑定。部署方须在切换前停止所有旧程序，数据库迁移本身不能撤销旧二进制的数据库权限。

| 入口及实现 | 范围与拒绝规则 | 验证位置 |
|---|---|---|
| `app/api/auth/sessions.py`、`tenancy.py`、`app/main.py` | `funds_open`、`reports_open` 与人员、采购、目录及旧 S 业务标志分开。每次核验主体、角色与会话，按路由模板放行；请求结束恢复上下文。平台不获得经营作用域，不接受客户端覆盖租户 | `test_tenants`、`test_mt_b`、`test_mt_e`、`EnterpriseFunds.test.tsx` |
| `admin/customers/*/access-policy`、管理及控制台 Key | 管理员保存策略后建立 EF 复核，企业 Key 的查余额、创建和查询模拟订单两项各自默认关闭。运营不能改，财务无 Key，网页权限与 Key 分开。历史 B/CD Key 占名额但无 `operating_keys`，不能消费、查款或下单；新签发与标记、审计、回执同事务 | `test_mt_e`、`test_mt_d`、`test_console` |
| `/v1/models`、`/v1/chat/completions`、`directory.py`、`proxy.py`、`repo.py` | 同租户、企业、用途、策略修订、有效 Key、订购和价格交集；S 使用原批准目录。按预扣时快照结算。发送前复查，记录发送授权；共享真实身份限额，不回退其他账号。未转发零费用；余额不足 402 不写用量 | `test_mt_e`、`test_billing`、`test_admission`、`test_mt_d` |
| `console/balance`、`orders`、`ledger`、`holds`、`overview`、`usage`、`models`、`guide` | 会话企业共享，明细与联表均按企业；不提供上游请求 ID、成本或审核信息。EF 不开放 CD `exercise-account` | `test_mt_e`、`test_console`、`tenant-finance.spec.ts` |
| `/v1/balance`、`/v1/topups` 及详情 | 分别要求查余额或订单许可；订单按原企业定位，网页和 API 幂等空间分开。旧 S 维持原权；未启用模拟支付不挂载对应 API | `test_mt_e`、`test_checkout` |
| `/mock/checkout/*`、`/payments/mock/notify`、`payments.py`、`operating.py` | 收银链接凭证与订单绑定，回调通过原单查候选版本而非信任通知中的商户，自有模拟签名验证和模拟平台事实逐项复核。关单、查单、回调共用锁序，唯一入账。未知、错误签名或未核实通知不提供给租户，重复投递留独立事件。停用禁新业务，原已支付成功事件可收尾 | `test_payment_service`、`test_mt_e`、`test_checkout` |
| `admin/funds`、`ledger`、`holds`、`orders`、`payment-callbacks` | 会话范围先筛选再分页；运营隐藏请求号、操作人及恢复细节，拒绝请求号过滤。管理员/财务单笔预览和确认，EF 绑定会话、租户、企业、参数、余额与水位，300 秒有效；同参成功回执优先。只追加一次全额冲正，无自动调账 | `test_funds`、`test_mt_e` |
| `billing.py`、`journal.py`、启动器、冻结扫描 | 同一经营库和独占日志，先保护 pending 并复核原请求、Key、企业、版本和金额再重放。无发送证据且原绑定可证、非在途且非待重放的孤立冻结才可回收；已获发送授权但无结算证据的保留告警。日志损坏暂停自动回收。拒绝手动解冻、按新价格重算或重发 | `test_journal`、`test_mt_e`、`test_mt_b_settlement` |
| `admin/overview`、`usage`、`reports/operations`、`audit`、`margin.py`、`insights.py` | 租户限定企业和联表，净消费按入账日，成本按发起日，充值和调账不计销售收入。成本缺失或孤立账不当完整利润。运营脱敏，财务审计白名单且不见 Key，旧无域事件封存 | `test_insights`、`test_reports`、`test_mt_e` |
| `admin/reconciliation` 的列表、详情、上传、复核；`reconciliation_run.py` | 来源确认和全部分页必需。按环境、租户、采购身份、日锁定和去重；相同输入和结果复用，变更追加前序链。复核只追加。形态一无确证时待复核，不自动判定一致，不把 Token 当实付款 | `test_daily`、`test_comparison`、`test_mt_e` |
| `admin/upstream-balances`、`upstream_balance.py` | `default` 只是兼容 UI 的本域选择，不用它认领旧快照。只按已核实采购范围和观测时间估算。采购余额与企业充值/冲正分离。缺失历史、站外和分时成本均不能据此推断 | `test_mt_e`、`test_insights` |
| `platform/workspace`、`platform.py` | 仅批准的状态数、全平台已记录请求和 Token 总量，拒绝额外筛选；平台身份不能访问租户账务、报表与明细。管理对象影响数按 MT-A 规则保留 | `test_mt_e`、`tenant-finance.spec.ts` |
| `gwctl`、`scripts/ef_operations.py`、`scripts/operations.py`、`ops_alerts.py` | 本机绑定与显式代码交集，见下节；旧无域命令和 `scripts/reconcile.py` 对 EF 拒绝。按范围单独执行，差异和低余额只发本机脱敏告警，不外发、不停服 | `test_mt_e`、`test_daily`、`test_payment_report` |

### 归属与只追加

来源 `0013` 的 31 张表逐表分类见[任务 §4](../MT-EF-TASKS.md) 和 [CD 入口](MT_CD_ENTRIES.md)。`customers` 继续是不可转让的企业锚点。`0014` 增加以下 7 表，`0015` 增加最后 2 表，共 40 张应用表。库外日志和 CD 临时测试 schema 不计入应用表。

| 新表 | 作用与历史处理 |
|---|---|
| `operating_scopes` | 批准租户与唯一物理身份，核对 `purchase_permits`；无归属不放开原 `0011` 经营限制 |
| `mock_merchants` | 一租户一个模拟商户，身份唯一不可重绑，当前版本只允许递增。旧单需保留原版本验签材料，禁止平台手动入账 |
| `funds_grants` | 企业与租户复合关联、策略修订、授权代次、查余额和订单能力。不从 CD 自动继承 |
| `operating_keys` | 企业、租户、Key 和已复核授权同域；新签同事务添加，不给旧演练 Key 补标记 |
| `request_scopes` | 请求、租户、企业、Key、采购身份及预扣快照（渠道、上限、版本、六价、物理组等）。无证据旧用量不依当前账户补齐 |
| `request_dispatches` | 最终发送授权前追加的不可修改记录；有此记录不能仅按时长自动解冻，原请求只能扣费一次 |
| `order_scopes` | 原订单、企业、租户、来源、模拟商户和签名版本；原 S 旧单仅经核实商户和版本迁入，无法确认则阻断 |
| `run_scopes` | 受保护批次归属，按批准租户与采购身份建立。旧无证据批次不强行拆分，关联差异随原批次封存 |
| `snapshot_scopes` | 快照绑定原采购身份，同名别名不跨域。旧无证据快照不纳入新估算 |

`0014` 在同一事务内替换 `0011` 单 S 条件，保留原账本/回调/审计/价格只追加和所有全局唯一防重。新订单、冻结、扣费、回调和差异在数据库检查对应原关系。交易号保留旧的更严格全局防重；不会因租户、别名或版本不同而多记一笔。SQLite 只作演练，不能取代 PostgreSQL 触发器、外键和锁验证。数据库运维权限是信任边界，未启用 RLS。

### 本机副本审批及命令

1. 仅合成停写 `0013` 本机数字回环 PostgreSQL `*_test` 或已存在临时 SQLite `*_test.sqlite3`，不得有 URL 查询参数。停调度、排空、核验回调水位、独占日志及备份还原，使用独立审批权限。更早库先走 A/B/CD 各自批准链。**只读盘点不启动网关**。`MT_REPLICA_URL` 由进程受控注入，不回退 `.env`。
2. `uv run python scripts/gwctl.py mt-ef-preflight --journal <停写日志副本> --dry-run`。只读核验 31 表、原约束、主体、Key 用途、模拟交易、逐企业账实、冻结和日志。0 仅表示自动检查未发现阻断，2 为风险，1 为参数、结构或读取失败。未知存量、未决回调、旧日志 pending、缺失凭据证据不得切换。CD 测试钱包、独立测试消费和测试日志不迁入。历史 S 的采购和支付证据须独立确认，不能用 `default`、同名或相同金额认领。
3. 清单为严格 JSON。公共字段 `source`、`snapshot` 来自同一停写报告，`approved_by`、`evidence`、带时区 `approved_at` 与 `expires_at`，版本字段为 `version="mt-ef-1"`、`revision="0013"`；`stopped`、`backup_verified`、`callbacks_reconciled` 三项必须是布尔真。`owners` 按批准的采购许可逐一列出 `tenant_id`、`subject` UUID、`merchant` 模拟身份（无收款可 null）、正整数 `version`。清单不含秘密。摘要通过独立渠道交付，不以自己生成的摘要代替审批。
4. `uv run python scripts/gwctl.py mt-ef-apply --journal <日志副本> --manifest <批准文件> --approved-digest <批准摘要> --operator <经办人> --apply`。互斥事务中复验、升级、核对来源表摘要、撤销旧会话和未用凭证、只追加平台回执。`applied` 与 `already_applied` 均退出 0，后者仅同一批准回执；失败 1，先核对水位。已写入或不确定有无增量必须停写保全并前向修复；没有增量且无未处理外部事件才可经批准配套恢复。禁止直接降级删表、覆盖备份、清回执或手工释放待核冻结。
5. `DATABASE_URL` 和 `MT_EF_TENANT_ID` 仅在受控本机进程显式绑定，`gwctl --tenant <代码>` 后接 `balance show/verify/credit/debit`、`ledger list/reverse`、`payments reconcile`、`audit list`、`report margin`、`upstream snapshot/estimate`、`reconcile run/show/review`。操作人是声明，不是授权。全库只核验：额外运维授权 `MT_EF_INVENTORY=1` 与 `gwctl --inventory balance verify`，只回报差异数；不得提供给网页。未适配的旧命令在 EF 拒绝，不用旧 CLI 绕过企业策略。
6. 手工导出责任人为本租户授权管理员/财务。`MT_EF_INBOX/<租户 UUID>/<采购身份 UUID>/<北京时间日期>/` 存完整日账和最后发布的 `manifest.json`；`gwctl --tenant <代码> reconcile run --confirm-source --date <YYYY-MM-DD> --operator <经办人>`。禁止 EF 用任意 `--file` 选取输入。单次运行，不开启定时器。完整无差异 0，有差异 1，未完成 2；缺文件需追补，不能当成零差异。重复差异告警去重，仍以持久批次为准。CLI 的 `MT_EF_LOW_THRESHOLD` 仅按当次绑定检查低余额，不联动停服。网页确认是操作者声明，无法独立证明厂商来源。未接在线拉账、金额接口、真实支付或真实上游。
