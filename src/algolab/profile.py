"""Loads a runtime profile (local or vps). Secrets and endpoints come from env vars."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Load .env once, for every entry point (Task Scheduler, systemd, Docker, CLI).
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

# Decrypt the encrypted secrets (ENC: values) into the environment. A value that cannot be decrypted raises
# here, so the program stops instead of running without its password.
from algolab.ops.secrets import unlock_env as _unlock_secrets  # noqa: E402
_unlock_secrets(ROOT / ".env")


def load_profile(name: str | None = None) -> dict:
    name = name or os.getenv("ALGOLAB_PROFILE", "local")
    p = json.loads((ROOT / "config" / "profiles" / f"{name}.json").read_text())
    o = p["ollama"]
    o["url"] = os.getenv("OLLAMA_URL", o.get("url", "")).rstrip("/")   # remote Ollama machine
    o["model"] = os.getenv("OLLAMA_MODEL", o["model"])
    o["api_key"] = os.getenv("OLLAMA_API_KEY", "")
    # Fail closed: only an explicit "false" turns dry run off. A typo (e.g. "Flase") keeps dry run on.
    p["dry_run"] = os.getenv("DRY_RUN", str(p["dry_run"])).strip().lower() != "false"
    return p
