"""A small synthetic shop and drafts for exercising the Carbon release path."""

from __future__ import annotations

import random

from mfgr.model import (BBox, Characteristic, Confidence, Draft, DraftStatus, Drawing, Feature, FeatureKind,
                        InspectionPlan, Material, Operation, PartGeometry, PartInput, Routing, SamplingRule,
                        ShopConfig, StockKind, Vec3, WorkCenter, approval_hash, approver_problem)

TEST_APPROVER = "Test Approver"
_MACHINE_APPROVER_PREFIXES = (
    "agent:", "svc:", "svc-", "service:", "bot:", "system:", "auto-", "machine:", "worker:",
)


def signed(d: Draft, by: str = TEST_APPROVER, at: str = "2026-11-28T12:00:00Z", *, strict: bool = False) -> Draft:
    """``d`` as a named test approver signed it (approver, time, content hash). Tests call this
    again after changing a signed draft, as an approver would have to.

    Note: ``mfgr.api.app`` / ``mfgr.model.approval_problems`` is the authoritative production
    approval gate; this helper rejects explicit machine/agent actors and, when ``strict=True``,
    enforces full ``approver_problem`` checks while keeping ``strict=False`` backwards-compatible
    for negative approval-gate tests.
    """
    norm = (by or "").strip().lower()
    if norm in {"agent", "bot", "system", "worker"} or norm.startswith(_MACHINE_APPROVER_PREFIXES):
        raise ValueError(f"refusing machine/agent approver {by!r} in test fixture")
    if strict:
        problem = approver_problem(by)
        if problem:
            raise ValueError(f"invalid approver {by!r}: {problem}")
    base = d.model_copy(update={
        "status": DraftStatus.approved,
        "approved_by": by,
        "approved_at": at,
        "approval_sha256": None,
    })
    return base.model_copy(update={"approval_sha256": approval_hash(base)})

# (our id, name, process id, process name, kind)
_WCS = [
    ("wc_saw", "Saw 1", "p_saw", "Sawing", "saw"),
    ("wc_mill", "Mill 3-axis 1", "p_mill", "Milling", "mill_3ax"),
    ("wc_lathe", "Lathe 1", "p_turn", "Turning", "lathe"),
    ("wc_deburr", "Deburr bench", "p_deburr", "Deburring", "deburr"),
    ("wc_insp", "Inspection bench", "p_insp", "Inspection", "inspect"),
    ("wc_anod", "Anodize vendor", "p_anod", "Anodizing", "outside"),
]
_PTYPE_BY_KIND = {
    "saw": "Process",
    "mill_3ax": "Process",
    "lathe": "Process",
    "deburr": "Process",
    "inspect": "Inspection",
    "outside": "Outside Processing",
}


def shop() -> ShopConfig:
    return ShopConfig(
        name="Test shop",
        work_centers=[WorkCenter(id=i, name=n, process_id=p, process_name=pn, kind=k,
                                 max_envelope_mm=(500, 400, 300), labor_rate_per_hr=60, machine_rate_per_hr=90,
                                 default_setup_min=20) for i, n, p, pn, k in _WCS],
        materials=[Material(code="AL6061", name="6061-T6", density_g_cm3=2.7, machinability=1.0)],
    )


def seed_shop(state, company: str) -> None:
    """Create the shop's processes and work centers in the mock by name so ``HttpBackend.ensure_shop`` resolves them."""
    processes: dict[str, str] = {}
    work_centers: dict[str, str] = {}
    for _wid, wname, _pid, pname, kind in _WCS:
        if kind not in _PTYPE_BY_KIND:
            raise ValueError(f"unsupported work center kind {kind!r} for {wname!r}")
        processes[pname] = _PTYPE_BY_KIND[kind]
        work_centers[wname] = pname
    state.seed_shop(company, processes, work_centers)


def _conf() -> Confidence:
    return Confidence(score=0.9, ready=True)


_OPS = [
    ("wc_saw", "p_saw", "Saw stock to length", 5.0, 0.8, 0.8),
    ("wc_mill", "p_mill", "Mill op 1: top face, pockets, holes", 35.0, 1.5, 6.25),
    ("wc_mill", "p_mill", "Mill op 2: flip, bottom face", 25.0, 1.0, 3.5),
    ("wc_deburr", "p_deburr", "Deburr all edges", 0.0, 2.0, 0.0),
    ("wc_insp", "p_insp", "Final inspection", 10.0, 4.0, 0.0),
    ("wc_anod", "p_anod", "Anodize type II black (vendor)", 0.0, 0.0, 0.0),
]

