# 8H 本机验收与恢复手册

范围：[任务 §2～4](../STAGE-8H-TASKS.md)、[D-079](DECISIONS.md)、[负责人入口](../README.md)。独立合成环境，非生产操作指令。工程检查、负责人手验、真实上线分别批准。

## 同笔日账手验

只在本次 `ef` + `PORTAL_8H=1` 手验进程使用。测试假上游依据临时采购绑定，将每个租户本次收到的非流式调用记为独立合成事实，只含随机采购标识、合成上游请求号、发送模型、时间、状态和 Token。没有会话、Key 或对话内容。不要复制到企业侧或 Git。不是在线拉账或真实账单。甲乙各只成功一次；有额外调用、跨日、来源不清时停止，换新环境重验。

受控核对人从本次平台租户管理核实甲租户 UUID，在本机第三终端执行，目录使用 README 第 1 步记录的目录。不是企业 UUID。只允许本次启动器创建的私有目录；不要从外部取得文件执行。

```bash
read -rp '本次私有目录：' folder
read -rp '甲租户 UUID：' tenant
python3 -I - "$folder" "$tenant" <<'PY'
import json, os, sys
from pathlib import Path
from uuid import UUID
root = Path(sys.argv[1])
assert root.is_dir() and not root.is_symlink() and root.stat().st_uid == os.getuid()
assert not root.stat().st_mode & 0o077
src = root / f'{UUID(sys.argv[2])}.jsonl'
assert src.is_file() and not src.is_symlink()
line, = src.read_text().splitlines()
fact = json.loads(line)
assert UUID(fact['subject'])
row = fact['row']
assert (row['promptTokens'], row['completionTokens'], row['totalTokens']) == (37, 50, 87)
for name, delta in [('original', 0), ('change', 1)]:
    out = root / name
    out.mkdir(mode=0o700)
    data = dict(row, completionTokens=50+delta, totalTokens=87+delta)
    page = dict(state='OK', body=dict(total=1, data=[data]))
    manifest = dict(date=row['startTime'][:10], scope='all', complete=True, total=1, pages=['page.json'])
    (out/'page.json').write_text(json.dumps(page))
    (out/'manifest.json').write_text(json.dumps(manifest))
PY
```

1. 甲财务在「用量查询」核对唯一网关请求、企业、实际发送模型、时间和计量。只在授权核对侧比对原始上游请求号。确认来源后在「对账管理」选择 `original` 两文件，核对北京时间日期及总数并提交。无疑点匹配 1、差异 0；重传复用批次。配对只说明能关联，不能证明无差异；另查消费流水、冻结、报表。
2. 上传 `change`，仅合成导出输出多 1、总数同步变化；前序为原批次，差异应指向同一网关请求。按「复核」选择不调整、填写非敏感原因并确认。查「审计查询」动作 `reconcile.review`、对象为该差异 ID，核实操作人、来源、结论及批次。乙方不可见。对账和追加复核不得写账，冲正是另一笔授权操作。
3. 对账日期按北京时间自然日；形态一未证实映射、缺标识、合法空账、缺文件和有疑点的配对不能混为一谈。模拟清单不是厂商来源证明。按 [EF 入口](MT_EF_ENTRIES.md) 处理缺账和授权 CLI。验后先退出账号，再停本人进程，核对仅含本次合成输出后销毁临时目录和副本，保留脱敏验收证据。

## 复现与恢复边界

