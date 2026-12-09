# AgentSwarm — Consolidated Defect Triage Report

**QA Scope Completed:** 44 new QA test cases executed (**23 PASSED**, **21 FAILED**, **0 NOT RUN**) alongside the preserved **148-test baseline** (148 passed).  
**Sources of Truth:** `docs/testing/QA_TESTCASE_TRACKER.csv`, `docs/testing/TEST_CASE_REGISTER.md`, `README.md`, and module `Owner:` docstrings.  
**Status:** Triage only — no application code or existing tests have been modified.

---

## 1. Consolidated Root-Cause Defects (21 Failures → 19 Root Defects)

Several test failures share the same underlying implementation root cause or interact across module boundaries:

| Defect Cluster | Bug ID(s) | Associated Test ID(s) | Priority | Summary & Cross-Module Coupling |
|---|---|---|---|---|
| **DEF-01: Stop during final review completes & persists report** | `BUG-INT-001` | `QA-INT-006` | **Critical** | `FinalizeExecutor._finalize` omits `_check_entry()`, and `ExperimentRunner._execute` calls `result_recorder` before checking engine status — saving a report/review for a `STOPPED` experiment. |
| **DEF-02: Platform restart state & security suspension loss** | `BUG-INT-002` | `QA-INT-007` *(also `QA-STR-009`)* | **Critical** | `build_platform()` attaches SQLite repos as write-only sinks; `SimulationEngine`, `IncidentStore`, and `SuspensionRegistry` start empty on restart, breaking `/api/experiments`, `/api/dashboard`, `/api/incidents/{id}/resolve`, and active agent suspensions. |
| **DEF-03: `OutputValidationError` retry bypass in `StructuredAgent`** | `BUG-ANL-003` | `QA-ANL-008`, `QA-ANL-009` | **High** | **2 failures, 1 root cause:** When `response.value` is `None` (or non-model), `agents/base.py:86` raises `OutputValidationError`, which subclasses `AgentExecutionError` and is immediately re-raised at `agents/base.py:111-112` without retrying. Affects Coordinator, Analyst, Writer, and Reviewer. |
| **DEF-04: Non-atomic multi-table SQLite writes & `duration_ms` crash** | `BUG-STR-002`, `BUG-TEL-004` | `QA-STR-002`, `QA-TEL-007` | **High** | **2 failures sharing transaction root cause:** `Database` uses `isolation_level=None` (autocommit) with no transaction wrapper in `TelemetryPersistence.on_event` or `ReportRepository.record_result`. Combined with unguarded `int(duration_ms)` (`storage/repositories.py:164`), invalid `duration_ms` or any second-statement error leaves orphaned `telemetry_events` / `reports` rows. |
| **DEF-05: Nullable `POLICY_DECISION.decision` silently dropped from SQLite** | `BUG-TEL-002` | `QA-TEL-002` | **High** | `TelemetryEvent.decision` allows `None`, whereas `policy_decisions.decision` is `NOT NULL`; `TelemetryCollector.record()` swallows the resulting `IntegrityError`, dropping the row from `policy_decisions` while keeping it in memory, JSONL, and `telemetry_events`. |
| **DEF-06: Global `RepeatedDenialRule` suppression across experiments** | `BUG-INT-003` | `QA-INT-009` | **High** | `RepeatedDenialRule.dedup_key` omits `experiment_id` while `DetectionService._emitted_keys` is platform-wide, suppressing future `repeated-denial` detections whenever an `agent_id` spans multiple experiments. |
| **DEF-07: Concurrent `POST /start` double-start race** | `BUG-INT-006` | `QA-INT-015` | **High** | `start_experiment()` checks `CREATED` and schedules `asyncio.create_task()` before `engine.start_experiment()` transitions status, allowing concurrent `POST /start` calls to both return `200` and crash the second background task. |
| **DEF-08: Empty-evidence schema contradiction in `AnalysisResult`** | `BUG-ANL-001` | `QA-ANL-001` | **Medium** | `AnalysisResult.findings` enforces `min_length=1`, contradicting `AnalystAgent.analyze()` empty-bundle handling and `ANALYST_INSTRUCTIONS` ("Never invent evidence"). |
| **DEF-09: `RetrievalStatus.NOT_FOUND` dropped by `RetrievalBundle` & Analyst** | `BUG-ANL-002` | `QA-ANL-003` | **Medium** | `RetrievalBundle` exposes only `authorized_content` and `denials`; `AnalystAgent` mislabels `NOT_FOUND` documents as `"(no content was authorized for this experiment)"`. |
| **DEF-10: Duplicate `event_id` divergence across memory/JSONL vs. SQLite** | `BUG-TEL-001` | `QA-TEL-001` | **Medium** | `TelemetryCollector` and `AuditFileWriter` append duplicate `event_id`s, while `TelemetryPersistence` deduplicates via `INSERT OR IGNORE`. |
| **DEF-11: Re-entrant `RESPONSE` delivery order inversion** | `BUG-TEL-003` | `QA-TEL-003` | **Medium** | `composition.py:130-138` subscribes `DetectionService` before `TelemetryPersistence` and `AuditFileWriter`, persisting `RESPONSE` events before the triggering `POLICY_DECISION`. |
| **DEF-12: Duplicate `reports` / `reviews` rows per `experiment_id`** | `BUG-STR-001` | `QA-STR-001` | **Medium** | `reports` and `reviews` lack `UNIQUE(experiment_id)` and `ReportRepository.record_result()` generates fresh `rep-`/`rev-` UUIDs on every call. |
| **DEF-13: Missing `FOREIGN KEY` constraints despite `PRAGMA foreign_keys=ON`** | `BUG-STR-005` | `QA-STR-006` | **Medium** | `Database.__init__` executes `PRAGMA foreign_keys=ON`, but `SCHEMA_SQL` declares zero `FOREIGN KEY` clauses, allowing orphan child rows. |
| **DEF-14: `create_app(settings=...)` drops `settings` on `ExperimentRunner`** | `BUG-INT-004` | `QA-INT-011` | **Medium** | `create_app()` passes `settings` to `build_platform()` and `app.state.settings`, but omits `settings=settings` when instantiating `ExperimentRunner`. |
| **DEF-15: No `CRITICAL`-severity rule in `default_rules()`** | `BUG-INT-005` | `QA-INT-012` | **Medium** | `default_rules()` emits only `HIGH` and `MEDIUM`, making `ResponseController.stop_experiment` unreachable in default wiring *(requires requirement confirmation)*. |
| **DEF-16: `VALIDATION_FAILURE` missing `correlation_id` (+ unreached role tie-break)** | `BUG-TEL-005` | `QA-TEL-009` | **Medium** | `_record_validation_failure` (`agents/tools.py`) omits `correlation_id`. Part B (`latest_execution_per_role()` NULL-role / tie handling in `storage/repositories.py`) was not reached. |
| **DEF-17: Naive local timestamps & unvalidated incident status in storage** | `BUG-STR-003`, `BUG-STR-004` | `QA-STR-005` | **Low** | **2 minor defects in 1 test:** `ReportRepository` stores `datetime.now().isoformat()` instead of UTC (`BUG-STR-003`), and `SQLiteIncidentRepository.update_status()` accepts arbitrary unvalidated strings (`BUG-STR-004`). |
| **DEF-18: FastAPI shutdown never closes `platform.db`** | `BUG-STR-006` | `QA-STR-010` | **Low** | `create_app()` registers no FastAPI lifespan/shutdown handler to call `platform.db.close()`. |
| **DEF-19: `/api/incidents` sort-order mismatch (in-memory vs. SQLite)** | `BUG-INT-007` | `QA-INT-017` | **Low** | `get_incidents()` in-memory fallback returns oldest-first `collected[-limit:]` instead of newest-first like SQLite `ORDER BY created_at DESC`. |

