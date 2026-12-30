# 8J 本机部署与恢复手册

**只用于已批准的独立 Linux 本机演练，不是公网或经营上线指南。** [验收记录](8J_ACCEPTANCE.md) · [任务书](../STAGE-8J-TASKS.md) · [迁移与资金保护](MULTI_TENANT_MIGRATION.md)。命令均在仓库根目录的 Bash 输入；同一位受控、非 root、可访问本机 Docker 的运维人员执行。Docker 权限本身是高权限，不能给网页、租户或不可信 CI。不要执行历史 README 的 DB 初始化、Compose 或演示命令来替代本流程。

## 1. 先确认能做什么

| 组件 | 本版做法 | 不满足时 |
|---|---|---|
| 主机 | Ubuntu 24.04 x86_64、Python 3.12、Docker Desktop Linux / Engine + Compose v2（实测 27.5.1、2.32.4，需支持 `!override`、`!reset` 与 containerd 镜像存储）。本机 `/var/run/docker.sock`，支持私有目录 Unix socket 跨容器挂载 | 停止。不能改用远程上下文、宿主网络或临时提权 |
| 工具 | OpenSSL、GnuPG、Git、uv、Node、npm、pnpm 10.15.1 缓存、Python 与前端离线依赖。构建用 Buildx 默认本机 docker 驱动，支持 `oci-layout://`；验收另需本机 PG 16 客户端和服务端、Chromium | 缺依赖由负责人单独准备，不自动下载 |
| 服务 | 私有目录中的 Python 回环中继 → Nginx HTTPS → 隔离网络 FastAPI 单 worker；数据库仅在独立 data 网络。Docker 不发布端口。中继只透传字节，TLS 在 Nginx 终止 | 只允许数字回环，不能用公网 IP、映射 Docker socket、开启多副本或把中继当云端负载均衡 |
| 业务 | 六个官网页、工作区、身份和租户管理。无生产经营绑定、无可调用模型、无收款。`/api`、`/v1`、`/healthz` 不回退页面；模拟路径不开放 | 不能因想验证扣费而注入演示配置、生产 Key 或清除 EF 行。平台不是自营管理员 |
| 数据 | 新空库 → 受控迁移至 `0015`，40 张应用表。自建 PG 独占命名卷；外置只接受本机专用受控模拟器。每个库有独占 `journal/`、`inbox/`、版本和维护状态 | 任何旧库、未知非空库、已有 EF 范围或日志不明，拒绝接管；不提供自动升级旧库、降库、补账或强制解冻 |

宿主建议至少留 4 GiB 可用内存、10 GiB 磁盘并另外核算 Docker 虚拟磁盘、容器临时空间、`/tmp`、数据库增长及两处保留数量。工具的 2 GiB / 1 GiB 检查是最低拒绝阈值，不是容量保证。部署适合小型合成库；还原会读入逻辑归档，清点按表聚合，不能外推大库容量。使用无 `.env`、不继承真实连接和代理变量的副本。检查 `docker context inspect --format '{{.Endpoints.docker.Host}}'`、`docker compose version`、`docker buildx inspect default`、`docker ps -a`、`docker network ls`、`docker volume ls`，不打印完整 inspect、环境、密钥和应用原始日志。保留原 `aiagent` 项目及其卷。

## 2. 准备一次独立验收

在独立终端执行。下列命令创建专用私有目录，**重进终端时不要重新生成路径或密钥**；自行安全记录目录，不把路径和口令混在一起分发。`OPC_CHANGE` 是非敏感变更编号，不是授权依据。新版本的信任摘要须来自独立审批渠道，不能从收到的包里复制摘要当作批准。本页两条摘要只批准本轮本机合成验收。

