"""Doris 分钟区间 SUM 模板。字段取自同一份分组声明，重算覆盖完整分组。"""

from math import lcm

from metadata.service.doris_job_config import quote_identifier


def qualified(ref):
    return ".".join(quote_identifier(ref[key]) for key in ("database", "table"))


def _string_literal(value):
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def window_date(ms):
    # FE 调度连接的时区可不同于查询连接；按业务日 (UTC+8) 从 epoch 计算。
    return f"TIMESTAMPADD(SECOND, ({ms}) DIV 1000 + 28800, CAST('1970-01-01' AS DATETIME))"


def day_number(ms):
    return f"CAST(DATE_FORMAT({window_date(ms)}, '%Y%m%d') AS INT)"


def _counter_delta(previous, current):
    # 小幅回落按部分重置处理，完整重置从当前值重新累计。
    return f"""CASE WHEN {current} >= {previous} THEN {current} - {previous}
                    WHEN ({previous} - {current}) * 8 < {previous} THEN 0
                    ELSE {current} END"""


def _empty_counter_windows(labels, window_ms, previous_ms):
    """仅补同一序列两个实点之间、前驱仍有效的完整空窗口。补点不计入原始样本数。"""
    columns = ["metric_name", *map(quote_identifier, labels)]
    keys = ", ".join(columns)
    selected = ", ".join(f"p.{key}" for key in columns)
    match = " AND ".join(f"p.{key} <=> s.{key}" for key in columns)
    offsets = " UNION ALL ".join(f"SELECT {offset} AS offset_ms" for offset in range(0, previous_ms, window_ms))
    # VM 范围查询以最初 20 个采样间隔的 P60 估计采样周期，再按周期放宽抖动容差。
    return f""", scrape_intervals AS (
    SELECT {keys}, CAST(PERCENTILE(dtEventTimeStamp - __prev_time, 0.6) AS BIGINT) AS scrape_ms
    FROM ordered_points WHERE __seq BETWEEN 2 AND 21
    GROUP BY {keys}
), gaps AS (
    SELECT {selected}, p.dtEventTimeStamp AS next_ms, p.__prev_time,
           (((p.__prev_time - 1) DIV {window_ms}) + 1) * {window_ms} AS first_start,
           CASE WHEN scrape_ms <= 2000 THEN scrape_ms * 5
                WHEN scrape_ms <= 4000 THEN scrape_ms * 3
                WHEN scrape_ms <= 8000 THEN scrape_ms * 2
                WHEN scrape_ms <= 16000 THEN scrape_ms + scrape_ms DIV 2
                WHEN scrape_ms <= 32000 THEN scrape_ms + scrape_ms DIV 4
                ELSE scrape_ms + scrape_ms DIV 8 END AS valid_ms
    FROM ordered_points p JOIN scrape_intervals s ON {match}
    WHERE p.dtEventTimeStamp - p.__prev_time > {window_ms}
), gap_offsets AS ({offsets}), increments AS (
    SELECT {keys}, dtEventTimeStamp, metric_value, 1 AS source_sample_count FROM deltas
    UNION ALL
    SELECT {keys}, first_start + offset_ms + {window_ms}, 0, 0 FROM gaps CROSS JOIN gap_offsets
    WHERE first_start + offset_ms + {window_ms} < next_ms
      AND first_start + offset_ms - __prev_time < valid_ms
      AND first_start + offset_ms - __prev_time < {previous_ms}
)"""


