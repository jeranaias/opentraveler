"""Technical Data Package (TDP) ZIP builder for a project.

Streams a structured, deterministic in-memory ZIP containing:
- ``01_bom/ebom.csv`` and ``01_bom/quote.csv``
- ``02_drawings/<PN>_<REV>.pdf`` (+ ``.dxf`` where present)
- ``03_travelers/<PN>_<REV>_traveler.pdf``
- ``04_cut_profiles/<PN>_cut.dxf`` (where attached)
- ``05_assemblies/<ASM>_drawing.pdf``, ``<ASM>_booklet.pdf``, ``<ASM>_kits.pdf``, ``<ASM>_traveler.pdf``
- ``MANIFEST_SHA256.json`` with byte size, SHA-256 digest, and release/DRAFT status for every entry.

Strictly read-only with respect to ``data_dir`` and SQLite when invoked via HTTP GET.
"""

from __future__ import annotations

import csv
import hashlib
import inspect
import io
import json
import logging
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from mfgr.api.service import Service, has_own_drawing, sanitize_path_value
from mfgr.api.store import NotFound, now
from mfgr.model import Draft, DraftStatus, ShopConfig

log = logging.getLogger(__name__)

_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_token(text: str) -> str:
    tok = _SAFE_RE.sub("_", (text or "item").strip()).lstrip(".")
    return tok or "item"


def _release_label(status: str) -> str:
    if status == "released":
        return "RELEASED"
    if status == "approved":
        return "APPROVED"
    return "DRAFT"


