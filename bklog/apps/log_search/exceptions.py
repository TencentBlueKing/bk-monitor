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

from django.utils.translation import gettext_lazy as _

from apps.exceptions import BaseException, ErrorCode


# =================================================
# PERM
# =================================================
class BasePermException(BaseException):
    MODULE_CODE = ErrorCode.BKLOG_PERM
    MESSAGE = _("权限异常")


class ProjectIdDoesNotExists(BasePermException):
    ERROR_CODE = "001"
    MESSAGE = _("参数校验异常：项目ID不存在")


# =================================================
# 管理
# =================================================
class BaseAdminException(BaseException):
    ERROR_CODE = "100"
    MESSAGE = _("管理模块异常")


# =================================================
# 管理-接入场景
# =================================================


class ScenarioException(BaseException):
    MODULE_CODE = ErrorCode.BKLOG_SCENARIO
    MESSAGE = _("接入场景异常")


class ScenarioNotSupportedException(ScenarioException):
    ERROR_CODE = "601"
    MESSAGE = _('暂不支持"{scenario_id}"场景的操作')


class ScenarioConnectEsFailException(ScenarioException):
    ERROR_CODE = "602"
    MESSAGE = _('探测ES连通性失败,失败原因："{es_fail_reason}"')


class ScenarioEsClientConnectException(ScenarioException):
    ERROR_CODE = "603"
    MESSAGE = _("EsClient链接失败")


class ScenarioQueryIndexFailException(ScenarioException):
    ERROR_CODE = "604"
    MESSAGE = _('EsClient查询index失败,失败原因:"{es_fail_reason}"')


# =================================================
# 管理-数据源
# =================================================
class BaseSourceException(BaseException):
    MODULE_CODE = ErrorCode.BKLOG_SOURCE
    MESSAGE = _("数据源模块异常")


class SourceDuplicateException(BaseSourceException):
    ERROR_CODE = "201"
    MESSAGE = _('该项目下已存在名称为"{source_name}"的数据源')


class SourceDoseNotExistException(BaseSourceException):
    ERROR_CODE = "202"
    MESSAGE = _("数据源不存在")


class SourceNotAllowEditableException(BaseSourceException):
    ERROR_CODE = "203"
    MESSAGE = _("此数据源不允许编辑")


class SourceConnectException(BaseSourceException):
    ERROR_CODE = "204"
    MESSAGE = _("ES服务器连接异常")


class SourceNotAllowDeleteException(BaseSourceException):
    ERROR_CODE = "205"
    MESSAGE = _("此数据源已有关联的索引集，无法直接删除")


# =================================================
# 管理-索引集
# =================================================


class BaseIndexSetException(BaseException):
    MODULE_CODE = ErrorCode.BKLOG_INDEX_SET
    MESSAGE = _("索引集模块异常")


class IndexSetDoseNotExistException(BaseIndexSetException):
    ERROR_CODE = "301"
    MESSAGE = _("索引集不存在")


class IndexDoseNotExistInBkDataException(BaseIndexSetException):
    ERROR_CODE = "302"
    MESSAGE = _('索引"{result_table_id}"在数据平台中不存在')


class IndexSetNameDuplicateException(BaseIndexSetException):
    ERROR_CODE = "305"
    MESSAGE = _('该项目下已存在名称为"{index_set_name}"的数据集')


class IndexDoseNotExistInEsException(BaseIndexSetException):
    ERROR_CODE = "306"
    MESSAGE = _('索引"{result_table_id}"在此ES中不存在')


class ResultTableIdDuplicateException(BaseIndexSetException):
    ERROR_CODE = "307"
    MESSAGE = _('该索引集下已存在"{result_table_id}"结果表')


class FieldsConsistencyException(BaseIndexSetException):
    ERROR_CODE = "308"
    MESSAGE = _("索引字段不一致，无法添加索引到同一个索引集中")


class IndexDuplicateException(BaseIndexSetException):
    ERROR_CODE = "309"
    MESSAGE = _("索引已存在，请勿添加相同索引")


class IndexCrossBusinessException(BaseIndexSetException):
    ERROR_CODE = "310"
    MESSAGE = _("索引集不支持跨业务")


class IndexResultTableApiException(BaseIndexSetException):
    ERROR_CODE = "311"
    MESSAGE = _("获取结果表信息失败")


class IndexCrossClusterException(BaseIndexSetException):
    ERROR_CODE = "312"
    MESSAGE = _("索引集不支持跨集群")


