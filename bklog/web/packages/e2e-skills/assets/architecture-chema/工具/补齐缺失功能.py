#!/usr/bin/env python3
# Tencent is pleased to support the open source community by making
# 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
# Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
# 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
# License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
# ---------------------------------------------------
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
# to permit persons to whom the Software is furnished to do so, subject to the following conditions:
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of
# the Software.
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
# SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

"""根据缺失功能清单补齐说明、关系、用例与源码引用。可重复执行，已存在 ID 跳过。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = next(p for p in Path(__file__).resolve().parents if (p / "src" / "router").is_dir())

META = {
    "APP": ("模块/APP-应用入口、空间与权限.md", "流程图/APP.mmd", "模块/模块细节/APP.md", "流程图/APP-DETAIL.mmd", "DATA-SPACE", "DATA-DETAIL-APP", "/#/retrieve/:indexId?"),
    "QUERY": ("模块/QUERY-检索条件、索引与时间.md", "流程图/QUERY.mmd", "模块/模块细节/QUERY.md", "流程图/QUERY-DETAIL.mmd", "DATA-LOG", "DATA-DETAIL-QUERY", "/#/retrieve/:indexId?"),
    "SCENE": ("模块/SCENE-场景化检索.md", "流程图/SCENE.mmd", "模块/模块细节/SCENE.md", "流程图/SCENE-DETAIL.mmd", "DATA-SCENE", "DATA-DETAIL-SCENE", "/#/retrieve/:indexId?"),
    "RESULT": ("模块/RESULT-原始日志展示与交互.md", "流程图/RESULT.mmd", "模块/检索结果细节/08-滚动与状态组合.md", "流程图/RESULT-DETAIL.mmd", "DATA-LOG", "DATA-RESULT-DETAIL", "/#/retrieve/:indexId?"),
    "FIELDS": ("模块/FIELDS-字段配置与统计分析.md", "流程图/FIELDS.mmd", "模块/模块细节/FIELDS.md", "流程图/FIELDS-DETAIL.mmd", "DATA-LOG", "DATA-DETAIL-FIELDS", "检索页字段栏及配置弹窗"),
    "RELATED": ("模块/RELATED-上下文、实时日志与 WebConsole.md", "流程图/RELATED.mmd", "模块/模块细节/RELATED.md", "流程图/RELATED-DETAIL.mmd", "DATA-LOG", "DATA-DETAIL-RELATED", "单条日志操作入口及独立关联日志页"),
    "CLUSTER": ("模块/CLUSTER-日志聚类、模式与规则.md", "流程图/CLUSTER.mmd", "模块/模块细节/CLUSTER.md", "流程图/CLUSTER-DETAIL.mmd", "DATA-CLUSTER", "DATA-DETAIL-CLUSTER", "检索页 tab=clustering 和 /#/template-manage"),
    "GRAPH": ("模块/GRAPH-图表分析与趋势.md", "流程图/GRAPH.mmd", "模块/模块细节/GRAPH.md", "流程图/GRAPH-DETAIL.mmd", "DATA-LOG", "DATA-DETAIL-GRAPH", "检索页趋势及图表分析页签"),
    "FAVORITE": ("模块/FAVORITE-收藏、分组与分享.md", "流程图/FAVORITE.mmd", "模块/模块细节/FAVORITE.md", "流程图/FAVORITE-DETAIL.mmd", "DATA-LOG", "DATA-DETAIL-FAVORITE", "检索收藏栏及 /#/share/:linkId?"),
    "EXPORT": ("模块/EXPORT-日志下载与导出历史.md", "流程图/EXPORT.mmd", "模块/模块细节/EXPORT.md", "流程图/EXPORT-DETAIL.mmd", "DATA-LOG", "DATA-DETAIL-EXPORT", "检索结果下载入口"),
    "COLLECT": ("模块/COLLECT-采集接入与采集任务.md", "流程图/COLLECT.mmd", "模块/模块细节/COLLECT.md", "流程图/COLLECT-DETAIL.mmd", "DATA-RESOURCE", "DATA-DETAIL-COLLECT", "/#/manage/log-collection/collection-item/list"),
    "INDEX": ("模块/INDEX-索引集与多数据源接入.md", "流程图/INDEX.mmd", "模块/模块细节/INDEX.md", "流程图/INDEX-DETAIL.mmd", "DATA-RESOURCE", "DATA-DETAIL-INDEX", "采集/计算平台/第三方 ES 的索引集列表、创建和详情"),
    "CLEAN": ("模块/CLEAN-清洗、模板与 Grok.md", "流程图/CLEAN.mmd", "模块/模块细节/CLEAN.md", "流程图/CLEAN-DETAIL.mmd", "DATA-CLEAN", "DATA-DETAIL-CLEAN", "/#/manage/clean-list/list、clean-templates/list、grok-manage"),
    "MASK": ("模块/MASK-脱敏规则与索引应用.md", "流程图/MASK.mmd", "模块/模块细节/MASK.md", "流程图/MASK-DETAIL.mmd", "DATA-CLEAN", "DATA-DETAIL-MASK", "/#/manage/log-desensitize/list 及索引/采集脱敏配置"),
    "ARCHIVE": ("模块/ARCHIVE-归档仓库、归档与回溯.md", "流程图/ARCHIVE.mmd", "模块/模块细节/ARCHIVE.md", "流程图/ARCHIVE-DETAIL.mmd", "DATA-RESOURCE", "DATA-DETAIL-ARCHIVE", "/#/manage/archive-repository、archive-list、archive-restore"),
    "EXTRACT": ("模块/EXTRACT-日志提取配置、任务与链路.md", "流程图/EXTRACT.mmd", "模块/模块细节/EXTRACT.md", "流程图/EXTRACT-DETAIL.mmd", "DATA-RESOURCE", "DATA-DETAIL-EXTRACT", "/#/manage/manage-log-extract、log-extract-task、extract-link-manage/list"),
    "SOURCE": ("模块/SOURCE-ES-Doris 集群与采集链路.md", "流程图/SOURCE.mmd", "模块/模块细节/SOURCE.md", "流程图/SOURCE-DETAIL.mmd", "DATA-RESOURCE", "DATA-DETAIL-SOURCE", "/#/manage/es-cluster-manage、manage-data-link-conf"),
    "CLIENT": ("模块/CLIENT-客户端日志采集与检索.md", "流程图/CLIENT.mmd", "模块/模块细节/CLIENT.md", "流程图/CLIENT-DETAIL.mmd", "DATA-RESOURCE", "DATA-DETAIL-CLIENT", "/#/manage/tgpa-task/list、/#/client-log-search"),
    "AUTH": ("模块/AUTH-外部授权与审批.md", "流程图/AUTH.mmd", "模块/模块细节/AUTH.md", "流程图/AUTH-DETAIL.mmd", "DATA-SPACE", "DATA-DETAIL-AUTH", "/#/external-auth/:activeNav?"),
    "REPORT": ("模块/REPORT-订阅管理与聚类订阅.md", "流程图/REPORT.mmd", "模块/模块细节/REPORT.md", "流程图/REPORT-DETAIL.mmd", "DATA-RESOURCE", "DATA-DETAIL-REPORT", "/#/manage/report-manage 及聚类订阅入口"),
    "INTEGRATION": ("模块/INTEGRATION-AI、监控集成与追踪接入.md", "流程图/INTEGRATION.mmd", "模块/模块细节/INTEGRATION.md", "流程图/INTEGRATION-DETAIL.mmd", "DATA-LOG", "DATA-DETAIL-INTEGRATION", "AI 助手、APM/Trace 日志嵌入及追踪接入路由"),
}

RESULT_DOC = {
    "LOG-RESULT-D-08-04": ("模块/检索结果细节/08-滚动与状态组合.md", "测试用例/检索结果细节/08-滚动与状态组合.md"),
    "LOG-RESULT-D-02-10": ("模块/检索结果细节/02-显示开关.md", "测试用例/检索结果细节/02-显示开关.md"),
    "LOG-RESULT-D-03-10": ("模块/检索结果细节/03-JSON解析.md", "测试用例/检索结果细节/03-JSON解析.md"),
}

# overview: id, module, title, pri, path, symbol, entry, flow, ok, bad_step, bad_ok
OVS = [
    ("LOG-COLLECT-008", "COLLECT", "添加已有采集项", "P1",
     "src/views/manage-v2/log-collection/components/list-main/add-existing-collect-dialog.tsx", "handleConfirm",
     "/#/manage/log-collection/collection-item/list",
     "选中具体分组后打开添加已有采集项，同一次操作既新增又移除采集项",
     "确认后并行提交新增和移除，列表只反映本次变更，未变更直接关闭",
     "未选分组、隐藏停用项后只剩不可选项，或请求失败",
     "无有效变更不发请求；停用项按排除规则不可选；失败不改已有关联"),
    ("LOG-COLLECT-009", "COLLECT", "采集项详情", "P1",
     "src/views/manage/manage-access/log-collection/collection-item/manage-collection/index.vue", "dynamicComponent",
     "/#/manage/log-collection/collection-item/manage/:collectorId",
     "从列表查看进入详情，切换基础信息、采集状态、数据存储、字段信息",
     "各 Tab 绑定同一 collectorId，内容来自 collect/details 且互不串数据",
     "无查看权限或未完成采集无 table_id",
     "无权限进入申请页；未完成采集被拦截到编辑而不是空详情"),
    ("LOG-CLEAN-007", "CLEAN", "独立清洗列表", "P1",
     "src/views/manage/log-clean/clean-manage/list.vue", "requestData",
     "/#/manage/clean-list/list",
     "在独立清洗列表查询、分页，并从列表新建、编辑、删除",
     "查询参数与页码进入 clean/cleanList；新建/编辑跳对应路由；删除确认后调 deleteParsing",
     "查询失败、删除取消或删除接口失败",
     "失败展示 500 空态且不等于空列表；取消无请求；失败保留原行"),
    ("LOG-FIELDS-005", "FIELDS", "字段模板导出", "P1",
     "src/views/retrieve-v2/result-comp/update/fields-setting.vue", "handleFieldConfigExport",
     "检索页字段模板管理配置",
     "将当前字段模板导出为 JSON",
     "导出内容保留 name、display_fields、sort_list 及索引身份，文件名前缀 log-field-",
     "非模板模式或无选中模板",
     "列表模式不出现导出；无选中项不生成空文件"),
    ("LOG-FIELDS-006", "FIELDS", "字段配置导入", "P1",
     "src/views/retrieve-v2/result-comp/update/fields-setting.vue", "handleFieldConfigImport",
     "检索页字段模板管理配置",
     "导入字段模板 JSON 并创建/更新配置",
     "合法 JSON 创建新模板；失败后通过重载保留原配置",
     "非法 JSON、缺字段或接口失败",
     "解析失败提示正确 JSON；结构异常不覆盖本地原配置"),
    ("LOG-QUERY-007", "QUERY", "自动刷新", "P0",
     "src/views/retrieve-v2/sub-bar/auto-refresh-new.tsx", "createRefreshTimerTask",
     "/#/retrieve/:indexId?",
     "切换刷新周期，观察相对时间推进和定时重新查询",
     "周期按毫秒建定时器；每次用当前相对时间重算 start/end 并触发 AUTO_REFRESH",
     "关闭刷新、切换周期或离开页面",
     "off 清除定时器；切换周期只保留新周期；离页不残留旧定时器"),
    ("LOG-QUERY-008", "QUERY", "检索更多菜单采集详情", "P1",
     "src/views/retrieve-v2/sub-bar/more-setting.vue", "setShowLiList",
     "/#/retrieve/:indexId?",
     "在外部版、场景模式、联合检索和新旧日志管理下检查更多>采集详情",
     "外部/场景/联合不显示更多；显示时按索引来源带 collectorId/typeKey/indexSetId 跳转",
     "无采集来源或开关关闭",
     "无采集来源不出现采集详情；参数不串到错误管理页"),
    ("LOG-QUERY-009", "QUERY", "旧版检索页面", "P1",
     "src/views/retrieve/container.tsx", "initIframe",
     "/#/retrieve/:indexId?",
     "点击回到旧版后检查加载、空间同步、导出和切回新版",
     "iframe 加载旧应用；空间和路由通过 postMessage 同步；导出由父页触发；切回写 v3 并 reload",
     "资源校验失败或 iframe 报错",
     "失败展示错误而不是空白成功；切回新版不残留 v1 状态"),
    ("LOG-INDEX-005", "INDEX", "索引快捷配置", "P1",
     "src/global/field-setting.vue", "fastUpdateCollection",
     "/#/retrieve/:indexId?",
     "从检索页打开索引快捷配置，编辑后保存",
     "侧栏回显当前采集/字段并提交 fastUpdateCollection，保存后检索仍用同一索引",
     "保存失败或关闭未保存",
     "失败不改线上配置；取消不提交"),
    ("LOG-INDEX-006", "INDEX", "索引基础信息", "P1",
     "src/views/manage/manage-access/components/index-set/manage/basic-info.vue", "fetchRecords",
     "索引集详情基础信息",
     "查看操作记录、审计信息和健康状态",
     "操作记录按 index_set 分页；健康状态用 healthMap 展示 green/yellow/red",
     "记录接口失败或无记录",
     "失败不把空表当成无审计能力；空记录与请求失败可区分"),
    ("LOG-INDEX-007", "INDEX", "物理索引", "P1",
     "src/views/manage/manage-access/components/index-set/manage/basic-info.vue", "removeIndex",
     "索引集详情基础信息",
     "查看物理索引分页，并在可删时删除",
     "指标分页只影响当前页；仅剩一条时删除禁用",
     "删除最后一条或删除失败",
     "最后一条删除按钮禁用；失败保留原列表"),
    ("LOG-APP-007", "APP", "页面头部导航", "P1",
     "src/global/head-navi/index.tsx", "dropdownHelpTriggerHandler",
     "/#/retrieve/:indexId?",
     "打开用户菜单和产品文档、版本日志、问题反馈",
     "用户菜单展示当前身份；帮助项打开对应文档/版本/反馈，不改变当前业务空间",
     "帮助资源不可用或未登录",
     "失败有明确反馈；不因此切换空间或清空检索"),
    ("LOG-APP-008", "APP", "全局公告", "P1",
     "src/app.tsx", "showAlertChange",
     "/#/retrieve/:indexId?",
     "展示公告并观察高度变化后的顶栏和弹层偏移",
     "公告显隐写入 showAlert 并测量高度，顶栏/全局设置随之偏移",
     "公告关闭或高度为 0",
     "关闭后布局恢复，不残留空白占位"),
    ("LOG-FAVORITE-005", "FAVORITE", "收藏栏", "P1",
     "src/views/retrieve-v3/favorite/components/drag-container/drag-container.tsx", "dragMoving",
     "/#/retrieve/:indexId?",
     "显示/隐藏收藏栏、调整宽度并刷新页面",
     "宽度限制在 160–400；拖到最小隐藏；isAutoShowCollect 持久化",
     "刷新或切空间后检查恢复",
     "持久化只作用于收藏栏布局，不改查询条件"),
    ("LOG-AUTH-004", "AUTH", "授权人变更", "P0",
     "src/views/authorization/authorization-list.tsx", "createOrUpdateAuthUser",
     "/#/external-auth/:activeNav?",
     "变更授权人，核对角色限制、空间身份和维护人提交",
     "提交 maintainer 与当前空间身份一致，角色限制阻止非法账号",
     "空维护人或无权限角色",
     "校验阻止提交；失败不覆盖原维护人"),
    ("LOG-INTEGRATION-005", "INTEGRATION", "告警查看", "P1",
     "src/views/retrieve-v2/sub-bar/warning-setting.vue", "handleViewLogInfo",
     "/#/retrieve/:indexId?",
     "打开告警策略列表并从告警进入对应日志",
     "策略列表与当前索引相关；查看日志回填 getLogRelatedInfo 条件",
     "无策略或回填失败",
     "空列表不等于请求失败；失败不覆盖当前检索条件"),
]

# atomic: id, module, title, refines, pri, path, symbol, entry, behavior, n_setup, n_steps, n_ok, e_setup, e_steps, e_ok
ATS = [
    ("LOG-COLLECT-D-016", "COLLECT", "段日志多行规则校验与保存", "LOG-COLLECT-002", "P1",
     "src/views/manage-v2/log-collection/components/business-comp/step2/line-rule-config.tsx", "validate",
     "/#/manage/log-collection/collection-item/add",
     "段日志校验 multiline_pattern/max_lines/timeout，失败阻断保存；非段日志会剔除这些字段",
     "新建段日志采集并填写多行规则", ["填写 pattern、行数、超时后保存", "再切到非段日志保存一次"],
     ["段日志保存带多行字段", "非段日志请求不含 multiline_*"],
     "必填为空", ["清空 pattern 后保存"], ["校验阻断，不发 addCollection"]),
    ("LOG-COLLECT-D-017", "COLLECT", "附加标签有效性", "LOG-COLLECT-002", "P1",
     "src/views/manage-v2/log-collection/components/business-comp/step2/container-collection/append-log-tags.tsx", "validateLabels",
     "/#/manage/log-collection/collection-item/add",
     "Key 存在时 Value 不能为空，失败 emit validate-error",
     "容器采集填写完整标签", ["成对填写 Key/Value 后保存"], ["extra_labels 成对提交"],
     "只填 Key", ["Value 留空后保存"], ["validate-error 阻断，不提交空值标签"]),
    ("LOG-COLLECT-D-018", "COLLECT", "分组新建重命名删除与地址联动", "LOG-COLLECT-001", "P1",
     "src/views/manage-v2/log-collection/components/list-main/left-list.tsx", "handleItem",
     "/#/manage/log-collection/collection-item/list",
     "点击分组写 query.indexSetId；新建/重命名调 add/updateIndexGroup；删除后回全部",
     "新建分组并点击", ["新建后从 URL 恢复", "重命名后再删除"],
     ["URL 含 indexSetId", "删除后回到全部采集项"],
     "名称为空或超 50 字", ["提交非法名称"], ["校验阻止，不改现有分组"]),
    ("LOG-COLLECT-D-019", "COLLECT", "已有采集项新增移除与停用过滤", "LOG-COLLECT-008", "P0",
     "src/views/manage-v2/log-collection/components/list-main/add-existing-collect-dialog.tsx", "handleConfirm",
     "/#/manage/log-collection/collection-item/list",
     "左右栏在 added/existing/removed 间切换；隐藏停用传 exclude_not_data",
     "选中分组后同时新增和移除", ["勾选隐藏停用", "确认提交"],
     ["停用项不在可选", "新增和移除并行提交"],
     "无变更确认或接口失败", ["不改选择直接确认", "再模拟失败"],
     ["无变更不请求", "失败保持原关联"]),
    ("LOG-COLLECT-D-020", "COLLECT", "列表标签用量排序列设置列宽与来源筛选", "LOG-COLLECT-001", "P1",
     "src/views/manage-v2/log-collection/components/list-main/table-list/table-list-v2.tsx", "handleTagSubmit",
     "/#/manage/log-collection/collection-item/list",
     "标签写入 tags 条件；用量排序需确认；列设置/列宽写入 BKLOG_COLLECT_TABLE_SETTING",
     "编辑标签、按用量排序、改列和列宽、筛来源", ["逐项操作后刷新"],
     ["条件、排序、列配置刷新后仍在"],
     "terminated 行加标签或取消用量排序", ["对停用项加标签", "取消用量确认"],
     ["停用项禁止加标签", "取消不改排序"]),
    ("LOG-COLLECT-D-021", "COLLECT", "详情页签按 type 切换", "LOG-COLLECT-009", "P1",
     "src/views/manage/manage-access/log-collection/collection-item/manage-collection/index.vue", "dynamicComponent",
     "/#/manage/log-collection/collection-item/manage/:collectorId",
     "panels 按 typeKey 生成，activePanel 由 query.type 控制",
     "打开详情并切换四个主 Tab", ["核对 collector-data 与 URL type"],
     ["各 Tab 同一 collectorId", "刷新后停在当前 type"],
     "无权限", ["无查看权限打开详情"], ["进入申请页而不是空 Tab"]),
    ("LOG-CLIENT-D-009", "CLIENT", "采集任务侧栏查看与克隆", "LOG-CLIENT-001", "P1",
     "src/views/manage-v2/client-log/collection-slider/index.tsx", "getTitleByOperateType",
     "/#/manage/tgpa-task/list?tab=collect",
     "create/clone/view 打开同一侧栏；clone 回填 logData；view 直接关，create/clone 未保存需确认",
     "查看后再克隆", ["核对标题和回填", "关闭 view 与 clone"],
     ["clone 标题为克隆采集且不改源任务", "view 关闭无确认"],
     "clone 有未保存修改", ["改表单后关闭"], ["InfoBox 确认后才丢草稿"]),
    ("LOG-CLIENT-D-010", "CLIENT", "上传结果状态重试与跳转检索", "LOG-CLIENT-002", "P1",
     "src/views/manage-v2/client-log/user-report/index.tsx", "handleUploadRetry",
     "/#/manage/tgpa-task/list?tab=report",
     "批量上传标 RUNNING；失败可重试；成功跳 retrieve 而非 client-log-search",
     "上传两条其中一条失败", ["失败重试", "成功去首页查询"],
     ["重试用同一 uploadData", "跳转 retrieve 带 indexId"],
     "无 record_id 或关闭弹窗", ["制造失败并关闭"],
     ["标 FAILED", "关闭取消陈旧响应"]),
    ("LOG-CLIENT-D-011", "CLIENT", "详情过滤高亮与下载错误", "LOG-CLIENT-003", "P1",
     "src/views/client-log-search/log-detail-panel/toolbar/index.tsx", "handleFilterType",
     "/#/client-log-search",
     "包含/不包含多词过滤；高亮最多 5 词并转义特殊字符；非 zip 下载读 JSON 错误",
     "输入多词和特殊字符", ["切换包含/不包含", "下载正常文件"],
     ["过滤与高亮分离", "特殊字符被转义不高亮错位"],
     "超过 5 个高亮或下载 code!=0", ["加第 6 个高亮", "下载错误 blob"],
     ["超出上限被拒绝", "展示后端 message 或文件不存在"]),
    ("LOG-SOURCE-D-013", "SOURCE", "数据链路空间切换回写", "LOG-SOURCE-003", "P1",
     "src/views/manage/manage-data-link/manage-data-link-conf/config-dialog.vue", "handleSelectSpaceChange",
     "/#/manage/manage-data-link-conf",
     "切换空间只回写 bk_biz_id；集群列表为页面级一次加载，无级联重载",
     "编辑链路并改业务空间后提交", ["核对 bk_biz_id"],
     ["提交空间与所选一致"],
     "打开后改空间再取消", ["取消关闭"], ["不写回列表原值以外的空间"]),
    ("LOG-SOURCE-D-014", "SOURCE", "保留天数与冷热配置重置", "LOG-SOURCE-001", "P1",
     "src/views/manage-v2/es-cluster/cluster-manage/es-slider.tsx", "daySelectAddToDisable",
     "/#/manage/es-cluster-manage",
     "默认天数不能大于最大天数；关闭冷热剥离 hot/warm 字段；关闭侧栏重置表单",
     "设置合法保留天数和冷热后保存", ["再关闭冷热保存"],
     ["默认<=最大", "关闭后请求不含冷热字段"],
     "默认大于最大或未填负责人", ["提交非法组合"], ["isRulesCheckSubmit 阻断"]),
    ("LOG-SOURCE-D-015", "SOURCE", "接入指引企微群与未保存离开", "LOG-SOURCE-001", "P1",
     "src/views/manage-v2/es-cluster/cluster-manage/intro-panel.tsx", "handleCreateAGroup",
     "/#/manage/es-cluster-manage",
     "一键拉群调 createWeWork；负责人合并不可删基础成员；未保存关闭需确认",
     "打开指引拉群并改负责人", ["提交成功/失败各一次"],
     ["成功关闭对话框", "基础负责人不可删"],
     "侧栏有未保存内容时关闭", ["改表单后关侧栏"], ["InfoBox 确认后才丢失"]),
    ("LOG-CLEAN-D-015", "CLEAN", "独立清洗列表查询分页与删除", "LOG-CLEAN-007", "P0",
     "src/views/manage/log-clean/clean-manage/list.vue", "requestData",
     "/#/manage/clean-list/list",
     "requestData 带 page/pagesize；operateHandler 分流编辑/删除",
     "筛选后翻页再删除一条测试清洗", ["核对请求", "确认删除"],
     ["页码与筛选同时生效", "删除后列表刷新"],
     "查询 500 或取消删除", ["注入失败", "取消确认"],
     ["emptyType=500", "取消无 deleteParsing"]),
    ("LOG-CLEAN-D-016", "CLEAN", "模板全部同步范围与导出失败", "LOG-CLEAN-004", "P1",
     "src/views/manage-v2/log-clean/clean-template/sync-slider.tsx", "summaryList",
     "/#/manage/clean-templates/list",
     "同步前展示采集项/索引集范围，同步后展示成功失败数；导出失败静默",
     "对 DRAFT 且有关联的模板同步", ["核对同步前范围", "再导出成功模板"],
     ["本次同步对象=全部关联采集项", "导出含 etl_fields"],
     "无关联或导出 res.result=false", ["打开不可同步项", "导出失败"],
     ["canSync 为假", "失败无成功文件且原模板不变"]),
    ("LOG-CLEAN-D-017", "CLEAN", "Grok 联想键盘选择与关闭清理", "LOG-CLEAN-005", "P1",
     "src/views/manage-v2/grok-manage/components/grok-input.tsx", "handleGrokSelect",
     "/#/manage/grok-manage",
     "光标在 %{} 出候选；搜索分页；键盘选择替换；关闭清 currentKeyword",
     "输入 grok 变量并搜索", ["键盘选择一项", "关闭弹层再打开"],
     ["选中值写回文档", "再打开时按新关键字重载"],
     "Esc 关闭", ["打开候选后 Esc"], ["currentGrokRange/currentKeyword 被清理"]),
    ("LOG-MASK-D-008", "MASK", "已应用规则同步与停用删除保护", "LOG-MASK-002", "P0",
     "src/components/log-masking/masking-setting.tsx", "handleStopOrDeleteRule",
     "/#/manage/log-desensitize/list",
     "accessNum>0 时停用/删除先确认；字段配置用 handleAllSync 合并 new_rule",
     "对已应用规则点同步后再停用", ["同步变更", "确认停用"],
     ["new_rule 写回并预览", "停用后列表刷新"],
     "已应用规则直接删除", ["不确认关闭", "再确认删除"],
     ["取消无请求", "确认后才 deleteRule"]),
    ("LOG-MASK-D-009", "MASK", "字段固定刷新失焦预览与新建规则", "LOG-MASK-003", "P1",
     "src/components/log-masking/masking-field-input.tsx", "handleRefreshConfigStr",
     "采集/索引脱敏配置",
     "内置字段固定分组；挂载自动拉采样；失焦才预览；可新建规则",
     "打开配置后手动刷新并失焦", ["再从入口新建规则"],
     ["自动采样与手动刷新可区分", "失焦触发 matchMaskingRule"],
     "采样失败", ["刷新返回空"], ["预览不把空采样当成功配置"]),
    ("LOG-FIELDS-D-009", "FIELDS", "模板导出保留显示字段和排序", "LOG-FIELDS-005", "P1",
     "src/views/retrieve-v2/result-comp/update/fields-setting.vue", "handleFieldConfigExport",
     "检索页字段模板管理配置",
     "纯前端导出 name/sort_list/display_fields/index 身份",
     "调整显示字段和排序后导出", ["打开 JSON"],
     ["display_fields 与 sort_list 与当前模板一致"],
     "未选模板导出", ["不选中直接导出"], ["不生成空或错误文件"]),
    ("LOG-FIELDS-D-010", "FIELDS", "导入失败保留原配置", "LOG-FIELDS-006", "P0",
     "src/views/retrieve-v2/result-comp/update/fields-setting.vue", "handleFieldConfigImport",
     "检索页字段模板管理配置",
     "JSON.parse 失败提示；结构错误靠 API 失败后 initRequestConfigListShow 回滚",
     "导入合法模板", ["核对新模板出现"],
     ["导入成功提示并出现新配置"],
     "导入非法 JSON 和缺字段文件", ["两次失败后看原列表"],
     ["提示正确 JSON", "原配置仍在"]),
    ("LOG-FIELDS-D-011", "FIELDS", "字段统计查看全部与全量下载", "LOG-FIELDS-003", "P1",
     "src/views/retrieve-v2/field-filter-comp/field-item.tsx", "downloadFieldStatistics",
     "检索页字段过滤",
     "查看全部打开侧栏；下载 limit=distinct_count 且走 fetch_value_list",
     "打开某字段查看全部并下载", ["核对请求范围"],
     ["limit 为全量去重数", "成功下载 CSV"],
     "非 string 响应", ["注入错误响应"], ["提示下载失败，不生成坏文件"]),
    ("LOG-FIELDS-D-012", "FIELDS", "字段设置入口显示状态", "LOG-FIELDS-001", "P1",
     "src/views/retrieve-v2/field-filter-comp/update/field-setting.vue", "isFieldSettingShow",
     "检索页字段栏",
     "联合/外部/场景隐藏别名或整块设置；模板入口才有导入导出",
     "在单索引、联合、场景分别打开设置", ["核对菜单"],
     ["仅单索引显示别名", "模板入口才有导出"],
     "联合检索打开齿轮", ["查看设置区"], ["整块设置按 v-show 隐藏"]),
    ("LOG-QUERY-D-011", "QUERY", "刷新周期相对时间与定时重查", "LOG-QUERY-007", "P0",
     "src/views/retrieve-v2/sub-bar/auto-refresh-new.tsx", "createRefreshTimerTask",
     "/#/retrieve/:indexId?",
     "周期切换重建定时器；handleRefresh 推进相对时间并 fire AUTO_REFRESH",
     "选 10s 后等一次刷新", ["核对 start/end 变化和查询"],
     ["相对时间窗口前进", "结果与趋势一起刷新"],
     "切到 off 或离页", ["关闭刷新"], ["不再发 AUTO_REFRESH"]),
    ("LOG-QUERY-D-012", "QUERY", "索引切换默认条件与旧条件清理", "LOG-QUERY-001", "P0",
     "src/views/retrieve-v2/sub-bar/index.vue", "handleIndexSetSelected",
     "/#/retrieve/:indexId?",
     "无 URL 索引时优先有权限且非无数据标签；切换可套用索引默认 query/addition 并清旧结果",
     "从索引 A 有条件切到仅 1 个且带默认条件的 B", ["核对请求"],
     ["旧 keyword/addition 被清理或按默认替换", "结果重置后再查"],
     "切到无数据或无权限索引", ["选择被拦截或提示"], ["不带着 A 的条件查 B"]),
    ("LOG-QUERY-D-013", "QUERY", "检索语句联想键盘与语法帮助", "LOG-QUERY-003", "P1",
     "src/views/retrieve-v2/search-bar/sql-mode/sql-query-options.vue", "handleKeydown",
     "/#/retrieve/:indexId?",
     "字段/运算符/值联想；上下键加回车选择；语法帮助打开 query_string 文档",
     "输入字段前缀并用键盘选择", ["再打开语法帮助"],
     ["选中项写入语句", "帮助打开文档页"],
     "关闭联想后按回车", ["确认不再误选旧候选"], ["回车触发查询而不是旧选项"]),
    ("LOG-QUERY-D-014", "QUERY", "索引集多条件搜索标签过滤与组合收藏", "LOG-QUERY-001", "P1",
     "src/views/retrieve-v2/components/index-set-choice/index-set-list.tsx", "matchSearchKeyword",
     "/#/retrieve/:indexId?",
     "按 name/id/业务/采集/结果表搜索；可隐藏无数据标签；联合组合可收藏",
     "搜索关键字并隐藏无数据", ["联合选两个后收藏组合"],
     ["无数据项被过滤", "组合收藏调用 unionCreateFavorite"],
     "空搜索或收藏失败", ["清空关键字", "注入失败"],
     ["恢复完整列表", "失败不产生假收藏"]),
    ("LOG-QUERY-D-015", "QUERY", "查询历史搜索与创建收藏", "LOG-QUERY-006", "P1",
     "src/views/retrieve-v2/sub-bar/query-history.vue", "filterHistoryRecords",
     "/#/retrieve/:indexId?",
     "本地过滤 query_string；每条历史可 BookmarkPop 建收藏",
     "执行两条历史后搜索其中一条并收藏", ["点击历史恢复"],
     ["过滤只留匹配项", "收藏字段与该历史一致"],
     "无匹配关键字", ["输入不存在语句"], ["空列表不等于历史接口失败"]),
    ("LOG-QUERY-D-016", "QUERY", "时间时区变化后刷新字段", "LOG-QUERY-004", "P1",
     "src/views/retrieve-v2/sub-bar/time-setting.vue", "handleTimeRangeChange",
     "/#/retrieve/:indexId?",
     "时间变更始终重拉字段再查询；时区在场景空筛选时 skip",
     "改绝对时间后再改时区", ["核对字段与查询顺序"],
     ["先 requestIndexSetFieldInfo 再查询"],
     "场景空筛选改时区", ["确认 skip 条件"], ["不误发空场景查询"]),
    ("LOG-QUERY-D-017", "QUERY", "更多菜单采集详情显示与跳转", "LOG-QUERY-008", "P1",
     "src/views/retrieve-v2/sub-bar/more-setting.vue", "setShowLiList",
     "/#/retrieve/:indexId?",
     "外部/场景/联合隐藏更多；V2 管理跳 manage-collection 带 collectorId/typeKey",
     "普通采集索引打开采集详情", ["核对新窗口参数"],
     ["参数含 collectorId 与 typeKey"],
     "联合或场景模式", ["查看更多按钮"], ["入口不出现"]),
    ("LOG-QUERY-D-018", "QUERY", "临时分享时间有效期与失败反馈", "LOG-QUERY-006", "P1",
     "src/views/retrieve-v2/sub-bar/share-link.tsx", "handleShareLinkClick",
     "/#/retrieve/:indexId?",
     "静态写时间戳，动态保留相对串；有效期<=90 天；成功复制 /#/share/token",
     "分别用静态/动态时间创建分享", ["复制链接"],
     ["请求带 expire_time/period", "成功复制短链"],
     "有效期>90 天或创建失败", ["提交非法有效期", "注入失败"],
     ["提示格式/上限", "失败不产生可打开假链接"]),
    ("LOG-QUERY-D-019", "QUERY", "旧版加载导出与切回新版", "LOG-QUERY-009", "P1",
     "src/views/retrieve/container.tsx", "initIframe",
     "/#/retrieve/:indexId?",
     "initIframe 加载旧包；validateResources 失败展示错误；导出走父页；切回写 v3",
     "切到旧版后改空间并导出", ["再切回新版"],
     ["iframe 同步空间", "父页触发下载", "新版 retrieve_version=v3"],
     "资源校验失败", ["观察错误态"], ["不是空白成功页"]),
    ("LOG-GRAPH-D-008", "GRAPH", "SQL 停止格式化与全屏预览", "LOG-GRAPH-002", "P1",
     "src/views/retrieve-v2/search-result-panel/graph-analysis/sql-editor/index.tsx", "handleStopBtnClick",
     "/#/retrieve/:indexId?tab=graph_analysis",
     "停止走 AbortController；格式化用 sql-formatter；全屏用 screenfull",
     "发起查询后停止，再格式化和全屏", ["核对请求中止和预览条"],
     ["停止后不再渲染旧结果", "格式化不改语义"],
     "停止后结果先返回", ["确认旧响应丢弃"], ["不覆盖已停止状态"]),
    ("LOG-GRAPH-D-009", "GRAPH", "图表表格搜索分页与字段标签", "LOG-GRAPH-002", "P1",
     "src/views/retrieve-v2/search-result-panel/graph-analysis/chart/index.tsx", "filterTableData",
     "/#/retrieve/:indexId?tab=graph_analysis",
     "表格本地正则搜索加分页；隐藏字段控制列",
     "查询出多页后搜索并改隐藏字段", ["翻页"],
     ["搜索只过滤当前结果", "隐藏列不再出现"],
     "无匹配搜索", ["输入不存在值"], ["空表不等于查询失败"]),
    ("LOG-SCENE-D-009", "SCENE", "场景字段联想与过滤标签折叠", "LOG-SCENE-002", "P1",
     "src/views/retrieve-v3/search-bar/scene-filter/filter-panel.tsx", "fetchFieldCandidates",
     "/#/retrieve/:indexId?",
     "字段候选防抖请求 listSceneFieldCandidates；标签按宽度折叠 +N",
     "输入字段值并缩小容器", ["观察联想和 +N"],
     ["候选来自场景接口", "溢出显示 hiddenCount"],
     "快速改输入取消旧请求", ["连打造成竞态"], ["只展示最后一次候选"]),
    ("LOG-INTEGRATION-D-009", "INTEGRATION", "AI 输入框自适应高度", "LOG-INTEGRATION-001", "P2",
     "src/views/retrieve-v3/search-bar/ai-mode/index.tsx", "adjustTextareaHeight",
     "/#/retrieve/:indexId?",
     "按 scrollHeight 调整，最小 24px，并同步搜索栏高度",
     "输入多行 AI 文本", ["观察高度和助手位置"],
     ["高度随内容增长且不遮挡结果"],
     "清空文本", ["回到最小高度"], ["不残留大空白"]),
    ("LOG-INTEGRATION-D-010", "INTEGRATION", "告警策略列表与查看日志", "LOG-INTEGRATION-005", "P1",
     "src/views/retrieve-v2/sub-bar/warning-setting.vue", "handleViewLogInfo",
     "/#/retrieve/:indexId?",
     "告警/策略双 Tab；查看日志回填关联条件",
     "打开策略列表并查看一条告警日志", ["核对检索条件"],
     ["回填字段属于该告警", "索引不串"],
     "回填失败", ["注入失败"], ["保留原检索条件"]),
    ("LOG-RESULT-D-08-04", "RESULT", "无索引无权限结果状态", "LOG-RESULT-001", "P0",
     "src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx", "exceptionType",
     "/#/retrieve/:indexId?",
     "无索引显示新建引导；无权限走申请；查询异常分 index-set-not-found/field-not-found/empty",
     "分别进入无索引、无权限、查询空", ["核对可执行操作"],
     ["无索引可新建", "无权限可申请", "空结果可改语句"],
     "有索引但无查询权限", ["确认不能把无权限当无索引"], ["申请入口可用"]),
    ("LOG-RESULT-D-02-10", "RESULT", "联合检索表头字段差异", "LOG-RESULT-002", "P1",
     "src/views/retrieve-v2/search-result-panel/log-result/use-render-header.ts", "isDifferentFields",
     "/#/retrieve/:indexId?",
     "字段 index_set_ids 与联合列表不一致且非 union-source 时标记缺失来源",
     "选两个字段不完全相同的索引联合查询", ["看表头 tooltip"],
     ["缺失字段提示来源索引名"],
     "字段完全一致", ["表头无 lack-index-filed"], ["不误报差异"]),
    ("LOG-RESULT-D-03-10", "RESULT", "JSON 大对象分批渲染与降级", "LOG-RESULT-002", "P1",
     "src/global/json-view/index.ts", "scheduleRender",
     "/#/retrieve/:indexId?",
     "子节点超 500 显示展开更多；renderTaskId 取消旧任务；用 setTimeout(0) 时间片，不用 requestIdleCallback",
     "打开超 500 顶层字段的 JSON", ["点加载更多", "再换一行"],
     ["先渲染限额", "换行后旧任务不回写"],
     "无 requestIdleCallback 环境", ["确认仍异步渲染"], ["不阻塞页面"]),
    ("LOG-RELATED-D-009", "RELATED", "包含不包含多词高亮与命中导航", "LOG-RELATED-001", "P1",
     "src/views/retrieve-v3/search-result/original-log/components/data-filter/index.tsx", "handleFilterType",
     "上下文/实时日志",
     "包含/不包含多词；高亮最多 5 词并转义；HighlightControl 上下跳转",
     "输入多词和特殊字符", ["切换包含/不包含", "使用命中导航"],
     ["过滤与高亮分离", "导航只走 light 节点"],
     "第 6 个高亮词", ["添加失败或被忽略"], ["不超过 5 个高亮"]),
    ("LOG-CLUSTER-D-012", "CLUSTER", "聚类分组平铺筛选排序与下载", "LOG-CLUSTER-003", "P1",
     "src/views/retrieve-v3/search-result/log-clustering/log-table/index.tsx", "handleDisplayTypeChange",
     "/#/retrieve/:indexId?tab=clustering",
     "group/flatten 切换；表头筛选排序；下载按当前 displayMode 导 CSV",
     "分组切平铺后筛选排序并下载", ["打开 CSV"],
     ["导出结构与当前展示一致"],
     "空结果下载", ["确认空文件或禁用"], ["不导出旧查询数据"]),
    ("LOG-CLUSTER-D-013", "CLUSTER", "首次开启字段过滤预览与提交", "LOG-CLUSTER-001", "P0",
     "src/views/retrieve-v3/search-result/log-clustering/quick-open-cluster/cluster-access/index.tsx", "handleConfirmSubmit",
     "/#/retrieve/:indexId?tab=clustering",
     "须预览成功、配置未变且预览非空才提交 createClusteringConfig",
     "选字段并成功预览后提交", ["核对请求"],
     ["clustering_fields 与 filter_rules 与预览一致"],
     "未预览或预览为空", ["直接提交"], ["按钮不可用或被拦截"]),
    ("LOG-CLUSTER-D-014", "CLUSTER", "规则占位符预览与其他索引集去重", "LOG-CLUSTER-005", "P1",
     "src/components/import-from-other-index-set/index.tsx", "mergeAndDeduplicate",
     "聚类配置侧栏",
     "debug 预览占位符；从其他索引集 replace 或合并去重",
     "预览正则后再从其他索引集合并", ["核对去重"],
     ["占位符高亮来自 debug", "重复规则只保留一份"],
     "replace 导入", ["确认覆盖本地规则"], ["不是静默追加"]),
    ("LOG-CLUSTER-D-015", "CLUSTER", "策略新建查看编辑删除与行级启停", "LOG-CLUSTER-006", "P1",
     "src/views/retrieve-v3/search-result/log-clustering/top-operation/strategy/config-item/index.tsx", "handleAddNewStrategy",
     "/#/retrieve/:indexId?tab=clustering",
     "索引级策略 CRUD；行内改 owners 和 pattern 策略开关",
     "新建策略后查看、编辑、删除", ["再改一行责任人并停用"],
     ["索引级与 pattern 级请求分开"],
     "删除取消", ["关闭确认"], ["原策略仍在"]),
    ("LOG-CLUSTER-D-016", "CLUSTER", "空状态分词缺失与临时分组", "LOG-CLUSTER-001", "P1",
     "src/views/retrieve-v3/search-result/log-clustering/empty-cluster/index.tsx", "isHaveAnalyzed",
     "/#/retrieve/:indexId?tab=clustering",
     "无 text/无分词/启动失败分子状态；临时分组只改 requestData.group_by",
     "分别看分词缺失和临时分组", ["刷新后核对"],
     ["文案对应该子状态", "临时分组不落库"],
     "关闭临时分组", ["group_by 恢复"], ["不残留筛选"]),
    ("LOG-CLUSTER-D-017", "CLUSTER", "聚类模板列表重命名与删除", "LOG-CLUSTER-005", "P1",
     "src/views/retrieve-v3/search-result/template-manage/template-list/template-item/index.tsx", "deleteTemplateRef",
     "/#/template-manage",
     "左列表选模板；重命名保存名称；删除走 deleteTemplate",
     "重命名后再删除测试模板", ["核对列表"],
     ["新名称回显", "删除后消失"],
     "删除取消", ["关闭确认"], ["模板仍在"]),
    ("LOG-INDEX-D-011", "INDEX", "检索页快捷配置保存", "LOG-INDEX-005", "P1",
     "src/global/field-setting.vue", "fastUpdateCollection",
     "/#/retrieve/:indexId?",
     "侧栏编辑采集名/存储/字段后 fastUpdateCollection",
     "改一个可逆字段并保存", ["刷新检索页再打开"],
     ["回显已保存值"],
     "保存失败", ["注入失败"], ["线上配置不变"]),
    ("LOG-INDEX-D-012", "INDEX", "操作记录审计与健康状态", "LOG-INDEX-006", "P1",
     "src/views/manage/manage-access/components/index-set/manage/basic-info.vue", "fetchRecords",
     "索引集详情基础信息",
     "操作记录分页；健康态映射 green/yellow/red",
     "翻页查看操作记录", ["核对健康文案"],
     ["record_type=index_set", "健康文案与 healthMap 一致"],
     "记录接口失败", ["展示失败而不是伪造空记录成功"]),
    ("LOG-INDEX-D-013", "INDEX", "物理索引分页与删除保护", "LOG-INDEX-007", "P0",
     "src/views/manage/manage-access/components/index-set/manage/basic-info.vue", "removeIndex",
     "索引集详情基础信息",
     "采集项/物理索引分页；仅剩一条时删除禁用",
     "多条时删除一条", ["再看最后一条"],
     ["分页有效", "最后一条删除禁用"],
     "删除失败", ["列表回滚到删除前"]),
    ("LOG-INDEX-D-014", "INDEX", "存储用量进度而非三图", "LOG-INDEX-001", "P2",
     "src/views/manage-v2/log-collection/components/business-comp/step4/cluster-table.tsx", "storage_usage",
     "/#/manage/log-collection/collection-item/add",
     "当前实现用进度条展示空闲率，不是折线/柱状/饼图",
     "新建采集到存储步骤", ["查看集群用量"],
     ["展示 storage_usage 进度", "不把进度条当成 ECharts 三图已实现"],
     "无用量数据", ["显示空闲/占位而不是假图表"]),
    ("LOG-ARCHIVE-D-009", "ARCHIVE", "永久保存与自定义过期", "LOG-ARCHIVE-002", "P1",
     "src/views/manage-v2/log-archive/archive-list/list-slider.tsx", "updateDaysList",
     "/#/manage/archive-list",
     "过期下拉含永久(0)和自定义天数，提交 snapshot_days",
     "分别选永久和自定义天数保存", ["回列表核对"],
     ["永久回显为永久", "自定义天数与提交一致"],
     "自定义非法天数", ["提交被校验拦住"]),
    ("LOG-ARCHIVE-D-010", "ARCHIVE", "归档状态滚动加载", "LOG-ARCHIVE-002", "P1",
     "src/views/manage-v2/log-archive/archive-list/state-table.tsx", "loadMore",
     "/#/manage/archive-list",
     "展开行滚到距底 60px 加载下一页 indices",
     "展开有多页状态的归档并滚动", ["核对追加"],
     ["旧页保留并追加新页"],
     "已经 isPageOver", ["继续滚动不再请求"]),
    ("LOG-ARCHIVE-D-011", "ARCHIVE", "回溯通知人必填", "LOG-ARCHIVE-003", "P0",
     "src/views/manage-v2/log-archive/archive-restore/restore-slider.tsx", "notice_user",
     "/#/manage/archive-restore",
     "ValidateUserSelector 要求通知人非空，提交带 notice_user",
     "填写通知人后提交", ["核对请求"],
     ["notice_user 为所选账号"],
     "清空通知人提交", ["校验阻断"]),
    ("LOG-EXTRACT-D-011", "EXTRACT", "文本过滤边界与预览失败", "LOG-EXTRACT-002", "P1",
     "src/views/manage-v2/log-extract/extract-task/task-create/text-filter.tsx", "filterList",
     "/#/manage/log-extract-task/create",
     "四种过滤模式；输入 maxlength/数值边界；预览失败 emptyType=500",
     "各模式填合法值并预览成功", ["再制造预览失败"],
     ["成功显示文件", "失败是 500 空态不是空目录"]),
    ("LOG-EXTRACT-D-012", "EXTRACT", "链路权限三态分页与删除确认", "LOG-EXTRACT-005", "P1",
     "src/views/manage-v2/log-extract/extract-link/link-list.tsx", "isAllowedManage",
     "/#/manage/manage-log-extract",
     "权限 null/true/false；前端 slice 分页；删除 InfoBox 确认",
     "有权限时翻页并删除测试链路", ["取消一次再确认"],
     ["未决时按钮禁用", "取消无删除请求"],
     "无权限", ["按钮不可用"]),
    ("LOG-EXTRACT-D-013", "EXTRACT", "任务详情基本信息与过滤详情", "LOG-EXTRACT-003", "P1",
     "src/views/manage-v2/log-extract/extract-task/task-list/index.tsx", "viewDetail",
     "/#/manage/log-extract-task",
     "侧栏聚合基本信息、文本过滤和步骤状态",
     "打开一条任务详情", ["核对过滤详情"],
     ["基本信息与过滤条件属于该 taskId"],
     "快速切换两条详情", ["不串过滤内容"]),
    ("LOG-EXTRACT-D-014", "EXTRACT", "文件路径候选与绝对路径校验", "LOG-EXTRACT-002", "P1",
     "src/views/manage-v2/log-extract/extract-task/task-create/files-input.tsx", "validate",
     "/#/manage/log-extract-task/create",
     "候选路径必须匹配授权目录且禁止 ./",
     "从候选选合法绝对路径", ["提交"],
     ["路径落在授权目录"],
     "输入 ./ 或目录外路径", ["is-error 提示", "不能提交"]),
    ("LOG-EXTRACT-D-015", "EXTRACT", "策略授权目录后缀与执行人", "LOG-EXTRACT-001", "P1",
     "src/views/manage-v2/log-extract/extract-config/config-slider.tsx", "visible_dir",
     "/#/manage/manage-log-extract",
     "策略维护 visible_dir/file_type/operator 并校验",
     "填写目录、后缀、执行人后保存", ["回显"],
     ["三类字段都提交"],
     "目录为空", ["保存被拦住"]),
    ("LOG-EXTRACT-D-016", "EXTRACT", "下载链接一次有效与状态机", "LOG-EXTRACT-003", "P1",
     "src/views/manage-v2/log-extract/extract-task/task-list/download-url.tsx", "handleClick",
     "/#/manage/log-extract-task",
     "复制一次性链接；expired/failed 不可下；downloadable/redownloadable 可下",
     "对 downloadable 任务获取链接", ["再看 expired/failed"],
     ["提示每个链接只能下载一次", "过期失败无下载入口"],
     "链接复制失败", ["不误报已下载成功"]),
    ("LOG-EXPORT-D-008", "EXPORT", "导出阈值文件类型与脱敏选择", "LOG-EXPORT-001", "P1",
     "src/views/retrieve-v2/result-comp/export-log.vue", "exportFirstComparedSize",
     "检索结果下载入口",
     "1万/200万阈值分流快速/异步；可选文件类型和原始/脱敏值",
     "分别用小于 1 万和大于阈值的结果导出", ["切换原始/脱敏"],
     ["分支与阈值一致", "请求带 desensitize 选择"],
     "总数未完成", ["不能按 0 走快速下载"]),
    ("LOG-EXPORT-D-009", "EXPORT", "下载历史日期与索引范围", "LOG-EXPORT-003", "P1",
     "src/views/retrieve-v2/result-comp/export-history.vue", "handleSearchAll",
     "检索结果下载历史",
     "按日期筛选；可在当前或全部索引范围搜索",
     "设日期后分别搜当前/全部索引", ["核对列表"],
     ["当前范围不含其他索引任务"],
     "无匹配日期", ["空列表不等于历史接口失败"]),
    ("LOG-APP-D-009", "APP", "空间类型常用分组键盘与默认业务", "LOG-APP-002", "P1",
     "src/global/bk-space-choice/index.tsx", "handleKeyDown",
     "/#/retrieve/:indexId?",
     "类型 Tab、常用分组、上下回车、设默认业务",
     "按类型筛选后键盘选中并设默认", ["刷新"],
     ["默认业务被记住", "键盘选中与点击一致"],
     "Esc 关闭", ["不改当前空间"]),
    ("LOG-APP-D-010", "APP", "头部用户菜单与帮助入口", "LOG-APP-007", "P1",
     "src/global/head-navi/index.tsx", "dropdownHelpTriggerHandler",
     "/#/retrieve/:indexId?",
     "用户菜单和产品文档/版本日志/问题反馈",
     "依次打开三个帮助入口", ["再看用户菜单"],
     ["各入口打开对应内容", "不改 spaceUid"],
     "帮助链接失败", ["有失败反馈"]),
    ("LOG-APP-D-011", "APP", "全局设置菜单与跨页入口", "LOG-APP-003", "P1",
     "src/components/global-setting/index.tsx", "getContentPanel",
     "/#/retrieve/:indexId?",
     "全屏设置左侧菜单切换；检索页另有字段别名入口",
     "打开全局设置切换脱敏等内容", ["从检索页再打开字段设置"],
     ["菜单切到对应面板", "两个入口目标不同"],
     "有公告时打开", ["top 偏移 90 而不是 50"]),
    ("LOG-APP-D-012", "APP", "公告展示与布局偏移", "LOG-APP-008", "P1",
     "src/app.tsx", "showAlertChange",
     "/#/retrieve/:indexId?",
     "公告高度写入 store，顶栏和弹层跟随",
     "显示公告后打开全局设置", ["再关闭公告"],
     ["弹层下移", "关闭后恢复"],
     "高度测量失败", ["不把旧高度留给下一页"]),
    ("LOG-FAVORITE-D-009", "FAVORITE", "分组重命名解散后进未分组", "LOG-FAVORITE-002", "P0",
     "src/views/retrieve-v3/favorite/components/collect-list/collect-list.tsx", "解散后，该分组下的收藏项将统一挪动至[未分组]",
     "/#/retrieve/:indexId?",
     "重命名改组名；解散后收藏进 unknown 未分组",
     "重命名测试组后解散", ["核对该组收藏"],
     ["名称更新", "解散成功提示含未分组", "收藏项仍在未分组"],
     "解散取消", ["收藏仍在原组"]),
    ("LOG-FAVORITE-D-010", "FAVORITE", "收藏栏显隐宽度持久化", "LOG-FAVORITE-005", "P1",
     "src/views/retrieve-v3/favorite/components/drag-container/drag-container.tsx", "dragMoving",
     "/#/retrieve/:indexId?",
     "拖宽 160–400；拖到最小隐藏并写 isAutoShowCollect",
     "调宽后刷新", ["再拖到最小隐藏"],
     ["宽度恢复", "隐藏状态被记住"],
     "切空间", ["布局保持，查询条件仍属新空间"]),
    ("LOG-AUTH-D-009", "AUTH", "维护人与角色限制提交", "LOG-AUTH-004", "P0",
     "src/views/authorization/authorization-list.tsx", "createOrUpdateAuthUser",
     "/#/external-auth/:activeNav?",
     "createOrUpdateAuthUser 提交 maintainer；角色限制过滤非法用户",
     "在测试空间改维护人", ["提交后回显"],
     ["maintainer 为新值"],
     "提交空维护人或非法角色", ["被校验拦住", "旧值保留"]),
    ("LOG-REPORT-D-009", "REPORT", "相对时间附件新类与标题变量", "LOG-REPORT-001", "P1",
     "src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/subscription-content/index.tsx", "generate_attachment",
     "聚类邮件订阅",
     "相对 data_range；generate_attachment；is_show_new_pattern；标题变量与 is_link_enabled",
     "打开订阅并打开附件、仅新类、附带链接", ["查看标题变量"],
     ["请求含这些开关和变量"],
     "关闭附件和链接", ["旧值不残留到请求"]),
]


def norm_atomic(item: tuple) -> tuple:
    data = list(item)
    if len(data) == 15:
        return item
    if len(data) == 14:
        data.append(data[13] if isinstance(data[13], list) else [str(data[13])])
        return tuple(data)
    if len(data) == 12:
        data.extend(["按异常前置注入失败", ["重复异常操作"], data[11]])
        return tuple(data)
    raise SystemExit(f"原子定义字段数错误：{data[0]} len={len(data)}")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def resolve(path: str, symbol: str) -> dict:
    target = WEB / path
    if not target.is_file():
        raise SystemExit(f"源码不存在：{path}")
    lines = target.read_text(encoding="utf-8").splitlines()
    hits = [i + 1 for i, line in enumerate(lines) if symbol in line]
    if not hits:
        raise SystemExit(f"符号不存在：{path} :: {symbol}")
    return {"path": path, "line": hits[0], "symbol": symbol, "sha256": sha(target)}


def load_json(rel: str):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def dump_json(rel: str, data) -> None:
    (ROOT / rel).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_unique(items: list, new_items: list, kind: str) -> int:
    seen = {x["id"] for x in items}
    added = 0
    for item in new_items:
        if item["id"] in seen:
            continue
        items.append(item)
        seen.add(item["id"])
        added += 1
    return added


def case_anchor(case_id: str) -> str:
    return case_id.lower()


def overview_md(ov, src, n_id, e_id) -> str:
    return (
        f"### {ov[0]} {ov[2]}\n\n"
        f"- 功能路径：{ov[7]}。\n"
        f"- 输出与验收预期：{ov[8]}。\n"
        f"- 异常/边界：{ov[9]}；预期：{ov[10]}。\n"
        f"- 优先级：{ov[3]}；数据集：`{META[ov[1]][4]}`。\n"
        f"- 用例：[{n_id}](../测试用例/{ov[1]}.md#{case_anchor(n_id)})、[{e_id}](../测试用例/{ov[1]}.md#{case_anchor(e_id)})。\n"
    )


def overview_case_md(case_id, fid, title, pri, dataset, entry, step, expected) -> str:
    return f"""<a id="{case_anchor(case_id)}"></a>

