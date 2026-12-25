# MT-C + MT-D｜入口及隔离演练

## C 接 D 前的实际关卡（2026-12-25）

独立本机 PostgreSQL 16 `mtcd_test`（临时集群），SQLite 临时文件，内存库兜底，live、外部告警及真实支付关闭。仅 `MT_C_EXERCISE=1`、`app_env=test`、数据库目录及回环假端点；未开放 A/B 的 `/v1`。D 尚未接入时记录如下，非最终全量：

- PostgreSQL `test_mt_c`、`test_gate`、`test_migrations`、`test_catalog`、`test_mt_b*`、`test_web_auth`、`test_admin_migration`：50 通过，退出 0。另跑 `test_mt_cd_migration`、`test_admission`、`test_payment_service`、`test_journal`、`test_mt_preflight`：40 通过，退出 0。加入自营身份预留后 `test_mt_c`、`test_gate` 14 通过，退出 0。覆盖实际本机假上游两组凭据、S/A/B 角色、错用途/缺失/轮换、未批准端点、重复绑定、跨域 SQL、CLI、审计回滚、池共享与降容、超时取消和自营兼容。
- SQLite 采购和迁移 4 通过，1 跳过（PG 绑定竞争），退出 0，首次出现 aiosqlite 线程关闭警告；调整自营预留后采购复测 3 通过、1 跳过，无该警告。Ruff 检查与格式均 0，修正导入、行长等初检问题。前端冻结安装、类型、ESLint、定向 Vitest 35/35 均 0；曾有类型缩窄错误（2）与平台测试超时（1），修复后复测通过。

## 运行模式和职责

[任务](../MT-CD-TASKS.md) · [操作步骤](../README.md) · [决策](DECISIONS.md) D-073 · [回归结果](PROJECT_STATUS.md)。沿用 [MT-B 的 23 表及入口清单](MT_B_ENTRIES.md)，下列是变化。只适用于本机单实例；无真实采购、联调、在线拉账或真实支付授权。

| 模式 | 身份、目录、Key 与可达范围 |
|---|---|
| 原 S | 已核验自营 UUID + 隔离库 + 租户启用。旧 S 保留原渠道、原价格表、原 Key 和原账本；旧单主体 YAML 只读兼容。D 演练中的 S 只用数据库及本机假上游，原账号身份预留，不允许 A/B 复用；S 不是平台身份 |
| B | `MT_B_TENANTS` 仅允许管理性演练。无新签用途映射的旧 Key 一律无 D 权限，仍计名额。已确认 D 策略的租户不能退回 B 命令改权。`business_open` 仅 S 可真 |
| C | 仅进程注入 `MT_C_EXERCISE=1`、`APP_ENV=test`、隔离回环 `*_test`、数据库目录、指定本机假端点、禁外部告警。`procurement_open` 仅平台和租户管理员。无 D 启动器无法启用新调用。许可不是购货凭证或可用余额 |
| D | 仅 `tests/portal_server.py` 的 `PORTAL_EXERCISE=cd` 或自动化测试向 `create_app` 注入 `tests/exercise.py:Exercise`，固定企业 UUID → 租户 UUID 映射、独立运行 UUID、日志与测试存储。拒绝并用 B 演练集合、模拟支付路由、真实端点或代理。普通 `app.main:app` 不加载此驱动。网页的 `directory_open` 不能授权业务，只在服务端许可范围内展示 |

## 新增数据与兼容策略

不将 S 的数据无条件更新成新租户数据。采用独立租户目录表而不是删除旧目录的全局唯一性：`model_channels`、`model_gate_groups`、`gateway_models`、`model_price_versions` 四张旧表只供已核验 S；新主体完全不在其中写记录。旧 `usage_records`、订单、快照、对账、支付、恢复仍是 S 单源。`0011` 的资金保护和历史只追加触发器不撤销。身份/会话/邀请、企业、策略和 Key 沿用 B 的归属约束；管理回执按操作者、动作、摘要和目标校验，审计按事件域追加。没有读全库再按前端过滤的租户目录接口。