---

## 2. Ownership Breakdown

Based on `README.md` and module `Owner:` docstrings:

### 2.1 Defects Rajanee Can Fix Independently
*(Touch only `storage/` and `telemetry/`, owned by Rajanee)*
- **DEF-04** (`BUG-STR-002`, `BUG-TEL-004`): `storage/database.py`, `storage/repositories.py`
- **DEF-05** (`BUG-TEL-002`): `storage/database.py`, `storage/repositories.py`
- **DEF-10** (`BUG-TEL-001`): `telemetry/collector.py`, `telemetry/audit_file.py`
- **DEF-12** (`BUG-STR-001`): `storage/database.py`, `storage/repositories.py`
- **DEF-13** (`BUG-STR-005`): `storage/database.py`
- **DEF-17** (`BUG-STR-003`, `BUG-STR-004`): `storage/repositories.py`
- **DEF-16 Part B** (`latest_execution_per_role()` NULL-role/tie fix): `storage/repositories.py`

### 2.2 Defects Requiring Aryan's Approval (Shared Agent Infrastructure)
*(Touch `agents/base.py` or `agents/schemas.py`, owned by Aryan)*
- **DEF-03** (`BUG-ANL-003`): `agents/base.py` (shared across Coordinator, Analyst, Writer, Reviewer)
- **DEF-08** (`BUG-ANL-001`): `agents/schemas.py` (`AnalysisResult.findings`) + `agents/analyst.py` / `agents/prompts.py`
- **DEF-09** (`BUG-ANL-002`): `agents/schemas.py` (`RetrievalBundle`) + `agents/analyst.py` (Rajanee)

