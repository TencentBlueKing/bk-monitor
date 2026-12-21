# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import base64
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from types import SimpleNamespace
from unittest import TestCase, mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import (
    FileResponse,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseNotModified,
)
from rest_framework import exceptions as drf_exceptions
from rest_framework.authentication import SessionAuthentication

from bkmonitor.utils.archive import (
    ArchiveLimitError,
    extract_archive_to_dir,
    iter_archive_files,
)


def _make_tar_gz(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name=name)
            if isinstance(data, bytes):
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                info.type = data["type"]
                info.size = data.get("size", 0)
                if "linkname" in data:
                    info.linkname = data["linkname"]
                payload = data.get("payload")
                tar.addfile(info, io.BytesIO(payload) if payload is not None else None)
    buf.seek(0)
    return buf


def _make_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    buf.seek(0)
    return buf


class TestArchiveBounds(TestCase):
    def test_iter_and_extract_valid_tar_and_zip(self):
        tar_buf = _make_tar_gz(
            [
                ("./configs/rule/a.yaml", b"name: a\n"),
                ("configs/notice/b.json", b"{}"),
                ("other/skip.txt", b"ignored"),
            ]
        )
        items = list(iter_archive_files(tar_buf, mode="r:gz"))
        self.assertEqual(len(items), 3)

        tmp_dir = tempfile.mkdtemp()
        try:
            tar_buf.seek(0)
            extracted = extract_archive_to_dir(tar_buf, tmp_dir, mode="r:gz")
            self.assertEqual(extracted, ["configs/rule/a.yaml", "configs/notice/b.json", "other/skip.txt"])
            with open(os.path.join(tmp_dir, "configs", "rule", "a.yaml"), "rb") as fh:
                self.assertEqual(fh.read(), b"name: a\n")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        zip_buf = _make_zip([("configs/rule/a.yaml", b"ok"), ("configs/dir/", b"")])
        zip_items = list(iter_archive_files(zip_buf, is_zip=True))
        self.assertEqual(zip_items, [("configs/rule/a.yaml", b"ok")])

    def test_rejects_excess_bytes_and_members(self):
        tar_buf = _make_tar_gz([("a.txt", b"123456"), ("b.txt", b"123456")])
        with self.assertRaises(ArchiveLimitError):
            list(iter_archive_files(tar_buf, mode="r:gz", max_bytes=10))

        tar_buf.seek(0)
        with self.assertRaises(ArchiveLimitError):
            list(iter_archive_files(tar_buf, mode="r:gz", max_members=1))

        zip_buf = _make_zip([("a.txt", b"123456"), ("b.txt", b"123456")])
        with self.assertRaises(ArchiveLimitError):
            list(iter_archive_files(zip_buf, is_zip=True, max_bytes=10))

        zip_buf.seek(0)
        with self.assertRaises(ArchiveLimitError):
            list(iter_archive_files(zip_buf, is_zip=True, max_members=1))

        zip_buf.seek(0)
        with self.assertRaises(ArchiveLimitError):
            list(iter_archive_files(zip_buf, is_zip=True, max_metadata_bytes=10))

    def test_rejects_tar_pax_metadata_and_sparse_and_non_regular_payload(self):
        # Oversized PAX header metadata
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
            info = tarfile.TarInfo(name="a.txt")
            info.pax_headers = {"comment": "x" * 2048}
            info.size = 2
            tar.addfile(info, io.BytesIO(b"ok"))
        buf.seek(0)
        with self.assertRaises(ArchiveLimitError):
            list(iter_archive_files(buf, max_metadata_bytes=512))

        # Sparse entry header
        sparse_buf = io.BytesIO()
        info = tarfile.TarInfo(name="sparse.bin")
        info.type = tarfile.GNUTYPE_SPARSE
        info.size = 0
        sparse_buf.write(info.tobuf(tarfile.GNU_FORMAT))
        sparse_buf.write(b"\x00" * 1024)
        sparse_buf.seek(0)
        with self.assertRaises(ArchiveLimitError):
            list(iter_archive_files(sparse_buf))

        # Non-regular entry carrying data
        dir_buf = io.BytesIO()
        dir_info = tarfile.TarInfo(name="bad_dir")
        dir_info.type = tarfile.DIRTYPE
        dir_info.size = 5
        dir_buf.write(dir_info.tobuf(tarfile.USTAR_FORMAT))
        dir_buf.write(b"12345" + b"\x00" * (512 - 5))
        dir_buf.write(b"\x00" * 1024)
        dir_buf.seek(0)
        with self.assertRaises(ArchiveLimitError):
            list(iter_archive_files(dir_buf))

    def test_extract_rejects_invalid_paths_and_collisions(self):
        for bad_name in (
            "../outside.txt",
            "/abs/outside.txt",
            "a/../../outside.txt",
            "C:drive.txt",
            "./C:drive.txt",
            "D:/abs.txt",
        ):
            tar_buf = _make_tar_gz([(bad_name, b"data")])
            tmp_dir = tempfile.mkdtemp()
            try:
                with self.assertRaises(ArchiveLimitError):
                    extract_archive_to_dir(tar_buf, tmp_dir, mode="r:gz")
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        # POSIX allows non-drive colons in filenames while Windows rejects any colon component
        from bkmonitor.utils import archive as archive_mod

        colon_tar = _make_tar_gz([("sub/CPU:high.yaml", b"ok1"), ("CPU:root.yaml", b"ok2")])
        tmp_dir = tempfile.mkdtemp()
        try:
            with mock.patch.object(archive_mod.os, "name", "posix"):
                extracted = extract_archive_to_dir(colon_tar, tmp_dir, mode="r:gz")
            self.assertEqual(extracted, ["sub/CPU:high.yaml", "CPU:root.yaml"])
            self.assertTrue(os.path.exists(os.path.join(tmp_dir, "sub", "CPU:high.yaml")))
            self.assertTrue(os.path.exists(os.path.join(tmp_dir, "CPU:root.yaml")))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        with mock.patch.object(archive_mod.os, "name", "nt"):
            for win_bad in ("sub/CPU:high.yaml", "file.txt:stream", "C:drive.txt"):
                with self.assertRaises(ArchiveLimitError):
                    archive_mod.normalize_member_path(win_bad)

        # File/directory collision
        collision_buf = _make_tar_gz([("conflict", b"file"), ("conflict/child.txt", b"child")])
        tmp_dir = tempfile.mkdtemp()
        try:
            with self.assertRaises(ArchiveLimitError):
                extract_archive_to_dir(collision_buf, tmp_dir, mode="r:gz")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


BKMONITOR_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