class IndexListDataException(BaseIndexSetException):
    ERROR_CODE = "313"
    MESSAGE = _("索引列表数据异常")


class IndexTraceNotAcceptException(BaseIndexSetException):
    ERROR_CODE = "314"
    MESSAGE = _("索引列表不满足Trace要求")


class IndexTraceProjectIDException(BaseIndexSetException):
    ERROR_CODE = "315"
    MESSAGE = _("项目ID不存在无法搜索TRACE类型索引集")


class FieldsTypeConsistencyException(BaseIndexSetException):
    ERROR_CODE = "316"
    MESSAGE = _("索引字段{field_type}类型不一致，无法添加索引到同一个索引集中")


class FieldsDateNotExistException(BaseIndexSetException):
    ERROR_CODE = "317"
    MESSAGE = _("索引缺少时间字段，无法添加索引到同一个索引集中")


class FieldsDateNotSameException(BaseIndexSetException):
    ERROR_CODE = "318"
    MESSAGE = _("索引时间字段不同，无法添加索引到同一个索引集中")


class FieldsDateTypeNotSameException(BaseIndexSetException):
    ERROR_CODE = "319"
    MESSAGE = _("索引时间字段类型不同，无法添加索引到同一个索引集中")


class MappingEmptyException(BaseIndexSetException):
    ERROR_CODE = "320"
    MESSAGE = _("索引{result_table_id} mapping信息查询结果为空")


class IndexSetSourceException(BaseIndexSetException):
    ERROR_CODE = "321"
    MESSAGE = _("您没有此索引集的编辑权限")


class IndexSetNotEmptyException(BaseIndexSetException):
    ERROR_CODE = "322"
    MESSAGE = _("索引集不能为空集")


class IndexSetNotHaveConflictIndex(BaseIndexSetException):
    ERROR_CODE = "323"
    MESSAGE = _("索引集中的索引字段不能有冲突")


class DesensitizeConfigDoseNotExistException(BaseIndexSetException):
    ERROR_CODE = "324"
    MESSAGE = _("脱敏配置不存在")


class DesensitizeConfigCreateOrUpdateException(BaseIndexSetException):
    ERROR_CODE = "325"
    MESSAGE = _("创建或者更新索引集脱敏配置失败：{e}")


class DesensitizeRuleException(BaseIndexSetException):
    ERROR_CODE = "326"
    MESSAGE = _("[{field_name}] 选定的脱敏规则 [ID:{rule_id}] 不存在或未启用")


class IndexSetTagNotExistException(BaseIndexSetException):
    ERROR_CODE = "327"
    MESSAGE = _("标签 [ID:{tag_id}] 不存在")


class IndexSetInnerTagOperatorException(BaseIndexSetException):
    ERROR_CODE = "328"
    MESSAGE = _("内置标签不允许操作")


class IndexSetTagNameExistException(BaseIndexSetException):
    ERROR_CODE = "329"
    MESSAGE = _("标签名称: [{name}] 已存在")


class IndexSetAliasSettingsException(BaseIndexSetException):
    ERROR_CODE = "330"
    MESSAGE = _("别名冲突: {conflict_info}")


class ParentIndexSetNotExistException(BaseIndexSetException):
    ERROR_CODE = "331"
    MESSAGE = _("归属索引集 [ID:{parent_index_set_id}] 不存在")


class IndexGroupNotExistException(BaseIndexSetException):
    ERROR_CODE = "332"
    MESSAGE = _("索引组不存在")


class DuplicateIndexGroupException(BaseIndexSetException):
    ERROR_CODE = "333"
    MESSAGE = _("该业务下已存在名称为 [{index_set_name}] 的索引集")


class ChildIndexSetNotExistException(BaseIndexSetException):
    ERROR_CODE = "334"
    MESSAGE = _("子索引集 [ID:{child_index_set_id}] 不存在")


class PlatformIndexRouterSyncException(BaseIndexSetException):
    ERROR_CODE = "335"
    MESSAGE = _("平台级索引集 [ID:{index_set_ids}] 路由下发失败，请重试")


class GrepRouteTargetTableNotReadyException(ValueError):
    """Grep 路由枚举不到可确认目标表时抛出，用于与元数据查询异常区分。"""

    MESSAGE = "grep route has no confirmable target tables"


# =================================================
# 管理-检索
# =================================================


