import ipaddress
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Blank values copied from .env.example fall back to the defaults below.
    model_config = SettingsConfigDict(env_file=None, extra="ignore", env_ignore_empty=True)
    vultr_inference_base_url: str = "https://api.vultrinference.com/v1"
    vultr_inference_key: SecretStr = SecretStr("")
    docsrunner_model_plan: str = ""
    docsrunner_model_extract: str = ""
    docsrunner_model_guard: str = ""
    docsrunner_inference_base_url: str = ""
    docsrunner_inference_key: SecretStr = SecretStr("")
    docsrunner_inference_model: str = ""
    docsrunner_guard_base_url: str = ""
    docsrunner_guard_key: SecretStr = SecretStr("")
    docsrunner_guard_model: str = ""
    docsrunner_json_extract: bool = True
    docsrunner_json_classify: bool = True
    docsrunner_json_diagnose: bool = True
    docsrunner_json_guard: bool = True
    docsrunner_public_origin: str = "http://localhost:8000"
    docsrunner_ui_fixtures: bool = False
    docsrunner_daily_llm_limit: int = Field(1000, ge=1)
    docsrunner_rate_per_hour: int = Field(10, ge=1)
    docsrunner_global_jobs_per_hour: int = Field(30, ge=1)
    docsrunner_streams_per_job: int = Field(3, ge=1)
    docsrunner_streams_per_network: int = Field(4, ge=1)
    docsrunner_streams_total: int = Field(40, ge=1)
    docsrunner_stream_opens_per_minute: int = Field(30, ge=1)
    docsrunner_stream_opens_total_per_minute: int = Field(300, ge=1)
    docsrunner_db: str = "data/budgets.sqlite3"
    docsrunner_sandbox_image: str = "docsrunner-sandbox:local"
    docsrunner_proxy_image: str = "docsrunner-proxy:local"
    docsrunner_sandbox_memory_mib: int = Field(512, ge=6)
    docsrunner_proxy_memory_mib: int = Field(128, ge=6)
    docsrunner_egress_network: str = "docsrunner-egress"
    docsrunner_runtime: Literal["auto", "runc", "runsc"] = "auto"
    docsrunner_job_seconds: float = Field(300, gt=0, le=300)
    docsrunner_step_seconds: float = Field(60, gt=0, le=60)
    docsrunner_max_steps: int = Field(15, ge=1, le=15)
    docsrunner_max_llm_calls: int = Field(20, ge=1, le=20)

    @field_validator("docsrunner_public_origin")
    @classmethod
    def public_origin(cls, value: str) -> str:
        from urllib.parse import urlsplit

        from app.fetch import FetchError, validate_url

        value = value.rstrip("/")
        # Local UI development is allowed; live fetches still require public IPs.
        if value == "http://localhost:8000":
            return value
        try:
            normalized = validate_url(value)
        except FetchError as exc:
            raise ValueError(str(exc)) from None
        if urlsplit(normalized).path != "/":
            raise ValueError("Public origin must not contain a path")
        return normalized.rstrip("/")

    def inference(self, role: str) -> tuple[str, str, str]:
        """Resolve each new setting independently, retaining legacy role models."""
        base = self.docsrunner_inference_base_url or self.vultr_inference_base_url
        key = self.docsrunner_inference_key.get_secret_value() or self.vultr_inference_key.get_secret_value()
        legacy_role = {"extract": "extract", "guard": "guard", "classify": "plan", "diagnose": "plan"}[role]
        model = self.docsrunner_inference_model or getattr(self, f"docsrunner_model_{legacy_role}")
        if role == "guard":
            base = self.docsrunner_guard_base_url or base
            key = self.docsrunner_guard_key.get_secret_value() or key
            model = self.docsrunner_guard_model or model
        return base, key, model

    @property
    def inference_secrets(self) -> tuple[str, ...]:
        return tuple(key.get_secret_value() for key in (
            self.vultr_inference_key, self.docsrunner_inference_key, self.docsrunner_guard_key))

    @field_validator("vultr_inference_base_url", "docsrunner_inference_base_url", "docsrunner_guard_base_url")
    @classmethod
    def public_inference_url(cls, value: str) -> str:
        from app.fetch import FetchError, validate_url

        if not value:
            return value
        try:
            value = validate_url(value)
            parts = urlsplit(value)
            host = parts.hostname
            if parts.scheme != "https" or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
                raise ValueError()
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                if "." not in host:
                    raise ValueError() from None
            else:
                if not address.is_global:
                    raise ValueError()
        except (FetchError, ValueError):
            raise ValueError("Inference URL must use public HTTPS without credentials, query or fragment") from None
        # DNS answers are checked and pinned by the inference transport at request time.
        return value.rstrip("/")

