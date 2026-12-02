#!/usr/bin/env python3
"""Create the private media panel configuration for a first Docker startup."""

import json
import os
import secrets
from tempfile import NamedTemporaryFile
from pathlib import Path


def main():
    panel_dir = Path(__file__).resolve().parent
    for name in ("auths", "data", "logs"):
        (panel_dir / name).mkdir(mode=0o700, exist_ok=True)

    path = panel_dir / "config.json"
    config = {
        "listen": "0.0.0.0:7863",
        "api_key": "wb2a-" + secrets.token_hex(24),
        "auth_dir": "/app/auths",
        "state_file": "/app/data/state.json",
        "update": {"auto_enabled": False},
        "logging": {"request_archive_enabled": True, "request_retention_days": 7},
    }
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=panel_dir,
                                prefix=".config-", delete=False) as output:
            temp_path = Path(output.name)
            json.dump(config, output, indent=2)
            output.write("\n")
        # Publish the complete file atomically without replacing an existing key.
        os.link(temp_path, path)
    except FileExistsError:
        if not path.is_file():
            raise SystemExit(f"媒体配置路径不是文件：{path}")
        print(f"已保留媒体配置 {path}")
        return
    finally:
        if temp_path is not None:
            temp_path.unlink()
    print(f"已生成媒体配置 {path}")


if __name__ == "__main__":
    main()
