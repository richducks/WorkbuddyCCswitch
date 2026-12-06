#!/usr/bin/env python3
"""Verify the engineering gates without starting services or using live data."""

import subprocess
import tempfile
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import verify


class GpgPrerequisiteTests(unittest.TestCase):
    @contextmanager
    def check(self, available):
        calls = []

        def run(*command, **kwargs):
            calls.append(command)
            raise subprocess.CalledProcessError(23, command)

        with patch.object(verify, "shutil", types.SimpleNamespace(which=available.get), create=True), \
                patch.object(verify, "run", side_effect=run):
            yield verify.python_checks, calls

    def assert_missing_tool_is_rejected(self, tool):
        available = {"gpg": "/usr/bin/gpg", "gpgconf": "/usr/bin/gpgconf"}
        available[tool] = None
        with self.check(available) as (check, calls):
            with self.assertRaisesRegex(SystemExit, rf"^python: required tool unavailable: {tool}$") as raised:
                check()
            self.assertNotRegex(str(raised.exception), "/usr/bin|/home/")
            self.assertEqual(calls, [])

    def test_missing_gpg_fails_before_test_discovery(self):
        self.assert_missing_tool_is_rejected("gpg")

    def test_missing_gpgconf_fails_before_test_discovery(self):
        self.assert_missing_tool_is_rejected("gpgconf")

    def test_available_tools_reach_existing_python_checks(self):
        with self.check({"gpg": "/usr/bin/gpg", "gpgconf": "/usr/bin/gpgconf"}) as (check, calls):
            with self.assertRaises(subprocess.CalledProcessError, msg="mocked run was not installed before the check") as raised:
                check()
            self.assertEqual(raised.exception.returncode, 23)
            self.assertEqual(calls[0][-1], "check")


class ComposeGateTests(unittest.TestCase):
    def test_compose_gate_renders_synthetic_restore_override(self):
        with patch.object(verify, "run") as run:
            verify.compose()
        commands = [list(call.args) for call in run.call_args_list]
        restore = [command for command in commands
                   if any(part.endswith("fixture_restore_stack.py") for part in command) and "check" in command]
        self.assertEqual(len(restore), 1, commands)
        command = restore[0]
        self.assertIn("ccswitchwb-restore-ci", command)


class FrontendGateTests(unittest.TestCase):
    """S3-01：新控制台在宿主机构建，门禁在 pnpm 缺失或产物缺失时给出可操作的提示。"""

    def test_missing_pnpm_fails_with_actionable_message(self):
        with patch.object(verify, "shutil", types.SimpleNamespace(which=lambda tool: None)):
            with self.assertRaisesRegex(SystemExit, "^frontend: required tool unavailable: pnpm$"):
                verify.frontend_build()

    def test_build_gate_requires_dist_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(verify, "WEB_DIST", Path(tmp) / "dist"), \
                    patch.object(verify, "shutil", types.SimpleNamespace(which=lambda tool: "/usr/bin/pnpm")), \
                    patch.object(verify, "run") as run:
                with self.assertRaisesRegex(SystemExit, "^frontend: build produced no app/static/dist/index.html$"):
                    verify.frontend_build(install=False)
                self.assertEqual([call.args for call in run.call_args_list],
                                 [("pnpm", "--dir", "frontend", "run", "build")])

    def test_browser_gate_builds_missing_dist_before_running_e2e(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(verify, "WEB_DIST", Path(tmp) / "dist"), \
                    patch.object(verify, "frontend_build") as build, patch.object(verify, "run") as run:
                verify.browser()
                build.assert_called_once_with()
                self.assertEqual(run.call_args_list[-1].args, ("npm", "--prefix", "tests/browser", "test"))
                # 产物已存在时不再重复构建。
                (Path(tmp) / "dist").mkdir()
                (Path(tmp) / "dist" / "index.html").write_text("<!doctype html>", encoding="utf-8")
                build.reset_mock()
                verify.browser()
                build.assert_not_called()

    def test_images_gate_builds_frontend_before_docker_build(self):
        with patch.object(verify, "clean_checkout"), patch.object(verify, "frontend_build") as build, \
                patch.object(verify, "run") as run:
            verify.images()
            commands = [call.args for call in run.call_args_list]
            build.assert_called_once_with()
            docker_builds = [index for index, command in enumerate(commands) if command[:2] == ("docker", "build")]
            self.assertEqual(len(docker_builds), len(verify.IMAGES))
            self.assertIn("scripts/build_gateway.py", commands[0])


if __name__ == "__main__":
    unittest.main()
