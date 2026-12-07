"""First-time setup, the same on Windows, Ubuntu and Codespaces. The installers run it; you can run it again.

    python scripts/bootstrap.py --profile local     Windows PC, Codespaces
    python scripts/bootstrap.py --profile vps       Ubuntu VPS

It creates .env from .env.example, and the encryption key file (outside the repository). It only fills in what
is missing: an existing value is never overwritten, and DRY_RUN is never changed.

No password is set here. The owner account is created in the browser the first time you open the dashboard
(/signup): choose a username and password, then save the recovery codes shown once. Trading credentials (MT5
login and password, Forex Factory login) are entered later in the dashboard, under Settings.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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


def bootstrap(root: Path = ROOT, profile: str = "local", key_dir: Path | None = None) -> list[str]:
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
    if not values.get("DASH_ALLOW_WRITES"):
        # the owner signs in before anything can be changed; set this to false to lock the write actions
        updates["DASH_ALLOW_WRITES"] = "true"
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
    print("Next: open the dashboard, create the owner account at /signup (save the recovery codes), enter the "
          "MT5 login under Settings, then press Start.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
