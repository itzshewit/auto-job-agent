"""Application configuration: pydantic-settings (.env) + profile loader."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    telegram_bot_token: str = ""
    admin_telegram_id: int = 0

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    openrouter_api_key: str = ""
    openrouter_model: str = "meta-llama/llama-3.3-70b-versatile"
    llm_timeout_seconds: int = 60
    llm_daily_budget: int = 300
    llm_call_delay_seconds: float = 6.0
    # aggregator feeds repost stale listings far more often than first-party
    # ATS boards — apply a tighter freshness window to those providers only
    aggregator_freshness_hours: int = 72

    database_path: str = "data/jobs.db"
    profile_path: str = "config/profile.json"
    screenshots_dir: str = "screenshots"
    log_dir: str = "logs"

    dry_run: bool = False
    headless: bool = True
    web_token: str = ""
    web_port: int = 8000
    max_applications_per_day: int = 12
    harvester_batch_limit: int = 50
    request_timeout_seconds: int = 30

    @property
    def db_path(self) -> Path:
        p = Path(self.database_path)
        return p if p.is_absolute() else BASE_DIR / p

    @property
    def screenshots_path(self) -> Path:
        p = Path(self.screenshots_dir)
        return p if p.is_absolute() else BASE_DIR / p

    @property
    def profile_abs_path(self) -> Path:
        p = Path(self.profile_path)
        return p if p.is_absolute() else BASE_DIR / p


class Personal(BaseModel):
    first_name: str = ""
    last_name: str = ""
    full_name: str = ""
    email: str = ""
    phone: str = ""
    city: str = ""
    country: str = ""
    timezone: str = "UTC"
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""


class Education(BaseModel):
    degree: str = ""
    university: str = ""
    graduation_month: str = ""
    graduation_year: str = ""
    gpa: str = ""


class Project(BaseModel):
    name: str = ""
    description: str = ""
    url: str = ""


class Preferences(BaseModel):
    model_config = {"extra": "allow"}
    target_roles: list[str] = Field(default_factory=list)
    target_fields: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    years_of_experience: float = 0
    desired_salary_usd: str = ""

    @field_validator("years_of_experience", mode="before")
    @classmethod
    def _parse_years(cls, v: Any) -> Any:
        # dashboard edits can save "1+" / "2 years" — extract the number
        if isinstance(v, str):
            m = re.search(r"\d+(?:\.\d+)?", v)
            return float(m.group()) if m else 0.0
        return v
    work_mode: list[str] = Field(default_factory=lambda: ["remote"])
    open_to_relocation: bool = True


class Compliance(BaseModel):
    legally_authorized_us: bool = False
    requires_visa_sponsorship: bool = True
    gender: str = "Decline to self-identify"
    race_ethnicity: str = "Decline to self-identify"
    veteran_status: str = "I am not a protected veteran"
    disability_status: str = "I do not wish to answer"


class Autonomy(BaseModel):
    auto_submit_min_score: int = 90
    approval_min_score: int = 75
    auto_apply_min_score: int = 55
    max_applications_per_day: int = 12


class Profile(BaseModel):
    model_config = {"extra": "allow"}

    personal: Personal = Field(default_factory=Personal)
    education: Education = Field(default_factory=Education)
    experience: list[dict[str, Any]] = Field(default_factory=list)
    preferences: Preferences = Field(default_factory=Preferences)
    compliance: Compliance = Field(default_factory=Compliance)
    projects: list[Project] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    files: dict[str, str] = Field(default_factory=dict)
    autonomy: Autonomy = Field(default_factory=Autonomy)

    def resume_path(self) -> Path:
        raw = self.files.get("resume_path", "config/resume.pdf")
        p = Path(raw)
        return p if p.is_absolute() else BASE_DIR / p

    def to_prompt_context(self) -> str:
        """Compact factual context injected into LLM prompts to prevent hallucination."""
        return json.dumps(self.model_dump(exclude={"files"}), indent=2)


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def load_profile() -> Profile:
    path = get_settings().profile_abs_path
    if not path.exists():
        raise FileNotFoundError(
            f"Profile not found at {path}. Copy config/profile.example.json to "
            "config/profile.json and fill in your details."
        )
    return Profile.model_validate(json.loads(path.read_text(encoding="utf-8")))


def load_search_targets() -> dict[str, Any]:
    path = BASE_DIR / "config" / "search_targets.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


async def areload_profile() -> Profile:
    """Async variant (kept for symmetry with async callers)."""
    return load_profile()