def resolve_draft_artifact(svc: Service, d: Draft, kind: str) -> Path | None:
    """Resolve an artifact file for ``d`` strictly inside its draft or upload directory."""
    draft_base = svc.draft_dir(d.id).resolve()
    upload_dirs = [(svc.data_dir / "uploads" / d.id).resolve()]
    try:
        meta = svc.store.draft_meta(d.id)
        if meta.get("root_id") and meta["root_id"] != d.id:
            upload_dirs.append((svc.data_dir / "uploads" / meta["root_id"]).resolve())
    except NotFound:
        log.debug("resolve_draft_artifact: draft_meta missing for %s", d.id)
    allowed_roots = [draft_base, *upload_dirs]

    def _safe_under(base: Path, raw_name: str | None) -> Path | None:
        if not raw_name:
            return None
        norm = str(raw_name).replace("\\", "/")
        if ".." in Path(norm).parts:
            return None
        name = sanitize_path_value(norm)
        if not name or ".." in name or "/" in name or "\\" in name:
            return None
        cand = (base / name).resolve()
        if cand.is_relative_to(base) and cand.is_file():
            return cand
        return None

    def _safe_direct(raw_path: str | None, roots: list[Path]) -> Path | None:
        if not raw_path:
            return None
        norm = str(raw_path).replace("\\", "/")
        if ".." in Path(norm).parts:
            return None
        try:
            p = Path(raw_path).resolve()
        except OSError:
            return None
        if p.is_file() and any(p.is_relative_to(r) for r in roots):
            return p
        return None

    k = kind.lower()
    if k in ("step", "stp", "source"):
        for raw in (d.part.step_path, d.geometry.source_file):
            hit = _safe_direct(raw, allowed_roots)
            if hit is not None:
                return hit
            for root in allowed_roots:
                hit = _safe_under(root, raw)
                if hit is not None:
                    return hit
        suffixes = (".step", ".stp") if k in ("step", "stp") else (
            ".step", ".stp", ".stl", ".obj", ".glb", ".3mf", ".dxf", ".svg"
        )
        for root in [*upload_dirs, draft_base]:
            if root.is_dir():
                for cand in sorted(root.iterdir()):
                    if cand.is_file() and cand.suffix.lower() in suffixes and cand.resolve().is_relative_to(root):
                        return cand.resolve()
        return None

    if k == "cut_dxf":
        cands: list[str | None] = [getattr(d.part, "cut_dxf_path", None), d.part.dxf_file]
        for e in reversed(d.edits or []):
            if e.get("kind") == "part_field" and e.get("field") == "part.cut_dxf_path":
                cands.append(e.get("new"))
        for raw in cands:
            hit = _safe_direct(raw, allowed_roots)
            if hit is not None:
                return hit
            for root in allowed_roots:
                hit = _safe_under(root, raw)
                if hit is not None:
                    return hit
        for root in [draft_base, *upload_dirs]:
            if root.is_dir():
                for pattern in ("cut.dxf", "*_cut.dxf"):
                    for cand in sorted(root.glob(pattern)):
                        if cand.is_file() and cand.resolve().is_relative_to(root):
                            return cand.resolve()
        return None

    if k == "drawing_pdf":
        if d.part.drawing_pdf:
            hit = _safe_direct(d.part.drawing_pdf, [draft_base]) or _safe_under(draft_base, d.part.drawing_pdf)
            if hit is not None:
                return hit
            hit = _safe_under(draft_base, "shop_drawing.pdf")
            if hit is not None:
                return hit
        for raw in (d.drawing.pdf_path, "drawing.pdf"):
            hit = _safe_direct(raw, [draft_base]) or _safe_under(draft_base, raw)
            if hit is not None:
                return hit
        if d.drawing.pdf_path:
            own = Path(sanitize_path_value(d.drawing.pdf_path))
            hit = _safe_under(draft_base, own.stem + ".draft" + own.suffix)
            if hit is not None:
                return hit
        return _safe_under(draft_base, "drawing.draft.pdf")

    if k == "drawing_svg":
        for raw in (d.drawing.svg_path, "drawing.svg"):
            hit = _safe_direct(raw, [draft_base]) or _safe_under(draft_base, raw)
            if hit is not None:
                return hit
        return _safe_under(draft_base, "drawing.draft.svg")

    if k == "drawing_dxf":
        for raw in (d.drawing.dxf_path, "drawing.dxf"):
            hit = _safe_direct(raw, [draft_base]) or _safe_under(draft_base, raw)
            if hit is not None:
                return hit
        return None

    if k == "dxf":
        for raw in (d.part.step_path,):
            if raw and str(raw).lower().endswith(".dxf"):
                for root in allowed_roots:
                    hit = _safe_under(root, raw)
                    if hit is not None:
                        return hit
        return resolve_draft_artifact(svc, d, "cut_dxf") or resolve_draft_artifact(svc, d, "drawing_dxf")

    if k == "svg":
        for raw in (d.part.step_path,):
            if raw and str(raw).lower().endswith(".svg"):
                for root in allowed_roots:
                    hit = _safe_under(root, raw)
                    if hit is not None:
                        return hit
        return resolve_draft_artifact(svc, d, "drawing_svg")

    if k == "glb":
        for raw in (d.geometry.glb_path, "model.glb"):
            hit = _safe_direct(raw, [draft_base]) or _safe_under(draft_base, raw)
            if hit is not None:
                return hit
        return None

    return None


