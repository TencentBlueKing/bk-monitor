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

from bkm_space.utils import space_uid_to_bk_biz_id

"""
DRF 插件
"""
from functools import wraps  # noqa
from typing import List  # noqa
from collections.abc import Callable

from django.conf import settings  # noqa
from iam import Resource  # noqa
from rest_framework import permissions  # noqa
from rest_framework.exceptions import PermissionDenied

from ..exceptions import NotHaveInstanceIdError  # noqa
from . import Permission  # noqa
from .actions import ActionEnum, ActionMeta  # noqa
from .resources import ResourceEnum, ResourceMeta  # noqa
from apps.log_search.utils import get_search_request_scope


class IAMPermission(permissions.BasePermission):
    def __init__(self, actions: list[ActionMeta], resources: list[Resource] = None):
        self.actions = actions
        self.resources = resources or []

    def has_permission(self, request, view):
        """
        Return `True` if permission is granted, `False` otherwise.
        """
        # 跳过权限校验
        if settings.IGNORE_IAM_PERMISSION:
            return True

        if not self.actions:
            return True

        client = Permission()
        for action in self.actions:
            client.is_allowed(
                action=action,
                resources=self.resources,
                raise_exception=True,
            )
        return True

    def has_object_permission(self, request, view, obj):
        """
        Return `True` if permission is granted, `False` otherwise.
        """
        # 跳过权限校验
        if settings.IGNORE_IAM_PERMISSION:
            return True
        return self.has_permission(request, view)


class BusinessActionPermission(IAMPermission):
    """
    关联业务的动作权限检查
    """

    def __init__(self, actions: list[ActionMeta], space_uid=None):
        self.space_uid = space_uid
        super().__init__(actions)

    @classmethod
    def fetch_biz_id_by_request(cls, request):
        bk_biz_id = request.data.get("bk_biz_id", 0) or request.query_params.get("bk_biz_id", 0)
        return bk_biz_id

    def has_permission(self, request, view):
        if self.space_uid:
            bk_biz_id = space_uid_to_bk_biz_id(self.space_uid)
        else:
            bk_biz_id = self.fetch_biz_id_by_request(request)
        if not bk_biz_id:
            return True
        self.resources = [ResourceEnum.BUSINESS.create_instance(bk_biz_id)]
        return super().has_permission(request, view)

    def has_object_permission(self, request, view, obj):
        # 先查询对象中有没有业务ID相关属性
        bk_biz_id = None
        if hasattr(obj, "space_uid"):
            bk_biz_id = space_uid_to_bk_biz_id(obj.space_uid)
        elif hasattr(obj, "bk_biz_id"):
            bk_biz_id = obj.bk_biz_id
        if bk_biz_id:
            self.resources = [ResourceEnum.BUSINESS.create_instance(bk_biz_id)]
            return super().has_object_permission(request, view, obj)
        # 没有就尝试取请求的业务ID
        return self.has_permission(request, view)


class ViewBusinessPermission(BusinessActionPermission):
    """
    业务访问权限检查
    """

    def __init__(self):
        super().__init__([ActionEnum.VIEW_BUSINESS])


class InstanceActionPermission(IAMPermission):
    """
    关联其他资源的权限检查
    """

    def __init__(self, actions: list[ActionMeta], resource_meta: ResourceMeta):
        self.resource_meta = resource_meta
        super().__init__(actions)

    def has_permission(self, request, view):
        # 跳过权限校验
        if settings.IGNORE_IAM_PERMISSION:
            return True
        instance_id = view.kwargs[self.get_look_url_kwarg(view)]
        self.resources = [self.resource_meta.create_instance(instance_id)]
        return super().has_permission(request, view)

    def get_look_url_kwarg(self, view):
        # Perform the lookup filtering.
        lookup_url_kwarg = view.lookup_url_kwarg or view.lookup_field

        assert lookup_url_kwarg in view.kwargs, (
            f"Expected view {self.__class__.__name__} to be called with a URL keyword argument "
            f'named "{lookup_url_kwarg}". Fix your URL conf, or set the `.lookup_field` '
            "attribute on the view correctly."
        )
        return lookup_url_kwarg