_CHARS = [
    ("Hole dia 10.00", 10.0, 0.05, 0.0, "pin gauge", SamplingRule(kind="all"), "mm"),
    ("Overall length 120.0", 120.0, 0.1, 0.1, "caliper", SamplingRule(kind="first_last"), "mm"),
    ("Pocket depth 8.0", 8.0, 0.05, 0.05, "height gauge", SamplingRule(kind="every_n", n=5), "mm"),
    ("Bore dia 25.000", 25.0, 0.021, 0.0, "bore gauge", SamplingRule(kind="aql", aql=1.0), "mm"),
    ("Chamfer angle 45", 45.0, 1.0, 1.0, "protractor", SamplingRule(kind="first_last", n=3), "deg"),
    ("Flatness 0.05", 0.0, 0.05, 0.0, "CMM", SamplingRule(kind="all"), "mm"),
    ("Sweep arc 90", 90.0, 0.5, 0.5, "protractor", SamplingRule(kind="all"), "deg"),
]


def draft(part_number: str = "TP-1001", revision: str = "A", *, n_ops: int = 6, n_chars: int = 5,
          variant: int = 0, draft_id: str | None = None, approved: bool = True) -> Draft:
    """A complete draft, signed by a named test approver unless ``approved=False``. ``variant``
    perturbs times and tolerances so re-releases have something to change."""
    if not (0 <= n_ops <= len(_OPS)):
        raise ValueError(f"n_ops must be between 0 and {len(_OPS)}, got {n_ops}")
    if not (0 <= n_chars <= len(_CHARS)):
        raise ValueError(f"n_chars must be between 0 and {len(_CHARS)}, got {n_chars}")
    rng = random.Random(f"{part_number}/{revision}/{variant}")
    ops = []
    for i, (wc, proc, desc, setup, run, mach) in enumerate(_OPS[:n_ops]):
        bump = 0.0 if variant == 0 else round(rng.uniform(-0.5, 2.0), 2)
        ops.append(Operation(seq=10 * (i + 1), work_center_id=wc, process_id=proc,
                             description=desc + (f" (v{variant})" if variant and i == 1 else ""),
                             setup_min=max(0.0, setup + bump * 2), run_min_per_part=max(0.0, run + bump / 4),
                             machine_min_per_part=max(0.0, mach + bump), confidence=_conf()))
    chars = []
    for i, (desc, nom, plus, minus, gauge, samp, unit) in enumerate(_CHARS[:n_chars]):
        tol = 0.0 if variant == 0 else rng.choice([0.0, 0.0, 0.01, 0.02])
        chars.append(Characteristic(id=f"C{i + 1:03d}", description=desc, nominal=nom, plus=plus + tol,
                                    minus=minus, unit=unit, gauge=gauge,
                                    sampling=samp, operation_seq=50, confidence=_conf()))
    geom = PartGeometry(
        source_file=f"{part_number}.step", bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=120, y=60, z=20)),
        volume_mm3=100000, surface_area_mm2=25000, face_count=40, is_rotational=False, is_sheet_metal=False,
        stock=StockKind.plate, stock_size_mm=(125, 65, 25), removed_volume_mm3=103125,
        features=[Feature(id="F001", kind=FeatureKind.through_hole, params={"diameter": 10, "depth": 20})])
    d = Draft(
        id=draft_id or f"d-{part_number}-{revision}",
        part=PartInput(part_number=part_number, revision=revision, description=f"Bracket {part_number}",
                       material="AL6061", quantity=25, step_path=f"{part_number}.step"),
        geometry=geom,
        routing=Routing(part_number=part_number, revision=revision, operations=ops),
        inspection=InspectionPlan(part_number=part_number, revision=revision, characteristics=chars),
        drawing=Drawing(part_number=part_number, revision=revision, views=["front", "top", "iso"], dimensions=[],
                        svg_path="d.svg", pdf_path="d.pdf", dxf_path="d.dxf", confidence=_conf()),
    )
    return signed(d) if approved else d
