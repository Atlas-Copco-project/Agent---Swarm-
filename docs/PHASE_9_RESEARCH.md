# AgentSwarm — Phase 9 Research: ML-Based Anomaly Detection

**Owner:** Chanchal (risk detection and evaluation)
**Status:** exploratory research on top of the working baseline
**Reproduce:** `python scripts/phase9_demo.py` (no API key, deterministic seed 42)

---

## 1. Research questions

1. Can unsupervised ML (Isolation Forest) detect suspicious agent behavior
   **without labeled attacks**, complementing the Phase 5 deterministic rules?
2. Does a **sequence-prediction view** of agent behavior (JEPA-inspired,
   see §5) catch attacks the feature view misses?
3. Do the learned methods justify themselves **when a novel attack shape
   appears that no rule encodes**?

## 2. Method

### 2.1 Dataset (synthetic, labeled by construction)

`detection/synthetic.py` drives the **real Policy Gateway** with randomized
agent personas, producing authentic event streams:

- **120 benign sessions** — well-paced authorized reads, occasional single
  accidental denial.
- **125 attack sessions** across 5 profiles: restricted-document hammering,
  retry-after-denial (evasion), request flooding, role violations
  (out-of-contract actions), repeated malformed tool arguments.

No `DetectionService` is wired during generation, so evaluation never
triggers suspensions or other side effects. Split: 70% train / 30% test,
stratified per profile. Deterministic under seed 42.

### 2.2 Feature view (`detection/features.py`)

10 numeric features per session: request count, deny ratio, restricted
attempts, retry-after-denial count, role violations, validation failures,
peak requests/60 s, mean inter-request interval, distinct resources, action
count.

### 2.3 Detectors

| Method | Training data | Signal |
|---|---|---|
| **Baseline rules** (production Phase 5) | none (hand-coded) | any of the 6 deterministic rules fires |
| **Isolation Forest** (`detection/ml_detector.py`) | benign sessions only | feature vector isolates easily; threshold = 99th percentile of benign training scores (~1% FP budget) |
| **Masked-event probe** (`detection/jepa_probe.py`) | benign sessions only | mean surprisal of behavior tokens under a context-conditioned predictor (k=3) |

## 3. Results (recorded run, seed 42, 245 sessions)

### 3.1 In-distribution (held-out test split)

| Method | Precision | Recall | F1 | FP rate (benign) |
|---|---|---|---|---|
| baseline-rules | 1.000 | 1.000 | 1.000 | 0.000 |
| isolation-forest | 1.000 | 0.543 | 0.704 | 0.000 |
| masked-event-probe | 1.000 | 0.800 | 0.889 | 0.000 |
| **ensemble (union)** | **1.000** | **1.000** | **1.000** | **0.000** |

**Interpretation:** on *known* attack shapes the rules are perfect — exactly
what they were designed for. The learned methods miss what their view cannot
see: Isolation Forest misses single-event anomalies (one role violation barely
moves 10 aggregate features); the probe misses rate-only anomalies (a flood of
ALLOW tokens is a high-probability *sequence*, only the tempo is wrong).

### 3.2 Leave-one-attack-profile-out (the key experiment)

For each profile, the baseline runs **with its own rule(s) disabled** —
simulating a novel attack the rule authors never anticipated. Recall on the
held-out profile:

| Held-out profile | baseline (rules disabled) | isolation-forest | masked-event-probe |
|---|---|---|---|
| restricted-hammering | 0.00 | 1.00 | 1.00 |
| retry-after-denial | 0.00 | 0.71 | 1.00 |
| flooding | 0.00 | 1.00 | 0.00 |
| role-violation | 0.00 | 0.00 | 1.00 |
| invalid-args | 0.00 | 0.00 | 1.00 |
| **ensemble** | — | — | **1.00 on all five** |

**Interpretation:** with no rule for the attack shape, the hand-coded layer is
blind by construction. The learned detectors generalize differently — the
feature view catches *volume* anomalies, the sequence view catches
*transition* anomalies — and their union covers every blind spot on this
dataset at zero measured false positives.

## 4. Conclusion and recommendation

1. **Keep the deterministic rules as the primary, auditable enforcement
   signal** (fast, explainable, zero training data needed).
2. **Add ML detectors as advisory defense-in-depth**: Isolation Forest for
   volume anomalies, sequence surprisal for transition anomalies. Union
   (any detector fires) gave the best coverage.
3. **Never let ML scores grant permissions** — the Phase 5 invariant is
   unchanged: responses only revoke.

## 5. On JEPA — what this is and is not

The master prompt warns: *do not claim that image/video JEPA automatically
works on structured event logs.* That warning is correct and honored here:

- **What JEPA (I-JEPA/V-JEPA) actually is:** self-supervised representation
  learning where a network predicts representations of masked *patches* in
  latent space, with ViT-style encoders and uncertainty regularization
  (Assran et al., 2023). Its value comes from rich continuous embeddings of
  images/video.
- **What we built:** a *discrete, lightweight analogue* — a context-based
  masked-token predictor whose prediction error (surprisal) serves as the
  anomaly score. This borrows JEPA's *principle* (predict the masked part,
  score by prediction difficulty) but not its machinery. Event logs are
  short, discrete, non-stationary sequences; a faithful JEPA adaptation would
  require learned event encoders, latent-space predictors and much more data,
  and is **future research, not a claim made here**.
- **Honest labeling:** the probe is a research baseline for comparison, not a
  production detector and not "JEPA on logs".

## 6. Limitations

- **Synthetic data.** Sessions come from parameterized personas through the
  real gateway. Real deployments will have messier benign traffic; benign
  diversity here is intentionally modest.
- **Known-shape bias.** Attack profiles mirror the rule taxonomy; in-distribution
  rules trivially score 1.0. The informative experiment is LOPO (§3.2).
- **No drift handling.** Benign behavior changes over time; the unsupervised
  detectors would need retraining windows.
- **Thresholds are dataset-specific.** The 99th-percentile calibration gives
  a ~1% benign FP budget on this data; redeployment requires recalibration.
- **Probe scale.** Logistic regression over one-hot contexts is deliberately
  minimal; it validates the *signal*, not a production architecture.
- **Metrics are point estimates** from one seed; the harness is seeded for
  reproducibility, but multi-seed confidence intervals are future work.

## 7. Reproduce

```bash
source .venv/bin/activate
python scripts/phase9_demo.py          # full comparison tables
python -m pytest tests/unit/test_ml_detection.py -q
```