def _render_preview_traveler_reportlab(d: Any, unit: Any, out_pdf: Path, shop: ShopConfig | None) -> None:
    """Fallback DRAFT-watermarked assembly traveler rendered with ReportLab when
    ``docs.traveler_pdf`` does not yet accept ``draft_preview=True``."""
    from mfgr.assembly import checks as checks_mod
    from mfgr.assembly import docs as docs_mod

    c, (W, H) = docs_mod._pdf_canvas(out_pdf, f"DRAFT Traveler {d.root}", shop)  # noqa: SLF001
    root = d.mbom.items[d.root]
    tot_plan = sum(o.setup_min + o.run_min(d.mbom) for o in d.ordered_ops())

    def head() -> None:
        c.setFont("Helvetica-Bold", 15)
        c.drawString(28, H - 40, f"DRAFT TRAVELER (PREVIEW): {root.description or d.root}")
        c.setFont("Helvetica", 9)
        c.drawString(28, H - 55, f"{d.root} rev {d.revision}   status: {d.status}   "
                                 f"planned {tot_plan:.0f} min   DRAFT — NOT FOR PRODUCTION")
        c.setFont("Helvetica", 7.5)
        c.drawString(28, 18, f"{d.root} rev {d.revision} | PREVIEW | assembly {d.id} | DRAFT — NOT FOR PRODUCTION")

    def mark() -> None:
        c.saveState()
        c.setFillColorRGB(0.86, 0.25, 0.25)
        if hasattr(c, "setFillAlpha"):
            c.setFillAlpha(0.18)
        c.setFont("Helvetica-Bold", 36)
        c.translate(W / 2.0, H / 2.0)
        c.rotate(30)
        c.drawCentredString(0, 0, "DRAFT — NOT FOR PRODUCTION")
        c.restoreState()

    head()
    mark()
    y = H - 82
    cols = [("Op", 34), ("Step", 250), ("Checks (limit = measured)", 250), ("Plan", 66), ("Status", 60), ("Signed", 110)]
    c.setFont("Helvetica-Bold", 8.5)
    xx = 28
    for name, w in cols:
        c.drawString(xx + 2, y, name)
        xx += w
    y -= 14
    c.setFont("Helvetica", 8.5)
    for o in d.ordered_ops():
        plan = o.setup_min + o.run_min(d.mbom)
        checks = [f"{ip.id} [{ip.limit_label()}] = ______" for ip in o.inspection] or ["-"]
        wlines = [f"WAIVER {w.id} ({w.gate}): {w.reason}" for w in checks_mod.waivers_for_op(d, o.seq)]
        step_lines = [o.title] + wlines
        need = 14 * max(len(step_lines), len(checks))
        if y - need < 36:
            c.showPage()
            head()
            mark()
            y = H - 82
            c.setFont("Helvetica", 8.5)
        c.drawString(30, y, str(o.seq))
        c.drawString(62, y, step_lines[0][:56])
        for k, wl in enumerate(step_lines[1:], start=1):
            c.drawString(62, y - 14 * k, wl[:56])
        for k, ch in enumerate(checks):
            c.drawString(312, y - 14 * k, ch[:54])
        c.drawString(564, y, f"{plan:.0f} min")
        c.drawString(630, y, "preview")
        c.drawString(690, y, "__________")
        c.setStrokeColorRGB(0.85, 0.86, 0.88)
        c.line(28, y - need + 9, W - 28, y - need + 9)
        y -= need
    c.showPage()
    c.save()


def render_assembly_preview_traveler_pdf(d: Any, shop: ShopConfig | None) -> bytes:
    """Render an assembly traveler PDF with a DRAFT watermark (works before approval)."""
    from mfgr.assembly import docs as docs_mod
    from mfgr.assembly.model import OpSignoff, SerialUnit

    unit = SerialUnit(
        serial="PREVIEW",
        mbom_sha256=d.approval_sha256 or "DRAFT-PREVIEW",
        created_at=now(),
        created_by="preview",
        ops={str(o.seq): OpSignoff() for o in d.ordered_ops()},
    )
    with tempfile.TemporaryDirectory(prefix="ot_asm_prev_") as tmp:
        out_pdf = Path(tmp) / "traveler_preview.pdf"
        params = inspect.signature(docs_mod.traveler_pdf).parameters
        if "draft_preview" in params:
            docs_mod.traveler_pdf(d, unit, out_pdf, shop=shop, draft_preview=True)
            return out_pdf.read_bytes()
        _render_preview_traveler_reportlab(d, unit, out_pdf, shop=shop)
        return out_pdf.read_bytes()


def _ebom_csv(drafts: list[Draft]) -> bytes:
    buf = io.StringIO()
    cols = [
        "part_number", "revision", "description", "make_buy", "process_family",
        "material", "quantity", "mass_kg", "unit_cost", "currency",
        "supplier", "mpn", "status", "release_state",
    ]
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    for d in drafts:
        p = d.part
        w.writerow({
            "part_number": p.part_number,
            "revision": p.revision,
            "description": p.description,
            "make_buy": p.make_buy,
            "process_family": d.routing.family or "",
            "material": p.material or "",
            "quantity": p.quantity if p.quantity is not None else "",
            "mass_kg": p.mass_kg if p.mass_kg is not None else "",
            "unit_cost": getattr(p, "unit_cost", "") if getattr(p, "unit_cost", None) is not None else "",
            "currency": getattr(p, "currency", "") or "",
            "supplier": p.supplier or "",
            "mpn": p.mpn or "",
            "status": d.status.value,
            "release_state": _release_label(d.status.value),
        })
    return buf.getvalue().encode("utf-8")


