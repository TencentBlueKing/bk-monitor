"""Unit tests for K8s node-filtered collector discovery and host bk-gse-agent read-only inspection."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings
from kubernetes import client as k8s_client

from apps.exceptions import ValidationError
from apps.log_admin_resource.gse_agent_probe import (
    GSE_AGENT_PROBE_PROTOCOL,
    GSE_AGENT_PROBE_SCRIPT_PATH,
    GSE_AGENT_PROBE_VERSION,
    MAX_GSE_AGENT_PROBE_OUTPUT_BYTES,
    build_gse_agent_probe_evidence,
    gse_agent_probe_arguments,
    parse_and_validate_gse_agent_probe_output,
)
from apps.log_admin_resource.handlers.host_inspection import (
    FUNCTIONS as HOST_FUNCTIONS,
    START_FUNC_NAME as HOST_START_FUNC_NAME,
    start_host_inspection,
)
from apps.log_admin_resource.handlers.k8s_inspection import (
    EVIDENCE_GROUPS,
    FUNCTIONS as K8S_FUNCTIONS,
    START_FUNC_NAME as K8S_START_FUNC_NAME,
    _normalize_groups,
    _select_runnable_evidence_groups,
    start_k8s_inspection,
)
from apps.log_admin_resource.inspection_tasks import (
    TASK_TYPE_HOST_INSPECTION,
    TASK_TYPE_K8S_INSPECTION,
    ResourceInspectionTaskRecord,
)
from apps.log_admin_resource.k8s_inspection_client import K8sInspectionClient
from apps.log_admin_resource.k8s_tasks import _discover_candidates, run_k8s_inspection
from apps.log_admin_resource.schema import validate_params
from apps.log_admin_resource.tasks import run_host_inspection
from apps.tests.log_admin_resource.test_k8s_inspection import (
    TEST_CACHES,
    candidate,
    collector as make_collector,
    collector_pod,
    daemon_set,
    task_cache,
)


def pod_target():
    return {
        "type": "pod_container",
        "namespace": "default",
        "pod_name": "app-1",
        "container_name": "app",
    }


def _run_shell_probe_against_temp_root(temp_root: Path, *extra_args: str) -> subprocess.CompletedProcess:
    """Execute gse_agent_inspection.sh against a temporary root by substituting only the test root allowlist."""
    script_text = GSE_AGENT_PROBE_SCRIPT_PATH.read_text(encoding="utf-8")
    root_str = str(temp_root.resolve())
    patched_script = script_text.replace("/|/var/host)", f"/|/var/host|{root_str})")
    return subprocess.run(
        ["/bin/sh", "-s", "--", root_str, *extra_args],
        input=patched_script,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )


def _sample_gse_agent_probe_output(*, host_root: str = "/var/host") -> str:
    import base64

    conf_payload = (
        b'{"enable_static_access": false, "log": "/var/log/gse2_demo", "log_level": "INFO", '
        b'"cloud_id": 0, "token": "super-secret-token", "password": "secret-password"}'
    )
    warn_payload = "\n".join(
        [
            "W1217 14:06:51.276000 10011 data_connection.cc:210] [data-connection] peer 127.0.0.10:28625 keepalive timeout",
            "W1217 14:06:51.276100 10011 data_connection.cc:215] [data-connection] make reconnect now. keepalive-duration(80001ms), max-timeout(75000ms), reconnect(0)",
            "W1218 09:10:00.000000 10011 data_connection.cc:210] [data-connection] peer 127.0.0.10:28625 keepalive timeout",
            "W1218 09:10:00.001000 10011 data_connection.cc:215] [data-connection] make reconnect now. keepalive-duration(76000ms), max-timeout(75000ms), reconnect(1)",
            "W1219 10:00:00.000000 10012 data_connection.cc:215] [data-connection] make reconnect now. peer 127.0.0.11:28625 keepalive-duration(78000ms), max-timeout(75000ms), reconnect(0)",
        ]
    ).encode("utf-8")
    info_payload = "\n".join(
        [
            "I1217 14:06:30.000000 10011 data_connection.cc:100] [data-connection] heartbeat ok 127.0.0.10:28625 keepalive-duration(30000ms)",
            "I1217 14:06:30.010000 10012 data_connection.cc:100] [data-connection] heartbeat ok 127.0.0.11:28625 keepalive-duration(30000ms)",
            "I1217 14:06:30.020000 10013 data_connection.cc:100] [data-connection] heartbeat ok 127.0.0.12:28625 keepalive-duration(30000ms)",
            "I1217 14:06:30.030000 10014 data_connection.cc:100] [data-connection] heartbeat ok 127.0.0.13:28625 keepalive-duration(30000ms)",
            "I1217 14:06:30.040000 10015 data_connection.cc:100] [data-connection] heartbeat ok 127.0.0.14:28625 keepalive-duration(30000ms)",
            "I1217 14:06:51.333000 10011 data_connection.cc:150] [data-connection] connected to 127.0.0.15:28625",
        ]
    ).encode("utf-8")

    kv_pairs = [
        ("protocol", GSE_AGENT_PROBE_PROTOCOL),
        ("probe_version", GSE_AGENT_PROBE_VERSION),
        ("host_root", host_root),
        ("conf_candidate_count", "1"),
        ("conf_path", f"{host_root.rstrip('/')}/usr/local/gse2_demo/agent/etc/gse_agent.conf"),
        ("gse_agent_conf.resolved_path", f"{host_root.rstrip('/')}/usr/local/gse2_demo/agent/etc/gse_agent.conf"),
        ("gse_agent_conf.mtime_epoch", "1700000000"),
        ("configured_log_dir", "/var/log/gse2_demo"),
        ("log_dir", f"{host_root.rstrip('/')}/var/log/gse2_demo"),
        ("warn_log_path", f"{host_root.rstrip('/')}/var/log/gse2_demo/bk-gse-agent-system.WARN"),
        ("gse_agent_warn_log.resolved_path", f"{host_root.rstrip('/')}/var/log/gse2_demo/bk-gse-agent-system.WARN"),
        ("gse_agent_warn_log.mtime_epoch", "1700000100"),
        ("info_log_path", f"{host_root.rstrip('/')}/var/log/gse2_demo/bk-gse-agent-system.INFO"),
        ("gse_agent_info_log.resolved_path", f"{host_root.rstrip('/')}/var/log/gse2_demo/bk-gse-agent-system.INFO"),
        ("gse_agent_info_log.mtime_epoch", "1700000101"),
    ]
    streams = [
        ("gse_agent_conf", f"{host_root.rstrip('/')}/usr/local/gse2_demo/agent/etc/gse_agent.conf", conf_payload),
        ("gse_agent_warn_log", f"{host_root.rstrip('/')}/var/log/gse2_demo/bk-gse-agent-system.WARN", warn_payload),
        ("gse_agent_info_log", f"{host_root.rstrip('/')}/var/log/gse2_demo/bk-gse-agent-system.INFO", info_payload),
    ]
    lines = [f"BKLOG_KV\t{k}\t{v}" for k, v in kv_pairs]
    for name, path, raw in streams:
        encoded = base64.b64encode(raw).decode("ascii")
        lines.append(f"BKLOG_STREAM\t{name}\t{path}\t{len(raw)}\t{len(raw)}\tfalse\t{len(encoded)}")
        lines.append(f"BKLOG_B64\t{name}\t{encoded}")
        lines.append(f"BKLOG_END_STREAM\t{name}")
    lines.extend(
        [
            f"BKLOG_KV\tmanifest_kv_count\t{len(kv_pairs)}",
            f"BKLOG_KV\tmanifest_stream_count\t{len(streams)}",
            f"BKLOG_KV\toutput_budget_bytes\t{MAX_GSE_AGENT_PROBE_OUTPUT_BYTES}",
            "BKLOG_KV\toutput_budget_exhausted\tfalse",
            "BKLOG_KV\tcompleted\ttrue",
        ]
    )
    return "\n".join(lines)


class K8sNodeFilteredDiscoveryTest(SimpleTestCase):
    @patch("apps.log_admin_resource.k8s_inspection_client.Bcs")
    def test_list_pods_forwards_field_selector_and_label_selector(self, bcs_class):
        response = k8s_client.V1PodList(
            items=[k8s_client.V1Pod(metadata=k8s_client.V1ObjectMeta(name="collector-node-a"))]
        )
        bcs = bcs_class.return_value
        bcs.api_instance_core_v1.list_namespaced_pod.return_value = response
        bcs.api_instance_core_v1.list_pod_for_all_namespaces.return_value = response
        client = K8sInspectionClient("BCS-K8S-1")

        self.assertEqual(
            len(
                client.list_pods(
                    "kube-system", label_selector="name=bkunifylogbeat-bklog", field_selector="spec.nodeName=node-1"
                )
            ),
            1,
        )
        self.assertEqual(len(client.list_pods(field_selector="spec.nodeName=node-1")), 1)
        bcs.api_instance_core_v1.list_namespaced_pod.assert_called_once_with(
            namespace="kube-system",
            _request_timeout=10,
            label_selector="name=bkunifylogbeat-bklog",
            field_selector="spec.nodeName=node-1",
        )
        bcs.api_instance_core_v1.list_pod_for_all_namespaces.assert_called_once_with(
            _request_timeout=10,
            field_selector="spec.nodeName=node-1",
        )

    def test_discover_candidates_pushes_node_field_selector_and_single_ds_label_selector(self):
        ds = daemon_set(namespace="kube-system")
        pod_on_node_1 = collector_pod(name="collector-node-1", node="node-1")
        pod_on_node_2 = collector_pod(name="collector-node-2", node="node-2")

        client = MagicMock()
        client.list_daemon_sets.side_effect = lambda ns=None: [ds]
        client.list_pods.side_effect = lambda ns=None, *, label_selector=None, field_selector=None: [
            p for p in (pod_on_node_1, pod_on_node_2) if f"spec.nodeName={p['spec']['nodeName']}" == field_selector
        ]

        candidates, contracts, warnings = _discover_candidates(
            client=client,
            cluster_id="BCS-K8S-1",
            node_name="node-1",
            required_bk_envs=["bkte"],
        )

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].pod_name, "collector-node-1")
        self.assertEqual(len(contracts), 1)
        self.assertEqual(warnings, [])
        client.list_pods.assert_called_once_with(
            "kube-system",
            label_selector="name=bkunifylogbeat-bklog",
            field_selector="spec.nodeName=node-1",
        )

    def test_discover_candidates_with_multiple_daemonsets_in_same_namespace_uses_node_field_selector_only(self):
        ds1 = daemon_set(namespace="kube-system", name="bk-log-collector-a")
        ds1["metadata"]["uid"] = "ds-uid-1"
        ds2 = daemon_set(namespace="kube-system", name="bk-log-collector-b")
        ds2["metadata"]["uid"] = "ds-uid-2"
        ds2["spec"]["selector"]["matchLabels"] = {"name": "bkunifylogbeat-alt"}
        ds2["spec"]["template"]["metadata"] = {"labels": {"name": "bkunifylogbeat-alt"}}

        pod1 = collector_pod(name="collector-a", uid="pod-uid-1", node="node-1", ds_uid="ds-uid-1")
        pod1["metadata"]["ownerReferences"][0]["name"] = "bk-log-collector-a"
        pod2 = collector_pod(name="collector-b", uid="pod-uid-2", node="node-1", ds_uid="ds-uid-2")
        pod2["metadata"]["ownerReferences"][0]["name"] = "bk-log-collector-b"
        pod2["metadata"]["labels"] = {"name": "bkunifylogbeat-alt"}

        client = MagicMock()
        client.list_daemon_sets.side_effect = lambda ns=None: [ds1, ds2]
        client.list_pods.return_value = [pod1, pod2]

        candidates, _, _ = _discover_candidates(
            client=client,
            cluster_id="BCS-K8S-1",
            node_name="node-1",
            required_bk_envs=["bkte"],
        )

        self.assertEqual({item.pod_name for item in candidates}, {"collector-a", "collector-b"})
        client.list_pods.assert_called_once_with("kube-system", field_selector="spec.nodeName=node-1")


class GseAgentShellProbeAndParserTest(SimpleTestCase):
    def test_production_script_rejects_disallowed_host_root_and_setup_path_arguments(self):
        for args in (
            [],
            ["/tmp"],
            ["../var/host"],
            ["/", "relative/path"],
            ["/", "/opt/../etc"],
            ["/", "/opt/gse;id"],
            ["/", "/opt/gse", "extra"],
        ):
            proc = subprocess.run(
                ["/bin/sh", str(GSE_AGENT_PROBE_SCRIPT_PATH), *args],
                text=True,
                capture_output=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 64, f"expected exit 64 for args={args}")

        with self.assertRaises(ValueError):
            gse_agent_probe_arguments("/tmp")
        self.assertEqual(gse_agent_probe_arguments("/", setup_path="/opt/custom_gse/"), ("/", "/opt/custom_gse"))
        self.assertEqual(gse_agent_probe_arguments("/", setup_path="/opt/../bad"), ("/",))

    def test_shell_probe_end_to_end_returns_bounded_sanitized_raw_logs_without_dropping_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf_dir = root / "usr/local/gse2_demo/agent/etc"
            log_dir = root / "var/log/gse2_demo"
            conf_dir.mkdir(parents=True)
            log_dir.mkdir(parents=True)

            (conf_dir / "gse_agent.conf").write_text(
                '{"enable_static_access": false, "log": "/var/log/gse2_demo", "cloud_id": 0, '
                '"token": "my-secret-token", "password": "my-secret-password"}\n',
                encoding="utf-8",
            )
            warn_real = log_dir / "bk-gse-agent-system.node.root.log.WARNING.20261217-140000.100"
            warn_real.write_text(
                "\n".join(
                    [
                        "[W1217 14:06:51.276000 1001-10011 ipc_server.cc:88] ipc channel write failed errno=32",
                        "[W1217 14:06:51.276100 1001-10011 data_connection.cc:215] [data-connection] make reconnect now. keepalive-duration(80001ms), max-timeout(75000ms), reconnect(0)",
                        "W1218 09:10:00.001000 10011 auth.cc:42] handshake failed token=raw-warn-secret-999",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            # Relative symlink for WARN (standard glog layout).
            os.symlink(warn_real.name, log_dir / "bk-gse-agent-system.WARN")

            info_real = log_dir / "bk-gse-agent-system.node.root.log.INFO.20261217-140000.100"
            info_real.write_text(
                "\n".join(
                    [
                        "[I1217 14:06:29.000000 1001-10001 agent.cc:50] agent config reloaded successfully",
                        "[I1217 14:06:30.000000 1001-10011 data_connection.cc:100] [data-connection] heartbeat ok 127.0.0.10:28625",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            # Host-absolute symlink for INFO: must remap safely under temp host root.
            os.symlink(
                f"/var/log/gse2_demo/{info_real.name}",
                log_dir / "bk-gse-agent-system.INFO",
            )

            proc = _run_shell_probe_against_temp_root(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)

            parsed = parse_and_validate_gse_agent_probe_output(proc.stdout)
            probe = build_gse_agent_probe_evidence(parsed)

            self.assertEqual(probe["status"], "success")
            self.assertEqual(probe["code"], "gse_agent_runtime_inspected")
            self.assertEqual(probe["warnings"], [])

            config_proj = probe["evidence"]["config"]["safe_projection"]
            self.assertTrue(config_proj["parsed"])
            self.assertFalse(config_proj["enable_static_access"])
            self.assertEqual(config_proj["log"], "/var/log/gse2_demo")
            self.assertNotIn("token", config_proj)
            self.assertNotIn("password", config_proj)

            files_by_name = {item["name"]: item for item in probe["evidence"]["files"]}
            self.assertEqual(set(files_by_name), {"warn", "info"})
            self.assertEqual(probe["evidence"]["unavailable_files"], [])
            self.assertGreater(probe["evidence"]["returned_size_bytes"], 0)
            self.assertFalse(probe["evidence"]["truncated"])

            # Non-data-connection WARN and INFO lines must be preserved verbatim (with secrets redacted).
            warn_content = files_by_name["warn"]["content"]
            self.assertIn("ipc channel write failed errno=32", warn_content)
            self.assertIn("make reconnect now", warn_content)
            self.assertIn("token=***", warn_content)
            self.assertNotIn("raw-warn-secret-999", warn_content)

            info_content = files_by_name["info"]["content"]
            self.assertIn("agent config reloaded successfully", info_content)
            self.assertIn("heartbeat ok 127.0.0.10:28625", info_content)

    def test_runtime_log_options_filters_gse_agent_logs_strictly_after_redaction(self):
        parsed = parse_and_validate_gse_agent_probe_output(_sample_gse_agent_probe_output(host_root="/var/host"))
        parsed["streams"]["gse_agent_warn_log"]["content"] = "\n".join(
            [
                "[W1217 14:06:50.000000 1001-10011 pre.cc:10] context line before",
                "[W1217 14:06:51.000000 1001-10011 ipc.cc:20] ipc_channel broken pipe password=leak-me-not",
                "[W1217 14:06:52.000000 1001-10011 post.cc:30] context line after",
            ]
        )

        filtered = build_gse_agent_probe_evidence(
            parsed,
            runtime_log_options={
                "keywords": ["ipc_channel"],
                "match": "any",
                "case_sensitive": False,
                "context_lines": 1,
            },
        )
        self.assertEqual(filtered["status"], "success")
        self.assertEqual(filtered["code"], "gse_agent_runtime_inspected")
        self.assertEqual(filtered["evidence"]["filter"]["matched_lines"], 1)
        files_by_name = {item["name"]: item for item in filtered["evidence"]["files"]}
        self.assertNotIn("content", files_by_name["warn"])
        warn_lines = files_by_name["warn"]["filter_result"]["lines"]
        self.assertEqual(len(warn_lines), 3)
        self.assertTrue(warn_lines[1]["matched"])
        self.assertIn("password=***", warn_lines[1]["content"])
        self.assertNotIn("leak-me-not", str(filtered))

        # Filtering by the original secret value must NOT match because redaction runs first.
        probe_secret = build_gse_agent_probe_evidence(
            parsed,
            runtime_log_options={
                "keywords": ["leak-me-not"],
                "match": "any",
                "case_sensitive": False,
                "context_lines": 0,
            },
        )
        self.assertEqual(probe_secret["evidence"]["filter"]["matched_lines"], 0)

    def test_shell_probe_rejects_escaped_symlink_and_handles_missing_files_gracefully(self):
        with tempfile.TemporaryDirectory() as outer, tempfile.TemporaryDirectory() as tmp:
            outside_file = Path(outer) / "outside.log"
            outside_file.write_text("sensitive outside content\n", encoding="utf-8")

            root = Path(tmp)
            log_dir = root / "var/log/gse2_demo"
            log_dir.mkdir(parents=True)
            # Relative symlink escaping outside the allowed host root.
            rel_escape = os.path.relpath(outside_file, log_dir)
            os.symlink(rel_escape, log_dir / "bk-gse-agent-system.WARN")

            proc = _run_shell_probe_against_temp_root(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)

            parsed = parse_and_validate_gse_agent_probe_output(proc.stdout)
            probe = build_gse_agent_probe_evidence(parsed)

            self.assertEqual(probe["status"], "warning")
            self.assertEqual(probe["code"], "gse_agent_symlink_escaped")
            self.assertIn("gse_agent_symlink_escaped", {item["code"] for item in probe["warnings"]})
            self.assertNotIn("sensitive outside content", str(probe))

    def test_shell_probe_handles_permission_denied_with_structured_warning(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores chmod 000 read permissions")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "var/log/gse2_demo"
            log_dir.mkdir(parents=True)
            warn_file = log_dir / "bk-gse-agent-system.WARN"
            warn_file.write_text("W1217 14:06:51.000 10011 test] make reconnect now\n", encoding="utf-8")
            warn_file.chmod(0)
            try:
                proc = _run_shell_probe_against_temp_root(root)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                parsed = parse_and_validate_gse_agent_probe_output(proc.stdout)
                probe = build_gse_agent_probe_evidence(parsed)
                self.assertEqual(probe["status"], "warning")
                self.assertEqual(probe["code"], "gse_agent_permission_denied")
            finally:
                warn_file.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def test_shell_probe_discovers_non_standard_path_from_host_proc_over_stale_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Stale legacy directory under /usr/local/gse that must NOT win over the active process.
            stale_conf = root / "usr/local/gse/agent/etc"
            stale_conf.mkdir(parents=True)
            (stale_conf / "gse_agent.conf").write_text('{"log": "/var/log/stale", "cloud_id": 99}\n', encoding="utf-8")

            # Active custom environment installation root.
            custom_conf = root / "custom_env/bk_gse/agent/etc"
            custom_log = root / "custom_data/gse_logs"
            proc_dir = root / "proc/4242"
            custom_conf.mkdir(parents=True)
            custom_log.mkdir(parents=True)
            proc_dir.mkdir(parents=True)

            (proc_dir / "cmdline").write_bytes(
                b"/custom_env/bk_gse/agent/bin/gse_agent\x00-f\x00/custom_env/bk_gse/agent/etc/gse_agent.conf\x00"
            )
            (custom_conf / "gse_agent.conf").write_text(
                '{"cloud_id": 7, "log": "/custom_data/gse_logs"}\n', encoding="utf-8"
            )
            (custom_log / "bk-gse-agent-system.WARN").write_text(
                "W1217 14:06:51.000 20001 data_connection.cc:215] [data-connection] make reconnect now. "
                "peer 127.0.0.20:28625 keepalive-duration(79000ms), max-timeout(75000ms), reconnect(0)\n",
                encoding="utf-8",
            )

            proc = _run_shell_probe_against_temp_root(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            probe = build_gse_agent_probe_evidence(parse_and_validate_gse_agent_probe_output(proc.stdout))

            self.assertEqual(probe["status"], "success")
            self.assertEqual(probe["evidence"]["discovery"]["gse_agent_pid"], 4242)
            self.assertEqual(probe["evidence"]["discovery"]["conf_source"], "process_argument")
            self.assertEqual(probe["evidence"]["config"]["safe_projection"]["cloud_id"], 7)
            files_by_name = {item["name"]: item for item in probe["evidence"]["files"]}
            self.assertIn("127.0.0.20:28625", files_by_name["warn"]["content"])

    def test_shell_probe_uses_setup_path_hint_and_resolves_host_directory_absolute_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Non-standard installation root discovered via NodeMan setup_path hint.
            conf_dir = root / "srv/tenant_a/gse_custom/agent/etc"
            real_log_dir = root / "data_disk/real_gse_logs"
            empty_nested_dir = root / "tmp/empty_dir"
            conf_dir.mkdir(parents=True)
            real_log_dir.mkdir(parents=True)
            empty_nested_dir.mkdir(parents=True)
            (root / "var/log").mkdir(parents=True)

            # Directory-level host-absolute symlink: /var/log/gse_link -> /data_disk/real_gse_logs
            os.symlink("/data_disk/real_gse_logs", root / "var/log/gse_link")
            warn_real = real_log_dir / "bk-gse-agent-system.node.root.log.WARNING.20261217-140000.100"
            warn_real.write_text(
                "W1217 14:06:51.000 30001 data_connection.cc:215] [data-connection] make reconnect now. "
                "peer 127.0.0.30:28625 keepalive-duration(81000ms), max-timeout(75000ms), reconnect(0)\n",
                encoding="utf-8",
            )
            # Second hop host-absolute file symlink inside the symlinked directory.
            os.symlink(
                f"/data_disk/real_gse_logs/{warn_real.name}",
                real_log_dir / "bk-gse-agent-system.WARN",
            )
            # First "log" points to an empty nested dir; second "log" points to the host symlinked log dir.
            (conf_dir / "gse_agent.conf").write_text(
                '{\n  "nested": {"log": "/tmp/empty_dir"},\n  "log": "/var/log/gse_link",\n  "cloud_id": 3\n}\n',
                encoding="utf-8",
            )

            proc = _run_shell_probe_against_temp_root(root, "/srv/tenant_a/gse_custom")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            probe = build_gse_agent_probe_evidence(parse_and_validate_gse_agent_probe_output(proc.stdout))

            self.assertEqual(probe["status"], "success")
            self.assertEqual(probe["evidence"]["discovery"]["conf_source"], "nodeman_setup_path")
            self.assertEqual(probe["evidence"]["discovery"]["setup_path_hint"], "/srv/tenant_a/gse_custom")
            self.assertEqual(probe["evidence"]["config"]["safe_projection"]["cloud_id"], 3)
            files_by_name = {item["name"]: item for item in probe["evidence"]["files"]}
            self.assertIn("127.0.0.30:28625", files_by_name["warn"]["content"])

    def test_shell_probe_prefers_process_with_valid_config_and_parses_single_line_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Unrelated process filtered out by /proc/<pid>/comm.
            (root / "proc/50").mkdir(parents=True)
            (root / "proc/50/comm").write_text("nginx\n", encoding="utf-8")
            (root / "proc/50/cmdline").write_bytes(b"/usr/sbin/nginx\x00")

            # Earlier gse_agent worker without -f must NOT short-circuit discovery.
            (root / "proc/100").mkdir(parents=True)
            (root / "proc/100/comm").write_text("gse_agent\n", encoding="utf-8")
            (root / "proc/100/cmdline").write_bytes(b"gse_agent\x00")

            # High-PID master gse_agent with valid -f pointing to a single-line minified JSON config.
            conf_dir = root / "srv/min_gse/agent/etc"
            real_logs = root / "custom_logs"
            (root / "tmp/empty").mkdir(parents=True)
            conf_dir.mkdir(parents=True)
            real_logs.mkdir(parents=True)
            (root / "proc/9900").mkdir(parents=True)
            (root / "proc/9900/comm").write_text("gse_agent\n", encoding="utf-8")
            (root / "proc/9900/cmdline").write_bytes(
                b"/srv/min_gse/agent/bin/gse_agent\x00-f\x00/srv/min_gse/agent/etc/gse_agent.conf\x00"
            )
            (conf_dir / "gse_agent.conf").write_text(
                '{"plugin":{"log":"/tmp/empty"},"log":"/custom_logs","cloud_id":5}\n',
                encoding="utf-8",
            )
            (real_logs / "bk-gse-agent-system.WARN").write_text(
                "W1217 14:06:51.000 40001 data_connection.cc:215] [data-connection] make reconnect now. "
                "peer 127.0.0.21:28625 keepalive-duration(82000ms), max-timeout(75000ms), reconnect(0)\n",
                encoding="utf-8",
            )

            proc = _run_shell_probe_against_temp_root(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            probe = build_gse_agent_probe_evidence(parse_and_validate_gse_agent_probe_output(proc.stdout))

            self.assertEqual(probe["status"], "success")
            self.assertEqual(probe["evidence"]["discovery"]["gse_agent_pid"], 9900)
            self.assertEqual(probe["evidence"]["discovery"]["conf_source"], "process_argument")
            files_by_name = {item["name"]: item for item in probe["evidence"]["files"]}
            self.assertIn("127.0.0.21:28625", files_by_name["warn"]["content"])

    def test_shell_probe_derives_agent_logs_from_symlinked_config_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_etc = root / "srv/real_gse/agent/etc"
            real_logs = root / "srv/real_gse/agent/logs"
            etc_gse = root / "etc/gse"
            real_etc.mkdir(parents=True)
            real_logs.mkdir(parents=True)
            etc_gse.mkdir(parents=True)

            # Config has no explicit "log" key; /etc/gse/gse_agent.conf symlinks to real_etc.
            (real_etc / "gse_agent.conf").write_text('{"cloud_id": 8}\n', encoding="utf-8")
            os.symlink("/srv/real_gse/agent/etc/gse_agent.conf", etc_gse / "gse_agent.conf")
            (real_logs / "bk-gse-agent-system.INFO").write_text(
                "I1217 14:06:30.000 50001 data_connection.cc:100] [data-connection] heartbeat ok 127.0.0.22:28625\n",
                encoding="utf-8",
            )

            proc = _run_shell_probe_against_temp_root(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            probe = build_gse_agent_probe_evidence(parse_and_validate_gse_agent_probe_output(proc.stdout))

            self.assertEqual(probe["status"], "success")
            files_by_name = {item["name"]: item for item in probe["evidence"]["files"]}
            self.assertIn("127.0.0.22:28625", files_by_name["info"]["content"])

    def test_shell_probe_is_strictly_read_only_and_never_invokes_discovered_binaries(self):
        script_text = GSE_AGENT_PROBE_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertNotIn("version_bin", script_text)
        self.assertNotIn("gse_agent_version", script_text)
        self.assertNotIn("/data/*/gse*/agent/etc/gse_agent.conf", script_text)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "binary_invoked"
            bin_dir = root / "usr/local/gse2_demo/agent/bin"
            conf_dir = root / "usr/local/gse2_demo/agent/etc"
            log_dir = root / "var/log/gse2_demo"
            bin_dir.mkdir(parents=True)
            conf_dir.mkdir(parents=True)
            log_dir.mkdir(parents=True)

            fake_bin = bin_dir / "gse_agent"
            fake_bin.write_text(f"#!/bin/sh\necho invoked > '{marker}'\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            (conf_dir / "gse_agent.conf").write_text('{"log": "/var/log/gse2_demo", "cloud_id": 1}\n', encoding="utf-8")
            (log_dir / "bk-gse-agent-system.WARN").write_text(
                "[W1217 14:06:51.000 1001-1001 test.cc:1] sample line\n", encoding="utf-8"
            )

            proc = _run_shell_probe_against_temp_root(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(marker.exists())
            probe = build_gse_agent_probe_evidence(parse_and_validate_gse_agent_probe_output(proc.stdout))
            self.assertEqual(probe["status"], "success")
            self.assertIsNone(probe["evidence"]["gse_agent_version"])

    def test_shell_probe_skips_non_root_proc_entries_when_proc_init_is_present(self):
        if os.geteuid() == 0:
            self.skipTest("test requires non-root euid to validate non-root /proc entry filtering")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "proc/1").mkdir(parents=True)
            (root / "proc/200").mkdir(parents=True)
            (root / "proc/200/comm").write_text("gse_agent\n", encoding="utf-8")
            (root / "proc/200/cmdline").write_bytes(
                b"/custom_unowned/bin/gse_agent\x00-f\x00/custom_unowned/etc/gse_agent.conf\x00"
            )
            (root / "proc/200/status").write_text("Name:\tgse_agent\nUid:\t1000\t1000\t1000\t1000\n", encoding="utf-8")

            other_conf = root / "custom_unowned/etc"
            other_conf.mkdir(parents=True)
            (other_conf / "gse_agent.conf").write_text('{"cloud_id": 999}\n', encoding="utf-8")

            fallback_conf = root / "usr/local/gse2_demo/agent/etc"
            fallback_conf.mkdir(parents=True)
            (fallback_conf / "gse_agent.conf").write_text('{"cloud_id": 11}\n', encoding="utf-8")

            proc = _run_shell_probe_against_temp_root(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            probe = build_gse_agent_probe_evidence(parse_and_validate_gse_agent_probe_output(proc.stdout))

            self.assertEqual(probe["status"], "success")
            self.assertIsNone(probe["evidence"]["discovery"]["gse_agent_pid"])
            self.assertEqual(probe["evidence"]["discovery"]["conf_source"], "fallback_scan")
            self.assertEqual(probe["evidence"]["config"]["safe_projection"]["cloud_id"], 11)

    def test_shell_probe_validates_status_uids_and_mount_namespace_helpers(self):
        script_text = GSE_AGENT_PROBE_SCRIPT_PATH.read_text(encoding="utf-8")
        helper_block = script_text.split('emit_kv "protocol"', 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc_root_ok = root / "proc_ok"
            proc_mixed_uid = root / "proc_mixed"
            proc_wrong_ns = root / "proc_wrong_ns"
            for directory in (proc_root_ok, proc_mixed_uid, proc_wrong_ns):
                (directory / "ns").mkdir(parents=True)

            (proc_root_ok / "status").write_text("Name:\tgse_agent\nUid:\t0\t0\t0\t0\n", encoding="utf-8")
            os.symlink("mnt:[4026531840]", proc_root_ok / "ns/mnt")

            (proc_mixed_uid / "status").write_text("Name:\tgse_agent\nUid:\t0\t1000\t1000\t1000\n", encoding="utf-8")
            os.symlink("mnt:[4026531840]", proc_mixed_uid / "ns/mnt")

            (proc_wrong_ns / "status").write_text("Name:\tgse_agent\nUid:\t0\t0\t0\t0\n", encoding="utf-8")
            os.symlink("mnt:[4026539999]", proc_wrong_ns / "ns/mnt")

            # Override only path_owner_uid in the subshell to isolate /proc/<pid>/status and ns/mnt checks.
            harness = "\n".join(
                [
                    helper_block.replace('if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then\n    exit 64\nfi', "").replace(
                        "HOST_ROOT=$1", "HOST_ROOT=/"
                    ),
                    "path_owner_uid() { printf '0'; }",
                    f"is_host_root_process '{proc_root_ok}' 'mnt:[4026531840]' && echo OK_ROOT || echo FAIL_ROOT",
                    f"is_host_root_process '{proc_mixed_uid}' 'mnt:[4026531840]' && echo OK_MIXED || echo FAIL_MIXED",
                    f"is_host_root_process '{proc_wrong_ns}' 'mnt:[4026531840]' && echo OK_NS || echo FAIL_NS",
                ]
            )
            proc = subprocess.run(
                ["/bin/sh", "-s"],
                input=harness,
                text=True,
                capture_output=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(lines, ["OK_ROOT", "FAIL_MIXED", "FAIL_NS"])

    def test_shell_probe_enforces_root_ownership_on_files_and_symlinks_when_enabled(self):
        if os.geteuid() == 0:
            self.skipTest("test requires non-root euid to validate ownership rejection")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_dir = root / "var/log/gse2_demo"
            log_dir.mkdir(parents=True)
            (log_dir / "bk-gse-agent-system.WARN").write_text(
                "[W1217 14:06:51.000 1001-1001 test.cc:1] sample\n", encoding="utf-8"
            )

            script_text = GSE_AGENT_PROBE_SCRIPT_PATH.read_text(encoding="utf-8")
            root_str = str(root.resolve())
            patched = script_text.replace("/|/var/host)", f"/|/var/host|{root_str})").replace(
                "require_root_ownership=false",
                "require_root_ownership=true",
                1,
            )
            proc = subprocess.run(
                ["/bin/sh", "-s", "--", root_str],
                input=patched,
                text=True,
                capture_output=True,
                check=False,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            parsed = parse_and_validate_gse_agent_probe_output(proc.stdout)
            probe = build_gse_agent_probe_evidence(parsed)
            self.assertEqual(probe["status"], "warning")
            self.assertNotIn("sample", str(probe))

    def test_build_evidence_maps_unexpected_ownership_to_structured_warning(self):
        raw = _sample_gse_agent_probe_output(host_root="/")
        parsed = parse_and_validate_gse_agent_probe_output(raw)
        parsed["streams"] = {}
        parsed["values"]["gse_agent_conf.unavailable"] = "unexpected_ownership"
        parsed["values"]["gse_agent_warn_log.unavailable"] = "unexpected_ownership"
        parsed["values"]["gse_agent_info_log.unavailable"] = "not_found"

        probe = build_gse_agent_probe_evidence(parsed)
        self.assertEqual(probe["status"], "warning")
        self.assertEqual(probe["code"], "gse_agent_unexpected_ownership")
        self.assertIn("gse_agent_unexpected_ownership", {item["code"] for item in probe["warnings"]})


@override_settings(CACHES=TEST_CACHES)
class K8sAndHostGseAgentIntegrationTest(SimpleTestCase):
    def setUp(self):
        task_cache().clear()
        self.addCleanup(task_cache().clear)

    def test_k8s_evidence_group_compatibility_and_opt_in_gse_agent(self):
        self.assertEqual(_normalize_groups(["all"]), list(EVIDENCE_GROUPS))
        self.assertEqual(_normalize_groups(["all", "gse_agent"]), [*EVIDENCE_GROUPS, "gse_agent"])
        self.assertEqual(_normalize_groups(["gse_agent"]), ["gse_agent"])

        # gse_agent does not require bk_data_id.
        runnable, skipped = _select_runnable_evidence_groups(
            ["control_plane", "gse_agent", "collector"],
            {"bk_biz_id": 100, "bcs_cluster_id": "BCS-K8S-1", "bk_data_id": None},
        )
        self.assertEqual(runnable, ["control_plane", "gse_agent"])
        self.assertEqual([item["group"] for item in skipped], ["collector"])

        validate_params(
            {
                "collector_config_id": 123,
                "target": pod_target(),
                "evidence_groups": ["gse_agent"],
            },
            K8S_FUNCTIONS[K8S_START_FUNC_NAME]["params_schema"],
        )

        # gse_agent requires a target.
        collector = make_collector()
        with (
            patch("apps.log_admin_resource.handlers.k8s_inspection._request_identity", return_value=("reader-a", "t1")),
            patch("apps.log_admin_resource.handlers.k8s_inspection._get_collector", return_value=collector),
            patch("apps.log_admin_resource.handlers.k8s_inspection.Space.get_tenant_id", return_value="t1"),
        ):
            with self.assertRaises(ValidationError):
                start_k8s_inspection({"collector_config_id": 123, "evidence_groups": ["gse_agent"]})

    def test_k8s_task_runs_gse_agent_probe_without_collector_probe_when_only_gse_agent_requested(self):
        record, _ = ResourceInspectionTaskRecord.create_or_reuse(
            app_code="reader-a",
            bk_tenant_id="tenant-a",
            target={"collector_config_id": 123, "bk_biz_id": 2, "bk_data_id": 1001, "bcs_cluster_id": "BCS-K8S-1"},
            request_options={"target": pod_target(), "evidence_groups": ["gse_agent"]},
            task_type=TASK_TYPE_K8S_INSPECTION,
        )
        parsed_gse = parse_and_validate_gse_agent_probe_output(_sample_gse_agent_probe_output(host_root="/var/host"))
        parsed_gse["metadata"] = {"probe_id": "bklog.gse_agent.fixed_read_only", "host_root": "/var/host"}
        pod_with_host_root = collector_pod(node="node-1")
        pod_with_host_root["spec"]["volumes"] = [{"name": "host-root", "hostPath": {"path": "/"}}]
        pod_with_host_root["spec"]["containers"][0]["volumeMounts"] = [{"name": "host-root", "mountPath": "/var/host"}]
        control_probe = {
            "status": "success",
            "code": "control_plane_resolved",
            "summary": "ok",
            "evidence": {"target": {"type": "pod_container"}},
            "warnings": [],
        }

        with (
            patch("apps.log_admin_resource.k8s_tasks._load_bound_collector", return_value=make_collector()),
            patch("apps.log_admin_resource.k8s_tasks._expected_configs", return_value=[]),
            patch("apps.log_admin_resource.k8s_tasks.K8sInspectionClient") as client_cls,
            patch(
                "apps.log_admin_resource.k8s_tasks._control_plane_probe", return_value=(control_probe, "node-1", ["v2"])
            ),
            patch(
                "apps.log_admin_resource.k8s_tasks._discover_candidates",
                return_value=([candidate(node_name="node-1")], [], []),
            ),
            patch(
                "apps.log_admin_resource.k8s_tasks._revalidate_candidate",
                return_value=(daemon_set(), pod_with_host_root),
            ),
            patch("apps.log_admin_resource.k8s_tasks.run_fixed_collector_probe") as mock_collector_probe,
            patch(
                "apps.log_admin_resource.k8s_tasks.run_fixed_gse_agent_probe", return_value=parsed_gse
            ) as mock_gse_probe,
        ):
            client_cls.return_value.list_events.return_value = []
            run_k8s_inspection(record["task_id"])

        mock_collector_probe.assert_not_called()
        mock_gse_probe.assert_called_once()
        stored = ResourceInspectionTaskRecord.load_result(record["task_id"])
        self.assertEqual(stored["probes"]["gse_agent"]["status"], "success")
        self.assertEqual(stored["probes"]["gse_agent"]["code"], "gse_agent_runtime_inspected")
        files_by_name = {item["name"]: item for item in stored["probes"]["gse_agent"]["evidence"]["files"]}
        self.assertIn("make reconnect now", files_by_name["warn"]["content"])
        self.assertIn("127.0.0.15:28625", files_by_name["info"]["content"])

    def test_k8s_task_warns_when_collector_lacks_host_root_mount(self):
        record, _ = ResourceInspectionTaskRecord.create_or_reuse(
            app_code="reader-a",
            bk_tenant_id="tenant-a",
            target={"collector_config_id": 123, "bk_biz_id": 2, "bk_data_id": 1001, "bcs_cluster_id": "BCS-K8S-1"},
            request_options={"target": pod_target(), "evidence_groups": ["gse_agent"]},
            task_type=TASK_TYPE_K8S_INSPECTION,
        )
        pod_without_host_root = collector_pod(node="node-1")
        pod_without_host_root["spec"]["containers"][0]["volumeMounts"] = []
        control_probe = {
            "status": "success",
            "code": "control_plane_resolved",
            "summary": "ok",
            "evidence": {"target": {"type": "pod_container"}},
            "warnings": [],
        }

        with (
            patch("apps.log_admin_resource.k8s_tasks._load_bound_collector", return_value=make_collector()),
            patch("apps.log_admin_resource.k8s_tasks._expected_configs", return_value=[]),
            patch("apps.log_admin_resource.k8s_tasks.K8sInspectionClient") as client_cls,
            patch(
                "apps.log_admin_resource.k8s_tasks._control_plane_probe", return_value=(control_probe, "node-1", ["v2"])
            ),
            patch(
                "apps.log_admin_resource.k8s_tasks._discover_candidates",
                return_value=([candidate(node_name="node-1")], [], []),
            ),
            patch(
                "apps.log_admin_resource.k8s_tasks._revalidate_candidate",
                return_value=(daemon_set(), pod_without_host_root),
            ),
            patch("apps.log_admin_resource.k8s_tasks.run_fixed_gse_agent_probe") as mock_gse_probe,
        ):
            client_cls.return_value.list_events.return_value = []
            run_k8s_inspection(record["task_id"])

        mock_gse_probe.assert_not_called()
        stored = ResourceInspectionTaskRecord.load_result(record["task_id"])
        self.assertEqual(stored["probes"]["gse_agent"]["status"], "warning")
        self.assertEqual(stored["probes"]["gse_agent"]["code"], "host_root_mount_unavailable")

    def test_host_inspection_schema_and_task_support_gse_agent_evidence_group(self):
        schema = HOST_FUNCTIONS[HOST_START_FUNC_NAME]["params_schema"]
        validate_params(
            {"collector_config_id": 123, "bk_host_id": 99, "evidence_groups": ["gse_agent"]},
            schema,
        )
        validate_params(
            {"collector_config_id": 123, "bk_host_id": 99, "evidence_groups": ["collector", "gse_agent"]},
            schema,
        )
        with self.assertRaises(ValidationError):
            validate_params(
                {"collector_config_id": 123, "bk_host_id": 99, "evidence_groups": ["unknown"]},
                schema,
            )

        collector = SimpleNamespace(
            collector_config_id=123,
            bk_biz_id=2,
            bk_data_id=1001,
            subscription_id=55,
            is_active=True,
            is_container_collector=False,
            environment="linux",
        )
        with (
            patch(
                "apps.log_admin_resource.handlers.host_inspection._request_identity", return_value=("reader-a", "t1")
            ),
            patch("apps.log_admin_resource.handlers.host_inspection._get_collector", return_value=collector),
            patch("apps.log_admin_resource.handlers.host_inspection._validate_collector", return_value="t1"),
            patch("apps.log_admin_resource.handlers.host_inspection._validate_host_membership"),
            patch("apps.log_admin_resource.tasks.run_host_inspection.apply_async"),
        ):
            started = start_host_inspection(
                {"collector_config_id": 123, "bk_host_id": 99, "evidence_groups": ["gse_agent"]}
            )

        record = ResourceInspectionTaskRecord.get(started["task_id"])
        self.assertEqual(record["request_options"]["evidence_groups"], ["gse_agent"])

        parsed_gse = parse_and_validate_gse_agent_probe_output(_sample_gse_agent_probe_output(host_root="/"))
        parsed_gse["metadata"] = {"probe_id": "bklog.gse_agent.fixed_read_only", "host_root": "/"}
        nodeman_probe = {
            "status": "success",
            "code": "nodeman_resolved",
            "summary": "ok",
            "evidence": {"setup_path": "/usr/local/gse"},
            "warnings": [],
        }

        with (
            patch("apps.log_admin_resource.tasks._inspect_nodeman", return_value=(nodeman_probe, "/usr/local/gse")),
            patch("apps.log_admin_resource.tasks._run_remote_inspection") as mock_collector_job,
            patch(
                "apps.log_admin_resource.tasks._run_remote_gse_agent_inspection", return_value=parsed_gse
            ) as mock_gse_job,
        ):
            run_host_inspection(record["task_id"])

        mock_collector_job.assert_not_called()
        mock_gse_job.assert_called_once()
        stored = ResourceInspectionTaskRecord.load_result(record["task_id"])
        self.assertEqual(stored["probes"]["gse_agent"]["status"], "success")
        self.assertEqual(stored["probes"]["gse_agent"]["code"], "gse_agent_runtime_inspected")
        files_by_name = {item["name"]: item for item in stored["probes"]["gse_agent"]["evidence"]["files"]}
        self.assertEqual(set(files_by_name), {"warn", "info"})
        self.assertIn("127.0.0.15:28625", files_by_name["info"]["content"])

    def test_host_inspection_runs_collector_and_gse_agent_together_when_both_requested(self):
        record, _ = ResourceInspectionTaskRecord.create_or_reuse(
            app_code="reader-a",
            bk_tenant_id="tenant-a",
            target={
                "collector_config_id": 123,
                "bk_biz_id": 2,
                "bk_data_id": 1001,
                "subscription_id": 55,
                "bk_host_id": 99,
            },
            request_options={"evidence_groups": ["collector", "gse_agent"]},
            task_type=TASK_TYPE_HOST_INSPECTION,
        )
        parsed_gse = parse_and_validate_gse_agent_probe_output(_sample_gse_agent_probe_output(host_root="/"))
        parsed_gse["metadata"] = {"probe_id": "bklog.gse_agent.fixed_read_only", "host_root": "/"}
        nodeman_probe = {
            "status": "success",
            "code": "nodeman_resolved",
            "summary": "ok",
            "evidence": {"setup_path": "/usr/local/gse"},
            "warnings": [],
        }
        collector_result = {
            "status": "success",
            "code": "collector_runtime_inspected",
            "summary": "ok",
            "evidence": {"host": "demo"},
            "warnings": [],
        }

        with (
            patch("apps.log_admin_resource.tasks._inspect_nodeman", return_value=(nodeman_probe, "/usr/local/gse")),
            patch(
                "apps.log_admin_resource.tasks._run_remote_inspection", return_value={"metadata": {"mode": "test"}}
            ) as mock_collector_job,
            patch(
                "apps.log_admin_resource.tasks.build_probe_evidence",
                return_value={"collector_process": collector_result},
            ),
            patch("apps.log_admin_resource.tasks.build_collector_file_log_probe", return_value=dict(collector_result)),
            patch(
                "apps.log_admin_resource.tasks._run_remote_gse_agent_inspection", return_value=parsed_gse
            ) as mock_gse_job,
        ):
            run_host_inspection(record["task_id"])

        mock_collector_job.assert_called_once()
        mock_gse_job.assert_called_once()
        stored = ResourceInspectionTaskRecord.load_result(record["task_id"])
        self.assertEqual(stored["probes"]["collector_process"]["status"], "success")
        self.assertEqual(stored["probes"]["collector_logs"]["status"], "success")
        self.assertEqual(stored["probes"]["gse_agent"]["status"], "success")
        self.assertEqual(mock_gse_job.call_args.kwargs["setup_path"], "/usr/local/gse")

    def test_host_inspection_isolates_gse_agent_probe_failure_and_keeps_default_fingerprint(self):
        from apps.log_admin_resource.collector_probe import FixedProbeError

        collector = SimpleNamespace(
            collector_config_id=123,
            bk_biz_id=2,
            bk_data_id=1001,
            subscription_id=55,
            is_active=True,
            is_container_collector=False,
            environment="linux",
        )
        with (
            patch(
                "apps.log_admin_resource.handlers.host_inspection._request_identity", return_value=("reader-a", "t1")
            ),
            patch("apps.log_admin_resource.handlers.host_inspection._get_collector", return_value=collector),
            patch("apps.log_admin_resource.handlers.host_inspection._validate_collector", return_value="t1"),
            patch("apps.log_admin_resource.handlers.host_inspection._validate_host_membership"),
            patch("apps.log_admin_resource.tasks.run_host_inspection.apply_async"),
        ):
            first = start_host_inspection({"collector_config_id": 123, "bk_host_id": 99})
            second = start_host_inspection(
                {"collector_config_id": 123, "bk_host_id": 99, "evidence_groups": ["collector"]}
            )
        self.assertEqual(first["task_id"], second["task_id"])
        self.assertTrue(second["reused"])

        record, _ = ResourceInspectionTaskRecord.create_or_reuse(
            app_code="reader-a",
            bk_tenant_id="tenant-a",
            target={
                "collector_config_id": 123,
                "bk_biz_id": 2,
                "bk_data_id": 1001,
                "subscription_id": 55,
                "bk_host_id": 100,
            },
            request_options={"evidence_groups": ["gse_agent"]},
            task_type=TASK_TYPE_HOST_INSPECTION,
        )
        nodeman_probe = {
            "status": "success",
            "code": "nodeman_resolved",
            "summary": "ok",
            "evidence": {"setup_path": "/srv/custom_gse"},
            "warnings": [],
        }
        with (
            patch("apps.log_admin_resource.tasks._inspect_nodeman", return_value=(nodeman_probe, "/srv/custom_gse")),
            patch(
                "apps.log_admin_resource.tasks._run_remote_gse_agent_inspection",
                side_effect=FixedProbeError("gse_agent_probe_incomplete", "incomplete stream"),
            ) as mock_gse_job,
        ):
            run_host_inspection(record["task_id"])

        mock_gse_job.assert_called_once()
        self.assertEqual(mock_gse_job.call_args.kwargs["setup_path"], "/srv/custom_gse")
        stored = ResourceInspectionTaskRecord.load_result(record["task_id"])
        self.assertNotIn("collector_probe", stored["probes"])
        self.assertEqual(stored["probes"]["gse_agent"]["status"], "failed")
        self.assertEqual(stored["probes"]["gse_agent"]["code"], "gse_agent_probe_incomplete")

    def test_host_and_k8s_tasks_forward_runtime_log_options_to_gse_agent_probe(self):
        runtime_opts = {
            "keywords": ["127.0.0.15:28625"],
            "match": "any",
            "case_sensitive": False,
            "context_lines": 0,
        }

        host_record, _ = ResourceInspectionTaskRecord.create_or_reuse(
            app_code="reader-a",
            bk_tenant_id="tenant-a",
            target={
                "collector_config_id": 123,
                "bk_biz_id": 2,
                "bk_data_id": 1001,
                "subscription_id": 55,
                "bk_host_id": 101,
            },
            request_options={"evidence_groups": ["gse_agent"], "runtime_log_options": runtime_opts},
            task_type=TASK_TYPE_HOST_INSPECTION,
        )
        host_parsed = parse_and_validate_gse_agent_probe_output(_sample_gse_agent_probe_output(host_root="/"))
        host_parsed["metadata"] = {"probe_id": "bklog.gse_agent.fixed_read_only", "host_root": "/"}
        nodeman_probe = {
            "status": "success",
            "code": "nodeman_resolved",
            "summary": "ok",
            "evidence": {"setup_path": "/usr/local/gse"},
            "warnings": [],
        }
        with (
            patch("apps.log_admin_resource.tasks._inspect_nodeman", return_value=(nodeman_probe, "/usr/local/gse")),
            patch("apps.log_admin_resource.tasks._run_remote_gse_agent_inspection", return_value=host_parsed),
        ):
            run_host_inspection(host_record["task_id"])

        host_stored = ResourceInspectionTaskRecord.load_result(host_record["task_id"])
        host_gse_ev = host_stored["probes"]["gse_agent"]["evidence"]
        self.assertEqual(host_gse_ev["filter"]["matched_lines"], 1)
        host_files = {item["name"]: item for item in host_gse_ev["files"]}
        self.assertEqual(host_files["info"]["filter_result"]["matched_lines"], 1)
        self.assertEqual(host_files["warn"]["filter_result"]["matched_lines"], 0)

        k8s_record, _ = ResourceInspectionTaskRecord.create_or_reuse(
            app_code="reader-a",
            bk_tenant_id="tenant-a",
            target={"collector_config_id": 123, "bk_biz_id": 2, "bk_data_id": 1001, "bcs_cluster_id": "BCS-K8S-1"},
            request_options={
                "target": pod_target(),
                "evidence_groups": ["gse_agent"],
                "runtime_log_options": runtime_opts,
            },
            task_type=TASK_TYPE_K8S_INSPECTION,
        )
        k8s_parsed = parse_and_validate_gse_agent_probe_output(_sample_gse_agent_probe_output(host_root="/var/host"))
        k8s_parsed["metadata"] = {"probe_id": "bklog.gse_agent.fixed_read_only", "host_root": "/var/host"}
        pod_with_host_root = collector_pod(node="node-1")
        pod_with_host_root["spec"]["volumes"] = [{"name": "host-root", "hostPath": {"path": "/"}}]
        pod_with_host_root["spec"]["containers"][0]["volumeMounts"] = [{"name": "host-root", "mountPath": "/var/host"}]
        control_probe = {
            "status": "success",
            "code": "control_plane_resolved",
            "summary": "ok",
            "evidence": {"target": {"type": "pod_container"}},
            "warnings": [],
        }
        with (
            patch("apps.log_admin_resource.k8s_tasks._load_bound_collector", return_value=make_collector()),
            patch("apps.log_admin_resource.k8s_tasks._expected_configs", return_value=[]),
            patch("apps.log_admin_resource.k8s_tasks.K8sInspectionClient") as client_cls,
            patch(
                "apps.log_admin_resource.k8s_tasks._control_plane_probe", return_value=(control_probe, "node-1", ["v2"])
            ),
            patch(
                "apps.log_admin_resource.k8s_tasks._discover_candidates",
                return_value=([candidate(node_name="node-1")], [], []),
            ),
            patch(
                "apps.log_admin_resource.k8s_tasks._revalidate_candidate",
                return_value=(daemon_set(), pod_with_host_root),
            ),
            patch("apps.log_admin_resource.k8s_tasks.run_fixed_gse_agent_probe", return_value=k8s_parsed),
        ):
            client_cls.return_value.list_events.return_value = []
            run_k8s_inspection(k8s_record["task_id"])

        k8s_stored = ResourceInspectionTaskRecord.load_result(k8s_record["task_id"])
        k8s_gse_ev = k8s_stored["probes"]["gse_agent"]["evidence"]
        self.assertEqual(k8s_gse_ev["filter"]["matched_lines"], 1)
        k8s_files = {item["name"]: item for item in k8s_gse_ev["files"]}
        self.assertEqual(k8s_files["info"]["filter_result"]["matched_lines"], 1)