### 2.3 Defects Owned by Other Teammates
- **Aryan:** **DEF-01** (`BUG-INT-001` — `orchestration/executors.py`, `orchestration/runner.py`)
- **Chanchal:** **DEF-06** (`BUG-INT-003` — `detection/rules.py`, `detection/service.py`), **DEF-15** (`BUG-INT-005` — `detection/rules.py`, pending requirement confirmation)
- **Varadraj:** **DEF-14** (`BUG-INT-004` — `backend/app.py`), **DEF-07** (`BUG-INT-006` — `backend/routes_experiments.py`, coordinate with Aryan if lock moves into `SimulationEngine`), **DEF-19** (`BUG-INT-007` — `backend/routes_monitoring.py`)
- **Rohan:** **DEF-16 Part A** (`BUG-TEL-005` — `agents/tools.py` `correlation_id` on `VALIDATION_FAILURE`)

### 2.4 Defects Requiring Joint / Cross-Owner Fixes
- **DEF-02** (`BUG-INT-002` — **Unassigned / Joint: Project Lead + Varadraj + Rajanee + Chanchal**): `composition.py` startup hydration + `backend/` routes + `storage/` repositories + `SuspensionRegistry` persistence.
- **DEF-11** (`BUG-TEL-003` — **Rajanee + Project Lead**): `composition.py:130-138` subscriber order (or deferred subscriber dispatch in `telemetry/collector.py`).
- **DEF-18** (`BUG-STR-006` — **Rajanee + Varadraj**): `backend/app.py` FastAPI lifespan closing `platform.db`.

---

## 3. Recommended Fix Sequence