class TestCorsConfigHelpers(TestCase):
    def _load_helpers(self):
        default_path = os.path.join(BKMONITOR_ROOT, "config", "default.py")
        with open(default_path, "r", encoding="utf-8") as fh:
            source = fh.read()
        start = source.index("def build_cors_origin_settings(")
        end = source.index("_cors_allowed_origins_env =")
        namespace = {
            "re": re,
            "urlsplit": __import__("urllib.parse", fromlist=["urlsplit"]).urlsplit,
            "List": __import__("typing", fromlist=["List"]).List,
            "Optional": __import__("typing", fromlist=["Optional"]).Optional,
            "Tuple": __import__("typing", fromlist=["Tuple"]).Tuple,
        }
        exec(compile(source[start:end], default_path, "exec"), namespace)
        return namespace["build_cors_origin_settings"], namespace["resolve_cors_allow_all"]

    def test_resolve_cors_allow_all(self):
        _, resolve_cors_allow_all = self._load_helpers()
        # Defaults to False unless explicitly enabled via BKAPP_CORS_ALLOW_ALL_ORIGINS
        self.assertFalse(resolve_cors_allow_all(None))
        self.assertFalse(resolve_cors_allow_all(""))
        self.assertFalse(resolve_cors_allow_all("   "))
        self.assertFalse(resolve_cors_allow_all("false"))
        self.assertFalse(resolve_cors_allow_all("0"))
        self.assertTrue(resolve_cors_allow_all("true"))
        self.assertTrue(resolve_cors_allow_all("1"))
        self.assertTrue(resolve_cors_allow_all("yes"))
        self.assertTrue(resolve_cors_allow_all("on"))

    def test_build_cors_origin_settings(self):
        build_cors_origin_settings, _ = self._load_helpers()
        origins, regexes = build_cors_origin_settings(
            "https://PAAS.example.test/o/bk_monitorv3/",
            "https://paas.example.test/other",
            "https://*.sub.example.test:8443|http://127.0.0.1:8080,https://comma.example.test/",
            "https://user:pass@bad.example.test|https://*.com|ftp://bad.example.test|https://*bad.example.test|"
            "http://:8080|http://badport.example.test:70000",
        )
        self.assertEqual(
            origins,
            ["https://paas.example.test", "http://127.0.0.1:8080", "https://comma.example.test"],
        )
        self.assertEqual(len(regexes), 1)
        pattern = re.compile(regexes[0])
        self.assertIsNotNone(pattern.match("https://a.sub.example.test:8443"))
        self.assertIsNotNone(pattern.match("https://a.b.sub.example.test:8443"))
        self.assertIsNone(pattern.match("https://sub.example.test:8443"))
        self.assertIsNone(pattern.match("https://a.sub.example.test"))

    def test_env_configs_do_not_hardcode_allow_all(self):
        config_dir = os.path.join(BKMONITOR_ROOT, "config")
        for rel in ("dev.py", "stag.py", "prod.py", os.path.join("role", "web.py")):
            with open(os.path.join(config_dir, rel), "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertNotIn("CORS_ORIGIN_ALLOW_ALL = True", content, rel)
            self.assertNotIn("CORS_ALLOW_ALL_ORIGINS = True", content, rel)


class TestUptimeCheckScriptRendering(TestCase):
    def _render_with_django_template(self, os_type, yml):
        from django.template import Context, Template

        collector_dir = os.path.join(
            BKMONITOR_ROOT,
            "packages",
            "monitor_web",
            "uptime_check",
            "collector",
        )
        if os_type == "windows":
            from textwrap import wrap
            from uuid import uuid4

            with open(os.path.join(collector_dir, "windows", "test.bat.tpl"), "r", encoding="utf-8") as fh:
                tpl = fh.read()
            config_bytes = ("\r\n".join(yml.splitlines()) + "\r\n").encode("utf-8")
            ctx = {
                "divide_symbol": "---DIVIDE---",
                "download_path": r"c:\gse\download",
                "test_config_file_path": r"c:\gse\download\test_bkmonitorbeat.yml",
                "test_config_b64_lines": wrap(base64.b64encode(config_bytes).decode("ascii"), width=76),
                "temporary_file_id": uuid4().hex,
                "setup_path": r"c:\gse\plugins\bin",
            }
            return Template(tpl).render(Context(ctx))

        from shlex import quote

        with open(os.path.join(collector_dir, "linux", "test.sh.tpl"), "r", encoding="utf-8") as fh:
            tpl = fh.read()
        ctx = {
            "divide_symbol": "---DIVIDE---",
            "download_path": "/tmp/bkmonitor_test_dl",
            "test_config_file_path": "/tmp/bkmonitor_test_dl/test_bkmonitorbeat.yml",
            "test_config_literal": quote(yml),
            "setup_path": "/usr/local/gse/plugins/bin",
        }
        return Template(tpl).render(Context(ctx))

    def test_linux_template_writes_literal_yaml_without_shell_expansion(self):
        tricky_yml = "url: 'http://example.test/?a=1&b=$(literal_token)'\nEOF\n`literal_cmd`\nline: \"quoted\""
        script = self._render_with_django_template("linux", tricky_yml)
        self.assertNotIn("cat <<", script)
        self.assertIn("printf '%s\\n'", script)
        self.assertNotIn("&#x27;", script)

        # Extract the printf line and run it with real bash to verify exact file contents
        tmp_dir = tempfile.mkdtemp()
        try:
            out_file = os.path.join(tmp_dir, "out.yml")
            printf_block = script.split("mkdir -p /tmp/bkmonitor_test_dl\n\n", 1)[1].split("\n\ncd ", 1)[0]
            printf_block = printf_block.replace("/tmp/bkmonitor_test_dl/test_bkmonitorbeat.yml", out_file)
            subprocess.check_call(["/bin/bash", "-c", printf_block])
            with open(out_file, "r", encoding="utf-8") as fh:
                written = fh.read()
            self.assertEqual(written, tricky_yml + "\n")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_windows_template_encodes_yaml_with_certutil(self):
        tricky_yml = "url: http://example.test/?a=1&b=2\nmarker: %TEMP% > bad.txt\npipe: a | b"
        script = self._render_with_django_template("windows", tricky_yml)
        self.assertIn("-----BEGIN CERTIFICATE-----", script)
        self.assertIn("-----END CERTIFICATE-----", script)
        self.assertIn("certutil.exe", script)
        self.assertNotIn("%TEMP% > bad.txt", script)

        # Decode PEM body from rendered script and verify exact CRLF payload
        b64_lines = []
        in_block = False
        for line in script.splitlines():
            if line == "echo -----BEGIN CERTIFICATE-----":
                in_block = True
                continue
            if line == "echo -----END CERTIFICATE-----":
                break
            if in_block:
                self.assertTrue(line.startswith("echo "))
                b64_lines.append(line[len("echo ") :])
        decoded = base64.b64decode("".join(b64_lines)).decode("utf-8")
        self.assertEqual(decoded, "\r\n".join(tricky_yml.splitlines()) + "\r\n")

    def test_job_task_client_render_context_linux_and_windows(self):
        from monitor_web.commons.job import (
            JobTaskClient,
            linux_system_info,
            windows_system_info,
        )

        client = JobTaskClient(bk_biz_id=2)
        sample_yml = "url: 'http://example.test/?k=$(sample)'\nEOF\nline: 1"
        linux_script = client.render_context(linux_system_info, "script_content", sample_yml, "/usr/local/gse")
        self.assertIn("printf '%s\\n'", linux_script)
        self.assertNotIn("cat <<", linux_script)

        win_script = client.render_context(
            windows_system_info, "script_content", sample_yml, r"D:\Program Files\gse"
        )
        self.assertIn("-----BEGIN CERTIFICATE-----", win_script)
        self.assertIn("certutil.exe", win_script)
        self.assertIn('cd /d "D:\\Program Files\\gse\\plugins\\bin"', win_script)
        self.assertIn('bkmonitorbeat.exe -T  -c "', win_script)

    def test_uptime_check_test_task_filters_nodes_by_biz_common_and_scope(self):
        from core.drf_resource.exceptions import CustomException
        from monitor_web.uptime_check.resources import TestTaskResource

        # Node belonging to another business without is_common/biz_scope is excluded
        foreign_node = mock.Mock(id=999, bk_biz_id=9, bk_host_id=90, ip="", is_common=False, biz_scope=[])
        foreign_qs = mock.MagicMock()
        foreign_qs.__iter__.return_value = iter([foreign_node])
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.filter", return_value=foreign_qs
        ), mock.patch(
            "monitor_web.uptime_check.resources.api.node_man.plugin_search"
        ) as mock_plugin_search:
            with self.assertRaises(CustomException):
                TestTaskResource().perform_request(
                    {"bk_biz_id": 2, "protocol": "HTTP", "node_id_list": [999], "config": {}}
                )
        mock_plugin_search.assert_not_called()

        # Mixed valid and unavailable/foreign nodes must fail instead of returning overall success
        own_node = mock.Mock(id=10, bk_biz_id=2, bk_host_id=10, ip="", is_common=False, biz_scope=[])
        unshared_node = mock.Mock(id=20, bk_biz_id=9, bk_host_id=20, ip="", is_common=False, biz_scope=[])
        mixed_qs = mock.MagicMock()
        mixed_qs.__iter__.return_value = iter([own_node, unshared_node])
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.filter", return_value=mixed_qs
        ), mock.patch(
            "monitor_web.uptime_check.resources.api.node_man.plugin_search"
        ) as mock_plugin_search, mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckCollector"
        ) as mock_collector:
            with self.assertRaises(CustomException) as ctx:
                TestTaskResource().perform_request(
                    {"bk_biz_id": 2, "protocol": "HTTP", "node_id_list": [10, 20], "config": {}}
                )
        self.assertIn("部分拨测节点不可用", str(ctx.exception))
        own_node.set_host_id.assert_not_called()
        mock_plugin_search.assert_not_called()
        mock_collector.assert_not_called()

        # Missing/deleted node alongside a valid node is also rejected
        partial_qs = mock.MagicMock()
        partial_qs.__iter__.return_value = iter([own_node])
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.filter", return_value=partial_qs
        ), mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckCollector"
        ) as mock_collector:
            with self.assertRaises(CustomException) as ctx:
                TestTaskResource().perform_request(
                    {"bk_biz_id": 2, "protocol": "HTTP", "node_id_list": [10, 888], "config": {}}
                )
        self.assertIn("部分拨测节点不可用", str(ctx.exception))
        mock_collector.assert_not_called()

        # Empty, blank, float, bool, zero/negative, or invalid node_id_list is rejected consistently
        for bad_ids in ([], [""], [None], [10, ""], [10.9], [10.0], ["10.9"], ["not-an-int"], [True], [0], [-1], ["²"]):
            with self.assertRaises(CustomException):
                TestTaskResource().perform_request(
                    {"bk_biz_id": 2, "protocol": "HTTP", "node_id_list": bad_ids, "config": {}}
                )

        # UptimeCheckTaskSerializer shares identical node_id parsing and enforces node visibility on save
        from monitor_web.uptime_check.serializers import UptimeCheckTaskSerializer

        common_node = mock.Mock(id=30, bk_biz_id=9, is_common=True, biz_scope=[])
        scoped_save_node = mock.Mock(id=40, bk_biz_id=9, is_common=False, biz_scope=["2"])
        with mock.patch(
            "monitor_web.uptime_check.serializers.UptimeCheckNode.objects.filter",
            return_value=[own_node, common_node, scoped_save_node],
        ):
            self.assertEqual(
                UptimeCheckTaskSerializer._validate_node_id_list(2, [10, "30", 40]),
                [10, 30, 40],
            )
        with mock.patch(
            "monitor_web.uptime_check.serializers.UptimeCheckNode.objects.filter",
            return_value=[own_node, unshared_node],
        ):
            with self.assertRaises(CustomException) as ctx:
                UptimeCheckTaskSerializer._validate_node_id_list(2, [10, 20])
        self.assertIn("部分拨测节点不可用", str(ctx.exception))

        # Verify create/update entrypoints reject invalid, blank, float, and unauthorized nodes before DB writes
        serializer = UptimeCheckTaskSerializer()
        for bad_ids in ([], [""], [None], [10, ""], [10.9], [True], [0]):
            fake_task = mock.Mock(bk_biz_id=2)
            with mock.patch("monitor_web.uptime_check.serializers.UptimeCheckTask.objects.create") as mock_create_task:
                with self.assertRaises(CustomException):
                    serializer.create({"bk_biz_id": 2, "name": "t1", "node_id_list": bad_ids})
                mock_create_task.assert_not_called()
            with self.assertRaises(CustomException):
                serializer.update(fake_task, {"name": "t1", "node_id_list": bad_ids})
            fake_task.nodes.clear.assert_not_called()

        with mock.patch(
            "monitor_web.uptime_check.serializers.UptimeCheckNode.objects.filter",
            return_value=[own_node, unshared_node],
        ), mock.patch("monitor_web.uptime_check.serializers.UptimeCheckTask.objects.create") as mock_create_task:
            with self.assertRaises(CustomException):
                serializer.create({"bk_biz_id": 2, "name": "t1", "node_id_list": [10, 20]})
        mock_create_task.assert_not_called()

        fake_task = mock.Mock(bk_biz_id=2)
        with mock.patch(
            "monitor_web.uptime_check.serializers.UptimeCheckNode.objects.filter",
            return_value=[own_node, unshared_node],
        ):
            with self.assertRaises(CustomException):
                serializer.update(fake_task, {"name": "t1", "node_id_list": [10, 20]})
        fake_task.nodes.clear.assert_not_called()

        # ImportUptimeCheckTaskResource isolates same-name updates by bk_biz_id and validates nodes by target business
        from monitor_web.uptime_check.resources import (
            FileImportUptimeCheckResource,
            ImportUptimeCheckTaskResource,
        )

        import_res = ImportUptimeCheckTaskResource()
        base_import_data = {
            "target_conf": {"bk_biz_id": 9, "node_id_list": [20]},
            "collector_conf": {
                "groups": "",
                "protocol": "HTTP",
                "name": "dup-task",
                "location": {},
                "config": {"period": 60, "url_list": ["https://example.test"], "method": "GET"},
            },
        }
        # Even with ENABLE_UPTIMECHECK_TEST=False and target_conf.bk_biz_id=9, biz 9 private node is rejected for biz 2
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.filter",
            return_value=[unshared_node],
        ), mock.patch(
            "monitor_web.uptime_check.resources.settings",
            SimpleNamespace(ENABLE_UPTIMECHECK_TEST=False),
        ):
            with self.assertRaises(CustomException):
                import_res.create_task(
                    {
                        "target_conf": dict(base_import_data["target_conf"]),
                        "collector_conf": dict(base_import_data["collector_conf"]),
                    },
                    bk_biz_id=2,
                )

        # Common or biz_scope-visible node under target business succeeds and filters existing task by bk_biz_id
        scoped_import_node = mock.Mock(id=40, bk_biz_id=9, is_common=False, biz_scope=["2"])
        mock_task_qs = mock.MagicMock()
        mock_task_qs.__bool__.return_value = False
        created_task = mock.Mock()
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.filter",
            return_value=[scoped_import_node],
        ), mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckGroup.objects.filter",
            return_value=[],
        ), mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckTask.objects.filter",
            return_value=mock_task_qs,
        ) as mock_task_filter, mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckTask.objects.create",
            return_value=created_task,
        ) as mock_task_create, mock.patch(
            "monitor_web.uptime_check.resources.settings",
            SimpleNamespace(ENABLE_UPTIMECHECK_TEST=False),
        ):
            res_task = import_res.create_task(
                {
                    "target_conf": {"bk_biz_id": 9, "node_id_list": [40]},
                    "collector_conf": dict(base_import_data["collector_conf"]),
                },
                bk_biz_id=2,
            )
        self.assertIs(res_task, created_task)
        mock_task_filter.assert_called_once_with(bk_biz_id=2, name="dup-task")
        mock_task_create.assert_called_once()
        created_task.nodes.set.assert_called_once_with([scoped_import_node])

        # node_list targeting another business is rejected before creating nodes
        with mock.patch("monitor_web.uptime_check.resources.ImportUptimeCheckNodeResource") as mock_node_import:
            with self.assertRaises(CustomException):
                import_res.get_nodes(
                    {"target_conf": {"bk_biz_id": 2, "node_list": [{"target_conf": {"bk_biz_id": 9}}]}},
                    bk_biz_id=2,
                )
        mock_node_import.assert_not_called()

        # FileImportUptimeCheckResource includes biz_scope nodes visible to the target business
        file_import_res = FileImportUptimeCheckResource()
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.all",
            return_value=[own_node, unshared_node, scoped_import_node],
        ):
            file_import_res.perform_request({"bk_biz_id": 2, "task_list": []})
        self.assertEqual([n.id for n in file_import_res.all_uptime_check_node], [10, 40])

        # Cross-business node explicitly listed in biz_scope is allowed and dispatched via common_node_operate
        scoped_node = mock.Mock(
            id=91, bk_biz_id=9, bk_host_id=91, ip="", is_common=False, biz_scope=["2"], update_user="admin"
        )
        scoped_qs = mock.MagicMock()
        scoped_qs.__iter__.return_value = iter([scoped_node])
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.filter", return_value=scoped_qs
        ), mock.patch(
            "monitor_web.uptime_check.resources.api.node_man.plugin_search", return_value={"list": []}
        ) as mock_plugin_search, mock.patch(
            "monitor_web.uptime_check.resources.resource.uptime_check.common_node_operate.bulk_request",
            return_value=[
                {"failed": [], "success": [{"bk_host_id": 91, "ip": "", "log_content": '{"error_code": 0}'}]}
            ],
        ) as mock_common_op:
            res = TestTaskResource().perform_request(
                {"bk_biz_id": 2, "protocol": "HTTP", "node_id_list": [91], "config": {}}
            )
        self.assertTrue(res)
        mock_plugin_search.assert_called_once_with(
            {"page": 1, "pagesize": 1, "conditions": [], "bk_host_id": [91]}
        )
        mock_common_op.assert_called_once()

        # Node with bk_host_id=None backfilled by set_host_id() is included in plugin_search and dispatch
        backfilled_node = mock.Mock(
            id=92, bk_biz_id=2, bk_host_id=None, ip="127.0.0.1", plat_id=0, is_common=False, biz_scope=[]
        )
        backfilled_node.set_host_id.return_value = 92
        backfilled_qs = mock.MagicMock()
        backfilled_qs.__iter__.return_value = iter([backfilled_node])
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.filter", return_value=backfilled_qs
        ), mock.patch(
            "monitor_web.uptime_check.resources.api.node_man.plugin_search", return_value={"list": []}
        ) as mock_plugin_search, mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckCollector"
        ) as mock_collector:
            mock_collector.return_value.test.return_value = {
                "failed": [],
                "success": [{"bk_host_id": 92, "ip": "127.0.0.1", "log_content": '{"error_code": 0}'}],
            }
            res = TestTaskResource().perform_request(
                {"bk_biz_id": 2, "protocol": "HTTP", "node_id_list": [92], "config": {}}
            )
        self.assertTrue(res)
        mock_plugin_search.assert_called_once_with(
            {"page": 1, "pagesize": 1, "conditions": [], "bk_host_id": [92]}
        )
        mock_collector.return_value.test.assert_called_once_with(
            {"config": {}, "protocol": "HTTP", "bk_biz_id": 2}, [{"bk_host_id": 92}]
        )

        # Node whose set_host_id() returns None skips plugin_search instead of calling pagesize=0
        unresolved_node = mock.Mock(
            id=93, bk_biz_id=2, bk_host_id=None, ip="127.0.0.1", plat_id=0, is_common=False, biz_scope=[]
        )
        unresolved_node.set_host_id.return_value = None
        unresolved_qs = mock.MagicMock()
        unresolved_qs.__iter__.return_value = iter([unresolved_node])
        with mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckNode.objects.filter", return_value=unresolved_qs
        ), mock.patch(
            "monitor_web.uptime_check.resources.api.node_man.plugin_search"
        ) as mock_plugin_search, mock.patch(
            "monitor_web.uptime_check.resources.UptimeCheckCollector"
        ) as mock_collector:
            mock_collector.return_value.test.return_value = {
                "failed": [],
                "success": [{"bk_host_id": None, "ip": "127.0.0.1", "log_content": '{"error_code": 0}'}],
            }
            res = TestTaskResource().perform_request(
                {"bk_biz_id": 2, "protocol": "HTTP", "node_id_list": [93], "config": {}}
            )
        self.assertTrue(res)
        mock_plugin_search.assert_not_called()
        mock_collector.return_value.test.assert_called_once_with(
            {"config": {}, "protocol": "HTTP", "bk_biz_id": 2}, [{"ip": "127.0.0.1", "plat_id": 0}]
        )