class BaseSearchException(BaseException):
    MODULE_CODE = ErrorCode.BKLOG_SEARCH
    MESSAGE = _("检索模块异常")


class BaseSearchIndexSetException(BaseException):
    ERROR_CODE = "401"
    MESSAGE = _('找不到索引集"{index_set_id}"的相关信息')


class BaseSearchIndexSetTimeFieldException(BaseException):
    ERROR_CODE = "402"
    MESSAGE = _('找不到索引集"{index_set_id}"的时间字段信息，无法进行检索')


class BaseSearchTimeTranslateException(BaseException):
    ERROR_CODE = "403"
    MESSAGE = _("将时间字段转换成handler接口可用格式失败")


class BaseSearchKeyWordException(BaseException):
    ERROR_CODE = "404"
    MESSAGE = _("参数中没有keyword")


class BaseSearchStartPointException(BaseException):
    ERROR_CODE = "405"
    MESSAGE = _("参数中没有开始指针")


class BaseSearchScenarioException(BaseException):
    ERROR_CODE = "406"
    MESSAGE = _("场景选择错误")


class BaseSearchGseIndexNoneException(BaseException):
    ERROR_CODE = "407"
    MESSAGE = _("查询上下文需要gseindex相关信息")


class BaseSearchConnectFailException(BaseSearchException):
    ERROR_CODE = "408"
    MESSAGE = _("链接到ES数据源失败")


class BaseSearchParamNotExistException(BaseSearchException):
    ERROR_CODE = "409"
    MESSAGE = _("添加用户index字段时缺少相关参数")


class BaseSearchFieldsFailException(BaseSearchException):
    ERROR_CODE = "410"
    MESSAGE = _("查询ES中索引下的fields字段失败,失败原因{fail_reason}")


class BaseSearchIndexSetDataDoseNotExists(BaseSearchException):
    ERROR_CODE = "411"
    MESSAGE = _("索引集【{index_set_id}】没有已审批通过的索引信息")


class BaseSearchQueryBuilderException(BaseSearchException):
    ERROR_CODE = "412"
    MESSAGE = _("构建查询参数失败")


class BaseSearchResultAnalyzeException(BaseException):
    ERROR_CODE = "413"
    MESSAGE = _("不需要输出")


class BaseSearchDictException(BaseException):
    ERROR_CODE = "414"
    MESSAGE = _("search dict empty错误{search_dict}")


class BaseSearchSortListException(BaseException):
    ERROR_CODE = "415"
    MESSAGE = _("该字段{sort_item}不支持排序")


class SearchGetSchemaException(BaseSearchException):
    ERROR_CODE = "416"
    MESSAGE = _("拉取schema错误{index}")


class SearchIndexNoTimeFieldException(BaseException):
    ERROR_CODE = "417"
    MESSAGE = _("Trace查询time field不存在")


class SearchExceedMaxSizeException(BaseException):
    ERROR_CODE = "418"
    MESSAGE = _("超出最大查询数量：{size}")


class SearchUnKnowTimeFieldType(BaseException):
    ERROR_CODE = "419"
    MESSAGE = _("未知的时间字段类型")


class SearchUnKnowTimeField(BaseException):
    ERROR_CODE = "420"
    MESSAGE = _("未知的时间字段/时间字段类型/时间字段单位")


class UnauthorizedResultTableException(BaseSearchException):
    ERROR_CODE = "421"
    MESSAGE = _("用户无结果表 {result_tables} 的管理权限，无法添加到索引集中")


class SearchIndicesNotExists(BaseException):
    ERROR_CODE = "422"
    MESSAGE = _("[{index_set_name}]: 索引集对应的物理索引不存在")


class FavoriteSearchNotExists(BaseException):
    ERROR_CODE = "423"
    MESSAGE = _("收藏查询不存在")


class DateHistogramException(BaseException):
    ERROR_CODE = "424"
    MESSAGE = _("索引集【{index_set_id}】聚合查询异常：{err}")


class FavoriteNotExistException(BaseException):
    ERROR_CODE = "425"
    MESSAGE = _("收藏不存在")


class FavoriteAlreadyExistException(BaseException):
    ERROR_CODE = "426"
    MESSAGE = _("分组下已存在相同收藏名")


class FavoriteVisibleTypeNotAllowedModifyException(BaseException):
    ERROR_CODE = "426"
    MESSAGE = _("收藏可见类型不允许修改")


