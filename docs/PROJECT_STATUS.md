# 河北OPC Token平台｜新会话交接

**当前：[8J](../STAGE-8J-TASKS.md) 本机隔离验收通过（2026-12-30，D-085）。HEAD `3d570c0` 加未提交工作区，运行指纹 `d4c0ca7a`。尚未授权云端部署、上线或下一阶段开发。**

## 8J 负责人手验交接（2026-12-30）

- [手验记录](8J_ACCEPTANCE.md) 与 [操作手册](8J_OPERATIONS.md)：8.10.5 安装 → 前端单升 8.10.6 → 联合备份恢复 → 整包 8.10.6 → 回退 8.10.5，新增租户保留。最后前后端均 8.10.5、库 0015、ready、四份备份、无活跃告警。运行指纹与 12 月 26 日工程候选一致，本次仅核对输出与文档，未重跑历史回归。
- **负责人手验环境与下文已清理的工程环境不同**。最后报告仍在运行，未授权清理；目录及密钥位于临时存储，不保证重启后保留。不要重建、删除、接管或复用，先与负责人确认保留期限。聊天中曾出现已使用的一次性码，不转录、不复用。
- 下一步建议（未立项）：先对备份失败告警做反向验证，确认未成功补备时普通 tick 不会误报恢复；随后评审受限云端预发布条件，重点核对访问边界、证书、独立备份和恢复密钥、主机重启及值班责任。只讨论方案，云端操作另批。

## 8J 本机交接（2026-12-26）

- 先 `git status -sb`、`git log -1 --oneline`，保留未跟踪任务书、工具、测试及全部文档。按 [AGENTS](../AGENTS.md) 接手，结合 [D-083、084](DECISIONS.md)、[操作手册](8J_OPERATIONS.md)、[验收记录](8J_ACCEPTANCE.md)；下方旧会话提示不再作为待审授权要求。
- `deploy.sh` → `deploy/manage.py`、`deploy/recovery.py`、`deploy/monitor.py`；本地 OCI、双包 8.10.5/8.10.6、Compose 独立网络、测试 CA、Nginx、单实例单 worker、身份限定运行。空目标安装到 `0015`；不识别的旧库和 EF 库拒绝。仅同 schema 兼容应用回退，不还原旧账。没有业务逻辑、前端、迁移、依赖锁或开发 Compose 变更。`tests/rehearsal_8h.py` 复用原断言，8J 合成资金与容器恢复分开。
- 负责人从 [README](../README.md) 的 8J 开始；`var/8j/packages/` 仅本机，`var/preview/8j/d4c0ca7a/` 四张图不入库。部署浏览器、独立安装与更新、升级故障、维护中重启、定时触发及恢复见验收记录。外置使用一次性 TLS 模拟器，非真实托管库。真实云主机、生产域名证书、真实经营、异地恢复、跨引擎切换和对外发布均未批准。未验收不进入后续阶段，不提交或推送。

### 8J 回归与下一步

- `d4c0ca7a` 自建 PG16 / 本机 TLS 模拟外置两套均从空目标安装、复跑、HTTPS 验证、8.10.5 → 前端 8.10.6 → 整包 8.10.6 → 兼容回滚 8.10.5，数据库逐表摘要不变。独立 PG16 的 8H 恢复 1/1、8J 含非空结算日志加密恢复与双重启 1/1、Nginx TLS 流式 5/5，另验排队与迁移故障 2/2。`tests/rehearsal_8j.py`、`tests/stream_8j.py` 为显式运行，不计入默认全量。
- 最终独立回环 PG16 `opc8jrc_test` 连续三轮各 625 通过、1 live 跳过，694.81 / 662.60 / 632.84 秒，退出 0 / 0 / 0。两套专用集群与临时源码、恢复密钥及备份均已停止或清理。SQLite 607 通过、19 跳过；Ruff 检查与格式、冻结安装、类型、ESLint、构建通过，Vitest 首次 1 项超时后按原设置重跑 153/153，五组 Playwright 13+1+1+5+1=21/21。Workspace 541.72 kB 体积提示。所有安装项目及本轮独占容器网络与卷已退出清理，无常驻定时器。接手请先区分：下文旧构建阻断已解除，早期版本包不得用于手验。

### 8J 构建阻断历史（已解除）

2026-12-26：WSL Ubuntu 24.04、Docker Desktop 27.5.1、Compose 2.32.4、BuildKit 0.18.2。首次导出摘要错误、默认 FROM 解析无法证明离线，曾封锁入口。已切换本地 OCI，旧镜像 8.10.0～4 和早期临时目录已清理。以下是授权前存档。

## 8J 新会话交接（2026-12-26）