class TestAuthAndViewsValidation(TestCase):
    def test_browser_csrf_session_authentication(self):
        from bkmonitor.middlewares.authentication import (
            BrowserCsrfSessionAuthentication,
        )

        auth_cls = BrowserCsrfSessionAuthentication()
        with mock.patch.object(SessionAuthentication, "enforce_csrf") as parent_enforce:
            browser_req = SimpleNamespace()
            auth_cls.enforce_csrf(browser_req)
            parent_enforce.assert_called_once_with(browser_req)

        with mock.patch.object(SessionAuthentication, "enforce_csrf") as parent_enforce:
            token_req = SimpleNamespace(api_token_authenticated=True)
            auth_cls.enforce_csrf(token_req)
            parent_enforce.assert_not_called()

    def test_api_token_middleware_sets_flag_only_when_replacing_user(self):
        from bkmonitor.middlewares.authentication import (
            ApiTokenAuthenticationMiddleware,
        )

        mw = ApiTokenAuthenticationMiddleware(lambda req: None)

        as_code_record = SimpleNamespace(
            type="as_code",
            is_expired=lambda: False,
            is_allowed_view=lambda v: True,
            is_allowed_namespace=lambda ns: True,
            namespaces=["biz#2"],
        )
        req_as_code = SimpleNamespace(META={"HTTP_AUTHORIZATION": "Bearer tok1"}, biz_id=2)
        with mock.patch("bkmonitor.models.ApiAuthToken.objects.get", return_value=as_code_record), mock.patch(
            "bkmonitor.middlewares.authentication.auth.authenticate", return_value=SimpleNamespace(username="system")
        ), mock.patch("bkmonitor.middlewares.authentication.auth.login"):
            res = mw.process_view(req_as_code, object())
        self.assertIsNone(res)
        self.assertTrue(getattr(req_as_code, "api_token_authenticated", False))

        scene_record = SimpleNamespace(
            type="host",
            is_expired=lambda: False,
            is_allowed_view=lambda v: True,
            is_allowed_namespace=lambda ns: True,
            namespaces=["biz#2"],
        )
        req_scene = SimpleNamespace(META={"HTTP_AUTHORIZATION": "Bearer tok2"}, biz_id=2)
        with mock.patch("bkmonitor.models.ApiAuthToken.objects.get", return_value=scene_record):
            res = mw.process_view(req_scene, object())
        self.assertIsNone(res)
        self.assertFalse(getattr(req_scene, "api_token_authenticated", False))
        self.assertEqual(req_scene.token, "tok2")

    def test_chart_script_json_escaping(self):
        import importlib.util
        import sys
        import types

        chart_path = os.path.join(BKMONITOR_ROOT, "alarm_backends", "core", "context", "chart.py")
        captured = {}

        def fake_render(html_string, template_path):
            captured["html"] = html_string
            return "ok"

        fake_image_exporter = types.ModuleType("alarm_backends.service.scheduler.tasks.image_exporter")
        fake_image_exporter.render_html_string_to_graph = fake_render
        fake_item_mod = types.ModuleType("alarm_backends.core.control.item")
        fake_item_mod.Item = object
        fake_i18n_mod = types.ModuleType("alarm_backends.core.i18n")
        fake_i18n_mod.i18n = SimpleNamespace()
        fake_constants = types.ModuleType("alarm_backends.constants")
        fake_constants.CONST_ONE_DAY = 86400

        stub_modules = {
            "alarm_backends": types.ModuleType("alarm_backends"),
            "alarm_backends.constants": fake_constants,
            "alarm_backends.core": types.ModuleType("alarm_backends.core"),
            "alarm_backends.core.control": types.ModuleType("alarm_backends.core.control"),
            "alarm_backends.core.control.item": fake_item_mod,
            "alarm_backends.core.i18n": fake_i18n_mod,
            "alarm_backends.service": types.ModuleType("alarm_backends.service"),
            "alarm_backends.service.scheduler": types.ModuleType("alarm_backends.service.scheduler"),
            "alarm_backends.service.scheduler.tasks": types.ModuleType("alarm_backends.service.scheduler.tasks"),
            "alarm_backends.service.scheduler.tasks.image_exporter": fake_image_exporter,
        }
        fake_tpl = SimpleNamespace(render=lambda ctx: "<script>var c = " + ctx["context"] + ";</script>")

        with mock.patch.dict(sys.modules, stub_modules):
            spec = importlib.util.spec_from_file_location("_test_chart_module", chart_path)
            chart = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(chart)
            with mock.patch.object(chart, "get_template", return_value=fake_tpl):
                chart.get_chart_image({"title": "</script><tag>a&b</tag>"})

        self.assertNotIn("</script><tag>", captured["html"])
        self.assertIn("\\u003c/script\\u003e\\u003ctag\\u003ea\\u0026b\\u003c/tag\\u003e", captured["html"])

    def test_bkoauth_patch_omits_token_from_logs(self):
        from patches import bkoauth as bkoauth_patch

        fake_token_err = type("TokenAPIError", (Exception,), {})
        fake_client = SimpleNamespace(get_access_token=mock.Mock(return_value="secret-tok-123"))

        with mock.patch.dict(
            "sys.modules",
            {
                "bkoauth": SimpleNamespace(),
                "bkoauth.client": SimpleNamespace(oauth_client=fake_client),
                "bkoauth.exceptions": SimpleNamespace(TokenAPIError=fake_token_err),
            },
        ), mock.patch.object(bkoauth_patch, "LOG") as mock_log:
            bkoauth_patch.update_user_access_token(None, SimpleNamespace(), SimpleNamespace())
            mock_log.info.assert_called_once_with("user logged in get access_token success")

            fake_client.get_access_token.side_effect = fake_token_err("secret-err-detail")
            bkoauth_patch.update_user_access_token(None, SimpleNamespace(), SimpleNamespace())
            mock_log.error.assert_called_once_with("user logged in get access_token failed")

    def test_webpack_utils_injects_csrf_token(self):
        utils_path = os.path.join(BKMONITOR_ROOT, "webpack", "webpack", "utils.js")
        with open(utils_path, "r", encoding="utf-8") as fh:
            content = fh.read()
        pc_block = content.split("const pcBuildVariates = `", 1)[1].split("`;", 1)[0]
        ext_block = content.split("const externalBuildVariates = `", 1)[1].split("`;", 1)[0]
        self.assertIn(r'window.csrf_token = "\${csrf_token}"', pc_block)
        self.assertIn(r'window.csrf_token = "\${csrf_token}"', ext_block)

    def test_as_code_plugin_weixin_viewsets_use_default_authenticators(self):
        from weixin.event.views import EventViewSet

        from bkmonitor.middlewares.authentication import (
            BrowserCsrfSessionAuthentication,
            NoCsrfSessionAuthentication,
        )
        from monitor_web.as_code.views import AsCodeViewSet
        from monitor_web.plugin.views import CollectorPluginViewSet

        for view_cls in (AsCodeViewSet, CollectorPluginViewSet, EventViewSet):
            view = view_cls()
            view.authentication_classes = [BrowserCsrfSessionAuthentication]
            auths = view.get_authenticators()
            self.assertTrue(any(isinstance(a, BrowserCsrfSessionAuthentication) for a in auths), view_cls.__name__)
            self.assertFalse(any(isinstance(a, NoCsrfSessionAuthentication) for a in auths), view_cls.__name__)

    def test_export_import_upload_package_requires_permission_and_biz_id(self):
        from bkmonitor.iam import ActionEnum
        from monitor_web.export_import.views import ExportImportViewSet

        view = ExportImportViewSet()
        view.action = "upload_package"
        perms = view.get_permissions()
        self.assertEqual(len(perms), 1)
        self.assertEqual(perms[0].actions, [ActionEnum.IMPORT_CONFIG])

        req_no_biz = SimpleNamespace(biz_id=None, method="POST", data={}, query_params={}, authenticators=[])
        with self.assertRaises(drf_exceptions.PermissionDenied):
            view.check_permissions(req_no_biz)

    def test_grafana_viewset_protects_write_actions_and_exempts_reads(self):
        from bkmonitor.middlewares.authentication import (
            BrowserCsrfSessionAuthentication,
            NoCsrfSessionAuthentication,
        )
        from monitor_web.grafana.views import GrafanaViewSet

        view = GrafanaViewSet()
        view.authentication_classes = [BrowserCsrfSessionAuthentication]
        view.action_map = {"post": "create_dashboard_or_folder"}
        view.request = SimpleNamespace(method="POST")
        auths = view.get_authenticators()
        self.assertTrue(any(isinstance(a, BrowserCsrfSessionAuthentication) for a in auths))
        self.assertFalse(any(isinstance(a, NoCsrfSessionAuthentication) for a in auths))

        view.action_map = {"post": "time_series/unify_query"}
        auths = view.get_authenticators()
        self.assertTrue(any(isinstance(a, NoCsrfSessionAuthentication) for a in auths))

        # Grafana datasource iframe actions stay compatible with cookie-based datasource queries
        for iframe_action in ("add_custom_metric", "update_metric_list_by_biz"):
            view.action_map = {"post": iframe_action}
            auths = view.get_authenticators()
            self.assertTrue(any(isinstance(a, NoCsrfSessionAuthentication) for a in auths), iframe_action)

        # Ensure web role keeps BrowserCsrfSessionAuthentication before BasicAuthentication
        from django.conf import settings as django_settings

        default_auths = django_settings.REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]
        self.assertEqual(
            default_auths[0],
            "bkmonitor.middlewares.authentication.BrowserCsrfSessionAuthentication",
        )

    def test_event_plugin_media_permission_and_headers(self):
        from fta_web.event_plugin import views as ep_views

        req = SimpleNamespace(user=SimpleNamespace(username="tester"))
        biz_plugin = SimpleNamespace(bk_biz_id=2, version="1.0.0")
        with mock.patch.object(ep_views.EventPluginV2.objects, "get", return_value=biz_plugin), mock.patch.object(
            ep_views, "Permission"
        ) as perm_cls:
            perm_cls.return_value.is_allowed_by_biz.return_value = False
            resp = ep_views.event_plugin_media(req, plugin_id="demo", path="index.html")
        self.assertIsInstance(resp, HttpResponseForbidden)

        # Authorized HTML containing restricted template tag skips rendering, adds headers, and closes source file
        html_bytes = b"<html>{% load foo %}</html>"
        html_stream = io.BytesIO(html_bytes)
        fake_resp = FileResponse(html_stream, filename="index.html", content_type="text/html; charset=utf-8")
        with mock.patch.object(ep_views.EventPluginV2.objects, "get", return_value=biz_plugin), mock.patch.object(
            ep_views, "Permission"
        ) as perm_cls, mock.patch.object(
            ep_views.resource.event_plugin,
            "get_event_plugin",
            return_value={"package_dir": "pkg", "ingest_config": {}},
        ), mock.patch.object(
            ep_views.resource.event_plugin,
            "get_event_plugin_instance",
            return_value={"instances": []},
        ), mock.patch.object(
            ep_views.PackageHandler, "get_media_root", return_value="/tmp"
        ), mock.patch.object(
            ep_views, "serve", return_value=fake_resp
        ):
            perm_cls.return_value.is_allowed_by_biz.return_value = True
            perm_cls.return_value.is_allowed.return_value = False
            resp = ep_views.event_plugin_media(req, plugin_id="demo", path="index.html")
        self.assertTrue(html_stream.closed)
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
        self.assertEqual(resp["Content-Security-Policy"], "sandbox")
        self.assertEqual(b"".join(resp.streaming_content), html_bytes)

        # 304 Not Modified without Content-Type header should succeed with nosniff
        with mock.patch.object(ep_views.EventPluginV2.objects, "get", return_value=biz_plugin), mock.patch.object(
            ep_views, "Permission"
        ) as perm_cls, mock.patch.object(
            ep_views.resource.event_plugin,
            "get_event_plugin",
            return_value={"package_dir": "pkg", "ingest_config": {}},
        ), mock.patch.object(
            ep_views.resource.event_plugin,
            "get_event_plugin_instance",
            return_value={"instances": []},
        ), mock.patch.object(
            ep_views.PackageHandler, "get_media_root", return_value="/tmp"
        ), mock.patch.object(
            ep_views, "serve", return_value=HttpResponseNotModified()
        ):
            perm_cls.return_value.is_allowed_by_biz.return_value = True
            resp_304 = ep_views.event_plugin_media(req, plugin_id="demo", path="index.html")
        self.assertEqual(resp_304.status_code, 304)
        self.assertEqual(resp_304["X-Content-Type-Options"], "nosniff")

        # Normal text rendering still renders template placeholders and adds nosniff without sandbox
        txt_bytes = b"plugin={{ plugin.package_dir }}"
        fake_txt = HttpResponse(txt_bytes, content_type="text/plain; charset=utf-8")
        fake_txt.streaming_content = [txt_bytes]
        with mock.patch.object(ep_views.EventPluginV2.objects, "get", return_value=biz_plugin), mock.patch.object(
            ep_views, "Permission"
        ) as perm_cls, mock.patch.object(
            ep_views.resource.event_plugin,
            "get_event_plugin",
            return_value={"package_dir": "pkg", "ingest_config": {}},
        ), mock.patch.object(
            ep_views.resource.event_plugin,
            "get_event_plugin_instance",
            return_value={"instances": []},
        ), mock.patch.object(
            ep_views.PackageHandler, "get_media_root", return_value="/tmp"
        ), mock.patch.object(
            ep_views, "serve", return_value=fake_txt
        ):
            perm_cls.return_value.is_allowed_by_biz.return_value = True
            perm_cls.return_value.is_allowed.return_value = False
            resp_txt = ep_views.event_plugin_media(req, plugin_id="demo", path="readme.txt")
        self.assertEqual(resp_txt["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("Content-Security-Policy", resp_txt)
        self.assertEqual(b"".join(resp_txt.streaming_content), b"plugin=pkg")

    def test_action_alert_event_plugin_viewsets_enforce_permissions(self):
        from bkmonitor.iam import ActionEnum
        from bkmonitor.iam.drf import IAMPermission
        from fta_web.action.views import ActionPluginCurdViewSet
        from fta_web.alert.views import AlertViewSet
        from fta_web.event_plugin.views import EventPluginViewSet

        action_view = ActionPluginCurdViewSet()
        action_view.request = SimpleNamespace(method="POST")
        perms = action_view.get_permissions()
        self.assertIsInstance(perms[0], IAMPermission)
        self.assertEqual(perms[0].actions, [ActionEnum.MANAGE_GLOBAL_SETTING])

        alert_view = AlertViewSet()
        alert_view.action = "alert/detail"
        alert_view.request = SimpleNamespace(
            method="GET", biz_id=None, query_params={"bk_biz_id": "2"}, data={}, authenticators=[]
        )
        with self.assertRaises(drf_exceptions.PermissionDenied):
            alert_view.check_permissions(alert_view.request)

        ep_view = EventPluginViewSet()
        ep_view.action = "list"
        ep_view.request = SimpleNamespace(
            method="GET", biz_id=None, query_params={"bk_biz_id": "2"}, data={}, authenticators=[]
        )
        with self.assertRaises(drf_exceptions.PermissionDenied):
            ep_view.check_permissions(ep_view.request)

    def test_event_plugin_viewset_write_and_token_permission_boundaries(self):
        from core.errors.iam import PermissionDeniedError
        from fta_web.event_plugin import resources as ep_resources
        from fta_web.event_plugin import views as ep_views

        # Write actions on plugin definitions never fall back to MANAGE_COLLECTION even when bk_biz_id is omitted/set
        for method, action_name, biz_id in [
            ("POST", "create", None),
            ("PUT", "update", None),
            ("DELETE", "destroy", None),
            ("POST", "create", "2"),
            ("PUT", "update", "2"),
            ("DELETE", "destroy", "2"),
            ("POST", "import", None),
            ("POST", "import", "0"),
            ("POST", "instance/install", None),
            ("PUT", "instance", "0"),
            ("GET", "instance/token", None),
            ("GET", "instance/token", "0"),
        ]:
            ep_view = ep_views.EventPluginViewSet()
            ep_view.action = action_name
            ep_view.request = SimpleNamespace(
                method=method,
                biz_id=biz_id,
                query_params={},
                data={},
                authenticators=[],
                user=SimpleNamespace(username="tester"),
            )
            with mock.patch.object(
                ep_views.IAMPermission, "has_permission", side_effect=PermissionDeniedError("denied")
            ), mock.patch.object(ep_views.BusinessActionPermission, "has_permission", return_value=True) as biz_perm:
                with self.assertRaises(PermissionDeniedError):
                    ep_view.check_permissions(ep_view.request)
                biz_perm.assert_not_called()

        # Business-scoped import and instance/token with non-zero biz_id fall back to MANAGE_COLLECTION
        for method, action_name in [("POST", "import"), ("GET", "instance/token")]:
            ep_view = ep_views.EventPluginViewSet()
            ep_view.action = action_name
            ep_view.request = SimpleNamespace(
                method=method,
                biz_id="2",
                query_params={"bk_biz_id": "2"},
                data={"bk_biz_id": "2"},
                authenticators=[],
                user=SimpleNamespace(username="tester"),
            )
            with mock.patch.object(
                ep_views.IAMPermission, "has_permission", side_effect=PermissionDeniedError("denied")
            ), mock.patch.object(
                ep_views.BusinessActionPermission, "__init__", return_value=None
            ) as biz_init, mock.patch.object(
                ep_views.BusinessActionPermission, "has_permission", return_value=True
            ) as biz_perm:
                ep_view.check_permissions(ep_view.request)
                biz_init.assert_called_once_with([ep_views.ActionEnum.MANAGE_COLLECTION])
                biz_perm.assert_called_once()

        # GetEventPluginTokenResource blocks cross-business and unauthorized global (bk_biz_id=0) token access
        foreign_instance = SimpleNamespace(id=10, bk_biz_id=9, data_id=100, token="secret", ingest_config={})
        with mock.patch.object(ep_resources.EventPluginInstance.objects, "get", return_value=foreign_instance):
            with self.assertRaises(ep_resources.EventPluginInstance.DoesNotExist):
                ep_resources.GetEventPluginTokenResource().perform_request({"id": "10", "bk_biz_id": 2})
            with mock.patch.object(ep_resources, "get_request", return_value=SimpleNamespace(biz_id="2")):
                with self.assertRaises(ep_resources.EventPluginInstance.DoesNotExist):
                    ep_resources.GetEventPluginTokenResource().perform_request({"id": "10"})
            # Matching biz_id succeeds
            res = ep_resources.GetEventPluginTokenResource().perform_request({"id": "10", "bk_biz_id": 9})
            self.assertEqual(res, {"token": "secret"})

        global_instance = SimpleNamespace(id=11, bk_biz_id=0, data_id=101, token="global-secret", ingest_config={})
        with mock.patch.object(
            ep_resources.EventPluginInstance.objects, "get", return_value=global_instance
        ), mock.patch.object(
            ep_resources, "get_request", return_value=SimpleNamespace(biz_id="2", user=SimpleNamespace(username="u"))
        ), mock.patch.object(
            ep_resources, "Permission"
        ) as perm_cls:
            perm_cls.return_value.is_allowed.side_effect = PermissionDeniedError("denied")
            with self.assertRaises(PermissionDeniedError):
                ep_resources.GetEventPluginTokenResource().perform_request({"id": "11", "bk_biz_id": 2})
            perm_cls.return_value.is_allowed.side_effect = None
            perm_cls.return_value.is_allowed.return_value = True
            res = ep_resources.GetEventPluginTokenResource().perform_request({"id": "11", "bk_biz_id": 2})
            self.assertEqual(res, {"token": "global-secret"})

        # ImportEventPluginResource and UpdateEventPluginResource enforce ownership across businesses/global plugins
        from rest_framework.exceptions import ValidationError as DRFValidationError

        fake_handler = mock.Mock()
        fake_handler.parse.return_value = {"plugin_id": "global_src", "version": "1.0.0"}
        fake_handler.get_package_dir.return_value = "pkg-dir"
        biz_req = SimpleNamespace(user=SimpleNamespace(username="tester"), biz_id=2)

        existing_qs = mock.MagicMock()
        existing_qs.values_list.return_value = [0]
        with mock.patch.object(
            ep_resources.PackageHandler, "from_tar_file", return_value=fake_handler
        ), mock.patch.object(
            ep_resources, "get_request", return_value=biz_req
        ), mock.patch.object(
            ep_resources.EventPlugin.objects, "filter", return_value=existing_qs
        ), mock.patch.object(
            ep_resources, "Permission"
        ) as perm_cls, mock.patch.object(
            ep_resources.resource.event_plugin, "create_event_plugin"
        ) as mock_ep_create, mock.patch.object(
            ep_resources.resource.event_plugin, "update_event_plugin"
        ) as mock_ep_update:
            perm_cls.return_value.is_allowed.side_effect = PermissionDeniedError("denied")
            with self.assertRaises(PermissionDeniedError):
                ep_resources.ImportEventPluginResource().perform_request(
                    {"bk_biz_id": 2, "file_data": io.BytesIO(b""), "force_update": True}
                )
        mock_ep_create.assert_not_called()
        mock_ep_update.assert_not_called()

        # Without HTTP request, cross-business import/update fails closed with ValidationError
        with mock.patch.object(
            ep_resources.PackageHandler, "from_tar_file", return_value=fake_handler
        ), mock.patch.object(
            ep_resources, "get_request", return_value=None
        ), mock.patch.object(
            ep_resources.EventPlugin.objects, "filter", return_value=existing_qs
        ):
            with self.assertRaises(DRFValidationError):
                ep_resources.ImportEventPluginResource().perform_request(
                    {"bk_biz_id": 2, "file_data": io.BytesIO(b""), "force_update": False}
                )

        # Own-business import succeeds and scopes package_dir update to (plugin_id, bk_biz_id)
        own_ep_qs = mock.MagicMock()
        own_ep_qs.values_list.return_value = [2]
        with mock.patch.object(
            ep_resources.PackageHandler, "from_tar_file", return_value=fake_handler
        ), mock.patch.object(
            ep_resources, "get_request", return_value=biz_req
        ), mock.patch.object(
            ep_resources.EventPlugin.objects, "filter", return_value=own_ep_qs
        ) as mock_ep_filter, mock.patch.object(
            ep_resources.resource.event_plugin,
            "create_event_plugin",
            return_value={"plugin_id": "global_src", "bk_biz_id": 2},
        ):
            imported = ep_resources.ImportEventPluginResource().perform_request(
                {"bk_biz_id": 2, "file_data": io.BytesIO(b""), "force_update": False}
            )
        self.assertEqual(imported["package_dir"], "pkg-dir")
        mock_ep_filter.assert_any_call(plugin_id="global_src", bk_biz_id=2)
        own_ep_qs.update.assert_called_once_with(package_dir="pkg-dir")

        # UpdateEventPluginResource rejects cross-business update when lacking global permission
        foreign_ep = SimpleNamespace(plugin_id="biz9_src", version="1.0.0", bk_biz_id=9, plugin_type="http_push")
        with mock.patch.object(
            ep_resources.EventPlugin.objects, "get", return_value=foreign_ep
        ), mock.patch.object(
            ep_resources, "get_request", return_value=biz_req
        ), mock.patch.object(
            ep_resources, "Permission"
        ) as perm_cls:
            perm_cls.return_value.is_allowed.side_effect = PermissionDeniedError("denied")
            with self.assertRaises(PermissionDeniedError):
                ep_resources.UpdateEventPluginResource().perform_request(
                    {"plugin_id": "biz9_src", "version": "1.0.0", "bk_biz_id": 2}
                )

        # CreateEventPluginInstanceResource scopes plugin lookup to global (0) + target bk_biz_id
        with mock.patch.object(
            ep_resources.EventPlugin.objects, "get", side_effect=ep_resources.EventPlugin.DoesNotExist
        ) as mock_install_get:
            with self.assertRaises(DRFValidationError):
                ep_resources.CreateEventPluginInstanceResource().validate_request_data(
                    {
                        "bk_biz_id": "2",
                        "plugin_id": "biz9_src",
                        "version": "1.0.0",
                        "config_params": {},
                    }
                )
        self.assertEqual(mock_install_get.call_args[1]["bk_biz_id__in"], [0, "2"])

        # event_plugin_media allows MANAGE_COLLECTION fallback and sandboxes XML responses
        req = SimpleNamespace(user=SimpleNamespace(username="tester"))
        biz_plugin = SimpleNamespace(bk_biz_id=2, version="1.0.0")
        xml_bytes = b"<root/>"
        fake_xml = FileResponse(io.BytesIO(xml_bytes), filename="info.xml", content_type="application/xml")
        with mock.patch.object(ep_views.EventPluginV2.objects, "get", return_value=biz_plugin), mock.patch.object(
            ep_views, "Permission"
        ) as perm_cls, mock.patch.object(
            ep_views.resource.event_plugin,
            "get_event_plugin",
            return_value={"package_dir": "pkg", "ingest_config": {}},
        ), mock.patch.object(
            ep_views.resource.event_plugin,
            "get_event_plugin_instance",
            return_value={"instances": []},
        ), mock.patch.object(
            ep_views.PackageHandler, "get_media_root", return_value="/tmp"
        ), mock.patch.object(
            ep_views, "serve", return_value=fake_xml
        ):
            perm_cls.return_value.is_allowed_by_biz.side_effect = [False, True]
            resp = ep_views.event_plugin_media(req, plugin_id="demo", path="info.xml")
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
        self.assertEqual(resp["Content-Security-Policy"], "sandbox")

    def test_as_code_and_plugin_and_export_import_archive_integration(self):
        from rest_framework.exceptions import ValidationError

        from core.errors.export_import import UploadPackageError
        from core.errors.plugin import PluginParseError
        from monitor_web.as_code.resources import ImportConfigFileResource
        from monitor_web.export_import.resources import UploadPackageResource
        from monitor_web.plugin.resources import PluginImportResource

        # as_code valid zip + normalized equivalent paths + limit error
        as_code_res = ImportConfigFileResource()
        valid_zip = _make_zip(
            [
                ("configs/rule/demo.yaml", b"name: demo"),
                ("configs/./rule/dot.json", b'{"name": "dot"}'),
                ("configs//rule//slash.yml", b"name: slash"),
                ("././configs/rule/./sub/nested.yaml", b"name: nested"),
                ("configs/rule/CPU:high.yaml", b"name: colon"),
                ("./configs/notice/demo.json", b"{}"),
                (r"configs\action\win.yaml", b"name: win"),
                ("configs/../escape.yaml", b"nope"),
                ("configs/rule/../notice/escape2.yaml", b"nope"),
                ("/configs/rule/abs.yaml", b"nope"),
                ("C:/configs/rule/drive.yaml", b"nope"),
                ("configs/rule/bad\x00.yaml", b"nope"),
                ("other/file.yaml", b"nope"),
            ]
        )
        uploaded = SimpleUploadedFile("demo.zip", valid_zip.getvalue())
        configs = as_code_res.decompression_and_read(uploaded)
        self.assertEqual(
            configs,
            {
                "rule/demo.yaml": "name: demo",
                "rule/dot.json": '{"name": "dot"}',
                "rule/slash.yml": "name: slash",
                "rule/sub/nested.yaml": "name: nested",
                "rule/CPU:high.yaml": "name: colon",
                "notice/demo.json": "{}",
                "action/win.yaml": "name: win",
            },
        )
        self.assertIsNone(ImportConfigFileResource.parse_config_file_name("configs/rule/dir.yaml/"))

        # Normalized path collisions in both ZIP and tar.gz (either member order) must be rejected
        collision_pairs = [
            [(r"configs/rule/ops\cpu.json", b'{"name": "a"}'), ("configs/rule/ops/cpu.json", b'{"name": "b"}')],
            [("configs/rule/ops/cpu.json", b'{"name": "b"}'), (r"configs/rule/ops\cpu.json", b'{"name": "a"}')],
            [("configs/rule/a.json", b'{"name": "a"}'), ("configs/./rule/a.json", b'{"name": "b"}')],
            [("configs/./rule/a.json", b'{"name": "b"}'), ("configs/rule/a.json", b'{"name": "a"}')],
        ]
        for pair in collision_pairs:
            with self.assertRaises(ValidationError) as ctx:
                as_code_res.decompression_and_read(SimpleUploadedFile("dup.zip", _make_zip(pair).getvalue()))
            self.assertIn("重复", str(ctx.exception))
            with self.assertRaises(ValidationError) as ctx:
                as_code_res.decompression_and_read(SimpleUploadedFile("dup.tar.gz", _make_tar_gz(pair).getvalue()))
            self.assertIn("重复", str(ctx.exception))

        # Equivalent paths in default full import (incremental=False) must preserve existing strategies
        from bkmonitor.as_code import parse as as_code_parse

        equiv_zip = _make_zip(
            [
                ("configs/./rule/a.json", b'{"name": "a"}'),
                ("configs//rule/b.yaml", b"name: b\n"),
            ]
        )
        parsed_configs = as_code_res.decompression_and_read(SimpleUploadedFile("equiv.zip", equiv_zip.getvalue()))
        excluded_paths = []
        mock_strategy_qs = mock.MagicMock()

        def capture_exclude(**kwargs):
            excluded_paths.append(sorted(kwargs.get("path__in", [])))
            res_qs = mock.MagicMock()
            res_qs.values_list.return_value = []
            return res_qs

        mock_strategy_qs.exclude.side_effect = capture_exclude
        mock_empty_qs = mock.MagicMock()
        mock_empty_qs.__iter__.return_value = iter([])
        mock_empty_qs.only.return_value = []
        mock_empty_qs.values_list.return_value = []
        mock_empty_qs.exclude.return_value = mock_empty_qs

        with mock.patch.object(as_code_parse, "convert_duty_rules", return_value=[]), mock.patch.object(
            as_code_parse, "convert_notices", return_value=[]
        ), mock.patch.object(as_code_parse, "convert_actions", return_value=[]), mock.patch.object(
            as_code_parse, "convert_rules", return_value=[]
        ) as mock_convert_rules, mock.patch.object(
            as_code_parse, "convert_assign_groups", return_value=[]
        ), mock.patch.object(
            as_code_parse.DutyRule.objects, "all", return_value=mock_empty_qs
        ), mock.patch.object(
            as_code_parse.UserGroup.objects, "filter", return_value=mock_empty_qs
        ), mock.patch.object(
            as_code_parse.ActionConfig.objects, "filter", return_value=mock_empty_qs
        ), mock.patch.object(
            as_code_parse.ActionPlugin.objects, "get", side_effect=as_code_parse.ActionPlugin.DoesNotExist
        ), mock.patch.object(
            as_code_parse.StrategyModel.objects, "filter", return_value=mock_strategy_qs
        ), mock.patch.object(
            as_code_parse.AlertAssignGroup.objects, "filter", return_value=mock_empty_qs
        ), mock.patch.object(
            as_code_parse.Strategy, "delete_by_strategy_ids"
        ) as mock_delete_strategies, mock.patch.object(
            as_code_parse, "get_user_group_strategies", return_value={}
        ), mock.patch.object(
            as_code_parse, "get_user_group_assign_rules", return_value={}
        ), mock.patch.object(
            as_code_parse, "get_action_config_strategy_dict", return_value={}
        ), mock.patch.object(
            as_code_parse, "get_action_config_rules", return_value={}
        ):
            errors = as_code_parse.import_code_config(
                bk_biz_id=2, app="as_code", configs=parsed_configs, overwrite=False, incremental=False
            )
        self.assertIsNone(errors)
        self.assertEqual(sorted(mock_convert_rules.call_args[1]["configs"].keys()), ["a.json", "b.yaml"])
        self.assertEqual(excluded_paths, [["a.json", "b.yaml"]])
        mock_delete_strategies.assert_called_once_with([])

        # Single-file re-import of a legacy backslash strategy path that would become a snippet must abort before import
        legacy_snippet_zip = SimpleUploadedFile(
            "legacy_snippet.zip",
            _make_zip([(r"configs/rule/snippets\cpu.json", b'{"name": "legacy"}')]).getvalue(),
        )
        legacy_task = SimpleNamespace(file=legacy_snippet_zip, result=None, save=mock.Mock())
        legacy_strategy_qs = mock.MagicMock()
        legacy_strategy_qs.values_list.return_value = [r"snippets\cpu.json"]
        with mock.patch.object(as_code_res, "create_task_record", return_value=legacy_task), mock.patch(
            "monitor_web.as_code.resources.StrategyModel.objects.filter", return_value=legacy_strategy_qs
        ) as mock_legacy_filter, mock.patch.object(as_code_res, "import_config") as mock_import_cfg:
            with self.assertRaises(ValidationError) as ctx:
                as_code_res.perform_request(
                    {
                        "bk_biz_id": 2,
                        "app": "as_code",
                        "overwrite": False,
                        "file": legacy_snippet_zip,
                        "incremental": False,
                    }
                )
        self.assertIn("配置片段", str(ctx.exception))
        mock_legacy_filter.assert_called_once_with(bk_biz_id=2, app="as_code", path__in=[r"snippets\cpu.json"])
        mock_import_cfg.assert_not_called()

        # Single-file re-import of a legacy backslash strategy path whose normalized path changes also aborts safely
        legacy_ops_tar = SimpleUploadedFile(
            "legacy_ops.tar.gz",
            _make_tar_gz([(r"configs/rule/ops\cpu.json", b'{"name": "legacy_ops"}')]).getvalue(),
        )
        legacy_ops_task = SimpleNamespace(file=legacy_ops_tar, result=None, save=mock.Mock())
        legacy_ops_qs = mock.MagicMock()
        legacy_ops_qs.values_list.return_value = [r"ops\cpu.json"]
        with mock.patch.object(as_code_res, "create_task_record", return_value=legacy_ops_task), mock.patch(
            "monitor_web.as_code.resources.StrategyModel.objects.filter", return_value=legacy_ops_qs
        ), mock.patch.object(as_code_res, "import_config") as mock_import_cfg:
            with self.assertRaises(ValidationError) as ctx:
                as_code_res.perform_request(
                    {
                        "bk_biz_id": 2,
                        "app": "as_code",
                        "overwrite": False,
                        "file": legacy_ops_tar,
                        "incremental": False,
                    }
                )
        self.assertIn("反斜杠", str(ctx.exception))
        mock_import_cfg.assert_not_called()

        # When no existing DB record uses the legacy backslash path, import proceeds normally
        fresh_snippet_zip = SimpleUploadedFile(
            "fresh_snippet.zip",
            _make_zip([(r"configs/rule/snippets\cpu.json", b'{"name": "fresh"}')]).getvalue(),
        )
        fresh_task = SimpleNamespace(file=fresh_snippet_zip, result=None, save=mock.Mock())
        empty_legacy_qs = mock.MagicMock()
        empty_legacy_qs.values_list.return_value = []
        with mock.patch.object(as_code_res, "create_task_record", return_value=fresh_task), mock.patch(
            "monitor_web.as_code.resources.StrategyModel.objects.filter", return_value=empty_legacy_qs
        ), mock.patch.object(as_code_res, "import_config", return_value={"result": True}) as mock_import_cfg:
            res = as_code_res.perform_request(
                {
                    "bk_biz_id": 2,
                    "app": "as_code",
                    "overwrite": False,
                    "file": fresh_snippet_zip,
                    "incremental": False,
                }
            )
        self.assertEqual(res, {"result": True})
        mock_import_cfg.assert_called_once()

        # Pure Windows ZIP path (configs\rule\win.yaml) triggers no legacy POSIX DB lookup
        win_zip = SimpleUploadedFile(
            "win.zip",
            _make_zip([(r"configs\rule\win.yaml", b"name: win\n")]).getvalue(),
        )
        win_task = SimpleNamespace(file=win_zip, result=None, save=mock.Mock())
        with mock.patch.object(as_code_res, "create_task_record", return_value=win_task), mock.patch(
            "monitor_web.as_code.resources.StrategyModel.objects.filter"
        ) as mock_win_filter, mock.patch.object(
            as_code_res, "import_config", return_value={"result": True}
        ) as mock_import_cfg:
            as_code_res.perform_request(
                {
                    "bk_biz_id": 2,
                    "app": "as_code",
                    "overwrite": False,
                    "file": win_zip,
                    "incremental": False,
                }
            )
        mock_win_filter.assert_not_called()
        mock_import_cfg.assert_called_once()

        with mock.patch("monitor_web.as_code.resources.iter_archive_files", side_effect=ArchiveLimitError("limit")):
            with self.assertRaises(ValidationError):
                as_code_res.decompression_and_read(SimpleUploadedFile("demo.zip", b"x"))

        # export_import valid tar + limit error
        exp_res = UploadPackageResource()
        exp_res.parse_path = tempfile.mkdtemp()
        try:
            valid_tar = _make_tar_gz([("strategy_config_directory/s1.json", b'{"name": "s1"}')])
            exp_res.file_manager = SimpleNamespace(
                file_obj=SimpleNamespace(file_data=SimpleNamespace(file=valid_tar))
            )
            exp_res.un_tar_package()
            self.assertTrue(os.path.exists(os.path.join(exp_res.parse_path, "strategy_config_directory", "s1.json")))

            with mock.patch(
                "monitor_web.export_import.resources.extract_archive_to_dir",
                side_effect=ArchiveLimitError("limit"),
            ):
                with self.assertRaises(UploadPackageError) as ctx:
                    exp_res.un_tar_package()
                self.assertIn("limit", str(ctx.exception))
        finally:
            shutil.rmtree(exp_res.parse_path, ignore_errors=True)

        # plugin valid tar + limit error
        plugin_res = PluginImportResource()
        plugin_res.tmp_path = tempfile.mkdtemp()
        try:
            plugin_tar = _make_tar_gz([("linux/demo_plugin/info/meta.yaml", b"plugin_type: Exporter\n")])
            plugin_res.un_tar_gz_file(plugin_tar)
            self.assertEqual(plugin_res.filename_list, ["linux/demo_plugin/info/meta.yaml"])
            self.assertTrue(
                os.path.exists(os.path.join(plugin_res.tmp_path, "linux", "demo_plugin", "info", "meta.yaml"))
            )

            with mock.patch(
                "monitor_web.plugin.resources.extract_archive_to_dir",
                side_effect=ArchiveLimitError("limit"),
            ):
                with self.assertRaises(PluginParseError):
                    plugin_res.un_tar_gz_file(io.BytesIO(b""))
        finally:
            shutil.rmtree(plugin_res.tmp_path, ignore_errors=True)

        # Additional extractors: event_plugin handler, file_manager, datadog manager
        from core.errors.event_plugin import PluginParseError as EventPluginParseError
        from fta_web.event_plugin.handler import PackageHandler
        from monitor_web.commons.file_manager import (
            FileManagerException,
            PluginFileManager,
        )
        from monitor_web.plugin.manager.datadog import DataDogPluginManager

        with mock.patch(
            "fta_web.event_plugin.handler.iter_archive_files", side_effect=ArchiveLimitError("limit")
        ):
            with self.assertRaises(EventPluginParseError):
                PackageHandler.from_tar_file(io.BytesIO(b""))

        # PackageHandler.from_tar_file preserves ..meta.yaml and POSIX colon filenames while skipping traversal
        saved_paths = []
        ep_tar = _make_tar_gz(
            [
                ("..meta.yaml", b"plugin_id: dotdot"),
                ("sub/..meta.yaml", b"nested: true"),
                ("docs/CPU:high.md", b"doc"),
                ("../escape.yaml", b"bad1"),
                ("sub/../escape2.yaml", b"bad2"),
                ("C:drive.yaml", b"bad3"),
            ]
        )
        with mock.patch.object(PackageHandler, "get_media_root", return_value="/tmp/ep_test"), mock.patch(
            "fta_web.event_plugin.handler.default_storage.save",
            side_effect=lambda path, content: saved_paths.append(path),
        ):
            pkg = PackageHandler.from_tar_file(ep_tar)
        prefix = os.path.join("/tmp/ep_test", pkg.package_dir) + os.sep
        saved_rel = [p[len(prefix) :] for p in saved_paths]
        self.assertEqual(saved_rel, ["..meta.yaml", "sub/..meta.yaml", "docs/CPU:high.md"])

        with mock.patch(
            "monitor_web.commons.file_manager.extract_archive_to_dir", side_effect=ArchiveLimitError("limit")
        ):
            with self.assertRaises(FileManagerException):
                PluginFileManager.extract_file(io.BytesIO(b""), "/tmp/unused")

        dd_zip = _make_zip([("a.txt", b"12345"), ("b.txt", b"67890")])
        tmp_dd = tempfile.mkdtemp()
        try:
            with zipfile.ZipFile(dd_zip, "r") as zf:
                with self.assertRaises(ArchiveLimitError):
                    DataDogPluginManager._safe_extractall(zf, tmp_dd, max_bytes=8)
                with self.assertRaises(ArchiveLimitError):
                    DataDogPluginManager._safe_extractall(zf, tmp_dd, max_members=1)

            # Directory entry with non-zero payload is rejected uniformly via archive.py
            bad_dir_buf = io.BytesIO()
            with zipfile.ZipFile(bad_dir_buf, "w") as zf:
                zf.writestr("dir/", b"non-empty-dir-data")
            bad_dir_buf.seek(0)
            with zipfile.ZipFile(bad_dir_buf, "r") as zf:
                with self.assertRaises(ArchiveLimitError):
                    DataDogPluginManager._safe_extractall(zf, tmp_dd)

            # Zip symlink member is skipped without extracting target text
            sym_zip_buf = io.BytesIO()
            with zipfile.ZipFile(sym_zip_buf, "w") as zf:
                zi = zipfile.ZipInfo("link_entry")
                zi.external_attr = (0o120777 << 16)
                zf.writestr(zi, b"target_path")
                zf.writestr("regular.txt", b"ok")
            sym_zip_buf.seek(0)
            extracted = extract_archive_to_dir(sym_zip_buf, tmp_dd, is_zip=True)
            self.assertEqual(extracted, ["regular.txt"])
            self.assertFalse(os.path.exists(os.path.join(tmp_dd, "link_entry")))

            # Skip mode applies the same backslash and colon path normalization as strict mode
            tricky_zip = _make_zip(
                [
                    (r"sub\..\..\outside.txt", b"bad1"),
                    ("C:drive_prefixed.txt", b"bad2"),
                    ("nested/good.txt", b"good"),
                ]
            )
            with zipfile.ZipFile(tricky_zip, "r") as zf:
                DataDogPluginManager._safe_extractall(zf, tmp_dd)
            self.assertTrue(os.path.exists(os.path.join(tmp_dd, "nested", "good.txt")))
            self.assertFalse(os.path.exists(os.path.join(tmp_dd, "C:drive_prefixed.txt")))
            self.assertFalse(os.path.exists(os.path.join(tmp_dd, "outside.txt")))
        finally:
            shutil.rmtree(tmp_dd, ignore_errors=True)