class PlatformAwareIndexSearchPermission(InstanceActionPermission):
    """
    平台级索引集检索鉴权：跨空间入口用请求方业务拼 IAM path，沿用 SEARCH_LOG，不新增动作。
    """

    def __init__(self, *args, iam_instance_id_key=None, **kwargs):
        self.iam_instance_id_key = iam_instance_id_key
        super().__init__(*args, **kwargs)

    def get_instance_id(self, request, view):
        if not self.iam_instance_id_key:
            return view.kwargs[self.get_look_url_kwarg(view)]
        data = request.query_params if request.method == "GET" else request.data
        instance_id = data.get(self.iam_instance_id_key) or view.kwargs.get(self.iam_instance_id_key)
        if instance_id is None:
            raise NotHaveInstanceIdError
        return instance_id

    def has_permission(self, request, view):
        if settings.IGNORE_IAM_PERMISSION:
            return True
        instance_id = self.get_instance_id(request, view)
        return self.has_index_permission(request, instance_id)

    def has_index_permission(self, request, instance_id, scope=None):
        if settings.IGNORE_IAM_PERMISSION:
            return True
        from apps.log_search.models import LogIndexSet

        # 非 None 表示本次是跨空间检索，需要在标准鉴权之外再要求该业务下的不限实例授权
        unlimited_required_biz_id = None
        try:
            index_set = LogIndexSet.objects.get(pk=instance_id)
        except LogIndexSet.DoesNotExist:
            resource = self.resource_meta.create_instance(instance_id)
        else:
            request_bk_biz_id, request_space_uid = scope if scope is not None else get_search_request_scope(request)
            bk_biz_id, search_space_uid = LogIndexSet.resolve_search_scope(
                index_set, request_bk_biz_id, request_space_uid
            )
            if index_set.is_platform_index:
                if bk_biz_id is None or not search_space_uid:
                    raise PermissionDenied("平台级索引集检索缺少请求空间")
                if not LogIndexSet.is_platform_index_visible_to_space(index_set, search_space_uid):
                    raise PermissionDenied("当前空间不在平台级索引集的可见范围内")
                # 传入非空 attribute 后 Indices 不再回查归属业务；name/id 一并带上，
                # 避免申请权限页索引集名称为空（同 scene_search 的处理）
                resource = self.resource_meta.create_simple_instance(
                    instance_id,
                    {
                        "bk_biz_id": bk_biz_id,
                        "id": str(instance_id),
                        "name": index_set.index_set_name,
                    },
                )
                if search_space_uid != index_set.space_uid:
                    unlimited_required_biz_id = bk_biz_id
            else:
                resource = self.resource_meta.create_instance(instance_id)
        self.resources = [resource]
        # 先跑标准鉴权，完全没有权限的用户由它抛出带申请链接的异常，保住申请权限跳转
        result = super(InstanceActionPermission, self).has_permission(request, None)
        if unlimited_required_biz_id is not None:
            # 分发到别的空间后，这个索引集在对方权限中心的实例列表里根本选不到，单独授权它就等于
            # 绕开「该用户是否被信任看这个空间的日志」，所以跨空间必须再要求一次空间级不限实例授权。
            # 归属空间不受此限：索引集在自己空间能正常选到，实例级授权是正当授权方式。
            self._assert_unlimited_search_in_space(unlimited_required_biz_id)
        return result

    def _assert_unlimited_search_in_space(self, bk_biz_id):
        client = Permission()
        for action in self.actions:
            if not client.has_unlimited_action_in_space(action, bk_biz_id, self.resource_meta):
                raise PermissionDenied("跨空间检索平台级索引集需要该空间下不限索引集的权限")


