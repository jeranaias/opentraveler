"""The shop file on disk: one JSON ShopConfig, seeded from ``demo_shop()`` on first use.

Where it lives (``shop_path``):

* ``MFGR_SHOP_CONFIG``: a ShopConfig JSON file (``python -m mfgr.shopio shop`` writes one);
* else ``$MFGR_DATA_DIR/shop.json``, next to the drafts store;
* else nowhere: ``load_shop()`` returns the demo shop and writes nothing (tests, scripts).

The API's :class:`~mfgr.api.service.Service` uses ``MFGR_SHOP_CONFIG`` or
``<data dir>/shop.json``, so the pipeline, the API and the Carbon release read the same
file and a save on the Shop page takes effect on the next draft and release. Reads are
cached by file mtime and size; writes are atomic (temp file + rename).

The seed is ``demo_shop()`` plus what the routing module already knows about it, made
explicit so the Shop page can show and edit it: each work center's time-model data
(``WORK_CENTER_DATA``) as its ``physics``, each material's aliases and cutting-data
class (``CUTTING_DATA``), the processes the work centers run, a finish row per outside
work center, and the drafting profile from ``mfgr.inspection.tolerances``. Drafting with
the bare seed (``seed_shop(sample=False)``) gives the same routing as drafting with
``demo_shop()``; the default seed adds sample-data outside terms, a Q&T finish and two
fixture rules, so a fresh install is a configured shop.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from mfgr.model import DraftingProfile, Finish, Process, ShopConfig, ShopTool, ToleranceStep, WorkholdingRule

log = logging.getLogger(__name__)

SHOP_SCHEMA_VERSION = 1


class ShopConfigError(ValueError):
    """Raised when a shop configuration file cannot be validated or migrated."""

    def __init__(self, message: str, *, path: Path | None = None, quarantine_path: Path | None = None):
        super().__init__(message)
        self.path = path
        self.quarantine_path = quarantine_path

#: section name -> (ShopConfig attribute, row key); None key = a single object
SECTIONS: dict[str, tuple[str | None, str | None]] = {
    "work_centers": ("work_centers", "id"),
    "materials": ("materials", "code"),
    "processes": ("processes", "id"),
    "finishes": ("finishes", "id"),
    "tools": ("tools", "id"),  # cutting tools, mapped to Carbon tool items
    "drafting": ("drafting", None),
    "general": (None, None),  # name and enabled rules
}

DRAFTING_NOTES = [
    "DIMENSIONS ARE IN MILLIMETERS. INTERPRET PER ASME Y14.5-2018.",
    "REMOVE ALL BURRS. BREAK SHARP EDGES 0.1-0.3 UNLESS OTHERWISE SPECIFIED.",
]


def _steps(steps) -> list[ToleranceStep]:
    return [ToleranceStep(up_to_mm=None if up == float("inf") else float(up), plus_minus=float(dev))
            for up, dev in steps]


def default_drafting() -> DraftingProfile:
    """The drafting profile the drawing and inspection stages use today."""
    try:
        import mfgr.inspection.tolerances as t
    except ImportError as exc:
        log.error("cannot import mfgr.inspection.tolerances for default_drafting: %s", exc)
        raise ShopConfigError(f"cannot import mfgr.inspection.tolerances for default_drafting: {exc}") from exc

    linear, edges = t.LINEAR_STEPS, t.EDGE_STEPS
    angles, bend = t.ANGLE_STEPS, float(t.SHEET_BEND_DEG)
    return DraftingProfile(linear=_steps(linear), edges=_steps(edges), angles=_steps(angles), bend_deg=bend,
                           notes=list(DRAFTING_NOTES))


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "finish"


SAMPLE_NAME = "Demo Precision Machining (sample data)"

#: SAMPLE DATA, not quotes: the outside terms a fresh install starts with, so the demo and
#: a new shop show a configured shop. Work center -> (supplier, lead days, cost per part).
#: Replace them with the shop's own suppliers and prices on the Shop page (finishes).
SAMPLE_TERMS: dict[str, tuple[str, float, float]] = {
    "OSP-ANOD": ("Sample Anodizer", 5.0, 6.50),
    "OSP-HT": ("Sample Heat Treater", 7.0, 12.00),
    "OSP-IH": ("Sample Heat Treater", 7.0, 18.00),
    "OSP-GRIND": ("Sample Grinding Shop", 10.0, 35.00),
    "OSP-CHEM": ("Sample Plater", 5.0, 4.00),
    "OSP-PASS": ("Sample Plater", 4.0, 3.50),
    "OSP-ZINC": ("Sample Plater", 5.0, 2.50),
    "OSP-BOX": ("Sample Plater", 4.0, 2.00),
    "OSP-PCOAT": ("Sample Powder Coater", 7.0, 9.00),
    "OSP-PAINT": ("Sample Paint Shop", 7.0, 11.00),
}

#: SAMPLE DATA: the shop's own heat-treat process for a "Q&T" material (on OSP-HT).
SAMPLE_QT = Finish(id="quench_temper", name="Quench and temper",
                   keywords=["quench and temper", "quenched and tempered"], work_center_id="OSP-HT",
                   supplier="Sample Heat Treater", lead_days=7.0, unit_cost=15.00)

#: SAMPLE DATA: the shop's fixture defaults for the setups the drafter cannot see.
SAMPLE_WORKHOLDING = [
    WorkholdingRule(setup="flip", fixture="soft jaws", max_part_mm=300.0),
    WorkholdingRule(setup="five_axis", fixture="dovetail fixture plate", max_part_mm=300.0),
]


def seed_shop(sample: bool = True) -> ShopConfig:
    """``demo_shop()`` with its routing data written out (see the module doc). With
    ``sample`` (a fresh install, the public demo) it is also a configured shop, labelled
    sample data: each outside finish has a sample supplier, lead time and cost per part
    (``SAMPLE_TERMS``), a Q&T heat-treat finish, and two fixture rules. ``sample=False``
    is the bare seed, which drafts exactly as ``demo_shop()`` does."""
    from mfgr.routing.shop import CUTTING_DATA, WORK_CENTER_DATA, demo_shop

    shop = demo_shop()
    wcs = []
    for wc in shop.work_centers:
        d = WORK_CENTER_DATA.get(wc.id)
        phys = {**(dataclasses.asdict(d) if d else {}), **(wc.physics or {})}
        axes = {"mill_3ax": 3, "mill_5ax": 5, "lathe": 2}.get(wc.kind)
        wcs.append(wc.model_copy(update={"physics": phys or None, "axes": wc.axes or axes}))
    mats = []
    for m in shop.materials:
        cd = CUTTING_DATA.get(m.code)
        mats.append(m.model_copy(update={
            "aliases": list(dict.fromkeys([*m.aliases, *(cd.aliases if cd else ())])),
            "cutting_class": m.cutting_class or (m.code if cd else None)}))
    finishes: list[Finish] = []
    seen: set[str] = set()
    for wc in wcs:
        if wc.kind == "outside":
            name = re.sub(r"^outside:\s*", "", wc.name, flags=re.I).strip()
            name = name[:1].upper() + name[1:]
        elif wc.kind == "finish" and "blast" in wc.name.lower():
            name = "Bead blast"
        else:
            continue
        base_fid = _slug(name)
        fid = base_fid
        if fid in seen:
            fid = f"{base_fid}_{_slug(wc.id)}"
            suffix = 2
            while fid in seen:
                fid = f"{base_fid}_{_slug(wc.id)}_{suffix}"
                suffix += 1
        seen.add(fid)
        finishes.append(Finish(id=fid, name=name, keywords=[name.lower()], work_center_id=wc.id))
    extra: dict = {}
    if sample:
        ids = {w.id for w in wcs}
        keys = ("supplier", "lead_days", "unit_cost")
        finishes = [f.model_copy(update=dict(zip(keys, SAMPLE_TERMS[f.work_center_id])))
                    if f.work_center_id in SAMPLE_TERMS else f for f in finishes]
        if SAMPLE_QT.work_center_id in ids and SAMPLE_QT.id not in seen:
            finishes.append(SAMPLE_QT.model_copy())
        extra = {"name": SAMPLE_NAME, "workholding": [r.model_copy() for r in SAMPLE_WORKHOLDING]}
    return normalize(shop.model_copy(update={"work_centers": wcs, "materials": mats, "finishes": finishes,
                                             "tools": demo_tools(), "drafting": default_drafting(), **extra}))


def demo_tools() -> list[ShopTool]:
    """A starter tool crib: the tools the planner names most often (metric tap drills, taps,
    end mills, a face mill). Not mapped: each shop names its own Carbon tool items."""
    rows = [("T-SPOT", "Spot drill 90 deg", "spot", None), ("T-FACE50", "Face mill 50", "face_mill", 50.0),
            ("T-CHAM", "Chamfer mill 90 deg", "chamfer_mill", None), ("T-BALL6", "Ball end mill 6", "ball_em", 6.0),
            ("T-ROUGH12", "Roughing end mill 12", "rough_em", 12.0), ("T-FIN10", "Finishing end mill 10", "finish_em", 10.0)]
    rows += [(f"T-DR{d:g}", f"Drill {d:g}", "drill", d) for d in (3.3, 4.2, 5.0, 6.8, 8.5, 10.2)]
    rows += [(f"T-TAPM{m:g}", f"Tap M{m:g}", "tap", m) for m in (4.0, 5.0, 6.0, 8.0, 10.0, 12.0)]
    rows += [(f"T-EM{d:g}", f"End mill {d:g}", "em", d) for d in (6.0, 10.0, 12.0)]
    return [ShopTool(id=i, name=n, kind=k, diameter_mm=dia) for i, n, k, dia in rows]


def normalize(shop: ShopConfig) -> ShopConfig:
    """Fill what an older or CSV-made shop file lacks: the process list (from the work
    centers) and the drafting profile. Work center process names follow the process list."""
    procs = list(shop.processes)
    have = {p.id for p in procs}
    for wc in shop.work_centers:
        if wc.process_id not in have:
            procs.append(Process(id=wc.process_id, name=wc.process_name or wc.process_id))
            have.add(wc.process_id)
    names = {p.id: p.name for p in procs}
    wcs = [wc if names.get(wc.process_id, wc.process_name) == wc.process_name
           else wc.model_copy(update={"process_name": names[wc.process_id]}) for wc in shop.work_centers]
    return shop.model_copy(update={"processes": procs, "work_centers": wcs,
                                   "drafting": shop.drafting or default_drafting()})


def version(shop: ShopConfig) -> str:
    """A short content hash: Save sends it back so a stale page cannot overwrite a newer shop."""
    return hashlib.sha256(shop.model_dump_json().encode()).hexdigest()[:16]


_TOP_KEY_ALIASES = {
    "shop_name": "name",
    "workCenters": "work_centers",
    "workCenterKinds": "work_center_kinds",
    "processFamilies": "process_families",
    "reviewRules": "review_rules",
    "titleBlock": "title_block",
    "ratesIncludeOverhead": "rates_include_overhead",
    "receivingChecks": "receiving_checks",
    "receivingMassTolPct": "receiving_mass_tol_pct",
    "assemblyGates": "assembly_gates",
}
_WC_KEY_ALIASES = {
    "work_center_id": "id",
    "code": "id",
    "processId": "process_id",
    "processName": "process_name",
    "max_envelope": "max_envelope_mm",
    "envelope_mm": "max_envelope_mm",
    "maxEnvelopeMm": "max_envelope_mm",
    "labor_rate": "labor_rate_per_hr",
    "laborRatePerHr": "labor_rate_per_hr",
    "machine_rate": "machine_rate_per_hr",
    "machineRatePerHr": "machine_rate_per_hr",
    "setup_min": "default_setup_min",
    "defaultSetupMin": "default_setup_min",
    "ratesIncludeOverhead": "rates_include_overhead",
    "carbonId": "carbon_id",
}
_MAT_KEY_ALIASES = {
    "material_code": "code",
    "id": "code",
    "density": "density_g_cm3",
    "densityGcm3": "density_g_cm3",
    "baseline_mrr": "mrr_cm3_per_min_baseline",
    "mrr": "mrr_cm3_per_min_baseline",
    "cuttingClass": "cutting_class",
    "carbonItem": "carbon_item",
}
_FINISH_KEY_ALIASES = {
    "workCenterId": "work_center_id",
    "leadDays": "lead_days",
    "unitCost": "unit_cost",
    "minimumCost": "minimum_cost",
    "costBasis": "cost_basis",
    "carbonSupplierProcessId": "carbon_supplier_process_id",
}
_TOOL_KEY_ALIASES = {
    "diameterMm": "diameter_mm",
    "carbonItem": "carbon_item",
}
_NULL_LIST_FIELDS = (
    "rules", "processes", "finishes", "review_rules", "workholding",
    "tools", "work_center_kinds", "process_families", "assembly_gates",
)


def _rename_keys(obj: dict, aliases: dict[str, str]) -> dict:
    out = dict(obj)
    for old_k, new_k in aliases.items():
        if new_k not in out and old_k in out:
            out[new_k] = out.pop(old_k)
    return out


def _migrate_shop_dict(raw_data: dict) -> dict:
    """Attempt non-destructive field-level migration for legacy/renamed shop JSON payloads."""
    data = _rename_keys(raw_data, _TOP_KEY_ALIASES)
    for fld in _NULL_LIST_FIELDS:
        if fld in data and data[fld] is None:
            data[fld] = []
    if isinstance(data.get("work_centers"), list):
        wcs = []
        for item in data["work_centers"]:
            if isinstance(item, dict):
                wc = _rename_keys(item, _WC_KEY_ALIASES)
                if "process_name" not in wc and "process_id" in wc:
                    wc["process_name"] = wc["process_id"]
                wcs.append(wc)
            else:
                wcs.append(item)
        data["work_centers"] = wcs
    if isinstance(data.get("materials"), list):
        mats = []
        for item in data["materials"]:
            if isinstance(item, dict):
                mat = _rename_keys(item, _MAT_KEY_ALIASES)
                if mat.get("aliases") is None and "aliases" in mat:
                    mat["aliases"] = []
                elif isinstance(mat.get("aliases"), str):
                    mat["aliases"] = [a.strip() for a in mat["aliases"].split(";") if a.strip()]
                if mat.get("forms") is None and "forms" in mat:
                    mat["forms"] = []
                mats.append(mat)
            else:
                mats.append(item)
        data["materials"] = mats
    if isinstance(data.get("finishes"), list):
        fins = []
        for item in data["finishes"]:
            if isinstance(item, dict):
                fin = _rename_keys(item, _FINISH_KEY_ALIASES)
                if fin.get("keywords") is None and "keywords" in fin:
                    fin["keywords"] = []
                fins.append(fin)
            else:
                fins.append(item)
        data["finishes"] = fins
    if isinstance(data.get("tools"), list):
        data["tools"] = [_rename_keys(t, _TOOL_KEY_ALIASES) if isinstance(t, dict) else t for t in data["tools"]]
    return data


_UMASK_LOCK = threading.Lock()


def _published_file_mode() -> int:
    with _UMASK_LOCK:
        cur = os.umask(0o022)
        os.umask(cur)
    return 0o644 & ~cur


class ShopFile:
    """One shop file. ``load()`` seeds it when missing (falling back to in-memory seed on read-only paths)."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._key: tuple[int, int, int, int] | None = None
        self._shop: ShopConfig | None = None

    def _quarantine(self) -> Path | None:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = self.path.with_name(f"{self.path.name}.bad-{ts}")
        n = 1
        while target.exists():
            target = self.path.with_name(f"{self.path.name}.bad-{ts}-{n}")
            n += 1
        try:
            os.replace(self.path, target)
        except OSError as exc:
            log.warning("failed to quarantine %s to %s: %s", self.path, target, exc)
            return None
        self._shop, self._key = None, None
        return target

    def _parse_and_migrate(self, raw: str) -> ShopConfig:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            qpath = self._quarantine()
            raise ShopConfigError(f"corrupt JSON in shop config {self.path}: {exc}",
                                  path=self.path, quarantine_path=qpath) from exc
        if not isinstance(data, dict):
            qpath = self._quarantine()
            raise ShopConfigError(f"shop config {self.path} must be a JSON object",
                                  path=self.path, quarantine_path=qpath)
        sv = data.get("schema_version")
        if sv is not None and (isinstance(sv, bool) or not isinstance(sv, int) or sv < 0 or sv > SHOP_SCHEMA_VERSION):
            qpath = self._quarantine()
            raise ShopConfigError(
                f"unsupported shop schema_version {sv!r} in {self.path} (supported <= {SHOP_SCHEMA_VERSION})",
                path=self.path, quarantine_path=qpath)
        try:
            return ShopConfig.model_validate(data)
        except ValidationError:
            migrated = _migrate_shop_dict(data)
            try:
                shop = ShopConfig.model_validate(migrated)
            except ValidationError as exc2:
                qpath = self._quarantine()
                raise ShopConfigError(f"invalid shop config {self.path}: {exc2}",
                                      path=self.path, quarantine_path=qpath) from exc2
            log.info("migrated legacy shop config %s", self.path)
            return shop

    def load(self, *, readonly: bool = False) -> ShopConfig:
        with self._lock:
            if not self.path.is_file():
                seeded = normalize(seed_shop())
                if readonly:
                    return seeded.model_copy(deep=True)
                try:
                    self.write(seeded)
                except OSError as exc:
                    log.warning("cannot persist initial seed shop to %s (%s); using in-memory seed", self.path, exc)
                    return seeded.model_copy(deep=True)
            st = self.path.stat()
            key = (st.st_mtime_ns, getattr(st, "st_ctime_ns", 0), st.st_size, getattr(st, "st_ino", 0))
            if self._shop is None or key != self._key:
                try:
                    raw = self.path.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    qpath = self._quarantine()
                    raise ShopConfigError(f"unreadable UTF-8 in shop config {self.path}: {exc}",
                                          path=self.path, quarantine_path=qpath) from exc
                self._shop = normalize(self._parse_and_migrate(raw))
                self._key = key
            return self._shop.model_copy(deep=True)

    def write(self, shop: ShopConfig) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"schema_version": SHOP_SCHEMA_VERSION, **shop.model_dump(mode="json")}
            text = json.dumps(payload, indent=2)
            mode = _published_file_mode()
            fd, tmp = tempfile.mkstemp(prefix=".shop-", suffix=".json", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, mode)
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            try:
                dir_fd = os.open(self.path.parent, os.O_RDONLY)
            except OSError as exc:
                log.debug("parent directory open for fsync skipped for %s: %s", self.path.parent, exc)
            else:
                try:
                    os.fsync(dir_fd)
                except OSError as exc:
                    log.debug("parent directory fsync skipped for %s: %s", self.path.parent, exc)
                finally:
                    os.close(dir_fd)
            self._shop, self._key = None, None