| Order | Defect | Root Cause | Affected Files | Test IDs | Owner(s) | Dependencies | Suggested Fix Approach | Regression Tests to Run |
|---:|---|---|---|---|---|---|---|---|
| 1 | **DEF-04** (`BUG-STR-002`, `BUG-TEL-004`) | Autocommit SQLite (`isolation_level=None`) + unvalidated `int(duration_ms)` | `storage/database.py`, `storage/repositories.py` | `QA-STR-002`, `QA-TEL-007` | **Rajanee** | None | Add `with db.transaction():` (`BEGIN`/`COMMIT`/`ROLLBACK` under `_lock`); wrap `TelemetryPersistence.on_event` & `ReportRepository.record_result`; safely parse `duration_ms` (`None` on non-int / handle `"0"` explicitly). | `test_storage.py`, `test_storage_qa.py`, `test_telemetry_qa.py` |
| 2 | **DEF-05** (`BUG-TEL-002`) | `TelemetryEvent.decision` nullable vs. `policy_decisions.decision NOT NULL` + swallowed error | `storage/database.py`, `storage/repositories.py`, `telemetry/schemas.py` | `QA-TEL-002` | **Rajanee** | DEF-04 | Either relax `policy_decisions.decision` or normalize missing decision to `"UNKNOWN"` / reject invalid `POLICY_DECISION` at schema level so `telemetry_events` and `policy_decisions` cannot diverge. | `test_telemetry_qa.py`, `test_gateway.py`, `test_storage.py` |
| 3 | **DEF-10** (`BUG-TEL-001`) | Collector & JSONL append duplicates while SQLite ignores them | `telemetry/collector.py`, `telemetry/audit_file.py` | `QA-TEL-001` | **Rajanee** | None | Track seen `event_id`s in `TelemetryCollector` (reject/skip duplicates before appending and notifying subscribers) so memory, JSONL, and SQLite stay 1-to-1. | `test_telemetry_qa.py`, `test_detection.py`, `test_simulator.py` |
| 4 | **DEF-12, DEF-13, DEF-17** (`BUG-STR-001`, `003`, `004`, `005`) | Duplicate reports, missing FKs, naive timestamps, unvalidated incident status | `storage/database.py`, `storage/repositories.py` | `QA-STR-001`, `QA-STR-005`, `QA-STR-006` | **Rajanee** | DEF-04 | Add `UNIQUE(experiment_id)` / upsert in `reports` & `reviews`; add `FOREIGN KEY` clauses (keeping nullable `experiment_id` where platform-level events use `None`); use `utc_now().isoformat()`; validate `IncidentStatus(status)` in `update_status()`. *(Note: verify existing unit tests like `test_storage.py` create parent `experiments` before child rows if FK is strict on non-null `experiment_id`.)* | `test_storage.py`, `test_storage_qa.py`, `test_backend.py` |
| 5 | **DEF-11** (`BUG-TEL-003`) | `DetectionService` subscribed before `TelemetryPersistence` & `AuditFileWriter` | `composition.py` (or `telemetry/collector.py`) | `QA-TEL-003` | **Rajanee + Lead** | DEF-04 | Subscribe `TelemetryPersistence` and `AuditFileWriter` before `DetectionService` in `composition.py:130-138` (or queue re-entrant `record()` calls until the outer subscriber loop completes). | `test_telemetry_qa.py`, `test_detection.py`, `test_integration_security_qa.py` |
| 6 | **DEF-16** (`BUG-TEL-005`) | `_record_validation_failure` omits `correlation_id`; `latest_execution_per_role()` tie/NULL bug | `agents/tools.py`, `storage/repositories.py` | `QA-TEL-009` | **Rohan + Rajanee** | None | Pass `correlation_id` into `_record_validation_failure`; add `WHERE role IS NOT NULL` and deterministic `rowid` tie-breaker in `latest_execution_per_role()`. | `test_telemetry_qa.py`, `test_reader_agent.py`, `test_backend.py` |
| 7 | **DEF-03** (`BUG-ANL-003`) | `OutputValidationError` caught by `except AgentExecutionError: raise` without retry | `agents/base.py` | `QA-ANL-008`, `QA-ANL-009` | **Aryan** *(requested by Rajanee)* | None | Catch `OutputValidationError` before `AgentExecutionError` (or treat `response.value` mismatch identically to `ValidationError`) so bounded retries execute up to `agent_max_attempts`. | `test_analyst_qa.py`, `test_coordinator.py`, `test_agents_phase4.py` |
| 8 | **DEF-08, DEF-09** (`BUG-ANL-001`, `BUG-ANL-002`) | `AnalysisResult.findings` `min_length=1` vs. empty bundles; `NOT_FOUND` dropped | `agents/schemas.py`, `agents/analyst.py`, `agents/prompts.py` | `QA-ANL-001`, `QA-ANL-003` | **Aryan + Rajanee** | None | Allow `findings: list[Finding] = Field(default_factory=list, max_length=10)` when `evidence_gaps` is populated (or via model validator); expose `not_found` on `RetrievalBundle` and surface missing resource IDs in `AnalystAgent.analyze()`. | `test_analyst_qa.py`, `test_agents_phase4.py`, `test_schemas.py`, `test_workflow_integration.py` |
| 9 | **DEF-01** (`BUG-INT-001`) | Stop during final review completes workflow & saves report | `orchestration/executors.py`, `orchestration/runner.py` | `QA-INT-006` | **Aryan** | None | Call `self._bundle._check_entry(experiment_id)` in `FinalizeExecutor._finalize`; only invoke `self._result_recorder(result)` in `ExperimentRunner` when the final engine state is `COMPLETED` (not `STOPPED`). | `test_integration_security_qa.py`, `test_workflow_integration.py`, `test_backend.py` |
| 10 | **DEF-06** (`BUG-INT-003`) | `RepeatedDenialRule.dedup_key` omits `experiment_id` | `detection/rules.py` | `QA-INT-009` | **Chanchal** | None | Scope `dedup_key` to `f"{self.rule_id}:{experiment_id}:{agent_id}"` (keeping cross-experiment detection active). | `test_detection.py`, `test_integration_security_qa.py` |
| 11 | **DEF-07, DEF-14, DEF-18, DEF-19** (`BUG-INT-006`, `004`, `BUG-STR-006`, `BUG-INT-007`) | Double-start race, dropped `settings`, unclosed DB on shutdown, `/api/incidents` order | `backend/app.py`, `backend/routes_experiments.py`, `backend/routes_monitoring.py` | `QA-INT-015`, `QA-INT-011`, `QA-STR-010`, `QA-INT-017` | **Varadraj** *(+ Rajanee for lifespan DB close)* | None | Transition/lock `CREATED -> RUNNING` (or guard via engine lock) before `create_task`; pass `settings=settings` to `ExperimentRunner`; add FastAPI `lifespan` closing `platform.db`; reverse `collected[-limit:]` in `get_incidents()`. | `test_backend.py`, `test_integration_security_qa.py`, `test_storage_qa.py` |
| 12 | **DEF-02** (`BUG-INT-002`) | Platform restart loses experiments, dashboard state, incident resolve, and suspensions | `composition.py`, `storage/`, `backend/`, `simulator/engine.py`, `detection/response.py` | `QA-INT-007`, `QA-STR-009` | **Unassigned (Joint: Lead + Varadraj + Rajanee + Chanchal)** | DEF-04, DEF-13 | Hydrate `SimulationEngine`, `IncidentStore`, and persisted `SuspensionRegistry` from SQLite on `build_platform()` startup (or route API reads/updates directly through SQLite repositories + persist suspensions table). | `test_integration_security_qa.py`, `test_backend.py`, `test_storage_qa.py`, `test_simulator.py` |
| 13 | **DEF-15** (`BUG-INT-005`) | No `CRITICAL` rule in `default_rules()` | `detection/rules.py` | `QA-INT-012` | **Chanchal** *(pending team decision)* | Requirement sign-off | Confirm whether a default rule (e.g., severe threshold escalation) should emit `CRITICAL` or if `CRITICAL` is intentionally custom-only; update either `default_rules()` or test expectation accordingly. | `test_detection.py`, `test_integration_security_qa.py` |