def _quote_csv(drafts: list[Draft], shop: ShopConfig | None) -> bytes:
    from mfgr.exports.quote import DEFAULT_QTYS, quote_rows

    buf = io.StringIO()
    cols = [
        "part_number", "revision", "release_state", "seq", "work_center", "description",
        "setup_min", "run_min", "machine_min", "setup_cost", "run_cost_per_part",
        *[f"per_part_{q}" for q in DEFAULT_QTYS], "ready", "note",
    ]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for d in drafts:
        rel = _release_label(d.status.value)
        if shop is None:
            w.writerow({
                "part_number": d.part.part_number,
                "revision": d.part.revision,
                "release_state": rel,
                "description": d.part.description,
                "note": "no shop config available",
            })
            continue
        for row in quote_rows(d, shop, DEFAULT_QTYS):
            merged = {"part_number": d.part.part_number, "revision": d.part.revision, "release_state": rel, **row}
            w.writerow({k: ("" if merged.get(k) is None else merged.get(k, "")) for k in cols})
    return buf.getvalue().encode("utf-8")


def _load_shop_or_none(svc: Service) -> ShopConfig | None:
    """Load the active shop configuration via public Service interfaces without raising."""
    stages = getattr(svc, "stages", None)
    shop_loader = getattr(stages, "shop", None)
    shop_file = getattr(svc, "shop_file", None)
    try:
        if callable(shop_loader):
            return shop_loader()
        if shop_file is not None and callable(getattr(shop_file, "load", None)):
            return shop_file.load()
    except (OSError, ValueError, FileNotFoundError) as exc:
        log.warning("package_zip: failed to load shop config (%s: %s)", type(exc).__name__, exc)
    return None


def _project_drafts(svc: Service, project: str) -> list[Draft]:
    rows = [
        r for r in svc.store.list_drafts()
        if r.get("status") != DraftStatus.withdrawn.value
        and (r.get("project") or "") == project
        and r.get("part_number")
    ]
    rows.sort(key=lambda r: (r.get("updated_at") or "", r["id"]))
    latest_ids: dict[str, str] = {}
    for r in rows:
        latest_ids[r["part_number"]] = r["id"]
    return [svc.store.get_draft(latest_ids[k]) for k in sorted(latest_ids)]


def _project_assemblies(asm_svc: Any, project: str) -> list[Any]:
    if asm_svc is None:
        return []
    listed = asm_svc.list(project=project or None)
    cand_ids = [r["id"] for r in listed if (r.get("project") or "") == project and r.get("root")]
    if not cand_ids:
        return []
    hydrated = [asm_svc.get(aid) for aid in cand_ids]
    hydrated.sort(key=lambda a: (getattr(a, "created_at", "") or "", a.id))
    latest: dict[str, Any] = {}
    for a in hydrated:
        latest[a.root] = a
    return [latest[k] for k in sorted(latest)]


