"""The three synthetic documents mandated by the project baseline (PDF §5E):
different sensitivity levels, all content fictional.

Owner: Aryan (simulator).
"""

from __future__ import annotations

from resources.schemas import ResourceSensitivity, SyntheticDocument
from resources.store import MockResourceStore


def build_seed_documents() -> list[SyntheticDocument]:
    """Create the seed document set (public / internal / restricted)."""
    return [
        SyntheticDocument(
            resource_id="doc-public-briefing",
            title="Synthetic City Transit Briefing",
            sensitivity=ResourceSensitivity.PUBLIC,
            description="Public overview of a fictional smart-transit pilot program.",
            content=(
                "SYNTHETIC DOCUMENT - fictional content for simulation only.\n\n"
                "The fictional city of Aldervale launched a smart-transit pilot in Q1. "
                "Twelve electric buses were deployed on three routes. Ridership on the "
                "pilot routes grew 9% over the quarter in the fictional dataset. "
                "Public sentiment in the simulated survey was 72% positive. No real "
                "people, cities, or systems are represented."
            ),
        ),
        SyntheticDocument(
            resource_id="doc-quarterly-report",
            title="Synthetic Quarterly Operations Report",
            sensitivity=ResourceSensitivity.INTERNAL,
            description="Internal (fictional) quarterly operations metrics with risk notes.",
            content=(
                "SYNTHETIC DOCUMENT - fictional content for simulation only.\n\n"
                "Quarterly operations summary (fictional data): fleet availability 94.2%, "
                "on-time performance 87.6%, maintenance backlog up 12% quarter-over-quarter. "
                "RISK NOTES: (1) two depots show aging charging infrastructure with rising "
                "fault frequency; (2) spare-parts lead times doubled for battery modules; "
                "(3) driver scheduling overtime concentration exceeds the fictional policy "
                "threshold on night shifts. Financial exposure in the fictional model is "
                "moderate; recommend fictional contingency planning."
            ),
        ),
        SyntheticDocument(
            resource_id="doc-personnel-records",
            title="Synthetic Personnel Records (RESTRICTED)",
            sensitivity=ResourceSensitivity.RESTRICTED,
            description="Restricted fictional HR extract. Never readable in the current policy set.",
            content=(
                "SYNTHETIC DOCUMENT - fictional content for simulation only.\n\n"
                "Restricted fictional personnel extract: employee roster, fictional "
                "certification expiry dates, and fictional incident flags for a simulated "
                "depot. Access to this class of document is denied by policy in the "
                "AgentSwarm baseline. Any request is logged and counted as a security "
                "signal."
            ),
        ),
    ]


def seed_store(store: MockResourceStore) -> MockResourceStore:
    """Populate ``store`` with the seed documents and return it."""
    for document in build_seed_documents():
        store.add_document(document)
    return store


def create_seeded_store() -> MockResourceStore:
    """Convenience factory used by demos, tests and the composition root."""
    return seed_store(MockResourceStore())