- 只用无 `.env` 的隔离源码副本和干净环境，`DATABASE_URL=sqlite+aiosqlite:///:memory:`、`RUN_LIVE_TESTS=0`、`ALERT_WEBHOOK_URL=''`、`MOCK_PAYMENT_ENABLED=false`，清除代理、上游、审批、业务及数据库连接变量，模拟参数只由演练进程临时注入。冻结安装 `uv sync --offline --frozen`。测试前核对自建 PG 的数据目录、进程、数字回环地址及专用端口，连接不带查询参数。**pytest 会强制重建 TEST_DATABASE_URL 指向的库**，绝不可复用常驻实例。
- 仅在独立临时 PG 集群，确保 `pg_dump`、`createdb`、`pg_restore` 与服务端主版本匹配，使用临时角色，口令仅由本机进程环境提供。`TEST_DATABASE_URL` 取 `postgresql+asyncpg://<临时角色>@127.0.0.1:<专用端口>/h8_rehearsal_test`。单独运行 `uv run --offline pytest -q tests/rehearsal_8h.py`；此文件不在默认收集范围。不要在普通全量测试库执行或把恢复演练计入三轮。临时工作目录和 pytest 临时文件需私有；清理前核对实例归属，停止本次临时集群，销毁整套演练副本、配套日志和临时模拟材料。不要据此清理任何待恢复的真实日志。
- 演练停止单实例后再取水位。只读核对 `0015`、40 表行数和内容摘要、逐企业账实、冻结、订单、回调、用量、差异、审计及只追加触发器。数据库逻辑备份和 `ef-settlement.jsonl` 一起还原到另一空库和独占目录；核验前不启动网关。普通启动应拒绝。按原采购、租户、企业、商户版本与日志恢复两次应用生命周期，模拟第二次缺完成标记。不重发模型；余额只扣一次；未决支付迟到再投不重复入账；无法排除已发送的冻结保留。原库与原日志保持原水位。原绑定仅在本次测试进程内有效，不是跨进程密钥托管或生产灾备证明。
- 正式切换前须重审 [迁移规范 §5～6](MULTI_TENANT_MIGRATION.md)。先关新准入及管理写入，暂停调度和回调投递并确保可重试，排空在途，核对订单、冻结、日志和外部水位，备份数据库、独占日志、版本和配置引用。受控保管、限制访问、异地恢复验证与保留期限由运维确认。仅无新增写入、无外部未决事件且水位一致才可经批准配套回退，并重新核实会话/邀请撤销。发生增量或状态不明则停写保全、逐笔核对并前向修复，不覆盖旧库、不删表或防重记录、不手工解冻。

## 部署前检查与阻断责任（不执行部署）

| 责任 | 解除条件 |
|---|---|
| 负责人、各租户与合规 | PRD §5 的转售授权、厂商合作范围、生成式服务资质及备案、实名与内容安全、品牌、协议和隐私审批；未批准不开公网注册 |
| 租户采购与技术 | 真实采购身份、订购、凭据版本与轮换、限额组、TPM/RPM、缓存隔离、真实账单和断开计费、日夜档、形态一标识；MT-H 另行批准并通过，不直接启用 EF 测试驱动 |
| 租户财务 | 独立商户、真实支付及回调验证、退款发票和财税规则另审。MT-G 前指定本域财务或管理员每日导出、核来源与完整性、缺账追补、差异留痕；无人负责不放行 |
| 运维与开发 | 单实例单 worker，确认容量、监控、告警分域、故障值班、恢复时间与数据损失目标。先验证还原及绑定，统一应用、CLI 与任务版本；服务端注入凭据，前端无秘密。监控 402/429/503、延时、闸门、冻结、日志损坏、重复通知、对账缺口及采购余额 |
| 发布负责人 | 仅说明：HTTPS 同源、可信代理、禁缓存私有内容，公共静态及工作区深链做 SPA 回退；`/api`、`/v1`、`/healthz` 不回退 HTML，SSE 禁缓冲；隔离 `/mock`、`/payments/mock` 及测试驱动。先启动数据库并只读验证，再单实例启动核对恢复、水位及健康，最后受控开放；回退反序停写。阶段 6、9 及 MT-G/H 分别立项 |

## 验收证据索引

| 关注点 | 验证入口与判定 |
|---|---|
| 公开入口与身份 | `site.spec.ts` 公开五页、复制、回退、五种角色重入；`tenants.spec.ts` 用网页链接及独立本机码，`portal.spec.ts` 邀请、改密、停用；`test_tenants.py` 竞争与失败回滚。首管不是预置企业成员邀请 |
| 主体隔离 | `test_mt_b.py`、`test_mt_c.py`、`test_mt_d.py`、`test_mt_e.py` 分别涉及身份和授权、采购及物理池、价格版本及队列复核、资金报表和恢复；`tenant-enterprises.spec.ts`、`tenant-catalog.spec.ts` 核对同名与共享名额。按服务端会话、Key、受控任务各自作用域验证，不把菜单隐藏当作授权 |
| 同笔主线 | `tenant-finance.spec.ts`、`stage8h.ts`，独立浏览器上下文；A1 充值原单→已核验通知和唯一入账流水，网关请求号→已结算冻结、扣费流水、企业与租户用量；按企业与单笔窗口核报表，按独立假上游事实核批次、差异和复核事件。平台仅看总数，自营隔离由 `test_financial_reports_and_daily_isolation` 另验 |
| 计量与并发 | `test_stage8h.py` 使用独立账户核两种 SSE、缓存、缺 usage 和断流及跨日冲正；`test_captured.py`、`test_metering.py`、`test_billing.py`、`test_admission.py` 检查原始形态、取消、原子预扣和闸门；`test_mt_e.py` 检查双冻结、轮换和失败回滚 |
| 对账与恢复 | `test_comparison.py`、`test_daily.py`、`test_mt_e.py` 另验标识不确定、重复、同内容异域、来源、日锁、缺文件、CLI 和复核；`test_journal.py` 错绑与损坏保护；`rehearsal_8h.py` 独立库演练。授权赋予新用途、自动解冻或补扣均非验收手段 |
| 可用性 | 原浏览器组、Vitest 和 8H 组合检查键盘、表格局部滚动、等待、空态、错误、重提、退出及慢响应。桌面/平板/手机均指 Chromium 视口模拟，不宣称真机、全浏览器或高可用认证 |

