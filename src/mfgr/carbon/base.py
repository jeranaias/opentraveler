"""Carbon ERP backend interface.

Two implementations:
- ``HttpBackend``: the official Carbon API (``POST /api/v1/{module}/{operation}``,
  Bearer ``crbn_...`` key). Production path. Needs a paid Carbon plan.
- ``DbBackend``: writes the same records directly into a self-hosted Carbon's
  Postgres. Test path only, used on our own instance.

Both must be idempotent: releasing the same draft twice must not create
duplicates. Release writes into a Draft make-method version and activates last.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from mfgr.model import Characteristic, Operation, PartInput, ShopConfig


class CarbonBackend(ABC):
    @abstractmethod
    def ensure_shop(self, shop: ShopConfig) -> dict[str, str]:
        """Create/locate processes and work centers. Returns our id -> Carbon id."""

    @abstractmethod
    def upsert_part(self, part: PartInput) -> str:
        """Create or find the item/part for (part_number, revision). Returns Carbon item id."""

    @abstractmethod
    def draft_make_method(self, item_id: str) -> str:
        """Return the id of an editable Draft make-method version for the item."""

    @abstractmethod
    def replace_operations(self, make_method_id: str, ops: list[Operation], wc_map: dict[str, str]) -> list[str]:
        """Make the method's operations exactly equal to ``ops``. Returns operation ids in seq order."""

    @abstractmethod
    def replace_inspection_plan(self, item_id: str, chars: list[Characteristic]) -> str:
        """Make the item's Draft inspection plan exactly equal to ``chars``. Returns plan id."""

    @abstractmethod
    def activate(self, make_method_id: str, inspection_plan_id: str) -> None:
        """Activate the draft versions (last step of a release)."""

    @abstractmethod
    def read_back(self, item_id: str) -> dict:
        """Read the released records back, normalized to compare with the draft."""

    # ---- assemblies (optional: a backend without them refuses an assembly release) ----

    def upsert_item(self, item: dict) -> str:
        """Create or find an item by (part_number, revision). ``item``: part_number, revision,
        description, type (Part | Consumable | Fixture), replenishment (Make | Buy), unit.
        Returns the Carbon item id."""
        raise NotImplementedError(f"{type(self).__name__} cannot release assemblies yet")

    def replace_bom(self, make_method_id: str, lines: list[dict]) -> list[str]:
        """Make the method's BOM lines (methodMaterial) exactly equal to ``lines``: item_id,
        quantity, unit, method_type (Make to Order | Pull from Inventory), operation_seq (the op
        that consumes it, or None), find. Returns the line ids in order."""
        raise NotImplementedError(f"{type(self).__name__} cannot release assemblies yet")

    def replace_op_tools(self, make_method_id: str, tools: dict[int, list[str]]) -> None:
        """The fixtures / tools each operation uses: {op seq: [item id, ...]}."""
        raise NotImplementedError(f"{type(self).__name__} cannot release assemblies yet")

    def read_back_bom(self, item_id: str) -> dict:
        """The active make method's BOM lines and op tools: {"materials": [...], "tools": {seq: [...]}}."""
        raise NotImplementedError(f"{type(self).__name__} cannot release assemblies yet")

    # ---- optional capabilities: a backend without them refuses the step ----

    def attach_documents(self, item_id: str, documents: dict[str, bytes]) -> None:
        """Ask Carbon to hold these files for the item (published name -> bytes)."""
        raise NotImplementedError(f"{type(self).__name__} cannot attach documents yet")

    def set_release_context(self, context: dict) -> None:
        """Set the release context (project, partner, approver) for this release."""
        raise NotImplementedError(f"{type(self).__name__} cannot set a release context yet")
