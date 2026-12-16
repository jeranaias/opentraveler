"""Writes the synthetic multi-project assemblies for the web UI's mock mode
(web/src/mock/asm/) through the real FastAPI + mfgr.assembly solver:

    uv run python web/scripts/asm_sample.py

Produces:
  - sample.json   : clean EX-CART-100 fixture (kept compatible with web/tests/asm.test.ts)
  - samples.json  : 3 synthetic multi-project assemblies:
      1. EX-CART-100  (Bracket Kit)           - 10-step shared-path StepPlayer, 0 overlaps,
                                                13/13 gates, approved, SN 001 & SN 002 travelers
      2. SYN-BOX-100  (Mini UAV Airframe)     - exact TriBVH ASM-10 / ASM-13 collision view (stringer
                                                stopped red against closing rib) + clean
                                                pass_sequence ready for one-click re-draft
      3. SYN-ENC-200  (Sheet-Metal Enclosure) - 3-step shared-path StepPlayer, 0 overlaps,
                                                13/13 gates, released to mock ERP, SN 001 traveler
  - meshes/*.glb  : all primitive item meshes for the 3 assemblies
  - outputs/<id>/ : real generated SVG drawing sheets, kits.html, instructions.html,
                    and serial traveler HTML documents
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if importlib.util.find_spec("mfgr") is None:
    sys.path.append(str(ROOT / "src"))
for helper_dir in (ROOT / "tests", ROOT / "testbench"):
    if helper_dir.is_dir() and str(helper_dir) not in sys.path:
        sys.path.append(str(helper_dir))

try:
    from api_fakes import fake_stages, passing_checker  # noqa: E402
except ImportError as exc:  # pragma: no cover
    raise RuntimeError(
        "asm_sample.py requires test helpers (api_fakes.fake_stages, passing_checker) in tests/ or testbench/"
    ) from exc

from mfgr.api.app import create_app  # noqa: E402
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release  # noqa: E402
from mfgr.api.service import Service  # noqa: E402
from mfgr.api.store import Store  # noqa: E402
from mfgr.assembly import example, examples_rigor  # noqa: E402
from mfgr.assembly import mesh as M  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "src" / "mock" / "asm"
SAFE_SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _safe_segment(raw: str, kind: str) -> str:
    s = str(raw).strip()
    if not s or not SAFE_SEG_RE.match(s) or ".." in s:
        raise ValueError(f"Unsafe {kind} filename segment: {raw!r}")
    return s


def _id_pattern(old_id: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(old_id)}(?![A-Za-z0-9_])")


def _norm(obj: Any, old_id: str, new_id: str) -> Any:
    pat = _id_pattern(old_id)

    def walk(v: Any) -> Any:
        if isinstance(v, dict):
            return {
                (new_id if k == old_id else k): walk(val)
                for k, val in v.items()
            }
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, str):
            return new_id if v == old_id else pat.sub(new_id, v)
        return v

    return walk(obj)


def _norm_text(text: str, old_id: str, new_id: str) -> str:
    return _id_pattern(old_id).sub(new_id, text)


def _get_json(c: TestClient, path: str) -> Any:
    r = c.get(path)
    if r.status_code != 200:
        raise RuntimeError(f"GET {path} failed with {r.status_code}: {r.text}")
    return r.json()


def _verify_svg_sheet(svg_text: str, name: str) -> None:
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise RuntimeError(f"Generated SVG sheet {name} is malformed XML: {exc}") from exc
    tag = root.tag.split("}")[-1].lower()
    if tag != "svg":
        raise RuntimeError(f"Generated sheet {name} root tag is {root.tag!r}, expected <svg>")
    for el in root.iter():
        if el.tag.split("}")[-1].lower() in ("script", "foreignobject"):
            raise RuntimeError(f"Disallowed SVG element <{el.tag}> in {name}")
    has_geo = any(
        el.tag.split("}")[-1].lower() in ("path", "line", "polyline", "polygon", "rect", "circle", "text")
        for el in root.iter()
    )
    if not has_geo:
        raise RuntimeError(f"Generated SVG sheet {name} contains no geometry or text")


def _fetch_meshes(c: TestClient, aid: str, view: dict, out_meshes: Path) -> None:
    for pn, item in view["mbom"]["items"].items():
        if not item.get("mesh"):
            # assemblies and BOM-only lines carry no geometry of their own
            continue
        safe_pn = _safe_segment(pn, "part number")
        r = c.get(f"/assemblies/{aid}/mesh/{safe_pn}.glb")
        if r.status_code != 200 or not r.content:
            raise RuntimeError(f"Failed to fetch GLB mesh {safe_pn} for {aid}: {r.status_code} {r.text}")
        (out_meshes / f"{safe_pn}.glb").write_bytes(r.content)


def _capture_outputs(
    c: TestClient,
    aid: str,
    fixed_id: str,
    view: dict,
    out_dir: Path,
    sheets: list[int],
    serials: list[str],
) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    captured: dict[str, str] = {}
    names = [f"drawing-{int(n)}.svg" for n in sheets] + ["kits.html"]
    for sn in serials:
        names.append(f"traveler-{_safe_segment(sn, 'serial')}.html")
    for name in names:
        r = c.get(f"/assemblies/{aid}/outputs/{name}")
        if r.status_code != 200 or not r.text:
            raise RuntimeError(f"Missing assembly output {name} for {aid}: {r.status_code} {r.text}")
        text = _norm_text(r.text, aid, fixed_id)
        if name.endswith(".svg"):
            _verify_svg_sheet(text, name)
        (out_dir / name).write_text(text, encoding="utf-8")
        captured[name] = name
    if set(captured.keys()) != set(names):
        raise RuntimeError(f"Captured output mismatch: expected {names}, got {sorted(captured.keys())}")
    return captured


def _build_cart(c: TestClient, tmp: Path, out_meshes: Path, out_root: Path) -> tuple[dict, dict]:
    """Build EX-CART-100 (Bracket Kit) for both sample.json (clean drafted) and samples.json (approved + travelers)."""
    files = example.write(tmp / "ex_cart")
    up = [
        ("bom", ("bom.csv", files["bom"].read_bytes(), "text/csv")),
        ("sequence", ("sequence.json", files["sequence"].read_bytes(), "application/json")),
    ]
    for p in sorted(files["meshes"].glob("*.glb")):
        up.append(("meshes", (p.name, p.read_bytes(), "model/gltf-binary")))

    res = c.post(
        "/assemblies",
        files=up,
        data={
            "project": "Bracket Kit",
            "user": "m.chen",
            "declared_mass_kg": str(example.CART_MASS_KG),
        },
    )
    assert res.status_code in (200, 201), f"cart create failed: {res.status_code} {res.text}"
    aid = res.json()["id"]

    # Real MBOM change so EBOM/MBOM diff has a concrete item change
    c.post(
        f"/assemblies/{aid}/mbom/item",
        json={
            "user": "m.chen",
            "part_number": "EX-SCR-902",
            "changes": {"location": "line-side bin B2"},
            "reason": "screws are line-side stock, not picked from stores",
        },
    )
    clean_view = _get_json(c, f"/assemblies/{aid}")
    clean_scene = _get_json(c, f"/assemblies/{aid}/scene")
    clean_hist = _get_json(c, f"/assemblies/{aid}/history")
    _fetch_meshes(c, aid, clean_view, out_meshes)

    # Imported sequence snapshot for redraft / asm.test.ts compatibility
    seq_bytes = files["sequence"].read_bytes()
    seq_post = c.post(
        f"/assemblies/{aid}/sequence",
        files={"sequence": ("s.json", seq_bytes, "application/json")},
        data={"reason": "shop's build order", "user": "m.chen"},
    )
    assert seq_post.status_code == 200, f"cart sequence failed: {seq_post.status_code} {seq_post.text}"
    seq_view = _get_json(c, f"/assemblies/{aid}")
    seq_scene = _get_json(c, f"/assemblies/{aid}/scene")

    fixed_id = "asm_5a3b1e0c9d"
    created_at = "2026-12-01T09:00:00+00:00"
    for v in (clean_view, seq_view):
        v["created_at"] = created_at

    # Legacy sample.json (clean drafted cart, approveBlock === null for web/tests/asm.test.ts)
    legacy = _norm(
        {
            "view": clean_view,
            "scene": clean_scene,
            "sequenced": seq_view,
            "sequenced_scene": seq_scene,
            "history": clean_hist,
        },
        aid,
        fixed_id,
    )

    # Top-level legacy drawing.svg & kits.html
    for fname, out_name in [("drawing-4.svg", "drawing.svg"), ("kits.html", "kits.html")]:
        r = c.get(f"/assemblies/{aid}/outputs/{fname}")
        assert r.status_code == 200 and r.text, f"cart output {fname} failed: {r.status_code}"
        normed = _norm_text(r.text, aid, fixed_id)
        if out_name.endswith(".svg"):
            _verify_svg_sheet(normed, out_name)
        (out_root / out_name).write_text(normed, encoding="utf-8")

    # Approve and start serial floor travelers for the live demo bundle
    appr = c.post(
        f"/assemblies/{aid}/approve",
        json={"user": "m.chen", "reason": "All 13 assembly gates verified with zero swept overlaps"},
    )
    assert appr.status_code == 200, f"cart approve failed: {appr.status_code} {appr.text}"
    ser = c.post(f"/assemblies/{aid}/serials", json={"user": "m.chen", "serials": ["001", "002"]})
    assert ser.status_code == 200, f"cart serials failed: {ser.status_code} {ser.text}"

    # Sign off Op 10 and Op 20 on SN 001 with measured values from nominal and actual minutes
    so1 = c.post(
        f"/assemblies/{aid}/serials/001/ops/10",
        json={"user": "m.chen", "status": "done", "values": {}, "actual_min": 14},
    )
    assert so1.status_code == 200, f"cart op 10 signoff failed: {so1.status_code} {so1.text}"
    cur = _get_json(c, f"/assemblies/{aid}")
    op20 = next((o for o in cur["operations"] if o["seq"] == 20), None)
    if op20 is None:
        raise RuntimeError(f"Expected operation seq 20 in {aid}, got {[o.get('seq') for o in cur['operations']]}")
    vals20 = {
        ip["id"]: (str(ip["nominal"]) if ip.get("nominal") is not None else "pass")
        for ip in op20.get("inspection", [])
    }
    so2 = c.post(
        f"/assemblies/{aid}/serials/001/ops/20",
        json={"user": "m.chen", "status": "done", "values": vals20, "actual_min": 22},
    )
    assert so2.status_code == 200, f"cart op 20 signoff failed: {so2.status_code} {so2.text}"

    demo_view = _get_json(c, f"/assemblies/{aid}")
    demo_scene = _get_json(c, f"/assemblies/{aid}/scene")
    demo_hist = _get_json(c, f"/assemblies/{aid}/history")
    demo_view["created_at"] = created_at
    _capture_outputs(c, aid, fixed_id, demo_view, out_root / "outputs" / fixed_id, [1, 2, 3, 4], ["001", "002"])

    demo_entry = _norm(
        {
            "id": fixed_id,
            "view": demo_view,
            "scene": demo_scene,
            "sequenced": seq_view,
            "sequenced_scene": seq_scene,
            "history": demo_hist,
        },
        aid,
        fixed_id,
    )
    return legacy, demo_entry


def _build_rigor_example(
    c: TestClient,
    tmp: Path,
    spec: dict,
    *,
    project: str,
    fixed_id: str,
    created_at: str,
    start_with_fail: bool,
    approve_and_release: bool,
    actor: str,
    out_meshes: Path,
    out_root: Path,
) -> dict:
    """Build a synthetic rigor assembly (SYN-BOX-100 or SYN-ENC-200) through the real API."""
    init_seq = spec["fail_sequence"] if start_with_fail else spec["pass_sequence"]
    up = [
        ("bom", ("bom.csv", spec["bom_csv"].encode("utf-8"), "text/csv")),
        ("sequence", ("sequence.json", json.dumps(init_seq).encode("utf-8"), "application/json")),
    ]
    mesh_tmp = tmp / f"meshes_{fixed_id}"
    mesh_tmp.mkdir(parents=True, exist_ok=True)
    for pn, msh in sorted(spec["meshes"].items()):
        glb_path = mesh_tmp / f"{pn}.glb"
        M.write_glb(msh, glb_path)
        up.append(("meshes", (f"{pn}.glb", glb_path.read_bytes(), "model/gltf-binary")))

    res = c.post(
        "/assemblies",
        files=up,
        data={
            "project": project,
            "user": actor,
            "declared_mass_kg": str(spec["mass_kg"]),
            "process_pack": spec["process_pack"],
        },
    )
    assert res.status_code in (200, 201), f"{spec['root']} create failed: {res.status_code} {res.text}"
    aid = res.json()["id"]

    init_view = _get_json(c, f"/assemblies/{aid}")
    init_scene = _get_json(c, f"/assemblies/{aid}/scene")
    init_hist = _get_json(c, f"/assemblies/{aid}/history")
    _fetch_meshes(c, aid, init_view, out_meshes)

    if start_with_fail:
        # Capture initial failing outputs before importing pass_sequence for the redraft snapshot
        _capture_outputs(c, aid, fixed_id, init_view, out_root / "outputs" / fixed_id, [1], [])
        r_seq = c.post(
            f"/assemblies/{aid}/sequence",
            files={"sequence": ("pass.json", json.dumps(spec["pass_sequence"]).encode("utf-8"), "application/json")},
            data={"reason": "Re-sequence stringer before closing rib to eliminate ASM-10 clash", "user": actor},
        )
        assert r_seq.status_code == 200, f"{spec['root']} pass seq failed: {r_seq.status_code} {r_seq.text}"
        seq_view = _get_json(c, f"/assemblies/{aid}")
        seq_scene = _get_json(c, f"/assemblies/{aid}/scene")
        init_view["created_at"] = created_at
        seq_view["created_at"] = created_at
        return _norm(
            {
                "id": fixed_id,
                "view": init_view,
                "scene": init_scene,
                "sequenced": seq_view,
                "sequenced_scene": seq_scene,
                "history": init_hist,
            },
            aid,
            fixed_id,
        )

    # Clean pass-sequence assembly: approve, release to mock ERP, and complete serial traveler
    seq_view = json.loads(json.dumps(init_view))
    seq_scene = json.loads(json.dumps(init_scene))
    if approve_and_release:
        appr = c.post(
            f"/assemblies/{aid}/approve",
            json={"user": actor, "reason": "Sheet-metal enclosure sequence verified: 0 overlaps, 13/13 gates passed"},
        )
        assert appr.status_code == 200, f"{spec['root']} approve failed: {appr.status_code} {appr.text}"
        rel = c.post(f"/assemblies/{aid}/release", json={"user": actor})
        assert rel.status_code in (200, 202), f"{spec['root']} release failed: {rel.status_code} {rel.text}"
        ser = c.post(f"/assemblies/{aid}/serials", json={"user": actor, "serials": ["001"]})
        assert ser.status_code == 200, f"{spec['root']} serials failed: {ser.status_code} {ser.text}"
        cur = _get_json(c, f"/assemblies/{aid}")
        for op in sorted(cur["operations"], key=lambda o: o["seq"]):
            vals = {}
            for ip in op.get("inspection", []):
                vals[ip["id"]] = str(ip["nominal"]) if ip.get("nominal") is not None else "pass"
            so = c.post(
                f"/assemblies/{aid}/serials/001/ops/{op['seq']}",
                json={"user": actor, "status": "done", "values": vals, "actual_min": max(4, round(op.get("setup_min", 0) + op.get("run_min", 5)))},
            )
            assert so.status_code == 200, f"{spec['root']} op {op['seq']} signoff failed: {so.status_code} {so.text}"

    final_view = _get_json(c, f"/assemblies/{aid}")
    final_scene = _get_json(c, f"/assemblies/{aid}/scene")
    final_hist = _get_json(c, f"/assemblies/{aid}/history")
    final_view["created_at"] = created_at
    seq_view["created_at"] = created_at
    serials = [s["serial"] for s in final_view.get("serials", [])]
    _capture_outputs(c, aid, fixed_id, final_view, out_root / "outputs" / fixed_id, [1], serials)

    return _norm(
        {
            "id": fixed_id,
            "view": final_view,
            "scene": final_scene,
            "sequenced": seq_view,
            "sequenced_scene": seq_scene,
            "history": final_hist,
        },
        aid,
        fixed_id,
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    meshes_dir = OUT / "meshes"
    outputs_dir = OUT / "outputs"
    if meshes_dir.exists():
        shutil.rmtree(meshes_dir)
    if outputs_dir.exists():
        shutil.rmtree(outputs_dir)
    meshes_dir.mkdir(exist_ok=True)
    outputs_dir.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_str:
        tmp = Path(tmp_str)
        shop = example.shop()
        backend = InMemoryBackend()
        svc = Service(
            store=Store(tmp / "db.sqlite3"),
            data_dir=tmp / "data",
            stages=fake_stages(shop=lambda: shop),
            carbon=CarbonConfig(backend="mock"),
            backend_factory=lambda cfg: backend,
            release_impl=basic_release,
            drawing_checker=passing_checker,
        )
        with TestClient(create_app(svc, web_dist=False)) as c:
            legacy_cart, demo_cart = _build_cart(c, tmp, meshes_dir, OUT)
            demo_box = _build_rigor_example(
                c,
                tmp,
                examples_rigor.slotted_rib_box(),
                project="Mini UAV Airframe",
                fixed_id="asm_uav_bay01",
                created_at="2026-12-02T11:15:00+00:00",
                start_with_fail=True,
                approve_and_release=False,
                actor="r.patel",
                out_meshes=meshes_dir,
                out_root=OUT,
            )
            demo_enc = _build_rigor_example(
                c,
                tmp,
                examples_rigor.sheet_metal_enclosure(),
                project="Sheet-Metal Enclosure",
                fixed_id="asm_enc_200a",
                created_at="2026-12-02T14:30:00+00:00",
                start_with_fail=False,
                approve_and_release=True,
                actor="a.lin",
                out_meshes=meshes_dir,
                out_root=OUT,
            )

    (OUT / "sample.json").write_text(json.dumps(legacy_cart, indent=None), encoding="utf-8")
    (OUT / "samples.json").write_text(
        json.dumps({"assemblies": [demo_cart, demo_box, demo_enc]}, indent=None),
        encoding="utf-8",
    )

    for entry in (demo_cart, demo_box, demo_enc):
        v = entry["view"]
        c_pass = sum(1 for ch in v["checks"] if ch["ok"])
        c_fail = [ch["id"] for ch in v["checks"] if not ch["ok"]]
        print(
            f"OK {v['root']:12s} ({v['project']:22s}) | id={entry['id']} status={v['status']:8s} "
            f"ops={len(v['operations']):2d} serials={len(v['serials'])} gates={c_pass}/{len(v['checks'])} fail={c_fail}"
        )


if __name__ == "__main__":
    main()