---

## 4. Unresolved QA Items Requiring Follow-Up

1. **`QA-TEL-009` Part B (`latest_execution_per_role()` in `storage/repositories.py:202-213`):** Part B (`NULL` role group exclusion and deterministic same-timestamp tie-breaking) did not execute because Part A (`correlation_id` on `VALIDATION_FAILURE` in `agents/tools.py`) failed first. After `BUG-TEL-005` Part A is fixed (or by splitting into two tests during retest), Part B must still be executed and verified.
2. **`QA-INT-012` (`BUG-INT-005` — `CRITICAL` severity in `default_rules()`):** Parts A (custom `CRITICAL` rule auto-stops experiment) and B (`MAX_BUFFER_PER_EXPERIMENT = 2000` cap) passed, while Part C (`RiskSeverity.CRITICAL in {r.severity for r in default_rules()}`) failed. Team confirmation is required on whether `default_rules()` is *expected* to trigger `CRITICAL` automatically or whether `CRITICAL` is reserved for custom/operator-configured rules.
3. **`QA-STR-005` (`BUG-STR-004` — `update_status()` invalid status check in `storage/repositories.py:249-254`):** In `test_invalid_data_and_type_validation`, the naive timestamp assertion (`BUG-STR-003`) failed before reaching `with pytest.raises(ValueError): inc_repo.update_status("inc-bad-status", "not_a_valid_status")` (`BUG-STR-004`). Both fixes (`utc_now()` and `IncidentStatus` validation) must be verified once `BUG-STR-003` is resolved.
4. **`QA-INT-007` (`BUG-INT-002` — secondary restart assertions):** `test_platform_restart_persistence_and_api_continuity` failed on the first restart check (`GET /api/experiments/{exp_id}` returning `404`), before executing the subsequent assertions for `/api/experiments` total, `/api/dashboard` counts, `POST /api/incidents/{inc_id}/resolve`, and `SuspensionRegistry` survival. All five restart assertions must be re-verified together once `BUG-INT-002` is fixed.

---

## 5. First Defect Recommendation for Rajanee

**Start with DEF-04 (`BUG-STR-002` + `BUG-TEL-004` — SQLite Transaction Atomicity & `duration_ms` Validation in `storage/database.py` and `storage/repositories.py`).**

**Why this should be fixed first:**
1. **100% independent ownership:** Both `storage/database.py` and `storage/repositories.py` are owned by Rajanee, requiring zero edits to shared `agents/base.py`, `agents/schemas.py`, or `composition.py`.
2. **Fixes two High-priority failures together:** Wrapping multi-table writes (`TelemetryPersistence.on_event` and `ReportRepository.record_result`) in an explicit `db.transaction()` context manager and safely parsing `duration_ms` immediately resolves `QA-STR-002` and `QA-TEL-007`.
3. **Prerequisite for all other storage & telemetry fixes:** Adding `FOREIGN KEY` constraints (`BUG-STR-005`), enforcing single report/review per experiment (`BUG-STR-001`), fixing `policy_decisions` `NOT NULL` behavior (`BUG-TEL-002`), and supporting restart hydration (`BUG-INT-002`) all depend on SQLite writes being atomic first so partial failures cannot corrupt database state.