## {case_id} {title}

功能：`{fid}`；优先级：{pri}；数据集：`{dataset}`；状态：未执行。

前置：已登录，使用专用测试业务；菜单及资源权限可用。按数据集说明准备独立资源/受控响应；记录实际 ID、开关与查询时间。

入口：`{entry}`。

操作步骤：

1. 按入口打开对应模块，核实当前空间、索引或管理资源。
2. {step}
3. 检查下列预期结果并保存界面/请求/状态证据。

预期结果：{expected}

证据：保存操作前后状态、相关请求方法/路径及去除凭据后的参数、响应摘要。实际结果与预期不同则登记失败；未达到前置条件登记阻塞。

清理：关闭本次页面与轮询；恢复修改前配置，仅回收本次测试资源。清理失败单独登记，不删除共享资源。
"""


def atomic_md(at, src, c1, c2, src_href) -> str:
    return (
        f"## {at[0]} · {at[2]}\n\n"
        f"{at[8]}。\n\n"
        f"- 类型：atomic；上级总览：{at[3]}；优先级：{at[4]}。\n"
        f"- 具体分支：`{at[6]}`。\n"
        f"- 源码：[{src['path']}:{src['line']}]({src_href})。\n"
        f"- 用例：[{c1}](../../测试用例/模块细节/{at[1]}.md#{case_anchor(c1)})、[{c2}](../../测试用例/模块细节/{at[1]}.md#{case_anchor(c2)})。\n"
    )


def result_atomic_md(at, src, c1, c2, src_href, case_doc) -> str:
    return (
        f"## {at[0]} · {at[2]}\n\n"
        f"- 状态/分支：`{at[6]}`。\n"
        f"- 适用范围：检索结果主流程；见独立用例前置。\n"
        f"- 依据类型：源码分支回归。\n"
        f"- 源码：[{src['path']}:{src['line']}]({src_href})。\n"
        f"- 用例：[{c1}](../../{case_doc}#{case_anchor(c1)})、[{c2}](../../{case_doc}#{case_anchor(c2)})。\n"
    )


def atomic_case_md(case_id, title, pri, sample, entry, setup, steps, expecteds, src, href) -> str:
    step_lines = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    exp_lines = "\n".join(f"- {x}" for x in expecteds)
    return f"""<a id="{case_anchor(case_id)}"></a>