_FILES: dict[str, ShopFile] = {}
_FILES_LOCK = threading.Lock()


def shop_file(path: str | os.PathLike) -> ShopFile:
    """The shared ShopFile for ``path`` (one lock and one cache per file in the process)."""
    key = str(Path(path).resolve())
    with _FILES_LOCK:
        if key not in _FILES:
            _FILES[key] = ShopFile(key)
        return _FILES[key]


def shop_path(env=None) -> Path | None:
    e = os.environ if env is None else env
    if (e.get("MFGR_SHOP_CONFIG") or "").strip():
        return Path(e["MFGR_SHOP_CONFIG"].strip())
    if (e.get("MFGR_DATA_DIR") or "").strip():
        return Path(e["MFGR_DATA_DIR"].strip()) / "shop.json"
    return None


def load_shop(*, normalized: bool = False) -> ShopConfig:
    """The configured shop file, or the demo shop when none is configured.

    Pass ``normalized=True`` to return ``seed_shop(sample=False)`` so ``processes``,
    ``physics``, and ``drafting`` match file-backed loads; the default preserves
    ``demo_shop()`` parity for existing unconfigured callers.
    """
    p = shop_path()
    if p is None:
        if normalized:
            return seed_shop(sample=False)
        from mfgr.routing.shop import demo_shop

        return demo_shop()
    return shop_file(p).load()


