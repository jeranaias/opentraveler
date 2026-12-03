"""Thumbnail publishing under concurrency (mirrored twin parts render identical bytes at the
same moment) and the derive pass that retries failed thumbnails."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from api_fakes import fake_stages, passing_checker
from mfgr import assets
from mfgr.api.runner import missing_derive_ids
from mfgr.api.service import Service
from mfgr.api.store import Store


def test_twin_parts_publish_the_same_thumbnail_at_once(tmp_path):
    data = b"RIFF" + os.urandom(4096)
    names, errors = [], []
    gate = threading.Barrier(8)

    def go():
        try:
            gate.wait()
            names.append(assets.publish_bytes(data, ".webp", tmp_path))
        except Exception as e:  # noqa: BLE001 - collected and asserted below
            errors.append(e)

    ts = [threading.Thread(target=go) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors and len(set(names)) == 1
    dest = assets.cas_path(tmp_path, names[0])
    assert dest.read_bytes() == data
    assert not list(dest.parent.glob("*.tmp"))


def test_a_replace_that_loses_the_race_keeps_the_winner(tmp_path, monkeypatch):
    data = b"same bytes"
    name = f"{__import__('hashlib').sha256(data).hexdigest()}.webp"
    dest = assets.cas_path(tmp_path, name)
    real = os.replace

    def racing(src, dst):  # the other worker's file lands first, then Windows refuses ours
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        Path(dst).write_bytes(data)
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(assets.os, "replace", racing)
    assert assets.publish_bytes(data, ".webp", tmp_path) == name
    assert dest.read_bytes() == data and not list(dest.parent.glob("*.tmp"))
    # a failure with nothing published is still an error
    monkeypatch.setattr(assets.os, "replace", lambda s, d: (_ for _ in ()).throw(PermissionError(5, "denied")))
    with pytest.raises(PermissionError):
        assets.publish_bytes(b"other", ".webp", tmp_path)
    monkeypatch.setattr(assets.os, "replace", real)


def test_a_failed_render_is_marked_and_retried(tmp_path, monkeypatch):
    from mfgr import pipeline
    from mfgr.model import PartInput

    svc = Service(store=Store(tmp_path / "db"), data_dir=tmp_path / "data", stages=fake_stages(),
                  drawing_checker=passing_checker, use_pool=False)
    ids = []
    for i in range(4):
        part = PartInput(part_number=f"SYN-{i}", step_path=str(svc.data_dir / "x.step"))
        d = pipeline.run(part, svc.draft_dir(f"d{i}"), fake_stages(), draft_id=f"d{i}")
        svc.store.insert_draft(d)
        ids.append(d.id)
    svc.index.backfill_basic()
    ok = {"glb": "a" * 64 + ".glb", "thumb_light": "b" * 64 + ".webp", "thumb_dark": "c" * 64 + ".webp",
          "svg": "d" * 64 + ".svg"}
    svc.index.set_assets_only(ids[0], ok)  # complete
    svc.index.set_assets_only(ids[1], {**ok, assets.THUMB_ERROR: "RuntimeError"})  # the render failed
    svc.index.set_assets_only(ids[2], {"glb": ok["glb"], "svg": ok["svg"]})  # model without thumbnails
    svc.index.set_assets_only(ids[3], {"svg": ok["svg"]})  # no model (a bought item): nothing to render
    svc.store._db.execute("UPDATE draft_index SET gate_pending = 0")
    assert sorted(missing_derive_ids(svc.store)) == sorted([ids[1], ids[2]])

    # build_assets marks a render that raised, so the pass above picks it up
    d = svc.store.get_draft(ids[0])
    glb = tmp_path / "m.glb"
    import numpy as np

    assets.write_glb(glb, np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype=np.float32),
                     np.array([[0, 1, 2]], dtype=np.uint32))
    d = d.model_copy(update={"geometry": d.geometry.model_copy(update={"glb_path": str(glb)})})

    def boom(*a, **k):
        raise RuntimeError("renderer crashed")

    (tmp_path / "out").mkdir()
    monkeypatch.setattr(assets, "render_thumb", boom)
    m = assets.build_assets(d, tmp_path / "out", tmp_path / "store")
    assert m[assets.THUMB_ERROR] == "RuntimeError" and assets.thumbs_missing(m)
    monkeypatch.undo()
    m = assets.build_assets(d, tmp_path / "out", tmp_path / "store")
    assert assets.THUMB_ERROR not in m and not assets.thumbs_missing(m)


def _lum(c):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(float(x)) for x in c[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def test_dark_thumbnail_of_a_thin_part_reads_on_the_dark_card():
    """Every opaque pixel of a thin plate's dark thumbnail is at least 3:1 against the dark
    card it sits on (thin parts used to come out near black)."""
    import io

    import numpy as np
    from PIL import Image

    # a 100 x 60 x 1.5 plate: mostly edge-on faces and a top face turned from the key light
    x, y, z = 100.0, 1.5, 60.0
    v = np.array([[a, b, c] for a in (0, x) for b in (0, y) for c in (0, z)], dtype=float)
    t = np.array([(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6),
                  (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)])
    img = Image.open(io.BytesIO(assets.render_thumb(v, t, dark=True))).convert("RGBA")
    px = np.asarray(img).reshape(-1, 4)
    solid = px[px[:, 3] == 255]
    assert len(solid) > 100
    card = _lum(assets.DARK_CARD)
    worst = min((_lum(c) + 0.05) / (card + 0.05) for c in np.unique(solid[:, :3], axis=0))
    assert worst >= 3.0, worst
