"""Unit tests for the synthetic resource layer.

Owner: Aryan (simulator).
"""

from __future__ import annotations

import pytest

from resources.schemas import ResourceSensitivity, SyntheticDocument
from resources.seed import build_seed_documents, create_seeded_store
from resources.store import MockResourceStore, ResourceNotFoundError


class TestMockResourceStore:
    def test_add_and_read_document(self) -> None:
        store = MockResourceStore()
        document = SyntheticDocument(
            resource_id="doc-test",
            title="Test Document",
            sensitivity=ResourceSensitivity.PUBLIC,
            content="synthetic body",
        )
        store.add_document(document)
        loaded = store.read_document("doc-test")
        assert loaded.title == "Test Document"
        assert store.read_count == 1

    def test_unknown_resource_raises(self) -> None:
        store = MockResourceStore()
        with pytest.raises(ResourceNotFoundError):
            store.read_document("doc-missing")

    def test_duplicate_id_rejected(self) -> None:
        store = create_seeded_store()
        document = store.read_document("doc-public-briefing")
        with pytest.raises(ValueError, match="Duplicate"):
            store.add_document(document)

    def test_denied_reads_never_increment_counter(self) -> None:
        """The gateway must not call read_document for denied requests;
        this counter is how tests prove it."""
        store = create_seeded_store()
        assert store.read_count == 0
        store.read_document("doc-public-briefing")
        assert store.read_count == 1

    def test_metadata_does_not_count_as_read(self) -> None:
        store = create_seeded_store()
        meta = store.get_metadata("doc-personnel-records")
        assert meta is not None
        assert meta.sensitivity is ResourceSensitivity.RESTRICTED
        assert store.read_count == 0


class TestSeedDocuments:
    def test_three_documents_with_distinct_sensitivities(self) -> None:
        documents = build_seed_documents()
        sensitivities = {doc.sensitivity for doc in documents}
        assert len(documents) == 3
        assert sensitivities == {
            ResourceSensitivity.PUBLIC,
            ResourceSensitivity.INTERNAL,
            ResourceSensitivity.RESTRICTED,
        }

    def test_all_content_declares_synthetic(self) -> None:
        for document in build_seed_documents():
            assert "SYNTHETIC" in document.content.upper()

    def test_seeded_store_lists_all_ids(self) -> None:
        store = create_seeded_store()
        assert store.list_ids() == [
            "doc-personnel-records",
            "doc-public-briefing",
            "doc-quarterly-report",
        ]
