# 河北OPC Token平台（8J：本机部署与运维演练）

OpenAI 兼容的透传代理：客户端只需修改 `base_url` 与 `api_key`，即可通过本网关调用 MoMA 上的 DeepSeek 模型（流式 / 非流式）。客户使用网关签发的 Key，按 Key 限制模型、频率和并发；网关对上游有并发闸门和公平排队。每个转发的请求都留下一条用量记录并算出金额；客户按预付余额使用，请求前预扣、结束后结算，余额不足返回 402。需求见 `PRD.md`，阶段范围见 `STAGE-1-TASKS.md` 至 `STAGE-5-TASKS.md` 和 `STAGE-7-TASKS.md`（阶段 6 暂缓），上游事实见 `docs/UPSTREAM_NOTES.md`，决策记录见 `docs/DECISIONS.md`。

> **仅本机隔离验收，不得公网部署。** MT-A 是身份隔离，不是多租户经营上线。下列旧阶段命令为历史参考，不能照搬到 `0010` 或业务库。旧全局管理员、YAML 回退、单账号对账及启动命令不适用于多租户切换。见[入口盘点、映射与恢复](docs/MT_A_ENTRIES.md)、[交接索引](docs/PROJECT_STATUS.md)、[MT-A 任务](MT-A-TASKS.md)。

MT-A 已验收（`e8c022f`，仓库迁移 `0010`）。后续按 D-070 分三批：**[MT-B](MT-B-TASKS.md) → MT-C+MT-D → MT-E+MT-F**。MT-B 已验收（`bf834c1`，`0011`）。[第二批](MT-CD-TASKS.md) 已验收（`f5c7f5b`，迁移 `0012` / `0013`）。[第三批](MT-EF-TASKS.md) 已通过本机验收（`0014` / `0015`）。[8G 官网与接入文档](STAGE-8G-TASKS.md) 已验收（`7333e19`，方案 A）。[8H 集成与整体验收](STAGE-8H-TASKS.md) 已通过负责人本机验收（`0254da5`），未获上线授权。[8I 官网模型广场](STAGE-8I-TASKS.md) 已通过负责人本机验收（`3d570c0`），当前为六项主导航。普通启动和 B 模式不开放 A/B 调用；下方 CD 专用程序只接本机假上游。 参见[入口、23 表、迁移审批和 RLS 评估](docs/MT_B_ENTRIES.md)。

## 8J 部署与运维（2026-12-30 本机验收通过，未获上线授权）

**负责人入口：[中文手册 §2～4](docs/8J_OPERATIONS.md) · [工程验收记录](docs/8J_ACCEPTANCE.md) · [任务书](STAGE-8J-TASKS.md)**。根目录 `docker-compose.yml` 仍只运行开发测试库，8J 由 `./deploy.sh` 显式选择独立编排。正式形态只开官网、身份及受限管理，不把 EF 演练当成实际经营。

1. 另开干净终端，按手册准备本机独立目录、备份第二位置、恢复密钥和批准摘要；`var/8j/packages/` 的两版验收包仅本机可用，不随 Git 分发。不要复用旧库或项目 `.env`。
2. 按手册装载后 `./deploy.sh check 8.10.5`、`./deploy.sh install 8.10.5`，打开 `https://127.0.0.1:18443/`。按受控首管流程验证平台、邀请和租户工作区；重复安装后核实账号仍在。
3. `8.10.5 → 8.10.6` 先仅切前端、保留旧标签页，再联合备份、独立恢复、升级及兼容回滚。确认参数按本次 status 的 owner 填写。执行前先读手册停机、退出和失败处置；恢复不会自动覆盖原库。
4. 本机脱敏截图 `var/preview/8j/d4c0ca7a/`。云端、真实收款、真实上游、Git 发布均另行审批。

## 8I 模型广场手验（无需后端）

1. 在无 `.env`、无真实凭据的本机副本，按下方 8G 纯前端命令启动。若尚未安装前端依赖，先在 `frontend/` 执行 `npx --offline pnpm@10.15.1 install --offline --frozen-lockfile`（需已缓存）。打开 `http://127.0.0.1:15236/models`，刷新、返回首页，再从顶部「模型广场」进入。计费页正文也可进入。不要启动业务网关。
2. 检查 [展示清单](STAGE-8I-TASKS.md) 共 87 项、每页 12 项、末页 3 项。分别搜 `deepseek`、带首尾空格的 `GLM-5.3`、`AITC-`、`Realtime` 应为 9、2、4、5。清空后选 Qwen → 下一页 → 语音识别 → 搜 Flash，确认交集和完整后缀。复制名称粘贴到本机空白文本框核对；禁止剪贴板权限后应提示手选。输入不存在的名称，重置回首屏。
3. 检查 1440 / 820 / 390 / 320px，桌面按钮、窄屏下拉、菜单 Esc、Tab 和翻页。开发者工具确认关键词不进 URL 或存储，公共页无业务请求，转到「模型与计费」「接入文档」仍无具体型号。登录入口仅在独立模拟环境联验。结束 Ctrl+C。截图见 `var/preview/8i/`（本机不入库）。
4. 系列和用途只是名称检索提示，不推断接口支持；实际授权、售价登录企业控制台核对，实际调用 ID 查当前 Key 的模型列表。清单变动和撤回见[公开清单](docs/8G_CONTENT.md)，本轮回归见[交接](docs/PROJECT_STATUS.md)。

## 8H 负责人手验（仅本机）

