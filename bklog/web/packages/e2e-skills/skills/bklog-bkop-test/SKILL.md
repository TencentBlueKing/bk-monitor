---
name: bklog-bkop-test
description: 根据 TAPD 自测描述准备并执行 BKOP 在线测试。用于需要空间、索引、业务或管理场景、完整 URL 的真实环境自测，不用于 Mock。
---

# bklog-bkop-test

读取 [在线契约](../../docs/online.md)。提取本次 TAPD 的 Space ID、索引 ID、场景和完整 URL，保留来源；缺失时只问缺项并将执行标 blocked，不能猜历史 ID。填写 ../../templates/online.config.json 和用例；先 validate。阅读 [认证](../../docs/mcp-auth.md)，在当前已授权测试内获取或复用有效 MCP Cookie，然后 run。写操作只针对已允许的测试对象，保留清理步骤。真实业务断言应证明当前空间/索引/对象符合 TAPD，登录成功不能等于自测通过。

本 Skill 中的相对路径以 Skill 文件目录解析；命令中的脚本路径需转换为安装包绝对路径。