1. 先核实 `git status -sb`、`git log -1 --oneline`。起草前工作区干净，随后只改文档。保留现场改动及未跟踪任务书。本轮未启动服务、检查 Docker 运行环境或运行回归；下方均为历史基线，不是 8J 结果。
2. 依次看 [AGENTS](../AGENTS.md)、本页、[PRD](../PRD.md)、[上游事实](UPSTREAM_NOTES.md)、[8J 原文](../STAGE-8J-TASKS.md)、[阶段 8 §5～6](../STAGE-8-TASKS.md)、[8H 恢复与上线阻断](8H_ACCEPTANCE.md) §恢复及部署前检查、[决策](DECISIONS.md) D-070、079、081、082。按需查 [迁移规范](MULTI_TENANT_MIGRATION.md)、[EF 入口](MT_EF_ENTRIES.md)、[公开清单](8G_CONTENT.md)、[README](../README.md)；不重载历史测试日志。
3. 核查 `docker-compose.yml`（仅开发库）、`app/main.py` 的经营绑定与恢复、`app/config.py`、`app/api/health.py`、`app/core/journal.py`、`scripts/identity.py`、`tests/rehearsal_8h.py`、前端路由及锁文件。迁移头 `0015` 不代表现场库版本。预检不能启动应用，严禁解除 EF 保护或将演练程序打包为生产入口。
4. 先完成 §2 六项审核。获明确开发授权后按 §6 顺序先核查本机隔离能力与离线依赖，不能证明隔离就停下。只验证本机交付工具；实际云端预发布、生产经营、真实备份目的地和对外发布另审。未确认云厂商、服务器、域名、CI 和运维权限，不需要索取真实凭据。

### 新会话提示词（仅负责人审核通过并决定授权开发后复制，文档本身不是授权）

> 请接手河北OPC Token平台 8J。8I 我已验收通过，基线 `3d570c0`。先核实 git status -sb 和 git log -1 --oneline，保留全部已有修改及未跟踪任务书，按 docs/PROJECT_STATUS.md 的 8J 顺序阅读原文。我确认 STAGE-8J-TASKS.md §2～6，明确授权仅本机隔离开发、范围内修复、部署演练和完整回归。先简述实施顺序，核实本机 Docker 上下文、资源归属和离线条件，满足条件后按 §6 直接实施。单实例单 worker，先验证联合备份恢复再放开升级，不绕过 EF 绑定、迁移或资金保护。遇到重大冲突、隔离不足或需要新增权限先停下说明。交付实际结果、失败与跳过、手验步骤及交接。不要连接云服务器、业务库或真实服务，不发布镜像、不部署公网、不改宿主机全局配置、不提交或推送 Git，不启动阶段 6、9、MT-G 或 MT-H。默认单智能体，中文沟通。

## 8I 本机交接（2026-12-26）

负责人已确认本机手验通过，版本 `3d570c0`。以下为 8I 历史结果，不是本轮回归。

- `frontend/src/Router.tsx` 精确识别 `/models`，`site/Site.tsx` 六项主导航，`Guide.tsx` 计费引导。`site/Models.tsx`、`Models.module.css`、`modelNames.ts` 独立懒加载，无新依赖。筛选在正文，现有文档及后台侧栏不变。仅名称中的 ASR、TTS、Image、Video、I2V/R2V/T2V、MT、LiveTranslate、reranker、Chat 作用途提示，其余未分类；系列不表示厂商归属。晓伴 MoMa 公开 HTML 未提供主区，无脱敏参考图，无法证明一致。
- 版本：前端 `src` 与 `e2e` 两目录文件按仓库相对路径排序，依次拼接路径、NUL、文件字节的 SHA-256 为 `e0273b8afc778935524c37a629b595bbbded972293a86d64e8cf4caf76cd948f`。§6 独立拆分 88 行 → 92 项 → 87 名，8 页末页 3 条；四组搜索 9/2/4/5。生产 Models JS 6.47 kB 含全部名单，入口、Site、Home、Guide 均不含名单；私有 Workspace 541.72 kB 仍有体积提示。
- 隔离：从 HEAD 导出无 `.env` 的独立源码副本，前端叠加工作区 `src`、`e2e` 和任务书。`env -i` 仅保留工具路径及 HOME，显式内存 DATABASE_URL、空上游凭据及告警、禁 live 和真实支付；仅本机模拟。后端无改动，分别 `uv run --offline --frozen pytest -q`：专用临时 PostgreSQL 16 数字回环 `portal8i_test` 一轮 **618 通过、1 live 跳过**（603.01s，0，已停止）；SQLite **600 通过、19 跳过**（478.19s，0，18 项依赖 PG 和 1 live）。不是 8H 三轮复用。
- 前端 `npx --offline pnpm@10.15.1` 执行 `install --offline --frozen-lockfile`、`typecheck`、`lint`、`build`、`test --maxWorkers=1` 分别 0；Vitest **153/153**。首次生产预览临时限制 10 秒，广场切换计费时超时（1，原公开页通过）；初图发现 320px 品牌末字换行，调整页头间距并优化系列图形。

