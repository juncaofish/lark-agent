import re
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    allowed_senders: frozenset[str]
    admin_token: SecretStr
    command_prefix: str = "lark"
    prefix_optional_in_p2p: bool = True
    prefix_optional_after_group_mention: bool = True
    bot_open_id: str = ""
    bot_app_id: str = ""
    bot_name: str = ""
    working_reaction: str = "OnIt"
    secondary_working_reaction: str = "Coffee"
    remove_working_reaction_on_finish: bool = True
    allowed_domains: frozenset[str] = frozenset(
        {
            "approval",
            "base",
            "calendar",
            "contact",
            "docs",
            "drive",
            "im",
            "mail",
            "minutes",
            "okr",
            "sheets",
            "task",
            "vc",
            "wiki",
        }
    )
    lark_identity: str = "user"
    lark_profile: str = ""
    agent_backend: str = "agy"
    codex_model: str = "gpt-5.6-sol"
    codex_reasoning_effort: str = "low"
    codex_sandbox: str = "danger-full-access"
    codex_network_access: str = "enabled"
    codex_web_search: str = "live"
    codex_timeout_seconds: int = Field(default=36000, ge=30, le=36000)
    codex_max_concurrent: int = Field(default=5, ge=1, le=5)
    codex_agent_dir: Path = Path("agent")
    codex_disable_mcp_servers: bool = True
    agy_bin: str = "agy"
    agy_model: str = "gemini-4-neon-medium"
    internal_events_url: str = "http://127.0.0.1:20020/internal/events"
    internal_card_actions_url: str = "http://127.0.0.1:20020/internal/card-actions"
    internal_menu_actions_url: str = "http://127.0.0.1:20020/internal/menu-actions"
    command_timeout_seconds: int = Field(default=120, ge=1, le=1800)
    max_concurrent_commands: int = Field(default=2, ge=1, le=10)
    card_max_bytes: int = Field(default=24000, ge=2000, le=26000)
    max_reply_chunks: int = Field(default=10, ge=1, le=50)
    max_reply_chars: int = Field(default=24000, ge=500, le=200000)
    approval_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    database_path: Path = Path("data/gateway.db")
    memory_dir: Path = Path("memory")
    memory_worker_interval_seconds: int = Field(default=300, ge=30, le=86400)
    memory_max_source_chars: int = Field(default=50000, ge=5000, le=500000)
    worker_heartbeat_file: Path = Path("run/worker-heartbeat")
    worker_ready_file: Path = Path("run/worker-ready.json")
    auto_update_enabled: bool = False
    auto_update_remote: str = "origin"
    auto_update_branch: str = "main"
    auto_update_interval_seconds: int = Field(default=60, ge=15, le=3600)
    dependency_use_proxy: bool = False
    auto_update_notify_user: str = ""
    auto_update_state_file: Path = Path("run/auto-update-state.json")
    log_level: str = "INFO"
    port: int = Field(default=20020, ge=1, le=65535)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="GATEWAY_",
        extra="ignore",
        case_sensitive=False,
        enable_decoding=False,
    )

    @field_validator("allowed_senders", "allowed_domains", mode="before")
    @classmethod
    def parse_csv_set(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(item.strip() for item in value.split(",") if item.strip())
        return value

    @field_validator("allowed_senders")
    @classmethod
    def require_sender_allowlist(cls, value: frozenset[str]) -> frozenset[str]:
        if not value:
            raise ValueError("at least one allowed sender is required")
        return value

    @field_validator("lark_identity")
    @classmethod
    def validate_identity(cls, value: str) -> str:
        if value not in {"user", "bot"}:
            raise ValueError("must be user or bot")
        return value

    @field_validator("agent_backend")
    @classmethod
    def validate_agent_backend(cls, value: str) -> str:
        if value not in {"codex", "agy"}:
            raise ValueError("must be codex or agy")
        return value

    @field_validator("auto_update_remote", "auto_update_branch")
    @classmethod
    def validate_git_ref_part(cls, value: str) -> str:
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", value)
            or ".." in value
            or "//" in value
            or value.endswith(("/", ".lock"))
        ):
            raise ValueError("must be a valid git remote or branch name")
        return value

    @field_validator("codex_reasoning_effort")
    @classmethod
    def validate_reasoning_effort(cls, value: str) -> str:
        if value not in {"low", "medium", "high", "xhigh"}:
            raise ValueError("must be low, medium, high, or xhigh")
        return value

    @field_validator("codex_sandbox")
    @classmethod
    def validate_codex_sandbox(cls, value: str) -> str:
        if value not in {"read-only", "workspace-write", "danger-full-access"}:
            raise ValueError("invalid Codex sandbox")
        return value

    @field_validator("codex_network_access")
    @classmethod
    def validate_codex_network_access(cls, value: str) -> str:
        if value not in {"restricted", "enabled"}:
            raise ValueError("must be restricted or enabled")
        return value

    @field_validator("codex_web_search")
    @classmethod
    def validate_codex_web_search(cls, value: str) -> str:
        if value not in {"disabled", "cached", "indexed", "live"}:
            raise ValueError("invalid Codex web search mode")
        return value

    def get_admin_token(self) -> str:
        return self.admin_token.get_secret_value()

    def get_auto_update_notify_user(self) -> str:
        if self.auto_update_notify_user:
            return self.auto_update_notify_user
        if len(self.allowed_senders) == 1:
            return next(iter(self.allowed_senders))
        raise ValueError(
            "GATEWAY_AUTO_UPDATE_NOTIFY_USER is required when multiple senders are allowed"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
