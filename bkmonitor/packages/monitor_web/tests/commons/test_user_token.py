"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from datetime import timedelta

import pytest
from django.db import IntegrityError
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from bkmonitor.models import ApiAuthToken
from bkmonitor.models.token import AuthType
from constants.common import DEFAULT_TENANT_ID
from monitor_web.commons.token import resources
from monitor_web.commons.token.resources import GetApiTokenResource

pytestmark = pytest.mark.django_db(databases="__all__")


def _set_request_user(mocker, username: str) -> None:
    mocker.patch("bkmonitor.utils.user.get_request_username", return_value=username)
    mocker.patch.object(resources, "get_request_username", return_value=username)


def _soft_delete_token(token: ApiAuthToken) -> None:
    ApiAuthToken.origin_objects.filter(pk=token.pk).update(
        is_deleted=True,
        is_enabled=False,
        update_time=timezone.now(),
    )


def _create_user_token(
    mocker, *, username: str, bk_tenant_id: str = DEFAULT_TENANT_ID, name: str | None = None, expire_time
):
    _set_request_user(mocker, username)
    return ApiAuthToken.objects.create(
        name=name or f"{bk_tenant_id}_{username}_user_token",
        create_user=username,
        type=AuthType.User,
        bk_tenant_id=bk_tenant_id,
        namespaces=["biz#all"],
        expire_time=expire_time,
    )


def test_create_and_reuse_valid_user_token(mocker):
    _set_request_user(mocker, "alice")
    before = timezone.now()

    first_token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="alice")
    second_token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="alice")

    assert first_token == second_token
    auth_token = ApiAuthToken.objects.get(
        bk_tenant_id=DEFAULT_TENANT_ID,
        create_user="alice",
        type=AuthType.User,
    )
    assert auth_token.token == first_token
    assert auth_token.name == f"{DEFAULT_TENANT_ID}_alice_user_token"
    assert auth_token.namespaces == ["biz#all"]
    assert auth_token.is_enabled is True
    assert auth_token.is_deleted is False
    assert auth_token.expire_time >= before + timedelta(days=179)
    assert auth_token.is_expired() is False


def test_expired_user_token_rotates_repeatedly(mocker):
    expired = _create_user_token(
        mocker,
        username="alice",
        expire_time=timezone.now() - timedelta(days=1),
    )

    second_token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="alice")

    assert second_token != expired.token
    assert (
        GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="alice") == second_token
    )

    ApiAuthToken.objects.filter(token=second_token).update(expire_time=timezone.now() - timedelta(seconds=10))
    third_token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="alice")

    default_name = f"{DEFAULT_TENANT_ID}_alice_user_token"
    assert list(
        ApiAuthToken.origin_objects.filter(create_user="alice").order_by("pk").values_list("name", "token")
    ) == [
        (default_name, expired.token),
        (f"{default_name}_2", second_token),
        (f"{default_name}_3", third_token),
    ]


def test_valid_user_token_is_reused_when_a_newer_one_expired(mocker):
    valid = _create_user_token(mocker, username="alice", expire_time=timezone.now() + timedelta(days=30))
    _create_user_token(mocker, username="alice", name="alice_newer", expire_time=timezone.now() - timedelta(days=1))

    token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="alice")

    assert token == valid.token


def test_user_token_without_expire_time_is_reused(mocker):
    permanent = _create_user_token(mocker, username="alice", expire_time=None)

    token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="alice")

    assert token == permanent.token


def test_user_token_requires_owner(mocker):
    _set_request_user(mocker, "")

    with pytest.raises(ValidationError):
        GetApiTokenResource().perform_request({"bk_tenant_id": DEFAULT_TENANT_ID, "type": "user"})

    assert not ApiAuthToken.origin_objects.filter(type=AuthType.User).exists()


def test_soft_deleted_user_token_does_not_block_recreation(mocker):
    old = _create_user_token(
        mocker,
        username="carol",
        expire_time=timezone.now() + timedelta(days=30),
    )
    # 撤回接口软删除后的状态，撤回记录之后还要能查到
    _soft_delete_token(old)
    revoked = ApiAuthToken.origin_objects.filter(pk=old.pk).values().get()

    new_token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="carol")

    assert new_token != old.token
    assert ApiAuthToken.origin_objects.filter(pk=old.pk).values().get() == revoked
    active = ApiAuthToken.objects.get(
        bk_tenant_id=DEFAULT_TENANT_ID,
        create_user="carol",
        type=AuthType.User,
    )
    assert active.token == new_token
    assert active.is_enabled is True
    assert active.is_deleted is False
    assert active.is_expired() is False


def test_concurrent_integrity_error_returns_active_token(mocker):
    competing = _create_user_token(
        mocker,
        username="erin",
        expire_time=timezone.now() + timedelta(days=180),
    )
    empty_queryset = ApiAuthToken.objects.none()
    competing_queryset = ApiAuthToken.objects.filter(pk=competing.pk)
    mocker.patch.object(ApiAuthToken.objects, "filter", side_effect=[empty_queryset, competing_queryset])
    create_mock = mocker.patch.object(
        ApiAuthToken.objects, "create", side_effect=IntegrityError("duplicate token name")
    )

    token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="erin")

    assert token == competing.token
    assert create_mock.call_count == 1


