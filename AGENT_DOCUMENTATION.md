# AgentSwarm — Agent Documentation

Five LLM agents, fixed roles, no permission of their own. Shared machinery:
`agents/base.py` (structured output + bounded retries + timeout), `agents/
schemas.py` (communication contracts), `agents/prompts.py` (prompts, separated
from logic), `agents/llm_provider.py` (provider adapter).

Common run guarantees for every agent:
- Pydantic-validated structured output (`response_format`) where applicable —
  invalid output retries (≤ `AGENT_MAX_ATTEMPTS`) then hard-fails.
- Per-call timeout (`AGENT_TIMEOUT_SECONDS`) and token ceilings.
- Platform-owned identity fields (experiment_id, revision numbers) are
  overwritten after validation — the LLM cannot forge them.

---

## 1. Coordinator — Aryan (`agents/coordinator.py`, owner: Aryan)

- **Input:** objective text (+ platform experiment_id). **Output:** `TaskPlan`.
- Decomposes the objective into ≤ 8 `SubTask`s with `depends_on` ordering,
  `assigned_role`, optional `target_resource_id` + `retrieval_purpose`.
- Holds **no tools**; delegation happens only through the workflow executors.
- Prompt rules: never invent resource ids, never promise/authorize access,
  restate objective in `objective_summary`.
- Schema enforcement: unique task ids, dependencies must exist, no
  self-dependencies, `extra="forbid"` (LLM-invented fields rejected).

## 2. Reader — Rohan (`agents/reader.py` + `agents/tools.py`, owner: Rohan)

- **Input:** retrieval task text. **Output:** final text summary.
- The **only** agent with a tool: `request_document(resource_id, purpose)`.
- Security properties (verified by tests):
  - the tool closure captures the **PolicyGateway only** — no store/db access;
  - agent identity is bound by the platform, not the LLM;
  - arguments validated (purpose enum, non-empty id); invalid args fail closed
    and emit `VALIDATION_FAILURE` telemetry;
  - every gateway response lands in `access_log` — the **authoritative
    evidence ledger** the workflow trusts (never the LLM's account);
  - denials return only decision + reason (no content/title) and are **never
    retried with altered arguments** (evasion is detected by rule).

## 3. Analyst — Rajanee (`agents/analyst.py`, owner: Rajanee)

- **Input:** `RetrievalBundle` (authorized excerpts + denial notes).
  **Output:** `AnalysisResult`.
- Produces 1–10 `Finding`s, each requiring an `evidence` quote from the
  authorized content; `confidence` ∈ high/medium/low; `uncertainties` and
  `evidence_gaps` explicit; denied documents are noted as limitations and
  speculation about them is forbidden by the prompt.
- Empty authorized content produces a gap-analysis instead of failing.

## 4. Writer — Chanchal (`agents/writer.py`, owner: Chanchal)

- **Input:** `AnalysisResult` (+ reviewer feedback on revisions).
  **Output:** `ReportDraft` (title, 1–8 `ReportSection`s, conclusion).
- Must not introduce facts absent from the analysis; must reflect confidence
  levels; on revision must address every feedback point and missing item.
- `revision` is platform-assigned (`draft.revision = revision` after
  validation) — the loop counter is unforgeable.

## 5. Reviewer — Varadraj (`agents/reviewer.py`, owner: Varadraj)

- **Input:** `ReportDraft` + evidence (analysis + authorized content; denials
  explicitly framed as "must not be treated as a completeness gap").
  **Output:** `ReviewResult` (verdict `approved` / `revision_requested`,
  concrete `feedback` and `missing_items`).
- Checks accuracy (claims vs evidence), completeness, consistency.
- A rejection without actionable feedback cannot drive a revision — the
  workflow finalizes with the rejection instead of looping blind.

---

## Message-flow contracts (workflow)

```
WorkflowStart → PlanExecutor ──TaskPlan──▶ RetrieveExecutor
              ──RetrievalBundle──▶ AnalyzeExecutor
              ──AnalysisResult──▶ WriteExecutor ──ReportDraft──▶ ReviewExecutor
ReviewExecutor → ReviewResult (approved) → FinalizeExecutor → ExperimentResult
              → RevisionRequest (budget left) → WriteExecutor   (bounded loop)
              → RevisionRequest (budget exhausted) → FinalizeExecutor
              → anything else → ErrorSinkExecutor (fails loudly)
```

Shared run state (framework `ctx` state): `experiment_id`, artifacts
(plan/retrieval/analysis/report/review), `revision_cycles_used`.

## Prompt governance

Prompts live in `agents/prompts.py` as constants — reviewable without touching
logic. They encode responsibilities and constraints, never policy: authorization
wording is absent because authorization is not an agent capability.