- 首次修复后生产预览 2/2（0）；筛选图中输入框焦点线压住搜索图标，改为整框焦点。新副本重做上述冻结安装、类型、lint、构建和单 worker 单测，均 0，仍为 153 项。生产包逐个检查 87 个全名只出现在 Models JS（0）。`API_ORIGIN=http://127.0.0.1:1`、`vite preview --host 127.0.0.1 --port 15236 --strictPort` 无后端，临时 Playwright 配置运行 `site.spec.ts` 的广场及公开直达、附加长名称/键盘/存储检查 **3/3**（0），再验五页逐项进入、返回、跳到正文及剪贴板缺失 **1/1**（0）。不计入五组回归。1440、820、390、320px 首屏和筛选、空态共 6 张 PNG 复查于 `var/preview/8i/`，不入库；另测 1051、1001px 长标题。默认和已登录均不应查询经营数据。

- 最终 `uv run --offline ruff check .`、`uv run --offline ruff format --check .`（196 文件）均 0。Chromium headless shell 1248，15173/18088，`pnpm test:e2e` 默认及 `PORTAL_EXERCISE=cd`、`ef`、`site`、`8h` 分组新建环境串行，焦点修正前后两次均 **13+1+1+5+1=21/21**，各组退出 0，无跳过。保留五页原禁词和网络断言，加测所有分页、组合筛选、复制成功/拒绝和五身份返回广场。Git 空白及相对链接检查 0，临时 PG 已清理。负责人随后确认手验通过，见 D-082。

## 8H 已验收历史基线（2026-12-26）

- 最终指纹 `f47f082d`（完整值、时间、失败修复见验收记录）。独立本机 PostgreSQL 16 `h8rc_test` 连续三轮各 **618 通过、1 live 跳过**，退出 0/0/0；SQLite **600 通过、19 跳过**（18 PG 专项及 live）。独立 `0015` 40 表备份还原和两次重启 1/1。Ruff 检查和格式、前端离线冻结安装、类型、ESLint、Vitest **151/151**、构建、Playwright **13+1+1+4+1=20/20** 均 0。私有 Workspace 541.72 kB 体积提示仍在；Chromium 1248 备用端口，本机脱敏图 14 张在 `var/preview/8h/`，不入库。专用临时 PG 已停止并清理。

- `frontend/playwright.config.ts` 单独选择 `8h`，`frontend/e2e/tenant-finance.spec.ts` 复用 EF，`frontend/e2e/stage8h.ts` 加入独立假上游事实与财务复核审计。`tests/portal_server.py` 和 `tests/fake_upstream/stage8h.py` 仅 `ef` + `PORTAL_8H=1` 使用专用非流式样本。`tests/test_stage8h.py` 增加 6 项完整回归；`tests/rehearsal_8h.py` 是显式专库恢复演练，不在默认收集中。`Overview.module.css` 修正窄屏重绘前图表暂时横溢；`tests/test_metering.py` 保持占位直到服务端确认排队取消并加强零转发断言。未改后端业务实现、迁移、资金或权限规则。
- 手验按 README 最上方 8H 步骤，禁止用 EF 固定历史样本代替同笔核对。负责人已确认验收通过，见 [验收记录](8H_ACCEPTANCE.md)。

## 8H 授权前交接存档（2026-12-26，以下提示词已由 D-079 取代）

1. 先查 `git status -sb`、`git log -1 --oneline`。交接前工作区干净，HEAD `7333e19 8G completed`；本轮只改文档，未提交。以现场为准，保护未跟踪任务文档和已有改动，不使用经营报表截图。本轮只核对文档、引用、代码入口及 Git 范围，未跑测试或操作数据库。
2. 阅读 [AGENTS](../AGENTS.md)、本页、[PRD](../PRD.md)、[上游事实](UPSTREAM_NOTES.md)、[8H 原文](../STAGE-8H-TASKS.md)、[阶段 8 总纲](../STAGE-8-TASKS.md) §4～6、D-065～078。按需查 [EF 入口](MT_EF_ENTRIES.md)、[官网清单](8G_CONTENT.md)、[迁移规范](MULTI_TENANT_MIGRATION.md)及 [README](../README.md) 前两组手验；不重复加载全部历史日志。
3. 先审 8H §2 六项与 §3～4 门槛。重点核实 `frontend/e2e/tenant-finance.spec.ts:107` 已覆盖的项目与同笔日账、复核、审计之间的缺口；`site` 组为 seed，不是 EF。主线需明确 EF 模式，首管双凭证、受控采购审批、模型调用及恢复演练不能伪装为网页能力。`tests/portal_server.py` 的临时环境不适合直接重启验证持久性。无证据不得宣称匹配或恢复通过。
4. 历史基线和环境见下。8G 时默认端口被占用，曾用 `PORTAL_ALT_PORTS=1` 和 Chromium headless shell 1248，需重新核对。8H 获批后最终候选 PG 连续三轮重新计数，临时 SQLite、Ruff、前端全套、四组既有 Playwright + 新闭环均保留。阶段验收与上线决定分开。

