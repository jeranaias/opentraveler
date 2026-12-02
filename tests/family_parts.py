"""Synthetic models for the process-family tests: made-up round sizes, built in code."""

from __future__ import annotations

from pathlib import Path


def sandwich_rib(path: Path, length: float = 300.0, width: float = 80.0, skin: float = 0.5, core: float = 5.0,
                 holes: int = 3, hole_dia: float = 30.0) -> Path:
    """A flat sandwich rib, one STEP with three bodies (skin / core / skin), with a row of
    lightening holes through the stack."""
    from build123d import Box, Compound, Cylinder, Location, export_step

    bodies = []
    z = 0.0
    for t in (skin, core, skin):
        b = Box(length, width, t).moved(Location((0, 0, z + t / 2)))
        pitch = length / (holes + 1)
        for i in range(holes):
            x = -length / 2 + pitch * (i + 1)
            b = b - Cylinder(hole_dia / 2, t * 3).moved(Location((x, 0, z + t / 2)))
        bodies.append(b)
        z += t
    export_step(Compound(children=bodies), str(path))
    return path


def plate(path: Path, length: float = 120.0, width: float = 60.0, t: float = 4.0, hole_dia: float = 8.0) -> Path:
    """A plain plate with two holes (a printed bracket, a bought-part envelope)."""
    from build123d import Box, Cylinder, Location, export_step

    b = Box(length, width, t)
    for x in (-length / 3, length / 3):
        b = b - Cylinder(hole_dia / 2, t * 3).moved(Location((x, 0, 0)))
    export_step(b, str(path))
    return path


def kit(path: Path, n: int = 4, length: float = 200.0, size: float = 6.0) -> Path:
    """A kit of n separate bars side by side (bought strips), one STEP."""
    from build123d import Box, Compound, Location, export_step

    bars = [Box(length, size, size / 4).moved(Location((0, i * 3 * size, 0))) for i in range(n)]
    export_step(Compound(children=bars), str(path))
    return path


def dome_shell(path: Path, radius: float = 60.0) -> Path:
    """An open hemispherical shell modelled as a surface only (no solid body), as a moulded
    part is often modelled: the mould face."""
    from build123d import GeomType, Plane, Sphere, export_step

    cap = Sphere(radius).split(Plane.XY)
    face = [f for f in cap.faces() if f.geom_type != GeomType.PLANE][0]
    export_step(face, str(path))
    return path


def tube(path: Path, length: float = 600.0, od: float = 100.0, wall: float = 1.0) -> Path:
    from build123d import Cylinder, export_step

    t = Cylinder(od / 2, length) - Cylinder(od / 2 - wall, length + 2)
    export_step(t, str(path))
    return path


def unit_with_arm(path: Path) -> Path:
    """A bought unit modelled as two unlike bodies (a case and an arm on top), one STEP."""
    from build123d import Box, Compound, Location, export_step

    case = Box(40.0, 20.0, 30.0)
    arm = Box(30.0, 6.0, 2.0).moved(Location((0, 0, 16.0)))
    export_step(Compound(children=[case, arm]), str(path))
    return path


def crossing_set(path: Path, n: int = 3) -> Path:
    """A bought set of n like strips laid across each other (their envelopes overlap)."""
    from build123d import Box, Compound, Location, export_step

    bars = [Box(200.0, 6.0, 1.5).moved(Location((0, 0, i * 1.5), (0, 0, 1), 30.0 * i)) for i in range(n)]
    export_step(Compound(children=bars), str(path))
    return path
