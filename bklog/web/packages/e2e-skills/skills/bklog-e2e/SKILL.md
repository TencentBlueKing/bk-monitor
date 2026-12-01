---
name: bklog-e2e
description: 编排日志前端自测：用户要求按 TAPD、代码影响或具体场景做 BKOP 在线或本地 Mock E2E 时使用。只整理方案时不执行线上操作。
---

# bklog-e2e

先读取 [安装与运行](../../README.md) 和 [来源边界](../../docs/extraction.md)。按需求确定 unit / 在线 / local mock；纯逻辑优先已有 unit，E2E 按本次影响选集。在线先读取 TAPD 自测描述和 [目标契约](../../docs/online.md)，本地看 [Mock](../../docs/local-mock.md)，然后按 [YAML](../../docs/yaml.md) 设计可失败的操作和断言。运行前 validate，运行后只根据真实 exitCode 与 summary 报告；区分 schema 校验、合成验收、产品自测。禁止无匹配时默认全量；不涉及 packages/web-v1。不得自动提交、上传或回填 TAPD。

本 Skill 中的相对路径以 Skill 文件目录解析；命令中的脚本路径需转换为安装包绝对路径。

优先检查已有 [业务资产](../../docs/assets.md) 和 ../../assets/architecture-chema/cases，不用合成示例替换已有用例。参考 specs 位于 ../../assets/e2e/specs，先检查兼容性与历史跳步限制。
