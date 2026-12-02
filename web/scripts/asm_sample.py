"""Writes the sample assembly for the web UI's mock mode (web/src/mock/asm/) from the
synthetic example cart, through the real API (in-memory backend):

    PYTHONPATH=src python web/scripts/asm_sample.py
"""

import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from api_fakes import fake_stages, passing_checker  # noqa: E402

from mfgr.api.app import create_app  # noqa: E402
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release  # noqa: E402
from mfgr.api.service import Service  # noqa: E402
from mfgr.api.store import Store  # noqa: E402
from mfgr.assembly import example  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "src" / "mock" / "asm"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "meshes").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        files = example.write(tmp / "ex")
        shop = example.shop()
        backend = InMemoryBackend()
        svc = Service(store=Store(tmp / "db.sqlite3"), data_dir=tmp / "data", stages=fake_stages(shop=lambda: shop),
                      carbon=CarbonConfig(backend="mock"), backend_factory=lambda cfg: backend,
                      release_impl=basic_release, drawing_checker=passing_checker)
        with TestClient(create_app(svc, web_dist=False)) as c:
            up = [("bom", ("bom.csv", files["bom"].read_bytes(), "text/csv"))]
            for p in sorted(files["meshes"].glob("*.glb")):
                up.append(("meshes", (p.name, p.read_bytes(), "model/gltf-binary")))
            # no sequence: the sample shows the drafted order and its questions
            d = c.post("/assemblies", files=up, data={"project": "Example", "user": "sample"}).json()
            aid = d["id"]
            # two MBOM changes, so the EBOM / MBOM diff has something to show
            c.post(f"/assemblies/{aid}/mbom/add", json={
                "user": "sample", "parent": d["root"], "qty": 1, "reason": "serial plate is fitted at the end of the line",
                "item": {"part_number": "EX-LBL-910", "description": "Serial plate", "kind": "buy", "make_buy": "buy",
                         "unit": "ea", "unit_cost": 1.2}})
            c.post(f"/assemblies/{aid}/mbom/item", json={
                "user": "sample", "part_number": "EX-SCR-902", "changes": {"location": "line-side bin B2"},
                "reason": "screws are line-side stock, not picked from stores"})
            view = c.get(f"/assemblies/{aid}").json()
            scene = c.get(f"/assemblies/{aid}/scene").json()
            hist = c.get(f"/assemblies/{aid}/history").json()
            for pn in view["mbom"]["items"]:
                r = c.get(f"/assemblies/{aid}/mesh/{pn}.glb")
                if r.status_code == 200:
                    (OUT / "meshes" / f"{pn}.glb").write_bytes(r.content)
            # the imported sequence too, so the mock can "import the shop's sequence"
            seq = json.loads(files["sequence"].read_text(encoding="utf-8"))
            c.post(f"/assemblies/{aid}/sequence", files={"sequence": ("s.json", json.dumps(seq).encode())},
                   data={"reason": "shop's build order", "user": "sample"})
            seq_view = c.get(f"/assemblies/{aid}").json()
            seq_scene = c.get(f"/assemblies/{aid}/scene").json()
            (OUT / "drawing.svg").write_text(c.get(f"/assemblies/{aid}/outputs/drawing-4.svg").text, encoding="utf-8")
            (OUT / "kits.html").write_text(c.get(f"/assemblies/{aid}/outputs/kits.html").text, encoding="utf-8")
    fix = {"id": "asm_5a3b1e0c9d", "created_at": "2026-01-15T09:00:00+00:00"}

    def norm(o):
        s = json.dumps(o).replace(aid, fix["id"])
        return json.loads(s)

    for v in (view, seq_view):
        v["created_at"] = fix["created_at"]
    (OUT / "sample.json").write_text(json.dumps(norm({"view": view, "scene": scene, "sequenced": seq_view,
                                                      "sequenced_scene": seq_scene, "history": hist}), indent=None),
                                     encoding="utf-8")
    for p in OUT.glob("*.html"):
        p.write_text(p.read_text(encoding="utf-8").replace(aid, fix["id"]), encoding="utf-8")
    print(OUT)


if __name__ == "__main__":
    main()
