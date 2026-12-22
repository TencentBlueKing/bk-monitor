# 开发环境搭建

## 租户管理员登录名

多租户部署通过环境变量 `BK_ADMIN_USERNAME` 注入租户虚拟管理员的登录名。未配置时沿用 `bk_admin`。查询使用目标租户 ID，并以用户管理返回的 `bk_username` 作为该租户的管理员身份。

单租户部署显式配置非空登录名时，监控与日志的后台系统调用从 `default` 租户解析该登录名，并使用返回的 `bk_username`。未配置或仅含空白时，各入口沿用原后台账号。登录名无法解析时，后台调用会报错。

## 依赖管理

项目使用 [uv](https://docs.astral.sh/uv/getting-started/) 管理项目依赖。

除了默认依赖外，项目依赖有两个额外的分组：

* `dev` 是本地开发依赖，包含代码检查和测试相关的依赖
* `cli` 是命令行工具相关的依赖

### 创建虚拟环境

如果本地没有对应的 Python 版本，uv 会根据 `.python-version` 自动安装。

```bash
# 在项目目录下会创建虚拟环境，默认为 .venv
uv venv --seed

# 也可以指定虚拟环境目录
uv venv venv --seed

# 激活虚拟环境
source .venv/bin/activate
```

### IDE配置

#### VS Code
在 VS Code 中，可以通过 `[Ctrl/Cmd]+Shift+P` 输入 `Python: Select Interpreter` 选择虚拟环境。

#### PyCharm
在 Pycharm 中，可以通过 `File` -> `Settings` -> `Project: <project_name>` -> `Python Interpreter` 选择虚拟环境。

### 安装依赖

```bash
# 安装全部依赖
uv sync --all-groups
```

### 添加依赖

```bash
# 添加默认依赖
uv add <package>
# 添加到dev分组
uv add --dev <package>
# 添加到cli分组
uv add --group cli <package>
```

### 删除依赖

```bash
uv remove <package>
```

## 环境变量

项目支持 .env 和环境变量两种方式进行配置。

### 数据源默认链路

启用 `METADATA_ENABLE_V2_VM_DATA_LINK` 后，新申请的 `bk_standard`、`bk_exporter` 和 `bk_fta_event` 数据源默认使用 `bkdata`。插件不再需要单独的 V4 开关。显式指定来源时沿用调用方的选择，存量数据源保持原归属。

### 独立部署的 InfluxDB 初始化密码

首次执行元数据迁移 `0003` 时，依次读取 `BK_MONITOR_INFLUXDB_PASSWORD`、`INFLUXDB_BKMONITORV3_PASS`、`BK_MONITOR_INFLUXDB_PASS`。第一个已定义的变量生效，空字符串表示空密码。由宿主应用提供 InfluxDB 初始化配置时，迁移直接使用宿主的凭据。
