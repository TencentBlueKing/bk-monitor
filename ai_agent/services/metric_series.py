"""小鲸范围查询只使用最终可绘制的点统计指标。"""

import math
from operator import itemgetter

from ai_agent.services.alert_diagnosis_cards import _normalize_datapoints_segments


def _chart_stat(row: dict) -> dict:
    # Grafana 对齐和补点后可能去掉右端点，原 stat 却仍包含该点。
    # 复用卡片对时间戳、缺测和非有限数值的处理，不改动实际用于绘图的 datapoints。
    try:
        segments, _ = _normalize_datapoints_segments(row.get("datapoints"), field_path="datapoints")
    except (ValueError, OverflowError, OSError):
        return {}
    points = [point for segment in segments for point in segment]
    stats = {"count": [0, len(points)]}
    if points:
        # UQ stat 使用 [毫秒时间戳, 数值]，顺序与卡片 datapoints 相反。
        stats.update(
            min=min(points, key=itemgetter(0))[::-1],
            max=max(points, key=itemgetter(0))[::-1],
            first=min(points, key=itemgetter(1))[::-1],
            last=max(points, key=itemgetter(1))[::-1],
        )
        try:
            total = math.fsum(point[0] for point in points)
        except OverflowError:
            # 单点有限，但总和可能溢出。此时只保留可核实的点值和数量。
            pass
        else:
            stats.update(sum=[0, total], avg=[0, total / len(points)])

    # 只保留上游返回过且能按图中数据重算的统计项，避免混用未对齐的其他聚合。
    return {key: stats[key] for key in row["stat"] if key in stats}


def normalize_metric_series(data):
    """对每条已有统计的曲线独立重算，保留原始查询对象和其他字段。"""
    if not isinstance(data, dict) or not isinstance(data.get("series"), list):
        return data
    series = []
    for row in data["series"]:
        if isinstance(row, dict) and row.get("stat"):
            row = {**row, "stat": _chart_stat(row) if isinstance(row["stat"], dict) else {}}
        series.append(row)
    return {**data, "series": series}