def _counter_samples(source, labels, lookback_ms, window_ms):
    """先按完整序列去重、计算相邻增量，再由外层裁剪回看区间和聚合维度。"""
    keys = ", ".join(["metric_name", *map(quote_identifier, labels)])
    order = f"PARTITION BY {keys} ORDER BY dtEventTimeStamp"
    # VM 默认向窗口左侧多取 5 分钟。每个窗口独立限制前驱，避免结果随 Job 回看长度变化。
    previous_ms = 300_000
    start = f"end_ms - {lookback_ms + previous_ms}"
    # 冷启动的首点估计与后续样本共用同一份重置修正。
    next_delta = _counter_delta("metric_value", "__next_value")
    return f""", points AS (
    SELECT {keys}, dtEventTimeStamp, MAX(metric_value) AS metric_value
    FROM {qualified(source)} CROSS JOIN bounds
    WHERE thedate BETWEEN {day_number(start)} AND {day_number("end_ms")}
      AND dtEventTimeStamp >= {start} AND dtEventTimeStamp <= end_ms
    GROUP BY {keys}, dtEventTimeStamp
), ordered_points AS (
    SELECT {keys}, dtEventTimeStamp, metric_value,
           ROW_NUMBER() OVER ({order}) AS __seq,
           LAG(dtEventTimeStamp, 1, NULL) OVER ({order}) AS __prev_time,
           LAG(metric_value, 1, NULL) OVER ({order}) AS __prev_value,
           LEAD(metric_value, 1, NULL) OVER ({order}) AS __next_value
    FROM points
), deltas AS (
    SELECT {keys}, dtEventTimeStamp,
           CASE WHEN __prev_time IS NULL OR __prev_time < ((dtEventTimeStamp - 1) DIV {window_ms}) * {window_ms} - {previous_ms} THEN
                    CASE WHEN metric_value < 10 * (COALESCE({next_delta}, 0) + 1)
                         THEN metric_value ELSE 0 END
                ELSE {_counter_delta("__prev_value", "metric_value")} END AS metric_value
    FROM ordered_points
){_empty_counter_windows(labels, window_ms, previous_ms)}"""


def render_sum_without(config):
    params = config["params"]
    source, target = config["sources"]["raw"], config["targets"]["aggregate"]
    labels = params["labels"]
    window_ms = int(params["window_minutes"]) * 60000
    lookback_ms = int(params["lookback_minutes"]) * 60000
    projection = []
    for label in labels:
        col = quote_identifier(label)
        value = f"COALESCE({col}, '')"
        if label == "callee_method" and params.get("normalize_callee_method"):
            index = _string_literal(params["callee_method_index"])
            value = (
                f"CASE WHEN {col} REGEXP '^/[^/]+/_doc/[^/]+$' AND SPLIT_PART({col}, '/', 2) = {index} "
                f"THEN CONCAT('/', {index}, '/_doc/:id') ELSE {value} END"
            )
        projection.append(f"{value} AS {col}")
    group_columns = ", ".join(["window_end", "source_metric", *map(quote_identifier, labels)])
    key_columns = ", ".join(["thedate", "dtEventTimeStamp", "metric_name", *map(quote_identifier, labels)])
    prefix = _string_literal(params["output_prefix"])
    columns = ", ".join(["metric_name AS source_metric", *projection, "metric_value"])
    output = ", ".join([f"CONCAT({prefix}, source_metric)", *map(quote_identifier, labels)])
    counter = params.get("time_function") == "increase"
    extra = _counter_samples(source, params["series_labels"], lookback_ms, window_ms) if counter else ""
    input_table = "increments" if counter else qualified(source)
    if counter:
        columns += ", source_sample_count"
    count = "SUM(source_sample_count)" if counter else "COUNT(*)"
    partition = (
        "" if counter else f"thedate BETWEEN {day_number(f'end_ms - {lookback_ms}')} AND {day_number('end_ms')} AND "
    )
    sql = f"""INSERT INTO {qualified(target)} ({key_columns}, metric_value, source_sample_count, refreshed_at, dtEventTime)
WITH bounds AS (
    SELECT (UNIX_TIMESTAMP() DIV {window_ms // 1000}) * {window_ms} AS end_ms
){extra}, samples AS (
    SELECT ((dtEventTimeStamp - 1) DIV {window_ms} + 1) * {window_ms} AS window_end, {columns}
    FROM {input_table} CROSS JOIN bounds
    WHERE {partition}dtEventTimeStamp > end_ms - {lookback_ms} AND dtEventTimeStamp <= end_ms
)
SELECT {day_number("window_end")}, window_end, {output}, SUM(metric_value), {count}, NOW(),
       DATE_FORMAT({window_date("window_end")}, '%Y-%m-%d %H:%i:%s')
FROM samples GROUP BY {group_columns}"""
    return {
        **config,
        "insert_sql": sql,
        "template_inputs": {"sources": config["sources"], "targets": config["targets"], "params": params},
    }


