"""自定义上报按表路由，在每个查询条件分支内隔离集群。"""

from collections import defaultdict
from copy import deepcopy

from rest_framework.exceptions import ValidationError

from apps.log_search.handlers.index_set import IndexSetHandler
from apps.log_search.models import TAG_TYPE_SCENE, IndexSetTag, LogIndexSet

ROW_CLUSTER = "__ext.bk_bcs_cluster_id"


def custom_bcs_index_sets(space_uid):
    marker = (
        IndexSetTag.objects.filter(space_uid="", tag_type=TAG_TYPE_SCENE, name="is_custom_bcs", value="true")
        .values_list("tag_id", flat=True)
        .first()
    )
    if not marker:
        return set()
    return set(
        LogIndexSet.objects.filter(
            space_uid__in=IndexSetHandler.get_all_related_space_uids(space_uid),
            is_active=True,
            tag_ids__contains=f",{marker},",
        ).values_list("index_set_id", flat=True)
    )


def cluster_row_conditions(conditions, cluster_groups):
    # UQ 的扁平条件按 OR 分组，AND 优先。每个原始分支都必须带上集群过滤。
    branches = [[]]
    for i, field in enumerate(conditions["field_list"]):
        if i and conditions["condition_list"][i - 1] == "or":
            branches.append([])
        branches[-1].append(field)

    fields, operators = [], []
    for group in cluster_groups:
        filters = [dict(item, field_name=ROW_CLUSTER, op=item.get("op", "eq")) for item in group]
        if filters:
            filters.insert(0, {"field_name": ROW_CLUSTER, "op": "existed", "value": []})
        for branch in branches:
            if fields:
                operators.append("or")
            combined = branch + filters
            fields.extend(combined)
            operators.extend(["and"] * (len(combined) - 1))
    return {"field_list": fields, "condition_list": operators}


def require_cluster_labels(groups):
    """UQ 的负向条件会命中缺失标签。指定集群时只查已声明集群的表。"""
    result = []
    for group in groups:
        # 不能让新增的选表条件把原本会被 UQ 拒绝的空组变为全表查询。
        if not group:
            raise ValidationError("选表条件组不能为空")
        ops = {c.get("op", "eq") for c in group if c["field_name"] == "cluster_id"}
        if ops and ops <= {"ne", "nreq"}:
            group = [*group, {"field_name": "cluster_id", "op": "req", "value": [".+"]}]
        result.append(group)
    return result


def _stream_partitions(index_ids, groups):
    """custom/log 除固定的 scene、身份标记外，唯一可变的非集群维度是单值 stream。

    按 stream 互斥选表，避免同表命中多个 OR 分支时被重复查询。原始选表条件仍交给 UQ。
    """
    streams = {
        str(tag_id): value
        for tag_id, value in IndexSetTag.objects.filter(tag_type=TAG_TYPE_SCENE, name="stream").values_list(
            "tag_id", "value"
        )
    }
    by_stream = defaultdict(set)
    applicable = {}
    matchers = [IndexSetTag.scene_tag_matcher(group) for group in groups]
    for index_id, tags in LogIndexSet.objects.filter(index_set_id__in=index_ids).values_list("index_set_id", "tag_ids"):
        stream = next((streams[str(tag)] for tag in tags if str(tag) in streams), None)
        by_stream[stream].add(index_id)
        if stream not in applicable:
            applicable[stream] = [i for i, match in enumerate(matchers) if match(tags)]
    for stream, ids in by_stream.items():
        if not applicable[stream]:
            continue
        guard = (
            {"field_name": "stream", "op": "eq", "value": [stream]}
            if stream
            else {"field_name": "stream", "op": "nreq", "value": [".*"]}
        )
        yield ids, applicable[stream], [guard]


def bcs_partitions(groups, index_ids):
    if not index_ids:
        return []
    clusters = [[c for c in group if c["field_name"] == "cluster_id"] for group in groups]
    other = [[c for c in group if c["field_name"] != "cluster_id"] for group in groups]
    if all(group == other[0] for group in other) or all(group == clusters[0] for group in clusters):
        return [(index_ids, list(range(len(groups))), [])]
    return list(_stream_partitions(index_ids, other))


def split_bcs_query(query, partitions):
    groups = query["table_id_conditions"]
    standard = deepcopy(query)
    standard["table_id_conditions"] = [
        [*group, {"field_name": "is_custom_bcs", "op": "ne", "value": ["true"]}] for group in groups
    ]
    queries = [standard]
    for _, positions, guards in partitions:
        custom = deepcopy(query)
        custom["table_id_conditions"] = [
            [*groups[i], {"field_name": "is_custom_bcs", "op": "eq", "value": ["true"]}, *guards] for i in positions
        ]
        clusters = [[c for c in groups[i] if c["field_name"] == "cluster_id"] for i in positions]
        if [] not in clusters:
            if all(group == clusters[0] for group in clusters):
                clusters = clusters[:1]
            custom["conditions"] = cluster_row_conditions(custom["conditions"], clusters)
        queries.append(custom)
    return queries