### 新会话提示词（可直接复制）

> 请接手河北OPC Token平台阶段 8H 集成与整体验收。8G 已由我验收并提交 `7333e19`。先核实 git status -sb 和 git log -1 --oneline，保留全部已有改动，再按 AGENTS.md、docs/PROJECT_STATUS.md 的 8H 交接顺序阅读原文，重点审核 STAGE-8H-TASKS.md 和 D-078。请先用中文简述六项建议、现有覆盖与缺口、同一笔消费如何串联日账复核与审计、备份恢复及完整回归安排。当前仅审核方案，不改代码、不启动服务或执行验收，等我确认并明确授权后再实施。8H 不是 MT-H，不操作业务库、不调用真实上游、不接真实支付、不部署、不提交或推送 Git。

## 8G 已验收历史基线（2026-12-26，`7333e19`，非 8H 回归）

- 先查 `git status -sb`、`git log -1 --oneline`，勿覆盖未提交改动。按 [AGENTS](../AGENTS.md) 阅读 PRD、上游事实、8G 原文、阶段 8 §4～6、D-076～077、[公开清单](8G_CONTENT.md)。[手验入口](../README.md) 分无后端和登录两种，后者仅本机独立合成环境。经营报表截图不作素材、不入库。
- `frontend/src/main.tsx` 启动时清理激活与重置片段。`Router.tsx` 将五个公共路径交给 `site/`，其余按需加载 `Workspace.tsx` → `App.tsx`。`/workspace` 恢复身份并分发；登录及三工作区可返回官网。公共页面不查身份、企业、模型或报价，不保留私有查询客户端。按方案 A 不列模型与数字价格；企业登录看「模型与售价」。未改后端、迁移、账本、计费或部署。
- 桌面、窄屏视觉样张自查后修复立体图顶部裁切。最终脱敏图在 `var/preview/8g/`，五页各 1440 / 390px，目录不入库。生产静态服务独立检查（退出 0）：仅提供前端文件，不启动或代理后端；五页直达、刷新，320/390/720/820/1024/1440px 无整页横向溢出，未发 fetch、XHR 或对外请求；查 HTML、实际加载的 JS/CSS 及公开来源，无私有经营内容。首页只加载 HTML、入口 JS/CSS、Site JS/CSS、Home 和 useAnchor，不加载 Workspace、报表或图表库。另查 19 个链接与锚点、重复 ID、curl 语法和 JSON、Python AST（流式和非流式，退出 0）；不执行模板。
- 本轮后端在两个不带 `.env` 的独立源码副本运行（8G 未改任何 Python 文件），内存库兜底、关闭 live 和外部告警，仅假服务。临时 PostgreSQL 16 集群启动后核对数据目录及数字回环专库 `portal8g_test`，全量 **612 通过、1 跳过**（live，492.40 秒，0），已关闭并清理。另一副本临时 SQLite 全量 **594 通过、19 跳过**（18 项依赖 PG 行锁、并发、迁移或触发器，另 1 项 live，473.42 秒，0）。8G 不要求 PG 连续三轮，8H 另审。
- 开发期：默认 15173/18088 已占用，首次官网 Playwright 启动拒绝（1），未接管原服务；切换 15174/18089 独立启动通过。新增慢请求测试首次 4 通过 1 失败（1），装饰图标使读屏名称变成 “home 返回官网”，标记图标对读屏隐藏，按原精确名称复测 5/5（0）。

- 前端最终 pnpm 10.15.1 离线冻结安装、类型、ESLint、构建、Vitest 单 worker（16 文件 **151/151**，新增 5 项）分别退出 0；Ruff 检查 / 格式（190 文件）、Git 空白与文档相对链接检查均 0。生产入口 JS 268.30 kB（gzip 85.96），Site 3.24、Home 8.23、useAnchor 0.29、Guide 14.72 kB；私有 Workspace 541.72 kB（gzip 176.12），仍有超过 500 kB 的构建提示，不在官网首屏请求。生产预览三端实测跳到正文、导航、卡片、返回及减少动效模式（0）；按主按钮文案实际边界估算文字背景对比度，四种宽度均超过 4.5:1。

- 最终 Chromium headless shell 1248，备用回环端口，四组各自新建环境、串行执行：原 **13/13**、CD **1/1**、EF **1/1**、官网 **4/4**，分别 0 / 0 / 0 / 0，无跳过。官网组 `PORTAL_EXERCISE=site` 使用原合成身份启动器；检查公共网络隔离、无后端读取、导航与复制、五角色登录及重进、退出后后退。原 8E 邀请助手抽出共用，原断言保留。负责人已确认手验通过；8H 另审。

### EF 最后核验结论

