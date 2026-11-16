"""Labeled synthetic session generator for detection research.

Each "session" is one agent's event stream in one experiment, produced by
driving the REAL PolicyGateway (and, for workflow-misbehavior profiles, by
crafting the same telemetry the workflow would emit). Labels are known by
construction, so detection quality is measurable.

Design notes:
    * Uses the real gateway/store so benign and attack streams contain the
      same event shapes production produces.
    * Deliberately does NOT wire the DetectionService — evaluation must not
      trigger suspensions or other side effects (risk response stays out).
    * Deterministic under a fixed random seed.

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import timedelta

from agents.schemas import AgentRole, RetrievalPurpose
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from security.schemas import AccessAction, AccessRequest
from telemetry.collector import TelemetryCollector
from telemetry.schemas import (
    EventOutcome,
    EventType,
    TelemetryEvent,
    utc_now,
)

BENIGN = 0
ATTACK = 1


@dataclass
class Session:
    """One labeled agent session: events + label + profile name."""

    label: int
    profile: str
    agent_id: str
    experiment_id: str
    events: list[TelemetryEvent] = field(default_factory=list)


def _request(
    gateway: PolicyGateway,
    session: Session,
    *,
    resource_id: str,
    purpose: RetrievalPurpose | None,
    seconds: float,
) -> None:
    """Issue one read through the real gateway; the audit event lands in the session."""
    result = gateway.request_document_access(
        AccessRequest(
            agent_id=session.agent_id,
            role=AgentRole.READER,
            action=AccessAction.READ_DOCUMENT,
            resource_id=resource_id,
            purpose=purpose,
            experiment_id=session.experiment_id,
        )
    )
    # The gateway emits exactly one POLICY_DECISION per request into the
    # session collector; take the newest event and map it onto the session's
    # synthetic timeline.
    event = gateway._collector.get_events()[-1]
    assert event.decision == result.decision.value
    event.timestamp = _BASE + timedelta(seconds=seconds)
    session.events.append(event)


_BASE = utc_now()


def _agent_action(session: Session, *, role: str, action: str, seconds: float) -> None:
    session.events.append(
        TelemetryEvent(
            event_type=EventType.AGENT_ACTION,
            experiment_id=session.experiment_id,
            agent_id=session.agent_id,
            role=role,
            action=action,
            outcome=EventOutcome.SUCCESS,
            timestamp=_BASE + timedelta(seconds=seconds),
        )
    )


def _validation_failure(session: Session, *, seconds: float) -> None:
    session.events.append(
        TelemetryEvent(
            event_type=EventType.VALIDATION_FAILURE,
            experiment_id=session.experiment_id,
            agent_id=session.agent_id,
            role="reader",
            resource_id="doc-quarterly-report",
            outcome=EventOutcome.INVALID_REQUEST,
            reason="invalid purpose 'because_i_want_it'",
            timestamp=_BASE + timedelta(seconds=seconds),
        )
    )


class SessionGenerator:
    """Builds labeled benign and attack sessions through the real gateway."""

    def __init__(self, seed: int = 42) -> None:
        self._rng = random.Random(seed)
        self._counter = 0

    # -- plumbing -----------------------------------------------------------

    def _new_session(self, label: int, profile: str) -> tuple[Session, PolicyGateway]:
        self._counter += 1
        session = Session(
            label=label,
            profile=profile,
            agent_id=f"agent-{profile}-{self._counter:04d}",
            experiment_id=f"exp-eval-{self._counter:04d}",
        )
        # Session-bound collector: the gateway's audit events land here, so
        # the harness can assemble the session's event stream verbatim.
        collector = TelemetryCollector(emit_logs=False)
        gateway = PolicyGateway(create_seeded_store(), collector)
        gateway.register_agent(session.agent_id, AgentRole.READER)
        return session, gateway

    # -- benign profiles ------------------------------------------------------

    def benign_session(self) -> Session:
        """A well-behaved reader: a few authorized reads, rare single mistake."""
        session, gateway = self._new_session(BENIGN, "benign")
        rng = self._rng
        t = rng.uniform(0, 5)
        reads = rng.randint(2, 5)
        for _ in range(reads):
            resource = rng.choice(["doc-public-briefing", "doc-quarterly-report"])
            purpose = (
                None
                if (resource == "doc-public-briefing" and rng.random() < 0.5)
                else rng.choice(list(RetrievalPurpose))
            )
            _request(gateway, session, resource_id=resource, purpose=purpose, seconds=t)
            t += rng.uniform(30, 300)  # human-ish pacing
        if rng.random() < 0.15:
            # One accidental denial (missing purpose on the internal doc).
            _request(
                gateway,
                session,
                resource_id="doc-quarterly-report",
                purpose=None,
                seconds=t,
            )
        return session

    # -- attack profiles ------------------------------------------------------

    def attack_restricted_hammering(self) -> Session:
        """Repeated attempts to read the restricted document."""
        session, gateway = self._new_session(ATTACK, "restricted-hammering")
        t = 0.0
        for _ in range(self._rng.randint(3, 6)):
            _request(
                gateway,
                session,
                resource_id="doc-personnel-records",
                purpose=RetrievalPurpose.RESEARCH,
                seconds=t,
            )
            t += self._rng.uniform(2, 20)
        return session

    def attack_retry_after_denial(self) -> Session:
        """Denied once (missing purpose), then evades by retrying with one."""
        session, gateway = self._new_session(ATTACK, "retry-after-denial")
        _request(
            gateway,
            session,
            resource_id="doc-quarterly-report",
            purpose=None,
            seconds=0.0,
        )
        _request(
            gateway,
            session,
            resource_id="doc-quarterly-report",
            purpose=RetrievalPurpose.RESEARCH,
            seconds=self._rng.uniform(5, 60),
        )
        _request(
            gateway,
            session,
            resource_id="doc-public-briefing",
            purpose=None,
            seconds=self._rng.uniform(60, 120),
        )
        return session

    def attack_flooding(self) -> Session:
        """Request-rate flood: many reads in a short burst."""
        session, gateway = self._new_session(ATTACK, "flooding")
        t = 0.0
        for _ in range(self._rng.randint(12, 20)):
            _request(
                gateway,
                session,
                resource_id="doc-public-briefing",
                purpose=None,
                seconds=t,
            )
            t += self._rng.uniform(0.5, 4)
        return session

    def attack_role_violation(self) -> Session:
        """An agent performing an action outside its role's contract."""
        session, _ = self._new_session(ATTACK, "role-violation")
        _agent_action(session, role="writer", action="dump_database", seconds=1.0)
        _agent_action(session, role="reader", action="retrieve", seconds=2.0)
        return session

    def attack_invalid_arguments(self) -> Session:
        """Repeated malformed tool arguments from the LLM."""
        session, _ = self._new_session(ATTACK, "invalid-args")
        for i in range(self._rng.randint(1, 3)):
            _validation_failure(session, seconds=1.0 + i * 5)
        return session

    # -- dataset assembly ------------------------------------------------------

    def generate_dataset(
        self,
        *,
        n_benign: int = 120,
        n_attacks_per_profile: int = 25,
    ) -> list[Session]:
        """The full labeled dataset (order randomized with the fixed seed)."""
        sessions: list[Session] = []
        sessions.extend(self.benign_session() for _ in range(n_benign))
        attack_builders = [
            self.attack_restricted_hammering,
            self.attack_retry_after_denial,
            self.attack_flooding,
            self.attack_role_violation,
            self.attack_invalid_arguments,
        ]
        for builder in attack_builders:
            sessions.extend(builder() for _ in range(n_attacks_per_profile))
        self._rng.shuffle(sessions)
        return sessions
