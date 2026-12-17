"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from constants.action import AssignActionType, NoiseScope

# 老执行器只认识全局 noise，且会重新读缓存匹配。eq 空集合在旧匹配器上恒假，即使同名维度存在。
# 旧刷新器直接复制数据库中的 conditions，所以保护条件要随规则落库，并保留在共享缓存里。
AI_NOISE_GUARD = {"field": "__bkmonitor_ai_noise_only__", "method": "eq", "value": [], "condition": "and"}


def encode_ai_noise_rule(rule: dict) -> dict:
    """每个 OR 分支末尾都附加一个 AND 条件。保留原条件，供新旧刷新器正常展开动态分组。"""
    # 旧表单可能合并同名条件，只剩部分分支带保护项。刷新缓存时按原条件重新生成。
    rule = decode_ai_noise_rule(rule)
    if not any(
        isinstance(action, dict)
        and action.get("action_type") == AssignActionType.NOISE
        and action.get("is_enabled")
        and action.get("noise_scopes") == [NoiseScope.AI]
        for action in rule.get("actions") or ()
    ):
        return rule

    guarded = []
    for condition in rule["conditions"]:
        if guarded and condition.get("condition") == "or":
            guarded.append(AI_NOISE_GUARD.copy())
        guarded.append(condition)
    guarded.append(AI_NOISE_GUARD.copy())
    return {**rule, "conditions": guarded}


def decode_ai_noise_rule(rule: dict) -> dict:
    """只在新端恢复业务条件。告警快照不能带保护项，否则旧端可能按相同快照直接判命中。"""
    conditions = rule.get("conditions")
    if not conditions or AI_NOISE_GUARD not in conditions:
        return rule

    restored = dict(rule)
    for key in ("conditions", "configured_conditions"):
        if key in rule:
            restored[key] = [condition for condition in rule[key] if condition != AI_NOISE_GUARD]
    # 旧 Web 回存时会重建 noise 动作并丢失方向，原保护条件仍能区分仅 AI 和旧双向规则。
    restored["actions"] = [
        {**action, "noise_scopes": [NoiseScope.AI]}
        if action.get("action_type") == AssignActionType.NOISE
        and action.get("is_enabled")
        and "noise_scopes" not in action
        else action
        for action in rule["actions"]
    ]
    return restored
