"""Reproducer tests for REM-OT-2229, REM-OT-2227, REM-OT-2228, REM-OT-2230.

Target module: examples/hero/sheet_enclosure.py

Each test asserts the *safe* behaviour that should hold after the fix.
All four tests are expected to FAIL on the current buggy code.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Ensure the examples/hero directory is importable
# ---------------------------------------------------------------------------
_HERO_DIR = Path(__file__).resolve().parent.parent / "examples" / "hero"
if str(_HERO_DIR) not in sys.path:
    sys.path.insert(0, str(_HERO_DIR))

import sheet_enclosure  # noqa: E402


# ===================================================================
# REM-OT-2229 L58 — Second fillet pass re-selects edges on an
# already-filleted shape; edge identity may shift.
#
# The bends_seq helper calls _bend_edges twice: once for the outer
# radius (RI+T = 3.0) and once for the inner radius (RI = 1.5).
# After the first fillet the shape topology changes, so the second
# call to _bend_edges may pick up wrong or missing edges.
#
# Fix: collect and assert edge counts per radius before each fillet
# pass so that silent drops are caught.
# ===================================================================


class TestFilletEdgeIdentity:
    """REM-OT-2229: edge counts must be stable across fillet passes."""

    def test_bend_edges_returns_expected_count_for_outer_radius(self):
        """_bend_edges on the raw (pre-fillet) box should find edges at
        every target location for the outer radius (RI + T = 3.0).
        After the first fillet, the second call must still find the
        correct inner-radius edges — not stale or shifted ones."""
        # Build the raw box assembly (no fillets yet)
        from build123d import Box, BuildPart, Locations, Mode, Pos

        T = sheet_enclosure.T
        RI = sheet_enclosure.RI
        L = sheet_enclosure.L
        W = sheet_enclosure.W
        H = sheet_enclosure.H
        FL = sheet_enclosure.FL

        with BuildPart() as p:
            with Locations(Pos(0, 0, T / 2)):
                Box(L, W, T)
            for sy in (1, -1):
                with Locations(Pos(0, sy * (W / 2 - T / 2), H / 2)):
                    Box(L, T, H)
                with Locations(Pos(0, sy * (W / 2 - FL / 2), H - T / 2)):
                    Box(L, FL, T)
        raw = p.part

        # Before any fillet, _bend_edges should find edges at both radii
        sel = sheet_enclosure._bend_edges(raw)
        outer_r = RI + T  # 3.0
        inner_r = RI      # 1.5

        assert outer_r in sel, (
            "No edges found for outer bend radius on raw shape"
        )
        assert inner_r in sel, (
            "No edges found for inner bend radius on raw shape"
        )

        outer_count_before = len(sel[outer_r])
        inner_count_before = len(sel[inner_r])

        # Apply the first fillet pass (outer radius)
        from build123d import fillet

        filleted = fillet(sel[outer_r], outer_r)

        # Re-select edges on the filleted shape
        sel_after = sheet_enclosure._bend_edges(filleted)

        # The inner-radius edges must still be present and the count
        # must not have silently dropped or shifted.
        assert inner_r in sel_after, (
            "Inner-radius edges disappeared after outer fillet pass — "
            "edge identity shifted on the already-filleted shape"
        )
        inner_count_after = len(sel_after[inner_r])

        assert inner_count_after == inner_count_before, (
            f"Inner edge count changed from {inner_count_before} to "
            f"{inner_count_after} after outer fillet — edges were "
            f"re-selected on a mutated topology"
        )


# ===================================================================
# REM-OT-2227 L82 — Fan grille holes cut through base plate only;
# no guard that grille fits within the base footprint.
#
# The grille is centred at cx=50 with a hex pattern extending up to
# 16.5 mm from centre, plus 2.0 mm hole radius.  If the base plate
# is too small the holes will fall outside the material.
#
# Fix: assert containment before the extrude call.
# ===================================================================


class TestGrilleContainment:
    """REM-OT-2227: grille holes must be fully contained in the base plate."""

    def test_grille_holes_fit_within_base_footprint(self):
        """Every grille hole (including its radius) must lie within the
        base plate footprint (L x W centred at origin)."""
        L = sheet_enclosure.L
        W = sheet_enclosure.W
        T = sheet_enclosure.T
        cx = 50.0
        pitch = 5.5
        hole_r = 2.0  # grille hole radius

        grille = []
        for j in range(-4, 5):
            for i in range(-4, 5):
                x = (i + 0.5 * (j % 2)) * pitch
                y = j * pitch * math.sqrt(3) / 2
                if math.hypot(x, y) <= 16.5:
                    grille.append((cx + x, y))

        assert len(grille) > 0, "Grille pattern is empty — check parameters"

        for px, py in grille:
            # X bounds: base plate spans -L/2 .. +L/2
            assert abs(px) + hole_r <= L / 2, (
                f"Grille hole at ({px:.2f}, {py:.2f}) with r={hole_r} "
                f"exceeds base plate X extent (±{L / 2})"
            )
            # Y bounds: base plate spans -W/2 .. +W/2
            assert abs(py) + hole_r <= W / 2, (
                f"Grille hole at ({px:.2f}, {py:.2f}) with r={hole_r} "
                f"exceeds base plate Y extent (±{W / 2})"
            )

    def test_fan_mounting_holes_fit_within_base_footprint(self):
        """The four M3 fan mounting holes at (cx ± 16, ± 16) with r=1.7
        must also be inside the base plate."""
        L = sheet_enclosure.L
        W = sheet_enclosure.W
        cx = 50.0
        fan_hole_r = 1.7
        offsets = [(cx + sx * 16, sy * 16) for sx in (1, -1) for sy in (1, -1)]

        for px, py in offsets:
            assert abs(px) + fan_hole_r <= L / 2, (
                f"Fan mounting hole at ({px:.2f}, {py:.2f}) exceeds "
                f"base plate X extent (±{L / 2})"
            )
            assert abs(py) + fan_hole_r <= W / 2, (
                f"Fan mounting hole at ({px:.2f}, {py:.2f}) exceeds "
                f"base plate Y extent (±{W / 2})"
            )


# ===================================================================
# REM-OT-2228 L107 — No unit metadata or coordinate-frame annotation
# emitted alongside STEP output.
#
# Fix: save() (or __main__) should write a companion <name>.meta.json
# with {"units": "mm", "frame": "Z-up", "material": "5052-H32",
# "thickness": 1.5}.
# ===================================================================


class TestMetaJsonCompanion:
    """REM-OT-2228: STEP export must be accompanied by metadata."""

    def test_save_emits_companion_meta_json(self):
        """After calling save(), a <name>.meta.json file must exist
        next to the .step file with the required metadata keys."""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            part = sheet_enclosure.build()
            step_path = sheet_enclosure.save(part, sheet_enclosure.NAME, out_dir)

            meta_path = step_path.with_suffix("").with_suffix(".meta.json")
            # Also check the simpler pattern: same stem + .meta.json
            if not meta_path.exists():
                meta_path = step_path.parent / f"{sheet_enclosure.NAME}.meta.json"

            assert meta_path.exists(), (
                f"No companion .meta.json found next to {step_path}. "
                f"Expected metadata file with units, frame, material, "
                f"and thickness."
            )

            meta = json.loads(meta_path.read_text())
            assert meta.get("units") == "mm", (
                f"meta.json units should be 'mm', got {meta.get('units')!r}"
            )
            assert meta.get("frame") == "Z-up", (
                f"meta.json frame should be 'Z-up', got {meta.get('frame')!r}"
            )
            assert meta.get("material") == "5052-H32", (
                f"meta.json material should be '5052-H32', "
                f"got {meta.get('material')!r}"
            )
            assert meta.get("thickness") == 1.5, (
                f"meta.json thickness should be 1.5, "
                f"got {meta.get('thickness')!r}"
            )


# ===================================================================
# REM-OT-2230 L107 — Unsanitized CLI argument used as filesystem
# output path.
#
# The __main__ block passes sys.argv[1] directly to save() without
# any path confinement.  If exposed to an untrusted caller this
# allows arbitrary directory writes.
#
# Fix: resolve the argument and confine it to a fixed allowed base,
# rejecting absolute or traversal paths.
# ===================================================================


class TestCliPathSanitization:
    """REM-OT-2230: CLI output path must be sanitized against traversal."""

    def test_traversal_path_is_rejected(self):
        """Passing a path with directory traversal (e.g. '../../etc')
        as the CLI argument must be rejected rather than silently used."""
        script = _HERO_DIR / "sheet_enclosure.py"
        assert script.exists(), f"Script not found at {script}"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a sandbox subdirectory to act as the allowed base
            base = Path(tmpdir) / "sandbox"
            base.mkdir()

            # Attempt a traversal attack via CLI argument
            traversal_arg = "../../etc/evil"

            # Run the script with the traversal path, capturing output
            result = subprocess.run(
                [sys.executable, str(script), traversal_arg],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=str(base),
            )

            # The script should either:
            # 1. Exit with a non-zero code and print an error about the
            #    path being rejected, OR
            # 2. Not write anything outside the sandbox.
            #
            # On the current buggy code it will succeed (exit 0) and
            # write to an arbitrary location — this test should fail.
            if result.returncode == 0:
                # Check if anything was written outside the sandbox
                # by looking for the evil directory
                evil_path = (base / traversal_arg).resolve()
                assert not evil_path.exists(), (
                    f"Traversal path {traversal_arg!r} was accepted and "
                    f"wrote to {evil_path}. CLI argument must be "
                    f"sanitized to prevent directory traversal."
                )
            # If returncode != 0, the script rejected the path — that's
            # the desired behaviour, so the test passes.

    def test_absolute_path_is_rejected(self):
        """Passing an absolute path as the CLI argument should be
        rejected or confined to an allowed base directory."""
        script = _HERO_DIR / "sheet_enclosure.py"
        assert script.exists(), f"Script not found at {script}"

        with tempfile.TemporaryDirectory() as tmpdir:
            abs_path = str(Path(tmpdir) / "absolute_output")

            result = subprocess.run(
                [sys.executable, str(script), abs_path],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=tmpdir,
            )

            # If the script accepts absolute paths without confinement,
            # the output directory will be created outside any sandbox.
            # The fix should either reject absolute paths or confine
            # them to a known base.
            if result.returncode == 0:
                out = Path(abs_path)
                # If it wrote successfully, the script accepted an
                # arbitrary absolute path — this is the bug.
                # A proper fix would reject or confine this.
                # We check for evidence of a confinement mechanism
                # by looking for error output or a confined subdirectory.
                stderr_lower = result.stderr.lower()
                stdout_lower = result.stdout.lower()
                rejected = (
                    "reject" in stderr_lower
                    or "reject" in stdout_lower
                    or "not allowed" in stderr_lower
                    or "not allowed" in stdout_lower
                    or "invalid" in stderr_lower
                    or "invalid" in stdout_lower
                    or "outside" in stderr_lower
                    or "outside" in stdout_lower
                )
                assert rejected or not out.exists(), (
                    f"Absolute path {abs_path!r} was accepted without "
                    f"confinement. CLI should reject or sandbox "
                    f"absolute paths."
                )