```bash
set -eu
umask 077
unset DOCKER_HOST DOCKER_CONTEXT DOCKER_CONFIG BUILDKIT_HOST BUILDX_BUILDER
unset COMPOSE_FILE COMPOSE_PROJECT_NAME HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export OPC_HOME="$(mktemp -d /tmp/opc8j-hand.XXXXXXXX)"
export OPC_SECOND="$(mktemp -d /tmp/opc8j-copy.XXXXXXXX)"
export OPC_RECOVERY_FILE="$(mktemp -d /tmp/opc8j-key.XXXXXXXX)/secret"
export OPC_CHANGE=hand-001
openssl rand -hex -out "$OPC_RECOVERY_FILE" 48
mkdir "$OPC_HOME/packages"
cp -a var/8j/packages/8.10.5 var/8j/packages/8.10.6 "$OPC_HOME/packages/"
printf '%s\n' '{"8.10.5":"d3445d0c966f37224bb6a1e89b9a6f717d87f496efe0f90efaf582add2b5cfe5","8.10.6":"97f9f9cb3d102eb6237be447866a335786bbc34ab9bef322c5a3ea1b85aa290d"}' > "$OPC_HOME/approved.json"
./deploy.sh load 8.10.5
./deploy.sh load 8.10.6
```

`var/8j/packages/` 是本机留存的两套约 58 MiB 镜像归档及配套静态包，**不入 Git**。`load` 只导入验真后的单个无标签 API 镜像，不连接镜像仓库。基础镜像预装，逐一核对 `deploy/build.py` 的 `BASES`，特别是 PG 和 Nginx。若包不在本机，先按第 7 节重新构建并独立核对新摘要，不沿用旧批准。所有 `OPC_*` 路径必须为本用户所有、绝对、非链接、目录 0700、文件 0600；第二位置和密钥在环境之外且相互分离。密钥须单行高熵，不可用普通登录密码。实际运维应把密钥保管和备份保管分权；本机两个目录不代表异地容灾。

**仅复验模拟外置库时**，用另一套全新目录，装载后、安装前先执行 `python3 -I tests/provider_8j.py`，以下两条命令追加 `--port 19443`。此测试程序在独立 internal 网络新建 PG16，TLS verify-full、独立 CA、运行和迁移连接分别校验；`db` 服务变为客户端，部署程序不创建、删除或启动外置数据库。模拟端是临时内存库，停掉模拟端会丢数据，绝不可用作持久外部服务。这个协议要求受控测试绑定、空目标和初始化角色授权，不支持任意填写外部 DSN。不要把模拟器装进正式镜像。

## 3. 安装与首管手验

```bash
./deploy.sh check 8.10.5
./deploy.sh install 8.10.5
./deploy.sh status
./deploy.sh version
./deploy.sh logs
```

空目标预检不建库、不启动网关；自建库在首次安装才创建，安装前不可能核实其真实版本。安装生成随机项目名，建立专用卷和网络、独立数据库管理 / 迁移 / 运行 / 备份角色、测试 CA 和 14 天证书。`ready` 仅指限定入口、数据库、日志归属、静态文件与身份边界检查成功。`/healthz` 单独 200 不充分。重复执行同一版本及同一端口的 install 只核对，不重置管理员或密码。失败不要删除 `site/` 后复跑；按第 6 节处置。