1. 先看[验收记录与恢复说明](docs/8H_ACCEPTANCE.md)。使用无 `.env`、不继承真实凭据或外部代理的独立源码目录，冻结安装依赖。不要复用已运行进程。按下方 EF 两终端步骤，**在终端一启动 Python 之前额外执行** `export PORTAL_8H=1` 并记录 `printf '%s\n' "$PORTAL_TEST_DIR"` 输出的本次私有目录。保持 `PORTAL_EXERCISE=ef`。默认和备用端口都占用须先协调，不接管旧进程。
2. 从官网进入工作区。用独立会话查看平台、自营，按 EF §2～4 完成甲乙采购和定价、邀请、授权、企业充值和各一次调用，**先停在冲正前**。另用甲管理员邀请运营和财务并激活。检查运营看不到成本和审计，财务不能管理 Key。平台只看请求及 Token 增量。首管链接和独立核验码按 MT-B §2～4 另验；预置人员不是首邀或采购审批的证明。
3. 按[同笔日账步骤](docs/8H_ACCEPTANCE.md#同笔日账手验)先匹配、再复核、查审计。不要用下方 EF §5 的历史样本代替本次日账。复核前后确认余额与流水不变，再按 EF §4 单独执行一次消费冲正，查原流水和新流水。甲方同企业第二人吊销消费 Key，确认原 Key 不再可用。退出、后退、换身份复查，关停本人启动的两个进程。临时门户不能重启续验。
4. 自动化另从 `frontend/` 执行 `PORTAL_EXERCISE=8h pnpm test:e2e`，有需要时加 `PORTAL_ALT_PORTS=1`、`CHROMIUM_PATH` 和全新私有 `MT_SCREEN_DIR`。不要同时运行手验环境。该组自动选择 EF 启动器及形态二合成样本，只验证本机，不替代以下四组。回归和清理见验收记录。

## 8G 官网本机手验

使用当前工作区，基线 `99d8b27`。首次按下节安装依赖。**仅看官网无需启动后端**：在仓库根目录执行以下命令，打开 `http://127.0.0.1:15236/`，结束按 Ctrl+C。若端口占用改用其他空闲端口，不复用既有进程。禁用代理到实际服务，演示不使用真实账号、Key 或实际请求。

```bash
(cd frontend && API_ORIGIN=http://127.0.0.1:1 npx --offline pnpm@10.15.1 exec vite --host 127.0.0.1 --port 15236 --strictPort)
```

1. 无痕直达并刷新 `/`、`/pricing`、`/docs`、`/docs/access`、`/docs/api#errors`，无需会话。检查导航、首屏、三张入口、场景切换、FAQ、深链接。1440px、平板和 390px 检查整页不横向溢出；Tab 跳到正文、方向键切换场景、Esc 关闭移动菜单。公共页不请求业务 API；此模式点工作区无法登录属预期。
2. 计费页不列具体模型、租户和报价。API 页切换 curl / Python 和流式 / 非流式，复制当前模板，不执行。`<BASE_URL>` 已含 `/v1`。用开发者工具核实无身份查询、外部请求和经营数据。详见[公开内容与撤回](docs/8G_CONTENT.md)。
3. **含登录手验**：停掉上面的纯前端，按下节两个终端启动独立 EF 本机环境（端口已占用时两端分别改 `PORTAL_ALT_PORTS=1` 和 `18089/15174`）。从前端 `/` 点击「登录控制台」→ `/workspace` → `/login`。平台、租户管理员沿用下节合成账号；由自营管理员在账号管理中分别邀请运营、财务和演示企业客户，使用独立浏览器配置激活、登录。平台到 `/platform`，租户三角色到 `/admin`，企业到 `/console`。点「返回官网」，再进控制台应回原工作区。退出、后退、重进应要求登录。先退出账号，再分别 Ctrl+C 停前端与后端。
4. 回归在隔离环境执行（无 `.env` 的测试副本，内存库兜底、禁 live 和外部告警）。在 `frontend/` 分别运行 `pnpm test:e2e` 和 `PORTAL_EXERCISE=cd`、`ef`、`site` 前缀的同一命令。官网组可选 `SITE_SCREEN_DIR` 指向独立本机截图目录；`CHROMIUM_PATH` 指定已安装的浏览器。各组用新临时目录，不并行复用端口。开发路由 `/docs` 属于 Vite，不是网关文档；未来部署另审 SPA 回退与 `/api`、`/v1`、健康检查及模拟路径边界。

## MT-E + MT-F 手动验收（WSL / Bash）

**务必使用 `PORTAL_EXERCISE=ef`。** CD 的「测试账户」预置 10 元，EF 的甲乙企业从 **0 元** 开始，需模拟充值后才能消费。EF 使用应用资金表，但仅接本机假上游、模拟收银台和合成数据。不要输入真实凭据，不使用业务库、常规网关启动命令或旧数据库。正常退出后临时库删除；不要在验收中途重启。

### 1. 启动和账号

首次安装在仓库根目录运行 `uv sync --frozen` 和 `(cd frontend && npx --yes pnpm@10.15.1 install --frozen-lockfile)`。检查 18088、15173 空闲；若占用，不接管原服务，设置 `PORTAL_ALT_PORTS=1`，以下端口改为 18089、15174。

终端一：

```bash
cd ~/AiAgent
(
  set -eu
  unset TEST_DATABASE_URL MT_REPLICA_URL MT_ISOLATED_TENANT_ID MT_B_TENANTS MT_C_EXERCISE MT_C_INFERENCE MT_EF_TENANT_ID MT_EF_INVENTORY
  export PORTAL_EXERCISE=ef PORTAL_ALT_PORTS=0 PORTAL_TEST_DIR="$(mktemp -d)"
  export DATABASE_URL='sqlite+aiosqlite:///:memory:' ALERT_WEBHOOK_URL='' RUN_LIVE_TESTS=0
  export UPSTREAM_API_KEY='' UPSTREAM_API_KEYS='{}' MOCK_PAYMENT_ENABLED=false
  export E2E_MOCK_SECRET="$(uv run --offline python -c 'import secrets; print(secrets.token_hex(32))')"
  read -rsp '设置临时登录密码（12～128字符）：' E2E_PASS; printf '\n'; export E2E_PASS
  uv run --offline python -m tests.portal_server
  rmdir "$PORTAL_TEST_DIR" 2>/dev/null || true
)
```

终端二：

```bash
cd ~/AiAgent/frontend
API_ORIGIN=http://127.0.0.1:18088 npx --offline pnpm@10.15.1 exec vite --host 127.0.0.1 --port 15173 --strictPort
```

浏览器打开 `http://127.0.0.1:15173/login`。`platform` 平台、`admin` 自营、`exercise-a` 甲方、`exercise-b` 乙方使用终端一临时口令。分别用独立浏览器配置文件，或退出后换号，不要在同一配置文件多个标签中同时登录。先记录平台请求与 Token 合计、自营余额和报表，稍后按**增量**核对。平台不能访问租户资金、客户明细或经营审计。

### 2. 两个租户各做一次

1. 甲乙管理员分别进入「采购管理」→「绑定账号」选版本 1 →「登记订购」→「启用渠道」，逐次填写原因、勾选核对后确认，看到「已启用 · 已就绪」。两边别名都是 `local`，但绑定不同模拟账号。
2. 「模型管理」→「新建模型」。两边对外 ID 必须同为 `shared-flash`，展示名称自定，默认输出上限 `2048`。按下表填六价，填写变更原因、预览、确认提交，**再单独上架**。在「价格管理」核实售价。单价：元/百万 Token。

| 租户 | 售价（输入 / 缓存 / 输出） | 成本（输入 / 缓存 / 输出） |
|---|---|---|
| `exercise-a` | 3.00 / 0.06 / 12.00 | 2.00 / 0.04 / 8.00 |
| `exercise-b` | 4.00 / 0.08 / 16.00 | 2.00 / 0.04 / 8.00 |

3. 在两边「上游余额」分别录入 100 和 75 元的模拟快照，观测时间用当前时间。先录快照再调用。此数不是企业充值，不是厂商实付。
4. 「客户管理」分别打开甲方一企和乙方一企 →「编辑授权策略」。开启自助，选择 `shared-flash`，60 RPM、5 并发、3 把有效 Key。两项 Key 资金权限默认关闭；本次仅甲方一企勾选「允许 Key 查询企业余额」，双方都不要勾选「允许 Key 创建和查询模拟充值订单」。填写变更原因 →「预览变更」→「确认保存策略」。必须看到「企业策略已复核」，这不是签发 Key。B/CD 的旧 Key 仍占名额，不得转正。
5. 从企业详情点「邀请登录」，甲方一企邀请 `a101`、`a102`，甲方二企邀请 `a201`，乙方一企邀请 `b101`。每人使用唯一邮箱（用户名加 `@example.org`），复制一次性链接到独立窗口激活并设置新密码。甲方二企不授权、不调用，只做充值对照。

### 3. 充值前后各测一次

在 `a101`、`b101` 各自的「API Key 管理」新建企业消费 Key，选择 `shared-flash`。只在本机使用明文，勿放到聊天、脚本、截图、终端历史或日志。**推荐逐家验收**：终端三运行下面命令后粘贴一把新 Key；脚本会先验证零余额，暂停等你在网页充值。若明文窗口已关闭而没有取得 Key，可核实列表后吊销并重签。

```bash
cd ~/AiAgent
uv run --offline python -I -c '
import getpass, httpx
key = getpass.getpass("仅粘贴本次 EF 企业虚拟 Key：")
with httpx.Client(base_url="http://127.0.0.1:18088", trust_env=False, follow_redirects=False,
                  headers={"Authorization":"Bearer "+key}) as c:
    models=c.get("/v1/models")
    print("模型列表",models.status_code)
    if models.status_code!=200 or "shared-flash" not in [m["id"] for m in models.json()["data"]]:
        raise SystemExit("未取得授权模型，请先检查渠道、上架、策略和 Key。")
    print("Key 查余额",c.get("/v1/balance").status_code)
    def call():
        r=c.post("/v1/chat/completions",json={"model":"shared-flash","messages":[{"role":"user","content":"test"}],"max_tokens":50})
        print("调用状态",r.status_code,"网关请求 ID",r.headers.get("x-request-id"))
        return r.status_code
    if call()!=402: raise SystemExit("不是预期的零余额 402，请先检查，勿重复调用。")
    input("请在该企业网页完成 10 元模拟充值并核实到账，再按回车：")
    if call()!=200: raise SystemExit("调用未成功，请先核实订单、余额及调用记录。")
'
```

- 第一次返回：模型列表 200；甲查余额 200，乙查余额 403；**模型调用 402 是正确结果**，不转发、无扣款。不要拿 402 当登录失败。已充值的企业不要再运行整段脚本；第一笔请求若直接成功会产生消费。
- 脚本暂停时，关闭一次性明文弹窗，网页进入「订单与充值」→ 输入 `10` →「创建模拟订单」→「确认下单」→「前往模拟收银台」→「模拟支付成功」。看到「充值成功 · 已入账」后回到控制台刷新。此时企业余额 10 元，净消费 0，采购快照不变。网页充值不需要打开 Key 下单权限。甲方一企的另一人应同步看到 10 元，其他企业不会变化。此时回终端按一次回车。
- 换另一家企业重复上述流程。`a201` 只在网页模拟充值 10 元，不执行模型脚本。原本余额为零的三家各充值一次，不要给同一企业两个员工各充一次。

### 4. 核对结果与冲正

| 查看位置 | 预期结果（尚未冲正） |
|---|---|
| `a101`、`a102` 余额、流水及用量 | 共享同一笔消费 711 微元，余额均为 9.999289 元，冻结 0 |
| `a201` 余额、流水 | 10.000000 元，无消费 |
| `b101` 余额、流水 | 消费 948 微元，余额 9.999052 元，冻结 0 |
| 甲租户「经营报表」 | 净消费 0.000711，成本 0.00047400，估算毛利 0.00023700；上游估算剩余 99.99952600 |
| 乙租户「经营报表」 | 净消费 0.000948，成本 0.00047400，估算毛利 0.00047400；上游估算剩余 74.99952600 |
| `platform`、`admin` | 平台合计增加 2 次请求、174 Token，不显示经营金额；自营账不变 |

1. 两边管理员分别看「资金管理」「模拟订单」「用量查询」「经营报表」「上游余额」「审计」。切换浏览器、刷新、后退，核实没有他方客户、订单、请求或缓存。甲方运营只看脱敏结果；财务有资金权限但看不到 Key；企业看不到成本、采购凭据、上游 ID。替换异域订单或流水详情 ID 应为 404，平台访问 `/api/admin/funds` 应为 403。用浏览器 390px 宽度复查。
2. **只冲正甲方一企的消费，不要选充值入账**：「资金管理」进入该企业 → 找到 −0.000711 元消费 →「全额冲正」→ 填操作原因 →「预览变动」→「确认记账」。A1 两人余额都回到 10 元，A2 和乙方不变，原流水保留，不能再次冲正。甲当日净消费 0、历史估算成本 0.00047400、估算毛利 −0.00047400，毛利率不适用。上游估算余额不回补。跨北京时间零点请分别按入账日和请求日检查。

### 5. 离线日账手验与退出

在新的合成演示库中，甲乙各用一份**仅限本机演示**的完整日账。下方命令在仓库外创建专用目录，复制现有脱敏夹具，并生成一份改变输出 Token 的修订版；不接入厂商或业务库。示例日期 `2026-12-17` 用于验证缺本地记录的差异流程，**不是刚才消费日的真实账单**。同日同 ID 正常配对与差异通过 `tests/test_mt_e.py` 另验。

```bash
cd ~/AiAgent
python3 -I - <<'PY'
import json, tempfile
from pathlib import Path
folder = Path(tempfile.mkdtemp(prefix='ef-export-'))
source = Path('tests/fixtures/upstream_detail/detail_2026-12-17.json')
for name in ('alpha','beta','alpha-change'):
    target=folder/name
    target.mkdir()
    page=json.loads(source.read_text())
    if name=='alpha-change':
        row=page['body']['data'][0]
        row['completionTokens']+=1
        row['totalTokens']+=1
    manifest=dict(date='2026-12-17',scope='all',complete=True,total=2,pages=['page.json'])
    (target/'manifest.json').write_text(json.dumps(manifest))
    (target/'page.json').write_text(json.dumps(page))
print(folder)
PY
```

- 「对账管理」选择对应目录的 `manifest.json` 和 `page.json`，点「确认提交核对」，核实本次合成来源再勾选来源确认 →「确认上传并核对」。甲上传 `alpha`，乙上传 `beta`。同样内容的批次 ID 应不同；甲重复上传相同文件复用原批次，乙不能查看甲的详情。按所选日期查找批次，不要只查最近 7 天。
- 甲追加复核说明，再上传 `alpha-change`。应生成新批次，前序为甲的原批次，乙不变。差异和复核不自动调账。务必区分缺文件、合法空账和零差异；清单只声明来源，不能自动证明厂商账号归属。
- 记录不含凭据的验收结果；本人启动的前后端分别 `Ctrl+C`。临时目录只放演练文件，退出后自行核对处置。严禁复制演示库用于真实经营。更多审批、迁移、CLI 和故障处置见 [EF 入口](docs/MT_EF_ENTRIES.md)。

## MT-C + MT-D 手动验收（WSL / Bash）

本批只验**本机模拟采购、同名异价和测试账户扣费**。不使用真实上游、支付或业务库。与下方 B 的 `seed`、`manual` 是不同启动模式。验收时不要运行常规网关、旧导入脚本或自行解除 `0011` 的资金保护。临时库、测试 Key、假凭据只限本次运行，关闭后端后重建。

### 1. 启动

根目录先确保 Python 3.12、uv、Node 和 pnpm 10.15.1 可用。首次安装 `uv sync --frozen` 和 `(cd frontend && npx --yes pnpm@10.15.1 install --frozen-lockfile)`。确认 18088、15173 未被占用；若有占用，不接管其他服务，在下方改为 `PORTAL_ALT_PORTS=1` 并把 18088/15173 分别替换为 18089/15174。

终端一，仓库根目录，设置仅供本次四个演示账号共用的 12～128 位临时口令。演示驱动启动本机假服务，自动生成凭据，无需提供任何厂商 Key。初始化旧演示数据需要一次性模拟密钥，CD 服务运行时不挂载支付路由。

```bash
(
  set -eu
  unset TEST_DATABASE_URL MT_REPLICA_URL MT_ISOLATED_TENANT_ID MT_B_TENANTS MT_C_EXERCISE MT_C_INFERENCE
  export PORTAL_EXERCISE=cd PORTAL_ALT_PORTS=0 PORTAL_TEST_DIR="$(mktemp -d)"
  export DATABASE_URL='sqlite+aiosqlite:///:memory:' ALERT_WEBHOOK_URL='' RUN_LIVE_TESTS=0
  export UPSTREAM_API_KEY='' UPSTREAM_API_KEYS='{}' MOCK_PAYMENT_ENABLED=false
  export E2E_MOCK_SECRET="$(uv run --offline python -c 'import secrets; print(secrets.token_hex(32))')"
  read -rsp '本次临时登录密码：' E2E_PASS; printf '\n'; export E2E_PASS
  uv run --offline python -m tests.portal_server
  rmdir "$PORTAL_TEST_DIR" 2>/dev/null || true
)
```

终端二，仓库根目录：

```bash
cd frontend
API_ORIGIN=http://127.0.0.1:18088 npx --offline pnpm@10.15.1 exec vite --host 127.0.0.1 --port 15173 --strictPort
```

打开 `http://127.0.0.1:15173/login`。不同身份用不同浏览器配置文件，不要把同一浏览器的普通标签页当作独立会话。先记下 `admin` 自营的客户、余额、模型及价格。`platform` 只看平台许可与管理对象，不能查看租户客户和价格；`exercise-a`、`exercise-b` 分别管理甲方一企、甲方二企和乙方一企。**只有这三家预置企业**有本机测试账户，期初各 10 元；新建企业不自动获得测试余额或调用许可。

### 2. 两个租户分别配置

1. 分别登录 `exercise-a`、`exercise-b`。进入「采购管理」，确认两边可同名 `local`，但各自尚未绑定。依次「绑定账号」选版本 1 →「登记订购」→「启用渠道」。每次填变更原因、勾选核对并确认。未绑定不能启用，启用后显示已就绪；这里不会向厂商下单。平台查看「采购许可」不应看到凭据、成本或企业数据。
2. 各自在「模型管理」新建模型。两边对外 ID **均为 `shared-flash`**，名称可自定，默认输出上限 `2048`。按下表填价，填写原因、预览、提交，再点击「上架」并确认。在「价格管理」核对各自的版本。单价单位元/百万 token。

| 租户 | 售价：输入 / 缓存 / 输出 | 成本：输入 / 缓存 / 输出 |
|---|---|---|
| 甲 | 3.00 / 0.06 / 12.00 | 2.00 / 0.04 / 8.00 |
| 乙 | 4.00 / 0.08 / 16.00 | 2.00 / 0.04 / 8.00 |

3. 在「客户管理」分别打开甲方一企、乙方一企，点「编辑授权策略」，允许自助，显式选择 `shared-flash`，保留 60 RPM、5 并发、3 把有效 Key，填原因、预览并确认保存。看到「测试策略已复核」。B 历史演练 Key 不因同名而获得调用能力，仍占名额，必要时先吊销。甲方二企不调用。
4. 在上述企业各点「邀请登录」，用不同用户名和邮箱（例如 `member-a`、`member-b`，邮箱使用 `@example.org`），在独立浏览器打开一次性链接设置新密码。登录企业控制台，确认只见本企业授权的模型与售价；「测试账户」应为 10 元，不能进入经营订单、充值或报表。若要检查同企业共享，再给甲方一企邀请第二人；给甲方二企邀请独立成员用于确认未扣费。
5. 分别进入企业「API Key 管理」→「创建 Key」，选择 `shared-flash`。仅在首次展示时用于下一步，勿保存到文件、聊天、截图或命令历史。不要使用真实凭据。

### 3. 只换虚拟 Key，核验同名不同价

终端三，根目录执行。每次运行只调用一次，先用甲方再用乙方，**不要多点重试**。只打印状态和本次请求 ID，不输出响应正文或凭据。

```bash
uv run --offline python -I - <<'PY'
from getpass import getpass
import httpx
secret = getpass('本机测试虚拟 Key：')
with httpx.Client(base_url='http://127.0.0.1:18088', trust_env=False, follow_redirects=False,
                  headers={'Authorization':'Bearer '+secret}) as c:
    r = c.get('/v1/models')
    ids = [m['id'] for m in r.json().get('data', [])] if r.status_code == 200 else []
    print('模型列表', r.status_code, ids)
    if 'shared-flash' in ids:
        r = c.post('/v1/chat/completions', json={'model':'shared-flash', 'max_tokens':50,
                   'messages':[{'role':'user','content':'test'}]})
        print('调用状态', r.status_code, '网关请求 ID', r.headers.get('x-request-id'))
PY
```

返回 200 后刷新各自「测试账户」。假上游输入 37、缓存 0、输出 50；甲扣 `37×3 + 50×12 = 711` 微元，余额 `9.999289`，乙扣 `948` 微元，余额 `9.999052`；冻结均为零。甲方二企应仍为 `10.000000`，自营原账不得出现这两笔。两笔估算成本均为 474 微元，企业不应看到成本。重复发送是新请求，会再次扣测试余额。

### 4. 反向验证与结束

- 甲方修改售价、恢复历史版本，确认乙方价格及两边历史扣费均不变。低于成本拒绝；用运营账号查看无成本，用财务账号查看双价但不能发布。未在本租户发布的 ID 不可调用。
- 甲方「轮换凭据」选版本 2，旧版本不得再选；「停用渠道」后甲方不能取得可用模型，乙方仍可列出。平台可收紧乙方上限或暂停许可，不能代绑定。暂停后拒绝调用，恢复许可不重发旧请求。测试代码另用可控假上游检查排队调价、撤权、停启、轮换、槽位释放和重放，不用人工制造故障。
- 检查甲乙互换企业详情 ID 应 404，直接访问 `/api/admin/funds`、`/api/admin/audit` 应 403，企业 `/api/console/balance` 不可用。不同账号切换、后退和 390px 宽度检查无旧身份残留、无秘密展示。退出登录后在本人启动的两个服务终端分别 `Ctrl+C`，勿终止其他进程。
- 入口、表、预检审批、操作限制见 [MT-CD 入口](docs/MT_CD_ENTRIES.md)。原 S 导入命令现须将 `--tenant <已核验自营代码>` 放在 `models import` 前。浏览器回归要分别运行原 `pnpm test:e2e` 及 `PORTAL_EXERCISE=cd pnpm test:e2e`，各用全新独立测试目录；只跑其中一组不是全部验收。

## MT-B 手动验收（WSL / Bash）

使用三个终端、不同浏览器配置文件。先确认 18088/15173 空闲；若被占用，不接管旧进程，可在终端一改用 `PORTAL_ALT_PORTS=1`，同时将后端和前端端口分别替换为 18089/15174。以下默认使用 18088/15173。准备 Python 3.12、uv、Node 和 pnpm 10.15.1。首次安装在根目录执行 `uv sync --frozen` 和 `(cd frontend && npx --yes pnpm@10.15.1 install --frozen-lockfile)`。只用全新的临时目录和本机假上游，不用已有演示库、真实配置、业务凭据或 `uvicorn app.main:app`。若只想快速检查企业/Key，可将下方 `manual` 改成 `seed`，直接用 `exercise-a`、`exercise-b` 和临时密码登录，模型为 `exercise-a-model`、`exercise-b-model`，跳到步骤 7。快速路径不替代首邀及撤权验收。

**终端一，仓库根目录**：临时目录只用于本次验收。记录输出的目录路径给终端三，勿复制口令或凭据。自动初始化 `platform`（平台）和 `admin`（合成自营）两个不同账号；仅此临时夹具共用输入的演示密码，不要使用正式口令。

```bash
(
  set -e
  unset TEST_DATABASE_URL MT_REPLICA_URL MT_ISOLATED_TENANT_ID MT_B_TENANTS
  export PORTAL_EXERCISE=manual UPSTREAM_API_KEY='' UPSTREAM_API_KEYS='{}' MOCK_PAYMENT_ENABLED=false
  export PORTAL_ALT_PORTS=0 DATABASE_URL='sqlite+aiosqlite:///:memory:' ALERT_WEBHOOK_URL='' RUN_LIVE_TESTS=0
  export PORTAL_TEST_DIR="$(mktemp -d)"
  printf '临时目录：%s\n' "$PORTAL_TEST_DIR"
  export E2E_MOCK_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
  read -rsp '本次临时口令（12～128字符）：' E2E_PASS; printf '\n'; export E2E_PASS
  uv run --offline python -m tests.portal_server
)
```

**终端二，仓库根目录**：

```bash
cd frontend
API_ORIGIN=http://127.0.0.1:18088 npx --yes pnpm@10.15.1 exec vite --host 127.0.0.1 --port 15173 --strictPort
```

1. 浏览器打开 `http://127.0.0.1:15173`，用 `platform` 登录，进入 `/platform`。检查自营租户已存在；不得进入 `/admin`、`/console` 或查看客户和资金。创建 `north`（北方演示）和 `south`（南方演示），不勾自营。填写原因并确认，检查默认停用；重复代码和第二自营应被拒。编辑名称、筛选名称和状态，再分别启用。
2. 对 `north` 点“邀请首管”，输入 `north`、`north@example.org`、显示名及原因。确认后仅此次展示邀请链接，记录**操作后的修订号**。用独立浏览器打开链接，只设置密码不填码，应不能激活。正式流程必须由不同人员经不同渠道交付链接与码；这里仅在本机演练。
3. **终端三，仓库根目录**：独立核对批准的租户、用户名和邮箱，按提示输入终端一的临时目录及实际修订号。命令只指向已存在的临时库，不使用默认库。再次提示时输入 `north/north`，一次性码只交付给核实的接收人，不发到聊天或截图。

```bash
(
  set -e
  read -rp '终端一的临时目录：' folder
  db="$folder/gateway_test.sqlite3"
  test -f "$db" && test ! -L "$db" || exit 1
  read -rp '本次首邀修订号：' rev
  DATABASE_URL="sqlite+aiosqlite:///$db" uv run python scripts/gwctl.py user first-admin-code --tenant north --username north --email north@example.org --revision "$rev" --operator verifier
)
```

4. 在邀请页填写首管激活码和新密码，激活后以 `north` 登录。仅应看到租户工作区、人员管理及账号安全，不应出现客户、资金、价格和报表。对 `south` 采用相同流程，替换命令中的租户、用户名、邮箱和确认文字。先测试重发：旧链接与旧码不能激活，重发需原接收人资料及新修订号。已完成激活不能再首邀。
5. 北方管理员邀请运营和财务（普通邀请不需要首管码）。南方搜索不到北方人员，替换对象 ID 无法重置或停用；自营 `admin` 可访问原隔离演示业务，但看不到北方、南方或平台的身份审计。平台停用北方前检查影响数，停用后刷新北方页面应退出，其他主体不受影响。再启用北方，旧会话与未消费链接仍失效，已激活人员重新登录。
6. **终端三**：在平台租户详情核实两个租户 UUID，不是企业、用户或自营 ID。PID 用终端一 `Manual exercise grants: SIGHUP PID` 输出的本人测试进程号，不是 uv 父进程。仅在本次独占目录中创建授权文件，已存在则先核查，不覆盖。

```bash
read -rp '终端一的临时目录：' folder
read -rp '本人演示后端的 SIGHUP PID：' demo_pid
read -rp 'north 租户 UUID：' north
read -rp 'south 租户 UUID：' south
(
  set -eu
  test -f "$folder/gateway_test.sqlite3" && test ! -L "$folder" || exit 1
  [[ $demo_pid =~ ^[1-9][0-9]+$ ]] && ((demo_pid > 1)) || exit 1
  python3 -I - "$folder" "$north" "$south" <<'PY'
from pathlib import Path
from uuid import UUID
import json, sys
folder, north, south = sys.argv[1:]
a, b = str(UUID(north)), str(UUID(south))
if a == b:
    raise ValueError('需要两个不同的租户')
with (Path(folder) / 'enterprise.json').open('x', encoding='utf-8') as f:
    json.dump({a:['exercise-a-model'], b:['exercise-b-model']}, f)
PY
  kill -HUP "$demo_pid"
)
```

7. **同名企业及权限**：退出重登。用不同浏览器配置文件分别登录北方、南方和 `admin`。记下自营首页企业/Key 数和余额。北方建 A1「同名企业」、A2「北方二企」，南方建 B1「同名企业」。按名称、UUID 搜索并翻页，各自只见本域，A1/B1 ID 不同。自营计数及余额不变。运营可管企业、企业账号与 Key，不可改策略；财务只看企业摘要，无 Key、策略或资金入口。平台不代操作。用已占用的用户名或邮箱邀请应只提示账号组合不可用，不能看到冲突字段或归属；15 分钟同一人 5 次冲突后限流。

8. **多账号、共享名额与重放**：北方邀请 A1 两人、A2 一人，南方邀请 B1 一人，用不同的全局用户名、邮箱和独立浏览器接受链接。仅 A1 开启自助，选择 `exercise-a-model`，设企业 60 RPM、并发 5、有效 Key 上限 2。先由北方管理员签一把（限额不超过企业上限），再由 A1 第一人自签一把。第二人应能看到两条脱敏记录，第三把拒绝。吊销其中一把，剩余名额恢复；A2、B1 不受影响。签发明文仅首次显示，不要截图或粘贴进命令行、日志、历史记录。重复同一提交标识和相同请求体仅返回原 ID，改参数返回 409。

9. **服务端拒绝检查**：在已登录 A、B、S 的浏览器分别访问同源 `/api/admin/customers`，将详情 `/api/admin/customers/<UUID>` 换为另一租户企业，返回 404。A/B 访问 `/api/admin/funds`、`/api/admin/audit`、`/api/admin/catalog` 均 403。企业账号访问 `/api/console/key-summary`、`/api/console/api-keys`，A2 替换成 A1 的 Key ID 查看详情应 404；A/B 企业的 `balance`、`orders`、`models` 拒绝而非伪造零值。跨域写、回滚、幂等和竞争由 `tests/test_mt_b.py` 覆盖。

10. **调用边界**：下方只请求本机。先输入 A/B 新签发的有效演练 Key，两次应均 401，核对没有新用量、冻结或扣费。再用 `admin` 为有余额的演示企业签发允许 `deepseek-v4.1-flash` 的自营 Key，重新运行，应 200，核对 S 消费及冻结释放。备用端口改为 18089。脚本从终端隐藏读取，禁用代理和跳转，不打印响应正文。

```bash
uv run --offline python -I - <<'PY'
import getpass, httpx
secret = getpass.getpass('仅本次演练虚拟 Key：')
with httpx.Client(base_url='http://127.0.0.1:18088', trust_env=False,
                  headers={'Authorization': 'Bearer ' + secret}) as c:
    print('模型列表', c.get('/v1/models').status_code)
    print('非流式', c.post('/v1/chat/completions', json={
        'model': 'deepseek-v4.1-flash', 'messages': [{'role':'user','content':'test'}],
        'max_tokens': 50}).status_code)
PY
```

11. **停用与缓存**：北方停用 A1，两名成员刷新退出，A2/B1 不退出。再启用 A1，旧会话、未消费链接和已吊销 Key 不复活。平台停用北方，南方、自营和平台不受影响。换账号、后退、刷新及慢响应完成后不应残留旧数据或明文。在桌面及 390px 各验一次。手动模式下，将本次新建的 `enterprise.json` 移至同目录未占用的备份名，向同一演示 PID 再发 SIGHUP；A/B 企业管理应重新拒绝。前端和后端分别 `Ctrl+C`，正常退出删除临时库，核对后自行处置临时目录。不要使用此流程恢复旧库。

### MT-B 命令兼容与验证

- 企业和 Key 命令改为 `uv run python scripts/gwctl.py --tenant <代码> customer list` 或 `... --tenant <代码> key list`，其余子命令参数不变。目标必须在该 CLI 进程获准范围内。受控本机 shell 须显式指定隔离库 `DATABASE_URL`，S 用已核验的 `MT_ISOLATED_TENANT_ID`，A/B 仅临时注入 `MT_B_TENANTS`（同上 UUID → 模型列表 JSON）。网页演示进程收到的 SIGHUP 不会自动授权独立 CLI。`user first-admin-code --tenant ...` 仍按原顺序。其他经营命令只限 S，不能切换 A/B。**演练变量不写进 `.env`**。
- 当前迁移文件为 `0011`，非空 `0010` 必须先独立审批，`0009` 仍先过 MT-A；[操作契约与回退](docs/MT_B_ENTRIES.md)。真实库、真实支付和真实调用不在授权范围内。
- 只跑专项可在根目录执行 `env -u TEST_DATABASE_URL -u MT_REPLICA_URL -u MT_B_TENANTS DATABASE_URL=sqlite+aiosqlite:///:memory: RUN_LIVE_TESTS=0 MOCK_PAYMENT_ENABLED=false ALERT_WEBHOOK_URL='' UPSTREAM_API_KEY='' UPSTREAM_API_KEYS='{}' uv run --offline pytest -q tests/test_mt_b*.py`。SQLite 不代替 PostgreSQL 专项。交付回归以[交接索引](docs/PROJECT_STATUS.md)为准。

## 以下为 8F 及更早版本历史操作参考

## 环境准备

需要 Python 3.12 与 [uv](https://docs.astral.sh/uv/)。

还需要 PostgreSQL。本地开发可用仓库里的 `docker-compose.yml`，它只启动一个监听 `127.0.0.1:55432` 的数据库，不部署网关：

```bash
uv sync
docker compose up -d                 # 本地 PostgreSQL
cp .env.example .env                 # 填入真实的 UPSTREAM_API_KEY 和 DATABASE_URL
uv run alembic upgrade head          # 建表 / 升级（读取 DATABASE_URL）
```

所有配置均来自环境变量（或 `.env`），说明见 `.env.example`：

| 变量 | 说明 | 默认 |
|---|---|---|
| `UPSTREAM_API_KEY` | `default` 上游账号的 MoMA Key | — |
| `UPSTREAM_API_KEYS` | 其他上游账号的 Key（JSON 对象，账号 → Key），供 `models.yaml` 的 `upstream_account` 引用 | `{}` |
| `DATABASE_URL` | PostgreSQL 地址（`postgresql+asyncpg://…`），必填 | — |
| `MODELS_FILE` | 模型配置文件路径（见下文） | `config/models.yaml` |
| `CONNECT_TIMEOUT` | 连接超时（秒） | 5 |
| `NON_STREAM_TIMEOUT` | 非流式总超时（秒） | 300 |
| `STREAM_IDLE_TIMEOUT` | 流式相邻两块之间的空闲超时（秒） | 60 |
| `QUOTA_EXHAUSTED_PATTERNS` | 识别"上游配额耗尽"429 的关键词（JSON 数组，不区分大小写） | `["Quota Exceeded"]` |
| `FORBIDDEN_QUOTA_PATTERNS` | 403 中表示"额度用完 / 未订购"的关键词（JSON 数组） | `["免费额度已用完", "暂未订购"]` |
| `LOG_UPSTREAM_ERROR_BODY_MAX_CHARS` | 日志中上游错误体（脱敏后）的最大长度 | 2000 |
| `GATE_DEFAULT_CONCURRENCY` | 每个"上游账号 + 模型"的并发闸门（上游上限 40） | 32 |
| `QUEUE_TIMEOUT_SECONDS` | 排队超时，超时返回 429 `server_busy` | 30 |
| `SERVER_BUSY_RETRY_AFTER_SECONDS` | `server_busy` 的 `Retry-After` | 5 |
| `LAST_USED_UPDATE_INTERVAL_SECONDS` | 每个 Key 的 `last_used_at` 最多多久写一次 | 60 |
| `ALERT_WEBHOOK_URL` | 可选告警 Webhook（企业微信机器人格式），留空即关闭；URL 含令牌，按密钥对待 | 空 |
| `ALERT_DEDUP_SECONDS` | 同一类告警的 Webhook 最短间隔 | 300 |

默认 YAML 模式的对外模型在 `config/models.yaml` 中配置；数据库模式的切换、调价和回退见文末阶段 8C：
- `id`：客户在 `model` 里传的值（不区分大小写）；
- `upstream_model`：发给上游的模型名，省略时与 `id` 相同。只有两者不同时，网关才改写请求体的 `model` 字段；
- `upstream_url`：上游地址；
- 可选 `upstream_account`（默认 `default`）、`max_concurrency`（覆盖默认闸门）、`gate_group`（几个模型共用一个闸门）；
- **必填**单价（元 / 百万 token）：售价 `price_input`、`price_cached`、`price_output`，成本价 `cost_input`、`cost_cached`、`cost_output`。缺任何一项、或任何一项超过 2 位小数，网关都拒绝启动。建议写成带引号的字符串（如 `"0.04"`）；
- 可选 `default_max_tokens`（默认 2048）：客户没传 `max_tokens` 时注入的值，也用于预扣。

> 如果本机设置了 `HTTP(S)_PROXY`，网关访问上游也会走代理（httpx 默认行为）。注意 httpx 不认 `NO_PROXY` 里 `127.*` 这类通配写法。

## 运行

```bash
uv run uvicorn app.main:app --reload                 # 开发
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-server-header
```

只监听本机或内网地址。

## 客户与 Key 管理（gwctl）

没有 HTTP 管理接口，全部通过命令行（读取 `DATABASE_URL`）：

```bash
uv run python scripts/gwctl.py customer create --operator alice --name "Acme"
uv run python scripts/gwctl.py customer list
uv run python scripts/gwctl.py key issue --operator alice --customer <customer_id> --name prod \
    --models deepseek-v4.1-flash --rpm 60 --concurrency 5      # 明文 Key 只打印这一次
uv run python scripts/gwctl.py key list [--customer <customer_id>]
uv run python scripts/gwctl.py key update --operator alice <key_id> --rpm 120 --models deepseek-v4.1-flash
uv run python scripts/gwctl.py key revoke --operator alice <key_id>             # 立即生效
uv run python scripts/gwctl.py customer disable --operator alice <customer_id>   # 该客户所有 Key 立即失效
```

- Key 格式为 `gw-` + 32 位 URL 安全随机串。数据库只存 SHA-256 哈希、前 8 位和后 4 位。
- `--models` 用逗号分隔，`*` 表示所有已配置的模型；白名单为空时不允许任何模型。
- 默认限额：每分钟 60 次，并发 5。

## 调用示例

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="<API_KEY>")  # gwctl 签发的 Key

resp = client.chat.completions.create(
    model="deepseek-v4.1-flash",
    messages=[{"role": "user", "content": "你好"}],
)

for chunk in client.chat.completions.create(
    model="deepseek-v4.1-flash",
    messages=[{"role": "user", "content": "你好"}],
    stream=True,
):
    print(chunk.choices[0].delta.content or "", end="")
```

```bash
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer <API_KEY>" -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"你好"}],"stream":true}'
```

接口：

- `POST /v1/chat/completions`：转发，支持 `stream: true/false`；请求头 `enableReasoningContent` 白名单透传。
- `GET /v1/models`：列出当前 Key 可用的模型。
- `GET /healthz`：健康检查，无需鉴权。

每个响应都带网关自己的 `x-request-id`，排查问题时用它在日志中检索。

## 准入与限流

每个请求依次经过下面几步，任何一步不通过都不会转发给上游：

| 检查 | 不通过时 |
|---|---|
| Key 有效（未吊销、客户未停用），每次查库，不缓存 | 401 `invalid_api_key`（无效、吊销、缺失一律相同） |
| 模型已配置 | 404 `model_not_found` |
| 模型在该 Key 的白名单内 | 403 `model_not_allowed` |
| 该 Key 每分钟请求数（滑动窗口） | 429 `rate_limit_exceeded`，带 `Retry-After` |
| 该 Key 同时进行中的请求数 | 429 `concurrency_limit_exceeded` |
| 客户可用余额（余额 − 冻结）够预扣 | 402 `insufficient_quota` |
| 上游并发闸门（每个"上游账号 + 模型"）：满了就排队，按客户轮流取，同一客户内先进先出 | 排队超时：429 `server_busy`，带 `Retry-After` |

- 排过队的请求在转发前会再查一次 Key，期间被吊销的请求返回 401。
- 闸门槽位在任何情况下都会释放：正常结束、流式结束、客户端断开（包括排队中断开）、上游出错、超时、异常。
- 上游自己返回 429（普通限流）时，对外为 429 `upstream_rate_limited`。
- 当前限流与闸门是单实例内存实现，多实例时需要换成 Redis 实现（阶段 9）。

## 行为摘要

- 请求体按原始字节转发，不改写；客户端的 `Authorization` 被替换为上游 Key。
- 成功响应只做以下改写，其余字段（含 `reasoning_content`、`usage`）与上游一致；流式按事件逐个改写转发，不缓冲：
  - `id` 改为网关的 `chatcmpl-<请求 ID>`，`model` 改为客户请求的模型名；
  - 删除 `u_trace_id`、`sla_metrics`、`system_fingerprint`；
  - 上游发来解析不了的内容不会原样转发：流式按出错结束，非流式返回 502 `upstream_bad_response`。
- 只回传 `Content-Type`（流式另加 `Cache-Control: no-cache`、`X-Accel-Buffering: no`）与 `x-request-id`，上游响应头一律不回传。
- 错误统一为 OpenAI 风格 `{"error":{"message","type","code"}}`，文案是我方措辞：

  | 上游 | 对外 |
  |---|---|
  | 400 / 404 / 405 | 原状态码 |
  | 400 且 `code=model_not_found`（我方模型配置问题） | 503（日志 ERROR，`tag=upstream_config_error`） |
  | 401 | 503（日志 ERROR，`tag=upstream_account_issue`） |
  | 403 含"免费额度已用完"或"暂未订购" | 503（日志 ERROR，`tag=upstream_quota_exhausted`） |
  | 403 其他 | 503（日志 ERROR，`tag=upstream_account_issue`） |
  | 429 限流 | 429 `rate_limit_error` |
  | 429 配额耗尽（按 `QUOTA_EXHAUSTED_PATTERNS` 识别） | 503（日志 ERROR，`tag=upstream_quota_exhausted`） |
  | 502 / 503 / 504 | 原状态码 |
  | 500 及其他非预期状态 | 502 |
  | 连接失败 / 超时 | 502 / 504 |

- 对外错误消息中形如 `(request_id: …)` 的片段一律去除。
- 流式已开始输出后上游出错、空闲超时或没有发 `[DONE]` 就结束：补发一条 `data: {"error":{...}}` 事件和 `data: [DONE]`，然后结束，并记日志。
- 上游账号问题（`upstream_account_issue`、`upstream_quota_exhausted`）和配置问题（`upstream_config_error`）：记 ERROR 日志；若配置了 `ALERT_WEBHOOK_URL`，另在后台推送企业微信消息（同一类 5 分钟内最多一次）。
- 客户端断开：取消上游请求，日志记 `client_disconnected` 及断开时最后一块的累计 usage。

## 日志

每个请求一行 JSON（logger `gateway.access`，事件 `chat_completion`），字段：`request_id`、`customer_id`、`key_id`、`queue_wait_ms`、`gate_outcome`（`passed` / `queued` / `timeout`，未到闸门为 null）、`hold_micro`、`charged_micro`、`balance_after_micro`、`available_micro`（仅 402 时）、`upstream_request_id`（`x-modelverse-request-id`，其次 `x-request-id`）、`upstream_header_request_id`（原始 `x-request-id`）、`upstream_body_id`（响应体 `id`）、`requested_model`、`upstream_model`（实际发给上游的模型名）、`upstream_model_reported`（响应里的 `model`）、`response_model`、`stream`、`status`、`upstream_status`、`latency_ms`、`ttfb_ms`、`finish_reason`、`usage`（`prompt_tokens` / `completion_tokens` / `reasoning_tokens` / `cached_tokens` / `total_tokens`）、`outcome`、`error`、`tag`，上游出错时另有 `upstream_error_format`、`upstream_error_code`、`upstream_error_body`（脱敏、截断）。

- 流式 usage 取**最后一个带 usage 的块**，**不累加**。上游有两种形态：每块都带累计 usage，或者只有最后一块（`choices: []`）带 usage。
- `cached_tokens`：先取 `prompt_cache_hit_tokens`，其次 `prompt_tokens_details.cached_tokens`，都没有记 0。
- 不记录任何 Key、提示词或模型输出。

## 计量与计价

每个到达上游闸门的请求在 `usage_records` 表里写且只写一条记录（在鉴权、白名单、RPM 等前置检查被拒的不写）。记录保存 token 分项、所用单价、售价金额 `amount` 和成本金额 `cost_amount`，不保存提示词和输出。

- **公式**：金额 = ((输入 − 缓存命中) × 输入价 + 缓存命中 × 缓存价 + 输出 × 输出价) ÷ 1,000,000，保留 8 位小数。思考 token 已含在输出里，不重复计费。
- **`usage_source`**：`upstream`（上游 usage）、`estimated`（本地估算：中日韩字符每个 0.5 token、其他 0.25，向下取整）、`none`。
- **收费规则**：正常结束按 usage 收费，没有 usage 时按估算收费并记 ERROR；客户端在流式中途断开，按已见到的 usage 或估算收费；上游出错、中途断流、排队超时、未转发的请求金额为 0。完整规则见 `docs/DECISIONS.md` D-032。
- **`needs_reconcile`**：为 true 的记录需要与上游明细核对。
- **写库失败**：不影响响应，记 ERROR（`settlement_failed`，带全部计费字段）并告警，然后自动重试（见下节）。

## 余额与扣费

余额按**客户**计算（同一客户的所有 Key 共用），单位是整数微元（1 元 = 1,000,000 微元）。所有资金变动都写入只追加的账本 `ledger_entries`，修正一律用冲正记录。

- **预扣**：请求在进入上游闸门前冻结 `请求体字符数 × 输入价 + max_tokens × 输出价`（向上取整到微元）。客户没传 `max_tokens` 时，网关在请求体开头插入 `"max_tokens":<default_max_tokens>,`，其余字节不变。可用余额不够时返回 **402 `insufficient_quota`**，不转发。
- **结算**：请求结束时，把上节算出的金额**四舍五入到微元**（每条只取整一次）。写用量记录、写扣费记录、扣余额、解除冻结在**同一个事务**里完成。金额为 0 的不写扣费记录；同一请求只会扣一次。
- **实际费用超过预扣**（客户的 `max_tokens` 很小时可能发生）：全额扣费，余额可以变为负数，之后的请求返回 402，直到充值。
- **结算失败**：不影响响应，记 ERROR 并告警，然后在后台最多重试 10 分钟；重试期间冻结保持。
- **冻结回收**：网关启动时，以及运行中每分钟，先保护待重放的结算，再释放不属于任何进行中请求且无需重放的冻结（记 ERROR `stale_hold_released`）。这一设计只适用于单实例。

调账与查询（金额以元为单位，最多 6 位小数；原因和操作人必填）：

```bash
uv run python scripts/gwctl.py balance show --customer <customer_id>
uv run python scripts/gwctl.py balance credit --customer <customer_id> --amount 100 --reason "线下转账 #123" --operator alice
uv run python scripts/gwctl.py balance debit  --customer <customer_id> --amount 0.5 --reason "..." --operator alice
uv run python scripts/gwctl.py ledger list --customer <customer_id> [--from 2026-12-01 --to 2026-12-31]
uv run python scripts/gwctl.py ledger reverse <entry_id> --reason "..." --operator alice   # 每条只能冲正一次
uv run python scripts/gwctl.py balance verify      # 余额 = 账本合计、冻结 = 冻结记录合计，不一致时退出码 1
```

新建的客户余额为 0，业务库需先人工入账；演示库可通过模拟收银台充值。

查询与对账：

```bash
# 某客户在北京时间若干天内的用量汇总（日期含首尾）
uv run python scripts/gwctl.py usage summary --customer <customer_id> --from 2026-12-01 --to 2026-12-31

# 与上游用量明细对账：输入为从 API Explorer 导出的明细返回体（JSON）
uv run python scripts/reconcile.py detail.json [--from 2026-12-17 --to 2026-12-17]
```

对账脚本按 `requestId` 与记录中的 `upstream_request_id`（上游原始 `x-request-id`）匹配。它会列出 token 不一致的记录、只有一边有的记录，以及全部估算记录；结果有需要关注的内容时退出码为 1。

## 测试与检查

```bash
uv run pytest            # 全部使用 tests/fake_upstream，不会调用真实上游；数据库默认用临时 SQLite
uv run ruff check .
uv run ruff format .

# 在真实 PostgreSQL 上跑（推荐；会删除并重建 URL 中指定的那个库）：
docker compose up -d
TEST_DATABASE_URL=postgresql+asyncpg://gateway:gateway-dev@127.0.0.1:55432/gateway_test uv run pytest
```

真实上游联调用例（`@pytest.mark.live`）默认跳过，人工运行：

```bash
RUN_LIVE_TESTS=1 UPSTREAM_API_KEY=<API_KEY> uv run pytest -m live
```

## 上游探测脚本

用于补充 `docs/UPSTREAM_NOTES.md` 中尚未实测的行为（E4a 非法 messages 顺序、E4b 各类错误体）。会发出约 12 个低成本请求（`max_tokens: 1`）。

```bash
UPSTREAM_API_KEY=<API_KEY> uv run python scripts/probe_upstream.py                 # 输出到终端
UPSTREAM_API_KEY=<API_KEY> uv run python scripts/probe_upstream.py --write-notes   # 写入 UPSTREAM_NOTES 末尾的脚本专用小节
```

脚本不会打印或保存 Key，上游回显的 Key 也会被遮蔽；结果中实测内容与网关推断内容分别标注。

## 目录

```
app/            main.py 入口、config.py 配置、api/ 路由、core/ 代理/鉴权/限流/闸门/告警/错误/usage/日志、
                upstream/ 渠道、db/ 表与迁移
config/         models.yaml 对外模型配置
tests/          fake_upstream/ 假上游、fixtures/ 上游形态夹具（captured/ 为真实抓包回放）、test_*.py
scripts/        probe_upstream.py、gwctl.py（Key 与用量）、reconcile.py（对账）
docs/           UPSTREAM_NOTES.md、DECISIONS.md、captures/ 原始抓包
```

## 阶段 5：本机模拟充值演示

仅开发环境使用，不接支付平台、不收真钱。先 `uv sync`。以下在项目根目录的**新 Bash 终端**运行，不改业务 `.env`；使用独立 SQLite 演示库和本地抓包 E，不需要真实 Key。确保本机 18081 与 18090 端口空闲，不要使用反向代理。

```bash
mkdir -p var/demo
export DATABASE_URL="sqlite+aiosqlite:///$PWD/var/demo/gateway_demo.sqlite3"
export APP_ENV=development MOCK_PAYMENT_ENABLED=true MOCK_MERCHANT_ID=demo
export MOCK_BASE_URL=http://127.0.0.1:18090 MODELS_FILE=config/models.demo.yaml
export MOCK_PAYMENT_SECRET="$(openssl rand -hex 32)" UPSTREAM_API_KEY="$(openssl rand -hex 32)"
export UPSTREAM_API_KEYS='{}' ALERT_WEBHOOK_URL='' SETTLEMENT_JOURNAL_PATH="$PWD/var/demo/settlement_journal.jsonl"
unset MODELS
uv run alembic upgrade head
uv run python -c 'import uvicorn; from tests.fake_upstream.app import FakeUpstreamState,create_fake_upstream; uvicorn.run(create_fake_upstream(FakeUpstreamState()),host="127.0.0.1",port=18081)' & FAKE=$!
uv run uvicorn app.main:app --host 127.0.0.1 --port 18090 --no-proxy-headers & GW=$!
gwctl() { uv run python scripts/gwctl.py "$@"; }
CID=$(gwctl customer create --operator alice --name demo | awk '{print $3}')
KEY=$(gwctl key issue --operator alice --customer "$CID" --models '*' --name demo | tail -1)
api() { curl -sS --noproxy '*' -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' "$MOCK_BASE_URL$1" "${@:2}"; echo; }
chat() { api /v1/chat/completions -d '{"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"hi"}]}'; }
api /v1/balance
chat  # 充值前 402
api /v1/topups -H 'Idempotency-Key: demo-1' -d '{"amount":"10.00"}'
```

复制最后一条返回的 `payment_url`（含 `#` 后的凭证，不要分享），用本机浏览器打开，点“模拟支付成功”。刷新页面不重复入账。也可另下单 `gwctl topup create --operator alice --customer "$CID" --amount 10.00`。取消支付不加钱。订单有效期 30 分钟；重设签名密钥会让已有链接失效。支付成功但回调失败时页面显示等待入账，后台每分钟查单，订单创建超过一分钟后才参与。

```bash
api /v1/balance  # 10.000000
chat            # 本地非流式回放 E，扣 522 微元
api /v1/balance  # 9.999478，冻结 0
gwctl ledger list --customer "$CID"
D=$(TZ=Asia/Shanghai date +%F)
gwctl payments reconcile --from "$D" --to "$D"
gwctl balance verify
kill "$GW" "$FAKE"; wait; unset KEY MOCK_PAYMENT_SECRET UPSTREAM_API_KEY
```

结束后关闭演示终端，避免环境变量影响其他操作。演示数据库保留在 `var/demo/`，不得导入业务库。开发模式也可用 `127.0.0.1` 的独立 PostgreSQL 库 `gateway_demo`。测试库限本机专用 `*_test`，测试会重建它。不要把业务库命名为演示库或测试库。

- `POST /v1/topups` 只接受 1–50000 元的十进制字符串，最多两位小数。同客户同 `Idempotency-Key` 同金额返回原单，金额不同返回 409。`GET /v1/topups/{order_id}` 与 `GET /v1/balance` 只查询当前客户。以上路由仅模拟开关开启时注册。
- `gwctl payments reconcile` 按北京时间付款日核对模拟交易、已付订单及充值账本。单列冲正，不修改余额。退出码 0 一致、1 有差异、2 参数错误。不要与模型用量对账 `scripts/reconcile.py` 混用。
- 单实例结算恢复：业务默认 `var/settlement_journal.jsonl`，每个库必须使用单独持久目录。备份时与数据库一起保留。仅在扣费结算失败后追加恢复记录并刷盘，启动时先重放再回收冻结。重试耗尽仍保护待重放冻结；`settlement_journal_failed` 表示需要人工核查。读取失败或检测到损坏会暂停全局冻结回收，需先备份、核对账本与日志、修复后重启。不能直接删除文件或盲目人工补扣。首次落盘前退出、存储丢失及多实例不在保障范围内。

## 阶段 7：离线日账、毛利、上游余额和审计

**升级前**：备份目标库，用 `uv run alembic upgrade head` 升级至 `0005`。同步更新已有的自动化脚本：客户创建/启停、Key 签发/修改/吊销、模拟订单创建、调账/冲正、对账运行与复核、上游余额快照都要提供 `--operator`。只填非敏感人员或任务标识，不是登录鉴权。对账查询输出仅限授权运营人员查看。

### 1. 准备文件

不联网拉取。由运营人员在 API Explorer 导出与当前库、账户和时间范围一致的完整明细（北京时间 00:00 至次日 00:00，结束不含）。外层查询 ID 不参与匹配，使用 `body.data[].requestId`。把各页原始 JSON 放到 `RECONCILIATION_INBOX`（默认 `var/reconciliation/inbox`）下的 `YYYY-MM-DD/`，先放齐所有页，最后原子发布 `manifest.json`，例如：

```json
{"date":"2026-12-17","scope":"all","complete":true,"total":102,"pages":["page-001.json","page-002.json"]}
```

每页 `body.total` 均应是全查询总数。只有一页也要清单；空日提供一页 `state=OK`、`body.data=[]`、`body.total=0` 的结果并在清单填 0。清单声明的是完整范围，工具不能独立验证你是否使用了筛选条件。单笔样本不要声明为完整日账，继续用 `uv run python scripts/reconcile.py detail.json` 临时检查。文件目录仅授权给操作员与服务账号，保持在 Git 之外。更换导出时先撤下旧清单，再放新页和新清单。

### 2. 执行、查询和人工复核

```bash
gwctl() { uv run python scripts/gwctl.py "$@"; }
gwctl reconcile run --date 2026-12-17 --operator daily
gwctl reconcile run --date 2026-12-17 --file /path/to/page-001.json --operator alice  # 单页，清单放在同目录
gwctl reconcile show <批次ID>
gwctl reconcile review <差异ID> --operator alice --reason 已核对导出
gwctl audit list --from 2026-12-17 --to 2026-12-18 --operator alice
```

`run` 输出 JSON。退出 0：在当前核对范围内无差异；1：有差异或待核查项；2：输入不完整、参数或执行失败。缺文件、缺页、重复 ID 等会产生 `incomplete`，不是零差异。数据库离线时可能无法存批次，检查任务退出码与 ERROR 日志。补齐文件或迟到记录后原命令重跑；变化生成历史版本，连续相同结果复用。`show` 查看明细和最近复核记录，`audit list --object-id <差异ID>` 查全部复核。仅追加复核，不补扣、不解除冻结、不重放模型调用。

`BILLING_EFFECTIVE_AT` 必须取阶段 4 实际扣费启用时间（ISO 8601 带时区）。留空时 `charge_coverage=start_unknown`，不判历史缺少扣费为漏扣。`matched_count` 为用量匹配且无疑点的笔数，不代表资金也一致；检查 `issues`、`error_count` 和 `review_count`。模型、客户、Key 汇总见 `summary`；未关联的上游用量不归给客户。注意跨日请求、直接调用上游、估算用量和上游延迟可能引起单边差异。检查完整性后再复核。`balance verify` 是运行时余额一致性，非历史余额。

外部调度默认关闭。示例（Cron 主机时区必须是北京时间，替换绝对路径，在项目目录执行 `uv sync` 后使用；不指定日期即昨天）：

```cron
0 9 * * * cd /path/to/AiAgent && timeout 30m .venv/bin/python scripts/gwctl.py reconcile run --operator daily
```

监控调度器退出码（外部超时 124）；失败时查明原因后手工补跑。配置 `ALERT_WEBHOOK_URL` 后发送批次摘要，不发明细；未配置只记日志。批次提交和外部通知不是同一个事务，投递失败请直接查批次。

### 3. 毛利与余额估算

```bash
gwctl report margin --from 2026-12-01 --to 2026-12-17  # 可加 --customer UUID 或 --model 模型名
gwctl upstream snapshot --account default --amount 5000 --at 2026-12-17T09:00:00+08:00 --operator alice
gwctl upstream estimate --account default
```

毛利按模型实际扣费减消费冲正及已知历史成本，充值不是收入。收入按入账日、成本按调用发起日，跨日数量单列。成本有缺口时检查 `cost_coverage`，净消费非正不报毛利率。快照按元录入，省略 `--at` 取当前时间；上游充值后重新录入。只用于单一可确认的上游账号，未计站外调用和实际结算折扣。无快照只报消耗；可选 `UPSTREAM_LOW_BALANCE_THRESHOLD` 单位元，执行 `estimate` 时检查，不会自动停服。要每天检查需另行调度此命令。

### 4. 离线复现

`ALERT_WEBHOOK_URL='' TEST_DATABASE_URL='' uv run pytest -q tests/test_daily.py tests/test_reports.py` 在独立临时库用脱敏夹具验证缺文件、制造 1 个输出 token 差异、告警、查询复核、恢复原文件后两笔匹配、账本不变，以及毛利和快照边界。无真实上游、支付或 Webhook 调用。

## 阶段 8A：河北OPC Token平台网页登录

无默认账号，不开放注册。以下为本机体验步骤，**请在新的终端中使用独立本地库**，勿覆盖已有业务 `.env`。从仓库根目录执行：

```bash
uv sync
mkdir -p var/portal
export DATABASE_URL="sqlite+aiosqlite:///$PWD/var/portal/portal.sqlite3"
export WEB_ORIGIN=http://localhost:5173 MODELS='[]' MOCK_PAYMENT_ENABLED=false ALERT_WEBHOOK_URL=''
export SETTLEMENT_JOURNAL_PATH="$PWD/var/portal/settlement_journal.jsonl"
uv run alembic upgrade head
# 以下两条只需首次执行；交互输入两次密码，不要把密码放在命令行中
# 旧 bootstrap-admin 已停用；0010 使用上文 MT-A 本机初始化流程。
uv run python scripts/gwctl.py customer create --name 演示企业 --operator local
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

上述体验不配置可调用模型。现有 PostgreSQL 环境请先备份并确认目标库，迁移从 0005 到 0006；不自动创建客户登录账号，身份表非空时禁止直接降级。日常运行沿用原有模型配置，不要给业务环境设置空的 MODELS。

另开终端，使用 Node 24，在仓库根目录运行：

```bash
cd frontend
npx --yes pnpm@10.15.1 install --frozen-lockfile
npx --yes pnpm@10.15.1 dev
```

浏览器访问 `http://localhost:5173/login`，域名与端口必须和后端 `WEB_ORIGIN` 完全相同，不要混用 localhost 和 127.0.0.1。开发代理 `/api` 指向本机 8000（可用 API_ORIGIN 改），品牌用 VITE_APP_NAME 覆盖，前端环境变量不能含凭据。非本机须用 HTTPS、可信同源反向代理并正确配置来源地址及 SPA 路由回退，不能直接公开开发服务器。

1. 首个管理员登录，在账号管理新建邀请，选客户角色和已有客户，复制一次性链接，经安全渠道交给本人。用独立浏览器窗口打开，设置 12～128 字符的口令，再用邮箱或用户名登录。邀请 24 小时有效，重发废止旧链接；地址片段读取后即清除，不要刷新激活页。
2. 管理员核实身份后可签发 30 分钟重置链接，签发时旧登录即失效，过期或撤销后需要重新签发。停用单个网页用户不影响模型 Key；重新启用须重新邀请或重置。停用整个客户会撤销其会话与链接，重新启用不恢复旧会话。
3. MT-A 不支持无范围恢复，改用[分域恢复流程](docs/MT_A_ENTRIES.md)。
4. 前端检查：在 frontend 下依次执行 `pnpm typecheck`、`pnpm lint`、`pnpm test`、`pnpm build`。首次 `pnpm exec playwright install chromium`，或设置 `CHROMIUM_PATH` 为兼容的本机浏览器路径，再运行 `pnpm test:e2e`。没有全局 pnpm 时用 `npx --yes pnpm@10.15.1` 替代。端到端测试自行使用临时库和 15173/18088 端口，勿共享测试运行输出。设置 `PREVIEW_DIR=../var/preview` 可生成演示账号页面截图。

## 阶段 8B：运营首页与客户开户

升级前备份目标库，核对 `DATABASE_URL`，再执行 `uv run alembic upgrade head`（8B 需要 0007，8F 基线为 0009）。迁移新增管理操作幂等表，有记录时拒绝直接降级。前端在 `frontend/` 执行 `npx --yes pnpm@10.15.1 install --frozen-lockfile`，再执行 `npx --yes pnpm@10.15.1 dev`。

**本地验收**：8A 的 `MODELS=[]` 仅适合体验登录，无法选模型。沿用 8A 独立 SQLite 体验库和 WEB_ORIGIN，在项目根目录的新终端中启动假上游与网关：

```bash
mkdir -p var/portal
export DATABASE_URL="sqlite+aiosqlite:///$PWD/var/portal/portal.sqlite3"
export SETTLEMENT_JOURNAL_PATH="$PWD/var/portal/settlement_journal.jsonl"
export WEB_ORIGIN=http://localhost:5173 MOCK_PAYMENT_ENABLED=false ALERT_WEBHOOK_URL=''
export UPSTREAM_API_KEY="$(openssl rand -hex 32)" UPSTREAM_API_KEYS='{}' MODELS_FILE=config/models.demo.yaml
export NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
unset MODELS
uv run alembic upgrade head
# 空库先按 8A 步骤初始化首位管理员。确保端口空闲。
uv run python -c 'import uvicorn; from tests.fake_upstream.app import FakeUpstreamState,create_fake_upstream; uvicorn.run(create_fake_upstream(FakeUpstreamState()),host="127.0.0.1",port=18081)' & FAKE=$!
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
# 结束网关后执行 kill "$FAKE"，关闭本终端。
```

- 登录 `/admin`。运营及超级管理员在 `/admin/customers` 开户，允许同名，务必核对 UUID。开户仅创建零余额账户，详情页分别发邀请或签发 Key。财务只读客户和用量、无 Key 权限。客户角色不能进入管理区。
- 在 `/admin/api-keys` 管理白名单、RPM 和并发。仅超级管理员可新增 `*`。默认为 60 RPM、并发 5；单 Key 限制不改变上游闸门。明文仅首次提供，响应丢失时核对列表，必要时吊销重签。不得把凭据放进搜索框、截图或工单。停用整个客户会撤销关联会话与邀请；重启用不会复活已吊销 Key。
- 验证消费请在另一个项目根目录终端明确指向同一演示库：`DATABASE_URL="sqlite+aiosqlite:///$PWD/var/portal/portal.sqlite3" uv run python scripts/gwctl.py balance credit --customer <客户UUID> --amount 10 --reason demo --operator local`。本机示例配置仅回放非流式抓包 E，不能用于真实业务。完整双模型、流式、权限及扣费验证用独立测试环境。
- 首页按北京时间自然日，最长 90 天；完成率分母是已记录请求数，不含记录前拒绝的调用。缓存和思考不重复累加。净消费按实际模型扣费减消费冲正的入账日统计；当前余额、客户和 Key 存量不随日期改变。页面不轮询。

## 阶段 8C：模型、渠道与价格管理

### 受控切换（仅由负责人在已备份的目标环境执行）

1. 默认 `MODEL_CONFIG_SOURCE=yaml`，旧的 `MODELS` / `MODELS_FILE` 仍生效，目录网页只读。先核实库名、进程环境、单实例和独占的结算日志路径，备份数据库、当前生效配置和日志。在测试副本演练还原。若用了 `MODELS`，先把**实际生效的非敏感配置**整理成待导入文件，不要直接假定仓库 YAML 等于线上配置。切换前清除旧的 `MODELS` 覆盖。
2. `uv run alembic upgrade head` 升级到当前版本（8C 需 `0008`，8F 需 `0009`），只建结构；不会导入、切换、回填旧账或探测网络。核实服务端 `default` 账号凭据已通过环境注入。业务只支持预设按量 Flash 地址；`MODEL_GATE_LIMIT` 是组的服务器硬上限（默认 32，最高 40），初始容量取 YAML 的 `max_concurrency` 或 `GATE_DEFAULT_CONCURRENCY`，必须不超过硬上限。所有对外别名共用同一容量。
3. 使用下列命令核对差异，确认对外 ID、上游目标、六项单价（输入、缓存、输出）、默认输出、容量、Key 白名单交集和通配授权范围。零毛利不是推荐定价。首次导入须由负责人确认内容；后续变更必须追加 `--revision <预览显示的修订号>`，相同内容重跑不生成版本，未列出项及已有上下架状态保留。批量导入安排在停准入、排空后的维护窗口；运行中日常调整用网页。

```bash
uv run python scripts/gwctl.py models import --file config/models.yaml --dry-run
uv run python scripts/gwctl.py models import --file config/models.yaml --apply --operator local --reason '初始配置核对通过'
```

4. 停止新请求，排空在途并核对冻结、失败重放和 `uv run python scripts/gwctl.py balance verify`。确认配置对等后，在网关及运维 CLI 统一设置 `MODEL_CONFIG_SOURCE=database` 并重启单实例；复查后台目录、授权 Key 的 `/v1/models` 与余额，再开放准入。未初始化、缺凭据、目录损坏或读库失败不回退接单。全部下架时列表为空，渠道停用不改变上架状态。“配置就绪”不代表上游实时健康。
5. 本地假上游必须隔离：阶段 5 演示库按原有规则开启模拟支付，`MODEL_FAKE_URL` 设为 `config/models.demo.yaml` 中完全相同的环回地址，导入文件改用该文件；自动化测试使用 `APP_ENV=test` 和独立本机 `*_test` 或 `gateway_test.sqlite3`。8A 空目录、8B 旧体验仍可用 YAML 模式。禁止将假端点配置用于业务。

### 日常变更及回退

- 管理页面 `/admin/models`、`/admin/prices`、`/admin/channels` 共用 `GET /api/admin/catalog`。超级管理员经 CSRF 验证后，以 `POST /api/admin/catalog` 提交操作、预期目录修订、原因、明确确认和 `Idempotency-Key`；同标识异参或过期编辑返回 409，刷新核实再操作。不要在名称或原因填写隐私、凭据。运营仅看业务信息和售价，财务可查双价，客户无权访问。新增模型默认下架，重新上架恢复原授权，`*` 包含新增上架项。
- 售价和成本是十进制字符串，元/百万 token，至多两位小数；不接受低于成本的售价。修改后只影响后续准入，排队请求不换价，停用、下架在转发前复核。价格恢复复制旧单价创建新版本，不改历史。旧账无版本时按“历史版本未知”处理。对账使用实际发送模型名，缺失则按原请求名；经营报表仍按客户请求模型统计。
- 优先在价格历史恢复或发布新修订。紧急切回 YAML 必须先停准入、排空、检查日志及冻结，保留现场备份，逐项核对回退文件与**当前**有效价格、上架状态和容量（不可重新开放已停用渠道或下架模型）。记录变更单、操作人、原因、时间、目录修订与文件摘要，明确切为 `yaml` 后重启并复查；严禁删历史、降级丢表、双写或自动回退。恢复数据库模式前重新预览和审核差异。

## 阶段 8D：资金与订单管理

已在 8C `0008` 的数据库无需新增迁移。不要为查看演示开启业务库模拟支付。后台 `/admin/funds` 可从客户详情进入，`/admin/orders` 仅在隔离模拟环境查询订单。运营只读脱敏摘要，财务和超级管理员可调账并查看模拟通知，客户无此管理权限。**本阶段没有真实支付或退款。**

### 本机临时演示（Bash / WSL）

以下使用备用端口 18089、15174，不必关闭原 8C 演示。确认已安装后端与前端依赖。使用两个终端，不要公开端口。终端一在仓库根目录执行，输入一次新的临时管理口令：

```bash
(
  set -e
  export PORTAL_ALT_PORTS=1
  export PORTAL_TEST_DIR="$(mktemp -d)"
  export E2E_MOCK_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
  read -rsp '临时管理员口令：' E2E_PASS; printf '\n'
  export E2E_PASS
  uv run python -m tests.portal_server
)
```

终端二在 `frontend/` 执行：

```bash
API_ORIGIN=http://127.0.0.1:18089 npx --yes pnpm@10.15.1 exec vite --host 127.0.0.1 --port 15174 --strictPort
```

浏览器打开 `http://127.0.0.1:15174`，用户名 `admin`。本地脚本初始化临时库、假上游和模拟支付；正常停止时移除演示数据库，不能用于保留运营记录。旧 8C 演示命令请改用上述方式。需要完整订单样例时，在关闭手动演示后从 `frontend/` 运行 `PORTAL_ALT_PORTS=1 pnpm test:e2e`，测试通过原有模拟支付流程建单、重复通知和冲正，管理页面本身不能代客支付。

### 验收与异常处理

1. 选零余额客户，入账 10 元、扣减 2.500001 元、从扣减流水全额冲正，余额应依次为 10、7.499999、10 元。确认页检查客户 UUID、方向、原流水、原因、前后可用额；若余额或可用额将为负要额外确认。停用客户调账不会解禁。完整消费、充值及冻结案例见 `STAGE-8D-TASKS.md` §4.1。
2. `GET /api/admin/funds` 及 `/{customer_id}` 查账户，`/api/admin/ledger` 及 `/{entry_id}` 查流水，`/api/admin/holds` 查冻结。历史列表参数 `page`、`page_size`、`date_from`、`date_to`，默认近 7 天、最多 90 天，北京时间。当前冻结和精确关联默认不限日期。订单及通知分别为 `/api/admin/orders`、`/api/admin/payment-callbacks`，模拟未开启返回 404。到账已冲正不表示支付失败，也不表示退款。
3. `POST /api/admin/funds/preview` 不入账；`/api/admin/funds/commit` 需有效会话、CSRF、确认、预览凭证和 `Idempotency-Key`。预览 5 分钟有效，变动或重启后需重做。响应丢失时保留原标识同参重试并查原流水；刷新后先核账，切勿换标识盲目重做。不同标识的同额操作可能是不同账务。
4. 账实不一致或恢复状态不明时停止人工处理，由授权人员核对目标库、`uv run python scripts/gwctl.py balance verify`、原流水、审计、独占结算日志和告警。不得删除损坏日志、按时长手工解冻或用人工入账掩盖差异。错账按原流水冲正；已冲正记录不能再次冲正。回退应用前暂停资金写入、排空在途并备份数据库和日志，核对未确认回执及待重放记录，保留 `0008` 和全部账务、审计与幂等记录，禁止降级删表。

## 阶段 8E：用量、毛利、对账与审计

8E 复用 8D 临时演示环境（无新增迁移），新增 `/admin/usage`、`/admin/reports`、`/admin/reconciliation`、`/admin/audit`。角色边界：超级管理员全部；财务可看成本、毛利、上游余额、财务相关审计，并上传对账和复核；运营只能看用量、消费汇总和脱敏对账摘要；客户无权访问。**报表是本地记录和估算，不是上游官方实时账单；充值不计收入；无上游余额快照时只显示估算消耗。**

### 使用

- 用量：按北京时间日期、客户、模型、结果、用量来源、估算/待复核筛选；默认近 7 天。运营不显示请求 ID、成本和上游信息；财务不显示 Key 字段。金额显示为十进制字符串。
- 经营报表：展示请求数、完成/估算/缺失/待复核、token、实扣、冲正、净消费；财务额外显示估算成本、估算毛利、毛利率与成本覆盖。按日、模型、客户分组；跨日入账/发起差异单列。
- 完整日账上传：在页面同时选择 `manifest.json` 及它列出的全部分页 JSON，确认日期、范围、页数、总数后提交；服务端不接受服务器路径。默认清单 64 KiB、单页 8 MiB、总大小 32 MiB、2000 页、单日 100000 条。缺页、重复、范围不符、非法 JSON、超限整批拒绝。
- 对账批次与复核：批次列表/详情展示差异分类、严重度、双方计量与复核历史。复核只追加 `follow_up` 或 `no_adjustment` 及原因，不自动调账、不修改原批次或差异。运营只看到聚合摘要。
- 上游余额：财务/超级管理员录入快照（金额为十进制元字符串，最多 6 位小数；省略观测时间使用服务端当前 UTC）；历史只追加不修改。页面显示估算消耗、估算剩余及限制说明。
- 审计：按时间、动作、对象、操作人、结果过滤；旧记录缺少来源显示未知。`gwctl audit list`、`reconcile show/review`、`reconcile run`、`report margin`、`upstream snapshot/estimate` 原命令继续兼容，复核 CLI 可用 `--conclusion`。

### 验收示例

使用独立临时演示库或专用测试库，关闭真实上游与外部告警。上传阶段 7 的脱敏日账样本，核对批次摘要与 `gwctl reconcile show` 一致；人为修改一页 token 后重新上传，应出现新批次和差异且不改账本；追加复核后再次上传修正数据应保留旧批次和旧复核。核对经营报表与 `gwctl report margin --from ... --to ...` 同口径一致。任何缺失成本或余额快照不得显示为确定余额或完整毛利。


## 阶段 8F：客户自助控制台

### 升级与授权检查

- 正式环境由负责人先核实目标库、停新准入、排空请求、核对待重放冻结并备份数据库和独占结算日志，在副本验证恢复后再执行 `uv run alembic upgrade head`。`0009` 只增加客户策略表，不自动授权或改动现有 Key；网关、后台、CLI 须一并升级，不能让旧 CLI 绕过策略。继续使用单实例单 worker。旧版不识别客户总限额，不可混跑。
- `CONSOLE_API_BASE_URL` 填已确认的对外网关地址（HTTPS、以 `/v1` 结尾；本机演示可使用回环 HTTP）。不要填写上游地址、密钥或管理站点。留空则提示联系平台。模型调用只用虚拟 Key，控制台使用网页登录会话，不能互换。
- 超级管理员在客户详情维护策略。首次建议 60 RPM、5 并发、3 把有效 Key，必须明确选模型、填写原因并确认。保存前检查通配、超范围、存量数量、单 Key 上限冲突。先在原管理页显式处理冲突，不能静默变更客户的调用权限。有效 Key 含管理后台和 CLI 签发。只关闭自助不会撤销已有 Key 或解除客户上限。
- 账号按客户主体共享，不按经办人分账。开通后同一主体的任一有效客户账号可吊销该主体管理员签发的 Key。若成员需区分读写，先不开自助。停用单个网页账号不禁用已有模型 Key；紧急止损应吊销相关 Key 或停用整个客户。已转发请求按原结算规则收尾。

### 本机验收（不使用业务库）

按 8D 的两终端临时演示步骤重新启动，使用备用端口时登录 `http://127.0.0.1:15174`，后端 `http://127.0.0.1:18089`。临时环境自动迁移并使用假上游和随机模拟凭据，正常停止会清理数据库。不要拿 8E 预置演示企业当零余额账户。

1. 管理员创建零余额的甲、乙客户，为甲邀请两个客户网页登录账号，为乙邀请一个。在不同浏览器配置文件中激活并登录（两个同浏览器隐私窗口可能共用 Cookie）。检查 `/console` 和「接入指引」。未配置策略时 Key 只读，不能通过直接请求自助签发。
2. 只给甲开通自助，明确选择 `deepseek-v4.1-flash`，总 RPM 6、总并发 2、有效 Key 最多 2。在两个账号下分别创建一把，第三把应被拒。明文仅首次可见，响应不明先刷新核实，勿重复提交或将明文放进截图、日志及聊天。需要换密而没有名额时联系管理员协调。
3. 甲在「订单与充值」模拟充值 10 元，核对已支付及入账流水。按指引调用本机假上游一次，输入 37、输出 50、缓存 0 的样例计价 0.00047400 元、扣费 0.000474 元、余额 9.999526 元。检查另一甲账号可见、乙不可见。用量按发起日，净消费按入账日；冲正不抹掉原扣费。历史未能确认扣费不等于零收费。
4. 检查第二账号吊销第一把 Key，旧 Key 下一次请求 401，补发不重置 60 秒客户窗口。超限可见 `customer_rate_limit_exceeded` 或 `customer_concurrency_limit_exceeded`，与 Key 限流、上游排队忙分开。关闭自助后现有 Key 继续受策略限制。按 `STAGE-8F-TASKS.md` §4 完成双客户、停用、下架、跨日和资金验证。关闭手动演示后再运行同端口的自动化测试。
5. 业务环境不出现收款入口，模拟接口不可用。模拟支付仅本机隔离环境，不能转发收银台链接。支付结果以订单与流水为准；重复回调不重复到账。遇异常先核账，不可直接改余额、手工释放冻结或强制标记成功。

### 回退

先关自助，暂停所有签发入口与新准入，排空并核对冻结、日志、`balance verify`、已签发 Key 和策略。优先前向修复；存在策略时 `0009` 拒绝降级。不能以删策略或旧版网关恢复服务来规避限额。未确认等效的模型、RPM、并发和数量限制前保持停服。保留已发 Key 的吊销状态、账务、审计、幂等和结算日志。单实例的内存窗口在进程重启后重置，维护时预留完整窗口。