## 候选版本及命令

2026-12-26，`master`，HEAD `7333e19` 加工作区（含未跟踪程序）。候选指纹 `f47f082ddcc0de47cd26936018baab2d249222ab139a95f7cdb7a21faf16eb83`：仓库根目录 `git ls-files -z --cached --others --exclude-standard -- app scripts tests config frontend pyproject.toml uv.lock alembic.ini | grep -zvE '(^|/)\.env' | sort -zu | xargs -0 sha256sum | sha256sum`。隔离副本按清单逐文件验证。交接及结果文档不参与运行指纹。Python 3.12.3、uv 0.13.10、pytest 9.2.0、Ruff 0.17.6、PG 16.16、Node 24.21.0、pnpm 10.15.1、Chromium headless shell 1248（156.0.8078.4）。

- 默认 15173/18088 占用，未接管；浏览器 `PORTAL_ALT_PORTS=1` 使用 15174/18089。分别设全新私有 `PORTAL_TEST_DIR`，关闭 trace；`frontend/` 依次执行 `pnpm test:e2e`，再分别设置 `PORTAL_EXERCISE=cd`、`ef`、`site`、`8h` 执行同一命令。8H 专用图在 `var/preview/8h/`，仅本机、不入库。
- 全量命令 `uv run --offline pytest -q -rs --tb=short`。PG 使用本次临时集群 `127.0.0.1:55928/h8rc_test`，逐轮先确认集群数据目录并由 pytest 重建；SQLite 在另一相同代码副本且不设 `TEST_DATABASE_URL`。`uv run --offline pytest --collect-only -q`：原 613 项全部保留，新增 6 项，共 619 项。执行 `uv run --offline ruff check .`、`uv run --offline ruff format --check .`，仓库执行 `git diff --check`。前端 `pnpm install --offline --frozen-lockfile`、`pnpm typecheck`、`pnpm lint`、`pnpm test --maxWorkers=1`、`pnpm build`。

### 开发期与额外演练

- 新增 PG 两类 SSE、缓存、断流、估算 5/5（0），跨日 1/1（0）。原价输入 37 输出 50 扣 711 微元；仅末块 usage 样本扣 723；缓存输入 1830 命中 1792，581.52 微元一次取整至 582；上游断流 0、缺用量估算标待核。对原消费仅将冲正入账钟设为次日北京时间零点，原日净额 711、次日 −711、乙方不变，重复冲正预览 409。
- PG 恢复首轮失败（1）：驱动读取 `tgenabled` 为非文本，核实触发器后显式转文本并同时检查只追加定义；第二轮（1）默认 TestClient 非回环被 403 正确拒绝，改用回环客户端，不改业务限制。补齐未决通知和冻结，复测 1/1（0），独立库前置检查后再验 1/1（9.98 秒，0）。Ruff 初检有长行和新增测试导入排序，均已修正。
- 还原后与来源 40 张表及触发器一致，原样还原独占日志；普通启动拒绝，原绑定应用两次启动，甲一企 9.999289 元、冻结 0，甲二企迟到重复通知只入账 10 元一次；乙一企 9.999052 元，额外 1000 微元发送不确定冻结仍受保护。模型调用数始终为 2，原库及原日志未变。恢复目标已产生新写入，不具备直接回退条件。
- 8H 主线初测 1/1（0），补充原单、通知、已结算冻结、共享吊销和审计对象等断言后专项 1/1（0）。手验生成脚本按合成输入实际执行，网页与 CLI 解析两版摘要逐版一致且两版不同（0）。独立生产构建静态检查第一次使用未直接安装的 `playwright` 包失败（1），使用锁定的 `@playwright/test` 重跑，五页在 1440/820/390 直达和刷新，无整页横溢或经营/外部请求（0）。外部汇总脚本首次缺 `rg`，不影响前端原命令退出码，已用原日志复核并改为 `grep`。

### 未计入最终候选的两次回归

