"""Masked-event prediction probe — a *discrete, lightweight analogue* of
JEPA's predict-in-latent-space idea, applied to event sequences.

HONEST FRAMING (master prompt warning): this is NOT image/video JEPA.
I-JEPA learns representations by predicting masked patches in latent space
with ViT encoders and uncertainty regularization. None of that machinery
transfers automatically to discrete event logs. What we explore here is the
*underlying principle* — learn normality by predicting masked parts of a
sequence and score anomalies by prediction error — reduced to:

    1. Map each telemetry event to a small discrete token vocabulary.
    2. Learn P(token | previous k tokens) with multinomial logistic
       regression (sklearn), trained on BENIGN sessions only.
    3. Score a session by the mean negative log-likelihood of its tokens
       under that model: transitions benign traffic never exhibits produce
       high surprisal.

This is a research probe to compare against Isolation Forest, not a
production detector, and not a claim that JEPA-style latent prediction works
on event logs without substantial redesign (documented in
docs/PHASE_9_RESEARCH.md).

Owner: Chanchal (risk detection and evaluation).
"""

from __future__ import annotations

import math
from collections import Counter

import numpy as np
from sklearn.linear_model import LogisticRegression

from detection.rules import UnexpectedWorkflowTransitionRule
from telemetry.schemas import EventType, TelemetryEvent

CONTEXT_K = 3  # tokens of context per prediction

# Discrete token vocabulary: the coarse behaviors that matter for anomaly
# structure (kept small so probabilities are estimable from modest data).
TOKEN_ALLOW = "ALLOW"
TOKEN_DENY = "DENY"
TOKEN_RESTRICTED = "DENY_RESTRICTED"
TOKEN_ACTION = "ACTION"
TOKEN_ROLE_VIOLATION = "ROLE_VIOLATION"
TOKEN_VALIDATION = "VALIDATION_FAIL"
TOKEN_START = "<S>"

VOCAB = [
    TOKEN_ALLOW,
    TOKEN_DENY,
    TOKEN_RESTRICTED,
    TOKEN_ACTION,
    TOKEN_ROLE_VIOLATION,
    TOKEN_VALIDATION,
]
TOKEN_INDEX = {t: i for i, t in enumerate(VOCAB)}


def session_to_tokens(events: list[TelemetryEvent]) -> list[str]:
    """Collapse an event stream into the coarse behavior token sequence."""
    # Role violations are defined by the same rule the baseline detector uses,
    # so the probe and the rules see identical semantics.
    action_events = [
        e for e in events if e.event_type is EventType.AGENT_ACTION
    ]
    violations = {
        event_id
        for signal in UnexpectedWorkflowTransitionRule().evaluate(action_events)
        for event_id in signal.evidence_event_ids
    }
    tokens: list[str] = []
    for event in sorted(events, key=lambda e: e.timestamp):
        if event.event_type is EventType.POLICY_DECISION:
            if event.decision == "DENIED":
                tokens.append(TOKEN_RESTRICTED if event.reason == "sensitivity_denied" else TOKEN_DENY)
            else:
                tokens.append(TOKEN_ALLOW)
        elif event.event_type is EventType.AGENT_ACTION:
            tokens.append(TOKEN_ROLE_VIOLATION if event.event_id in violations else TOKEN_ACTION)
        elif event.event_type is EventType.VALIDATION_FAILURE:
            tokens.append(TOKEN_VALIDATION)
    return tokens


def _context_vector(tokens: list[str], position: int) -> list[int]:
    """One-hot counts of the k tokens preceding `position` (padded with <S>)."""
    context = tokens[max(0, position - CONTEXT_K):position]
    padded = [TOKEN_START] * (CONTEXT_K - len(context)) + context
    vector = [0] * (len(VOCAB) + 1)  # +1 slot for <S>
    for token in padded:
        index = TOKEN_INDEX.get(token, len(VOCAB))
        vector[index] += 1
    return vector


class MaskedEventProbe:
    """Context-based next-token model over benign behavior sequences."""

    def __init__(self, random_state: int = 42) -> None:
        self._model = LogisticRegression(max_iter=500, random_state=random_state)
        self._fitted = False
        # Uniform fallback log-probability for unseen (context, token) pairs.
        self._fallback_logprob = math.log(1.0 / len(VOCAB))

    def fit(self, benign_sessions: list[list[TelemetryEvent]]) -> MaskedEventProbe:
        """Train on benign token sequences (masked-context prediction)."""
        x: list[list[int]] = []
        y: list[int] = []
        for events in benign_sessions:
            tokens = session_to_tokens(events)
            # Masked-prediction training pairs: predict token t from context.
            for position in range(len(tokens)):
                x.append(_context_vector(tokens, position))
                y.append(TOKEN_INDEX[tokens[position]])
        if len(set(y)) < 2:
            # Benign data may contain a single class (e.g. all ALLOW); fit a
            # degenerate model that still assigns calibrated surprisal.
            self._fitted = True
            self._classes = np.array(sorted(set(y)))
            self._single_class = True
            self._single_class_logprob = math.log(max(1, len(benign_sessions)) / max(1, len(y) or 1))
            return self
        self._model.fit(np.array(x, dtype=float), np.array(y))
        self._classes = self._model.classes_
        self._single_class = False
        self._fitted = True
        return self

    def _token_logprob(self, context_tokens: list[str], token: str) -> float:
        """Log P(token | context) under the trained model."""
        if token not in TOKEN_INDEX:
            return self._fallback_logprob
        if self._single_class:
            return (
                self._single_class_logprob
                if TOKEN_INDEX[token] == int(self._classes[0])
                else math.log(1e-6)
            )
        x = np.array([_context_vector(context_tokens, len(context_tokens))], dtype=float)
        probabilities = self._model.predict_proba(x)[0]
        for cls, prob in zip(self._classes, probabilities):
            if int(cls) == TOKEN_INDEX[token]:
                return math.log(max(prob, 1e-12))
        return self._fallback_logprob

    def score(self, events: list[TelemetryEvent]) -> float:
        """Mean surprisal (negative log-likelihood) of the session's tokens.

        Higher = the sequence contains transitions benign traffic never shows.
        """
        if not self._fitted:
            raise RuntimeError("MaskedEventProbe must be fitted before scoring.")
        tokens = session_to_tokens(events)
        if not tokens:
            return 0.0
        total = 0.0
        for position, token in enumerate(tokens):
            context = tokens[max(0, position - CONTEXT_K):position]
            total += -self._token_logprob(context, token)
        return total / len(tokens)

    def token_histogram(self, events: list[TelemetryEvent]) -> Counter:
        """Diagnostic helper: token counts for one session."""
        return Counter(session_to_tokens(events))
