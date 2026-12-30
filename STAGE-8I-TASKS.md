# 8I｜官网扩展：模型广场

> 2026-12-26 · **负责人已确认本机验收通过，版本 `3d570c0`（D-081、082）。** 阶段 8A～H 已验收，8I 开发基线 `0254da5`。8I 是独立官网增补编号，不重开 8H，不是 MT-H。依据 [交接](docs/PROJECT_STATUS.md)、[PRD](PRD.md)、[决策 D-077、079、080](docs/DECISIONS.md)、[原公开清单](docs/8G_CONTENT.md)及[上游事实](docs/UPSTREAM_NOTES.md)。

## 1. 负责人需求与参考资料

最新指令以 [OPC 一站式服务平台 · 晓伴 MoMa](https://js-opc.cn/opcIndex?view=AIToolbox) 主区为参考，筛选置于正文，不改变现有侧栏。公开 HTML 未显示主区，无截图，采用 §3 布局，未核实与参考站的差异。

原草案：新增「模型广场」，参考 [移动云 MoMA 模型广场](https://ecloud.10086.cn/api/page/maas/moma/modelSquare/modelSquareList) **主内容区域，不要左侧导航**。保留河北OPC Token平台的品牌、顶部导航、登录入口与页脚，不仿制对方整个控制台。首批名称以文末原始清单为唯一来源。

该地址据负责人说明需要登录，本稿未访问登录态页面，下面的筛选和布局是实现建议，不是观察到的页面事实。建议负责人在新会话附上本人有权使用的主区脱敏截图：桌面首屏（含筛选及完整一排卡片）、滚动后卡片和分页；如需对齐交互，可附筛选展开或手机图。裁去导航、用户信息、联系方式、账务、地址栏参数及凭据。无需提供账号、Cookie、令牌、网络抓包或网页源码。不绕过登录、不抓私有接口、不嵌入外站、不搬运第三方代码、商标图或未获准文案。

有图时优先对齐主区结构、间距、卡片密度和筛选操作；无图时按 §3 自主设计，不能声称精确复刻。若要求严格对照而未提供参考图，先等图；图中涉及价格、购买、试用、规格等超出范围的内容不照搬。

## 2. 一次性确认的六项建议

| 项 | 推荐方案 |
|---|---|
| 1. 导航 | `首页 / 产品能力 / 应用场景 / 模型广场 / 模型与计费 / 接入文档`，右侧「登录控制台」独立，不计入六项。新公开路径 `/models`；原两个首页锚点、计费页及文档子页保留。不要改 `/v1/models`、`/admin/models` 或 `/console/models` |
| 2. 参考方式 | 有脱敏截图按图对齐主区；无图按下面的横向筛选与卡片方案完成。沿用现有官网配色，不加左栏、第二套站头或大幅营销首屏 |
| 3. 名单 | 按英文逗号和换行拆分、去首尾空白、完全同名去重，保留首次顺序及原大小写；版本、前缀及近似名称不合并。拆分结果仅用于网页展示，不推断是否同一规格或别名 |
| 4. 信息与操作 | 公开模型名、名称系列、可核实的用途标签。按名称搜索、系列和用途筛选、分页、复制名称。暂不做模型详情、价格、排行榜、收藏、试用、申请或购买 |
| 5. 数据边界 | 仅 `/models` 对 D-077 的「不展示具体模型」作静态名单例外。无需登录，已登录访客看到相同内容。不连接租户目录、后台、上游或外站，名单不表示已上架、可售或可调用，不变更 PRD §10 |
| 6. 验收 | 仅本机前端和文档，按 §5 手验与完整回归；交付截图、清单核对、失败及剩余风险，负责人另行验收。未经授权不提交、不推送、不部署 |

## 3. 页面与交互

**目标：访客进入后能立即看见模型、快速找出同系列不同版本，并知道实际调用资格在哪里查。**

1. 主区与现有官网内容网格对齐。标题「模型广场」，紧邻一行说明：「以下为模型展示清单，不代表已接入或可调用。实际授权与售价请登录企业控制台查看。」使用 `/workspace` 现有身份分发，不用查询登录状态来切换文案。保留「本机演示 · 暂不对外销售」。
2. 上方紧凑工具区：带可见标签的名称搜索框和清空、横向系列与用途筛选、结果数及「重置筛选」。系列建议按名称中的 DeepSeek、Qwen、GLM、MiniMax、Kimi 等归组，AITC 前缀保留可搜索；无法确定的归「其他」。用途如语音识别、语音合成、图像、视频、翻译、向量检索与重排，仅对有明确依据的条目标注；其余可选「未分类」，不因名称编造模型能力、厂商归属、参数、上下文、热度、日期、限额或介绍。分类只帮助检索，不宣称本网关支持相应接口。
3. 下方卡片：本地绘制的系列字标或几何标记、完整模型名称、系列及适用标签、复制名称。名称可换行，不裁掉版本后缀；区分 Flash、Pro、Realtime 和近似版本。复制保留大小写及标点，失败提示手动选择，不伪报成功。无价格占位、虚假「可用」状态、卡片假链接或不可操作按钮。公共示例不把展示名当作企业实际调用 ID。
4. 首次显示全部结果，建议每页 12 条；桌面约 3 列、平板 2 列、手机 1 列，按可用宽度调整。搜索去首尾空格、不区分大小写、按连续子串匹配；两个筛选维度各单选、可回到「全部」，与搜索取交集。条件变化回第一页，翻页保留条件。零结果显示「没有找到匹配的模型」及重置入口。重置恢复全量首屏。只保存于页面内存，不上传搜索词、不写 URL、日志或浏览器持久存储。
5. 窄屏筛选换行或折叠，展开/关闭状态明确。主导航能容纳六项和登录按钮，不挤压品牌。键盘可完成搜索、清空、筛选、翻页和复制；焦点清晰，选中不只依赖颜色，结果数和复制反馈可读屏，尊重减少动效。移动菜单点路径后收起，Esc 可退出。

## 4. 实施顺序与边界（授权后）

- 先核对 HEAD、未提交改动、§6 名单与可用截图，确认决策状态。更新 [公开内容清单](docs/8G_CONTENT.md) 和决策，明确授权名单、可见路径、撤回及审核规则。新名称仍由负责人确认，不从上游自动同步。
- `frontend/src/Router.tsx` 增加精确公开路径；`frontend/src/site/Site.tsx` 增加导航、标题、描述与独立懒加载分支。当前非首页默认进入 `Guide`，不可让新路径误入文档或私有 Workspace。核对站点路径类型、主导航当前项、页脚、跳到正文、返回历史及计费页引导文案。不要复用文档侧栏。原五页仅链接到广场，不预加载名单。
- 在 `frontend/src/site/` 内独立维护展示数据、模型广场组件和局部样式；搜索和分页在本地完成，无新依赖为默认。公开目录与经营目录完全分开，不导入 `config/models.yaml`、测试夹具、查询客户端或私有组件。外站字体、图标、图片、统计脚本均不加载。禁止新增后端路由、模型真实配置、数据库变更、Key、计量计费、权限、支付或部署逻辑。
- 补 Vitest 与 Playwright。`frontend/e2e/site.spec.ts` 原五页断言包含 `deepseek` 禁词；**保持原五页检查完整**，新页单独核对批准的名称集合和禁止字段。不能全站删除禁词、放宽价格或私有网络校验。原来明确允许的导航链接与型号正文分开检查。额外核查原站单测、路由分包及构建产物。撤回时一并移除入口、路由及公开数据包并重建，不只隐藏菜单。

## 5. 验收与交付

负责人已验收；以下保留原验收清单，实际执行结果见[交接记录](docs/PROJECT_STATUS.md#8i-本机交接2026-12-26)。

- [ ] 不开后端，首页和其他公开页从桌面、移动导航可进入 `/models`；可直达、刷新、返回、继续到计费和接入文档，原页面标题及锚点正常。公共页不触发身份、经营、模型或第三方请求，不包含真实凭据、租户配置、成本、数字报价、对话或内部上游地址。登录分发及退出后后退仍按原规则。
- [ ] 将所有分页卡片标题按顺序与 §6 独立整理结果逐项比较，查漏项、重复、额外条目、大小写、逗号拆分及长名称。搜索 `deepseek`、`  GLM-5.3  `、`AITC-`、`Realtime`、不存在的名称，测试组合筛选、清空、末页、空态、复制成功和权限拒绝，不把相似名称错误合并。
- [ ] 桌面 1440、平板 820、手机 390 及 320px 下无整页横向溢出；检查键盘、读屏标签、点击目标、长标题及导航折叠。核对生产构建首页未加载广场数据或私有工作区。仅留本机脱敏截图于 `var/preview/8i/`，至少含三端首屏、筛选和空态，不入库。
- [ ] 按 [AGENTS](AGENTS.md) 与 [阶段 8 总纲 §6](STAGE-8-TASKS.md) 执行：pnpm 冻结安装、类型、ESLint、Vitest、生产构建，Playwright 默认、CD、EF、site、8h 五组分别新环境串行，新增广场场景归 site；Ruff 检查及格式、临时 SQLite 和独立本机 PostgreSQL `*_test` 各一轮全量、Git 空白及相对链接。沿用纯官网 8G 口径，8H 的三轮不折算本轮结果。保留全部历史用例与安全断言。先核实隔离目录不含 `.env`、内存库兜底、live 和外部告警禁用，只用假上游、模拟支付，不接管现有端口。无法隔离则停下说明。
- [ ] 更新 README、公开清单、决策及交接，记录实际版本、执行命令、结果、退出码、跳过与失败修复、截图和手验步骤。分清目录展示、真实接入和商业授权。负责人验收前不得标记完成。

## 6. 负责人提供的原始名单（保留重复与逗号）

核对基准：原始 88 行，拆分后 92 项，精确去重后 **87 个名称**。`GLM-5.1`、`GLM-5.2`、`GLM-5.3`、`GLM-5.3-Flash`、`MiniMax-M2.5` 各重复一次。每页 12 条时共 8 页，末页 3 条。无其他筛选时 `deepseek`、`GLM-5.3`、`AITC-`、`Realtime` 分别命中 9、2、4、5 项。

仅供核准展示与验收核对，非上游事实证明，不向原五页、经营配置或调用白名单写入。

```text
AITC-DeepSeek-V4-flash
AITC-Minimax-M2.5
AITC-Qwen3-ASR-1.7B
AITC-Qwen3.5-35B-A3B
CosyVoice
DeepSeek-V3.2,DeepSeek-V3,DeepSeek-V3-0324,DeepSeek-V3.1
DeepSeek-V4-Flash-0731
DeepSeek-V4-Pro-0813
DeepSeek-V4.1-Flash-1017
DeepSeek-V4.1-Flash
GLM-5.1
GLM-5.1
GLM-5.2
GLM-5.2
GLM-5.3
GLM-5.3-Flash
GLM-5.3-Flash
GLM-5.3
GLM-5.4
HappyWan-Prime
HappyWan
Hy3
Hy4.1-Flash,Hy4-Flash
Hy4
JIUTIAN-ICT-35B-256K
JT-VL-Chat-40B
JIUTIAN-safe-40b
JIUTIAN-236B-256k-chat
JIUTIAN-35B-256k-chat
Kimi-K3
Kimi-k3.1-pro
Kimi-K3.2-Flash
MiniMax-H3-Image
MiniMax-H3-Max
MiniMax-H3
MiniMax-M2.5
MiniMax-M2.5
MiniMax-M3
MiniMax-M3.1-Flash
MiniMax-M4
Qwen3.5-27B
Qwen3.5-397B-A17B
Qwen3.5-4B
Qwen3.5-9B
Qwen3.6-35B-A3B
Qwen3.7-Flash
Qwen3.8-27B
Qwen3.8-Flash
Qwen4-Max
SenseVoice
bge-base-zh-v1.5
BGE-M3
bge-reranker-v2-m3
CosyVoice-v3.5-Flash
Fun-ASR
Fun-ASR-Flash-8K-Realtime
Fun-ASR-Realtime
GUI-Plus
HappyHorse-1.0-Video-Edit
HappyHorse-1.1-I2V
HappyHorse-1.1-R2V
HappyHorse-1.1-T2V
Qwen-Audio-3.0-ASR-Flash
Qwen-Audio-3.0-ASR-Flash-Streaming
Qwen-Audio-3.0-TTS-Flash
Qwen-Audio-3.1-ASR-Flash-Streaming
Qwen-Audio-3.1-ASR-Flash
Qwen-Image-2.0-Pro
Qwen-Image-3.0
Qwen-Image-3.0-Pro
Qwen-MT-Flash
Qwen-MT-Plus
Qwen3-ASR-Flash
Qwen3-ASR-Flash-Realtime
Qwen3-LiveTranslate-Flash
Qwen3-Omni-Flash
Qwen3-TTS-Flash
Qwen3-VL-Plus
Qwen3.5-Flash
Qwen3.5-Omni-Flash
Qwen3.5-Omni-Flash-Realtime
Qwen3.5-Omni-Plus
Qwen3.5-Omni-Plus-Realtime
Qwen3.6-Flash
Qwen3.6-Plus
Qwen3.7-Max
Qwen3.7-Plus
Qwen3.8-Max
```
