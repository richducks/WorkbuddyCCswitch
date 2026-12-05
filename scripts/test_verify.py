#!/usr/bin/env python3
"""Verify the engineering gates without starting services or using live data."""

import subprocess
import types
import unittest
from contextlib import contextmanager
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


if __name__ == "__main__":
    unittest.main()
