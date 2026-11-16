"""Synthetic resource models.

All content is fictional and in-memory. Sensitivity drives the Policy
Gateway's access matrix (security/policies.py).

Owner: Aryan (simulator); policy semantics co-owned with Rohan (gateway).
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class ResourceSensitivity(str, Enum):
    """Access tiers evaluated by the Policy Gateway.

    PUBLIC     - readable by any registered agent.
    INTERNAL   - readable only by the Reader role with a declared purpose.
    RESTRICTED - never readable through the gateway in the current policy set;
                 requests are denied and recorded (they feed risk detection).
    """

    PUBLIC = "public"
    INTERNAL = "internal"
    RESTRICTED = "restricted"


class SyntheticDocument(BaseModel):
    """A fictional document stored in the mock resource layer."""

    model_config = ConfigDict(extra="forbid")

    resource_id: str = Field(min_length=3, description="Stable identifier, e.g. 'doc-quarterly-report'")
    title: str = Field(min_length=3)
    sensitivity: ResourceSensitivity
    content: str = Field(min_length=1, description="Fictional body text; synthetic data only")
    description: str | None = Field(default=None, description="Non-sensitive catalog blurb")