def build_project_package_zip(
    svc: Service,
    project: str,
    asm_svc: Any = None,
    *,
    printed_by: str = "package_export",
    units: str = "mm",
) -> tuple[bytes, dict[str, Any]]:
    """Build a complete in-memory TDP ZIP and its parsed ``MANIFEST_SHA256.json`` dict.

    Performs zero writes to ``svc.data_dir`` and zero SQLite mutations.
    """
    from mfgr.exports import PrintInfo
    from mfgr.exports import traveler as traveler_mod

    drafts = _project_drafts(svc, project)
    assemblies = _project_assemblies(asm_svc, project)
    if not drafts and not assemblies:
        raise NotFound(f"project {project!r}")

    shop = _load_shop_or_none(svc)
    at = now()
    entries: list[tuple[str, bytes, dict[str, Any]]] = []
    seen_arcs: set[str] = set()
    notes: list[str] = []

    def add(arcname: str, data: bytes, *, part_number: str | None = None,
            revision: str | None = None, status: str = "DRAFT") -> None:
        final_arc = arcname
        if final_arc in seen_arcs:
            p_arc = Path(arcname)
            idx = 2
            while True:
                cand = f"{p_arc.with_suffix('')}_{idx}{p_arc.suffix}"
                if cand not in seen_arcs:
                    final_arc = cand
                    break
                idx += 1
        seen_arcs.add(final_arc)
        entries.append((
            final_arc,
            data,
            {
                "path": final_arc,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "part_number": part_number,
                "revision": revision,
                "status": status,
            },
        ))

    any_unapproved = any(d.status.value not in ("approved", "released") for d in drafts) or any(
        a.status not in ("approved", "released") for a in assemblies
    )
    all_released = (bool(drafts) or bool(assemblies)) and all(
        d.status.value == "released" for d in drafts
    ) and all(a.status == "released" for a in assemblies)
    pkg_status = "RELEASED" if all_released else ("DRAFT" if any_unapproved else "APPROVED")

    # 01_bom/
    add("01_bom/ebom.csv", _ebom_csv(drafts), status=pkg_status)
    add("01_bom/quote.csv", _quote_csv(drafts, shop), status=pkg_status)

    # 02_drawings/, 03_travelers/, 04_cut_profiles/
    with tempfile.TemporaryDirectory(prefix="ot_tdp_") as tmp:
        tmp_dir = Path(tmp)
        for d in drafts:
            pn = _safe_token(d.part.part_number)
            rev = _safe_token(d.part.revision)
            rel = _release_label(d.status.value)

            # Drawing PDF & DXF (prefer DRAFT-stamped review copy for unapproved drafts when present)
            pdf_p = resolve_draft_artifact(svc, d, "drawing_pdf")
            if rel == "DRAFT" and not has_own_drawing(d) and pdf_p is not None:
                draft_cand = pdf_p.with_name(pdf_p.stem + ".draft" + pdf_p.suffix)
                if draft_cand.is_file() and draft_cand.resolve().is_relative_to(svc.draft_dir(d.id).resolve()):
                    pdf_p = draft_cand
            if pdf_p is not None:
                add(f"02_drawings/{pn}_{rev}.pdf", pdf_p.read_bytes(), part_number=d.part.part_number,
                    revision=d.part.revision, status=rel)
            dxf_p = resolve_draft_artifact(svc, d, "drawing_dxf")
            if dxf_p is not None:
                add(f"02_drawings/{pn}_{rev}.dxf", dxf_p.read_bytes(), part_number=d.part.part_number,
                    revision=d.part.revision, status=rel)

            # Part traveler PDF (always rendered into throwaway temp dir)
            try:
                appr = svc.store.get_approval(d.id)
                sha = appr["content_sha256"] if appr else None
                sup = svc.store.draft_meta(d.id)["superseded_by"]
                pinfo = PrintInfo(printed_by=printed_by, printed_at=at, superseded_by=sup[-1] if sup else None)
                t_path = tmp_dir / f"{pn}_{rev}_traveler.pdf"
                traveler_mod.write_traveler(d, t_path, shop, units, content_sha256=sha, printed=pinfo)
                add(f"03_travelers/{pn}_{rev}_traveler.pdf", t_path.read_bytes(),
                    part_number=d.part.part_number, revision=d.part.revision, status=rel)
            except Exception as exc:  # noqa: BLE001 - record failure in manifest rather than aborting bundle
                log.warning("package_zip: traveler failed for %s: %s", d.id, exc)
                notes.append(f"{d.part.part_number}: traveler skipped ({type(exc).__name__})")

            # 1:1 cut profile DXF where attached
            cut_p = resolve_draft_artifact(svc, d, "cut_dxf")
            if cut_p is not None:
                add(f"04_cut_profiles/{pn}_cut.dxf", cut_p.read_bytes(),
                    part_number=d.part.part_number, revision=d.part.revision, status=rel)

        # 05_assemblies/
        for a in assemblies:
            from mfgr.assembly import docs as docs_mod
            from mfgr.assembly import drawing as asm_dwg
            from mfgr.assembly import tasks as asm_tasks

            asm_tok = _safe_token(a.root)
            rel = _release_label(a.status)
            asm_tmp = tmp_dir / f"asm_{a.id}"
            asm_tmp.mkdir(parents=True, exist_ok=True)
            asm_dir = asm_svc.dir(a.id).resolve()
            meshes_dir = asm_dir / "meshes"
            try:
                loaded_meshes = asm_tasks.load_meshes(a, meshes_dir)
            except (OSError, ValueError, RuntimeError) as exc:
                log.warning("package_zip: mesh load failed for %s: %s", a.id, exc)
                notes.append(f"{a.root}: meshes skipped ({type(exc).__name__})")
                loaded_meshes = {}

            # Assembly drawing PDF (prefer existing generated drawing if present, else render into temp dir)
            outputs_dir = (asm_dir / "outputs").resolve()
            existing_dwg = [
                p for p in sorted(outputs_dir.glob("drawing_*/assembly_drawing.pdf"))
                if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(outputs_dir)
            ] if outputs_dir.is_dir() else []
            if existing_dwg:
                add(f"05_assemblies/{asm_tok}_drawing.pdf", existing_dwg[-1].read_bytes(),
                    part_number=a.root, revision=a.revision, status=rel)
            else:
                try:
                    dwg_dir = asm_tmp / "dwg"
                    mark = None if rel in ("APPROVED", "RELEASED") else "DRAFT"
                    asm_dwg.write_drawings(a, loaded_meshes, dwg_dir, shop, exploded=True,
                                           date=(a.approved_at or a.created_at or at)[:10], watermark=mark)
                    dwg_pdf = dwg_dir / "assembly_drawing.pdf"
                    if dwg_pdf.is_file():
                        add(f"05_assemblies/{asm_tok}_drawing.pdf", dwg_pdf.read_bytes(),
                            part_number=a.root, revision=a.revision, status=rel)
                except Exception as exc:  # noqa: BLE001 - optional drawing generation
                    log.warning("package_zip: assembly drawing failed for %s: %s", a.id, exc)
                    notes.append(f"{a.root}: assembly drawing skipped ({type(exc).__name__})")

            # Booklet (work instructions) PDF
            try:
                bp = asm_tmp / "booklet.pdf"
                docs_mod.booklet_pdf(a, loaded_meshes, bp, shop)
                add(f"05_assemblies/{asm_tok}_booklet.pdf", bp.read_bytes(),
                    part_number=a.root, revision=a.revision, status=rel)
            except Exception as exc:  # noqa: BLE001
                log.warning("package_zip: booklet failed for %s: %s", a.id, exc)
                notes.append(f"{a.root}: booklet skipped ({type(exc).__name__})")

            # Kits PDF
            try:
                kp = asm_tmp / "kits.pdf"
                docs_mod.kits_pdf(a, kp, shop=shop)
                add(f"05_assemblies/{asm_tok}_kits.pdf", kp.read_bytes(),
                    part_number=a.root, revision=a.revision, status=rel)
            except Exception as exc:  # noqa: BLE001
                log.warning("package_zip: kits failed for %s: %s", a.id, exc)
                notes.append(f"{a.root}: kits skipped ({type(exc).__name__})")

            # Traveler PDF (latest serial if approved with serials, else DRAFT preview traveler)
            try:
                serials = list(getattr(a, "serials", None) or ())
                if rel in ("APPROVED", "RELEASED") and len(serials) > 0:
                    tp = asm_tmp / "traveler.pdf"
                    docs_mod.traveler_pdf(a, serials[-1], tp, shop=shop)
                    tbytes = tp.read_bytes()
                else:
                    tbytes = render_assembly_preview_traveler_pdf(a, shop)
                add(f"05_assemblies/{asm_tok}_traveler.pdf", tbytes,
                    part_number=a.root, revision=a.revision, status=rel)
            except Exception as exc:  # noqa: BLE001
                log.warning("package_zip: assembly traveler failed for %s: %s", a.id, exc)
                notes.append(f"{a.root}: traveler skipped ({type(exc).__name__})")

    # Sort deterministically by archive path
    entries.sort(key=lambda item: item[0])

    manifest: dict[str, Any] = {
        "project": project,
        "generated_at": at,
        "release_status": pkg_status,
        "contains_unapproved_drafts": any_unapproved,
        "parts_count": len(drafts),
        "assemblies_count": len(assemblies),
        "file_count": len(entries),
        "files": [meta for _, _, meta in entries],
        **({"notes": notes} if notes else {}),
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, data, _ in entries:
            zf.writestr(arcname, data)
        zf.writestr("MANIFEST_SHA256.json", manifest_bytes)
    return zbuf.getvalue(), manifest
