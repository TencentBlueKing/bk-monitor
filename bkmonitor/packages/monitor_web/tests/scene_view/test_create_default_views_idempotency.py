"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from types import SimpleNamespace

import pytest

from monitor_web.models.scene_view import SceneViewModel, SceneViewOrderModel
from monitor_web.scene_view.builtin import NormalProcessorMixin
from monitor_web.scene_view.builtin.alert import AlertBuiltinProcessor
from monitor_web.scene_view.builtin.apm import ApmBuiltinProcessor
from monitor_web.scene_view.builtin.collect import CollectBuiltinProcessor
from monitor_web.scene_view.builtin.host import HostBuiltinProcessor
from monitor_web.scene_view.builtin.kubernetes import KubernetesBuiltinProcessor
from monitor_web.scene_view.builtin.uptime_check import UptimeCheckBuiltinProcessor


def _make_view_config(view_id: str, name: str, mode: str = "auto") -> dict:
    return {
        "id": view_id,
        "name": name,
        "mode": mode,
        "variables": [],
        "panels": [],
        "list": [],
        "order": [],
        "options": {},
    }


def test_host_create_default_views_uses_ignore_conflicts(monkeypatch):
    captured = {}

    def fake_bulk_create(objs, **kwargs):
        captured["objs"] = objs
        captured["kwargs"] = kwargs

    monkeypatch.setattr(HostBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(
        HostBuiltinProcessor,
        "builtin_views",
        {
            "host": _make_view_config("host", "Host"),
            "process": _make_view_config("process", "Process"),
        },
    )
    monkeypatch.setattr(SceneViewModel.objects, "bulk_create", fake_bulk_create)

    HostBuiltinProcessor.create_default_views(bk_biz_id=2, scene_id="host", view_type="detail", existed_views=[])

    assert captured["kwargs"] == {"ignore_conflicts": True}
    assert {obj.id for obj in captured["objs"]} == {"host", "process"}


def test_normal_processor_mixin_create_default_views_uses_ignore_conflicts(monkeypatch):
    captured = {}

    class DummyNormalProcessor(NormalProcessorMixin):
        SCENE_ID = "dummy"
        builtin_views = {"dummy-overview": _make_view_config("overview", "Overview")}

        @classmethod
        def load_builtin_views(cls):
            return None

    def fake_bulk_create(objs, **kwargs):
        captured["objs"] = objs
        captured["kwargs"] = kwargs

    monkeypatch.setattr(SceneViewModel.objects, "bulk_create", fake_bulk_create)

    DummyNormalProcessor.create_default_views(bk_biz_id=2, scene_id="dummy", view_type="", existed_views=[])

    assert captured["kwargs"] == {"ignore_conflicts": True}
    assert [obj.id for obj in captured["objs"]] == ["overview"]


def test_kubernetes_create_default_views_uses_ignore_conflicts(monkeypatch):
    captured = {}

    def fake_bulk_create(objs, **kwargs):
        captured["objs"] = objs
        captured["kwargs"] = kwargs

    monkeypatch.setattr(KubernetesBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(
        KubernetesBuiltinProcessor,
        "builtin_views",
        {"kubernetes-pod": _make_view_config("pod", "Pod")},
    )
    monkeypatch.setattr(
        KubernetesBuiltinProcessor,
        "create_default_kubernetes_order",
        classmethod(lambda cls, bk_biz_id, scene_id, view_type: None),
    )
    monkeypatch.setattr(SceneViewModel.objects, "bulk_create", fake_bulk_create)

    KubernetesBuiltinProcessor.create_default_views(
        bk_biz_id=2, scene_id="kubernetes", view_type="detail", existed_view=[]
    )

    assert captured["kwargs"] == {"ignore_conflicts": True}
    assert [obj.id for obj in captured["objs"]] == ["pod"]


def test_apm_create_default_views_uses_ignore_conflicts(monkeypatch):
    captured = {}

    def fake_bulk_create(objs, **kwargs):
        captured["objs"] = objs
        captured["kwargs"] = kwargs

    monkeypatch.setattr(ApmBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(
        ApmBuiltinProcessor,
        "builtin_views",
        {"apm_application-overview": _make_view_config("overview", "Overview")},
    )
    monkeypatch.setattr(
        ApmBuiltinProcessor,
        "create_default_apm_order",
        classmethod(lambda cls, bk_biz_id, scene_id: None),
    )
    monkeypatch.setattr(SceneViewModel.objects, "bulk_create", fake_bulk_create)

    ApmBuiltinProcessor.create_default_views(bk_biz_id=2, scene_id="apm_application", view_type="", existed_views=[])

    assert captured["kwargs"] == {"ignore_conflicts": True}
    assert [obj.id for obj in captured["objs"]] == ["overview"]


def test_collect_create_default_views_uses_get_or_create(monkeypatch):
    captured = {}

    def fake_get_or_create(**kwargs):
        captured["kwargs"] = kwargs
        return SimpleNamespace(**kwargs), True

    monkeypatch.setattr(
        CollectBuiltinProcessor,
        "get_default_view_config",
        classmethod(lambda cls, bk_biz_id, scene_id: _make_view_config("default", "Default")),
    )
    monkeypatch.setattr(SceneViewModel.objects, "get_or_create", fake_get_or_create)

    CollectBuiltinProcessor.create_default_views(
        bk_biz_id=2, scene_id="collect_plugin_1", view_type="detail", existed_views=[]
    )

    assert captured["kwargs"]["bk_biz_id"] == 2
    assert captured["kwargs"]["scene_id"] == "collect_plugin_1"
    assert captured["kwargs"]["type"] == "detail"
    assert captured["kwargs"]["id"] == "default"
    assert captured["kwargs"]["defaults"]["name"] == "Default"
    assert captured["kwargs"]["defaults"]["mode"] == "auto"


def test_uptime_check_create_default_views_uses_get_or_create(monkeypatch):
    captured = {}

    def fake_get_or_create(**kwargs):
        captured["kwargs"] = kwargs
        return SimpleNamespace(**kwargs), True

    monkeypatch.setattr(UptimeCheckBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(UptimeCheckBuiltinProcessor, "task_detail_view", _make_view_config("task", "Task"))
    monkeypatch.setattr(SceneViewModel.objects, "get_or_create", fake_get_or_create)

    UptimeCheckBuiltinProcessor.create_default_views(
        bk_biz_id=2, scene_id="uptime_check", view_type="detail", existed_view=[]
    )

    assert captured["kwargs"]["bk_biz_id"] == 2
    assert captured["kwargs"]["scene_id"] == "uptime_check"
    assert captured["kwargs"]["type"] == "detail"
    assert captured["kwargs"]["id"] == "task"
    assert captured["kwargs"]["defaults"]["name"] == "Task"
    assert captured["kwargs"]["defaults"]["mode"] == "auto"


@pytest.mark.django_db
def test_host_create_default_views_idempotent_on_concurrent_empty_existed_views(monkeypatch):
    monkeypatch.setattr(HostBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(
        HostBuiltinProcessor,
        "builtin_views",
        {
            "host": _make_view_config("host", "Host"),
            "process": _make_view_config("process", "Process"),
        },
    )

    # 模拟两个并发请求在首次访问时均查询到空 existed_views
    HostBuiltinProcessor.create_default_views(bk_biz_id=101, scene_id="host", view_type="detail", existed_views=[])
    HostBuiltinProcessor.create_default_views(bk_biz_id=101, scene_id="host", view_type="detail", existed_views=[])

    view_ids = set(
        SceneViewModel.objects.filter(bk_biz_id=101, scene_id="host", type="detail").values_list("id", flat=True)
    )
    assert view_ids == {"host", "process"}
    assert SceneViewModel.objects.filter(bk_biz_id=101, scene_id="host", type="detail").count() == 2


@pytest.mark.django_db
def test_normal_processor_create_default_views_idempotent_on_concurrent_empty_existed_views(monkeypatch):
    monkeypatch.setattr(AlertBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(
        AlertBuiltinProcessor,
        "builtin_views",
        {"alert-log": _make_view_config("log", "Log")},
    )

    AlertBuiltinProcessor.create_default_views(bk_biz_id=102, scene_id="alert", view_type="", existed_views=[])
    AlertBuiltinProcessor.create_default_views(bk_biz_id=102, scene_id="alert", view_type="", existed_views=[])

    assert list(
        SceneViewModel.objects.filter(bk_biz_id=102, scene_id="alert", type="").values_list("id", flat=True)
    ) == ["log"]


@pytest.mark.django_db
def test_kubernetes_create_default_views_idempotent_on_concurrent_empty_existed_views(monkeypatch):
    monkeypatch.setattr(KubernetesBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(
        KubernetesBuiltinProcessor,
        "builtin_views",
        {
            "kubernetes-pod": _make_view_config("pod", "Pod"),
            "kubernetes-node": _make_view_config("node", "Node"),
        },
    )

    KubernetesBuiltinProcessor.create_default_views(
        bk_biz_id=103, scene_id="kubernetes", view_type="detail", existed_view=[]
    )
    KubernetesBuiltinProcessor.create_default_views(
        bk_biz_id=103, scene_id="kubernetes", view_type="detail", existed_view=[]
    )

    view_ids = set(
        SceneViewModel.objects.filter(bk_biz_id=103, scene_id="kubernetes", type="detail").values_list("id", flat=True)
    )
    assert view_ids == {"pod", "node"}
    assert SceneViewOrderModel.objects.filter(bk_biz_id=103, scene_id="kubernetes", type="detail").count() == 1


@pytest.mark.django_db
def test_apm_create_default_views_idempotent_on_concurrent_empty_existed_views(monkeypatch):
    monkeypatch.setattr(ApmBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(
        ApmBuiltinProcessor,
        "builtin_views",
        {
            "apm_application-overview": _make_view_config("overview", "Overview"),
            "apm_application-service": _make_view_config("service", "Service"),
        },
    )

    ApmBuiltinProcessor.create_default_views(bk_biz_id=104, scene_id="apm_application", view_type="", existed_views=[])
    ApmBuiltinProcessor.create_default_views(bk_biz_id=104, scene_id="apm_application", view_type="", existed_views=[])

    view_ids = set(
        SceneViewModel.objects.filter(bk_biz_id=104, scene_id="apm_application", type="").values_list("id", flat=True)
    )
    assert view_ids == {"overview", "service"}
    assert SceneViewOrderModel.objects.filter(bk_biz_id=104, scene_id="apm_application", type="").count() == 1


@pytest.mark.django_db
def test_collect_create_default_views_idempotent_on_concurrent_empty_existed_views(monkeypatch):
    monkeypatch.setattr(
        CollectBuiltinProcessor,
        "get_default_view_config",
        classmethod(lambda cls, bk_biz_id, scene_id: _make_view_config("default", "Default")),
    )

    CollectBuiltinProcessor.create_default_views(
        bk_biz_id=105, scene_id="collect_plugin_1", view_type="detail", existed_views=[]
    )
    CollectBuiltinProcessor.create_default_views(
        bk_biz_id=105, scene_id="collect_plugin_1", view_type="detail", existed_views=[]
    )

    assert list(
        SceneViewModel.objects.filter(bk_biz_id=105, scene_id="collect_plugin_1", type="detail").values_list(
            "id", flat=True
        )
    ) == ["default"]


@pytest.mark.django_db
def test_uptime_check_create_default_views_idempotent_on_concurrent_empty_existed_views(monkeypatch):
    monkeypatch.setattr(UptimeCheckBuiltinProcessor, "load_builtin_views", classmethod(lambda cls: None))
    monkeypatch.setattr(UptimeCheckBuiltinProcessor, "task_detail_view", _make_view_config("task", "Task"))

    UptimeCheckBuiltinProcessor.create_default_views(
        bk_biz_id=106, scene_id="uptime_check", view_type="detail", existed_view=[]
    )
    UptimeCheckBuiltinProcessor.create_default_views(
        bk_biz_id=106, scene_id="uptime_check", view_type="detail", existed_view=[]
    )

    assert list(
        SceneViewModel.objects.filter(bk_biz_id=106, scene_id="uptime_check", type="detail").values_list(
            "id", flat=True
        )
    ) == ["task"]
