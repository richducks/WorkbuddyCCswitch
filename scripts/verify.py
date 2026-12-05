#!/usr/bin/env python3
"""Verification entry point. Does not start the deployable services."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMAGES = ((".", "workbuddy-hermes-stack:s0-verify"), ("wb2api-panel", "wb2api-panel:s0-verify"))


def run(*command, env=None, input_text=None):
    subprocess.run(command, cwd=ROOT, env=env, input=input_text, text=True, check=True)


class InlineScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and "src" not in attrs and attrs.get("type") in (None, "module", "text/javascript"):
            self.active = True
            self.scripts.append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.scripts[-1] += data


def frontend():
    static = ROOT / "app" / "static"
    for path in sorted(static.rglob("*.js")):
        run("node", "--check", str(path))
    parser = InlineScripts()
    parser.feed((static / "index.html").read_text(encoding="utf-8"))
    if not parser.scripts:
        raise SystemExit("No legacy console scripts found")
    for script in parser.scripts:
        run("node", "--check", input_text=script)
    if (ROOT / "frontend" / "package.json").exists():
        run("pnpm", "--dir", "frontend", "run", "typecheck")
    else:
        print("Legacy JavaScript syntax OK; TypeScript workspace not present (S3-01)")


def python_checks():
    # GnuPG absence must not turn real encryption checks into silent skips.
    for tool in ("gpg", "gpgconf"):
        if shutil.which(tool) is None:
            raise SystemExit(f"python: required tool unavailable: {tool}")
    with tempfile.TemporaryDirectory(prefix="wbcc-coverage-") as tmp:
        env = dict(os.environ, COVERAGE_FILE=str(Path(tmp) / ".coverage"))
        run(sys.executable, "-m", "pip", "check")
        run(sys.executable, "scripts/selftest.py", env=env)
        run(sys.executable, "-m", "coverage", "run", "-m", "unittest", "discover",
            "-s", "scripts", "-p", "test_*.py", env=env)
        run(sys.executable, "-m", "coverage", "combine", env=env)
        run(sys.executable, "-m", "coverage", "report", env=env)


def compose():
    with tempfile.TemporaryDirectory(prefix="wbcc-compose-") as tmp:
        env_file = Path(tmp) / "test.env"
        env_file.write_text("WB_API_DOMAIN=wbcc-ci.invalid\n", encoding="utf-8")
        command = ("docker", "compose", "--env-file", str(env_file), "-f", "docker-compose.yml")
        run(*command, "config", "--quiet")
        run(*command, "-f", "docker-compose.https.yml", "config", "--quiet")
        restore_root = Path(tmp) / "synthetic-restore"
        restore = str(ROOT / "scripts/fixture_restore_stack.py")
        run(sys.executable, restore, "init", "--root", str(restore_root))
        run(sys.executable, restore, "check", "--root", str(restore_root),
            "--project", "ccswitchwb-restore-ci", "--main-image", "sha256:" + "c" * 64,
            "--media-image", "sha256:" + "d" * 64)
        print("Base, HTTPS and synthetic isolated-restore Compose syntax OK")


def browser():
    env = os.environ.copy()
    env.setdefault("WB_VERIFY_PYTHON", sys.executable)
    run("npm", "--prefix", "tests/browser", "test", env=env)


def images():
    clean_checkout()
    run(sys.executable, "scripts/build_gateway.py")
    for context, tag in IMAGES:
        run("docker", "build", "--file", str(Path(context) / "Dockerfile.verify"), "--tag", tag, context)


def clean_checkout():
    for env_file in ROOT.glob(".env*"):
        if env_file.name != ".env.example":
            raise SystemExit(f"Use a clean isolated checkout (found {env_file.name})")
    for name in ("data", "backup", "config/config.json", "wb2api-panel/config.json",
                 "wb2api-panel/auths", "wb2api-panel/data", "wb2api-panel/logs"):
        path = ROOT / name
        if path.exists() or path.is_symlink():
            raise SystemExit(f"Use a clean isolated checkout (found {name})")


def secrets():
    clean_checkout()
    run("docker", "run", "--rm", "--network", "none",
        "--mount", f"type=bind,src={ROOT},dst=/src,readonly",
        "zricethezav/gitleaks:v8.30.0", "dir", "--redact=100", "--no-banner", "/src")


def dependencies():
    with tempfile.TemporaryDirectory(prefix="wbcc-trivy-") as tmp:
        user = ("--user", f"{os.getuid()}:{os.getgid()}") if sys.platform.startswith("linux") else ()
        command = ("docker", "run", "--rm", *user, "--mount", f"type=bind,src={tmp},dst=/scan",
                   "aquasec/trivy:0.69.3", "--cache-dir", "/scan/cache")
        # The scanner gets image archives, not access to the Docker daemon.
        run(*command, "image", "--download-db-only")
        failures = []
        for _, tag in IMAGES:
            archive = Path(tmp) / "image.tar"
            run("docker", "save", "-o", str(archive), tag)
            try:
                run(*command, "image", "--skip-db-update", "--skip-java-db-update", "--offline-scan",
                    "--scanners", "vuln", "--severity", "HIGH,CRITICAL", "--exit-code", "1",
                    "--input", "/scan/image.tar")
            except subprocess.CalledProcessError:
                failures.append(tag)
            finally:
                archive.unlink()
        if failures:
            raise SystemExit(f"Dependency scan failed: {', '.join(failures)}")


def main():
    checks = {
        "python": python_checks,
        "frontend": frontend,
        "browser": browser,
        "go": lambda: run(sys.executable, "scripts/build_gateway.py", "--test-suite", "full"),
        "race": lambda: run(sys.executable, "scripts/build_gateway.py", "--test-suite", "race"),
        "compose": compose,
        "images": images,
        "secrets": secrets,
        "dependencies": dependencies,
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checks", choices=checks, nargs="+")
    for name in parser.parse_args().checks:
        print(f"== {name} ==", flush=True)
        try:
            checks[name]()
        except subprocess.CalledProcessError as error:
            raise SystemExit(error.returncode) from None


if __name__ == "__main__":
    main()
