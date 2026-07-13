# ============================================================
#  config.py — Smart Coding Assistant Bot Configuration
#  Loads .env from .env
#  All defaults are SAFE (no writes, no auto-login).
# ============================================================

from __future__ import annotations

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

# -- Paths -------------------------------------------------------------
_BASE_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = _BASE_DIR.parent
_ENV_PATH = _PROJECT_DIR / ".env"

# Load .env (silent if missing)
load_dotenv(dotenv_path=_ENV_PATH, override=True)


def _get_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


# -- SIMRS (SIMRS Laravel) -------------------------------------------
SIMRS_BASE_URL: str = os.getenv("SIMRS_BASE_URL", "http://10.10.10.10").rstrip("/")
SIMRS_EMAIL: str = os.getenv("SIMRS_EMAIL", "").strip()
SIMRS_PASSWORD: str = os.getenv("SIMRS_PASSWORD", "")
SIMRS_LOGIN_PATH: str = os.getenv("SIMRS_LOGIN_PATH", "/login")

# -- DeepSeek (OpenAI-compatible) --------------------------------------
DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

# -- Bot Behavior ------------------------------------------------------
BOT_HEADLESS: bool = _get_bool("BOT_HEADLESS", True)
BOT_DRY_RUN: bool = _get_bool("BOT_DRY_RUN", True)
BOT_LOG_DIR: Path = Path(os.getenv("BOT_LOG_DIR", _BASE_DIR / "logs")).resolve()
BOT_STATE_DIR: Path = Path(os.getenv("BOT_STATE_DIR", _BASE_DIR / "state")).resolve()

# Make sure dirs exist (cheap idempotent)
BOT_LOG_DIR.mkdir(parents=True, exist_ok=True)
BOT_STATE_DIR.mkdir(parents=True, exist_ok=True)

# -- Logging setup (callable once) ------------------------------------
_LOGGING_INITIALIZED = False


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configure root logger. Idempotent. Returns module logger."""
    global _LOGGING_INITIALIZED
    logger = logging.getLogger("smart_coding_bot")
    if _LOGGING_INITIALIZED:
        return logger
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    logger.addHandler(handler)
    logger.propagate = False
    _LOGGING_INITIALIZED = True
    return logger


def validate() -> dict[str, list[str]]:
    """
    Validate config and return warnings list.
    Never raises — the bot can still run in dry-run mode with missing config.
    """
    warnings: list[str] = []
    critical: list[str] = []

    if not SIMRS_EMAIL:
        critical.append(
            "SIMRS_EMAIL kosong — login SIMRS tidak akan jalan. "
            "Isi di .env"
        )
    if not SIMRS_PASSWORD:
        critical.append(
            "SIMRS_PASSWORD kosong — login SIMRS tidak akan jalan. "
            "Isi di .env"
        )
    if not DEEPSEEK_API_KEY:
        warnings.append(
            "DEEPSEEK_API_KEY kosong — AI analysis hanya stub. "
            "Aktivitas analyze akan return _stub=True."
        )
    if not SIMRS_BASE_URL.startswith(("http://", "https://")):
        warnings.append(
            f"SIMRS_BASE_URL tidak valid: {SIMRS_BASE_URL!r}"
        )
    if not _ENV_PATH.exists():
        warnings.append(
            f"File .env tidak ditemukan di {_ENV_PATH} "
            f"(copy dari .env.example dulu)"
        )

    return {"critical": critical, "warnings": warnings}


def status_summary() -> dict:
    """One-line summary suitable for /health endpoint."""
    return {
        "simrs_url": SIMRS_BASE_URL,
        "simrs_email_set": bool(SIMRS_EMAIL),
        "deepseek_configured": bool(DEEPSEEK_API_KEY),
        "deepseek_model": DEEPSEEK_MODEL,
        "headless": BOT_HEADLESS,
        "dry_run": BOT_DRY_RUN,
        "log_dir": str(BOT_LOG_DIR),
        "state_dir": str(BOT_STATE_DIR),
    }
