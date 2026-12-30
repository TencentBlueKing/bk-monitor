# 监控平台 3.9.x 单租户原地升级

监控应用和 BKBase V4 部署完成后，在**监控 API 容器的 `manage.py` 所在目录**执行。使用默认存储时，依次复制下面三步即可。请在同一个终端执行。

## 如何判断成功或失败

**以每条命令的退出码为准。** 返回 0 表示本步骤成功，非 0 时停止后续步骤。外层脚本应原样返回命令退出码，避免日志收集或报告打包覆盖失败状态。配置成功后仍需验收。

| 步骤 | 失败时查看 | 处理方式 |
| --- | --- | --- |
| 前置检查 | `preflight.json` 的 `error`、`check`、`storage`、`blocked` | 按 DataID 和原因修复，在原目录重跑第 1 步 |
| 预览或迁移 | `preview.json` 或 `migrate.json` 的 `blocked`、`results`、`error` | 有阻塞项时整批未执行，修复后重新预检。部分配置失败时按下文重试 |
| 验收 | `verify.json` 的 `error`、`results[].assessment`、`finalize` | 按失败项修复后重试第 3 步。仅交接失败时保留原交接参数 |

报告中的 `success` 表示本步骤结果，失败时 `next_step` 给出处理建议，同名 Markdown 提供明细和命令。如果参数或目录错误导致未生成新报告，请查看本次标准错误输出。

## 1. 前置检查

```bash
D=$(mktemp -d /tmp/upgrade-v4.XXXXXX)
python manage.py upgrade_v4 preflight "$D"
```

预检通过后可在 **preflight.md** 查看可迁移范围。前置检查会检查监控和查询服务，注册已有 Kafka、ES，保存升级前清单。屏幕会列出**默认 VM 和其他可用的 VM 集群**。如果要更换或分配存储，先看[存储选择](#存储选择)。

## 2. 执行迁移

```bash
python manage.py upgrade_v4 apply "$D" --all
```

查看 **migrate.md** 中各 DataID 的配置结果。配置成功后继续第 3 步验收。此命令一次下发全部可迁移的数据源，保留拨测任务的当前 DataID 和采集配置，同步指标列表，最后统一刷新一次查询路由。无需逐个等待。指标写入 VM，事件和普通 APM 调用链沿用原 ES，历史数据不搬迁。

## 3. 结果检查与交接

```bash
python manage.py upgrade_v4 results "$D" --finalize
```

统一检查服务状态、上报和查询结果，默认等待时间为 5 分钟。**只检查时去掉 `--finalize`**。带上它时，整批验收成功后才清理有输出的原地迁移数据源的旧 Transfer 配置。没有输出的来源保留旧配置。

在 **verify.md** 查看验收结果、已交接数量和待处理编号。将整个报告目录备份到容器外，保留 Markdown 和 JSON。下载归档后，macOS 用户可在访达中双击解压，用文本编辑器打开对应的 .md 文件。预览计划见 preview.md。

## 如何处理报告中的异常

- **预检阻塞**。环境、存储或默认 VM 检查失败，数据源存在阻塞项，输入时间异常或输入输出查询出错时，命令返回非零。下述两种已知输入问题只提示。未选用的其他 VM 未就绪、来源停用、废弃或已排除均不阻塞。首次通过后保存基线，同目录重跑会复查原范围并保留首次通过的基线。

- **缺少默认 VM**。前置检查优先将已有的 vm_default 设为默认。仍未找到时自动执行一次 sync_cluster_config，同步集群配置，再检查默认 VM。同步可能更新 Kafka 和 ES，且没有 vm_default 时可能选择其他 VM，请核对报告中的默认 VM。仍失败时联系 BKBase 确认 VM 初始化和当前租户的可见性，检查集群同步错误，修复后重跑第 1 步。
- **迁移前提示**。GSE 路由不存在或 Kafka topic 元数据不可用时，检查该来源是否仍有上报需求。相同 DataID 迁移前后出现同一类已知问题，组件就绪且没有输出丢失等其他异常时，按迁移成功处理。该类来源即使查到输出也保留旧链路。首次出现的输入错误、组件未就绪、目标查询失败或原有输出消失仍需处理。
- **部分配置失败**。按表格中的原因修复。若原因未知，保留同名 JSON 和错误信息供排查。可按原范围和 VM 参数重跑第 2 步并统一验收。只需重试失败来源时，可直接用 migrate.md 末尾的命令。下面示例保留原批次报告，使用原基线在独立目录中处理一个来源。将示例编号替换为失败的 DataID，如指定过 VM，沿用原分配。原批次报告不会自动合并重试结果。

~~~bash
R=$(mktemp -d /tmp/upgrade-retry.XXXXXX)
cp "$D"/preflight.json "$D"/inventory.json "$R/"
python manage.py upgrade_v4 apply "$R" --data-ids 123
python manage.py upgrade_v4 results "$R"
~~~

- **验收失败**。检查对应组件、路由、输入与输出，修复后重跑第 3 步。仅重新验收时去掉 --finalize。

## 存储选择

只需要替换第 2 步。使用第 1 步列出的可用 VM 名称，不会修改环境默认值。

**整批使用另一个 VM 集群**

```bash
python manage.py upgrade_v4 apply "$D" --all --vm-cluster-name vm_other
```

**部分指标单独分配**。先将示例中的名称和编号换成实际值。带 `--preview` 只看分配结果，确认后去掉它执行。

```bash
python manage.py upgrade_v4 apply "$D" --all --preview \
  --vm-for-scene container vm_container \
  --vm-for-biz 123 vm_biz \
  --vm-for-data-id 456 vm_special
```

三条规则可以单独使用，也可以组合。优先级为**数据源编号 > 业务 > 场景 > 整批指定的 VM > 默认 VM**。同一级别后写的规则优先。一个共享数据源整体切换，未指定的指标使用默认 VM。

## 分批执行与异常处理

- **只迁移部分来源**。把第 2 步的 `--all` 换成 `--scenes host plugin`、`--biz-ids 123` 或 `--data-ids 456 789`。每批先做完第 3 步并保留报告，再处理下一批。
- **前置检查失败**。先查看 `preflight.md`，详细信息见 `preflight.json`。Kafka 地址恰为 `bk-kafka` 时会修正为 `bk-kafka.blueking.svc.cluster.local` 并重新注册。
- **迁移失败**。查看 `migrate.json` 中的失败项，修复后用原范围和原 VM 参数重试第 2 步。日志、废弃内置组件和不支持的来源不会被自动停用。
- **等待中或暂时没数据**。只重跑第 3 步。加 `--wait-timeout 0` 可立即检查一次。详情见 `verify.json`。若运行中的拨测没有新数据，检查节点管理中的部署结果。

换终端后将 `D` 重新设为原报告目录。同一目录重跑前置检查会保留首次盘点的 `inventory.json`。更多参数见[命令说明](README.md)。