1. `curl --noproxy '*' --cacert "$OPC_HOME/site/ca.crt" https://127.0.0.1:18443/healthz` 应返回 JSON `status: ok`。外置模式改 19443。浏览器使用隔离临时配置，信任范围只限本次测试 CA；不修改宿主全局信任库，不把忽略证书校验作为验证手段。确认六页 `/`、`/models`、`/pricing`、`/docs`、`/docs/access`、`/docs/api` 直达刷新、`/workspace` 转登录、缺失资源 404。`/mock` 和 `/payments/mock/notify` 为 JSON 404，匿名 `/v1/models` 为 401，不转发。禁止把浏览器的请求体、链接和 Cookie 录屏。
2. 在真实受控 TTY 执行 `./deploy.sh bootstrap-platform --username localadmin --email localadmin@example.org`，两次隐藏输入独立临时密码。无默认账号。登录后应为平台，不可查看租户财务；重新初始化应拒绝。建租户 `north`，启用，邀请首管 `north` / `north@example.org`，安全交付一次性链接，记录**邀请后的修订号**。
3. 独立核验人确认接收人，使用相同环境目录、另设经办编号，执行 `OPC_CHANGE=verify-001 ./deploy.sh first-admin-code --tenant north --username north --email north@example.org --revision 3`（3 仅适用于刚刚新建→启用→首邀的例子）。按提示独立确认。只在受控终端一次显示核验码，不进工单、日志、聊天或截图。使用独立渠道交付。无核验码不可激活；激活后用另一浏览器配置登录，应显示「经营尚未开放」。检查退出及后退，旧身份不得恢复。
4. `./deploy.sh install 8.10.5` 再跑一遍，登录状态和已有租户应保留。记下 status 显示的 `owner`，核对 `docker ps --filter label=opc.owner=所见项目名` 只有本次三服务。不要在外部设置同名 Compose 项目。

## 4. 变更与中止

```bash
read -rp '逐项核对后输入本次 owner：' OWNER
export OPC_CHANGE=hand-002
./deploy.sh update-frontend 8.10.6 --confirm "$OWNER:8.10.6"
./deploy.sh version
./deploy.sh backup
./deploy.sh backups
./deploy.sh restore-check
./deploy.sh update 8.10.6 --confirm "$OWNER:8.10.6"
./deploy.sh status
./deploy.sh rollback 8.10.5 --confirm "$OWNER:8.10.5"
./deploy.sh status
```

- `--confirm` 是核对项目和版本后的显式确认。`update-frontend` 不替换后端；切换前保持旧首页标签页，切后从旧页打开广场。先写入摘要资源，旧资源留存，入口符号链接原子替换。校验失败回切旧入口；旧资源不自动删除。只能切到和当前 API 兼容的前端。示例中应先显示后端 8.10.5、前端 8.10.6，再两者 8.10.6，最后两者 8.10.5。演练两版业务源码相同，区别为入口版本标记及镜像版本标签，不伪造数据库迁移。
- `stop` 封闭 API 和管理写入，静态页可读。等单实例在途连接排空，核实无未决冻结、订单或外部写连接，再发 TERM 等正常退出。`start` 仅接受已安全停机的状态，`restart` 连续执行两者。**不使用强杀**。新请求维护期间应为 503 JSON。写命令互斥，定时与 CLI 一样；不得另走 Docker exec 或第三方任务写入。限定版无结算扫描、经营队列和回调投递，未知工作不能靠等待自动放行。涉及经营时另审，不将此入口切换为 EF。
- `update` / `rollback` 停写后都必须先做本次联合备份并用独立库验回；只允许兼容 `0015` 且已批准的应用，回滚目标只能是记录的上一个应用版本。没有迁移脚本可供通用升级执行。任何新 schema 或历史非空库须独立审批，不能用 `upgrade head`、删表或恢复旧账代替。状态不明时保持维护，不主动撤销交易。
- 退出 0 为本项通过；1 为拒绝、异常、告警活跃或条件不符；参数用法错误 2。`operations.jsonl` 记录变更编号、UID、UTC、版本、阶段和结果；开始记录无结束记录视作中断。端口占用、确认不符、版本包不一致、跨库、权限不足、日志缺失、磁盘不足均停下，核实后重做检查。只读检查没有业务写入，但接入日志会记录状态码和延时。

### 4.1 不破坏原文件的手工失败验证

以下只在本次全新合成环境、完成一次成功备份后执行。每一条拒绝都应退出 1；若意外成功，停止后续操作并核验，不要重复提交。不会改写真实恢复密钥或尝试其他数据库。`status` 中的 owner、版本与 ready 状态应不变。

```bash
if ./deploy.sh update latest; then exit 1; else test "$?" -eq 1; fi
if OPC_SECOND="$OPC_HOME" ./deploy.sh backup; then exit 1; else test "$?" -eq 1; fi
if ./deploy.sh restore-check ../not-an-archive; then exit 1; else test "$?" -eq 1; fi
./deploy.sh status
```

