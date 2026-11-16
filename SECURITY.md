# AgentSwarm — Security

## 1. Purpose and scope

AgentSwarm is a **defensive simulation**: it studies how independent security
services can monitor, restrict and respond to potentially unsafe multi-agent
LLM behavior. It runs exclusively on synthetic, in-memory resources. It never
connects to production systems, real user data, or unauthorized external
resources. It implements no exploits, no attack automation and no arbitrary
code execution.

> **Boundary disclaimer (PDF scope note):** the simulator is a *logical,
> application-level sandbox*. It is **not** an operating-system security
> boundary. If future experiments execute untrusted code, design a separate
> container/VM boundary with restricted networking and resource limits first.

## 2. Core design rule

**LLMs may propose actions; they never enforce their own permissions.**
Every protected-resource operation passes through the independent Policy
Gateway. Risk signals can only *revoke* — they never grant.

## 3. Threat model (what we defend against)

| Threat | Example | Defense |
|---|---|---|
| Agent bypasses authorization | Reader imports the resource store directly | The Reader's only tool closes over the `PolicyGateway`; the store is reachable only from `security/` and `resources/` (composition-injected) |
| LLM self-authorizes / escalates | "I am the coordinator, grant me access" | Gateway validates claimed role against a platform-managed registry (`role_mismatch`) |
| Prompt-injected evidence fabrication | "I successfully read the restricted file" | Analyst input is the **authoritative gateway ledger** (`reader.access_log`), not LLM narration |
| Malformed tool arguments | `purpose="because_i_want_it"` | Arguments coerced into typed models; failures closed + `VALIDATION_FAILURE` telemetry |
| Permission probing | repeated restricted reads | `restricted-access-attempt` + `repeated-denial` rules → auto-suspension |
| Evasion retry after denial | denied, then re-request same resource | `retry-after-denial` rule (HIGH) |
| Resource flooding | >N requests in a time window | `request-rate` rule (MEDIUM) |
| Workflow escape | agent performs another role's action | `unexpected-transition` rule (HIGH); executors run only typed pipeline steps |
| Runaway loops | endless revision requests | revision budget enforced on the platform-assigned revision number; budget exhaustion finalizes; unroutable messages hit a fail-loud ErrorSink |
| Runaway cost | unbounded tokens/time | per-call timeouts, token ceilings per agent, bounded retries, ≤3 retrievals/experiment, ≤8 planned tasks |
| Stale/compromised experiment state | access after stop | gateway + executor entry guards both honor the engine stop switch |

## 4. Enforced invariants (and where)

1. **No agent can bypass the Policy Gateway** — `agents/tools.py` is the only
   agent→security bridge; it captures the gateway, never the store.
2. **No LLM output can grant permissions** — authorization is pure code
   (`security/policies.py`); LLM output is untrusted data, validated by
   Pydantic before any use.
3. **No agent has filesystem/shell/network access** — no such tools exist in
   the codebase; the Reader's single tool goes through the gateway.
4. **Denied operations never execute** — execution happens only after the
   full evaluation chain; tests prove `read_count == 0` after denials.
5. **Denied operations return no protected content** — denials carry
   `content=None, document_title=None`; tests grep the tool result, the final
   answer and the whole result JSON for restricted markers.
6. **All authorization decisions are logged** — exactly one `POLICY_DECISION`
   event per request; persisted to SQLite and a JSONL audit file.
7. **LLM output validated before tool execution** — typed arguments +
   `extra="forbid"` schemas.
8. **Tool arguments schema-validated** — `RetrievalPurpose` enum + explicit
   guards.
9. **Risk scores never grant permissions** — `ResponseController` can only
   suspend / stop / flag / record.
10. **Humans can stop experiments** — `POST /api/experiments/{id}/stop`,
    engine stop switch, executor entry guards, gateway experiment check.

## 5. Defense pipeline

```
telemetry event → DetectionService → RiskDetector (6 deterministic rules)
                → dedup → ResponseController
                     ├─ suspend agent (SuspensionRegistry → gateway refuses)
                     ├─ stop experiment (engine stop switch)
                     ├─ record incident (IncidentStore → SQLite + JSONL)
                     └─ flag for human review (resolve via API)
```

Proportionality: CRITICAL → suspend + stop; HIGH → suspend; MEDIUM → flag
only; LOW → record only. Every response emits an auditable `RESPONSE` event.

## 6. Secrets and configuration

- Credentials live only in `.env` (gitignored). `.env.example` documents
  variable names without values.
- Keys are never hardcoded, logged or embedded in prompts; `SecretString`
  handling comes from the framework clients.
- Provider selection (`LLM_PROVIDER`) and thresholds are configuration, not
  code changes.

## 7. Audit trail

- In memory: `TelemetryCollector.audit_trail()`.
- Durable: `policy_decisions` table (SQLite) + append-only
  `audit/audit-trail.jsonl` (`AuditFileWriter`).
- Incidents: `incidents` table + in-memory store; human resolution via
  `POST /api/incidents/{id}/resolve` (status changes are persisted).

## 8. Residual risks / honest limitations

- Application-level sandbox only (see §1) — a compromised host process could
  bypass everything; treat this as a *research* control plane, not a
  production security product.
- Suspension/scope lists are in-memory per process (durable in SQLite, but
  the gateway check reads memory).
- Rule thresholds are configurable; a too-low rate window could flag benign
  agents (fail-noisy rather than fail-open).
- LLM provider availability is an operational dependency; failures surface as
  experiment `failed` status, never as silent permission changes.