def create_aggregate_table(cursor, table, labels, storage):
    # BKBase 默认的 primary_table 使用 __unique_key__，SQL Job 没有 Databus 代算这个字段。
    # 先建实际分组列组成的主键，再由 Binding 登记已存在的表。
    config = storage.doris_storage_config or {}
    buckets = int(config.get("buckets", 16))
    replicas = config.get("replication_num")
    definitions = ["thedate INT NOT NULL", "dtEventTimeStamp BIGINT NOT NULL", "metric_name VARCHAR(255) NOT NULL"]
    definitions.extend(f"{quote_identifier(col)} VARCHAR(65533) NOT NULL" for col in labels)
    definitions.extend(
        ["metric_value DOUBLE", "source_sample_count BIGINT", "refreshed_at DATETIME", "dtEventTime VARCHAR(32)"]
    )
    keys = ", ".join(map(quote_identifier, ["thedate", "dtEventTimeStamp", "metric_name", *labels]))
    distribution = ", ".join(map(quote_identifier, ["metric_name", *labels]))
    props = {
        "enable_unique_key_merge_on_write": "true",
        "dynamic_partition.enable": "true",
        "dynamic_partition.time_unit": "DAY",
        "dynamic_partition.time_zone": "Asia/Shanghai",
        "dynamic_partition.start": f"-{int(storage.expire_days)}",
        "dynamic_partition.end": "1",
        "dynamic_partition.prefix": "p",
        "dynamic_partition.buckets": buckets,
        "dynamic_partition.create_history_partition": "true",
    }
    if replicas is not None:
        props["replication_num"] = props["dynamic_partition.replication_num"] = int(replicas)
    properties = ", ".join(f'"{k}"="{v}"' for k, v in props.items())
    cursor.execute(f"CREATE DATABASE IF NOT EXISTS {quote_identifier(table['database'])}")
    cursor.execute(
        f"CREATE TABLE IF NOT EXISTS {qualified(table)} ({', '.join(definitions)}) ENGINE=OLAP "
        f"UNIQUE KEY ({keys}) PARTITION BY RANGE(thedate) () DISTRIBUTED BY HASH({distribution}) "
        f"BUCKETS {buckets} PROPERTIES ({properties})"
    )


def _completed_windows(cursor, job):
    """成功 INSERT 一定覆盖的窗口结束时间范围 (left, right]。"""
    cursor.execute(
        "SELECT UNIX_TIMESTAMP(StartTime) AS started, UNIX_TIMESTAMP(FinishTime) AS finished "
        'FROM tasks("type"="insert") WHERE JobId=%s AND Status=%s ORDER BY FinishTime DESC LIMIT 1',
        (job.remote_id, "SUCCESS"),
    )
    row = cursor.fetchone()
    if not row or row["started"] is None or row["finished"] is None:
        return None
    params = job.template_inputs["params"]
    window = params["window_minutes"] * 60
    end_min = int(row["started"]) // window * window
    end_max = int(row["finished"]) // window * window
    left = end_max - params["lookback_minutes"] * 60
    return (left, end_min) if left < end_min else None


def successful_cutover(cursor, job, previous_job, prepared_at, *, previous_cursor=None):
    """两侧成功 Task 均已覆盖交接窗口。共同边界 B 的点归旧表，B 之后的点归新表。"""
    current = _completed_windows(cursor, job)
    if current is None or previous_job is None:
        return current[1] if current else None
    previous = _completed_windows(previous_cursor or cursor, previous_job)
    if previous is None:
        return None
    window = job.template_inputs["params"]["window_minutes"] * 60
    common = lcm(previous_job.template_inputs["params"]["window_minutes"] * 60, window)
    boundary = min(previous[1], current[1] - window) // common * common
    if boundary < prepared_at or boundary <= previous[0] or boundary + window <= current[0]:
        return None
    return boundary + 1
