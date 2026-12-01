# get Token MCP

已发现的工具：`git-code-mcp`，当前宿主暴露为 `mcp__git_code_get_token__get_login_cookie`、`mcp__git_code_get_token__inspect_cookie_provider`。安装到其他宿主时命名空间可变，先发现工具并读取实时 schema。

输入：可选 `rtx`，默认省略，除非用户指定身份。认证由 MCP 连接的 `X-Cookie-Provider-Token` 请求头提供，不能把流水线地址、密钥或文件路径塞进工具参数。输出契约：`structuredContent.cookies.bk_token` 非空字符串。原样保存，不 URL 解码、不回显。

连接示例在 `../templates/mcp.example.json`。这不是已配置的服务：用实际 MCP 服务 URL 替换 `BKLOG_COOKIE_MCP_URL`，在宿主安全配置中提供 `BKLOG_COOKIE_PROVIDER_TOKEN`。各宿主的环境变量插值语法不同，按宿主支持的写法配置；不要把模板当作所有客户端通用的自动安装配置。模块不替换已有 MCP 配置、不携带调用密钥。

执行流程：

1. 当前已授权的 BKOP 测试需要登录，且没有可验证有效的 Cookie 时，调用 `get_login_cookie` 一次。公开页、Mock 测试和只整理方案不调用。
2. 检查返回结构而不输出内容。用宿主文件能力写到私有临时目录（0700）下的 JSON（0600）；不要 shell 插值 Token，不写 `.cookie`、local.settings、URL、仓库或普通日志。将路径交给 `BKLOG_E2E_MCP_FILE`。
3. 运行器校验文件权限和结构，仅把 `bk_token` 注入新 BrowserContext 的 BKOP origin，通过实际业务接口验证。Cookie 仅在上下文内，关闭即释放。
4. MCP 超时/取消：不自动重试，调用 `inspect_cookie_provider` 一次检查服务端构建状态，无状态判断能力则 blocked。MCP 缺失时明确列出连接依赖。错误报告仅状态和阶段，不包含 payload。
5. 原来源支持本地 Cookie/storageState 再 headed SSO 的降级。本模块 CLI 为保持 `authSource=mcp` 的真实性，不内置此降级。若用户允许降级，Agent 单独执行并标记来源、验证实际登录，不能伪造 MCP 响应或称为本 CLI 的结果。
6. 无论测试通过或失败，都删除临时响应文件，关闭上下文。不为本次模块打包验证调用真实 Token 服务。

在线 trace、视频、截图和原始错误默认关闭，避免 Cookie 或业务响应进入分享产物。如果确需诊断，用受控会话观察、脱敏后记录原因；不要因为只得到 200 就跳过登录校验。
