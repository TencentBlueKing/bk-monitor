# Playwright YAML v1

这是模块自己的严格执行格式，由 Playwright 驱动，不是 Playwright 官方原生 YAML，通过 legacy adapter 兼容 AAFE 的 navigate/wait/tap/dom-exists 子集；未支持的语义报错，原始文件始终保留。`validate` 检查结构；`run` 逐个执行，不生成任意脚本或执行 YAML 中的 shell/JS。

必填：version: 1、id（字母/数字/下划线/横线，唯一）、title、module、priority（P0/P1/P2）、steps、assertions。Mock 可填 entry（本地相对业务路径），在线始终使用 TAPD target URL。

动作：goto、waitLoad（等待 load）；click、check、uncheck、hover、waitVisible 需要 selector；fill、select、press 需要 selector 与 value。选择器直接使用 Playwright locator 的 selector 字符串（CSS、text 等）。多个匹配会保持严格模式报错，不自动 first()。

断言：visible/hidden 需要 selector；text/value/count/checked 需要 selector 与 value；attribute 还需要 name；url 需要 value。text 为完整文本，count 为非负整数，checked 为布尔值。禁止使用自然语言 expect 冒充机器断言。所有断言在本用例动作后执行；需要检查中间状态时拆独立用例，保持初始条件可复现。

编写顺序：需求/源码依据 → 初始环境/数据 → 控件动作 → 状态或请求变化 → 可失败的断言 → 边界和恢复。用 cases 数组选择受影响功能，没有匹配时明确 skipped/blocked，不自动改成全量。

检索不能只检查页面挂载：Origin/Table 各自的行号、换行、长字段、JSON 节点、空字段、时间格式化、DateNano 精度、Expand 展开收起、模式切换后的状态保持分别形成用例；组合按真实状态依赖选取，不以标题数量计覆盖。

管理功能同样细化：输入校验/默认值、级联选项/清空、异步列表加载、权限显隐与禁用、重复提交、确认弹窗/取消、失败保留输入、分页排序、编辑回填、提交后列表刷新与状态恢复。接口响应正确和 UI 预期要同时可定位，不把“容器可见”当功能正确。

示例 `examples/demo/result.yaml` 和 `manage.yaml` 可直接复跑验证引擎，但选择器只属于合成页面。产品用例应引用当前项目实际控件，不能照搬 demo ID。
