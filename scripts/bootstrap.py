"""First-time setup, the same on Windows, Ubuntu and Codespaces. The installers run it; you can run it again.

    python scripts/bootstrap.py --profile local     Windows PC, Codespaces
    python scripts/bootstrap.py --profile vps       Ubuntu VPS

It creates .env from .env.example, the encryption key file (outside the repository), and the owner dashboard
password. It only fills in what is missing: an existing value is never overwritten, and DRY_RUN is never changed.

The owner password comes from ALGOLAB_OWNER_PASSWORD or DASH_PASSWORD in the environment, or is typed at the
prompt (not echoed). There is no default password: without one the dashboard stays locked.
Trading credentials (MT5 login and password) are entered later in the dashboard, under Settings.
"""
from __future__ import annotations

import argparse
import getpass
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIN_PASSWORD = 12


class BootstrapError(RuntimeError):
    pass


def default_key_dir() -> Path:
    """Where the encryption key lives. Outside the repository, and outside anything a rebuild wipes."""
    if os.environ.get("CODESPACES") == "true":
        return Path("/workspaces/.algolab")          # survives a codespace rebuild (the secrets need this key)
    if sys.platform == "win32":
        return Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".algolab"
    return Path.home() / ".config" / "algolab"


def ensure_key(key_dir: Path, root: Path) -> Path:
    from cryptography.fernet import Fernet
    key_dir = Path(key_dir).expanduser().resolve()
    try:
        key_dir.relative_to(Path(root).resolve())
    except ValueError:
        pass
    else:
        raise BootstrapError(f"the key folder {key_dir} is inside the repository: choose a folder outside it")
    key_dir.mkdir(parents=True, exist_ok=True)
    key = key_dir / "algolab.key"
    if not key.exists():
        key.write_bytes(Fernet.generate_key())
        try:
            os.chmod(key, 0o600)
        except OSError:
            pass
    return key


def owner_password(prompt: bool) -> str | None:
    for name in ("ALGOLAB_OWNER_PASSWORD", "DASH_PASSWORD"):
        value = os.environ.get(name, "")
        if value:
            return value
    if not prompt:
        return None
    while True:
        first = getpass.getpass(f"Owner dashboard password (at least {MIN_PASSWORD} characters): ")
        second = getpass.getpass("Repeat it: ")
        if first != second:
            print("The two entries differ. Try again.")
            continue
        if len(first) < MIN_PASSWORD:
            print(f"Use at least {MIN_PASSWORD} characters.")
            continue
        return first


def bootstrap(root: Path = ROOT, profile: str = "local", key_dir: Path | None = None,
              password: str | None = None, prompt: bool | None = None) -> list[str]:
    from algolab.ops import secrets as S
    root = Path(root)
    messages: list[str] = []
    env = root / ".env"
    created = not env.exists()
    if created:
        shutil.copyfile(root / ".env.example", env)
        messages.append("created .env from .env.example")
    values = S._parse(env)
    updates: dict[str, str] = {}
    if created:
        updates["ALGOLAB_PROFILE"] = profile
    if not values.get("ALGOLAB_KEY_FILE"):
        key = ensure_key(key_dir or default_key_dir(), root)
        updates["ALGOLAB_KEY_FILE"] = str(key)
        messages.append(f"encryption key created: {key}")
    if not values.get("DASH_PASSWORD"):
        if prompt is None:
            prompt = sys.stdin.isatty()
        pw = password or owner_password(prompt)
        if not pw:
            raise BootstrapError("no owner password: set ALGOLAB_OWNER_PASSWORD, or run this in a terminal")
        if len(pw) < MIN_PASSWORD:
            raise BootstrapError(f"the owner password must be at least {MIN_PASSWORD} characters")
        updates["DASH_PASSWORD"] = pw
        updates["DASH_ALLOW_WRITES"] = "true"    # the owner may start, stop and save; set false to lock writes
        messages.append("owner dashboard password set")
    if not values.get("DRY_RUN"):
        updates["DRY_RUN"] = "true"
    elif values["DRY_RUN"].strip().lower() != "true":
        messages.append("WARNING: DRY_RUN is not true in .env; it was left as you set it")
    if updates:
        S.write_plain(env, updates)
    messages.append(f"settings file: {env}")
    return messages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AlgoLab first-time setup")
    parser.add_argument("--profile", choices=("local", "vps"), default="local")
    parser.add_argument("--key-dir", type=Path, default=None, help="folder for the encryption key (outside the repo)")
    args = parser.parse_args(argv)
    try:
        for line in bootstrap(profile=args.profile, key_dir=args.key_dir):
            print(line)
    except BootstrapError as e:
        print(f"Setup not finished: {e}", file=sys.stderr)
        return 1
    print("Next: open the dashboard, log in as owner, enter the MT5 login under Settings, then press Start.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
