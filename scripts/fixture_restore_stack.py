#!/usr/bin/env python3
"""Run a synthetic dual-stack restore drill without production data or egress."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESTORE_COMPOSE = ROOT / "deploy/compose.restore.yml"
MARKER = ".ccswitchwb-synthetic-restore"
PROJECT_RE = re.compile(r"ccswitchwb-restore-[a-z0-9](?:[a-z0-9-]{0,22}[a-z0-9])?")
IMAGE_RE = re.compile(r"(?:sha256:[0-9a-f]{64}|[a-z0-9][a-z0-9._/@:-]*@sha256:[0-9a-f]{64})")
TMPFS = {
    "workbuddy-hermes": {"/data/gateway:mode=0700", "/data/web:mode=0700"},
    "wb2api-panel": {"/app/auths:mode=1777", "/app/data:mode=1777", "/app/logs:mode=1777"},
}
SERVICE_FIELDS = {
    "cap_drop", "command", "container_name", "entrypoint", "environment", "healthcheck",
    "image", "networks", "pull_policy", "restart", "security_opt", "tmpfs",
}
PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
PROJECT_LABEL = "com.docker.compose.project"
RUN_LABEL = "io.ccswitchwb.restore.run"
RESOURCE_ID = re.compile(r"[0-9a-f]{64}")


class RestoreError(Exception):
    """A safe, deterministic restore-drill validation failure."""


def _write_new(path: Path, content: str) -> None:
    with path.open("x", encoding="utf-8") as handle:
        handle.write(content)
    path.chmod(0o600)


def _synthetic_media_config() -> dict:
    return {
        "listen": "0.0.0.0:7863",
        "api_key": "fixture-restore-only",
        "auth_dir": "./auths",
        "state_file": "./data/state.json",
        "panel": {"poll_interval_sec": 0},
        "accounts": {"reload_interval": "0s"},
        "update": {"auto_enabled": False, "proxy": "", "proxy_from_env": False, "mirror": ""},
        "logging": {
            "request_archive_enabled": False,
            "panel_log_enabled": False,
            "request_client_info": False,
        },
        "schedule": {
            "checkin_enabled": False,
            "travel_enabled": False,
            "activity_enabled": False,
            "web_activity_enabled": False,
            "keepalive_enabled": False,
            "growth_enabled": False,
            "balance_refresh_enabled": False,
            "window_probe_enabled": False,
        },
        "features": {"proxy_exit_lookup": False, "three_d_enabled": False, "three_d_auto_token": False},
        "admin": {"enabled": False, "audit_enabled": False},
        "metrics": {"enabled": False},
        "alerting": {"enabled": False, "webhook_url": ""},
        "watchdog": {"enabled": False},
        "upstash": {"url": "", "token": ""},
    }


def initialize(root: Path) -> None:
    if not root.is_absolute():
        raise RestoreError("init: root must be absolute")
    if root.exists() or root.is_symlink():
        raise RestoreError("init: root already exists")
    if not root.parent.is_dir() or root.parent.is_symlink():
        raise RestoreError("init: parent must be a real directory")
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    for relative in ("main/gateway", "main/web", "media/auths", "media/data", "runtime/media-logs"):
        path = root / relative
        path.mkdir(parents=True, mode=0o700)
        path.chmod(0o700)
    _write_new(root / MARKER, "synthetic-restore-v1\n")
    _write_new(root / "media/config.json", json.dumps(_synthetic_media_config(), indent=2) + "\n")
    _write_new(root / "media/data/state.json", "{}\n")
    for relative, content in (
        ("main/gateway/restore-sentinel.txt", "synthetic-gateway-v1\n"),
        ("main/web/restore-sentinel.txt", "synthetic-web-v1\n"),
        ("media/data/restore-sentinel.txt", "synthetic-media-v1\n"),
    ):
        _write_new(root / relative, content)


def validate_settings(root: Path, project: str, main_image: str, media_image: str) -> None:
    # Keep the init/check CLI compatible. The offline layout supplies no runtime data.
    if not root.is_absolute():
        raise RestoreError("root must be absolute")
    if not PROJECT_RE.fullmatch(project):
        raise RestoreError("project must use the reserved synthetic prefix")
    if not IMAGE_RE.fullmatch(main_image) or not IMAGE_RE.fullmatch(media_image):
        raise RestoreError("both images must be immutable digests")


def validate_rendered(document: dict, project: str, main_image: str, media_image: str) -> None:
    # Only fields without external file dependencies may enter the lifecycle model.
    if not isinstance(document, dict) or set(document) != {"name", "services", "networks"}:
        raise RestoreError("rendered stack contains unexpected top-level fields")
    if "$" in json.dumps(document):
        raise RestoreError("rendered stack must not require Compose interpolation")
    if document["name"] != project or set(document["services"]) != set(TMPFS):
        raise RestoreError("rendered services do not match the dual-stack contract")
    networks = document["networks"]
    restore = networks.get("restore", {})
    if (set(networks) != {"restore"} or set(restore) - {"name", "driver", "internal", "ipam"}
            or restore.get("name") != f"{project}_restore" or restore.get("driver") != "bridge"
            or restore.get("internal") is not True or restore.get("ipam", {}) != {}):
        raise RestoreError("rendered stack must contain only the internal project-scoped bridge")
    synthetic_config = json.dumps(_synthetic_media_config())
    for name, expected_tmpfs in TMPFS.items():
        service = document["services"][name]
        if set(service) - SERVICE_FIELDS:
            raise RestoreError(f"{name}: unexpected service fields")
        image = main_image if name == "workbuddy-hermes" else media_image
        if service.get("image") != image or service.get("pull_policy") != "never":
            raise RestoreError(f"{name}: image is not the selected immutable local image")
        if service.get("container_name") != f"{project}-{'main' if name == 'workbuddy-hermes' else 'media'}":
            raise RestoreError(f"{name}: unexpected container name")
        if service.get("restart") != "no":
            raise RestoreError(f"{name}: restart policy is unsafe")
        if service.get("security_opt") != ["no-new-privileges:true"]:
            raise RestoreError(f"{name}: security options differ from the restore contract")
        if service.get("cap_drop", []) != (["ALL"] if name == "wb2api-panel" else []):
            raise RestoreError(f"{name}: capability policy differs from the restore contract")
        if service.get("networks") != {"restore": None}:
            raise RestoreError(f"{name}: service must attach only to restore")
        tmpfs = service.get("tmpfs", [])
        if sorted(tmpfs) != sorted(expected_tmpfs):
            raise RestoreError(f"{name}: tmpfs layout differs from the restore contract")
        if service.get("entrypoint") != ["/bin/sh", "-ec"] or len(service.get("command", [])) != 1:
            raise RestoreError(f"{name}: synthetic bootstrap is missing")
        environment = service.get("environment", {})
        if environment.get("FIXTURE_MEDIA_CONFIG") != synthetic_config:
            raise RestoreError(f"{name}: media config must be the fixed synthetic fixture")
        if any(not isinstance(value, str) for value in environment.values()):
            raise RestoreError(f"{name}: environment values must be explicit strings")
        if any(environment.get(key) != "" for key in PROXY_KEYS):
            raise RestoreError(f"{name}: proxy environment must be empty")
    environment = document["services"]["workbuddy-hermes"]["environment"]
    if environment.get("WB_NOTIFY_WEBHOOK") != "":
        raise RestoreError("main: webhook must be disabled")
    if (environment.get("WB2API_CONTAINER_NAME") != f"{project}-media"
            or environment.get("WB2API_CONFIG") != "/run/wb2api/config.json"):
        raise RestoreError("main: media references differ from the restore contract")


def compose_base(project: str) -> list[str]:
    return ["docker", "compose", "--project-name", project, "--env-file", os.devnull, "--file", "-"]


def _docker_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items()
            if not key.startswith(("COMPOSE_", "RESTORE_"))}


def render(root: Path, project: str, main_image: str, media_image: str, runner=subprocess.run) -> dict:
    validate_settings(root, project, main_image, media_image)
    env = dict(_docker_env(), RESTORE_PROJECT=project, RESTORE_MAIN_IMAGE=main_image,
               RESTORE_MEDIA_IMAGE=media_image,
               RESTORE_MEDIA_CONFIG=json.dumps(_synthetic_media_config()))
    result = _run(runner, compose_base(project) + ["config", "--format", "json"], env,
                  input_text=RESTORE_COMPOSE.read_text(encoding="utf-8"))
    _require(result, "docker compose config failed")
    try:
        document = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        raise RestoreError("docker compose returned invalid JSON") from None
    validate_rendered(document, project, main_image, media_image)
    return document


def _run(runner, command, env, timeout=30, *, input_text=None):
    try:
        return runner(command, cwd=ROOT, env=env, input=input_text, text=True, capture_output=True,
                      timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        raise RestoreError("docker command failed or timed out") from None


def _require(result, message):
    if result.returncode != 0:
        raise RestoreError(message)


def _resource_lists(project, env, runner, *, owned=False):
    filters = ["--filter", f"label={PROJECT_LABEL}={project}"]
    if owned:
        filters += ["--filter", f"label={RUN_LABEL}={project}"]
    for args in (["ps", "-aq", "--no-trunc"], ["network", "ls", "-q", "--no-trunc"],
                 ["volume", "ls", "-q"]):
        result = _run(runner, ["docker", *args, *filters], env)
        _require(result, "project resource listing failed")
        yield result.stdout.split()


def _assert_unused(project, env, runner):
    if any(_resource_lists(project, env, runner)):
        raise RestoreError("synthetic Docker project already exists; nothing was changed")
    for args, kind in (
        (["ps", "-aq", "--filter", f"name=^/{project}-(main|media)$"], "container"),
        (["network", "ls", "-q", "--filter", f"name=^{project}_restore$"], "network"),
    ):
        result = _run(runner, ["docker", *args], env)
        _require(result, f"{kind} name precheck failed")
        if result.stdout.strip():
            raise RestoreError(f"synthetic {kind} name already exists; nothing was changed")


def _run_project():
    return f"ccswitchwb-restore-{uuid.uuid4().hex[:24]}"


def _inspect_image(image, env, runner):
    result = _run(runner, ["docker", "image", "inspect", image, "--format",
                          '{{.Id}} {{json (index .Config "Volumes")}}'], env)
    _require(result, "local immutable image inspection failed")
    image_id, separator, volumes = result.stdout.strip().partition(" ")
    if not separator or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise RestoreError("invalid local image inspection result")
    if volumes not in {"null", "{}"}:
        raise RestoreError("local image declares volumes; synthetic stack was not started")
    if image.startswith("sha256:") and image != image_id:
        raise RestoreError("local image differs from the selected ID")
    return image_id


def _cleanup(project, env, runner):
    containers, networks, _ = _resource_lists(project, env, runner, owned=True)
    failed = False
    for ids, command in ((containers, ["docker", "rm", "-f"]), (networks, ["docker", "network", "rm"])):
        for resource in ids:
            if not RESOURCE_ID.fullmatch(resource):
                failed = True
                continue
            failed |= _run(runner, [*command, resource], env).returncode != 0
    if failed or any(_resource_lists(project, env, runner)):
        raise RestoreError(f"synthetic compose cleanup failed for {project}")


def _exec(project: str, service: str, *command: str) -> list[str]:
    suffix = "main" if service == "workbuddy-hermes" else "media"
    return ["docker", "exec", f"{project}-{suffix}", *command]


def _wait_for_panel(project: str, env, runner) -> None:
    main_health = _exec(project, "workbuddy-hermes", "python3", "-c",
                        "import urllib.request; assert urllib.request.urlopen("
                        "'http://127.0.0.1:8080/healthz', timeout=3).status == 200")
    media_panel = _exec(project, "wb2api-panel", "wget", "-q", "-O", "/dev/null",
                        "http://127.0.0.1:7863/panel/")
    deadline = time.monotonic() + 60
    while True:
        main = _run(runner, main_health, env, timeout=10)
        media = _run(runner, media_panel, env, timeout=10)
        if main.returncode == 0 and media.returncode == 0:
            return
        if time.monotonic() >= deadline:
            raise RestoreError("synthetic services did not become ready")
        time.sleep(1)


def _validate_mounts(container, service, env, runner):
    expected = dict(item.split(":", 1) for item in TMPFS[service])
    host = container.get("HostConfig", {})
    if (host.get("Binds") or host.get("Mounts") or host.get("VolumesFrom")
            or any(mount.get("Type") != "tmpfs" or mount.get("Destination") not in expected
                   for mount in container.get("Mounts", []))):
        raise RestoreError("unexpected runtime mount")
    if host.get("Tmpfs") != expected:
        raise RestoreError("runtime tmpfs configuration differs from the restore contract")
    result = _run(runner, ["docker", "exec", container["Id"], "cat", "/proc/self/mountinfo"], env)
    _require(result, "runtime mount inspection failed")
    observed = {}
    for line in result.stdout.splitlines():
        mount, sep, fs = line.partition(" - ")
        fields = mount.split()
        if not sep or len(fields) < 6 or not fs.split():
            raise RestoreError("invalid runtime mount information")
        if fields[4] in expected:
            if fields[4] in observed:
                raise RestoreError("unexpected stacked runtime mount")
            observed[fields[4]] = fs.split()[0]
    if observed != dict.fromkeys(expected, "tmpfs"):
        raise RestoreError("runtime state paths are not mounted as tmpfs")


def _validate_runtime(project: str, main_image: str, media_image: str, env, runner) -> None:
    names = (f"{project}-main", f"{project}-media")
    result = _run(runner, ["docker", "inspect", *names], env)
    _require(result, "container inspection failed")
    try:
        containers = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RestoreError("container inspection returned invalid JSON") from None
    if len(containers) != 2 or {item.get("Name") for item in containers} != {"/" + name for name in names}:
        raise RestoreError("runtime containers do not match the synthetic project")
    expected = {f"/{project}-main": ("workbuddy-hermes", main_image),
                f"/{project}-media": ("wb2api-panel", media_image)}
    ids = set()
    network_ids = set()
    for container in containers:
        service, image = expected[container["Name"]]
        if container.get("Image") != image:
            raise RestoreError("runtime image differs from the selected immutable image")
        labels = container.get("Config", {}).get("Labels", {})
        if (labels.get(PROJECT_LABEL) != project or labels.get(RUN_LABEL) != project
                or labels.get("com.docker.compose.service") != service):
            raise RestoreError("runtime container ownership does not match this execution")
        if container.get("State", {}).get("Running") is not True:
            raise RestoreError("a synthetic container is not running")
        if container.get("HostConfig", {}).get("PortBindings"):
            raise RestoreError("runtime host port binding detected")
        networks = container.get("NetworkSettings", {}).get("Networks", {})
        if set(networks) != {f"{project}_restore"}:
            raise RestoreError("runtime container has an unexpected network")
        network_ids.add(networks[f"{project}_restore"].get("NetworkID"))
        ids.add(container.get("Id"))
    network = _run(runner, ["docker", "network", "inspect", f"{project}_restore"], env)
    _require(network, "network inspection failed")
    try:
        details = json.loads(network.stdout)
    except json.JSONDecodeError:
        raise RestoreError("network inspection returned invalid JSON") from None
    if len(details) != 1 or details[0].get("Internal") is not True:
        raise RestoreError("runtime restore network is not internal")
    labels = details[0].get("Labels", {})
    if (labels.get(PROJECT_LABEL) != project or labels.get(RUN_LABEL) != project
            or labels.get("com.docker.compose.network") != "restore"
            or network_ids != {details[0].get("Id")}):
        raise RestoreError("runtime network ownership does not match this execution")
    if set(details[0].get("Containers", {})) != ids:
        raise RestoreError("runtime network members do not match the two containers")
    for container in containers:
        _validate_mounts(container, expected[container["Name"]][0], env, runner)


def _run_probes(project: str, env, runner) -> None:
    sentinel = _exec(project, "workbuddy-hermes", "python3", "-c",
                     "from pathlib import Path; "
                     "assert Path('/data/gateway/restore-sentinel.txt').read_text() == 'synthetic-gateway-v1\\n'; "
                     "assert Path('/data/web/restore-sentinel.txt').read_text() == 'synthetic-web-v1\\n'")
    _require(_run(runner, sentinel, env), "main synthetic sentinels differ")
    media_sentinel = _exec(project, "wb2api-panel", "grep", "-qx", "synthetic-media-v1",
                           "/app/data/restore-sentinel.txt")
    _require(_run(runner, media_sentinel, env), "media synthetic sentinel differs")
    reverse = _exec(project, "wb2api-panel", "wget", "-q", "-O", "/dev/null",
                    f"http://{project}-main:8080/healthz")
    _require(_run(runner, reverse, env), "media to main internal connectivity failed")
    cross = f'''
import json
import urllib.error
import urllib.request
base = "http://{project}-media:7863"
assert urllib.request.urlopen(base + "/panel/", timeout=5).status == 200
payload = json.dumps({{"jsonrpc":"2.0","id":1,"method":"initialize","params":{{"protocolVersion":"2025-03-26","capabilities":{{}},"clientInfo":{{"name":"restore-fixture","version":"1"}}}}}}).encode()
headers = {{"Content-Type":"application/json","Accept":"application/json, text/event-stream"}}
try:
    urllib.request.urlopen(urllib.request.Request(base + "/mcp", data=payload, headers=headers), timeout=5)
except urllib.error.HTTPError as error:
    assert error.code == 401
else:
    raise AssertionError("MCP request without authentication was accepted")
headers["Authorization"] = "Bearer fixture-restore-only"
response = urllib.request.urlopen(urllib.request.Request(base + "/mcp", data=payload, headers=headers), timeout=5)
assert response.status == 200
body = json.loads(response.read())
assert body.get("jsonrpc") == "2.0" and "result" in body
'''
    _require(_run(runner, _exec(project, "workbuddy-hermes", "python3", "-c", cross), env),
             "main to media panel/MCP authentication probe failed")
    egress = '''
import errno
import socket
with open("/proc/net/route", encoding="ascii") as handle:
    routes = [line.split()[1] for line in handle.read().splitlines()[1:]]
assert "00000000" not in routes, "unexpected IPv4 default route"
try:
    with open("/proc/net/ipv6_route", encoding="ascii") as handle:
        for line in handle:
            fields = line.split()
            if fields[0] == "0" * 32 and int(fields[1], 16) == 0:
                flags = int(fields[8], 16)
                # Docker internal networks install unreachable IPv6 defaults, not gateways.
                assert flags & 0x0200, "IPv6 default is not RTF_REJECT"
                assert not flags & 0x0002, "IPv6 default unexpectedly has RTF_GATEWAY"
                assert int(fields[5], 16) == 0xffffffff, "IPv6 default is not a discard route"
except FileNotFoundError:
    pass

def assert_unreachable(family, address):
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(3)
    try:
        sock.connect((address, 9))
    except OSError as error:
        assert error.errno == errno.ENETUNREACH, "egress failed without ENETUNREACH"
    else:
        raise AssertionError("TEST-NET connection unexpectedly succeeded")
    finally:
        sock.close()

assert_unreachable(socket.AF_INET, "192.0.2.1")
assert_unreachable(socket.AF_INET6, "2001:db8::1")
'''
    _require(_run(runner, _exec(project, "workbuddy-hermes", "python3", "-c", egress), env),
             "isolated network has an external route or egress was not rejected")


def smoke(root: Path, project: str, main_image: str, media_image: str, runner=subprocess.run) -> None:
    validate_settings(root, project, main_image, media_image)
    env = _docker_env()
    _assert_unused(project, env, runner)
    run_project = _run_project()
    if run_project != project:
        _assert_unused(run_project, env, runner)
    main_id = _inspect_image(main_image, env, runner)
    media_id = _inspect_image(media_image, env, runner)
    rendered = render(root, run_project, main_id, media_id, runner=runner)
    # Only the per-run label is added after validating the Compose input.
    for resource in [*rendered["services"].values(), *rendered["networks"].values()]:
        resource["labels"] = {RUN_LABEL: run_project}
    model = json.dumps(rendered)
    print(f"SYNTHETIC_RESTORE_PROJECT {run_project}", flush=True)
    try:
        up = _run(runner, compose_base(run_project) + ["up", "--detach", "--no-build", "--pull", "never"],
                  env, timeout=90, input_text=model)
        _require(up, "synthetic compose up failed")
        _validate_runtime(run_project, main_id, media_id, env, runner)
        _wait_for_panel(run_project, env, runner)
        _run_probes(run_project, env, runner)
    finally:
        _cleanup(run_project, env, runner)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="create a new synthetic restore root")
    init.add_argument("--root", required=True, type=Path)
    for name, help_text in (
        ("check", "render and validate the isolated Compose stack"),
        ("smoke", "run and clean up a synthetic dual-stack drill"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--root", required=True, type=Path,
                             help="offline fixture path for CLI compatibility (never read or mounted)")
        command.add_argument("--project", required=True,
                             help="reserved synthetic name (smoke runs in a fresh namespace)")
        command.add_argument("--main-image", required=True)
        command.add_argument("--media-image", required=True)
    return parser


def main(argv=None, runner=subprocess.run) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":
            initialize(args.root)
            print("SYNTHETIC_RESTORE_INITIALIZED")
            return 0
        if args.command == "check":
            render(args.root, args.project, args.main_image, args.media_image, runner=runner)
            print("SYNTHETIC_COMPOSE_OK services=2 networks=1 host_ports=0")
            return 0
        if args.command == "smoke":
            smoke(args.root, args.project, args.main_image, args.media_image, runner=runner)
            print("SYNTHETIC_STACK_SMOKE_OK services=2 host_ports=0 egress=blocked mcp_auth=verified cleanup=complete")
            return 0
        raise RestoreError(f"{args.command}: not implemented")
    except (RestoreError, OSError) as error:
        print(f"fixture-restore: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