## {case_id} · {title}

优先级：{pri}；样本：`{sample}`；状态：`not-run`。

入口：{entry}

准备：

- 按全模块自测手册绑定专用环境、权限及实际资源ID；禁止以缺少环境代替通过
- {setup}

操作：

{step_lines}

逐项预期：

{exp_lines}

清理：

- 恢复本项修改的配置、筛选和路由；记录恢复前后值
- 释放测试定时器/故障注入；仅清理本轮登记的测试资源，保留证据

源码：[{src['path']}:{src['line']}]({href})。
"""


def insert_before(text: str, marker: str, block: str) -> str:
    if block.strip() in text:
        return text
    if marker not in text:
        return text.rstrip() + "\n\n" + block + "\n"
    return text.replace(marker, block + "\n" + marker, 1)


def append_md(text: str, block: str) -> str:
    if block.strip() in text:
        return text
    return text.rstrip() + "\n\n" + block.strip() + "\n"


def src_rel(from_doc: str, path: str, line: int) -> str:
    start = (ROOT / from_doc).parent
    target = WEB / path
    rel = Path(os_rel(start, target)).as_posix()
    return f"{rel}#L{line}"


def os_rel(start: Path, target: Path) -> str:
    return os_path_rel(start, target)


def os_path_rel(start: Path, target: Path) -> str:
    return Path(os_relpath(start, target))


def os_relpath(start: Path, target: Path) -> str:
    import os
    return os.path.relpath(target, start)


def main() -> None:
    features = load_json("清单/功能清单.json")
    relations = load_json("清单/关系清单.json")
    trace = load_json("清单/细节追溯.json")
    baseline = load_json("清单/源码基线.json")
    datasets = load_json("验证方案/数据集.json")
    fmap = {f["id"]: f for f in features["features"]}

    new_features = []
    new_relations = []
    new_cases = {m: [] for m in META}
    new_detail_cases = {m: [] for m in META}
    ov_blocks = {m: [] for m in META}
    at_blocks = {m: [] for m in META}
    ov_case_md = {m: [] for m in META}
    at_case_md = {m: [] for m in META}
    result_feat_md = {k: [] for k in RESULT_DOC}
    result_case_md = {k: [] for k in RESULT_DOC}
    samples = {m: [] for m in META}
    baseline_add = []
    overview_details = {}

    for ov in OVS:
        fid, module = ov[0], ov[1]
        src = resolve(ov[4], ov[5])
        meta = META[module]
        n_id, e_id = f"TC-{module}-{fid.split('-')[-1]}-N", f"TC-{module}-{fid.split('-')[-1]}-E"
        if fid not in fmap:
            new_features.append({
                "id": fid, "module": module, "title": ov[2], "priority": ov[3],
                "status": "源码入口已核实；业务预期待验证",
                "condition": "已登录，使用专用测试业务；菜单及资源权限可用",
                "source_refs": [{k: src[k] for k in ("path", "line", "sha256")}],
                "document": meta[0], "diagram": meta[1],
                "cases": [n_id, e_id], "coverage_role": "overview",
            })
            new_relations.append({
                "id": f"REL-{fid}", "kind": "feature-to-cases", "from": fid,
                "to": [n_id, e_id],
                "evidence": [{k: src[k] for k in ("path", "line", "sha256")}],
                "confidence": "模块入口与声明已核实；具体场景结果待执行",
            })
            ov_blocks[module].append(overview_md(ov, src, n_id, e_id))
            ov_case_md[module].append(overview_case_md(n_id, fid, f"{ov[2]}：正常/主流程", ov[3], meta[4], ov[6], ov[7], ov[8]))
            ov_case_md[module].append(overview_case_md(e_id, fid, f"{ov[2]}：异常/边界/恢复", ov[3], meta[4], ov[6], ov[9], ov[10]))
            common = {
                "feature_ids": [fid], "module": module, "priority": ov[3],
                "dataset_id": meta[4], "entry": ov[6],
                "preconditions": [
                    "已登录，使用专用测试业务；菜单及资源权限可用",
                    "按数据集说明映射环境资源 ID；受控响应模式需准备指定成功/失败响应",
                    "使用独立浏览器上下文，记录版本、开关、账号角色及时间窗",
                ],
                "cleanup": [
                    "关闭本用例页面和弹窗，停止本次轮询/下载",
                    "恢复本次修改的配置；仅清理本次创建的测试资源，记录清理失败项",
                ],
                "execution_method": "manual-procedure", "automation_status": "not-implemented",
                "execution_status": "not-run", "test_layer": "前端受控响应/真实环境分开执行",
                "source_refs": [{k: src[k] for k in ("path", "line", "sha256")}],
            }
            new_cases[module].append({**common, "id": n_id, "title": f"{ov[2]}：正常/主流程",
                                      "steps": ["按入口打开对应模块，核实当前空间、索引或管理资源", ov[7], "检查下列预期结果并保存界面/请求/状态证据"],
                                      "expected": [ov[8]]})
            new_cases[module].append({**common, "id": e_id, "title": f"{ov[2]}：异常/边界/恢复",
                                      "steps": ["按入口打开对应模块，核实当前空间、索引或管理资源", ov[9], "检查下列预期结果并保存界面/请求/状态证据"],
                                      "expected": [ov[10]]})
        overview_details.setdefault(fid, [])
        baseline_add.append(src)

    for at in (norm_atomic(item) for item in ATS):
        fid, module = at[0], at[1]
        src = resolve(at[5], at[6])
        meta = META[module]
        suffix = fid.split("-D-")[1]
        c1, c2 = f"TC-{module}-D-{suffix}-01", f"TC-{module}-D-{suffix}-02"
        sample1, sample2 = f"SAMPLE-{module}-{suffix}-01", f"SAMPLE-{module}-{suffix}-02"
        if module == "RESULT":
            doc, case_doc = RESULT_DOC[fid]
            diagram = "流程图/RESULT-DETAIL.mmd"
            dataset = "DATA-RESULT-DETAIL"
            href = src_rel(doc, src["path"], src["line"])
        else:
            doc, case_doc, diagram, dataset = meta[2], f"测试用例/模块细节/{module}.md", meta[3], meta[5]
            href = src_rel(doc, src["path"], src["line"])
        if fid not in fmap:
            feat = {
                "id": fid, "module": module, "title": at[2], "priority": at[4],
                "status": "具体分支已定位；尚未产品实测", "coverage_role": "atomic",
                "refines": at[3], "condition": "见各样本前置；外部实现只验证日志前端边界",
                "state_key": at[6], "behavior": at[8],
                "source_refs": [src], "document": doc, "diagram": diagram,
                "cases": [c1, c2],
            }
            new_features.append(feat)
            new_relations.append({
                "id": f"REL-{fid}", "kind": "feature-to-cases", "from": fid,
                "to": [c1, c2], "evidence": [src],
                "confidence": "具体分支已定位；业务预期待执行",
            })
            if module == "RESULT":
                result_feat_md[fid].append(result_atomic_md(at, src, c1, c2, href, case_doc))
                for case_id, title, setup, steps, expecteds, sample in (
                    (c1, f"{at[2]} · 1", at[9], at[10], at[11], sample1),
                    (c2, f"{at[2]} · 2", at[12], at[13], at[14], sample2),
                ):
                    result_case_md[fid].append(atomic_case_md(case_id, title, at[4], sample, at[7], setup, steps, expecteds, src, src_rel(case_doc, src["path"], src["line"])))
                    new_detail_cases[module].append({
                        "id": case_id, "module": module, "feature_ids": [fid], "document": case_doc,
                        "title": title, "priority": at[4], "dataset_id": dataset, "entry": at[7],
                        "preconditions": ["按全模块自测手册绑定专用环境、权限及实际资源ID；禁止以缺少环境代替通过", setup],
                        "steps": steps, "expected": expecteds,
                        "cleanup": ["恢复用例前的展示开关、模式、字段配置与时区", "关闭 Expand/全文弹层，清空页面高亮，记录清理结果"],
                        "execution_status": "not-run", "automation_status": "not-implemented",
                        "execution_method": "manual-procedure", "test_layer": "前端交互；状态/故障注入项需受控环境",
                        "source_refs": [src],
                    })
            else:
                at_blocks[module].append(atomic_md(at, src, c1, c2, href))
                for case_id, title, setup, steps, expecteds, sample in (
                    (c1, f"{at[2]} · 1", at[9], at[10], at[11], sample1),
                    (c2, f"{at[2]} · 2", at[12], at[13], at[14], sample2),
                ):
                    at_case_md[module].append(atomic_case_md(case_id, title, at[4], sample, at[7], setup, steps, expecteds, src, src_rel(case_doc, src["path"], src["line"])))
                    new_detail_cases[module].append({
                        "id": case_id, "module": module, "feature_ids": [fid], "document": case_doc,
                        "title": title, "priority": at[4], "dataset_id": dataset,
                        "sample_id": sample, "sample": setup, "entry": at[7],
                        "preconditions": ["按全模块自测手册绑定专用环境、权限及实际资源ID；禁止以缺少环境代替通过", setup],
                        "steps": steps, "expected": expecteds,
                        "cleanup": ["恢复本项修改的配置、筛选和路由；记录恢复前后值", "释放测试定时器/故障注入；仅清理本轮登记的测试资源，保留证据"],
                        "execution_status": "not-run", "automation_status": "not-implemented",
                        "execution_method": "manual-procedure", "test_layer": "前端交互/受控服务响应",
                        "oracle_type": "源码行为说明 + 待实测回归契约", "source_refs": [src],
                    })
                    samples[module].append({"id": sample, "case_id": case_id, "setup": setup, "parameter_sets": []})
        overview_details.setdefault(at[3], []).append(fid)
        baseline_add.append(src)

    added_f = append_unique(features["features"], new_features, "功能")
    added_r = append_unique(relations["relations"], new_relations, "关系")
    dump_json("清单/功能清单.json", features)
    dump_json("清单/关系清单.json", relations)

    for module, items in new_cases.items():
        if not items:
            continue
        path = f"测试用例/{module}.json"
        data = load_json(path)
        append_unique(data, items, f"{module}总览用例")
        dump_json(path, data)
    for module, items in new_detail_cases.items():
        if not items:
            continue
        path = f"测试用例/{module}-DETAIL.json"
        data = load_json(path)
        append_unique(data, items, f"{module}细节用例")
        dump_json(path, data)

    ds_map = {x["id"]: x for x in datasets}
    for module, items in samples.items():
        if not items:
            continue
        dataset_id = META[module][5]
        if dataset_id not in ds_map:
            continue
        exist = {s["id"] for s in ds_map[dataset_id].get("samples", [])}
        for sample in items:
            if sample["id"] not in exist:
                ds_map[dataset_id]["samples"].append(sample)
                exist.add(sample["id"])
    dump_json("验证方案/数据集.json", datasets)

    exist_base = {(x["path"], x.get("symbol"), x["line"]) for x in baseline["sources"]}
    for src in baseline_add:
        key = (src["path"], src.get("symbol"), src["line"])
        if key not in exist_base:
            baseline["sources"].append(src)
            exist_base.add(key)
    dump_json("清单/源码基线.json", baseline)

    tmap = {x["overview_id"]: x for x in trace["overviews"]}
    for overview_id, details in overview_details.items():
        module = overview_id.split("-")[1]
        if overview_id not in tmap:
            item = {
                "overview_id": overview_id, "module": module,
                "detail_ids": details, "review_status": "细项已定位；非穷尽声明",
                "execution_status": "not-run",
            }
            trace["overviews"].append(item)
            tmap[overview_id] = item
        else:
            merged = list(tmap[overview_id]["detail_ids"])
            for did in details:
                if did not in merged:
                    merged.append(did)
            tmap[overview_id]["detail_ids"] = merged
    dump_json("清单/细节追溯.json", trace)

    for module, blocks in ov_blocks.items():
        if not blocks:
            continue
        path = ROOT / META[module][0]
        text = path.read_text(encoding="utf-8")
        text = insert_before(text, "## 源码与接口", "\n".join(blocks).rstrip() + "\n")
        path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        case_path = ROOT / f"测试用例/{module}.md"
        case_text = case_path.read_text(encoding="utf-8")
        case_text = insert_before(case_text, "## 控件与状态细节", "\n".join(ov_case_md[module]).rstrip() + "\n")
        case_path.write_text(case_text if case_text.endswith("\n") else case_text + "\n", encoding="utf-8")

    for module, blocks in at_blocks.items():
        if not blocks:
            continue
        path = ROOT / META[module][2]
        text = append_md(path.read_text(encoding="utf-8"), "\n".join(blocks))
        path.write_text(text, encoding="utf-8")
        case_path = ROOT / f"测试用例/模块细节/{module}.md"
        case_text = append_md(case_path.read_text(encoding="utf-8"), "\n".join(at_case_md[module]))
        case_path.write_text(case_text, encoding="utf-8")

    for fid, blocks in result_feat_md.items():
        if not blocks:
            continue
        doc = RESULT_DOC[fid][0]
        path = ROOT / doc
        path.write_text(append_md(path.read_text(encoding="utf-8"), "\n".join(blocks)), encoding="utf-8")
        case_doc = RESULT_DOC[fid][1]
        cpath = ROOT / case_doc
        cpath.write_text(append_md(cpath.read_text(encoding="utf-8"), "\n".join(result_case_md[fid])), encoding="utf-8")

    write_analysis_docs()
    refresh_counts()
    print(f"补齐完成：新增功能 {added_f}，关系 {added_r}")


def write_analysis_docs() -> None:
    gap = """flowchart TB
  App["空间、导航、公告与设置"] --> Query["检索条件、分享与旧版"]
  Query --> Result["结果状态、联合表头与 JSON"]
  Query --> Cluster["聚类、策略、模板与图表"]
  Query --> Favorite["收藏栏与分组"]
  Collect["采集配置、分组、详情"] --> Clean["清洗、Grok、脱敏与字段"]
  Collect --> Index["索引快捷配置、基础信息与物理索引"]
  Index --> Archive["归档过期、状态与回溯"]
  Archive --> Extract["提取过滤、链路、路径与下载"]
  Query --> Export["导出阈值与下载历史"]
  App --> Auth["授权人、告警与订阅"]
  Collect --> Client["客户端任务、上传与检索"]
  Collect --> Source["链路空间、集群天数与接入指引"]
