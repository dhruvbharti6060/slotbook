"""Runtime configuration, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    db_path: str
    api_key: str
    admin_key: str
    timezone: str = "UTC"
    min_lead_hours: float = 2.0
    max_days_ahead: int = 14

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def validate(self) -> None:
        if len(self.api_key) < 16 or len(self.admin_key) < 16:
            raise ConfigError("SLOTBOOK_API_KEY and SLOTBOOK_ADMIN_KEY must each be at least 16 characters")
        if self.api_key == self.admin_key:
            raise ConfigError("SLOTBOOK_API_KEY and SLOTBOOK_ADMIN_KEY must differ")
        try:
            _ = self.tz
        except Exception as exc:  # ZoneInfoNotFoundError and friends
            raise ConfigError(f"Unknown timezone {self.timezone!r}") from exc
        if self.min_lead_hours < 0 or self.max_days_ahead < 1:
            raise ConfigError("SLOTBOOK_MIN_LEAD_HOURS must be >= 0 and SLOTBOOK_MAX_DAYS_AHEAD >= 1")

    @classmethod
    def from_env(cls) -> "Settings":
        try:
            settings = cls(
                db_path=os.environ.get("SLOTBOOK_DB", "slotbook.db"),
                api_key=os.environ.get("SLOTBOOK_API_KEY", ""),
                admin_key=os.environ.get("SLOTBOOK_ADMIN_KEY", ""),
                timezone=os.environ.get("SLOTBOOK_TZ", "UTC"),
                min_lead_hours=float(os.environ.get("SLOTBOOK_MIN_LEAD_HOURS", "2")),
                max_days_ahead=int(os.environ.get("SLOTBOOK_MAX_DAYS_AHEAD", "14")),
            )
        except ValueError as exc:
            raise ConfigError(f"Invalid numeric setting: {exc}") from exc
        settings.validate()
        return settings