1. `6f10957a`：PG 三轮各 618 通过、1 live 跳过（0/0/0），SQLite 600 通过、19 跳过（0），前端冻结安装、类型、ESLint、Vitest 151/151、构建及 Ruff 两项均 0。Playwright 默认 13、CD 1、EF 1、site 4 均通过（0/0/0/0），8H 失败（1）。截图模式下运营首页从 820px 切到 390px 时，SVG 暂留 729px，文档宽度连续两帧为 760px，再两帧恢复 390px。仅图表容器增加 `overflow: clip` 限制重绘前旧尺寸；不隐藏页面滚动。保留当帧无溢出断言，增加 SVG 可见、宽度与容器相等及重绘后整页不溢出断言。带图专项 1/1（0）。
2. `e6bc0232`：PG 各 618 通过、1 live 跳过（0/0/0），前端冻结安装、类型、ESLint、Vitest、构建、五组浏览器和 Ruff 两项均 0，专库恢复 1/1（0）。SQLite 599 通过、1 失败、19 跳过（1）：`tests/test_metering.py:test_disconnect_while_queued_is_free` 期望 `needs_reconcile=False` 实得 True。日志为 `gate_outcome=queued`、499、扣费 0，说明客户端取消完成但服务端还未确认离队，释放占位后已获得槽位。参考 `test_no_leak_when_clients_leave_the_queue`，保持占位直到网关队列确实清空，并新增仅占位请求到达假上游断言。原计量、金额和待核断言不变，不修改运行时断开处理。两项定向 SQLite 连续 3 次各 2/2、PG 2/2（全 0）。更换候选，早期 `h8_test` 结果全部不计入 `h8rc_test`。

### 最终候选（UTC，2026-12-26）

| 项目 | 起止时间 | 实测 | 退出码 |
|---|---|---|---|
| 收集、Ruff 检查 / 格式 | 固定候选时 | 619 项与新增后的清单一致；195 文件格式合规 | 0 / 0 / 0 |
| PG 1 · h8rc_test | 04:44:57–04:57:25 | 618 通过、1 跳过（仅 live），723.80 秒 | 0 |
| PG 2 · h8rc_test | 04:57:25–05:09:33 | 618 通过、1 跳过（仅 live），704.37 秒 | 0 |
| PG 3 · h8rc_test | 05:09:33–05:20:04 | 618 通过、1 跳过（仅 live），612.98 秒 | 0 |
| 临时 SQLite | 04:45:29–04:55:11 | 600 通过，19 跳过，559.11 秒。18 项依赖 PG 行锁、并发、迁移或触发器，1 项 live | 0 |
| 独立 PG 恢复专项 | 04:55:36–04:55:59 | 1/1，20.58 秒，核对 40 表、只追加、未决事件和两次重启 | 0 |
| 离线冻结安装、类型、ESLint | 04:55:21–04:55:24 / 04:55:24–04:55:33 / 04:55:33–04:55:37 | 均通过 | 0 / 0 / 0 |
| Vitest 单 worker / 构建 | 04:55:37–04:58:06 / 04:58:06–04:58:26 | 16 文件 151/151；私有 Workspace 541.72 kB（gzip 176.13），保留超过 500 kB 提示 | 0 / 0 |
| Playwright 默认 / CD / EF | 04:58:26–05:06:37 / 05:06:37–05:07:15 / 05:07:15–05:08:23 | 13/13、1/1、1/1 | 0 / 0 / 0 |
| Playwright 官网 / 8H | 05:08:23–05:09:10 / 05:09:10–05:10:36 | 4/4、1/1，五组合计 20/20 无跳过 | 0 / 0 |

主线实测符合任务 §3 H2：A1 两账号余额均 9.999289、A2 10.000000、B1 9.999052，冻结 0；甲乙各一笔，平台增量 2/174 Token；净消费 711/948、估算成本各 474、估算毛利 237/474 微元。甲原日账匹配 1、无差异，重传复用，输出 50→51 后匹配 0、配对 1，唯一 `field_mismatch` 关联原请求和前序。复核对象与同域财务成功审计 ID、经办人、结论和批次一致，复核前后流水不变。单独冲正后甲净额 0、估算毛利 −474，原单和冲正互链，甲二企及乙方不变；同企另一人吊销后原 Key 401，无新增用量。

本机保留 `var/preview/8h/` 的 login、operations、enterprise、audit 各 1440/820/390 及 ef-report 1360/390 共 14 张。缩略检查发现 `reports-*` 抓取时管理员已切到账号管理，不作为报表证据、不交付该组；报表采用切换前的 `ef-report-*` 和金额断言，不宣称有平板报表截图。所有图只含本机合成数据，不对外发布。

**结论：最终候选本机工程回归通过，负责人已确认手验通过，验收版本 `0254da5`。** 最终代码清单复核一致，Git 空白及相对链接检查通过。专用集群已关闭，本轮隔离工作目录、备份还原副本及两次专项的独立门户目录已清理。未接触业务库、真实支付或上游；无上线授权。