"""
    gap_detail = """flowchart LR
  subgraph collect [采集接入]
    C1["多行规则与标签"] --> C2["分组与已有采集项"]
    C2 --> C3["列表列设置"]
    C3 --> C4["采集详情 Tab"]
  end
  subgraph retrieve [检索]
    Q1["自动刷新"] --> Q2["索引切换与语句联想"]
    Q2 --> Q3["更多菜单与临时分享"]
    Q3 --> Q4["旧版 iframe"]
  end
  subgraph manage [管理下游]
    M1["清洗列表与模板同步"] --> M2["脱敏同步保护"]
    M2 --> M3["索引快捷/物理索引"]
    M3 --> M4["归档提取导出"]
  end
  collect --> retrieve
  collect --> manage
  retrieve --> manage
"""
    (ROOT / "流程图/GAP.mmd").write_text(gap, encoding="utf-8")
    (ROOT / "流程图/GAP-DETAIL.mmd").write_text(gap_detail, encoding="utf-8")

    cats = [
        ("采集与数据接入", ["COLLECT", "CLIENT", "SOURCE"],
         "采集配置保存后进入列表/详情；客户端任务与上传结果跳回检索；集群与链路为采集存储前置。"),
        ("清洗脱敏与字段", ["CLEAN", "MASK", "FIELDS"],
         "清洗列表/模板影响字段解析；脱敏规则变化要同步回字段配置；检索字段模板导入导出独立于清洗。"),
        ("检索结果与场景", ["QUERY", "SCENE", "RESULT", "RELATED", "GRAPH"],
         "自动刷新、索引切换和时间变化驱动字段与结果重查；场景过滤影响设置入口；结果状态和联合表头依赖当前索引集合。"),
        ("聚类与图表", ["CLUSTER"],
         "首次开启产出聚类配置；规则/模板/策略共用聚类侧栏；图表 SQL 与聚类 Tab 独立。"),
        ("索引归档提取导出", ["INDEX", "ARCHIVE", "EXTRACT", "EXPORT"],
         "检索快捷配置改的是采集/索引侧配置；归档过期影响回溯；提取策略约束路径；导出阈值决定同步或异步。"),
        ("全局收藏授权订阅", ["APP", "FAVORITE", "AUTH", "REPORT", "INTEGRATION"],
         "空间和公告改变全局布局；收藏栏只持久化布局；授权人变更影响外部授权；告警回填检索；订阅读取聚类条件。"),
    ]
    out = ROOT / "模块/缺失功能补齐"
    out.mkdir(parents=True, exist_ok=True)
    ov_map = {x[0]: x for x in OVS}
    at_map = {x[0]: x for x in ATS}
    index_lines = [
        "# 缺失功能补齐：代码分析、关系与用例",
        "",
        "[返回总览](../../README.md) · [原缺口清单](../../缺失功能.md)",
        "",
        "本目录把原测试缺口逐项落到源码符号、模块关系和可重复用例。预期仍是待实测契约。",
        "",
        "业务关系图源：[GAP.mmd](../../流程图/GAP.mmd)",
        "",
        "```mermaid",
        gap.rstrip(),
        "```",
        "",
        "细节关系图源：[GAP-DETAIL.mmd](../../流程图/GAP-DETAIL.mmd)",
        "",
        "```mermaid",
        gap_detail.rstrip(),
        "```",
        "",
        "## 分册",
        "",
    ]
    for name, modules, rel in cats:
        fname = name + ".md"
        index_lines.append(f"- [{name}]({fname})：{rel}")
        lines = [
            f"# {name}：缺失功能代码分析",
            "",
            "[补齐索引](README.md) · [原缺口清单](../../缺失功能.md)",
            "",
            f"关系要点：{rel}",
            "",
        ]
        for module in modules:
            lines.append(f"## {module}")
            lines.append("")
            for ov in OVS:
                if ov[1] != module:
                    continue
                lines += feature_section(ov, True)
            for at in ATS:
                if at[1] != module:
                    continue
                lines += feature_section(at, False)
        (out / fname).write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    (out / "README.md").write_text("\n".join(index_lines).rstrip() + "\n", encoding="utf-8")


def feature_section(item, is_ov: bool) -> list[str]:
    if is_ov:
        fid, module, title, pri, path, symbol, entry, flow, ok, bad, bad_ok = item
        src = resolve(path, symbol)
        n_id = f"TC-{module}-{fid.split('-')[-1]}-N"
        e_id = f"TC-{module}-{fid.split('-')[-1]}-E"
        cases = f"[{n_id}](../../测试用例/{module}.md#{case_anchor(n_id)})、[{e_id}](../../测试用例/{module}.md#{case_anchor(e_id)})"
        behavior = f"{flow}。正常：{ok}。异常：{bad_ok}"
        parent = ""
    else:
        fid, module, title, refines, pri, path, symbol, entry, behavior, *_ = item
        src = resolve(path, symbol)
        suffix = fid.split("-D-")[1]
        c1, c2 = f"TC-{module}-D-{suffix}-01", f"TC-{module}-D-{suffix}-02"
        if module == "RESULT":
            case_doc = RESULT_DOC[fid][1]
            cases = f"[{c1}](../../{case_doc}#{case_anchor(c1)})、[{c2}](../../{case_doc}#{case_anchor(c2)})"
        else:
            cases = f"[{c1}](../../测试用例/模块细节/{module}.md#{case_anchor(c1)})、[{c2}](../../测试用例/模块细节/{module}.md#{case_anchor(c2)})"
        parent = f"- 上级总览：`{refines}`。"
    href = src_rel("模块/缺失功能补齐/README.md", src["path"], src["line"])
    lines = [
        f"### {fid} {title}",
        "",
        f"- 入口：`{entry}`。",
        f"- 优先级：{pri}。",
    ]
    if parent:
        lines.append(parent)
    lines += [
        f"- 源码：[{src['path']}:{src['line']}]({href})，符号 `{symbol}`。",
        f"- 行为：{behavior}。",
        f"- 用例：{cases}。",
        "",
    ]
    return lines


def refresh_counts() -> None:
    feats = load_json("清单/功能清单.json")["features"]
    cases = []
    for path in sorted((ROOT / "测试用例").glob("*.json")):
        cases.extend(json.loads(path.read_text(encoding="utf-8")))
    overviews = [f for f in feats if f.get("coverage_role") == "overview"]
    atomics = [f for f in feats if f.get("coverage_role") == "atomic"]
    bounds = [f for f in feats if f.get("coverage_role") == "boundary"]
    by_mod = {}
    for f in feats:
        by_mod.setdefault(f["module"], {"overview": 0, "atomic": 0})
        role = f.get("coverage_role")
        if role in by_mod[f["module"]]:
            by_mod[f["module"]][role] += 1
    case_by_mod = {}
    for c in cases:
        case_by_mod[c["module"]] = case_by_mod.get(c["module"], 0) + 1

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    readme = re.sub(
        r"本目录包含 \*\*.*?\*\*，并保存 \*\*.*?\*\*。",
        f"本目录包含 **{len(by_mod)} 个业务模块、{len(overviews)} 个总览项、{len(atomics)} 个控件/状态细项、{len(bounds)} 个占位边界、{len(cases)} 条用例、{(ROOT / '流程图').glob('*.mmd').__class__ and len(list((ROOT / '流程图').glob('*.mmd')))} 份 Mermaid 图源**，并保存 **90 条路由记录、426 条接口声明**。",
        readme,
        count=1,
    )
    if "缺失功能补齐" not in readme:
        readme = readme.replace(
            "## 从哪里开始",
            "新增缺口补齐见[缺失功能补齐](模块/缺失功能补齐/README.md)，原清单见[缺失功能](缺失功能.md)。\n\n## 从哪里开始",
        )
    (ROOT / "README.md").write_text(readme if readme.endswith("\n") else readme + "\n", encoding="utf-8")

    for module, counts in by_mod.items():
        if module not in META:
            continue
        atomic_n = counts["atomic"]
        sample_n = sum(1 for c in cases if c["module"] == module and "-D-" in c["id"])
        doc = ROOT / META[module][0]
        text = doc.read_text(encoding="utf-8")
        text = re.sub(r"本模块已补充\[\d+个细项\]", f"本模块已补充[{atomic_n}个细项]", text)
        text = re.sub(r"与\[\d+条样本用例\]", f"与[{sample_n}条样本用例]", text)
        doc.write_text(text, encoding="utf-8")

    selftest = ROOT / "验证方案/全模块自测.md"
    text = selftest.read_text(encoding="utf-8")
    for module, counts in by_mod.items():
        if module not in META or module == "RESULT":
            continue
        atomic_n = counts["atomic"]
        sample_n = sum(1 for c in cases if c["module"] == module and "-D-" in c["id"])
        text = re.sub(
            rf"(\*\*{module}\*\*：)\[\d+个细项\]",
            rf"\1[{atomic_n}个细项]",
            text,
        )
        text = re.sub(
            rf"(\*\*{module}\*\*：\[[^\]]+\]\([^)]+\) · )\[\d+条样本用例\]",
            rf"\1[{sample_n}条样本用例]",
            text,
        )
    if "缺失功能补齐" not in text:
        text = text.replace(
            "## 每轮执行步骤",
            "本轮缺口补齐说明见[缺失功能补齐](../模块/缺失功能补齐/README.md)。\n\n## 每轮执行步骤",
        )
    selftest.write_text(text, encoding="utf-8")

    gap = ROOT / "缺失功能.md"
    gap.write_text(
        """# 测试用例缺失功能模块清单

