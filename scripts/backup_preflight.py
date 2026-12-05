"""Compare normalized backup preflight evidence without accessing the host."""

import json
import re
import sys


MAIN_BINDINGS = {
    ("workbuddy-hermes", "/data/gateway"): ("bind", "data/gateway"),
    ("workbuddy-hermes", "/data/web"): ("bind", "data/web"),
    ("workbuddy-hermes", "/run/wb2api/config.json"): ("bind", "wb2api-panel/config.json"),
    ("wb2api-panel", "/app/config.json"): ("bind", "wb2api-panel/config.json"),
    ("wb2api-panel", "/app/auths"): ("bind", "wb2api-panel/auths"),
    ("wb2api-panel", "/app/data"): ("bind", "wb2api-panel/data"),
    ("wb2api-panel", "/app/logs"): ("bind", "wb2api-panel/logs"),
}
HTTPS_BINDINGS = {
    ("workbuddy-https", "/etc/caddy/Caddyfile"): ("bind", "deploy/Caddyfile"),
    ("workbuddy-https", "/data"): ("volume", "workbuddy-caddy-data"),
    ("workbuddy-https", "/config"): ("volume", "workbuddy-caddy-config"),
}
EXCLUDED_SOURCE = "wb2api-panel/logs"
MAX_EVIDENCE_BYTES = 65536
EVIDENCE_FIELDS = {"schema_version", "mounts", "https_enabled", "revision",
                   "available_bytes", "required_bytes"}


def is_mount_row(row):
    return (type(row) in (tuple, list) and len(row) == 4
            and all(type(value) is str for value in row))


def build_report(mounts, *, https_enabled, revision, available_bytes, required_bytes):
    """Accept (service, target, kind, source) rows already normalized by the caller.

    Source identities must be deployment-relative paths or Compose logical volume
    names. No normalization or collection is attempted here. A matching report
    still requires human review and cannot authorize backup execution.
    """
    expected = dict(MAIN_BINDINGS)
    if https_enabled is True:
        expected.update(HTTPS_BINDINGS)
    seen, mismatched, duplicates = set(), set(), set()
    unknown_count = 0
    for row in mounts:
        if not is_mount_row(row):
            unknown_count += 1
            continue
        service, target, kind, source = row
        key = service, target
        if key not in expected:
            unknown_count += 1
            continue
        if key in seen:
            duplicates.add(key)
        seen.add(key)
        if expected[key] != (kind, source):
            mismatched.add(key)

    missing = expected.keys() - seen
    matched = seen - mismatched - duplicates
    backup_sources = {MAIN_BINDINGS[key][1] for key in matched if key in MAIN_BINDINGS}
    backup_sources.discard(EXCLUDED_SOURCE)
    if type(revision) is not str or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        revision = None
    if type(available_bytes) is not int or available_bytes < 0:
        available_bytes = None
    if type(required_bytes) is not int or required_bytes <= 0:
        required_bytes = None
    if available_bytes is None or required_bytes is None:
        capacity = "unknown"
    else:
        capacity = "sufficient" if available_bytes >= required_bytes else "insufficient"
    blocked = (bool(missing or mismatched or duplicates or unknown_count)
               or revision is None or type(https_enabled) is not bool or capacity != "sufficient")
    return {
        "status": "blocked" if blocked else "review_required",
        "revision": revision,
        "https_enabled": https_enabled if type(https_enabled) is bool else None,
        "matched": [list(key) for key in sorted(matched)],
        "missing": [list(key) for key in sorted(missing)],
        "mismatched": [list(key) for key in sorted(mismatched)],
        "duplicates": [list(key) for key in sorted(duplicates)],
        "unknown_count": unknown_count,
        "backup_sources": sorted(backup_sources),
        "overlay_review": sorted(source for _, source in HTTPS_BINDINGS.values())
        if https_enabled is True else [],
        "capacity": {"status": capacity, "available_bytes": available_bytes,
                     "required_bytes": required_bytes},
    }


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def reject_constant(_value):
    raise ValueError("non-JSON constant")


def main():
    if len(sys.argv) != 1:
        print("usage: python scripts/backup_preflight.py < evidence.json", file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.buffer.read(MAX_EVIDENCE_BYTES + 1)
        if len(raw) > MAX_EVIDENCE_BYTES:
            raise ValueError("evidence too large")
        evidence = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                              parse_constant=reject_constant)
        if (type(evidence) is not dict or evidence.keys() != EVIDENCE_FIELDS
                or type(evidence["schema_version"]) is not int or evidence["schema_version"] != 1
                or type(evidence["mounts"]) is not list
                or not all(is_mount_row(row) for row in evidence["mounts"])):
            raise ValueError("invalid evidence schema")
    except (ValueError, RecursionError, OSError):
        print("invalid preflight evidence", file=sys.stderr)
        return 2
    del evidence["schema_version"]
    report = build_report(**evidence)
    print(json.dumps(report, sort_keys=True))
    return 1 if report["status"] == "blocked" else 0


if __name__ == "__main__":
    sys.exit(main())
