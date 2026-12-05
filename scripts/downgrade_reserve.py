#!/usr/bin/env python3
"""Convert hysteresis reserve.json rules to the legacy numeric schema.

The backup is written and flushed before the live file is atomically replaced.
No gateway process is started or stopped by this tool.
"""
import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile

MAX_CONFIG_BYTES = 1024 * 1024


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite non-negative number")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{label} must be a finite non-negative number")
    return float(value)


def legacy_document(raw):
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("reserve config exceeds 1 MiB")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid reserve JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("reserve JSON must be an object")

    legacy = {}
    converted = 0
    hysteresis_lost = 0
    for name, rule in data.items():
        if not isinstance(name, str) or not name:
            raise ValueError("reserve account names must be non-empty strings")
        if isinstance(rule, dict):
            if set(rule) - {"floor", "trigger"}:
                raise ValueError(f"{name}: unsupported reserve rule fields")
            if "floor" not in rule:
                raise ValueError(f"{name}: floor is required")
            floor = _number(rule["floor"], f"{name}.floor")
            trigger = _number(rule.get("trigger", floor), f"{name}.trigger")
            if trigger < floor:
                raise ValueError(f"{name}: trigger must be greater than or equal to floor")
            converted += 1
            hysteresis_lost += int(trigger > floor)
        else:
            floor = _number(rule, name)
        legacy[name] = floor
    payload = (json.dumps(legacy, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    return payload, {"accounts": len(legacy), "converted": converted, "hysteresis_lost": hysteresis_lost}


def atomic_write(path, payload):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.downgrade-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _write_backup(path, payload):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        raise


def convert_file(reserve_path, backup_path, *, apply):
    reserve_path = Path(reserve_path)
    backup_path = Path(backup_path)
    if reserve_path.is_symlink() or not reserve_path.is_file():
        raise ValueError("reserve must be an existing regular file and not a symlink")
    original = reserve_path.read_bytes()
    payload, report = legacy_document(original)
    report["applied"] = bool(apply)
    if not apply:
        return report
    if reserve_path.resolve() == backup_path.resolve():
        raise ValueError("backup must be different from reserve")
    if backup_path.exists() or backup_path.is_symlink():
        raise FileExistsError("backup already exists; choose a new path")
    if not backup_path.parent.is_dir():
        raise ValueError("backup parent directory must already exist")
    _write_backup(backup_path, original)
    atomic_write(reserve_path, payload)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reserve", required=True, type=Path, help="current reserve.json")
    parser.add_argument("--backup", required=True, type=Path, help="new path for the original bytes")
    parser.add_argument("--apply", action="store_true", help="write backup and replace reserve; default is dry-run")
    args = parser.parse_args(argv)
    try:
        report = convert_file(args.reserve, args.backup, apply=args.apply)
    except (OSError, ValueError) as exc:
        print(f"downgrade refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    if args.apply:
        print("Legacy numeric rules use floor only; trigger hysteresis is not preserved. Do not start the old gateway before verifying the converted file.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