本文原用于登记尚未覆盖的功能。对应源码、功能关系和用例已补入现有清单，并增加[缺失功能补齐](模块/缺失功能补齐/README.md)。

- 清单状态：源码已核实并写入功能/关系/用例；**全部仍为 not-run，自动化未实现**。
- 阅读入口：[补齐索引](模块/缺失功能补齐/README.md)。
- 校验：在 `bklog/web` 执行 `python3 .docs/说明/工具/校验文档.py`。

## 采集、数据接入

| 功能模块 | 补齐后的功能 ID | 原缺失程度 |
| --- | --- | --- |
| 采集项配置 | LOG-COLLECT-D-016、LOG-COLLECT-D-017 | 部分缺失 |
| 采集项分组 | LOG-COLLECT-D-018 | 部分缺失 |
| 添加已有采集项 | LOG-COLLECT-008、LOG-COLLECT-D-019 | 整体缺失 |
| 采集项列表 | LOG-COLLECT-D-020 | 部分缺失 |
| 采集项详情 | LOG-COLLECT-009、LOG-COLLECT-D-021 | 整体缺失 |
| 客户端日志管理 | LOG-CLIENT-D-009 | 部分缺失 |
| 用户日志上传结果 | LOG-CLIENT-D-010 | 部分缺失 |
| 客户端日志检索 | LOG-CLIENT-D-011 | 部分缺失 |
| 数据链路配置 | LOG-SOURCE-D-013 | 部分缺失 |
| 存储集群配置 | LOG-SOURCE-D-014 | 部分缺失 |
| 存储集群接入指引 | LOG-SOURCE-D-015 | 部分缺失 |