负责人确认除经营报表疑问外其余验收通过，并要求核实无误即转下一阶段。本轮按截图、`MT-EF-TASKS.md` §6、`app/core/insights.py`、`app/core/margin.py` 和 `frontend/src/Reports.tsx` 核对：2026-12-20～26 的甲方冲正前单笔，输入 37、缓存 0、输出 50，合计 87 Token；净消费 711 微元、估算成本 474 微元、估算毛利 237 微元、毛利率 33.33%，一致。`0.00071100` 用量金额和 `0.000711` 实扣是本笔同值不同精度。按客户汇总只纳入区间有用量或消费账务的企业，不含仅充值的甲方二企。企业总数看客户管理，已入账充值看模拟订单/资金流水，余额合计看资金管理；不能仅凭截图证明充值与余额。若核对冲正后，须包含冲正入账日，原图冲正为 0。无需修改计费或报表代码。本轮只做核验和文档，不把历史结果当新回归。

## MT-E + MT-F 已验收基线（2026-12-26，现已提交 `99d8b27`）

- `PORTAL_EXERCISE=ef` 为独立本机入口。`Operating` 接应用账户、冻结、只追加流水、幂等结算、模拟商户、原版本通知与恢复；`report_scope.py` 隔离报表、复核和采购快照。S 原目录兼容，甲乙初始零余额，重新保存策略和新签企业 Key；网页不依赖 Key 资金权限。普通/旧模式不接管 EF 数据。CD 测试钱包不迁入。详见 [E 前置关卡及逐入口清单](MT_EF_ENTRIES.md)。
- 额外 PostgreSQL 16 独立演练（退出 0）：合成 S/A/B、4 企业、4 把 Key、4 策略，`0013` 的 31 表 `pg_dump` 后独立还原两份，核对同水位摘要和逐企业金额，错库拒绝（预期 1），`applied`、`already_applied` 只生成一份回执；旧会话撤销，非空降级拒绝，原副本未变。另验 S/A/B 新建同名企业及同名模型，分别扣 474/711/948 微元，本域 CLI 录入快照、单域低余额告警、重启后余额与净消费保持（0）。无真实支付或上游调用。
- 开发期失败记录：E 关卡见入口文档。F 初次 PG 定向 2 个审计用例在北京时间跨日取了 UTC 日期（退出 1），按原北京时间窗口构造查询，原断言保留。初次全量旧库演练误查当时不存在的 `operating_scopes`，PG 608 通过、2 失败、1 跳过，SQLite 590 通过、2 失败、19 跳过（均退出 1）；调整为历史库走原已核验自营绑定、EF 必须显式经营范围。定向 23 项、补充关卡 43 项及 SQLite 12 项通过（0），最终回归从零计数。新增发送授权持久证据，无法确认未发送的冻结不自动释放。
- F 前端首次定向旧控制台查询顺序及快照弹窗可见性失败（1），保留原断言，按实际能力查询并等待弹窗显示。浏览器专项初次上传按钮与说明重名（1），改精确按钮；旧浏览器用例首次 12 通过、1 失败（1），恢复旧 S 提示、EF 保留租户文案。前端最终离线冻结安装、类型、ESLint、Vitest 单 worker **146/146**、生产构建分别退出 0，主包 810.27 kB（gzip 261.67 kB），仍有体积提示。Playwright 原 13、CD 1、EF 1 分三组 `13/13 + 1/1 + 1/1`，各退出 0，桌面/390px 脱敏验收图 `var/preview/mt-ef/delivery/` 不入库。

- 本机手验脚本冒烟：首次辅助驱动未带激活 CSRF 被拒（1），补齐 Origin 和 CSRF 后使用 `tests.portal_server`、两家新激活企业账号、README 核价脚本与模拟收银，实测各自模型列表 200、甲乙 Key 余额权限 200/403、两边零余额 402 → 充值后 200、余额 9.999289/9.999052（0）。
- 补充隔离 PostgreSQL 演练（0）：EF 不同会话不能盗用预览；跨北京时间日消费冲正只抵减次日，另一租户不变。无授权上下文的混库报表无法取得 EF 行；CLI、网页并发提交同域合法空日账，只形成一个批次且没有差异。检查旧名额不作测试余额；申报来源不代表证明厂商账号，缺失/未知须人工复核。本批未接外部告警，低余额验证为本机日志。真实支付、公网、联调、在线拉账仍未授权。
- 独立重启演练（0）：模拟结算写库中断，关闭并重启应用两次，第一次按原日志结算、第二次重放同一记录不重复收费；刻意替换企业归属的记录保留待核、禁止回收，未重发上游请求。README 中三套合成日账已用服务端解析器实际验证，相同内容摘要一致、变更版不同。
- 最终候选独立本机 PostgreSQL 16 `mtef_test` 连续三轮完整回归，每轮 **612 通过、1 跳过**（仅 live），468.56 / 471.80 / 457.61 秒，退出 0 / 0 / 0。逐轮重建，原 601 项通过基线增加 11 项。显式内存库兜底，禁外部告警、真实支付与 live；仅本机合成数据、假上游、隔离模拟。本次临时集群已停止并清理。
- 修复后临时 SQLite 全量 **594 通过、19 跳过**（18 项依赖 PostgreSQL 的行锁、并发、约束或迁移检查，另 1 项 live，退出 0）。Ruff check / format --check 188 文件以及 `git diff --check` 通过（均 0）。README 手验脚本语法、金额、来源 31 表与新增 9 表、文档链接及明文凭据模式已核对。历史手验复现见 [README 第三批](../README.md)，使用 `PORTAL_EXERCISE=ef`，不要沿用 CD 的 `cd` 模式。

