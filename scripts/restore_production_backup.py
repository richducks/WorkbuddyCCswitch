#!/usr/bin/env python3
"""Decrypt, authenticate, validate, and atomically restore a production backup.

The target directory must not exist. Plaintext is confined to a private staging
directory on the target filesystem and is removed on handled failures.
"""

from pathlib import Path
import sys
import tarfile

import restore_fixture_backup as restore


def arguments(argv):
    parser = restore.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--input", type=Path, required=True,
                        help="encrypted production backup file")
    parser.add_argument("--gpg-home", type=Path, required=True,
                        help="dedicated private recovery GNUPGHOME")
    parser.add_argument("--signer", required=True,
                        help="required full manifest signing fingerprint")
    parser.add_argument("--target-dir", type=Path, required=True,
                        help="new directory for the restored production data")
    return parser.parse_args(argv)


def main(argv=None):
    try:
        restore.restore_backup(arguments(argv), production=True)
    except restore.RestoreError as error:
        print(f"production restore: {error}", file=sys.stderr)
        return 1
    except (OSError, tarfile.TarError, ValueError):
        print("production restore: a local file or archive operation failed", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("production restore: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