## 5. 定时、备份、证书与监控

`./deploy.sh tick` 执行一次定时判断与监控，**北京时间 03:00–03:59 内会执行停机备份**。在专用终端前台运行 `./deploy/timer.sh` 每 300 秒触发一次，Ctrl+C 应选在两次任务之间；不修改系统定时器。每天成功一次，错过窗口不在高峰自动停机；值班人员核查最近时间，补做 `backup`，超过 26 小时告警。手动和升级前备份也有停机成本。演练只在小型空闲环境，预留 5 分钟人工观察窗口，超过窗口停止后续变更并人工排查，**不是自动强制终止或承诺停机上限**。生产需实测定容再定窗口。

- PG 逻辑 dump、独占日志、必要 inbox 文件、配置绑定摘要、版本和 UTC 水位一起用 GnuPG 对称加密。运行账户与备份角色分离。第二位置副本校验、解密并还原至新建禁网 PG；检查表数、逐表行数和内容摘要、只追加定义、逐企业余额及冻结，确认源未变后才发布。`restore-check [文件名]` 仅演练，不接受覆盖目标；失败的 `.partial` 不是可恢复点，保留排查。密钥丢失不能恢复；换密前逐份验证，旧密钥独立保留至旧档到期，不覆盖旧档。密钥轮换用新路径，不把密钥本身复制进备份。
- 每日已验证副本本地留 7 天，第二位置 30 天并保留最近 8 周的周代表。手动和升级点不自动删；在同目录给相应文件把 `.gpg` 换成 `.keep` 可人工保留。仅成功新每日副本后清理，定期核查容量。模拟演练不能宣称异地灾备、分钟级 RPO 或生产 RTO。
- `status`、`version` 校验期望和实际版本，`logs` 仅输出最近 100 行入口状态码、秒数、后端状态（`-` 表示无后端响应）。`tick` 观察 CPU、内存、宿主磁盘、重启、证书、备份、DB、冻结、日志、最近 5 分钟最多 500 行响应和最大延时。CPU/内存 ≥90%、宿主盘余量 <2 GiB、证书余期不足 7 天、402/429/503 单类 ≥5 次等触发本机 `site/local-alerts.jsonl`。维护产生的 503 单列。队列无采样显示 unknown，采购关闭。只按部署环境发本机事件，重复事件不刷屏，恢复有记录。接收文件失效或调度失败时检查退出码和前台报错，切勿直接把原始日志转发外部。
- `./deploy.sh rotate-cert` 用本机 CA 生成新测试证书，先验链、`nginx -t`、重载并核对实际证书，异常尝试恢复旧证书。仅用于尚能通过就绪检查的演练；CA 过期须停止、独立重审信任。CA 私钥不与备份一起交付。数据库角色密码变化会改变绑定，须维护、另备旧配置和日志、在独立环境验证新连接与还原，再审批换绑；本版不自动轮换数据库角色、不接受直接修改 DSN 规避校验。

## 6. 故障、换机与退出

