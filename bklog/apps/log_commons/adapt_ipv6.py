# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""
import ipaddress
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.utils.translation import ugettext as _

from apps.api import CCApi
from apps.log_commons.exceptions import CCMissingBkHostIDException, SearchHostException
from bkm_ipchooser.constants import CommonEnum

LEGACY_UNASSIGNED_CLOUD_ID = 90000001
UNASSIGNED_CLOUD_ID = -1
UNASSIGNED_CLOUD_IDS = (LEGACY_UNASSIGNED_CLOUD_ID, UNASSIGNED_CLOUD_ID)
CC_HOST_QUERY_BATCH_SIZE = 200
CC_HOST_QUERY_PAGE_LIMIT = 500


def get_ip_field(ip: str) -> str:
    """
    获取ip确认是v4还是v6, 选择CC的字段
    """
    try:
        version = ipaddress.ip_address(str(ip).strip()).version
    except ValueError:
        version = 4

    return {
        4: "bk_host_innerip",
        6: "bk_host_innerip_v6",
    }.get(version, "bk_host_innerip")


def _normalize_ip(addr: str) -> str:
    text = str(addr).strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return text


def _extract_host_ips(host: Dict[str, Any]) -> List[str]:
    ips = []
    for field in ("bk_host_innerip", "bk_host_innerip_v6"):
        raw = host.get(field) or ""
        if not raw:
            continue
        for part in str(raw).split(","):
            addr = _normalize_ip(part)
            if addr:
                ips.append(addr)
    return ips