## 清洗、脱敏与字段配置

| 功能模块 | 补齐后的功能 ID | 原缺失程度 |
| --- | --- | --- |
| 清洗管理 | LOG-CLEAN-007、LOG-CLEAN-D-015 | 整体缺失 |
| 清洗模板 | LOG-CLEAN-D-016 | 部分缺失 |
| Grok 语法输入 | LOG-CLEAN-D-017 | 部分缺失 |
| 脱敏规则 | LOG-MASK-D-008 | 部分缺失 |
| 脱敏字段配置 | LOG-MASK-D-009 | 部分缺失 |
| 字段模板导出 | LOG-FIELDS-005、LOG-FIELDS-D-009 | 整体缺失 |
| 字段配置导入 | LOG-FIELDS-006、LOG-FIELDS-D-010 | 整体缺失 |
| 字段统计 | LOG-FIELDS-D-011 | 部分缺失 |
| 字段过滤 | LOG-FIELDS-D-012 | 部分缺失 |

## 日志检索、结果与场景

| 功能模块 | 补齐后的功能 ID | 原缺失程度 |
| --- | --- | --- |
| 自动刷新 | LOG-QUERY-007、LOG-QUERY-D-011 | 整体缺失 |
| 索引切换 | LOG-QUERY-D-012 | 部分缺失 |
| 检索语句输入 | LOG-QUERY-D-013 | 部分缺失 |
| SQL 图表查询 | LOG-GRAPH-D-008 | 部分缺失 |
| 索引集选择 | LOG-QUERY-D-014 | 部分缺失 |
| 查询历史 | LOG-QUERY-D-015 | 部分缺失 |
| AI 查询 | LOG-INTEGRATION-D-009 | 部分缺失 |
| 场景与检索类型 | LOG-SCENE-D-009 | 部分缺失 |
| 时间与时区 | LOG-QUERY-D-016 | 部分缺失 |
| 检索更多菜单 | LOG-QUERY-008、LOG-QUERY-D-017 | 整体缺失 |
| 临时分享 | LOG-QUERY-D-018 | 部分缺失 |
| 检索结果状态 | LOG-RESULT-D-08-04 | 部分缺失 |
| 联合检索表头 | LOG-RESULT-D-02-10 | 部分缺失 |
| 关联日志 | LOG-RELATED-D-009 | 部分缺失 |
| 旧版检索页面 | LOG-QUERY-009、LOG-QUERY-D-019 | 整体缺失 |

