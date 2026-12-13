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

import math
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from typing import Any, Literal, Self, TypedDict

from pydantic import BaseModel, ConfigDict, Field, field_validator

from mfgr.model import Characteristic, Operation, PartInput, ShopConfig

ITEM_TYPES: tuple[str, ...] = ("Part", "Consumable", "Fixture")
REPLENISHMENT_MODES: tuple[str, ...] = ("Make", "Buy")
BOM_METHOD_TYPES: tuple[str, ...] = ("Make to Order", "Pull from Inventory")

ItemType = Literal["Part", "Consumable", "Fixture"]
ReplenishmentMode = Literal["Make", "Buy"]
BomMethodType = Literal["Make to Order", "Pull from Inventory"]


class CarbonCapabilityError(NotImplementedError):
    """Raised when a backend does not support an optional capability (e.g. assemblies)."""


class CarbonItemSpec(BaseModel):
    """Validated payload for :meth:`CarbonBackend.upsert_item`."""

    model_config = ConfigDict(extra="forbid")

    part_number: str = Field(min_length=1)
    revision: str = ""
    description: str = ""
    type: ItemType = "Part"
    replenishment: ReplenishmentMode = "Make"
    unit: str = Field(default="ea", min_length=1)

    @field_validator("part_number", "unit")
    @classmethod
    def _non_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class CarbonBomLine(BaseModel):
    """Validated payload for one line passed to :meth:`CarbonBackend.replace_bom`."""

    model_config = ConfigDict(extra="ignore")

    item_id: str = Field(min_length=1)
    quantity: float = Field(gt=0)
    unit: str = Field(default="ea", min_length=1)
    method_type: BomMethodType = "Pull from Inventory"
    operation_seq: int | None = Field(default=None, ge=0)
    find: str | int | None = None
    part_number: str | None = None

    @field_validator("quantity")
    @classmethod
    def _finite_qty(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("quantity must be finite")
        return v


class BomReadBack(TypedDict):
    """Normalized read-back contract for :meth:`CarbonBackend.read_back_bom`."""

    materials: list[dict[str, Any]]
    tools: dict[int, list[str]]
    items: dict[str, Any]


def validate_item_payload(item: Mapping[str, Any] | CarbonItemSpec) -> CarbonItemSpec:
    """Validate an item payload against :class:`CarbonItemSpec` before ERP writes."""
    if isinstance(item, CarbonItemSpec):
        return item
    return CarbonItemSpec.model_validate(dict(item))


def validate_bom_lines(lines: Iterable[Mapping[str, Any] | CarbonBomLine]) -> list[CarbonBomLine]:
    """Validate BOM line payloads against :class:`CarbonBomLine` before ERP writes."""
    return [ln if isinstance(ln, CarbonBomLine) else CarbonBomLine.model_validate(dict(ln)) for ln in lines]


def validate_operations_contract(ops: Iterable[Operation]) -> list[Operation]:
    """Enforce unique non-negative ``seq`` ascending and finite non-negative durations (minutes)."""
    ordered = sorted(ops, key=lambda o: o.seq)
    seen: set[int] = set()
    for op in ordered:
        if op.seq < 0:
            raise ValueError(f"operation seq must be non-negative, got {op.seq}")
        if op.seq in seen:
            raise ValueError(f"duplicate operation seq {op.seq}")
        seen.add(op.seq)
        for field_name in ("setup_min", "run_min_per_part", "machine_min_per_part"):
            val = float(getattr(op, field_name))
            if not math.isfinite(val) or val < 0:
                raise ValueError(f"op {op.seq}: {field_name} must be finite non-negative minutes, got {val!r}")
    return ordered


def normalize_op_tools(tools: Mapping[int | str, Iterable[str]] | None) -> dict[int, list[str]]:
    """Canonicalize an operation-tools map to ``{int_seq: sorted_tool_ids}``.

    Handles JSON-decoded string keys (e.g. ``"10"``) and integer keys identically so
    round-trip comparisons across backends never diverge on key type.
    """
    out: dict[int, list[str]] = {}
    for raw_seq, tool_ids in (tools or {}).items():
        if isinstance(raw_seq, bool):
            raise ValueError(f"invalid operation seq key {raw_seq!r}")
        try:
            seq = int(raw_seq)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid operation seq key {raw_seq!r}") from exc
        if seq < 0:
            raise ValueError(f"operation seq key must be non-negative, got {seq}")
        cleaned = sorted(str(tid) for tid in (tool_ids or ()))
        if seq in out:
            out[seq] = sorted(set(out[seq]) | set(cleaned))
        else:
            out[seq] = cleaned
    return dict(sorted(out.items()))


def normalize_bom_readback(readback: Mapping[str, Any]) -> BomReadBack:
    """Normalize a :meth:`CarbonBackend.read_back_bom` payload (coercing ``tools`` keys to ``int``)."""
    return {
        "materials": list(readback.get("materials") or []),
        "tools": normalize_op_tools(readback.get("tools")),
        "items": dict(readback.get("items") or {}),
    }


def resolved_version_ids(readback: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Return the linked ``(make_method_id, inspection_plan_id)`` pair from ``read_back``."""
    mm_id = readback.get("make_method_id")
    plan_id = readback.get("inspection_plan_id")
    return (str(mm_id) if mm_id is not None else None, str(plan_id) if plan_id is not None else None)


class CarbonBackend(ABC):
    """Abstract Carbon ERP backend with lifecycle teardown and capability introspection."""

    def close(self) -> None:
        """Release any held HTTP or database connections (default no-op)."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def supports_assemblies(self) -> bool:
        """True when this backend implements the full assembly BOM/tool contract."""
        cls = type(self)
        return all(
            getattr(cls, name, None) is not getattr(CarbonBackend, name)
            for name in ("upsert_item", "replace_bom", "replace_op_tools", "read_back_bom")
        )

    @property
    def supports_documents(self) -> bool:
        """True when this backend implements document attachment."""
        return getattr(type(self), "attach_documents", None) is not CarbonBackend.attach_documents

    @property
    def supports_release_context(self) -> bool:
        """True when this backend implements release-context propagation."""
        return getattr(type(self), "set_release_context", None) is not CarbonBackend.set_release_context

    def capabilities(self) -> dict[str, bool]:
        """Return declared optional capability flags for callers and queues."""
        return {
            "assemblies": self.supports_assemblies,
            "documents": self.supports_documents,
            "release_context": self.supports_release_context,
        }

    @abstractmethod
    def ensure_shop(self, shop: ShopConfig) -> dict[str, str]:
        """Create/locate processes and work centers. Returns our id -> Carbon id."""

    @abstractmethod
    def upsert_part(self, part: PartInput) -> str:
        """Create or find the item/part for (part_number, revision). Returns Carbon item id."""

    @abstractmethod
    def draft_make_method(self, item_id: str) -> str:
        """Return the id of an editable Draft make-method version for the item.

        Must be deterministic across repeated calls: reuse an existing editable Draft
        version (excluding change-order drafts; selecting the highest version/revision
        when more than one exists) rather than creating a new Draft, and create one
        only when no editable Draft exists.
        """

    @abstractmethod
    def replace_operations(self, make_method_id: str, ops: list[Operation], wc_map: dict[str, str]) -> list[str]:
        """Make the method's operations exactly equal to ``ops``.

        Contract: ``ops`` must contain unique non-negative ``seq`` values sorted
        ascending (implementations sort defensively by ``seq`` ascending and reject
        duplicates). All operation durations (``setup_min``, ``run_min_per_part``,
        ``machine_min_per_part``) are in **minutes**. Returns operation ids in
        ascending ``seq`` order.
        """

    @abstractmethod
    def replace_inspection_plan(self, item_id: str, chars: list[Characteristic]) -> str:
        """Make the item's Draft inspection plan exactly equal to ``chars``.

        Operates on the Draft plan version (distinct from any Active plan) and returns
        the Draft ``inspection_plan_id``, which :meth:`activate` binds to the
        released ``make_method_id``.
        """

    @abstractmethod
    def activate(self, make_method_id: str, inspection_plan_id: str) -> None:
        """Activate the Draft inspection plan and Draft make method (last step of release)."""

    @abstractmethod
    def read_back(self, item_id: str) -> dict:
        """Read the active released records back, normalized to compare with the draft.

        Returns the active make-method version (``make_method_id``,
        ``make_method_version``) and its linked active ``inspection_plan_id`` together
        with normalized operations (durations in minutes) and characteristics.
        """

    # ---- assemblies (optional: a backend without them refuses an assembly release) ----

    def upsert_item(self, item: dict[str, Any] | CarbonItemSpec) -> str:
        """Create or find an item by (part_number, revision). ``item``: part_number, revision,
        description, type (Part | Consumable | Fixture), replenishment (Make | Buy), unit.
        Returns the Carbon item id."""
        raise CarbonCapabilityError(f"{type(self).__name__} cannot release assemblies yet")

    def replace_bom(self, make_method_id: str, lines: list[dict[str, Any] | CarbonBomLine]) -> list[str]:
        """Make the method's BOM lines (methodMaterial) exactly equal to ``lines``: item_id,
        quantity, unit, method_type (Make to Order | Pull from Inventory), operation_seq (the op
        that consumes it, or None), find. Returns the line ids in order."""
        raise CarbonCapabilityError(f"{type(self).__name__} cannot release assemblies yet")

    def replace_op_tools(self, make_method_id: str, tools: dict[int, list[str]]) -> None:
        """The fixtures / tools each operation uses: {int op_seq: [item_id, ...]}."""
        raise CarbonCapabilityError(f"{type(self).__name__} cannot release assemblies yet")

    def read_back_bom(self, item_id: str) -> BomReadBack:
        """The active make method's BOM lines and op tools: ``{"materials": [...], "tools": {int_seq: [...]}, "items": {...}}``.

        Tool map keys must be integer operation ``seq`` numbers (use
        :func:`normalize_bom_readback` when reading JSON-decoded payloads).
        """
        raise CarbonCapabilityError(f"{type(self).__name__} cannot release assemblies yet")

    # ---- optional capabilities: a backend without them refuses the step ----

    def attach_documents(self, item_id: str, documents: dict[str, bytes]) -> None:
        """Ask Carbon to hold these files for the item (published name -> bytes)."""
        raise CarbonCapabilityError(f"{type(self).__name__} cannot attach documents yet")

    def set_release_context(self, context: dict) -> None:
        """Set the release context (project, partner, approver) for this release."""
        raise CarbonCapabilityError(f"{type(self).__name__} cannot set a release context yet")