def _list_biz_hosts_all(bk_biz_id: int, rules: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    分批分页拉取 CMDB 主机，避免 page.limit 截断掩盖同 IP 多候选冲突
    """
    all_hosts = []
    for offset in range(0, len(rules), CC_HOST_QUERY_BATCH_SIZE):
        batch_rules = rules[offset : offset + CC_HOST_QUERY_BATCH_SIZE]
        start = 0
        while True:
            params = {
                "bk_biz_id": bk_biz_id,
                "host_property_filter": {
                    "condition": "OR",
                    "rules": batch_rules,
                },
                "fields": CommonEnum.SIMPLE_HOST_FIELDS.value,
                "no_request": True,
                "page": {"limit": CC_HOST_QUERY_PAGE_LIMIT, "start": start},
            }
            result = CCApi.list_biz_hosts(params)
            if not result or not isinstance(result.get("info"), list):
                raise SearchHostException(_("CMDB 主机查询结果不完整"))
            info = result["info"]
            total = result.get("count")
            all_hosts.extend(info)
            start += len(info)
            if total is not None:
                if start >= total:
                    break
                if not info:
                    raise SearchHostException(_("CMDB 主机分页结果不完整"))
            elif len(info) < CC_HOST_QUERY_PAGE_LIMIT:
                break
    return all_hosts


def _query_hosts_by_ip_cloud(
    targets: List[Dict[str, Any]],
    bk_biz_id: int,
    cloud_id_override: Optional[int] = None,
) -> Dict[Tuple[int, str], List[Dict[str, Any]]]:
    if not targets:
        return {}
    seen_pairs = []
    for item in targets:
        bk_cloud_id = item["bk_cloud_id"] if cloud_id_override is None else cloud_id_override
        ip = _normalize_ip(item["ip"])
        seen_pairs.append((bk_cloud_id, ip))
    rules = [
        {
            "condition": "AND",
            "rules": [
                {
                    "field": "bk_cloud_id",
                    "operator": "equal",
                    "value": bk_cloud_id,
                },
                {
                    "field": get_ip_field(ip),
                    "operator": "equal",
                    "value": ip,
                },
            ],
        }
        for bk_cloud_id, ip in dict.fromkeys(seen_pairs)
    ]
    hosts = _list_biz_hosts_all(bk_biz_id=bk_biz_id, rules=rules)
    matched: Dict[Tuple[int, str], List[Dict[str, Any]]] = defaultdict(list)
    for host in hosts:
        if not host.get("bk_host_id"):
            raise CCMissingBkHostIDException()
        cloud_id = normalize_cloud_id(host["bk_cloud_id"])
        for addr in _extract_host_ips(host):
            matched[(cloud_id, addr)].append(host)
    return matched


def _query_hosts_by_ids(host_ids: List[int], bk_biz_id: int) -> Dict[int, Dict[str, Any]]:
    if not host_ids:
        return {}
    rules = [{"field": "bk_host_id", "operator": "equal", "value": host_id} for host_id in dict.fromkeys(host_ids)]
    hosts = _list_biz_hosts_all(bk_biz_id=bk_biz_id, rules=rules)
    return {host["bk_host_id"]: host for host in hosts if "bk_host_id" in host}


def normalize_cloud_id(value):
    """环境变量和部分存量配置使用十进制字符串。"""
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            raise SearchHostException(_("无效的管控区 ID")) from None
    if isinstance(value, bool) or not isinstance(value, int):
        raise SearchHostException(_("无效的管控区 ID"))
    return value


def _ip_candidates(targets, bk_biz_id):
    """按原地址查找。只有旧区完全未命中时才查新区，多候选不能触发回退。"""
    primary = _query_hosts_by_ip_cloud(targets, bk_biz_id)
    missing = [
        item
        for item in targets
        if item["bk_cloud_id"] == LEGACY_UNASSIGNED_CLOUD_ID
        and (LEGACY_UNASSIGNED_CLOUD_ID, _normalize_ip(item["ip"])) not in primary
    ]
    fallback = _query_hosts_by_ip_cloud(missing, bk_biz_id, cloud_id_override=UNASSIGNED_CLOUD_ID) if missing else {}
    for item in targets:
        norm_ip = _normalize_ip(item["ip"])
        key = (item["bk_cloud_id"], norm_ip)
        candidates = primary.get(key, [])
        if not candidates and item["bk_cloud_id"] == LEGACY_UNASSIGNED_CLOUD_ID:
            candidates = fallback.get((UNASSIGNED_CLOUD_ID, norm_ip), [])
        yield {host["bk_host_id"]: host for host in candidates}


def legacy_status_host_ids(ips, bk_biz_id):
    """只读状态匹配只纳入当前唯一的主机，缺失或歧义目标不展示历史实例。"""
    targets = [{"ip": ip, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID} for ip in ips]
    return {next(iter(matches)) for matches in _ip_candidates(targets, bk_biz_id) if len(matches) == 1}


def _resolve_hosts(
    ip_list: List[Dict[str, Any]],
    bk_biz_id: int,
    *,
    require_id: bool = False,
    require_ip: bool = False,
    resolve_current: bool = False,
) -> List[Dict[str, Any]]:
    """只修改执行副本。已绑定的未分配目标按 ID 校验，不允许查不到时改绑同 IP 主机。"""
    result = [dict(item) for item in ip_list]
    by_id, by_ip = [], []
    for item in result:
        if item.get("bk_cloud_id") is not None:
            item["bk_cloud_id"] = normalize_cloud_id(item["bk_cloud_id"])
        cloud = item.get("bk_cloud_id")
        if item.get("bk_host_id"):
            if resolve_current or require_ip or cloud in UNASSIGNED_CLOUD_IDS:
                by_id.append(item)
        elif require_id or cloud == LEGACY_UNASSIGNED_CLOUD_ID or (resolve_current and cloud == UNASSIGNED_CLOUD_ID):
            if not item.get("ip") or cloud is None:
                raise SearchHostException(_("缺少主机 ID 或 IP 和管控区"))
            by_ip.append(item)
        elif require_ip and (not item.get("ip") or cloud is None):
            raise SearchHostException(_("缺少主机 ID 或 IP 和管控区"))

    invalid = []
    if by_id:
        hosts = _query_hosts_by_ids([item["bk_host_id"] for item in by_id], bk_biz_id)
        for item in by_id:
            host = hosts.get(item["bk_host_id"])
            expected = item.get("bk_cloud_id")
            allowed = UNASSIGNED_CLOUD_IDS if expected == LEGACY_UNASSIGNED_CLOUD_ID else (expected,)
            addresses = _extract_host_ips(host) if host else []
            actual = normalize_cloud_id(host["bk_cloud_id"]) if host else None
            item_ips = [_normalize_ip(part) for part in str(item.get("ip") or "").split(",") if _normalize_ip(part)]
            if (
                not addresses
                or (expected is not None and actual not in allowed)
                or (item_ips and not all(addr in addresses for addr in item_ips))
            ):
                invalid.append(f"bk_host_id={item['bk_host_id']}")
                continue
            item["ip"] = item.get("ip") or addresses[0]
            item["bk_cloud_id"] = actual

    if by_ip:
        for item, candidates in zip(by_ip, _ip_candidates(by_ip, bk_biz_id)):
            if len(candidates) != 1:
                invalid.append(f"{item['bk_cloud_id']}:{item['ip']} ({len(candidates)})")
                continue
            host = next(iter(candidates.values()))
            item["bk_host_id"] = host["bk_host_id"]
            item["bk_cloud_id"] = normalize_cloud_id(host["bk_cloud_id"])

    if invalid:
        raise SearchHostException(_("主机缺失、身份变化或匹配不唯一: {targets}").format(targets=", ".join(invalid)))
    return result


def adapt_legacy_unassigned_hosts(
    ip_list: List[Dict[str, Any]], bk_biz_id: Optional[int] = None, *, resolve_current: bool = False
) -> List[Dict[str, Any]]:
    """解析存量未分配目标。提取鉴权还需要固定显式 -1 的主机身份。"""
    if bk_biz_id is None:
        bk_biz_id = settings.BLUEKING_BK_BIZ_ID
    return _resolve_hosts(ip_list or [], bk_biz_id, resolve_current=resolve_current)


def fill_bk_host_id(ip_list: List[Dict[str, Any]], bk_biz_id: Optional[int] = None) -> List[Dict[str, Any]]:
    if not settings.ENABLE_DHCP:
        return [dict(item) for item in ip_list]
    if bk_biz_id is None:
        bk_biz_id = settings.BLUEKING_BK_BIZ_ID
    return _resolve_hosts(ip_list, bk_biz_id, require_id=True)


def fill_ip_and_cloud_id(ip_list: List[Dict[str, Any]], bk_biz_id: Optional[int] = None) -> List[Dict[str, Any]]:
    if settings.ENABLE_DHCP:
        return [dict(item) for item in ip_list]
    if bk_biz_id is None:
        bk_biz_id = settings.BLUEKING_BK_BIZ_ID
    return _resolve_hosts(ip_list, bk_biz_id, require_ip=True)


def job_requires_host_ids(hosts):
    """JOB V3 的 ip_list 只支持非负管控区下的 IPv4，未分配区统一按主机身份下发。"""
    if settings.ENABLE_DHCP:
        return True
    for host in hosts:
        if ":" in str(host.get("ip", "")):
            return True
        if host.get("bk_cloud_id") is not None:
            cloud = normalize_cloud_id(host["bk_cloud_id"])
            if cloud < 0 or cloud == LEGACY_UNASSIGNED_CLOUD_ID:
                return True
    return False


def resolve_job_hosts(hosts, bk_biz_id):
    use_ids = job_requires_host_ids(hosts)
    resolved = _resolve_hosts(hosts, bk_biz_id, require_id=use_ids, require_ip=not settings.ENABLE_DHCP)
    # 只有 ID 的输入补齐地址后，才可能发现这批主机必须全部按 ID 下发。
    if not use_ids and job_requires_host_ids(resolved):
        missing = [host for host in resolved if not host.get("bk_host_id")]
        for host, match in zip(missing, _resolve_hosts(missing, bk_biz_id, require_id=True)):
            host.update(match)
    return resolved