## 日志聚类与图表分析

| 功能模块 | 补齐后的功能 ID | 原缺失程度 |
| --- | --- | --- |
| 聚类结果 | LOG-CLUSTER-D-012 | 部分缺失 |
| 聚类首次开启 | LOG-CLUSTER-D-013 | 部分缺失 |
| 聚类规则 | LOG-CLUSTER-D-014 | 部分缺失 |
| 聚类策略 | LOG-CLUSTER-D-015 | 部分缺失 |
| 聚类启动与筛选 | LOG-CLUSTER-D-016 | 部分缺失 |
| 聚类模板 | LOG-CLUSTER-D-017 | 部分缺失 |
| 图表结果 | LOG-GRAPH-D-009 | 部分缺失 |

## 索引、归档、提取与导出

| 功能模块 | 补齐后的功能 ID | 原缺失程度 |
| --- | --- | --- |
| 索引快捷配置 | LOG-INDEX-005、LOG-INDEX-D-011 | 整体缺失 |
| 索引基础信息 | LOG-INDEX-006、LOG-INDEX-D-012 | 整体缺失 |
| 物理索引 | LOG-INDEX-007、LOG-INDEX-D-013 | 整体缺失 |
| 新建索引集 | LOG-INDEX-D-014 | 部分缺失 |
| 归档配置 | LOG-ARCHIVE-D-009 | 部分缺失 |
| 归档列表 | LOG-ARCHIVE-D-010 | 部分缺失 |
| 归档回溯 | LOG-ARCHIVE-D-011 | 部分缺失 |
| 日志提取过滤 | LOG-EXTRACT-D-011 | 部分缺失 |
| 提取链路 | LOG-EXTRACT-D-012 | 部分缺失 |
| 提取任务详情 | LOG-EXTRACT-D-013 | 部分缺失 |
| 提取文件路径 | LOG-EXTRACT-D-014 | 部分缺失 |
| 提取策略配置 | LOG-EXTRACT-D-015 | 部分缺失 |
| 提取下载链接 | LOG-EXTRACT-D-016 | 部分缺失 |
| 日志导出 | LOG-EXPORT-D-008 | 部分缺失 |
| 下载历史 | LOG-EXPORT-D-009 | 部分缺失 |

