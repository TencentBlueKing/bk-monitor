"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
"""

import sys
from argparse import FileType
from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from apps.log_databus.handlers.collector.base import CollectorHandler


def read_candidates(lines):
    """先完整校验清单，避免遇到格式错误或同一采集项的冲突记录时部分写入。"""
    targets = {}
    for number, line in enumerate(lines, 1):
        try:
            biz, collector, index, data = map(int, line.rstrip("\r\n").split("\t"))
        except ValueError as exc:
            raise CommandError(f"第 {number} 行格式错误，需要四列制表符分隔的 ID") from exc
        if not biz or min(collector, index, data) <= 0:
            raise CommandError(f"第 {number} 行 ID 无效")
        expected = (biz, index, data)
        if targets.setdefault(collector, expected) != expected:
            raise CommandError(f"第 {number} 行采集项关联冲突")
    return targets


class Command(BaseCommand):
    help = "按 APM trpc_candidates.sql 的无表头 TSV 结果补标。默认预览，--apply 执行。"

    def add_arguments(self, parser):
        parser.add_argument("candidates", type=FileType("r"), help="清单文件，- 表示标准输入")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="仅预览（默认）")
        mode.add_argument("--apply", action="store_true", help="为有效的 OTLP 索引集追加 trpc 上报标签")

    def handle(self, *args, **options):
        source = options["candidates"]
        try:
            targets = read_candidates(source)
        finally:
            if source is not sys.stdin:
                source.close()

        apply = options["apply"]
        stats = Counter()
        for collector, expected in targets.items():
            try:
                result = CollectorHandler.add_trpc_tag(collector, expected=expected, dry_run=not apply)
                if result.get("skipped"):
                    stats["inactive"] += 1
                elif result["added" if apply else "would_add"]:
                    stats["new"] += 1
                else:
                    stats["existing"] += 1
            except Exception as exc:
                stats["failed"] += 1
                self.stderr.write(f"collector_config_id={collector} failed: {type(exc).__name__}")

        action = "added" if apply else "would_add"
        self.stdout.write(
            f"total={len(targets)} {action}={stats['new']} existing={stats['existing']} "
            f"inactive={stats['inactive']} failed={stats['failed']}"
        )
        if stats["failed"]:
            raise CommandError("部分采集项补标检查失败，请核对后重试")