class FavoriteNotAllowedAccessException(BaseException):
    ERROR_CODE = "427"
    MESSAGE = _("无权限访问该收藏配置")


class FavoriteGroupNotExistException(BaseException):
    ERROR_CODE = "430"
    MESSAGE = _("收藏组不存在")


class FavoriteGroupAlreadyExistException(BaseException):
    ERROR_CODE = "431"
    MESSAGE = _("收藏组已存在")


class FavoriteGroupNotAllowedModifyException(BaseException):
    ERROR_CODE = "432"
    MESSAGE = _("个人收藏组不允许修改")


class FavoriteGroupNotAllowedDeleteException(BaseException):
    ERROR_CODE = "433"
    MESSAGE = _("只有公开收藏组可以删除")


class IndexSetFieldsConfigNotExistException(BaseException):
    ERROR_CODE = "434"
    MESSAGE = _("索引集字段配置不存在")


class DefaultConfigNotAllowedDelete(BaseException):
    ERROR_CODE = "435"
    MESSAGE = _("默认索引集字段配置不允许删除")


class IndexSetFieldsConfigAlreadyExistException(BaseException):
    ERROR_CODE = "436"
    MESSAGE = _("索引集字段配置名称已存在")


class IntegerMaxErrorException(BaseException):
    ERROR_CODE = "437"
    MESSAGE = _("{num} 超出数值最大范围, 请输入合法数值")


class IntegerErrorException(BaseException):
    ERROR_CODE = "438"
    MESSAGE = _("{num} 不是一个合法的数值, 请输入合法数值")


class UnionSearchFieldsFailException(BaseSearchException):
    ERROR_CODE = "439"
    MESSAGE = _("联合检索获取索引Mapping字段信息失败")


class UnionSearchErrorException(BaseSearchException):
    ERROR_CODE = "440"
    MESSAGE = _("索引集[{index_set_id}]查询失败, 原因: {e}")


class MultiSearchErrorException(BaseSearchException):
    ERROR_CODE = "441"
    MESSAGE = _("跨集群检索结果处理异常")


class FavoriteUnionSearchNotExistException(BaseException):
    ERROR_CODE = "442"
    MESSAGE = _("收藏组合不存在")


class FavoriteUnionSearchAlreadyExistException(BaseException):
    ERROR_CODE = "443"
    MESSAGE = _("收藏组合名称: [{name}]已存在")


class UserIndexSetSearchHistoryNotExistException(BaseException):
    ERROR_CODE = "444"
    MESSAGE = _("历史记录不存在")


class GetMultiResultFailException(BaseException):
    ERROR_CODE = "445"
    MESSAGE = _("字段数量[{field_name}]查询失败 原因: {e}")


class MultiFieldsErrorException(BaseSearchException):
    ERROR_CODE = "446"
    MESSAGE = _("跨集群获取字段结果处理异常")


class LogSearchException(BaseSearchException):
    ERROR_CODE = "447"
    MESSAGE = _("日志检索异常, 原因: {e}")


class DataIDNotExistException(BaseException):
    ERROR_CODE = "448"
    MESSAGE = _("DataID({bk_data_id}) 未能找到关联的索引集")


class ESQuerySyntaxException(BaseSearchException):
    ERROR_CODE = "449"
    MESSAGE = _("日志检索失败，请检查检索语句是否正确")


class HighlightException(BaseSearchException):
    ERROR_CODE = "450"
    MESSAGE = _("日志检索失败，字段({field_name})内容过长导致高亮异常，请联系 BK 助手处理")


class FieldNoMappingException(BaseSearchException):
    ERROR_CODE = "451"
    MESSAGE = _("日志检索失败，排序字段({field_name})不存在，请调整排序配置后重试")


class UnsupportedOperationException(BaseSearchException):
    ERROR_CODE = "452"
    MESSAGE = _("日志检索失败，字段({field_name})不支持排序和聚合，请确保该字段已被设置为聚合字段")


class QueryServerUnavailableException(BaseSearchException):
    ERROR_CODE = "453"
    MESSAGE = _("日志检索失败，存储集群请求超时，请稍后重试或联系 BK 助手确认集群状态")


class IndexMappingEmptyException(BaseSearchException):
    ERROR_CODE = "454"
    MESSAGE = _("日志检索失败，索引({result_table_id}) mapping 信息为空")