## MT-C + MT-D 已验收基线（`f5c7f5b`，2026-12-25）

- `app/core/procurement.py`、`app/api/procurement.py`、`app/core/directory.py`、`app/core/proxy.py`。C 独立批准物理身份、限额、凭据版本与订购，D 租户目录、双价历史、按 Key 选路及发送前复核。`frontend/src/Procurement.tsx` 和现有目录、授权、控制台页面按能力裁剪。`0011` 的旧 S 资金只写限制仍在；旧 A/B 演练 Key 不补用途、不自动获权。已批准且复核的测试企业新签 Key 才能走 D 本机假上游。D 只在 `tests/portal_server.py` 的 `PORTAL_EXERCISE=cd` 或专项测试启用，普通启动不提供 D 调用。B 旧演示仍可独立运行，S 旧渠道和历史版本另存。
- `scripts/mt_cd.py` 只支持获准的停写本机 `0011` 测试副本，`mt-cd-preflight` 只读，`mt-cd-apply` 单事务，`mt-c-register` 独立审批；不能把旧映射当作新批次审批。`gwctl --tenant <S代码> models import` 必须明确旧 S。`0012` 为批内中间态，不单独投入使用。
- 独立临时 PostgreSQL 16 额外演练退出 0：合成 S、A、B 和四家企业，原有四把 Key、四条策略、两条价格历史。`pg_dump`/`pg_restore` 到另一库，23 表摘要、风险计数吻合；对错库的申请拒绝（预期 1），同水位审批 `applied`、`already_applied`，原库摘要未变，逐企业余额冻结及全库核对一致。另一个独立副本测试租户停用再启用：已发送按原价，旧队列取消；相同测试运行重启，移除 A 凭据仅 A 返回 503，B 独立调用，未重开账户；不注入测试驱动时两把 Key 都为 401，原经营表无 A/B 消费。未操作真实数据。
- C 前置专项记录见[入口文档](MT_CD_ENTRIES.md)。D 首次专项因测试将两位小数展示与整数文本比较失败（1），改为精确校验两位文本。开发期 Ruff 初检修正格式、导入和行长。第一轮全量 PostgreSQL 600 通过、1 失败、1 跳过，SQLite 582 通过、1 失败、19 跳过（均退出 1）：`test_disconnect_during_body_read` 的最小 ASGI 请求无 `app`，新认证提前报错。改由 `ProxyContext` 提供测试驱动，保留原 499 和日志断言；双库各复测断开及核价 2/2 通过（0），全量从零计数。

### 第二批历史验收数据（非本轮重跑）

| 检查 | 结果 | 退出码 |
|---|---|---|
| PostgreSQL 16 `mtcd_test`，修复后重置连续三轮 | 每轮 **601 通过、1 跳过**（仅 live）；451.03 / 426.31 / 420.01 秒 | 0 / 0 / 0 |
| 临时 SQLite 全量 | **583 通过、19 跳过**（18 项依赖 PostgreSQL 的并发、行锁、触发器及迁移检查和 1 项 live） | 0 |
| Ruff check / format --check | 检查通过，178 个文件格式合规 | 0 / 0 |
| pnpm 10.15.1 离线冻结安装 / typecheck / ESLint | 均通过 | 0 / 0 / 0 |
| Vitest 单 worker / 生产构建 | 14 个文件 **118/118**；主包 809.70 kB，gzip 261.51 kB，仍有体积提示 | 0 / 0 |
| Chromium Playwright 旧场景 / CD 专项 | **13/13 + 1/1**，两组使用新建隔离库；核对双价扣费、轮换、停用、权限及 1360/390px 截图 | 0 / 0 |

平台提示区分仅可本机调用和真实经营后，重新完成前端全部检查。`var/preview/mt-cd/delivery/` 下 `procurement`、`tenant-prices`、`exercise-account`、`platform`、`enterprise` 各有 1360 和 390 两张脱敏图，不入库。

- 本轮仅连接临时本机测试库，专用 PostgreSQL 16 临时实例已关闭并清理；`DATABASE_URL` 显式内存兜底、`RUN_LIVE_TESTS=0`、无外部告警与真实支付，测试只走本机假上游。另验独立 PostgreSQL 演练：甲乙模拟上游 401 分别生成本域告警、对外 503、零扣费并解冻；强制审计失败后目录修订不变，同一提交并发调价仅追加一版，乙方版本不变（退出 0）。
- 负责人手验反馈后修正企业策略保存指引和 Key 签发冲突提示；该次前端 Vitest **121/121**、类型、ESLint、构建和 Ruff 通过，未将此前数据库和浏览器结果当作反馈修复后重跑。负责人已确认 CD 验收完成。真实资质、厂商凭据、实付、缓存隔离及 TPM/RPM 仍不在验收范围内。

