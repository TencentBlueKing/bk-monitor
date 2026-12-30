# 一次性补齐 APM 日志索引集的 trpc 标签

部署包含补标逻辑的 BKLog 后，在有采集项管理权限的运维环境执行。命令无定时任务，也不会在每次服务启动时自动运行。

1. 用 APM 库的只读连接执行同目录的 `trpc_candidates.sql`（需要 MySQL 8 的 JSON_TABLE）。应用下任一 service 的同一个 system 元素须满足 name 为 trpc，且 extra_data 中有非空的 `attributes.trpc.namespace` 或 `rpc_system` 明确为 trpc。允许其他框架共存。拓扑会保留历史记录，不能据此判断最近是否仍有 tRPC 流量。
2. 将无表头 TSV 通过受控临时目录交给 BKLog。四列依次为业务、采集项、索引集、数据源 ID。清单不要提交或打印到 CI 日志。
3. 在 BKLog 运行环境先预览，再对同一份清单执行。示例中的环境变量由部署环境提供。APM 和 BKLog 必须属于同一环境。

```sh
set -eu
umask 077
targets=$(mktemp)
trap 'rm -f "$targets"' EXIT
mysql --login-path="$APM_READONLY_LOGIN" --database="$APM_DATABASE" --batch --skip-column-names \
  < apps/log_databus/management/commands/trpc_candidates.sql > "$targets"
python manage.py backfill_trpc_tags "$targets" --dry-run
# 核对 would_add、existing、inactive 和 failed 后，在清单清理前执行：
# python manage.py backfill_trpc_tags "$targets" --apply
```

预览核对绑定、启用状态、已有标签、32 个上报标签上限和存储长度。新标签尚无 ID 时按十位数预留，临界情况下预览可能保守报错。实际写入时逐项加锁并重新校验，保留既有标签。清单格式错误或关联冲突在写入前终止。单项失败时继续处理其余项目，最后以非零状态退出。排除失败原因后可重跑，已打标项不会重复添加。长时间间隔后应重新生成清单以反映最新拓扑。
