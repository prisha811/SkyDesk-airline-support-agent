import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, model_validator

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "policy_config.yaml"


class Tier(BaseModel):
    min_hours_before: int = Field(ge=0)
    refund_percent: int = Field(ge=0, le=100)


class FareRule(BaseModel):
    fee_inr: int = Field(ge=0)
    tiers: list[Tier] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_tiers(self):
        thresholds = [t.min_hours_before for t in self.tiers]
        if thresholds != sorted(set(thresholds), reverse=True):
            raise ValueError("tiers must have strictly descending min_hours_before")
        if thresholds[-1] != 0:
            raise ValueError("the last tier must have min_hours_before = 0")
        return self


class GracePeriod(BaseModel):
    hours_after_booking: int = Field(ge=0)
    min_days_before_departure: int = Field(ge=0)


class CancellationRules(BaseModel):
    cutoff_hours_before_departure: int = Field(ge=0)
    grace_period: GracePeriod
    fares: dict[str, FareRule]


class PolicyConfig(BaseModel):
    currency: str
    cancellation: CancellationRules


def load_policy_config(path: str | Path | None = None) -> PolicyConfig:
    """Load and VALIDATE the policy file. A typo in the YAML fails loudly at startup
    instead of silently producing wrong refunds."""
    path = Path(path or os.getenv("POLICY_CONFIG_PATH") or DEFAULT_PATH)
    with open(path, encoding="utf-8") as f:
        return PolicyConfig.model_validate(yaml.safe_load(f))