## 全局、收藏、授权、订阅与嵌入能力

| 功能模块 | 补齐后的功能 ID | 原缺失程度 |
| --- | --- | --- |
| 空间选择 | LOG-APP-D-009 | 部分缺失 |
| 页面头部导航 | LOG-APP-007、LOG-APP-D-010 | 整体缺失 |
| 全局设置 | LOG-APP-D-011 | 部分缺失 |
| 全局公告 | LOG-APP-008、LOG-APP-D-012 | 整体缺失 |
| 收藏分组 | LOG-FAVORITE-D-009 | 部分缺失 |
| 收藏栏 | LOG-FAVORITE-005、LOG-FAVORITE-D-010 | 整体缺失 |
| 授权人变更 | LOG-AUTH-004、LOG-AUTH-D-009 | 整体缺失 |
| 订阅报表 | LOG-REPORT-D-009 | 部分缺失 |
| 告警查看 | LOG-INTEGRATION-005、LOG-INTEGRATION-D-010 | 整体缺失 |
| 日志 JSON 大对象展示 | LOG-RESULT-D-03-10 | 部分缺失 |

说明：存储用量折线/柱状/饼图在当前源码中未找到，LOG-INDEX-D-014 按实际进度条实现登记。数据链路切换空间只回写 `bk_biz_id`，无级联重载集群选项。物理索引删除保护位于索引集详情 `removeIndex`，采集详情物理索引表仅展示。JSON 大对象使用 `setTimeout(0)` 分片，未调用 `requestIdleCallback`。
""",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
