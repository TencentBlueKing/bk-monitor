# 仓库级数据保护规则

以下规则适用于整个仓库，以及所有代理、模型、开发、测试、调试和迁移任务。

## 禁止写入和提交的内容

- 禁止将**任何 Mock 数据、线上数据、敏感信息、真实业务数据和业务截图**写入仓库中的代码、测试夹具、配置、文档、分析报告或其他文件。
- **Mock 数据与抓包数据**：禁止将任何本地录制的 Mock 数据、接口抓包响应、Mock 场景目录（如 `**/architecture-chema/mock/**`、本地 E2E Mock JSON、HAR 文件、浏览器快照、网络录制导出等）提交到 Git 或上传到 GitHub。
- **线上数据与真实业务数据**：禁止提交任何生产或测试环境导出数据、实际业务/空间/索引/资源标识和名称、日志正文、查询条件、接口请求与响应、真实用户账号信息。
- **敏感信息**：包括密码、密钥、Token、Cookie、认证头、会话信息、个人信息及包含这些内容的链接或环境配置。
- **业务截图与运行产物**：包括真实业务页面的截图、录屏、视觉基线图；HAR、浏览器快照、运行日志及原始会话导出均按真实业务数据处理。
- 禁止将上述任何内容提交到 Git，或通过 push、PR、Issue、评论、附件、CI 日志或构建产物上传到 GitHub。**私有仓库同样适用**。
- 禁止通过部分脱敏、编码、压缩、改扩展名、内嵌 Base64 或 `git add -f` 绕过限制。

## 本地验证与合成数据

- 必须捕获的本地 Mock 数据或真实业务验证证据只能保存在仓库外的本地临时目录或专用本地归档中，不得先写入仓库再依赖 `.gitignore` 排除。
- 已有被忽略的本地归档符号链接不得加入 Git，也不得由脚本将其指向的内容复制回仓库或打包上传。
- 仓库内的测试数据必须从零构造为与线上/真实业务无关联的极简合成数据；不能复制真实接口响应后仅替换部分字段作为 Mock 数据提交。
- 可以提交正常业务实现、接口协议/类型定义、从零构造的合成测试数据及正式产品静态资源；不得将业务截图伪装成产品静态资源。
- 验证记录只保留抽象场景、源码依据、复验步骤和不含真实业务内容的结论，不粘贴原始响应、日志、资源标识或截图。

## Global Settings 配置注册

- 新增或修改 `bkmonitor/bkmonitor/define/global_config.py` 的 `ADVANCED_OPTIONS` / `STANDARD_CONFIGS` 时，提交前必须运行全量注册契约单测：`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=bkmonitor:bkmonitor/packages python -m pytest -p no:cacheprovider --noconftest -c /dev/null -q bkmonitor/tests/test_global_config_contract.py`。
- 注册项的 `default` 和 serializer `_kwargs` 会被 JSON 序列化写入 `GlobalConfig.value` / `GlobalConfig.options`；禁止放入嵌套 serializer Field（如 `child=slz.IntegerField(min_value=1)`）或其他不可 JSON 序列化对象。需要校验时放到业务代码运行时处理。

## 提交与发布前检查

- 提交、推送或创建 PR 前必须检查待提交差异、暂存区、新增文件及待上传产物；`.gitignore` 不会保护已经跟踪的文件，不能只检查忽略规则。
- 发现任何 Mock 数据、线上数据或敏感内容时，先停止提交/上传并移至仓库外本地归档，再从待提交内容中排除，并补充必要的忽略规则。
- 如违规内容已被推送到 GitHub，明确报告影响范围；移出当前分支不等于清除 Git 历史、缓存或派生仓库。不得擅自重写共享历史或强制推送。