| 新表 | 作用域及约束 |
|---|---|
| `0012 purchase_permits` | 租户主键，一租户一个许可；独立批准的物理用户 UUID 全局唯一，原身份及批准上限不可重绑。仅一个按量 Flash 规格，订购、渠道、平台许可分别启停。一个账号的所有别名和版本共享同一物理组；旧自营身份只作保留，不允许在新采购页重复绑定 |
| `credential_refs` | `(tenant_id,version)` 主键，全局唯一随机槽位，禁止更新。仅推理用途，不存密钥、变量名或真实地址 |
| `purchase_bindings` | 租户主键，复合外键验证同域引用，版本只向前。停用不删除、不换租户 |
| `0013 tenant_directories` | 以已批准的租户为主键，各自独立修订；一个租户仅一个生效渠道，渠道身份由许可固定 |
| `tenant_models` | 模型 UUID、租户与规范化 ID 唯一，名称可以编辑但 ID 不改；路由代次独立于价格修订 |
| `tenant_prices` | 租户+模型复合引用，模型+种类+版本唯一。取本域本模型每种最新版本，无客户端传入的当前价指针。更新和删除均拒绝。恢复校验双价并追加目标侧新版本，不重写旧价 |
| `exercise_grants` | 重新保存策略后记录租户、企业与策略修订，原 B 策略不自动获得此记录。授权代次用于拒绝排队中停用再启用、改权再恢复 |
| `exercise_keys` | 仅在 D 授权企业成功签发时同事务建立，数据库核对 Key、租户、企业、已复核策略。旧 Key 不补映射，不能因修改白名单转正 |

PostgreSQL 正式约束验证之外还有仅供测试的 `exercise_<运行UUID>` schema；SQLite 使用独立临时 `*_test.sqlite3` 文件。两者都不进入 Alembic 业务表。`exercise_wallet` 按租户+企业保存整数微元，测试加载器一次性期初 10 元，同时追加期初流水；`exercise_holds` 记录请求、原企业、Key、物理池、绑定和路由代次、模型、版本、六价与冻结；`exercise_entries` 按请求唯一追加结算及精确用量，禁止修改和删除。预扣为条件原子更新；结算锁原冻结、核对原 ID/版本/金额，余额、释放、明细同事务。按 `Settler` 原接口重放同一测试运行的独立日志，不能重发请求、按新价算账或转入 S。无可验证记录的冻结保留待核，不自动按时长解冻。测试账户没有通用 CLI 加款、正式充值、订单、报表或人工调账入口。

## 入口与验证位置

| 入口 | 鉴权与数据边界 | 验证 |
|---|---|---|
| `gwctl mt-c-register` | 受控本机批准文件，非网页。一个物理账号只登记给一个租户；先预留 S。重复批准原字节仅返回已有回执，冲突不覆盖 | `test_mt_c.py` |
| `GET/POST /api/platform/tenants/{tid}/procurement` | 平台仅看批准状态、上限、启停及修订；只能收紧上限、暂停/恢复，不得看到绑定别名、版本、价格、企业或凭据 | `test_mt_c.py`、`Procurement.test.tsx` |
| `GET/POST /api/admin/procurement` | 同租户管理员选择批准版本、轮换、登记/停用订购、启停渠道及调容量；会话、CSRF、幂等、原因、确认、修订及审计同事务。就绪不发外部探测 | `test_mt_c.py`、`tenant-catalog.spec.ts` |
| `GET/POST /api/admin/catalog` | `app/core/directory.py` 按工作区分流。租户管理员建模、上下架、调价、恢复；财务只读双价；运营只读业务及售价。A/B 不允许沿用 S 渠道动作。无目录故障回退 | `test_mt_d.py`、`test_catalog.py`、`Directory.test.tsx` |
| `model-options`、企业策略、管理端和控制台 Key | 模型授权来源按主体隔离；策略须重新核实，旧 Key 占名额但无新用途，企业自助沿用 B 共享限额，CLI 不签发 D Key。S `*` 只适用于 S | `test_console.py`、`test_mt_b.py`、`test_mt_d.py` |
| `/api/console/models`、`/api/console/key-summary`、`/api/console/exercise-account` | 只按企业会话，展示复核状态、授权售价和本企业合成余额/最近 20 笔测试请求；无成本、上游标识和其他企业数据 | `test_mt_d.py`、`tenant-catalog.spec.ts` |
| `/v1/models`、`/v1/chat/completions` | 只凭 Key，D 用途映射、启用状态、许可及版本、企业策略、目录和白名单共同限制。查无 D 资格时只可能按原 S 的同域凭据规则验证，不从 S 获取 A/B 所缺的模型或密钥。支付及余额接口不使用 D 鉴权 | `test_mt_d.py`、`test_admission.py`、`test_checkout.py` |
| `gwctl models import`、报表、离线核对、审计及后台 | 导入需 `--tenant <已核验S代码>`，不得导入到 A/B。S 业务表不含 D 测试资金与消费，A/B 无旧经营能力。局部故障告警按域区别；本批不外发 | `test_catalog.py`、`test_insights.py`、`test_daily.py`、`test_journal.py` |
| `gwctl mt-cd-preflight`、`mt-cd-apply` | 只认停写 `0011` 副本及其新审批。旧 22/23 表审批入口仍独立 | `test_mt_cd_migration.py`、`test_mt_b_migration.py`、`test_mt_preflight.py` |

