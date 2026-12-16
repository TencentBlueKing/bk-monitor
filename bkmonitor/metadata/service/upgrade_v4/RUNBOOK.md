# 监控平台 3.9.x 单租户原地升级

监控应用和 BKBase V4 部署完成后，在**监控 API 容器的 `manage.py` 所在目录**执行。使用默认存储时，依次复制下面三步即可。请在同一个终端执行。

## 1. 前置检查

```bash
D=$(mktemp -d /tmp/upgrade-v4.XXXXXX)
python manage.py upgrade_v4 preflight "$D"
```

检查监控和查询服务，注册已有 Kafka、ES，保存升级前清单。屏幕会列出**默认 VM 和其他可用的 VM 集群**。如果要更换或分配存储，先看[存储选择](#存储选择)。

## 2. 执行迁移

```bash
python manage.py upgrade_v4 apply "$D" --all
```

一次下发全部可迁移的数据源，切换运行中的拨测任务，同步指标列表，最后统一刷新一次查询路由。无需逐个等待。指标写入 VM，事件和普通 APM 调用链沿用原 ES，历史数据不搬迁。

## 3. 结果检查与交接

```bash
python manage.py upgrade_v4 results "$D" --finalize
```

统一检查服务状态、上报和查询结果，默认等待时间为 5 分钟。**只检查时去掉 `--finalize`**。带上它时，整批验收成功后才清理有输出的普通数据源的旧 Transfer 配置。没有输出的来源和拨测来源保留旧配置。

执行结束后，查看已交接数量和待处理编号。将报告目录备份到容器外。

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
- **前置检查失败**。查看 `preflight.json`。未设置默认 VM 时会选用已有 `vm_default`，Kafka 地址恰为 `bk-kafka` 时会修正为 `bk-kafka.blueking.svc.cluster.local` 并重新注册。
- **迁移失败**。查看 `migrate.json` 中的失败项，修复后用原范围和原 VM 参数重试第 2 步。日志、废弃内置组件和不支持的来源不会被自动停用。
- **等待中或暂时没数据**。只重跑第 3 步。加 `--wait-timeout 0` 可立即检查一次。详情见 `verify.json`。若运行中的拨测没有新数据，检查节点管理中的部署结果。

换终端后将 `D` 重新设为原报告目录。同一目录重跑前置检查会保留首次盘点的 `inventory.json`。更多参数见[命令说明](README.md)。
