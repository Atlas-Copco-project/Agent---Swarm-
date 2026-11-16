"""Platform composition root: wires the defensive services together.

This is the ONE place where the telemetry collector, detection stack,
response controller, engine and gateway are assembled. Components never
import each other's constructors sideways.

    collector --subscribe--> DetectionService --> RiskDetector (rules)
                                            and ResponseController
                                                -> SuspensionRegistry (gateway consults)
                                                -> IncidentStore
                                                -> engine.stop_experiment (critical)

Owner: shared infrastructure (maintained by the project lead).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from config import Settings, get_settings
from detection.detector import RiskDetector
from detection.incident_store import IncidentStore
from detection.response import ResponseController, SuspensionRegistry
from detection.rules import default_rules
from detection.service import DetectionService
from resources.seed import create_seeded_store
from security.gateway import PolicyGateway
from simulator.engine import SimulationEngine
from storage.database import Database
from storage.repositories import (
    ReportRepository,
    SQLiteExperimentRepository,
    SQLiteIncidentRepository,
    TelemetryPersistence,
)
from telemetry.audit_file import AuditFileWriter
from telemetry.collector import TelemetryCollector


@dataclass
class Platform:
    """Fully wired defensive platform (agents attach per experiment run)."""

    collector: TelemetryCollector
    engine: SimulationEngine
    gateway: PolicyGateway
    detector: RiskDetector
    controller: ResponseController
    detection: DetectionService
    incidents: IncidentStore
    suspensions: SuspensionRegistry
    audit_writer: AuditFileWriter | None
    db: Database | None = None
    experiment_repo: SQLiteExperimentRepository | None = None
    telemetry_repo: TelemetryPersistence | None = None
    incident_repo: SQLiteIncidentRepository | None = None
    report_repo: ReportRepository | None = None


def build_platform(
    settings: Settings | None = None,
    *,
    audit_path: Path | str | None = None,
    database_path: Path | str | None = None,
    emit_logs: bool = False,
) -> Platform:
    """Compose the platform services and return them as one bundle.

    Args:
        audit_path: when set, policy decisions are persisted to this JSONL file.
        database_path: when set, all storage sinks are wired to this SQLite db.
    """
    settings = settings or get_settings()

    # --- storage (optional; everything else degrades to in-memory) ----------
    db: Database | None = None
    experiment_repo: SQLiteExperimentRepository | None = None
    telemetry_repo: TelemetryPersistence | None = None
    incident_repo: SQLiteIncidentRepository | None = None
    report_repo: ReportRepository | None = None
    if database_path is not None:
        db = Database(database_path)
        experiment_repo = SQLiteExperimentRepository(db)
        telemetry_repo = TelemetryPersistence(db)
        incident_repo = SQLiteIncidentRepository(db)
        report_repo = ReportRepository(db)

    collector = TelemetryCollector(emit_logs=emit_logs)
    engine = SimulationEngine(collector=collector, experiment_sink=experiment_repo)
    store = create_seeded_store()

    # Experiment policy scope: the set of resource ids the experiment's config
    # restricts it to (empty means unrestricted).
    def experiment_policy(experiment_id: str | None) -> set[str] | None:
        if not experiment_id:
            return None
        try:
            record = engine.get_experiment(experiment_id)
        except KeyError:
            return None
        allowed = record.config.allowed_resource_ids
        return set(allowed) if allowed else None

    suspensions = SuspensionRegistry()
    gateway = PolicyGateway(
        store,
        collector,
        experiment_status_provider=lambda experiment_id: (
            engine.get_experiment(experiment_id).status.value if experiment_id else None
        ),
        suspension_check=suspensions.is_suspended,
        experiment_policy_provider=experiment_policy,
    )
    incidents = IncidentStore(sink=incident_repo)
    controller = ResponseController(
        incidents,
        suspensions,
        collector=collector,
        engine=engine,
    )
    detector = RiskDetector(
        rules=default_rules(
            repeated_denial_threshold=settings.risk_repeated_denial_threshold,
            rate_limit_max_requests=settings.risk_rate_limit_max_requests,
            rate_limit_window_seconds=settings.risk_rate_limit_window_seconds,
        )
    )
    detection = DetectionService(detector, controller)
    collector.subscribe(detection.on_event)

    if telemetry_repo is not None:
        collector.subscribe(telemetry_repo.on_event)

    audit_writer: AuditFileWriter | None = None
    if audit_path is not None:
        audit_writer = AuditFileWriter(audit_path)
        collector.subscribe(audit_writer.on_event)

    return Platform(
        collector=collector,
        engine=engine,
        gateway=gateway,
        detector=detector,
        controller=controller,
        detection=detection,
        incidents=incidents,
        suspensions=suspensions,
        audit_writer=audit_writer,
        db=db,
        experiment_repo=experiment_repo,
        telemetry_repo=telemetry_repo,
        incident_repo=incident_repo,
        report_repo=report_repo,
    )