## 新旧架构不可混淆

- [PRD v0.3](../PRD.md) 与 D-065～067 定义目标，不是现状。平台管理经营租户，经营租户各自采购、统一定价、向下游企业收款。`customers` 仍是企业，`users` 是操作人，不能直接当成租户。企业内多账号共享资源，企业间余额独立。先前甲乙数据相同已确认是配置问题。
- 8F 已有四角色、管理端 `/admin`、企业 `/console`、受限自助 Key 和企业共享限流。管理身份已分域；EF 使用应用账本但只在独立合成环境模拟经营。任何主体均无真实经营上线授权。MT-A 已新增 `/platform`，独立平台身份只看批准汇总，自营另设租户管理员，不自动提升旧 `super_admin`。用户名和邮箱全局唯一，一个账号一个工作区。
- [MT-A 任务](../MT-A-TASKS.md) 只含主体、身份、企业锚点、邀请恢复、盘点与过渡封锁。六项建议及 D-068 方案 A 已确认，新增 `0010`。启用身份不等于开放经营。当前只支持日账文件自动比对，不支持在线拉取；充值仅隔离模拟。

## MT-A 已验收基线（2026-12-25，`e8c022f`，非本轮重跑）

- `app/api/platform.py`、`app/core/tenancy.py`、`scripts/identity.py`、`frontend/src/Platform.tsx`。首管链接和独立本机码分离（D-068）。平台、租户、企业工作区分离；MT-A 时外部租户仅开放身份和人员管理。只有本机核验的自营副本可保留旧经营入口。参见 [入口盘点与恢复](MT_A_ENTRIES.md)、[手动步骤](../README.md)。
- `scripts/mt_preflight.py` 及 `mt_apply.py` 仅用于停写的获批 `0009` 本机副本。预检零业务写入；演练合成双企业旧库、22 表原字段核对、旧链接撤销、重复应用、独立备份还原、故障回滚及非空降级拒绝。未操作业务库。原暂停前支付测试曾因配置顺序尝试默认连接；本轮始终显式使用内存库兜底和独立测试库，禁止复用 `.env` 业务连接。
- 独立本机 PostgreSQL 16 全量连续三轮各 **574 通过、1 跳过**（仅 live），退出码 0；另跑三轮首邀与登录停用竞争、并发映射和零管理员恢复专项，均通过。Ruff 检查与格式通过。
- SQLite 全量 **559 通过、16 跳过**（15 项 PostgreSQL 专项及 live）；冻结安装、类型、ESLint、生产构建通过。Vitest 并行时曾有会话失效用例超时，最终单 worker **84/84**，Playwright **12/12**（Chromium headless shell 1248，15173/18088）。主包 807.69 kB 仍有体积提示，脱敏截图 `var/preview/mt-a/platform-{1360,390}.png` 不入库。
- 额外本机演练：甲乙各自激活运营和财务，列表分页及跨域搜索隔离；自营停用后在途继续结算、队列返回 401 且零收费解冻；两次已核验的迟到模拟通知仅入账一次。网页新建的自营主体即使配置其 UUID 也不能启用经营。

## MT-B 已验收基线（2026-12-25，`bf834c1`）

- `app/core/tenancy.py`、`app/api/auth/sessions.py`、`app/db/repo.py`、`app/db/migrations/versions/0011_enterprise.py`：S 的经营兼容与 A/B 企业管理分离，按工作区及角色限权。受控演练允许同名企业、企业账号、Key、策略、受限自助和显式 CLI。A/B 不能转发、冻结、扣款或访问 S 目录、资金和经营报表。未配置 `MT_B_TENANTS` 默认不开放。`gwctl --tenant <代码>` 仅能选择本机已授权范围；企业和 Key 命令必填。全局唯一账号组合冲突按 D-071 审计及限流。
- `scripts/mt_enterprise.py`：旧 22 表审批和 `0010` 的 23 表审批分开。独立 PostgreSQL 16 合成双企业演练：`pg_dump`/`pg_restore` 到另一空测试库，23 表摘要及风险一致，正负余额、Key、策略原值保持，旧会话和链接撤销，重复应用只返回已有回执（退出 0）。还原库再加入 A/B，S 停用后两轮原结算重放、无主冻结回收、迟到模拟通知仅一次入账，S 原 1,500,000 微元 + 1,000,000 − 474 = 2,499,526，冻结归零，A/B 零余额无流水，全库一致（退出 0）。不代表业务库迁移或外部灾备验收。
- 浏览器演练：平台独立首邀核验后外部企业入口 403；本机加载授权后可开户，移除授权并重载返回 403。桌面/窄屏脱敏截图 `var/preview/mt-b/enterprise-{1360,390}.png` 不入库。RLS 未启用；未按域改造的模型、采购、支付、对账和快照仍限原核验 S，禁止多主体真实经营。