# ---------------------------------------------------------------- sections

def get_section(shop: ShopConfig, section: str):
    attr, _ = SECTIONS[section]
    if attr is None:
        return {"name": shop.name, "rules": list(shop.rules)}
    v = getattr(shop, attr)
    if isinstance(v, list):
        return [r.model_dump(mode="json") for r in v]
    return v.model_dump(mode="json") if v is not None else None


def _index_rows(rows: list[dict], key: str) -> tuple[dict[str, dict], list[str], list[str]]:
    indexed: dict[str, dict] = {}
    empty_keys: list[str] = []
    dup_keys: list[str] = []
    counts: dict[str, int] = {}
    for idx, r in enumerate(rows):
        raw_k = r.get(key)
        if raw_k is None or not str(raw_k).strip():
            syn = f"<empty#{idx}>"
            indexed[syn] = r
            empty_keys.append(syn)
            continue
        k = str(raw_k)
        occ = counts.get(k, 0) + 1
        counts[k] = occ
        if occ == 1:
            indexed[k] = r
        else:
            syn = f"{k}#dup{occ}"
            indexed[syn] = r
            dup_keys.append(k)
    return indexed, empty_keys, dup_keys


def _rows_by_key(rows: list[dict], key: str) -> dict[str, dict]:
    indexed, empty_keys, dup_keys = _index_rows(rows, key)
    if empty_keys:
        raise ShopConfigError(f"missing or empty {key!r} key in {len(empty_keys)} row(s)")
    if dup_keys:
        raise ShopConfigError(f"duplicate {key!r} key(s): {', '.join(dict.fromkeys(dup_keys))}")
    return indexed