class InstanceActionForDataPermission(InstanceActionPermission):
    def __init__(self, iam_instance_id_key, *args, get_instance_id: Callable = lambda _id: _id):
        self.iam_instance_id_key = iam_instance_id_key
        self.get_instance_id = get_instance_id
        super().__init__(*args)

    def has_permission(self, request, view):
        if request.method == "GET":
            data = request.query_params
        else:
            data = request.data
        instance_id = data.get(self.iam_instance_id_key) or view.kwargs.get(self.get_look_url_kwarg(view))
        if instance_id is None:
            raise NotHaveInstanceIdError
        self.resources = [self.resource_meta.create_instance(self.get_instance_id(instance_id))]
        return super(InstanceActionPermission, self).has_permission(request, view)


class BatchIAMPermission(IAMPermission):
    """IAM实例列表批量鉴权"""

    def __init__(self, iam_instance_ids_key, actions: list[ActionMeta], resource_meta: ResourceMeta):
        self.resource_meta = resource_meta
        self.iam_instance_ids_key = iam_instance_ids_key
        super().__init__(actions)

    def has_permission(self, request, view):
        # 跳过权限校验
        if settings.IGNORE_IAM_PERMISSION:
            return True

        if request.method == "GET":
            data = request.query_params
        else:
            data = request.data

        instance_ids = data.get(self.iam_instance_ids_key) or view.kwargs.get(self.iam_instance_ids_key)
        if not instance_ids:
            raise NotHaveInstanceIdError

        self.resources = [self.resource_meta.create_instance(instance_id) for instance_id in instance_ids]
        if not self.actions:
            return True

        # 同类型的多个实例必须每个单独成组：单点 is_allowed 的语义是“一个动作 + 一次判定所需的关联资源”，
        # 同类型资源在两代实现里都只会有一个参与求值（V4 取首个，V3 SDK 的 ObjectSet 按类型存放导致后者覆盖前者），
        # 直接把列表塞进去会让列表中其余实例完全跳过校验。
        Permission().batch_is_allowed(
            self.actions,
            [[resource] for resource in self.resources],
            raise_exception=True,
        )
        return True


def insert_permission_field(
    actions: list[ActionMeta],
    resource_meta: ResourceMeta,
    id_field: Callable = lambda item: item["id"],
    data_field: Callable = lambda data_list: data_list,
    always_allowed: Callable = lambda item: False,
    many: bool = True,
):
    """
    数据返回后，插入权限相关字段
    :param actions: 动作列表
    :param resource_meta: 资源类型
    :param id_field: 从结果集获取ID字段的方式
    :param data_field: 从response.data中获取结果集的方式
    :param always_allowed: 满足一定条件进行权限豁免
    :param many: 是否为列表数据
    """

    def wrapper(view_func):
        @wraps(view_func)
        def wrapped_view(*args, **kwargs):
            response = view_func(*args, **kwargs)

            result_list = data_field(response.data)
            if not many:
                result_list = [result_list]

            resources = []
            for item in result_list:
                if not id_field(item):
                    continue
                attribute = {}
                if "bk_biz_id" in item:
                    attribute["bk_biz_id"] = item["bk_biz_id"]
                if "space_uid" in item:
                    attribute["space_uid"] = item["space_uid"]

                resources.append(
                    [resource_meta.create_simple_instance(instance_id=id_field(item), attribute=attribute)]
                )

            if not resources:
                return response

            if settings.IGNORE_IAM_PERMISSION:
                for item in result_list:
                    item.setdefault("permission", {})
                    item["permission"].update({action.id: True for action in actions})
                return response

            permission_result = Permission().batch_is_allowed(actions, resources)

            for item in result_list:
                origin_instance_id = id_field(item)
                if not origin_instance_id:
                    # 如果拿不到实例ID，则不处理
                    continue
                instance_id = str(origin_instance_id)
                item.setdefault("permission", {})
                item["permission"].update(permission_result[instance_id])

                if always_allowed(item):
                    # 权限豁免
                    for action_id in item["permission"]:
                        item["permission"][action_id] = True

            return response

        return wrapped_view

    return wrapper
