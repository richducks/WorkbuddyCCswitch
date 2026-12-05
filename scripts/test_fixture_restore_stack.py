#!/usr/bin/env python3
"""Synthetic isolated-restore stack tests; never uses production data."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parent / "fixture_restore_stack.py"
sys.path.insert(0, str(SCRIPT.parent))
import fixture_restore_stack as stack



class RestoreStackCliTests(unittest.TestCase):
    def test_help_exposes_synthetic_stack_lifecycle(self):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--help"],
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        for command in ("init", "check", "smoke"):
            self.assertIn(command, result.stdout)
        self.assertIn("synthetic", result.stdout)


class SyntheticLayoutTests(unittest.TestCase):
    def test_init_creates_private_offline_layout_and_never_overwrites(self):
        with tempfile.TemporaryDirectory(prefix="wbcc-restore-test-") as tmp:
            root = Path(tmp) / "new-restore"
            command = [sys.executable, "-B", str(SCRIPT), "init", "--root", str(root)]
            result = subprocess.run(command, text=True, capture_output=True, timeout=10, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertEqual(result.stdout.strip(), "SYNTHETIC_RESTORE_INITIALIZED")
            self.assertEqual((root / ".ccswitchwb-synthetic-restore").read_text(encoding="utf-8"),
                             "synthetic-restore-v1\n")
            for relative in ("main/gateway", "main/web", "media/auths", "media/data", "runtime/media-logs"):
                path = root / relative
                self.assertTrue(path.is_dir(), relative)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, relative)
            config_path = root / "media/config.json"
            self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(config["listen"], "0.0.0.0:7863")
            self.assertEqual(config["api_key"], "fixture-restore-only")
            self.assertEqual(config["accounts"]["reload_interval"], "0s")
            self.assertFalse(config["update"]["auto_enabled"])
            self.assertFalse(config["update"]["proxy_from_env"])
            self.assertFalse(config["alerting"]["enabled"])
            self.assertEqual(config["alerting"]["webhook_url"], "")
            for name in ("checkin", "travel", "activity", "web_activity", "keepalive",
                         "growth", "balance_refresh", "window_probe"):
                self.assertFalse(config["schedule"][f"{name}_enabled"], name)
            self.assertFalse(config["watchdog"]["enabled"])
            self.assertEqual(json.loads((root / "media/data/state.json").read_text(encoding="utf-8")), {})
            sentinel = root / "main/gateway/restore-sentinel.txt"
            sentinel.write_text("do-not-overwrite\n", encoding="utf-8")
            again = subprocess.run(command, text=True, capture_output=True, timeout=10, check=False)
            self.assertNotEqual(again.returncode, 0)
            self.assertNotIn(str(root), again.stderr)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do-not-overwrite\n")


PROJECT = "ccswitchwb-restore-test"
MAIN_IMAGE = "sha256:" + "a" * 64
MEDIA_IMAGE = "sha256:" + "b" * 64


def rendered_document() -> dict:
    environment = {
        **dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                         "http_proxy", "https_proxy", "all_proxy"), ""),
        "FIXTURE_MEDIA_CONFIG": json.dumps(stack._synthetic_media_config()),
    }
    bootstrap = {
        "entrypoint": ["/bin/sh", "-ec"], "command": ["printenv FIXTURE_MEDIA_CONFIG"],
        "security_opt": ["no-new-privileges:true"],
    }
    return {
        "name": PROJECT,
        "services": {
            "workbuddy-hermes": {
                "container_name": f"{PROJECT}-main",
                "image": MAIN_IMAGE,
                "pull_policy": "never",
                "restart": "no",
                "networks": {"restore": None},
                "environment": {
                    **environment,
                    "WB_NOTIFY_WEBHOOK": "",
                    "WB2API_CONTAINER_NAME": f"{PROJECT}-media",
                    "WB2API_CONFIG": "/run/wb2api/config.json",
                },
                "tmpfs": ["/data/gateway:mode=0700", "/data/web:mode=0700"],
                **bootstrap,
            },
            "wb2api-panel": {
                "container_name": f"{PROJECT}-media",
                "image": MEDIA_IMAGE,
                "pull_policy": "never",
                "restart": "no",
                "networks": {"restore": None},
                "environment": environment,
                "tmpfs": ["/app/auths:mode=1777", "/app/data:mode=1777", "/app/logs:mode=1777"],
                "cap_drop": ["ALL"],
                **bootstrap,
            },
        },
        "networks": {"restore": {"name": f"{PROJECT}_restore", "driver": "bridge", "internal": True}},
    }


class ComposeValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wbcc-compose-test-")
        self.root = Path(self.tmp.name) / "restore"
        init = subprocess.run([sys.executable, "-B", str(SCRIPT), "init", "--root", str(self.root)],
                              text=True, capture_output=True, timeout=10, check=False)
        self.assertEqual(init.returncode, 0, init.stderr)
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir(mode=0o700)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, document, main_image=MAIN_IMAGE):
        docker = self.bin / "docker"
        docker.write_text("#!/usr/bin/python3\nimport json\nprint(json.dumps(" + repr(document) + "))\n",
                          encoding="utf-8")
        docker.chmod(0o700)
        env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ.get("PATH", ""))
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "check", "--root", str(self.root),
             "--project", PROJECT, "--main-image", main_image, "--media-image", MEDIA_IMAGE],
            text=True, capture_output=True, timeout=10, check=False, env=env,
        )

    def test_compose_command_ignores_repository_dotenv(self):
        command = stack.compose_base(PROJECT)
        self.assertIn("--env-file", command)
        self.assertEqual(command[command.index("--env-file") + 1], os.devnull)
        self.assertEqual(command[command.index("--file") + 1], "-")

    def test_check_does_not_read_legacy_root(self):
        self.root = self.root.with_name("nonexistent-root")
        result = self.check(rendered_document())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_valid_internal_stack_passes(self):
        result = self.check(rendered_document())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.strip(), "SYNTHETIC_COMPOSE_OK services=2 networks=1 host_ports=0")

    def test_host_port_is_rejected(self):
        document = rendered_document()
        document["services"]["workbuddy-hermes"]["ports"] = [
            {"host_ip": "127.0.0.1", "target": 8080, "published": "18080"}
        ]
        self.assertNotEqual(self.check(document).returncode, 0)

    def test_external_or_extra_network_is_rejected(self):
        external = rendered_document()
        external["networks"]["restore"]["internal"] = False
        self.assertNotEqual(self.check(external).returncode, 0)
        extra = rendered_document()
        extra["services"]["wb2api-panel"]["networks"]["default"] = None
        self.assertNotEqual(self.check(extra).returncode, 0)

    def test_source_mount_even_under_caller_root_is_rejected(self):
        document = rendered_document()
        document["services"]["workbuddy-hermes"]["volumes"] = [
            {"type": "bind", "source": str(self.root / "main/gateway"), "target": "/data/gateway"},
        ]
        self.assertNotEqual(self.check(document).returncode, 0)

    def test_external_config_or_volume_definition_is_rejected(self):
        for field, value in (
            ("configs", {"seed": {"file": str(self.root / "media/config.json")}}),
            ("volumes", {"seed": {"driver_opts": {"type": "none", "o": "bind",
                                                 "device": str(self.root / "media/data")}}}),
        ):
            with self.subTest(field=field):
                document = rendered_document()
                document[field] = value
                self.assertNotEqual(self.check(document).returncode, 0)

    def test_altered_inline_config_is_rejected(self):
        document = rendered_document()
        document["services"]["wb2api-panel"]["environment"]["FIXTURE_MEDIA_CONFIG"] = "{}"
        self.assertNotEqual(self.check(document).returncode, 0)

    def test_deferred_interpolation_or_file_backed_security_option_is_rejected(self):
        for field, value in (
            ("command", ["${LATER_COMMAND}"]),
            ("security_opt", [f"seccomp={self.root / 'policy.json'}"]),
        ):
            with self.subTest(field=field):
                document = rendered_document()
                document["services"]["wb2api-panel"][field] = value
                self.assertNotEqual(self.check(document).returncode, 0)

    def test_build_or_mutable_image_is_rejected(self):
        build = rendered_document()
        build["services"]["workbuddy-hermes"]["build"] = {"context": "."}
        self.assertNotEqual(self.check(build).returncode, 0)
        self.assertNotEqual(self.check(rendered_document(), main_image="example/main:latest").returncode, 0)


class SmokeLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wbcc-smoke-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "restore"
        stack.initialize(self.root)
        self.argv = ["smoke", "--root", str(self.root), "--project", PROJECT,
                     "--main-image", MAIN_IMAGE, "--media-image", MEDIA_IMAGE]
        namespace = patch.object(stack, "_run_project", return_value=PROJECT)
        namespace.start()
        self.addCleanup(namespace.stop)
        self.labels = {stack.PROJECT_LABEL: PROJECT, stack.RUN_LABEL: PROJECT}
        self.ids = {"main": "1" * 64, "media": "2" * 64, "network": "3" * 64}
        self.containers = [
            {"Id": self.ids[kind], "Name": f"/{PROJECT}-{kind}", "Image": image,
             "Config": {"Labels": dict(self.labels, **{"com.docker.compose.service": service})},
             "State": {"Running": True}, "HostConfig": {"Tmpfs": dict(
                 item.split(":", 1) for item in stack.TMPFS[service])},
             "NetworkSettings": {"Networks": {f"{PROJECT}_restore": {"NetworkID": self.ids["network"]}}}}
            for kind, image, service in (("main", MAIN_IMAGE, "workbuddy-hermes"),
                                         ("media", MEDIA_IMAGE, "wb2api-panel"))
        ]
        self.network = {"Id": self.ids["network"], "Internal": True,
                        "Labels": dict(self.labels, **{"com.docker.compose.network": "restore"}),
                        "Containers": {c["Id"]: {} for c in self.containers}}
        self.calls = []
        self.model = None
        self.live = set()

    def docker(self, command, **kwargs):
        self.calls.append(command)
        args = command[1:]
        stdout = ""
        if args[:2] == ["image", "inspect"]:
            stdout = f"{args[2]} null"
        elif "config" in args and args[0] == "compose":
            stdout = json.dumps(rendered_document())
        elif "up" in args and args[0] == "compose":
            self.model = json.loads(kwargs["input"])
            self.live.update(self.ids.values())
        elif args[0] == "inspect":
            stdout = json.dumps(self.containers)
        elif args[:2] == ["network", "inspect"]:
            stdout = json.dumps([self.network])
        elif "/proc/self/mountinfo" in args:
            container = next(c for c in self.containers if c["Id"] == args[1])
            stdout = "\n".join(f"{i} 1 0:1 / {path} rw - tmpfs none rw" for i, path in
                               enumerate(container["HostConfig"]["Tmpfs"], 2))
        elif args[0] == "ps" and f"label={stack.PROJECT_LABEL}={PROJECT}" in args:
            stdout = "\n".join(sorted({self.ids["main"], self.ids["media"]} & self.live))
        elif args[:2] == ["network", "ls"] and self.ids["network"] in self.live:
            stdout = self.ids["network"]
        elif "rm" in args:
            self.live.remove(args[-1])
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    def smoke(self, runner=None):
        stack.smoke(self.root, PROJECT, MAIN_IMAGE, MEDIA_IMAGE, runner=runner or self.docker)

    def assert_no_mutation(self):
        self.assertFalse(any({"up", "down", "rm"} & set(command) for command in self.calls))

    def test_replaced_caller_sources_never_reach_compose_up(self):
        replacement = Path(self.tmp.name) / "replacement"
        replacement.mkdir()
        (replacement / "restore-sentinel.txt").write_text("changed-gateway\n", encoding="utf-8")

        def runner(command, **kwargs):
            result = self.docker(command, **kwargs)
            if "config" in command:
                gateway = self.root / "main/gateway"
                gateway.rename(gateway.with_name("original-gateway"))
                gateway.symlink_to(replacement, target_is_directory=True)
                (self.root / "media/config.json").write_text('"changed-media"', encoding="utf-8")
            if "up" in command:
                self.assertEqual(command[command.index("--file") + 1], "-")
                self.assertFalse({"RESTORE_ROOT", "COMPOSE_FILE"} & kwargs["env"].keys())
                for path in (self.root, replacement):
                    self.assertTrue(all(str(path) not in part for part in command))
                    self.assertTrue(all(str(path) not in value for value in kwargs["env"].values()))
                    self.assertNotIn(str(path), kwargs["input"])
                self.assertNotIn("changed-media", kwargs["input"])
                self.assertNotIn("changed-gateway", kwargs["input"])
            return result

        with patch.dict(os.environ, {"RESTORE_ROOT": str(replacement), "COMPOSE_FILE": str(replacement)}):
            self.smoke(runner)
        self.assertIsNotNone(self.model)

    def test_compose_template_changed_after_render_is_not_reopened(self):
        template = Path(self.tmp.name) / "compose.restore.yml"
        template.write_text("trusted-template", encoding="utf-8")

        def runner(command, **kwargs):
            if "config" in command:
                self.assertEqual(kwargs["input"], "trusted-template")
                template.write_text("replacement-template", encoding="utf-8")
            return self.docker(command, **kwargs)

        with patch.object(stack, "RESTORE_COMPOSE", template):
            self.smoke(runner)
        model = self.model
        assert model is not None
        for resource in [*model["services"].values(), *model["networks"].values()]:
            self.assertEqual(resource.pop("labels"), {stack.RUN_LABEL: PROJECT})
        self.assertEqual(model, rendered_document())

    def test_ps_nonzero_with_empty_stdout_does_not_start_or_clean_up(self):
        def runner(command, **_kwargs):
            self.calls.append(command)
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="")

        with self.assertRaisesRegex(stack.RestoreError, "project resource listing failed"):
            self.smoke(runner)
        self.assertEqual([command[:2] for command in self.calls], [["docker", "ps"]])

    def test_failed_cleanup_reports_failure(self):
        def runner(command, **kwargs):
            if command[:2] == ["docker", "rm"]:
                self.calls.append(command)
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="")
            return self.docker(command, **kwargs)

        with self.assertRaisesRegex(stack.RestoreError, "synthetic compose cleanup failed"):
            self.smoke(runner)
        self.assertIn(["docker", "rm", "-f", self.ids["main"]], self.calls)

    def test_successful_smoke_uses_local_images_and_cleans_up(self):
        self.assertEqual(stack.main(self.argv, runner=self.docker), 0)
        up = next(command for command in self.calls if "up" in command)
        self.assertIn("--no-build", up)
        self.assertEqual(up[up.index("--pull") + 1], "never")
        self.assertFalse(self.live)
        self.assertFalse(any("down" in command for command in self.calls))
        for name, identifier in self.ids.items():
            self.assertIn((["docker", "network", "rm"] if name == "network" else
                           ["docker", "rm", "-f"]) + [identifier], self.calls)
        self.assertTrue(any("192.0.2.1" in part for c in self.calls if "exec" in c for part in c))
        self.assertTrue(any("initialize" in part for c in self.calls if "exec" in c for part in c))

    def test_failed_up_still_cleans_only_current_run(self):
        foreign = "4" * 64

        def runner(command, **kwargs):
            result = self.docker(command, **kwargs)
            if "up" in command:
                result.returncode = 1
            if command[:2] == ["docker", "ps"] and self.model and not any(
                    arg.startswith(f"label={stack.RUN_LABEL}=") for arg in command):
                result.stdout = foreign
            return result

        with self.assertRaisesRegex(stack.RestoreError, "synthetic compose cleanup failed"):
            self.smoke(runner)
        self.assertFalse(self.live)
        self.assertFalse(any("rm" in cmd and foreign in cmd for cmd in self.calls))

    def test_existing_container_name_is_not_started_or_removed(self):
        def runner(command, **kwargs):
            result = self.docker(command, **kwargs)
            if any(arg.startswith("name=^/") for arg in command):
                result.stdout = "existing-container\n"
            return result

        with self.assertRaisesRegex(stack.RestoreError, "container name already exists"):
            self.smoke(runner)
        self.assert_no_mutation()

    def test_existing_compose_project_is_not_started_or_removed(self):
        for prefix in (["docker", "ps"], ["docker", "network", "ls"], ["docker", "volume", "ls"]):
            with self.subTest(prefix=prefix):
                def runner(command, **kwargs):
                    result = self.docker(command, **kwargs)
                    if command[:len(prefix)] == prefix and f"label={stack.PROJECT_LABEL}={PROJECT}" in command:
                        result.stdout = "existing-resource\n"
                    return result

                with self.assertRaisesRegex(stack.RestoreError, "project already exists"):
                    self.smoke(runner)
                self.assert_no_mutation()

    def test_declared_image_volume_rejects_before_up(self):
        def runner(command, **kwargs):
            result = self.docker(command, **kwargs)
            if command[:3] == ["docker", "image", "inspect"]:
                result.stdout = f'{command[3]} {{"/data":{{}}}}'
            return result

        with self.assertRaisesRegex(stack.RestoreError, "image declares volumes"):
            self.smoke(runner)
        self.assert_no_mutation()

    def test_runtime_rejects_non_tmpfs_state_mount(self):
        self.containers[0]["Mounts"] = [{"Type": "bind", "Destination": "/data/gateway"}]
        with self.assertRaisesRegex(stack.RestoreError, "unexpected runtime mount"):
            self.smoke()
        self.assertFalse(self.live)

    def test_mountinfo_must_confirm_actual_tmpfs(self):
        def runner(command, **kwargs):
            result = self.docker(command, **kwargs)
            if "/proc/self/mountinfo" in command:
                result.stdout = result.stdout.replace(" - tmpfs ", " - ext4 ")
            return result

        with self.assertRaisesRegex(stack.RestoreError, "not mounted as tmpfs"):
            self.smoke(runner)
        self.assertFalse(self.live)

    def test_runtime_requires_network_run_ownership(self):
        self.network["Labels"].pop(stack.RUN_LABEL)
        with self.assertRaisesRegex(stack.RestoreError, "network ownership"):
            self.smoke()


if __name__ == "__main__":
    unittest.main()