class TooManyBucketsException(BaseSearchException):
    ERROR_CODE = "455"
    MESSAGE = _("日志检索失败，维度组合数量过多，请减少维度字段数量或缩短查询时间范围后重试")


class ParseDateFieldException(BaseSearchException):
    ERROR_CODE = "456"
    MESSAGE = _("日志检索失败，解析日期字段失败，请检查日期字段格式")


class GetAllFieldsException(BaseSearchException):
    ERROR_CODE = "457"
    MESSAGE = _("索引集({index_set_id}),获取字段信息异常, 原因: {e}")


# =================================================
# 导出
# =================================================


class OverAsyncExportMaxCount(BaseException):
    ERROR_CODE = "502"
    MESSAGE = _("超过异步导出最大条数限制{max_async_export_count}")


class CouldNotFindTemplateException(BaseException):
    ERROR_CODE = "503"
    MESSAGE = _("无法找到{template_name}{language}相关模板")


class PreCheckAsyncExportException(BaseException):
    ERROR_CODE = "504"
    MESSAGE = _("创建异步导出任务前置检查失败,请检查索引集字段配置")


class BKBaseExportException(BaseException):
    ERROR_CODE = "505"
    MESSAGE = _("计算平台索引集暂不支持快速下载")


class DuplicateUnifyQueryExportException(BaseException):
    ERROR_CODE = "506"
    MESSAGE = _("已有相同检索参数正在下载中，请勿重复下载")


class PreCheckSortFieldException(BaseSearchException):
    ERROR_CODE = "507"
    MESSAGE = _("导出失败，字段({fields})不支持排序")


class AsyncExportTaskNotFoundException(BaseException):
    ERROR_CODE = "508"
    MESSAGE = _("异步导出任务不存在或无权限下载")


class AsyncExportTaskNotDownloadableException(BaseException):
    ERROR_CODE = "509"
    MESSAGE = _("异步导出任务暂不可下载")


class ConcurrentExportLimitException(BaseException):
    ERROR_CODE = "511"
    MESSAGE = _("当前有多个导出任务正在下载中，同时可进行的任务数不得超过 {limit_count} 个，请稍后重试")


class AsyncExportRequestBusyException(BaseException):
    ERROR_CODE = "512"
    MESSAGE = _("当前有导出任务正在创建中，请稍后重试")


# =================================================
# Scene Search Fields Config
# =================================================


class SceneFieldsConfigNotExistException(BaseException):
    ERROR_CODE = "508"
    MESSAGE = _("场景字段配置不存在")


class SceneFieldsConfigAlreadyExistException(BaseException):
    ERROR_CODE = "509"
    MESSAGE = _("场景字段配置名称已存在")


class SceneDefaultConfigNotAllowedDelete(BaseException):
    ERROR_CODE = "510"
    MESSAGE = _("默认场景字段配置不允许删除")


# =================================================
# JWT
# =================================================


class BkJwtClientException(BasePermException):
    ERROR_CODE = "901"
    MESSAGE = _("请升级blueapps至最新版本")


class BkJwtVerifyException(BasePermException):
    ERROR_CODE = "902"
    MESSAGE = _("获取JWT信息异常")


class BkJwtVerifyFailException(BasePermException):
    ERROR_CODE = "903"
    MESSAGE = _("JWT校验失败")


class TokenMissingException(BasePermException):
    ERROR_CODE = "904"
    MESSAGE = _("请求中缺少token或token为空")


class TokenInvalidException(BasePermException):
    ERROR_CODE = "905"
    MESSAGE = _("token无效")


class SettingMenuException(BasePermException):
    ERROR_CODE = "1001"
    MESSAGE = _("配置中menu对象异常")


class FunctionGuideException(BaseException):
    ERROR_CODE = "1002"
    MESSAGE = _("不存在该功能引导")


# =================================================
# 图表分析
# =================================================


class IndexSetDorisQueryException(BaseException):
    ERROR_CODE = "1004"
    MESSAGE = _("该索引集不支持doris查询")


class SQLQueryException(BaseException):
    ERROR_CODE = "1005"
    MESSAGE = _("SQL查询异常: {name}")


class SQLParserException(BaseException):
    ERROR_CODE = "1006"
    MESSAGE = _("SQL解析异常: {name}")


# =================================================
# 用户自定义配置
# =================================================


class UserCustomConfigNotExistException(BaseException):
    ERROR_CODE = "1101"
    MESSAGE = _("用户自定义配置不存在")
