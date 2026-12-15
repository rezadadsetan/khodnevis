"""Application settings, read from environment variables (and a .env file if present)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None or val == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    val = os.getenv(name)
    return int(val) if val not in (None, "") else default


def _float(name: str, default: float) -> float:
    val = os.getenv(name)
    return float(val) if val not in (None, "") else default


@dataclass
class Settings:
    # Storage
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "./data")).resolve())

    # Optional shared password for the whole app (HTTP Basic auth). Empty = no auth.
    app_username: str = field(default_factory=lambda: os.getenv("APP_USERNAME", "admin"))
    app_password: str = field(default_factory=lambda: os.getenv("APP_PASSWORD", ""))

    # Which engine transcribes: "whisper" (local, offline) or "llm_audio" (multimodal LLM via your gateway)
    transcribe_engine: str = field(default_factory=lambda: os.getenv("TRANSCRIBE_ENGINE", "whisper").strip().lower())
    audio_model: str = field(default_factory=lambda: os.getenv("AUDIO_MODEL", ""))
    audio_chunk_seconds: int = field(default_factory=lambda: _int("AUDIO_CHUNK_SECONDS", 180))

    # Speech-to-text (faster-whisper)
    whisper_model: str = field(default_factory=lambda: os.getenv("WHISPER_MODEL", "large-v3"))
    whisper_device: str = field(default_factory=lambda: os.getenv("WHISPER_DEVICE", "auto"))
    whisper_compute_type: str = field(default_factory=lambda: os.getenv("WHISPER_COMPUTE_TYPE", "auto"))
    whisper_threads: int = field(default_factory=lambda: _int("WHISPER_THREADS", 0))
    whisper_cpp_model: str = field(default_factory=lambda: os.getenv("WHISPER_CPP_MODEL", "/opt/models/medium.bin"))
    whisper_cpp_cli: str = field(default_factory=lambda: os.getenv("WHISPER_CPP_CLI", "whisper-cli"))
    whisper_beam_size: int = field(default_factory=lambda: _int("WHISPER_BEAM_SIZE", 5))
    whisper_initial_prompt: str = field(default_factory=lambda: os.getenv("WHISPER_INITIAL_PROMPT", ""))
    default_language: str = field(default_factory=lambda: os.getenv("DEFAULT_LANGUAGE", "fa"))

    # Speaker diarization (pyannote) — optional
    diarization_enabled: bool = field(default_factory=lambda: _bool("DIARIZATION_ENABLED", False))
    diarization_model: str = field(
        default_factory=lambda: os.getenv("DIARIZATION_MODEL", "pyannote/speaker-diarization-3.1")
    )
    hf_token: str = field(default_factory=lambda: os.getenv("HF_TOKEN", ""))

    # LLM (any OpenAI-compatible chat completions endpoint)
    llm_base_url: str = field(default_factory=lambda: os.getenv("LLM_BASE_URL", "http://localhost:8000/v1"))
    llm_api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", ""))
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", ""))
    # Empty = don't send temperature (required by some reasoning models such as gpt-5.x)
    llm_temperature: float | None = field(
        default_factory=lambda: None if os.getenv("LLM_TEMPERATURE", "0.2").strip() == "" else _float("LLM_TEMPERATURE", 0.2)
    )
    llm_reasoning_effort: str = field(default_factory=lambda: os.getenv("LLM_REASONING_EFFORT", "").strip())
    llm_timeout: float = field(default_factory=lambda: _float("LLM_TIMEOUT", 300))
    llm_json_mode: bool = field(default_factory=lambda: _bool("LLM_JSON_MODE", True))
    llm_max_chars_per_chunk: int = field(default_factory=lambda: _int("LLM_MAX_CHARS_PER_CHUNK", 20000))
    llm_verify_ssl: bool = field(default_factory=lambda: _bool("LLM_VERIFY_SSL", True))
    llm_ca_bundle: str = field(default_factory=lambda: os.getenv("LLM_CA_BUNDLE", ""))

    # Transcript correction by the LLM (fixes misheard words, guesses speakers)
    transcript_cleanup: bool = field(default_factory=lambda: _bool("TRANSCRIPT_CLEANUP", True))
    cleanup_provider: str = field(default_factory=lambda: os.getenv("CLEANUP_PROVIDER", "chat").strip().lower())
    gemini_api_keys: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEYS") or os.getenv("GEMINI_API_KEY", ""), repr=False)
    gemini_cleanup_model: str = field(default_factory=lambda: os.getenv("GEMINI_CLEANUP_MODEL", "gemini-flash-latest"))

    @property
    def cleanup_configured(self) -> bool:
        if self.cleanup_provider == "gemini":
            return any(key.strip() for key in self.gemini_api_keys.split(","))
        return bool(self.cleanup_model or self.llm_model)

    cleanup_model: str = field(default_factory=lambda: os.getenv("CLEANUP_MODEL", ""))  # empty = LLM_MODEL
    cleanup_chunk_segments: int = field(default_factory=lambda: _int("CLEANUP_CHUNK_SEGMENTS", 120))
    # Names, companies and jargon that appear in your meetings (comma separated).
    # Used both as a Whisper hint and by the correction step.
    glossary: str = field(default_factory=lambda: os.getenv("GLOSSARY", ""))

    # Mattermost (incoming webhook). Empty URL = feature off.
    mattermost_webhook_url: str = field(default_factory=lambda: os.getenv("MATTERMOST_WEBHOOK_URL", "").strip())
    mattermost_channel: str = field(default_factory=lambda: os.getenv("MATTERMOST_CHANNEL", "").strip())
    mattermost_username: str = field(default_factory=lambda: os.getenv("MATTERMOST_USERNAME", "Meeting Assistant"))
    mattermost_auto_post: bool = field(default_factory=lambda: _bool("MATTERMOST_AUTO_POST", True))
    mattermost_include_transcript: bool = field(default_factory=lambda: _bool("MATTERMOST_INCLUDE_TRANSCRIPT", False))
    mattermost_verify_ssl: bool = field(default_factory=lambda: _bool("MATTERMOST_VERIFY_SSL", True))
    # Address people use to open the app, for "open in app" links in Mattermost
    app_base_url: str = field(default_factory=lambda: os.getenv("APP_BASE_URL", "http://localhost:8080").rstrip("/"))

    # Defaults for meeting cost
    default_hourly_cost: float = field(default_factory=lambda: _float("DEFAULT_HOURLY_COST", 0))
    currency: str = field(default_factory=lambda: os.getenv("CURRENCY", "IRR"))

    # Outgoing email (organisation SMTP). Sending stays off until SMTP_HOST and SMTP_FROM are set.
    smtp_host: str = field(default_factory=lambda: os.getenv("SMTP_HOST", "").strip())
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 587))
    smtp_user: str = field(default_factory=lambda: os.getenv("SMTP_USER", ""))
    smtp_password: str = field(default_factory=lambda: os.getenv("SMTP_PASSWORD", ""), repr=False)
    smtp_from: str = field(default_factory=lambda: os.getenv("SMTP_FROM", "").strip())
    smtp_security: str = field(default_factory=lambda: os.getenv("SMTP_SECURITY", "starttls").strip().lower())  # starttls | ssl | none
    # Webhook targets must be on these hosts (comma separated); empty = any host
    webhook_allowed_hosts: str = field(default_factory=lambda: os.getenv("WEBHOOK_ALLOWED_HOSTS", ""))

    # Upload caps: 300 MB and 90 minutes of audio
    max_upload_mb: int = field(default_factory=lambda: _int("MAX_UPLOAD_MB", 300))
    max_audio_seconds: int = field(default_factory=lambda: _int("MAX_AUDIO_SECONDS", 5400))

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "meetings.db"


settings = Settings()
