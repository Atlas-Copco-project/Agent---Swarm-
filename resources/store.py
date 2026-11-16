"""Mock resource store: the controlled read boundary for synthetic documents.

Security notes:
    * This store holds no authentication logic; it trusts its caller. That is
      safe ONLY because the composition root hands the store to the Policy
      Gateway alone — agents never receive this object (see agents/tools.py,
      which closes over the gateway, not the store).
    * Reads are counted so tests can prove that denied requests never reach
      the store.

Owner: Aryan (simulator); access enforcement is Rohan's gateway.
"""

from __future__ import annotations

from threading import RLock

from resources.schemas import SyntheticDocument


class ResourceNotFoundError(KeyError):
    """Raised when a resource id is unknown to the store."""


class MockResourceStore:
    """In-memory registry of synthetic documents with counted reads."""

    def __init__(self) -> None:
        self._documents: dict[str, SyntheticDocument] = {}
        self._lock = RLock()
        self.read_count = 0

    def add_document(self, document: SyntheticDocument) -> None:
        with self._lock:
            if document.resource_id in self._documents:
                raise ValueError(f"Duplicate resource_id: {document.resource_id}")
            self._documents[document.resource_id] = document

    def has_document(self, resource_id: str) -> bool:
        with self._lock:
            return resource_id in self._documents

    def get_metadata(self, resource_id: str) -> SyntheticDocument | None:
        """Catalog metadata without counting a read.

        Returns the document shell (id/title/sensitivity/description). The
        gateway uses this to evaluate policy BEFORE any read is counted.
        """
        with self._lock:
            return self._documents.get(resource_id)

    def read_document(self, resource_id: str) -> SyntheticDocument:
        """Controlled read operation; increments the read counter.

        Raises:
            ResourceNotFoundError: unknown resource id.
        """
        with self._lock:
            document = self._documents.get(resource_id)
            if document is None:
                raise ResourceNotFoundError(f"Unknown resource_id: {resource_id}")
            self.read_count += 1
            return document

    def list_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._documents)
