# 监控小鲸与标准小鲸能力对比

2026-12-22　/　源码对比　/　[监控 · feat/ai_upgrade · 34e8566baa](https://github.com/TencentBlueKing/bk-monitor/tree/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale)　·　[上游 · develop · c6a0dea5e](https://github.com/TencentBlueKing/bk-aidev-agent/tree/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages)

**监控已具备主要对话和告警诊断能力。最值得先补的是输入框指令、操作反馈和会话稳定性。模型切换、文件分析、运行中追加要求和断线续传都需要后端配合。**

共 35 项差异、策略选择和可选扩展，按完成每项所需的主要支持互斥归类。13 项可由前端处理，3 项取决于已有配置，另 19 项需要后台 API 或执行端配合。这些条目不等同于 35 个缺陷。

| 主要依赖 | 项数 | 判断标准 |
| --- | --- | --- |
| 纯前端 | 13 | 可用现有组件、浏览器能力或现有接口完成，可能需要调整前端依赖。 |
| 依赖已有配置 | 3 | 依赖当前接口返回的配置。字段和值确认可用后，前端即可接入。 |
| 需要后台 API | 7 | 需要补接口、扩字段或增加存储与授权，前端也要接入。 |
| 需要执行端配合 | 12 | 需要模型、工具、检索或任务执行端实际支持，可能同时需要网关改动。 |

## 建议先做什么

**先补能直接改善排障体验的前端功能**　把现有指令放到输入框，提交失败恢复表单，统一生成期工具状态，补上快捷键和监控时区。先用已有调用链，减少用户切页面和重新填写的次数。

**先验证执行端，再开放需要持续运行的操作**　监控主动关闭了原流接管。若对话中要澄清、审批或追加指令，后台必须能识别同一任务并保存状态。优先确认这些协议，避免重复推理或重复执行工具。

**保留监控已有的告警工作流**　告警侧栏、业务隔离、生成式卡片、动态追问和临时分析已经接入。建议保留自定义宿主，逐项复用上游能力，单独验证依赖兼容性。

| 节奏 | 目标 | 涉及编号 | 建议动作 | 完成条件 |
| --- | --- | --- | --- | --- |
| 第一批 | 让已有能力更容易使用 | 01、06、14、31、33 | 把上下文合适的指令放入输入框，失败时保留表单，统一生成期操作状态与时区，并提供键盘入口。配置核实后可加入 02 和 03。 | 不改现有保存和推理接口。用主站与独立 Trace 两类入口验证，不影响临时分析和卡片追问。 |
| 并行验证 | 先验证会话与中断安全 | 08–11、19、20 | 先测切会话、迟到响应、保存期取消和删除失败。由后台确认是否能保留并接管运行，是否会发问答或审批中断。 | 没有可回放流时保留 status 过滤。未支持中断恢复的场景不应展示看似可提交的操作。 |
| 第二批 | 让用户的选择真正影响诊断 | 04、05、15–18、27 | 先对齐目录与运行端授权，再接选择器和资源标签。模型、指定工具、知识范围都要用执行结果验收。追加输入需要单独评估执行器支持。 | 用实际使用的模型编码、工具调用和检索来源验证，不能只看 UI。Flow 另按 21 的业务需求评估。 |
| 按场景推进 | 文件分析和多人协作 | 22–26、28、29 | 文件先解决空会话、存储和权限，再做附件问答与产物回放。分叉能让排障人员保留两条思路。分享则需要独立评审接收范围。 | 文件过期重签、业务切换、告警撤权和分享脱敏通过后再开放对应入口。 |

## 对照范围与版本

标准宿主指 ai-blueking，聊天界面指 chat-x，通信与状态管理指 chat-helper。链接指向固定提交和行号。标为本地实装的条目来自 src/trace/node_modules/ 下的锁定依赖，文件不会随业务仓库提交。

**版本与对照范围**　监控为 feat/ai_upgrade，核对时与本地 origin/master 相同。上游按用户指定的 develop 获取独立快照，三个包在该提交均标为 3.2.0-beta.8。这里的“最新”指该分支取证时的源码，未比较 npm 发布通道。

[监控前端 · package.json L14-19](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/package.json#L14-L19) · [监控仓库 · pnpm-lock.yaml L853-870](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/pnpm-lock.yaml#L853-L870) · [标准宿主 · package.json L1-4](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/package.json#L1-L4) · [上游组件 · package.json L1-4](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/package.json#L1-L4) · [上游 SDK · package.json L1-4](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/package.json#L1-L4)

**监控实际使用的组件**　src/trace 声明 ai-blueking 3.2.1-beta.1，当前对话页面实际直接装配 chat-x 3.2.1-beta.1、chat-helper 3.2.0-beta.3 和 ai-whale-cards 0.1.3。标准宿主额外组织菜单、模型、上传、中断等行为。仅替换 ai-blueking 依赖不会让当前入口自动获得它们。

[监控前端 · ai-whale.tsx L45-65](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L45-L65) · [监控前端 · ai-whale.tsx L998-1040](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L998-L1040) · [监控前端 · chat-client.ts L178-181](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L178-L181) · [标准宿主 · chat-bot.vue L7-64](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L7-L64)

**升级需要保护的差异**　监控卡片包的可选 peer 指定 chat-x 3.2.1-beta.1，已使用 generativeUi 注册表。上游本次容器未找到同名接入。先对齐兼容的组件产物和卡片回归，再考虑统一版本。锁版 helper 已提供模型、档位、分叉、分享和文件等底层方法。

[监控仓库 · pnpm-lock.yaml L1789-1804](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/pnpm-lock.yaml#L1789-L1804) · [监控前端 · ai-whale.tsx L364-407](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L364-L407) · `@blueking/chat-x/dist/index.js L12764-12814` · [上游组件 · chat-container.vue L390-435](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L390-L435) · `@blueking/chat-helper/dist/http/module/agent.d.ts L1-11` · `@blueking/chat-helper/dist/http/module/session.d.ts L17-37` · `@blueking/chat-helper/dist/http/module/message.d.ts L22-34`

**后台接口范围**　监控客户端走站点下的 ai_whale/chat/，附带业务 ID，按页面补来源。监控端有自己的业务权限、参数校验和任务执行。上游插件的同名路由仅用于说明目标能力。下文“缺路由”指本提交的监控入口未找到等价实现。

[监控前端 · chat-client.ts L68-74](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L68-L74) · [监控前端 · chat-client.ts L136-168](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L136-L168) · [监控接口 · urls.py L16-20](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/urls.py#L16-L20) · [监控接口 · views.py L45-98](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L45-L98) · [监控接口 · resources.py L463-526](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L463-L526) · [上游插件 · urls.py L20-32](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/urls.py#L20-L32)

**运行条件**　代码默认 AI_AGENT_BACKEND=aidev、AI_AGENT_STREAM_PROTOCOL=legacy，生成式卡片开关默认关闭。AG-UI 会话流要求 Hermes。生产可能覆盖配置。本次没有调用线上接口、读取现场配置或运行页面，以下均为源码判断与待验收建议。

[监控仓库 · default.py L1762-1765](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/config/default.py#L1762-L1765) · [监控仓库 · default.py L1786-1789](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/config/default.py#L1786-L1789) · [监控执行端 · agui_api.py L46-62](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui_api.py#L46-L62) · [监控接口 · resources.py L488-501](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L488-L501)

## 四种容易混淆的对话操作

后端需要区分新任务、接管现有输出、从人工暂停点继续和向运行中的任务追加输入。

| 用户场景 | 监控现状 | 触发条件或步骤 | 动作 | 目标结果 |
| --- | --- | --- | --- | --- |
| 普通提问 | 已接入 | 保存用户消息 | 启动新轮次 | 流式回答 |
| 网络断开 | 主动关闭 | 查询运行状态 | attach 接原流 | 补回缺失片段 |
| 等待用户 | 未接完整 | 收到 interrupt | 按原 ID 提交 resume | 从暂停点继续 |
| 追加要求 | 未接入 | 生成仍在继续 | chat_steer/ 追加输入 | 原流确认吸收 |

## 35 项差异速查

优先级为评审建议。P1 表示先做或先核实风险，P2 表示按诊断场景推进，P3 表示先确认需求与访问边界。每项的上游行为和监控现状来自源码，改动建议与验收场景尚未实施。

| 编号 | 功能 | 监控状态 | 主要依赖 | 建议优先级 |
| --- | --- | --- | --- | --- |
| 01 | [输入框里的快捷指令](#gap-01) | 局部接入 | 纯前端 | P1 |
| 02 | [预设问题与 Prompt 菜单](#gap-02) | 未接入 | 依赖已有配置 | P1 |
| 03 | [站点划词指令和回填](#gap-03) | 局部接入 | 依赖已有配置 | P2 |
| 04 | [斜杠菜单指定 Skill、MCP 和工具](#gap-04) | 未接入 | 需要执行端配合 | P2 |
| 05 | [指定知识库或文档作为上下文](#gap-05) | 未接入 | 需要执行端配合 | P2 |
| 06 | [指令提交失败后恢复表单](#gap-06) | 处理较弱 | 纯前端 | P1 |
| 07 | [新会话的预置助手消息](#gap-07) | 配置受限 | 需要后台 API | P3 |
| 08 | [快速切会话与流式快照一致性](#gap-08) | 处理较弱 | 纯前端 | P1 |
| 09 | [批删失败回滚与消息 ID 回填](#gap-09) | 处理较弱 | 纯前端 | P1 |
| 10 | [首条消息保存期间取消](#gap-10) | 处理较弱 | 纯前端 | P1 |
| 11 | [断网、刷新和切回时接续原回答](#gap-11) | 主动关闭 | 需要执行端配合 | P1 |
| 12 | [新建、历史和划词的独立开关](#gap-12) | 配置差异 | 依赖已有配置 | P2 |
| 13 | [指定历史会话与首次打开策略](#gap-13) | 策略不同 | 纯前端 | P2 |
| 14 | [生成期间的工具禁用与智能体差异](#gap-14) | 局部接入 | 纯前端 | P1 |
| 15 | [查看当前可用的模型](#gap-15) | 未接入 | 需要后台 API | P1 |
| 16 | [切换模型并真正用于本轮](#gap-16) | 局部接入 | 需要执行端配合 | P1 |
| 17 | [按模型设置思考深度](#gap-17) | 未接入 | 需要执行端配合 | P2 |
| 18 | [生成中追加指令与失败重试](#gap-18) | 未实现 | 需要执行端配合 | P2 |
| 19 | [智能体澄清问题与自由回答](#gap-19) | 缺恢复逻辑 | 需要执行端配合 | P1 |
| 20 | [工具审批的等待、刷新与取消](#gap-20) | 缺恢复逻辑 | 需要执行端配合 | P1 |
| 21 | [Flow 任务详情、重试与跳过](#gap-21) | 场景未接 | 需要执行端配合 | P3 |
| 22 | [上传截图、日志和多文件](#gap-22) | 主动关闭 | 需要后台 API | P2 |
| 23 | [撤销上传与清理未发送附件](#gap-23) | 未接入 | 需要后台 API | P2 |
| 24 | [带附件提问、多模态推理与重发](#gap-24) | 发送受限 | 需要执行端配合 | P2 |
| 25 | [AI 产物列表与再次引用](#gap-25) | 局部接入 | 需要执行端配合 | P2 |
| 26 | [产物预览、下载和过期后重签](#gap-26) | 缺下载回调 | 需要后台 API | P2 |
| 27 | [知识检索过程与参考文档](#gap-27) | 依赖事件 | 需要执行端配合 | P3 |
| 28 | [从某轮创建分支并回到原会话](#gap-28) | 主动隐藏 | 需要后台 API | P2 |
| 29 | [选择对话轮次并分享链接](#gap-29) | 主动隐藏 | 需要后台 API | P3 |
| 30 | [自定义多选操作](#gap-30) | 可选扩展 | 纯前端 | P2 |
| 31 | [键盘唤起小鲸](#gap-31) | 未接入 | 纯前端 | P1 |
| 32 | [悬浮球位置、最小化和全屏偏好](#gap-32) | 局部接入 | 纯前端 | P2 |
| 33 | [消息时间与监控时区一致](#gap-33) | 局部接入 | 纯前端 | P1 |
| 34 | [页面控制输入、会话及生命周期事件](#gap-34) | 局部接入 | 纯前端 | P2 |
| 35 | [错误分类、去重和宿主通知](#gap-35) | 局部接入 | 纯前端 | P2 |

## 已经具备、升级时需要保留的能力

### 主站与独立页面共用对话

Vue2 主站校验路由、只读和业务权限，通过桥接按需挂载 Vue3 实例。子应用优先复用，独立 Trace 页面校验业务开关、用户及业务名单后才可按需创建。 保留宿主单例、切换业务销毁和入口限制，避免叠加第二套悬浮球。

[监控主站 · app.tsx L1038-1049](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/pages/app.tsx#L1038-L1049) · [监控主站 · ai-whale.tsx L148-175](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/components/ai-whale/ai-whale.tsx#L148-L175) · [监控前端 · ai-whale-access.ts L9-52](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-common/utils/ai-whale-access.ts#L9-L52) · [监控主站 · ai-whale-bridge.ts L33-81](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/components/ai-whale/ai-whale-bridge.ts#L33-L81) · [监控前端 · handle.ts L30-101](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/handle.ts#L30-L101)

### 业务上下文与入口

首页提问、Grafana 仪表盘、Trace 和 Profiling 有各自的调用位置。请求补充业务与页面来源，支持非 CMDB 负数业务。 业务入口有条件。策略配置相关旧图标的开关仍固定返回 false，不能把所有同名入口都计为可用。

[监控主站 · recent-favorites-tab.tsx L227-243](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/pages/home/new-home/components/recent-favorites-tab.tsx#L227-L243) · [监控主站 · dashboard-aside.tsx L577-591](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/pages/grafana/dashboard-container/dashboard-aside.tsx#L577-L591) · [监控前端 · trace-detail-header.tsx L138-150](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/pages/main/inquire-content/trace-detail-header.tsx#L138-L150) · [监控前端 · profiling-retrieval-view.tsx L240-255](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/pages/profiling/components/profiling-retrieval-view.tsx#L240-L255) · [监控主站 · ai-whale-icon.tsx L45-53](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/components/ai-whale-icon/ai-whale-icon.tsx#L45-L53) · [监控前端 · chat-client.ts L57-74](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L57-L74) · [监控前端 · chat-client.ts L136-168](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L136-L168)

### 告警停靠和跨业务诊断

由告警详情注册侧边栏目标，在浮窗和停靠模式间切换。追问携带 alert_id 和 bk_biz_id，生成中收到业务诊断时可先放进草稿。 页面业务与正在查看的诊断业务可以不同。升级后优先验证收起、退出停靠、切回原业务和历史恢复。

[监控前端 · ai-whale.tsx L229-304](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L229-L304) · [监控前端 · ai-whale.tsx L459-493](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L459-L493) · [监控前端 · use-ai-whale-chat.ts L69-74](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L69-L74) · [监控前端 · use-ai-whale-chat.ts L412-425](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L412-L425) · [监控前端 · use-ai-whale-chat.ts L712-759](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L712-L759)

### 生成式诊断卡片

通过 ai-whale-cards 注册业务组件，支持加入聊天、受控跳转、同会话追问和历史引用。后端按发布记录与当前访问范围检查。 受 AI_WHALE_GENERATIVE_UI_ENABLED 等开关影响。替换 chat-x 时必须保留 generativeUi、历史权限复核和降级文本。

[监控前端 · ai-whale.tsx L348-407](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L348-L407) · [监控前端 · ai-whale.tsx L998-1006](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L998-L1006) · [监控执行端 · agui_api.py L512-526](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui_api.py#L512-L526) · [监控执行端 · generative_ui.py L1480-1504](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/generative_ui.py#L1480-L1504) · [监控执行端 · generative_ui.py L1537-1558](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/generative_ui.py#L1537-L1558) · [监控仓库 · default.py L1786-1789](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/config/default.py#L1786-L1789)

### 回答后的动态追问

最后一条完整回答触发 POST prompt_suggestion/。过滤空值，最多 3 条、每条不超过 60 个字符，点击或 Tab 填入空草稿。 非 Hermes 路径返回空列表。这个请求与预设 Prompt、UserQuestion、流中的 monitor.report_suggestions 含义不同。

[监控前端 · use-ai-whale-chat.ts L163-191](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L163-L191) · [监控前端 · use-ai-whale-chat.ts L232-239](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L232-L239) · [监控前端 · ai-whale.tsx L916-974](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L916-L974) · [监控接口 · resources.py L341-364](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L341-L364) · [监控执行端 · agui.py L655-664](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui.py#L655-L664)

### 历史、标题与临时会话

已有时间分组、已加载标题搜索、分页、手动改名、首轮自动命名、删除及不同业务筛选。指定分析指令可使用临时会话。 与上游历史下拉的本地标题过滤基本一致。自动命名接口受 ENABLE_AI_RENAME 控制，关闭时用用户问题命名。

[监控前端 · session-history.tsx L53-87](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/session-history.tsx#L53-L87) · [监控前端 · session-history.tsx L116-141](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/session-history.tsx#L116-L141) · [监控前端 · session-history.tsx L181-185](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/session-history.tsx#L181-L185) · [标准宿主 · index.vue L109-119](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/ai-header/history-dropdown/index.vue#L109-L119) · [监控前端 · use-ai-whale-chat.ts L196-223](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L196-L223) · [监控前端 · use-ai-whale-chat.ts L609-663](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L609-L663) · [监控前端 · shortcuts.ts L37-48](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/shortcuts.ts#L37-L48) · [监控接口 · resources.py L152-172](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L152-L172)

### 基本消息操作

有用户编辑、重新生成、删除一轮、点赞与点踩、原因标签和评论。复制由组件处理。普通文本发送失败可回填。 重新生成和编辑都会删掉目标及后续消息，分支会话值得独立评估。反馈使用持久用户记录 ID。

[监控前端 · use-ai-whale-chat.ts L379-393](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L379-L393) · [监控前端 · use-ai-whale-chat.ts L493-572](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L493-L572) · `@blueking/chat-x/dist/index.js L12372-12377` · [监控接口 · resources.py L175-213](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L175-L213)

### 消息阅读与执行展示

实装组件默认启用消息定位和过程折叠，提供侧栏、长消息展开及工具调用展示。监控的自定义消息插槽仍调用默认 MessageRender。 组件可展示某种内容不保证每个后端都会下发。通用工具记录和可操作的 Flow 节点需要分开验收。

`@blueking/chat-x/dist/index.js L12764-12814` · `@blueking/chat-x/dist/index.js L11957-11968` · `@blueking/chat-x/dist/index.js L13155-13190` · [监控前端 · ai-whale.tsx L942-952](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L942-L952) · [监控执行端 · agui.py L475-539](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui.py#L475-L539)

### 流式聊天和停止

监控先保存用户消息再开流，处理待发送、生成中、停止和异常提示。AG-UI 路径后端按用户和会话停止当前任务。 有停止按钮和 stop 路由，仍需核实部署开关。停止、原流接管、人工中断恢复分别有不同的请求语义。

[监控前端 · use-ai-whale-chat.ts L224-231](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L224-L231) · [监控前端 · use-ai-whale-chat.ts L328-366](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L328-L366) · [监控前端 · chat-client.ts L154-168](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L154-L168) · [监控接口 · resources.py L492-526](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L492-L526) · [监控接口 · resources.py L533-543](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L533-L543)

## 1　输入与上下文

<a id="gap-01"></a>

### 01　输入框里的快捷指令

**局部接入　/　纯前端　/　P1**

- **上游功能**　输入区列出指令，带参数的打开表单。标准宿主优先用传入列表，否则用智能体 commands。
- **监控现状**　已有内置与站点指令合并、页面默认值、选中表单和提交回调。传给容器的 shortcuts 却是空数组，用户只能从部分页面或划词等入口发现指令。
- **前端工作**　将可在当前页面运行的指令转成 Shortcut，沿用同 ID 内置优先及隐藏字段规则。
- **后台与数据**　沿用 agent/info/、session_content/ 的 property.extra.command、context 和结构化 cite。只开放已支持的命令，无需新增路由。
- **建议验收**　从输入框发起一次 Trace 分析，核对业务、应用默认值、临时会话和再次编辑，其他页面不出现不适用的指令。

[标准宿主 · chat-bot.vue L42-61](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L42-L61) · [上游组件 · chat-input.vue L89-103](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-input/chat-input.vue#L89-L103) · [标准宿主 · shortcut-manager.ts L45-57](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/shortcut-manager.ts#L45-L57) · [监控前端 · ai-whale.tsx L1005-1025](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L1005-L1025) · [监控前端 · use-ai-whale-chat.ts L241-249](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L241-L249) · [监控前端 · use-ai-whale-chat.ts L427-473](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L427-L473) · [监控前端 · shortcuts.ts L46-96](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/shortcuts.ts#L46-L96) · [监控前端 · shortcuts.ts L111-139](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/shortcuts.ts#L111-L139)

<a id="gap-02"></a>

### 02　预设问题与 Prompt 菜单

**未接入　/　依赖已有配置　/　P1**

- **上游功能**　反斜杠或加号打开可复用问法，选中后整体替换草稿，用户可继续编辑。宿主可直接提供 prompts，也可回退到站点预设。
- **监控现状**　开场白和回答后的动态追问已接。menuSources 为空，没有把会话配置中的预设问法映射到输入菜单。
- **前端工作**　将问法映射成 type=prompt 的名称和正文，保留编辑确认。提示整体替换行为，避免误覆盖告警草稿。
- **后台与数据**　核对 GET agent/info/ 的 conversation_settings.predefined_questions 是否随场景下发。若先用本地模板则纯前端即可，不依赖 prompt_suggestion/。
- **建议验收**　空列表无空分组。选择“分析近一小时波动”后仍能改时间再发送，动态追问不受影响。

[标准宿主 · use-chatbot-state.ts L132-162](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-chatbot-state.ts#L132-L162) · [标准宿主 · build-menu-sources.ts L54-78](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/utils/build-menu-sources.ts#L54-L78) · [上游组件 · constants.ts L37-65](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-input/input-menu/constants.ts#L37-L65) · [上游组件 · chat-input.vue L344-358](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-input/chat-input.vue#L344-L358) · `@blueking/chat-helper/dist/http/transform/agent.ts.js L32-82` · [监控前端 · ai-whale.tsx L998-1016](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L998-L1016) · [监控前端 · use-ai-whale-chat.ts L163-190](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L163-L190)

<a id="gap-03"></a>

### 03　站点划词指令和回填

**局部接入　/　依赖已有配置　/　P2**

- **上游功能**　上游按有效指令集和自定义过滤器生成划词菜单，支持限制可见数量、表单字段回填。无表单指令可把选区作为引用。
- **监控现状**　有“添加到聊天”、Trace ID 和 PromQL 判断，但菜单只筛内置指令，执行也只回查内置表。站点命令即使被读取也不会由此进入。
- **前端工作**　统一菜单和点击时的查找来源，兼容 fillBack、选择文本规则、无表单引用。保留不应出现在划词中的指令。
- **后台与数据**　核对 commands[].components、fill_back、fill_regx、status 等配置及其可用性。既有命令执行仍走原请求，新命令另验后端。
- **建议验收**　选中非 Trace 文本不会给出 Trace 分析。站点命令仅填目标字段，隐藏参数仍来自本业务。

[标准宿主 · use-ai-selection.ts L36-69](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-ai-selection.ts#L36-L69) · [标准宿主 · prop-defaults.ts L53-57](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/config/prop-defaults.ts#L53-L57) · [标准宿主 · use-shortcuts.ts L62-96](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-shortcuts.ts#L62-L96) · [上游 SDK · agent.ts L35-62](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/transform/agent.ts#L35-L62) · [监控前端 · ai-whale.tsx L332-346](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L332-L346) · [监控前端 · shortcuts.ts L63-72](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/shortcuts.ts#L63-L72) · [监控前端 · shortcuts.ts L97-109](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/shortcuts.ts#L97-L109)

<a id="gap-04"></a>

### 04　斜杠菜单指定 Skill、MCP 和工具

**未接入　/　需要执行端配合　/　P2**

- **上游功能**　用户用 / 或加号指定希望使用的能力，例如选择日志查询工具后再写诊断条件。Skill 来自 related_skills，MCP 和工具来自 resources。
- **监控现状**　本地组件具备菜单及标签编辑，发送会携带有标签的 docSchema。目前缺少资源来源绑定。后台能调用工具也不能证明用户可以指定工具。
- **前端工作**　按类型和标识组装选项，Skill 用 skill_code，MCP 和工具优先用 code。编辑、重发保留标签并在切换业务时更新目录。
- **后台与数据**　优先复用 GET agent/info/。核验目录是否按实际 Agent 和用户授权裁剪。执行端必须解析 property.docSchema，校验资源和权限并处理撤权。未发现可据以确认定向调用的完整链路。
- **建议验收**　选定一个工具后从执行记录确认所用工具。过期或跨业务的标识被拒绝，不能只显示一个标签就判定完成。

[标准宿主 · use-chatbot-state.ts L132-162](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-chatbot-state.ts#L132-L162) · [标准宿主 · build-menu-sources.ts L13-55](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/utils/build-menu-sources.ts#L13-L55) · [上游组件 · constants.ts L50-56](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-input/input-menu/constants.ts#L50-L56) · [标准宿主 · use-message-sender.ts L515-527](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L515-L527) · [监控前端 · ai-whale.tsx L1004-1016](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L1004-L1016) · [监控前端 · use-ai-whale-chat.ts L370-379](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L370-L379) · [监控执行端 · agui_api.py L495-505](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui_api.py#L495-L505) · [监控执行端 · hermes_history.py L186-208](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/hermes_history.py#L186-L208)

<a id="gap-05"></a>

### 05　指定知识库或文档作为上下文

**未接入　/　需要执行端配合　/　P2**

- **上游功能**　用户输入 @ 选择知识库或文档，也可以从加号菜单进入。两类资源在同一组，用字符串化的 id，缺失时回退到 code。
- **监控现状**　没有给容器提供知识目录。现有消息产物会自动补进 @ 菜单，监控卡片也能插入引用，但两者都不能代表指定知识范围。
- **前端工作**　接入 knowledgebase、doc 目录和标签，回显名称与选中范围，分清知识引用、告警卡片和会话产物。
- **后台与数据**　核验 agent/info/ 的 resources。检索侧需把标签解析为可访问的检索范围并保留引用来源。若只有目录、没有检索约束，只能交付选择界面。
- **建议验收**　同问法选两个知识库，核实检索范围和返回来源不同。无权文档不能通过旧标签继续检索。

[标准宿主 · build-menu-sources.ts L15-54](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/utils/build-menu-sources.ts#L15-L54) · [上游组件 · constants.ts L37-56](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-input/input-menu/constants.ts#L37-L56) · [上游组件 · chat-container.vue L475-485](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L475-L485) · `@blueking/chat-x/dist/index.js L12864-12884` · [监控前端 · ai-whale.tsx L364-383](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L364-L383) · [监控前端 · use-ai-whale-chat.ts L370-379](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L370-L379) · [监控执行端 · agui_api.py L495-505](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui_api.py#L495-L505)

<a id="gap-06"></a>

### 06　指令提交失败后恢复表单

**处理较弱　/　纯前端　/　P1**

- **上游功能**　标准宿主乐观关闭指令面板，发送抛错时恢复选中的指令，方便继续处理。
- **监控现状**　普通文本发送失败可恢复草稿和引用。指令提交先清 activeShortcut 和 selectedShortcut，sendShortcut 没有把 dispatch 的失败结果用于恢复。
- **前端工作**　对同一业务、会话和未被覆盖的草稿保存指令与本次填写值，提交失败时恢复。服务端已接收但流失败时保留原轮次，避免重复发。
- **后台与数据**　沿用建会话和保存消息请求的成功或失败结果，无需新增 API。上游已恢复选中指令，逐字段无损恢复是建议验收标准。
- **建议验收**　模拟首次保存失败后表单可重试。切到别的会话后迟到的失败不得覆盖新草稿。

[标准宿主 · use-shortcuts.ts L157-180](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-shortcuts.ts#L157-L180) · [监控前端 · use-ai-whale-chat.ts L345-365](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L345-L365) · [监控前端 · use-ai-whale-chat.ts L379-393](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L379-L393) · [监控前端 · use-ai-whale-chat.ts L427-432](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L427-L432) · [监控前端 · use-ai-whale-chat.ts L468-474](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L468-L474)

<a id="gap-07"></a>

### 07　新会话的预置助手消息

**配置受限　/　需要后台 API　/　P3**

- **上游功能**　除欢迎语外，上游在建会话时检查角色配置，末项为 pause 时添加一条带 extra.pause 的助手消息，判断空会话时排除它。
- **监控现状**　已使用 openingRemark。监控的配置代理剔除 prompt_setting，建会话时由服务端处理隐藏角色，前端按消息数量判断是否有对话。
- **前端工作**　若需要可留在历史里的新手引导，识别预置消息，避免把它当作首次问答或用于自动命名。仅更换欢迎标题可纯前端实现。
- **后台与数据**　建议由后端生成安全的展示字段或直接在建会话时写入一次。保留系统提示词隔离，不应原样返回 prompt_setting。
- **建议验收**　引导只出现一次，不污染标题和推荐问题。历史里看不到隐藏角色与系统提示。

[标准宿主 · session-business-manager.ts L190-220](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/session-business-manager.ts#L190-L220) · [上游 SDK · use-agent.ts L480-495](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L480-L495) · [标准宿主 · message-utils.ts L33-39](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/utils/message-utils.ts#L33-L39) · [标准宿主 · chat-bot.vue L371-375](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L371-L375) · [监控执行端 · aidev_interface.py L51-99](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/core/aidev_interface.py#L51-L99) · [监控前端 · ai-whale.tsx L414-420](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L414-L420) · [监控前端 · ai-whale.tsx L1009-1015](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L1009-L1015) · [监控前端 · use-ai-whale-chat.ts L305-314](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L305-L314)

## 2　会话与消息可靠性

<a id="gap-08"></a>

### 08　快速切会话与流式快照一致性

**处理较弱　/　纯前端　/　P1**

- **上游功能**　新版 helper 将消息列表和会话归属、当前选择、流生命周期绑定。历史读取晚到或快照冲突时丢弃过期结果，必要时重新拉取。
- **监控现状**　监控已有会话队列和跨业务作用域。锁版 helper 收到非空 MESSAGES_SNAPSHOT 会直接替换列表，普通历史读取和流快照缺少新版统一校验。
- **前端工作**　评估引入新版列表管理逻辑，检查监控手工替换 list、current 和跳过自动加载的路径。仅对真实收到快照的场景生效。
- **后台与数据**　沿用 GET session_content/content/ 和已有流事件。无需新增 API，历史记录需能识别所属会话及稳定 ID。
- **建议验收**　连续 A→B→A 并让早期响应最后到达。最终列表只来自最后一次选择，旧流也不能覆盖新内容。此项为静态风险。

[上游 SDK · transcript-internal.ts L269-321](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/message/transcript-internal.ts#L269-L321) · [上游 SDK · transcript-internal.ts L346-429](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/message/transcript-internal.ts#L346-L429) · [上游 SDK · ag-ui.ts L348-363](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/ag-ui.ts#L348-L363) · [上游 SDK · use-session.ts L166-216](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/session/use-session.ts#L166-L216) · `@blueking/chat-helper/dist/event/ag-ui.ts.js L262-266` · [监控前端 · use-ai-whale-chat.ts L144-149](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L144-L149) · [监控前端 · use-ai-whale-chat.ts L262-266](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L262-L266) · [监控前端 · use-ai-whale-chat.ts L299-303](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L299-L303) · [监控前端 · use-ai-whale-chat.ts L712-759](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L712-L759)

<a id="gap-09"></a>

### 09　批删失败回滚与消息 ID 回填

**处理较弱　/　纯前端　/　P1**

- **上游功能**　新版删除前核对记录归属、持久化 ID 和目标是否唯一。失败按删除批次恢复。补 ID 只作用于发起请求时捕获且仍然有效的记录。
- **监控现状**　已有整轮删除、编辑重发和 syncMessageIds。锁版删除失败回写旧列表，补 ID 与切换会话可能交错，特别是删除后又发起追问。
- **前端工作**　优先验证带归属校验的删除与回填。待落库时限制依赖持久 ID 的操作，保留用户提问对应整轮的删除语义。
- **后台与数据**　沿用 POST session_content/batch_delete/ 的 ids 和历史接口。核对监控回执补全、用户记录 ID 与逻辑 message_id 的映射。
- **建议验收**　删除失败发生在新回复之后，旧轮恢复而新轮不丢。重复内容不误删，切会话后不回写旧列表。

[上游 SDK · transcript-internal.ts L493-519](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/message/transcript-internal.ts#L493-L519) · [上游 SDK · transcript-internal.ts L787-829](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/message/transcript-internal.ts#L787-L829) · [上游 SDK · transcript-internal.ts L953-994](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/message/transcript-internal.ts#L953-L994) · [上游 SDK · use-message.ts L204-226](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/message/use-message.ts#L204-L226) · `@blueking/chat-helper/dist/message/use-message.ts.js L230-260` · `@blueking/chat-helper/dist/message/use-message.ts.js L296-314` · [监控前端 · use-ai-whale-chat.ts L493-524](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L493-L524) · [监控前端 · use-ai-whale-chat.ts L645-663](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L645-L663) · [监控接口 · resources.py L392-417](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L392-L417)

<a id="gap-10"></a>

### 10　首条消息保存期间取消

**处理较弱　/　纯前端　/　P1**

- **上游功能**　上游在保存用户消息之前就标记生成状态。取消或切换会话可让本次启动失效，迟到的保存结果不再触发推理。
- **监控现状**　监控在 sending 时先记 cancelRequested，等 agent.chat 返回再停。慢网下可能已经发起生成。普通的停止按钮和停止请求已经存在。
- **前端工作**　让待启动轮次可取消，并让新旧轮次独立收尾。同步调整监控的 sending、isChatting 监听和本地“未收到回复”提示。
- **后台与数据**　取消未启动任务是前端改进。已保存的用户记录仍需和后台的运行占用状态对账。已启动任务沿用 session_content/stop/，仅在 AG-UI 模式可用。
- **建议验收**　延迟保存并立即点停止，检查没有迟到的 chat_completion/，继续发下一问不会卡住。已运行任务另测服务端停止。

[上游 SDK · use-agent.ts L1030-1096](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1030-L1096) · [上游 SDK · use-agent.ts L1313-1357](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1313-L1357) · [监控前端 · use-ai-whale-chat.ts L328-366](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L328-L366) · [监控前端 · use-ai-whale-chat.ts L646-663](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L646-L663) · `@blueking/chat-helper/dist/agent/use-agent.ts.js L620-639` · [监控接口 · resources.py L236-256](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L236-L256) · [监控接口 · resources.py L533-543](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L533-L543)

<a id="gap-11"></a>

### 11　断网、刷新和切回时接续原回答

**主动关闭　/　需要执行端配合　/　P1**

- **上游功能**　上游识别运行中的会话，可从已保存消息之后接收原任务输出。可恢复故障使用递增间隔重试，最多 5 次。重新打开会话也能触发接管。
- **监控现状**　锁版已有 attach 实现。监控在响应适配时主动去除 status，打开会话时绕过自动接管，最后仅有提问时补失败提示。代码注明现有后台可能再次生成。
- **前端工作**　保留保护直至服务端通过单次执行验证。再恢复可信状态、重连、快照合并、停止和历史恢复，区分任务结束及接管失败。
- **后台与数据**　GET session/{code}/ 提供可信的 running。POST chat_completion/ 接收 execute_kwargs.stream_mode=attach、last_message_id。后端需保活、按归属回放并去重。没有可接管的流时明确报错，禁止转成 start。
- **建议验收**　中途断网、刷新和切回都只有一个执行任务，工具调用只发生一次。取消后不重连，无流时按已完成或错误收尾。

[上游 SDK · use-agent.ts L69-75](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L69-L75) · [上游 SDK · use-agent.ts L631-695](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L631-L695) · [上游 SDK · use-agent.ts L1117-1130](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1117-L1130) · [上游插件 · chat.py L159-165](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat.py#L159-L165) · [上游插件 · chat.py L203-211](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat.py#L203-L211) · [监控前端 · chat-client.ts L76-113](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L76-L113) · [监控前端 · use-ai-whale-chat.ts L251-266](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L251-L266) · `@blueking/chat-helper/dist/agent/use-agent.ts.js L326-375` · `@blueking/chat-helper/dist/session/use-session.ts.js L169-202` · [监控接口 · resources.py L488-526](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L488-L526)

<a id="gap-12"></a>

### 12　新建、历史和划词的独立开关

**配置差异　/　依赖已有配置　/　P2**

- **上游功能**　上游将宿主配置与 conversation_settings 合并，任一明确关闭即不展示相应入口。enableChatSession 仅影响新建和历史入口，不禁止内部建会话。
- **监控现状**　监控有总入口、业务和名单限制。进入窗口后标题栏直接渲染新建与历史，划词则要求站点明确启用。配置缺失时行为与上游不同。
- **前端工作**　在监控总权限之后再应用细粒度显隐。对字段缺失保留现有保守策略，除非产品明确要求改变默认值。
- **后台与数据**　确认 agent/info/ 中 enable_chat_session、enable_word_selection_popup 的三态含义。配置可用时只需前端调整。菜单开关不代替后端鉴权。
- **建议验收**　分别验证 true、false、缺失。关闭历史仍能提问，总入口关闭时不能通过键盘唤起。

[标准宿主 · use-ai-blueking-init.ts L264-270](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-ai-blueking-init.ts#L264-L270) · [标准宿主 · index.vue L137-165](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/ai-header/index.vue#L137-L165) · [标准宿主 · session-business-manager.ts L190-193](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/session-business-manager.ts#L190-L193) · [监控前端 · ai-whale-access.ts L9-52](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-common/utils/ai-whale-access.ts#L9-L52) · [监控前端 · ai-whale.tsx L885-897](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L885-L897) · [监控前端 · ai-whale.tsx L1083-1101](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L1083-L1101) · `@blueking/chat-helper/dist/http/transform/agent.ts.js L32-82`

<a id="gap-13"></a>

### 13　指定历史会话与首次打开策略

**策略不同　/　纯前端　/　P2**

- **上游功能**　标准宿主可配置指定会话、挂载时加载、强制新建或复用空会话。常规初始化可能在最近一条已有内容时创建新会话。
- **监控现状**　监控优先找明确属于当前业务的最近记录，支持有限次自动翻页。新对话先清视图，首次发送才建会话，未向业务入口开放按编号定位。
- **前端工作**　保留默认恢复策略，按需提供显式打开某次诊断的入口。指定目标需验证所属业务，空会话复用与文件上传共用一次建会话流程。
- **后台与数据**　可复用 GET session/{code}/ 和 session_content/content/。仅接入能验证归属的目标，老会话缺业务字段时不能靠字符串猜测。
- **建议验收**　从同一告警回到指定历史，跨业务或无权目标拒绝，连续打开不产生多条空会话。

[标准宿主 · session-business-manager.ts L144-176](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/session-business-manager.ts#L144-L176) · [标准宿主 · session-business-manager.ts L357-402](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/session-business-manager.ts#L357-L402) · [标准宿主 · ai-blueking.vue L369-389](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/ai-blueking.vue#L369-L389) · [监控前端 · use-ai-whale-chat.ts L196-214](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L196-L214) · [监控前端 · use-ai-whale-chat.ts L269-325](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L269-L325) · [监控前端 · use-ai-whale-chat.ts L580-606](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L580-L606) · [监控前端 · chat-client.ts L64-66](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L64-L66) · [监控接口 · resources.py L82-103](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L82-L103)

<a id="gap-14"></a>

### 14　生成期间的工具禁用与智能体差异

**局部接入　/　纯前端　/　P1**

- **上游功能**　标准宿主生成期间传入禁用状态，复制等例外按组件规则处理。Claw 类型默认隐藏重新生成、用户编辑及删除等不适用操作。
- **监控现状**　监控显式隐藏分享、分叉。有些处理函数生成时直接返回，但没有统一传入 messageToolsStatus 或按智能体类型配置工具栏。
- **前端工作**　按保存、生成、停止和可操作状态同步显示，优先保留复制。只有实际接入 Claw 时才应用其限制，避免影响普通诊断。
- **后台与数据**　沿用本地状态与现有 agent_type 字段。若类型未知，保留明确的监控规则，不新增运行端请求。
- **建议验收**　流式回复时复制可用，不能误删或重复提交，结束恢复。分别检查普通类型和 Claw 工具项。

[标准宿主 · use-chatbot-state.ts L23-36](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-chatbot-state.ts#L23-L36) · [标准宿主 · use-chatbot-state.ts L80-107](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-chatbot-state.ts#L80-L107) · [上游组件 · message-tools.vue L199-207](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/message-tools/message-tools.vue#L199-L207) · [监控前端 · ai-whale.tsx L137-141](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L137-L141) · [监控前端 · ai-whale.tsx L998-1040](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L998-L1040) · [监控前端 · use-ai-whale-chat.ts L493-534](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L493-L534) · `@blueking/chat-x/dist/index.js L10331-10354`

## 3　模型与执行控制

<a id="gap-15"></a>

### 15　查看当前可用的模型

**未接入　/　需要后台 API　/　P1**

- **上游功能**　上游初始化并行请求智能体、历史和模型列表。可由宿主提供列表，开关打开且列表非空才显示选择器，模型名用于展示，模型编码用于选择。
- **监控现状**　监控的 agent 初始化只取配置和历史，models 固定为空。锁版组件和 helper 已有选择器与 getLlms，监控路由没有 llms/。
- **前端工作**　按实际业务和场景加载模型，处理默认值、历史模型失效及无权空列表。建议服务不可用时保留原有默认聊天路径。
- **后台与数据**　增加或代理 GET llms/?llm_type=chat.completion，可选 fuzzy、supports。提供 llm_code、llm_name、property 等，按用户与实际智能体空间过滤。
- **建议验收**　不同用户只见授权模型。上游启用选模且无可用模型时解析建会话模型会抛错，监控应明确降级策略并覆盖此分支。

[标准宿主 · agent-bootstrap.ts L34-56](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/bootstrap/agent-bootstrap.ts#L34-L56) · [标准宿主 · chat-bot.vue L377-395](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L377-L395) · [标准宿主 · model-selection-manager.ts L214-230](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/model-selection-manager.ts#L214-L230) · [标准宿主 · model-selection-manager.ts L323-338](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/model-selection-manager.ts#L323-L338) · [上游 SDK · agent.ts L41-56](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/agent.ts#L41-L56) · [上游插件 · llm.py L16-34](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/llm.py#L16-L34) · [监控前端 · ai-whale.tsx L1005-1016](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L1005-L1016) · [监控前端 · use-ai-whale-chat.ts L269-280](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L269-L280) · `@blueking/chat-helper/dist/http/module/agent.d.ts L1-11` · [监控接口 · views.py L52-98](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L52-L98)

<a id="gap-16"></a>

### 16　切换模型并真正用于本轮

**局部接入　/　需要执行端配合　/　P1**

- **上游功能**　上游新建、更新、切回会话与发送均能附带模型编码。用户从快速模型切到深度分析模型时，下一轮应使用新选择。
- **监控现状**　会话 PUT 已声明 model，创建和推理入口均未声明顶层 model。当前调用没有传模型，Hermes 另读部署配置，保存成功不能证明推理端切换。
- **前端工作**　绑定 selectedModel 与 modelChange，切换会话时回显。新建、重发及指令发送都按生效模型传参。写回失败要恢复一致状态。
- **后台与数据**　扩展 POST session/、POST chat_completion/ 的 model，复核 PUT session/{code}/。执行端校验授权并按 llm_code 选模型，返回真实生效结果，保留场景选路。
- **建议验收**　选择不同模型后查推理端实际模型，覆盖新会话、重发、刷新、撤权和写回失败，不以界面名称作为通过标准。

[标准宿主 · session-business-manager.ts L190-208](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/session-business-manager.ts#L190-L208) · [标准宿主 · model-selection-manager.ts L281-306](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/model-selection-manager.ts#L281-L306) · [标准宿主 · chat-business-manager.ts L550-557](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/chat-business-manager.ts#L550-L557) · [上游 SDK · use-agent.ts L240-265](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L240-L265) · [监控接口 · resources.py L54-58](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L54-L58) · [监控接口 · resources.py L135-148](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L135-L148) · [监控接口 · resources.py L463-526](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L463-L526) · [监控执行端 · hermes_executor.py L139-172](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/hermes_executor.py#L139-L172) · [监控前端 · use-ai-whale-chat.ts L345-359](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L345-L359)

<a id="gap-17"></a>

### 17　按模型设置思考深度

**未接入　/　需要执行端配合　/　P2**

- **上游功能**　上游按模型能力列出支持档位，可回显会话生效值、变更或恢复默认。仅启动新轮时传本轮档位，接管原流时不改变。
- **监控现状**　组件和 helper 已有档位能力。监控没有绑定，PUT 缺少 reasoning_effort，流请求也没接。Hermes 的站点级配置不会自动变成单次可选。
- **前端工作**　根据 property.reasoning.supported_efforts 和 default_effort 显示，切换模型时重算选项。将模型写回与档位写回分开。
- **后台与数据**　单独 PUT session/{code}/ 写 reasoning_effort 或 default。详情回传 effective_reasoning_effort。新轮顶层显式传档位或约定的 null，运行端校验支持范围并落实。
- **建议验收**　换到不支持的模型不带旧档。恢复默认、历史回显、人工恢复后新轮与 attach 的参数分别正确。

[标准宿主 · chat-bot.vue L397-405](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L397-L405) · [标准宿主 · model-selection-manager.ts L392-442](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/model-selection-manager.ts#L392-L442) · [上游 SDK · session.ts L142-160](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L142-L160) · [上游 SDK · use-agent.ts L250-265](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L250-L265) · `@blueking/chat-helper/dist/agent/use-agent.ts.js L579-597` · [监控接口 · resources.py L135-139](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L135-L139) · [监控接口 · resources.py L463-468](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L463-L468) · [监控执行端 · hermes_executor.py L170-172](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/hermes_executor.py#L170-L172)

<a id="gap-18"></a>

### 18　生成中追加指令与失败重试

**未实现　/　需要执行端配合　/　P2**

- **上游功能**　回答未结束时补充“只看最近十分钟”，新要求进入当前任务。上游非 Flow 默认可用，首个 RUN_STARTED 前排队，显示待处理项，失败可恢复草稿或单条重试。
- **监控现状**　监控输入框在生成期间拒绝常规发送。外部提问可先停止旧轮，告警追问可暂存草稿。锁版缺少待处理列表与 steer 这一组接口。
- **前端工作**　引入兼容的 sendWhileStreaming、pendingSteers 和 helper.steer。按会话隔离队列，处理接收、吸收、失败和重试，人工中断期间禁止自动开新轮。
- **后台与数据**　新增 POST chat_steer/，传 session_code、message_id、input、execute_kwargs，运行端需要支持对原任务追加输入。异步确认、去重及错误语义见后文接口表。
- **建议验收**　首包前后各追加一次，旧流不断、顺序稳定、不重复显示。Flow 禁用，响应不确定时同一 ID 重试，审批期间不绕过中断。

[标准宿主 · use-message-sender.ts L82-93](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L82-L93) · [标准宿主 · use-message-sender.ts L498-590](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L498-L590) · [上游组件 · chat-container.vue L301-304](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L301-L304) · [上游 SDK · use-agent.ts L1841-1912](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1841-L1912) · [上游 SDK · use-agent.ts L1220-1265](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1220-L1265) · [上游插件 · chat_steer.py L13-75](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat_steer.py#L13-L75) · [监控前端 · use-ai-whale-chat.ts L370-424](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L370-L424) · `@blueking/chat-x/dist/index.js L12764-12815` · [监控接口 · resources.py L236-255](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L236-L255)

<a id="gap-19"></a>

### 19　智能体澄清问题与自由回答

**缺恢复逻辑　/　需要执行端配合　/　P1**

- **上游功能**　智能体暂停并询问具体范围，用户可选答、跳过或直接输入。上游将答案关联到原 interruptId，继续原任务。
- **监控现状**　锁版 chat-x 有问答卡和第三个发送参数。监控未传 onInterruptResume，send 只接收正文和 docSchema。若收到该事件，自由输入存在被当成普通新问的风险。
- **前端工作**　优先识别中断回调和第三参数，按原会话、原中断恢复。未支持时明确提示，防止用户误以为选答已提交。
- **后台与数据**　下发 RUN_FINISHED.outcome.type=interrupt，原因 aidev:user_question。POST chat_completion/ 的 execute_kwargs.resume 带 interruptId、status、payload。自由输入还需顶层 input，监控序列化器未声明，执行端需持有恢复点。
- **建议验收**　选答、跳过、新文本、刷新重进分别能继续，重复提交只恢复一次，无额外普通提问。仅接收支持该协议的智能体才启用。

[上游 SDK · ag-ui.ts L406-429](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/ag-ui.ts#L406-L429) · [上游 SDK · type.ts L126-136](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/type.ts#L126-L136) · [上游组件 · chat-container.vue L752-764](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L752-L764) · [标准宿主 · use-interrupt-resume.ts L143-197](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-interrupt-resume.ts#L143-L197) · `@blueking/chat-x/dist/index.js L12987-12994` · [监控前端 · ai-whale.tsx L1016-1040](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L1016-L1040) · [监控前端 · use-ai-whale-chat.ts L369-379](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L369-L379) · [监控接口 · resources.py L463-468](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L463-L468)

<a id="gap-20"></a>

### 20　工具审批的等待、刷新与取消

**缺恢复逻辑　/　需要执行端配合　/　P1**

- **上游功能**　上游展示工具审批状态，待处理或草稿状态轮询是否可恢复。用户可刷新、取消。审批结果到达后按中断编号继续。
- **监控现状**　组件有审批展示能力，锁版 helper 也含轮询逻辑。监控没有接操作回调，打开历史时跳过正常轮询步骤，网关无查询和取消路由。
- **前端工作**　先识别后台是否支持该流程。接通等待、取消、刷新、切会话清理和恢复历史状态，保留工具执行前的授权检查。
- **后台与数据**　需要 aidev:tool_approval 中断和票据状态，GET session/{code}/is_resume/ 返回布尔值。取消走 POST user_operation/，operation=approval_cancel，payload.interrupt_id 指定审批。恢复需要执行端确认。
- **建议验收**　未审批不能继续执行。取消、审批完成、超时和跨会话均可收尾。主动停止生成不能代替取消审批。

[标准宿主 · use-interrupt-resume.ts L89-140](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-interrupt-resume.ts#L89-L140) · [上游 SDK · use-agent.ts L1137-1177](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1137-L1177) · [上游 SDK · use-agent.ts L497-513](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L497-L513) · [上游插件 · session.py L114-120](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L114-L120) · [上游插件 · user_operation.py L1-15](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/user_operation.py#L1-L15) · `@blueking/chat-helper/dist/agent/use-agent.ts.js L445-458` · `@blueking/chat-helper/dist/agent/use-agent.ts.js L673-709` · `@blueking/chat-helper/dist/session/use-session.ts.js L185-201` · [监控前端 · use-ai-whale-chat.ts L262-266](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L262-L266) · [监控接口 · views.py L52-98](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L52-L98)

<a id="gap-21"></a>

### 21　Flow 任务详情、重试与跳过

**场景未接　/　需要执行端配合　/　P3**

- **上游功能**　流程智能体可推送节点进展，点击节点在自定义标签页读详情，符合条件的节点可重试或跳过。普通工具调用只说明曾调用某个工具。
- **监控现状**　底层 helper 已识别部分 Flow 事件。监控没有绑定节点详情和恢复动作，也未发现相应路由。是否需要 Flow 取决于诊断是否由流程引擎驱动。
- **前端工作**　按实际 Agent 类型展示任务、节点和可操作状态，绑定 onCustomTabChange 及 onInterruptResume，执行中禁止重复点。
- **后台与数据**　提供 flow_agent_* 事件，GET flow_agent/{task_id}/task_node_info/{node_id}/。操作用 POST user_operation/ 加 flow_node_retry 或 flow_node_skip 和 task_id、node_id，成功再开流。
- **建议验收**　只对有效节点显示操作。验证失败节点恢复、无权操作、节点已完成和重复点击，普通诊断保持原样。

[标准宿主 · chat-bot.vue L434-442](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L434-L442) · [上游组件 · use-flow-node-actions.ts L91-141](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-content/flow-agent-content/use-flow-node-actions.ts#L91-L141) · [标准宿主 · use-interrupt-resume.ts L124-141](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-interrupt-resume.ts#L124-L141) · [上游 SDK · use-agent.ts L497-513](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L497-L513) · [上游 SDK · message.ts L99-121](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/message.ts#L99-L121) · [上游插件 · user_operation.py L1-15](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/user_operation.py#L1-L15) · `@blueking/chat-helper/dist/event/ag-ui.ts.js L145-211` · [监控前端 · ai-whale.tsx L998-1040](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L998-L1040) · [监控接口 · views.py L52-98](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L52-L98)

## 4　文件与知识

<a id="gap-22"></a>

### 22　上传截图、日志和多文件

**主动关闭　/　需要后台 API　/　P2**

- **上游功能**　上游支持选择或拖入附件、检查重复文件及逐项上传结果。当前 chat-x 限制最多 9 个，单个大于 0 且严格小于 20 MiB。
- **监控现状**　supportUpload=false，未绑定 onUpload。新对话首次发送才建会话，而上传需要先有 session_code。监控路由未提供会话文件存储。
- **前端工作**　在首次选择附件时取得或建立本业务会话，上传前校验类型、大小和去重，逐个显示失败原因。不能只打开上传按钮。
- **后台与数据**　增加 POST session/{code}/pv_files/upload/，multipart 重复 files 字段。返回 results[] 的 id、path、name、mime_type、size、status、error。后端校验归属、类型、配额与保留期，旧 SDK 适配见接口表。
- **建议验收**　空会话首传、中文文件名、混合成功和失败、9 个边界及 20 MiB 边界可验证。没有文件授权时普通聊天可用。

[标准宿主 · use-chatbot-state.ts L163-166](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-chatbot-state.ts#L163-L166) · [标准宿主 · use-message-sender.ts L372-395](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L372-L395) · [上游组件 · chat-input.vue L520-588](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-input/chat-input.vue#L520-L588) · [上游组件 · constants.ts L137-141](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/common/constants.ts#L137-L141) · [上游 SDK · pv-file-upload.ts L75-85](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/session/pv-file-upload.ts#L75-L85) · [上游 SDK · session.ts L200-224](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L200-L224) · [上游插件 · session.py L320-346](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L320-L346) · [监控前端 · ai-whale.tsx L1014-1017](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L1014-L1017) · [监控前端 · use-ai-whale-chat.ts L305-325](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L305-L325) · [监控接口 · views.py L56-75](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L56-L75)

<a id="gap-23"></a>

### 23　撤销上传与清理未发送附件

**未接入　/　需要后台 API　/　P2**

- **上游功能**　上游允许移除草稿附件。已有文件路径时直接请求删除，上传还没有完成则记下取消意图，等回包后再清理。
- **监控现状**　当前没有附件草稿生命周期，只有文本、标签和引用清理。切换业务后迟到的上传响应需要单独处理。
- **前端工作**　维护附件与原会话、草稿的绑定。撤销时只处理未提交文件，避免误删历史中的产物。
- **后台与数据**　DELETE session/{code}/pv_files/?path=相对路径，按用户、会话和写权限校验。建议重复删除安全，后台定期清理孤立上传。
- **建议验收**　上传中移除并快速切换业务，回包后只清理原会话文件。已发出的文件仍可打开。

[标准宿主 · use-message-sender.ts L303-336](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L303-L336) · [标准宿主 · use-message-sender.ts L411-430](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L411-L430) · [上游 SDK · session.ts L252-257](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L252-L257) · [上游插件 · session.py L271-284](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L271-L284) · [监控前端 · ai-whale.tsx L1014-1040](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L1014-L1040) · [监控前端 · use-ai-whale-chat.ts L574-606](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L574-L606)

<a id="gap-24"></a>

### 24　带附件提问、多模态推理与重发

**发送受限　/　需要执行端配合　/　P2**

- **上游功能**　组件把每个附件组织成 Binary 段，有文字时再加 Text 段，通过 docSchema 附上产物标签。只上传文件也能形成一条消息。
- **监控现状**　本地组件可以生成数组，但监控 send 和 resend 都要求字符串。后端消息校验已容许对象列表，仍需确认历史转译和模型能读取文件。
- **前端工作**　同步扩展输入、编辑、重发、清理、失败重试和历史回显。保留监控卡片的文本引用逻辑，避免把文件数组强制转换为字符串。
- **后台与数据**　沿用 POST session_content/ 扩充处理。运行端验证文件归属、解引用并按模型能力读取图片或提取文本，明确不支持类型的反馈，不能只存数组。
- **建议验收**　分别发纯附件、截图加问题、两份日志。刷新和编辑重发后文件不重复，实际回答可验证读取内容。

[上游组件 · chat-input.vue L430-457](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-input/chat-input.vue#L430-L457) · [标准宿主 · build-doc-schema-payload.ts L11-24](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/utils/build-doc-schema-payload.ts#L11-L24) · `@blueking/chat-x/dist/index.js L9076-9102` · [监控前端 · use-ai-whale-chat.ts L370-389](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L370-L389) · [监控前端 · use-ai-whale-chat.ts L493-503](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L493-L503) · [监控接口 · session_serializers.py L89-104](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/session_serializers.py#L89-L104) · [监控执行端 · agui_api.py L495-505](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui_api.py#L495-L505) · [监控执行端 · hermes_history.py L186-208](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/hermes_history.py#L186-L208)

<a id="gap-25"></a>

### 25　AI 产物列表与再次引用

**局部接入　/　需要执行端配合　/　P2**

- **上游功能**　上游从流事件把文件归到助手消息，侧栏汇总并按 outputId 去重。用户可通过 @ 把先前产物作为下一轮输入。
- **监控现状**　已有可调宽侧栏，组件也会从历史消息补齐 artifact 选项。监控业务卡片有自己的引用链。当前执行输出未确认提供通用文件产物及可复用路径。
- **前端工作**　复用原侧栏与菜单，接入附件变更和历史数据，区分生成式告警卡片、用户附件和工具输出文件。
- **后台与数据**　执行端产生 CUSTOM artifacts_generated，value.artifacts 中提供可解析的 outputId 和文件元数据，历史保留 property.artifacts，下一轮按授权解析标签。
- **建议验收**　同名不同路径的文件不互相覆盖。重新打开会话后能找到、引用并真正读取产物，跨会话无权引用。

[上游 SDK · ag-ui.ts L143-159](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/ag-ui.ts#L143-L159) · [上游组件 · chat-container.vue L475-485](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L475-L485) · [上游组件 · chat-container.vue L668-684](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L668-L684) · `@blueking/chat-x/dist/index.js L12864-12884` · `@blueking/chat-x/dist/index.js L12903-12962` · `@blueking/chat-helper/dist/event/ag-ui.ts.js L83-92` · [监控前端 · ai-whale.tsx L907-912](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L907-L912) · [监控执行端 · agui.py L607-665](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui.py#L607-L665)

<a id="gap-26"></a>

### 26　产物预览、下载和过期后重签

**缺下载回调　/　需要后台 API　/　P2**

- **上游功能**　上游按当前会话及文件 outputId 即时换取短时预览和下载 URL。历史 Markdown 图片也有服务端签名处理。
- **监控现状**　监控没有传 onArtifactClick，路由中没有签名接口。业务卡片 onDetail 的普通链接无法替代文件鉴权。
- **前端工作**　绑定文件点击回调，处理预览不可用、过期、无权限和网络错误。历史保留稳定文件标识，打开时重新取 URL。
- **后台与数据**　增加 GET session/{code}/pv_files/download_url/?path=…&expires_in=600，返回 download_url、preview_url、expires_at。若对齐历史图片，还需在回放接口按权限重新签名。
- **建议验收**　过期后可重新取地址，权限撤销后旧记录不再签发。未授权文件不展示可用下载地址。

[标准宿主 · use-message-sender.ts L397-408](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L397-L408) · [上游 SDK · session.ts L226-250](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L226-L250) · [上游 SDK · type.ts L149-162](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/session/type.ts#L149-L162) · [上游插件 · session.py L308-318](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L308-L318) · [上游插件 · session.py L375-384](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L375-L384) · [监控前端 · ai-whale.tsx L371-377](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L371-L377) · [监控前端 · ai-whale.tsx L998-1040](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L998-L1040) · [监控接口 · views.py L56-75](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L56-L75)

<a id="gap-27"></a>

### 27　知识检索过程与参考文档

**依赖事件　/　需要执行端配合　/　P3**

- **上游功能**　上游可以把知识检索开始、片段、结果和结束渲染成活动记录，并展示引用文档来源，用户可以区分回答和依据。
- **监控现状**　锁版 helper 同样能解析相关事件。监控有工具与诊断证据，但在已核对的 Hermes 输出中没找到这些专用事件，其他部署可能不同。
- **前端工作**　优先用真实样本验证现有组件显示。若已有对应事件和历史结构，不需要另写整个检索面板。
- **后台与数据**　执行端需按实际能力发 knowledge_rag_start、knowledge_rag_text_content、knowledge_rag_result、knowledge_rag_end 或 reference_document，控制引用可见范围并在历史中保留。
- **建议验收**　有检索时可看过程、来源和授权链接，无检索时不出现空区域，刷新仍能看到允许查看的依据。

[上游 SDK · type.ts L41-50](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/type.ts#L41-L50) · [上游 SDK · ag-ui.ts L298-340](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/ag-ui.ts#L298-L340) · [上游 SDK · ag-ui.ts L370-387](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/ag-ui.ts#L370-L387) · `@blueking/chat-helper/dist/event/ag-ui.ts.js L223-258` · `@blueking/chat-helper/dist/event/ag-ui.ts.js L275-287` · [监控执行端 · agui.py L442-526](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui.py#L442-L526) · [监控执行端 · agui.py L607-664](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui.py#L607-L664)

## 5　协作与宿主体验

<a id="gap-28"></a>

### 28　从某轮创建分支并回到原会话

**主动隐藏　/　需要后台 API　/　P2**

- **上游功能**　在一条回答处另开诊断路线，保留原聊天和后续消息。上游优先取该轮末尾的持久化记录 ID，必要时重新同步，再切换到新会话。
- **监控现状**　监控隐藏 fork。现有编辑或重新生成会删除目标提问及之后的记录，无法同时保留两条探索路线。
- **前端工作**　启用入口、定位持久 ID、刷新列表、切换分支并提供来源跳转。识别分支的业务归属，不用流式 messageId 代替数据库 ID。
- **后台与数据**　新增 POST session/{code}/fork/，传 content_id，返回新会话详情并提供 source_session_code 等关联信息。后台复制截止点前的消息及文件，处理卡片发布记录、权限和新业务编码。
- **建议验收**　从第二轮分叉后原第三轮不丢失，新分支无原第三轮。撤权后回跳受限，分支中的告警证据需重新鉴权。

[标准宿主 · session-business-manager.ts L448-505](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/session-business-manager.ts#L448-L505) · [标准宿主 · use-fork-session.ts L36-75](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-fork-session.ts#L36-L75) · [上游 SDK · session.ts L176-182](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L176-L182) · [上游插件 · session.py L101-112](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L101-L112) · [监控前端 · ai-whale.tsx L137-141](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L137-L141) · [监控前端 · use-ai-whale-chat.ts L493-503](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L493-L503) · [监控前端 · chat-client.ts L64-66](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L64-L66) · [监控执行端 · agui_api.py L512-526](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui_api.py#L512-L526)

<a id="gap-29"></a>

### 29　选择对话轮次并分享链接

**主动隐藏　/　需要后台 API　/　P3**

- **上游功能**　上游可从标题菜单或消息工具进入多选，按用户提问记录 ID 生成分享，成功后复制链接。接收方按分享凭据查看选中内容。
- **监控现状**　监控隐藏 share，未绑定确认分享，也没有对应创建和读取路由。复制文本、截图和监控其他页面分享均不能代替此能力。
- **前端工作**　接上多选、预览、确认、失败保留选择及只读打开。分享前清晰告知可见范围，不向外广播免登链接。
- **后台与数据**　POST share/ 传 session_code、content_ids、可选 expired_at，返回 share_page 和 share_token。需配套读取、有效期、接收人权限、文件签名。撤销、审计与告警脱敏是监控的建议上线条件。
- **建议验收**　只出现选中轮次，不返回隐藏提示、未选告警或无权链接。切换身份、到期和撤权均要验证。

[标准宿主 · prop-defaults.ts L75-80](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/config/prop-defaults.ts#L75-L80) · [标准宿主 · index.vue L114-125](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/ai-header/index.vue#L114-L125) · [标准宿主 · use-share-handlers.ts L57-88](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-share-handlers.ts#L57-L88) · [标准宿主 · share-business-manager.ts L41-65](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/share-business-manager.ts#L41-L65) · [上游 SDK · use-message.ts L185-197](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/message/use-message.ts#L185-L197) · [上游 SDK · message.ts L83-93](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/message.ts#L83-L93) · [上游插件 · session.py L445-465](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L445-L465) · [监控前端 · ai-whale.tsx L137-141](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L137-L141) · [监控接口 · views.py L52-98](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L52-L98)

<a id="gap-30"></a>

### 30　自定义多选操作

**可选扩展　/　纯前端　/　P2**

- **上游功能**　上游允许标记 triggerSelection 的业务按钮进入同一多选模式。非内置分享确认后只把所选消息与来源交给宿主，便于实现本地整理。
- **监控现状**　锁版组件识别 triggerSelection，监控没有注册这一类工具或处理 onConfirmShare。
- **前端工作**　例如仅将选中轮次整理为本地可复制的排障摘要。注意确认事件以选择的提问为线索，正文必须从授权的可见记录组装。
- **后台与数据**　选择和本地整理无需新增 API。若要写入工单、长期保存或发出链接，需要相应目标系统支持，不属于该纯前端范围。
- **建议验收**　本地操作不会调用 share/，取消后退出，切会话清空选择。

[上游组件 · chat-container.vue L617-642](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L617-L642) · [上游组件 · chat-container.vue L826-837](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L826-L837) · [标准宿主 · use-share-handlers.ts L57-83](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-share-handlers.ts#L57-L83) · `@blueking/chat-x/dist/index.js L13027-13032` · [监控前端 · ai-whale.tsx L998-1040](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L998-L1040)

<a id="gap-31"></a>

### 31　键盘唤起小鲸

**未接入　/　纯前端　/　P1**

- **上游功能**　上游在 macOS 用 Cmd+I，其他平台用 Ctrl+I 打开或关闭窗口，挂载和卸载时管理监听。
- **监控现状**　监控已有悬浮球、业务入口和 toggle，未看到等价的全局按键处理。
- **前端工作**　在共享实例绑定一次，限定入口已授权、页面可用，避开编辑器和输入法冲突。增加快捷键提示。
- **后台与数据**　复用已有入口权限和 toggle，无需后台改动。
- **建议验收**　主站与子应用同屏时只切换一次。只读页、编辑器及未授权页面不触发。

[标准宿主 · use-ai-blueking-init.ts L350-373](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-ai-blueking-init.ts#L350-L373) · [标准宿主 · index.ts L168-174](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/utils/index.ts#L168-L174) · [监控前端 · ai-whale.tsx L305-309](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L305-L309) · [监控主站 · ai-whale-bridge.ts L70-118](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/components/ai-whale/ai-whale-bridge.ts#L70-L118) · [监控前端 · handle.ts L30-65](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/handle.ts#L30-L65)

<a id="gap-32"></a>

### 32　悬浮球位置、最小化和全屏偏好

**局部接入　/　纯前端　/　P2**

- **上游功能**　标准宿主持久化悬浮球垂直偏移及最小化状态，还处理侧栏浏览器全屏的恢复和退出。
- **监控现状**　监控已记住浮窗大小、位置、压缩及侧栏宽度。悬浮球拖动和最小化为内存状态，监控整窗铺满与浏览器侧栏全屏是两种交互。
- **前端工作**　只补确有需要的偏好项。按可用视口约束位置，恢复失败留在可用窗口，告警停靠状态不应污染普通浮窗。
- **后台与数据**　纯浏览器存储与全屏能力。无跨设备同步要求时无需 API，全屏受浏览器交互许可限制。
- **建议验收**　刷新、换屏、缩放及全屏被拒绝时入口仍可达。切换告警停靠不改变悬浮球偏好。

[标准宿主 · use-nimbus.ts L60-78](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-nimbus.ts#L60-L78) · [标准宿主 · use-nimbus.ts L134-139](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-nimbus.ts#L134-L139) · [标准宿主 · floating-window-fullscreen.ts L54-76](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/floating-window-fullscreen.ts#L54-L76) · [标准宿主 · floating-window-fullscreen.ts L101-132](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/floating-window-fullscreen.ts#L101-L132) · [标准宿主 · use-panel-container.ts L132-149](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-panel-container.ts#L132-L149) · [监控前端 · nimbus.tsx L51-91](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/nimbus.tsx#L51-L91) · [监控前端 · use-window-frame.ts L64-110](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-window-frame.ts#L64-L110) · [监控前端 · use-window-frame.ts L181-197](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-window-frame.ts#L181-L197) · [监控前端 · use-window-frame.ts L333-342](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-window-frame.ts#L333-L342)

<a id="gap-33"></a>

### 33　消息时间与监控时区一致

**局部接入　/　纯前端　/　P1**

- **上游功能**　标准宿主可把 timezone 传至聊天容器，消息时间格式化逻辑可使用指定时区。
- **监控现状**　监控卡片服务使用 getTimezone()，聊天容器没有传 timezone。浏览器时区与监控设置不同的用户可能看到两套时间。
- **前端工作**　将同一时区传给容器，核对本地时间、相对日期及历史分组，确认卡片和消息时间口径。
- **后台与数据**　使用已有消息时间戳和站点时区，不新增字段。若历史数据缺时区信息需另行确认时间戳单位。
- **建议验收**　切换非浏览器时区并检查跨日告警，消息、卡片和事件时间能对应。

[标准宿主 · chat-bot.vue L43-52](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L43-L52) · [上游组件 · format-message-time.ts L54-104](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/message-tools/message-time/format-message-time.ts#L54-L104) · [监控前端 · ai-whale.tsx L192-197](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L192-L197) · [监控前端 · ai-whale.tsx L998-1040](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L998-L1040) · `@blueking/chat-x/dist/index.js L12764-12785`

<a id="gap-34"></a>

### 34　页面控制输入、会话及生命周期事件

**局部接入　/　纯前端　/　P2**

- **上游功能**　标准宿主暴露填入草稿、设置引用、停止、切换或重命名会话、刷新配置及调整窗口的方法，转发发送、接收、会话等事件。
- **监控现状**　监控已有主站与子应用共用的打开、诊断、发送、停靠等能力，通用的只填不发、指定会话及接收事件没有同等对外入口。
- **前端工作**　优先开放“把当前图表问题放进输入框供修改”。按需追加类型化方法、加载就绪和取消订阅，复用原入口守卫。
- **后台与数据**　对已有操作只增加前端桥接即可。不要向页面暴露完整 helper 或包含原始敏感消息的事件。
- **建议验收**　业务页填入草稿不会打断回复或直接请求模型，切换业务后迟到的调用不生效，子应用卸载后无重复监听。

[标准宿主 · ai-blueking.vue L109-124](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/ai-blueking.vue#L109-L124) · [标准宿主 · ai-blueking.vue L369-390](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/ai-blueking.vue#L369-L390) · [标准宿主 · use-event-bridge.ts L80-132](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-event-bridge.ts#L80-L132) · [标准宿主 · chat-bot.vue L465-510](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L465-L510) · [监控主站 · ai-whale-bridge.ts L70-145](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/components/ai-whale/ai-whale-bridge.ts#L70-L145) · [监控前端 · ai-whale.tsx L593-605](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L593-L605) · [监控前端 · handle.ts L30-78](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/handle.ts#L30-L78)

<a id="gap-35"></a>

### 35　错误分类、去重和宿主通知

**局部接入　/　纯前端　/　P2**

- **上游功能**　上游将 HTTP、SDK 和业务管理器错误统一到宿主，可按来源和操作处理，提供消息提示开关和忽略规则。
- **监控现状**　监控已有 helper.onError，流式错误和动态追问例外处理，部分操作捕获后静默结束。缺少同等的对外分类事件。
- **前端工作**　沿用当前不中断主对话的降级规则，为关键失败补统一的错误类别、动作和可恢复提示。同一错误只通知一次。
- **后台与数据**　本地事件与提示无需新增 API。若做集中统计，复用合规的既有上报能力，不记录提示正文、授权信息或分享地址。
- **建议验收**　模型或网络失败只有一次有效提示，推荐问题失败不打断回答，调用页能区分初始化失败与发送失败。

[标准宿主 · use-ai-blueking-init.ts L72-138](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-ai-blueking-init.ts#L72-L138) · [标准宿主 · use-ai-blueking-init.ts L178-193](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-ai-blueking-init.ts#L178-L193) · [标准宿主 · prop-defaults.ts L80-83](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/config/prop-defaults.ts#L80-L83) · [监控前端 · use-ai-whale-chat.ts L97-103](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L97-L103) · [监控前端 · use-ai-whale-chat.ts L182-191](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L182-L191) · [监控前端 · use-ai-whale-chat.ts L633-644](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L633-L644) · [监控主站 · ai-whale-bridge.ts L70-83](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/monitor-pc/components/ai-whale/ai-whale-bridge.ts#L70-L83)

## 后台接口与事件对照

表中省略站点前缀，监控沿用 ai_whale/chat/。列出的新增路径按上游调用命名，供前后端对齐。现有网关是否接受字段、执行器是否落实、部署是否开启需要分别验证。

### 01–05 · 12　GET agent/info/

**已有配置代理**　核实实际场景下的 conversation_settings、resources、related_skills、agent_type 和 agent_sdk_version。请求配置用默认 agent_code，推理又可按页面选路，必须避免“看见的是 A，执行的是 B”。只返回可展示的字段。

[上游 SDK · agent.ts L34-89](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/transform/agent.ts#L34-L89) · [监控执行端 · aidev_interface.py L51-62](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/core/aidev_interface.py#L51-L62) · [监控接口 · resources.py L440-452](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L440-L452) · [监控接口 · resources.py L475-481](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L475-L481)

### 08–10 · 24　POST session_content/ → POST chat_completion/

**已有两步调用**　监控先保存 role=user 和 property，拦截器生成 message_id，再把它作为 messageId 传入流请求。AG-UI 后台发放 turn_id 并核对用户消息。新中断和追加输入不能顺手复用普通落库路径。

[监控前端 · chat-client.ts L154-168](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L154-L168) · [监控接口 · resources.py L229-256](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L229-L256) · [监控执行端 · agui_api.py L473-505](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui_api.py#L473-L505) · [上游 SDK · use-agent.ts L1030-1096](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1030-L1096)

### 11　GET session/{code}/ → POST chat_completion/

**已有路由，缺接管语义**　在现有流上接管，用 execute_kwargs.stream=true、stream_mode=attach 和 last_message_id。上游找不到可回放流时返回 409，查询故障可返回 503。断线退避约为 1、2、4、8、8 秒。只在状态可信后开启。

[上游插件 · chat.py L159-165](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat.py#L159-L165) · [上游插件 · chat.py L203-211](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat.py#L203-L211) · [上游 SDK · use-agent.ts L69-75](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L69-L75) · [上游 SDK · use-agent.ts L631-691](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L631-L691) · [监控前端 · chat-client.ts L76-113](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/chat-client.ts#L76-L113)

### 15–17　GET llms/ → POST session/ 或 PUT session/{code}/ → POST chat_completion/

**缺目录，需要扩字段**　先拿可选编码，再将 model 写入会话及新轮。reasoning_effort 要单独更新，default 表示回到默认。禁止直接信任前端传来的任意模型编码。只更新数据库无法保证执行模型改变。

[上游 SDK · agent.ts L41-55](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/agent.ts#L41-L55) · [上游 SDK · session.ts L142-160](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L142-L160) · [上游 SDK · use-agent.ts L250-265](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L250-L265) · [上游插件 · chat.py L180-203](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat.py#L180-L203) · [监控接口 · resources.py L135-149](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L135-L149) · [监控接口 · resources.py L463-468](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L463-L468)

### 18　POST chat_steer/

**缺运行中输入通道**　普通 JSON 请求，不另开流。包含 session_code、message_id、input 和 execute_kwargs 的 stream=true、persist_input=true、stream_mode=start。202 表示收到。用 run_input_status 对应 input_id 与 message_id，再结合用户消息、steer_accepted 或快照去重。

[上游 SDK · agent.ts L58-62](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/agent.ts#L58-L62) · [上游 SDK · use-agent.ts L1220-1265](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1220-L1265) · [上游 SDK · use-agent.ts L1874-1914](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1874-L1914) · [上游插件 · chat_steer.py L13-75](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat_steer.py#L13-L75)

### 18　chat_steer/ 的错误处理

**必须约定幂等**　仅 409 STEER_RUN_ENDED 可以在无待处理人工中断时降级为新轮。409 STEER_UNSUPPORTED 需要提示，503 STEER_UNCONFIRMED 沿用原 ID 处理不确定结果。helper 能带 property，上游插件入参未声明同字段，带附件或标签需专门联调。

[上游 SDK · use-agent.ts L155-187](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L155-L187) · [上游 SDK · use-agent.ts L1927-1953](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1927-L1953) · [标准宿主 · use-message-sender.ts L561-588](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L561-L588) · [上游插件 · chat_steer.py L13-75](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat_steer.py#L13-L75)

### 19　POST chat_completion/ 携带 execute_kwargs.resume

**现有字典可容纳，缺执行验证**　resume={interruptId,status,payload}。选答为 resolved，跳过为 cancelled。自由文本沿用取消和空 answers，正文独立放顶层 input。监控当前只声明 session_code、execute_kwargs、agent_code、messageId，不能假设顶层 input 已转发。

[标准宿主 · use-interrupt-resume.ts L69-81](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-interrupt-resume.ts#L69-L81) · [标准宿主 · use-interrupt-resume.ts L143-197](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-interrupt-resume.ts#L143-L197) · [上游 SDK · use-agent.ts L250-265](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L250-L265) · [监控接口 · resources.py L463-468](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L463-L468)

### 20–21　GET session/{code}/is_resume/ 和 POST user_operation/

**缺查询与操作路由**　审批 pending 或 draft 时查询。未就绪约 10 秒后重试，真值用原中断 ID 续跑。取消审批后继续查状态。Flow 传 task_id、node_id，成功后重新开流。详情另走 GET flow_agent/{task_id}/task_node_info/{node_id}/。

[上游 SDK · use-agent.ts L497-513](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L497-L513) · [上游 SDK · use-agent.ts L1137-1177](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/agent/use-agent.ts#L1137-L1177) · [上游 SDK · message.ts L99-121](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/message.ts#L99-L121) · [上游插件 · session.py L114-120](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L114-L120) · [上游插件 · user_operation.py L29-49](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/user_operation.py#L29-L49)

### 22–23　POST session/{code}/pv_files/upload/ 和 DELETE session/{code}/pv_files/

**缺会话文件服务**　可解析且低于 2.2.2rc25 的 agent_sdk_version 使用旧版 upload/{安全文件名}/ 二进制请求。缺失、无法解析或较新用批量上传。取消上传按 path 删除，不能一并删除已发送文件。

[上游 SDK · pv-file-upload.ts L72-85](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/session/pv-file-upload.ts#L72-L85) · [上游 SDK · use-session.ts L400-432](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/session/use-session.ts#L400-L432) · [上游 SDK · session.ts L200-224](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L200-L224) · [上游 SDK · session.ts L252-257](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L252-L257) · [上游插件 · session.py L320-346](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L320-L346)

### 25–26　GET session/{code}/pv_files/download_url/

**缺签名路由**　path 使用产物 outputId，不要二次编码。默认 expires_in=600 秒。流与历史保存稳定路径和元数据，按当前访问权限签发。对话分享若带文件，必须和原会话的访问授权分开。

[上游 SDK · session.ts L226-250](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L226-L250) · [上游 SDK · type.ts L149-163](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/session/type.ts#L149-L163) · [标准宿主 · use-message-sender.ts L397-408](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-message-sender.ts#L397-L408) · [上游插件 · session.py L308-318](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L308-L318) · [上游插件 · session.py L445-465](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L445-L465)

### 28　POST session/{code}/fork/

**缺分叉路由**　content_id 对应目标轮次的持久记录，不能用 UI 临时编号。返回独立可继续聊天的会话，给出来源。原消息、文件与监控自有卡片上下文的复制和授权要分别验收。

[标准宿主 · session-business-manager.ts L448-488](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/session-business-manager.ts#L448-L488) · [上游 SDK · session.ts L176-182](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L176-L182) · [上游插件 · session.py L101-112](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L101-L112) · [监控执行端 · agui_api.py L512-526](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/ai_agent/services/agui_api.py#L512-L526)

### 29　POST share/ 和 GET share/{标识}/

**缺分享路由**　创建时 content_ids 为用户提问的持久 ID。上游从 share_page 与 share_token 拼出访问链接，读取及文件签名单独处理。监控还需确认接收范围、期限和脱敏规则，不在示例中使用实际链接。

[上游 SDK · message.ts L83-93](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/message.ts#L83-L93) · [标准宿主 · share-business-manager.ts L41-65](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/manager/business/share-business-manager.ts#L41-L65) · [上游插件 · session.py L445-465](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L445-L465) · [监控接口 · views.py L52-98](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L52-L98)

## 容易误判的上游能力

以下 7 项不计入差异总数。

**全文搜索**　helper 的 session_content/content/ 接受 limit 和 fuzzy。标准历史下拉仍对已加载的 sessionName 过滤，监控内容查询仅声明 session_code。全量跨会话搜索不能计为标准版现成功能。

[上游 SDK · message.ts L57-62](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/message.ts#L57-L62) · [标准宿主 · index.vue L109-119](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/ai-header/history-dropdown/index.vue#L109-L119) · [监控前端 · session-history.tsx L181-185](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/session-history.tsx#L181-L185) · [监控接口 · resources.py L309-319](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/resources/resources.py#L309-L319)

**批量删除多个会话**　helper 和上游插件提供 POST session/batch_delete/ 与 session_codes，未在标准历史面板找到批量选择删除。监控的 session_content/batch_delete/ 删除的是消息记录。

[上游 SDK · session.ts L166-168](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L166-L168) · [上游插件 · session.py L73-76](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/plugins/aidev_bkplugin/aidev_bkplugin/views/session.py#L73-L76) · [标准宿主 · index.vue L1-59](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/ai-header/history-dropdown/index.vue#L1-L59) · [监控接口 · views.py L56-75](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L56-L75)

**清除模型上下文**　helper 声明 POST chat_completion/{code}/clear/，未在标准宿主确认完整用户路径。不要将“新对话”“删除消息”“清除模型上下文”视作同一个动作。

[上游 SDK · session.ts L118-122](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/http/module/session.ts#L118-L122) · [监控前端 · use-ai-whale-chat.ts L580-588](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L580-L588) · [监控接口 · views.py L86-91](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/ai_whale/views.py#L86-L91)

**转人工与权限申请**　头部有条件按钮，默认关闭。标准外壳未把 chatGroup 传给 AIHeader，帮助处理只转发事件。hasPermission 初始为 true，也不能证明已有权限申请页。

[标准宿主 · index.vue L168-172](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/ai-header/index.vue#L168-L172) · [标准宿主 · index.vue L237-247](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/ai-header/index.vue#L237-L247) · [标准宿主 · ai-blueking.vue L26-60](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/ai-blueking.vue#L26-L60) · [标准宿主 · use-session-handlers.ts L35-38](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-session-handlers.ts#L35-L38) · [标准宿主 · use-session-handlers.ts L143-145](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/composables/use-session-handlers.ts#L143-L145)

**常驻引用按钮**　上游处理函数支持 cite，但默认工具列表里的引用项被注释掉了。监控已有“添加到聊天”和引用发送，不应按工具处理函数判定默认体验落后。

[上游组件 · constants.ts L59-108](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/common/constants.ts#L59-L108) · [标准宿主 · use-tool-actions.ts L146-155](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/composables/use-tool-actions.ts#L146-L155) · [监控前端 · ai-whale.tsx L332-346](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/ai-whale.tsx#L332-L346) · [监控前端 · use-ai-whale-chat.ts L370-378](https://github.com/TencentBlueKing/bk-monitor/blob/34e8566baa100bbd372a98383cf766b6d9aaa8fc/bkmonitor/webpack/src/trace/components/ai-whale/use-ai-whale-chat.ts#L370-L378)

**计划和步骤看板**　helper 有事件枚举和分发，但 Activity Delta、State、Step 处理函数未实现完整状态更新，Activity Snapshot 只处理特定提示和中断。没有证据证明标准版可展示通用计划进度。

[上游 SDK · ag-ui.ts L115-141](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/ag-ui.ts#L115-L141) · [上游 SDK · ag-ui.ts L441-465](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/ag-ui.ts#L441-L465) · [上游 SDK · ag-ui.ts L809-843](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-helper/src/event/ag-ui.ts#L809-L843)

**插槽和执行页签选项**　上游 chat-x 有 menu-item 插槽，标准 ChatBot 模板没有向外透传它。executionTabVisible 虽从宿主传入，核对的 chat-x 容器中未找到同名消费。二者均不计作可见功能差距。

[上游组件 · chat-container.vue L276-284](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L276-L284) · [上游组件 · chat-container.vue L390-435](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/chat-x/src/components/chat-container/chat-container.vue#L390-L435) · [标准宿主 · chat-bot.vue L7-88](https://github.com/TencentBlueKing/bk-aidev-agent/blob/c6a0dea5e50142efe1aba39f6a216d149fd5a82f/src/frontend/ai-blueking/packages/ai-blueking/src/components/chat-bot.vue#L7-L88)

## 联调前需要确认的事实

| 主题 | 需要确认 | 影响 |
| --- | --- | --- |
| 部署与 Agent | 主站和告警诊断实际使用的 AI_AGENT_BACKEND、AI_AGENT_STREAM_PROTOCOL、卡片开关与场景路由是否相同？ | 决定停止、追问、卡片和可用的流协议。若页面换了智能体，配置和能力目录需要一起刷新。 |
| 资源与模型 | 不同场景的 agent/info/ 能否稳定返回 commands、predefined_questions、resources、related_skills、agent_type 与 SDK 版本？模型目录按哪个空间和用户授权？ | 决定哪些能力只需前端绑定，哪些要补目录。样本可只保留字段、类型、空值及权限差异。 |
| 任务生命周期 | 当前执行器能否保留一条运行并回放？是否支持追加输入及持久化人工中断？断开浏览器、主动停止、收到审批结果时各有什么状态？ | 分别决定 11、18、19、20 的可行性。需要按同一次执行的标识和工具次数验收。 |
| 文件与协作 | 文件放在哪里，保存多久？分叉后的卡片引用由谁重新授权？分享允许哪些人读取，权限变更后如何撤回？ | 决定能否安全开放跨轮、跨会话与跨用户的内容访问。 |

---

扫描依据为监控提交 `34e8566baa100bbd372a98383cf766b6d9aaa8fc` 与上游提交 `c6a0dea5e50142efe1aba39f6a216d149fd5a82f`。本文未运行产品、请求生产接口或执行 E2E。