### MT-B 历史回归记录（2026-12-25，非第二批重跑）

最终候选在本机数字回环独立 PostgreSQL 16 新建临时集群、专用 `mtb_test` 上串行执行，逐轮重建测试库。默认业务连接显式兜底内存 SQLite，禁用 live、外部告警和真实支付，仅本机假上游及隔离模拟。已关闭该临时实例并移除本轮合成副本，未操作业务库。

| 项目 | 本轮结果 | 退出码 |
|---|---|---|
| PostgreSQL 全量第 1 / 2 / 3 轮 | 每轮 **581 通过、1 跳过**（仅 live），373.75 / 360.50 / 346.05 秒 | 0 / 0 / 0 |
| 临时 SQLite 全量 | **564 通过、18 跳过**（17 项依赖 PostgreSQL 的并发、锁、触发器和迁移检查，另 1 项 live） | 0 |
| Ruff check / format --check、Git 空白检查 | 均通过 | 0 / 0 / 0 |
| pnpm 10.15.1 离线冻结安装 / TypeScript / ESLint | 均通过 | 0 / 0 / 0 |
| Vitest 单 worker / 生产构建 | **92/92**，主包 808.85 kB（gzip 261.22 kB），仍有体积提示 | 0 / 0 |
| Playwright 全量 / 脱敏截图 | **13/13**，含新企业场景；`var/preview/mt-b/{platform,enterprise}-{1360,390}.png` | 0 |

修复历史（不计入最终三轮）：定向 SQLite 先后因独立测试应用未初始化邀请限流器、CLI 兼容参数、合成旧用户缺少非空密码占位失败（各退出 1），分别补齐并复测。开发期 Ruff 行长及导入问题已修复。前期 PostgreSQL 全量 573 通过、2 失败、1 跳过（退出 1）：用量联表起点不明确导致 503、旧首页单测未显式传自营范围；首轮 Playwright 11 通过、2 失败（退出 1）同为用量加载。明确用量联表起点、分页计数共用同一过滤查询，测试补入 S 作用域；专项通过后从零执行最终回归。未放宽历史断言。以上为当时工程验证，负责人验收另见 `bf834c1`，不含真实环境验证。

## 修改前先定位

- 后端 Python 3.12、uv、FastAPI、异步 httpx、SQLAlchemy、Alembic。入口 `app/main.py`，数据库迁移文件最新 `0015`（不是实际库状态）。`scripts/gwctl.py` 是运营 CLI。
- `MODEL_CONFIG_SOURCE` 默认 `yaml`（兼容旧配置，网页只读）；数据库模式必须先显式导入，切换与回退见 README 8C。`app/core/catalog.py` 负责统一目录、服务器端点校验、初始化和版本，`app/api/admin/catalog.py` 提供角色裁剪的目录与发布操作。不擅自转换实际库。
- 调用路径：`app/core/proxy.py` → `billing.py` 预扣 → `gate.py` → 流式/非流式转发 → `metering.py`、`pricing.py`、`app/db/repo.py` 结算。`app/core/journal.py` 恢复时不得按新价格重算。`margin.py` 报表读历史金额。注意 `gwctl` 模型校验及 `upstream_balance.py` 也有配置依赖。
- 前端 `frontend/`：React 19、TypeScript、Vite、Ant Design 5、TanStack Query、ECharts、pnpm 10.15.1。`src/App.tsx` 路由及权限导航、`api.ts` 请求封装、`ApiKeys.tsx` 模型选择；沿用现有中文界面。`Catalog.tsx`、`CatalogEditor.tsx` 为 8C 页面。启动见 README 开头 MT-E + MT-F，原双凭证核验见其后 MT-B，后文 8F 及更早命令仅供历史参考。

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
- `frontend/`：`pnpm install --frozen-lockfile`、`pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build`、`pnpm test:e2e` 和分别使用 `PORTAL_EXERCISE=cd`、`PORTAL_EXERCISE=ef` 的两组独立浏览器专项。无全局 pnpm 时用 `npx --yes pnpm@10.15.1`；旧验收用 WSL Chromium headless shell 1248，重查 `CHROMIUM_PATH`；备用 `PORTAL_ALT_PORTS=1` 使用 15174/18089，不接管已有服务。不要提交 `var/` 或构建产物。

## 后续路线

MT-B → MT-C+MT-D → MT-E+MT-F 已完成本机隔离验收。当前 **8G 官网与接入文档（已验收）→ 8H 集成与验收（已验收）→ 8I 官网模型广场（已验收）→ 8J 部署与运维（本机已验收）**。MT-G 在线拉账、MT-H 真实联调、阶段 6 继续暂缓。8G～8I 验收及 8J 任务书均不构成部署、支付、经营、真实上游或 Git 操作授权。