`app/core/proxy.py` 保持原流式、错误转换和断开原则。新请求预扣前读取一致版本、默认上限和物理池；出闸后无论是否等待都通过 `final_credential` 再验身份、企业授权、订购及绑定版本和模型代次。以管理写锁下最终复核通过作为发送授权分界，不跨 HTTP 持事务。纯调价沿用锁定价；撤销、停用再启用、换凭据、下架再上架拒绝旧队列，零收费并释放槽位。已授权发送的请求不因随后停用改道，按快照收尾。上限以账号池修订调节，不按别名、Key、目录或租户多分配额度。无跨进程承诺。

## 本机审批和恢复契约（非业务库操作指令）

1. 仅停写且获准的合成 `0011` 本机 `*_test` 副本；受控进程显式注入 `MT_REPLICA_URL`，不回退业务连接。先停调度、排空在途、确认日志独占、回调和备份还原。更早来源按 [A](MT_A_ENTRIES.md) 和 [B](MT_B_ENTRIES.md) 审批到 `0011` 后重新盘点，不能用旧批准摘要。验收目标程序只支持最终 `0013`，禁止中间态运行和旧版接管。
2. `uv run python scripts/gwctl.py mt-cd-preflight --journal <独立日志副本> --dry-run`。不启动应用；只读 23 表及日志，含 Key 与策略的租户列、组合关系、企业级账实、旧模型组、触发器、待重放和孤儿检查。0 仅无自动阻断，2 有阻断，1 读取或结构异常。A/B 合法零账户不归 S。审批人另核采购真实身份、旧渠道、订购及限额证明；无法证实时停止，不按别名、同价或历史返回名推断。
3. 受控 JSON 清单公共字段：`source`（工具所示源标识，按驱动、主机、端口、库名生成，不含口令）、`approved_by`、`evidence`、带时区 `approved_at`、`expires_at`。CD 升级另含 `version=mt-cd-1`、`revision=0011`（均字符串）、`snapshot`、`legacy_tenant` 与 `legacy_subject`（核定的 S 和物理用户 UUID，无 S 两者均 null）、`backup_verified`、`stopped`、`callbacks_reconciled`（均布尔真）。`mt-cd-apply --journal <日志副本> --manifest <文件> --approved-digest <独立批准摘要> --operator <经办人> --apply`。事务内互斥，新增两步结构后对照全部原表摘要，撤销旧会话与未用邀请，追加回执。并发/重复只成功应用一次；无新写入且外部水位有保证才可经授权配套还原，有增量则封锁并前向修复，非空不得降级。
4. `mt-c-register --manifest <文件> --approved-digest <独立批准摘要> --operator <经办人> --apply` 使用单独的 `version=mt-c-1` 和 `grant`，包括 `tenant_id`、`subject`、`alias`、`ceiling`、`slots`（按版本从 1 顺序排列的不可重复 UUID）、`model=deepseek-v4.1-flash`、`purpose=inference`、`endpoint=local-fake`。空库有 S 时先登记保留其物理身份，升级副本使用已核准的 S 身份预留。只为模拟环境登记；`subject` 必须由线下审批统一分配，数据库无法自行证明两个厂商账号实际独立。两个写工具均以退出 0 为事务成功或已有同一回执，1 停止核验。SHA-256 校验原文件不代替独立审批。清单和日志不入库、不发聊天。
5. 只从测试进程环境读取 `MT_C_INFERENCE`：推理引用数组，每项 `tenant`、`subject`、`slot`、`version`、`purpose=inference`、`secret`，只由本机测试驱动生成一次性假值。真实值不得进入文件、网页、日志、截图或审批。轮换选已预载后续版本，不能降回旧版本。无在线探测、自动开户、实付金额推断或真实调用。