def diff_section(old: ShopConfig, new: ShopConfig, section: str) -> dict:
    """What a save changed: rows added / removed by key, and field changes per row."""
    _, key = SECTIONS[section]
    a, b = get_section(old, section), get_section(new, section)
    out: dict = {"added": [], "removed": [], "changed": {}}
    if key is None:
        a, b = a or {}, b or {}
        ch = {f: {"old": a.get(f), "new": b.get(f)} for f in sorted(set(a) | set(b)) if a.get(f) != b.get(f)}
        if ch:
            out["changed"][""] = ch
        return out
    ra, emp_a, dup_a = _index_rows(a, key)
    rb, emp_b, dup_b = _index_rows(b, key)
    out["added"] = [k for k in rb if k not in ra]
    out["removed"] = [k for k in ra if k not in rb]
    for k in rb:
        if k in ra and ra[k] != rb[k]:
            out["changed"][k] = {f: {"old": ra[k].get(f), "new": rb[k].get(f)}
                                 for f in sorted(set(ra[k]) | set(rb[k])) if ra[k].get(f) != rb[k].get(f)}
    if [k for k in rb] != [k for k in ra] and not out["added"] and not out["removed"] and not out["changed"]:
        out["reordered"] = True
    anomalies: dict[str, list[str]] = {}
    if emp_a:
        anomalies["old_empty_keys"] = emp_a
    if emp_b:
        anomalies["new_empty_keys"] = emp_b
    if dup_a:
        anomalies["old_duplicate_keys"] = list(dict.fromkeys(dup_a))
    if dup_b:
        anomalies["new_duplicate_keys"] = list(dict.fromkeys(dup_b))
    if anomalies:
        out["anomalies"] = anomalies
    return out


def changed_rows(d: dict) -> set[str]:
    return set(d.get("added", [])) | set(d.get("removed", [])) | set(d.get("changed", {}))


def is_empty(d: dict) -> bool:
    return not (d.get("added") or d.get("removed") or d.get("changed") or d.get("reordered") or d.get("anomalies"))