1. `check` 失败先用 `./deploy.sh status` 读取最后阶段和期望版本（未就绪仍会非零退出），结合 `./deploy.sh logs` 和 `./deploy.sh backups` 查最后变更、备份引用、磁盘、CA 和本轮容器；非空旧库、`operating_scopes`、错日志、来源不明或未决资金立即封闭。`draining` 时等原请求完成、核查 CLI 和回调，不能杀进程。若升级备份失败且确认为 `stopped`、没有切版和增量，核实原审批与水位后才可 `start` 旧应用；`switching`、`replacing`、`starting`、`verifying` 等不完整状态不要手改 state 或删除维护标记，保全现场，人工核查并制定前向修复。无自动救援命令。
2. 换机真实事故流程另批：原机停写保全 → 在隔离位置取回受控源绑定、原版本与密钥 → 先执行符合原绑定的还原演练 → 对比备份后新增请求、外部事件和凭据撤销状态 → 按[迁移规范 §5～6](MULTI_TENANT_MIGRATION.md)复核并由责任人批准切换。当前校验绑定原目录、引擎和库身份，**不能直接拿新机器冒充原环境**。不能证明无增量就禁止覆盖，不因换机放松原绑定或用新价格重算。生产需另定 WAL/PITR、日志水位、异地密钥、RPO/RTO、回调重试及责任人。
3. 手验完退出账号和本人前台定时器，先 `./deploy.sh stop`。仅停止本次 API，Nginx 仍提供静态维护入口、数据库和中继仍在。若继续手验，可在此状态 `start`。永久清理前必须确认是本人独占合成环境、无待保留证据或资金，逐一核对 `$OPC_HOME/site/state.json` 的 owner、relay PID、目录与 `/proc/<PID>/cwd`、`cmdline`，容器/网络/卷标签 `opc.owner`（模拟端另为 `opc.provider`）。只终止核实的中继 PID、停止并逐 ID 移除本人容器；复核余下命名卷与网络再单独处置。模拟端最后处理。不执行全局 prune、对根目录开发项目 down 或批量删库。真实数据清理需另行授权。

### 常见停止条件

| 现象 | 下一步 |
|---|---|
| `blocked: BlockingIOError` | 已有读写操作冲突。检查本次操作记录，等原任务退出。不要替换根目录或绕过锁 |
| `blocked: OSError` 或 `relay unavailable` | 检查端口、路径权限、文件系统 Unix socket 支持。仅未初始化的空目标可另选空闲高端口；已安装后不要随意改变端口或 Origin |
| `unapproved manifest`、`package mismatch` | 隔离这份包，对照经另一渠道确认的清单重新取得原件；不就地重写批准摘要 |
| `wrong database`、`deployment configuration changed`、`unknown journal or pending work` | 不启动新网关。核对环境、DB、证书、账号、日志目录与原审批记录。禁止修改 state 来消除报错 |
| `backup encryption or integrity check failed` | 检查密钥版本、输入是否丢失或被截断。保全上一可用副本；在隔离环境重验，不拿旧账覆盖现库 |
| `alerts active` | 查本环境 `site/local-alerts.jsonl` 的事件名和 active 状态；下一次指标正常后记录恢复。不要将业务日志用作告警消息 |

## 7. 构建与运维工具自身更新

仅在有 Git 索引的干净构建副本运行 `python3 -I deploy/build.py 8.10.5 "$OPC_HOME/packages"`，换另一**空版本目录**重复构建另一个版本。发行号只接受三段数字，不接受 `latest` 或覆盖旧目录。受控 CI 可按退出码调用同一命令；失败的目录隔离核查，不当成包。uv 按 `uv.lock` 离线 sync，pnpm 10.15.1 离线冻结安装；运行依赖不从业务 `.venv` 复制。Python、Node 来自 `docker image save` 的 OCI 布局，逐 blob 验摘要，BuildKit 必须显示对应 `[context ...] OCI load from client`，无本地输入即失败；不准改回普通网络 FROM 或只依靠 `--network=none`。多阶段输出 `web/` 与无标签 `api.tar`，`release.json` 记录文件摘要、镜像、源码指纹、平台、工具协议 1 及兼容范围。对照可信源码和层清单独立核验后才把打印的批准摘要经独立渠道交给操作员。构建环境、时间或源码变化可能改变摘要，不保证重建逐字节一致。只测一次产物并按同一摘要交付。

`deploy.sh` 及 `deploy/` 本身是可信运维工具，须独立核对验收记录中的工具摘要；与数据目录分离。维护中保存原工具目录和记录，人工换整套同协议版本，先在独立副本预检，失败换回原工具并复核状态，禁止新旧 CLI 并用。宿主不拉分支、不执行包内脚本。当前无远程 CI、云仓库或公网自动发布。
