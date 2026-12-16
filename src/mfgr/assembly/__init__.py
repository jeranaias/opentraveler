"""Assemblies, the way a shop builds them.

A product goes from a parts list to a buildable, kittable, signable plan:

* :mod:`.model`: assembly items, indented BOM lines, EBOM and MBOM, consumables, fixtures,
  assembly operations, inspection points, questions, serials and their travelers;
* :mod:`.bom_io`: indented BOM import (CSV / XLSX / JSON), build-sequence import and
  placements read from an assembly STEP;
* :mod:`.mbom`: MBOM edits (regroup, phantom, add a consumable or fixture, quantity), each
  logged with a reason, and the EBOM <-> MBOM diff;
* :mod:`.propose`: a geometry-only, deterministic build-order proposer used when no
  build sequence has been imported;
* :mod:`.draft`: the assembly routing, kits and the open questions;
* :mod:`.checks`: consumption, quantities, sub-assembly order, fixtures, mass / CG and
  inspection-point checks;
* :mod:`.rollup`: hours by work centre, cost, critical-path lead time, mass and CG;
* :mod:`.render`, :mod:`.drawing`, :mod:`.docs`: the assembly drawing, kitting sheets, the
  work-instruction booklet and the traveler packet;
* :mod:`.release`: the MBOM as make methods with sub-components, read back and compared;
* :mod:`.service`: storage, edits, approval, release and serials for the API.

People approve everything; agents may draft and propose. Approval, gate waiver,
and release are human-only operations enforced at the API boundary: the caller is
resolved through ``mfgr.api.auth.acting`` and ``mfgr.api.assembly._who`` and must hold
the approver role, which agent credentials are not given. Names are never used to guess
a machine actor; :mod:`.service` refuses only the app's own placeholder identities
(``mfgr.model.RESERVED_ACTORS``) and script paths.
"""