def test_unrelated_integrity_error_is_raised(mocker):
    _set_request_user(mocker, "erin")
    create_mock = mocker.patch.object(ApiAuthToken.objects, "create", side_effect=IntegrityError("duplicate token"))

    with pytest.raises(IntegrityError):
        GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="erin")

    assert create_mock.call_count == 1


@pytest.mark.parametrize(("valid_days", "is_deleted"), [(180, False), (-1, False), (180, True), (-1, True)])
def test_name_taken_by_another_owner_keeps_both(mocker, valid_days, is_deleted):
    taken = _create_user_token(
        mocker,
        username="judy_real",
        name=f"{DEFAULT_TENANT_ID}_judy_user_token",
        expire_time=timezone.now() + timedelta(days=valid_days),
    )
    if is_deleted:
        _soft_delete_token(taken)
    before = ApiAuthToken.origin_objects.filter(pk=taken.pk).values().get()

    _set_request_user(mocker, "judy")
    token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="judy")

    assert ApiAuthToken.objects.get(create_user="judy", type=AuthType.User).token == token
    assert ApiAuthToken.origin_objects.filter(pk=taken.pk).values().get() == before


def test_name_collision_with_other_type_or_tenant_keeps_both(mocker):
    other_type = ApiAuthToken.objects.create(
        name=f"{DEFAULT_TENANT_ID}_frank_user_token",
        type=AuthType.AsCode,
        bk_tenant_id=DEFAULT_TENANT_ID,
        namespaces=["biz#2"],
    )
    _soft_delete_token(other_type)

    _set_request_user(mocker, "frank")
    token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="frank")
    assert ApiAuthToken.objects.get(create_user="frank", type=AuthType.User).token == token
    assert ApiAuthToken.origin_objects.filter(pk=other_type.pk, type=AuthType.AsCode, is_deleted=True).exists()

    other_tenant = _create_user_token(
        mocker,
        username="c",
        bk_tenant_id="a_b",
        expire_time=timezone.now() - timedelta(days=1),
    )
    _soft_delete_token(other_tenant)

    _set_request_user(mocker, "b_c")
    token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id="a", username="b_c")
    assert ApiAuthToken.objects.get(create_user="b_c", bk_tenant_id="a", type=AuthType.User).token == token
    assert ApiAuthToken.origin_objects.filter(pk=other_tenant.pk, bk_tenant_id="a_b", is_deleted=True).exists()


def test_token_of_other_type_or_tenant_is_not_returned(mocker):
    _create_user_token(
        mocker,
        username="ivan",
        bk_tenant_id="other",
        expire_time=timezone.now() + timedelta(days=1),
    )
    ApiAuthToken.objects.create(
        name="ivan_as_code",
        create_user="ivan",
        type=AuthType.AsCode,
        bk_tenant_id=DEFAULT_TENANT_ID,
        namespaces=["biz#2"],
    )

    token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=DEFAULT_TENANT_ID, username="ivan")

    created = ApiAuthToken.objects.get(token=token)
    assert (created.type, created.bk_tenant_id, created.create_user) == (AuthType.User, DEFAULT_TENANT_ID, "ivan")


def test_longest_name_can_still_be_renewed(mocker):
    # 默认名称正好占满字段，加序号时要给序号留出位置
    username, bk_tenant_id = "u" * 32, "t" * 20
    expired = _create_user_token(
        mocker,
        username=username,
        bk_tenant_id=bk_tenant_id,
        expire_time=timezone.now() - timedelta(days=1),
    )
    max_length = ApiAuthToken._meta.get_field("name").max_length
    assert len(expired.name) == max_length

    names = [expired.name]
    for index in range(2, 4):
        token = GetApiTokenResource.get_or_create_user_token(bk_tenant_id=bk_tenant_id, username=username)
        renewed = ApiAuthToken.objects.get(token=token)
        assert renewed.name.endswith(f"_{index}") and len(renewed.name) == max_length
        names.append(renewed.name)
        ApiAuthToken.objects.filter(pk=renewed.pk).update(expire_time=timezone.now() - timedelta(days=1))
    assert ApiAuthToken.objects.filter(name__in=names).count() == 3


def test_perform_request_rotates_expired_user_token(mocker):
    expired = _create_user_token(
        mocker,
        username="heidi",
        expire_time=timezone.now() - timedelta(days=1),
    )

    new_token = GetApiTokenResource().perform_request({"bk_tenant_id": DEFAULT_TENANT_ID, "type": "user"})

    assert new_token != expired.token
    active = ApiAuthToken.objects.exclude(pk=expired.pk).get(
        bk_tenant_id=DEFAULT_TENANT_ID,
        create_user="heidi",
        type=AuthType.User,
    )
    assert active.token == new_token
    assert active.is_expired() is False
