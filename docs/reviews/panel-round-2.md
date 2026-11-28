# Expert panel review, round 2

- **Reviewed:** origin/main at 3d5148f, against the round-1 gap list ([panel-round-1.md](panel-round-1.md)). The code was read only; nothing changed except two docs, listed at the end.
- **New on main since round 1:**
  - the drawing generator through review round 8;
  - Carbon master data, stock line, outside processing, approval record, documents and location (G005, G016-G019);
  - identity, roles, reasons and re-draft merges in the API, web and MCP (G006, G020, G033);
  - the panel exports and shop I/O;
  - the testbench deadlock fix.
- **Not yet on main:** branch `fix/routing-realism` (ebcce5a), whose full suite is still running. It carries:
  - setup and characteristic cuts;
  - weldment fail-safe and gussets;
  - DRF and datums;
  - patterns as one row;
  - no derived decimals;
  - slot and cutout detection;
  - the G001 test.

  The gaps that depend on it are marked **pending fix/routing-realism**, not open. They are re-reviewed when it merges.
- **Tests run (test machine, targeted):** `test_exports`, `test_shopio`, `test_api_exports`, `test_api_approval`, `test_carbon_db_mapping`: **39 passed**. The exports still work with the new identity and approval layer.

## Verdict

The trust layer that kept the panel away in round 1 is mostly fixed.
- **QM-5 / SEC-1, closed.** Approvals now need a signed-in approver (proxy mode), a reason per accepted line, and their own confirmation for critical lines.
- **ERP-1, closed.** The ERP admin's blocker is gone: master data is mapped, never rewritten.
- **QM-4 / OPS-2, closed.** FAI forms and travelers are on main.

What still keeps a skeptical shop from production use:
- **The routing and plan accuracy:** setups, datums, the 1:1 between plan and balloons, and print tolerances. All of it is waiting on fix/routing-realism.
- **The drawings:** 2 of 8 hero sheets pass (pump hub and spindle shaft; round 7/8 re-gate). The other six fail.
- **Inch mode** is still missing on the drawing and in the UI.
- **The production Carbon path.** The HTTP API, which is what a carbon.ms customer uses, still writes no stock line and attaches no documents. All the release evidence is from the direct-database test backend.

## Round-1 gaps: status

Status values:
- **closed:** verified on main;
- **partly:** some of it is fixed, the rest stays open;
- **open:** not addressed yet;
- **pending:** depends on fix/routing-realism.

| Gap | Area | Sev | Round-1 gap (short) | Status | Evidence / what remains |
|---|---|---|---|---|---|
| G001 | inspection + drawing | blocker | Print tolerances don't reach the plan; plan and drawing disagree (OT-1001 H7 bores ±0.15, "0 critical" in Carbon) | **pending fix/routing-realism** | Main has `inspection/drawing_tolerances.py` (engineer tolerances from the part meta into the plan, fits with limits). The G001 cross-check test is on the branch. The hero Carbon evidence is still the 95-characteristic OT-1001 release (`docs/status/carbon_db.json`); re-release after the merge (G050). |
| G002 | drawing | blocker | 0/11 sheets pass | **partly** | Round 7/8: pump hub (OT-1007) and spindle (OT-1004) PASS (0/0/1 linter, 0/0/2 visual). Heatsink is blocked on two inspection-plan rows; gearbox 0/6/4, enclosure 0/3/1, robot bracket 0/10/2, quad 0/11/2 and welded 0/14/2 fail. Still open for 6 of 8. |
| G003 | inspection + drawing | blocker | No datum reference frame | **pending fix/routing-realism** | DRF and datums are on the branch. Main draws datum symbols and frames on the passing turned parts (`drawing/gdt.py`). |
| G004 | routing | blocker | Setup plan over-counts clampings (496 min on OT-1001) | **pending fix/routing-realism** | Setup cuts are on the branch. |
| G005 | carbon | blocker | Release rewrote Carbon work-center name and rates | **closed** | `carbon/mapping.py`: an admin-owned map (`MFGR_CARBON_MAPPING`). Differences are reported as warnings and never written; creation needs `create_missing`, off by default. A release refuses to run when records are missing. The db and http backends both follow it (cc280df, 8287100), tested in `test_carbon_db_mapping`. |
| G006 | api + web | blocker | Approval integrity: free-text identity, empty-PATCH confirm, accept-all, no roles | **closed** | `api/auth.py` proxy mode (`MFGR_AUTH_HEADER`, `MFGR_AUTH_PROXY_SECRET`), reviewer and approver roles, and every route requires identity. A confirm-unchanged needs a reason; accept needs a reason; critical lines, print-required lines and the drawing need `confirm: true` with their own reason. The audit records mode and roles. Web: `/me`, a per-line confirmation dialog. Remaining: separation of duties (new G047). |
| G007 | inspection + drawing | blocker | The plan (95) does not map 1:1 to balloons (about 36) | **pending fix/routing-realism** | Patterns-as-one-row and characteristic cuts are on the branch. Main already has `inspection/patterns.py`, shared by the drawing and the plan. |
| G008 | deployment | blocker | No auth/TLS, LAN-exposed, build needs internet | **partly** | Closed so far: localhost bind; proxy-mode auth in code; offline-bundle and proxy docs (on-prem-itar.md, updated this round to the built proxy mode). Open: signed release images and an SBOM, and a tested proxy recipe file (Caddy or nginx) in the repo. |
| G009 | drawing, inspection, web | blocker | mm only | **open** (exports done) | `PartGeometry.units` is still `Literal["mm"]`, web `types.ts` units are `"mm"`, and drawing notes say millimetres. Exports and shop CSV take inches. Plan in docs/units-imperial.md. |
| G010 | routing | blocker | Shop's own work centers get default physics (0 kW = no power limit) | **pending fix/routing-realism** | `WorkCenter.physics` and the CSV import are on main; `routing/shop.py: wc_data` does not read them yet. |
| G011 | exports | blocker | No AS9102 forms | **closed** | Merged (a917dc8). |
| G012 | exports | blocker | No traveler | **closed** | Merged. |
| G013 | calibration input | blocker | No history ingestion | **closed** | `mfgr.shopio`, `MFGR_HISTORY_FILE` merged. |
| G014 | docs | major | No pilot path | **closed** | docs/pilot-playbook.md |
| G015 | docs | major | No shop-setup guide | **closed** | docs/shop-setup.md |
| G016 | carbon | major | No stock line in the make method | **partly** (closed for the DB backend; HTTP is G045) | DB: one `methodMaterial` line from the mapped Material item, with quantity per part by unit of measure, tagged and read back. HTTP: not written, because `createMethodMaterial` has not been checked against a live spec. |
| G017 | carbon | major | Outside processing released with 0 time and no supplier | **closed** | Supplier process, lead time, minimum and unit cost from the mapping or Carbon's supplier process. Unknown values are NULL and flagged, never 0. HTTP sends what the mapping has and warns for the rest. |
| G018 | carbon | major | No drawing/STEP in Carbon; approver and hash not in Carbon | **partly** | DB: `customFields.mfgr.approval` (approver, time, draft id, sha256), read back; STEP uploaded to the item's Files, MD5-deduped, names and sizes read back. Open: the hero release predates the drawing merge, so no drawing PDF is attached in the evidence yet (G050). HTTP: no documents, and the approval only goes into a customer-defined custom field (G045). |
| G019 | carbon | major | Multi-site: first location by name | **closed** | `location_id` in the mapping; with several locations a release refuses to pick. |
| G020 | api | major | Answering a question discards line edits | **closed** | Edited values are kept across re-drafts. A conflicting re-draft value raises a merge (`before`, `engineer`, `redrafted`) that blocks approval until it is resolved. Merge panel in the web. |
| G021 | inspection | major | Sampling: first+last and an AQL placeholder | **open** | No sampling tables in `inspection/plan.py`. |
| G022 | inspection | major | Gauges ignore the shop's crib and calibration status | **open** | |
| G023 | exports | major | No CMM export | **closed (partial, as stated in round 1)** | QIF characteristics; datum frame and feature nominals wait on G003. |
| G024 | exports | major | No quote numbers | **closed** | Material and OSP prices are tracked in G025. |
| G025 | routing + model | major | No material prices, stock catalog or OSP price lists; stock disagrees with the part meta | **open** | The Carbon mapping now carries the OSP unit cost and lead time, which helps purchasing, but the quote and the shop config still have no material price or stock catalog. |
| G026 | routing | major | Ops aren't instructions (workholding, zero, tools, NC program number) | **open** | |
| G027 | routing | major | 5-axis not classified 3+2 / simultaneous | **open** | |
| G028 | drawing + inspection | major | General tolerance scheme home-made metric | **open** | The drawing prints the shop block from `inspection/tolerances.py`; there is no ISO 2768 or inch decimal-place option. |
| G029 | drawing | major | Title block unsigned; no export-control/CUI marking | **open** | `drawing/titleblock.py` lines 96-100: DRAWN / CHECKED / APPROVED are left empty. No marking fields. |
| G030 | geometry + drawing | major | No weldments/assemblies; no flat pattern | **partly pending** | The weldment fail-safe and gussets are on the branch. The sheet-metal flat pattern stays open. |
| G031 | docs + api | major | No revision/ECO flow | **partly** | Doc done. Reasons now exist on every edit, confirm and accept. Still open: ECO number and effectivity on a new revision, a revision diff endpoint, and a partial-FAI list. |
| G032 | docs | major | How edits feed calibration | **closed** | |
| G033 | mcp | major | MCP approve took a name string | **closed** | MCP tools act as the session identity, with no name arguments; approve takes accept items with reasons (da7fdc9). |
| G034 | web | major | No UI for exports, shop CSV, history import, calibration status or revision diff | **open** | No export buttons in `web/src`. The endpoints exist (`/drafts/{id}/exports/...`). |
| G035 | web + api | major | No batch upload | **open** | |
| G036 | docs (README) | major | "Provably right" framing; no responsibility statement | **partly** | The site README no longer says "provably right". There is still no sentence saying the approving engineer owns the content (CONTRACTS keeps "provably right" as an internal rule, which is fine there). |
| G037 | deployment | major | ITAR / air-gap undocumented | **closed** | on-prem-itar.md, updated this round for the built proxy mode and the storage-key warning. |
| G038 | api | minor | Secrets only via env | **open** | No `*_FILE` support. The Carbon storage key now also lives in a secrets file on the test instance. |
| G039 | api | minor | Audit stays in SQLite | **partly** | Audit rows now carry mode, roles and reason. There is still no JSONL/syslog exporter beyond `GET /drafts/{id}/audit`. |
| G040 | carbon | minor | No queue/move/wait times | **open** | OSP lead time is now set (G017). |
| G041 | web | minor | Setup labels repeat across machines | **open** | `web/src/setups.ts` unchanged. |
| G042 | routing | minor | Assumed cutting data hidden | **open** | |
| G043 | exports | minor | QIF not XSD-validated | **open** | |
| G044 | carbon | minor | Item defaults fixed | **open** | |

**Tally (44 gaps):**
- 15 closed;
- 7 partly closed;
- 5 pending fix/routing-realism;
- 1 partly pending (G030);
- 16 open.

## New gaps (round 2)

| Gap | Area | Sev | Who says it | Gap | Why it matters | Fix |
|---|---|---|---|---|---|---|
| G045 | carbon | major | ERP admin, estimator | The **production path** (the HttpBackend, the only one a carbon.ms customer can use) writes no stock line, attaches no documents, and records the approval only in a customer-defined custom field on each operation. Every number in `carbon_db.json` comes from the direct-database test backend. | A hosted-Carbon shop gets jobs with no material and no drawing in the ERP, the two things the floor and purchasing look for. The evidence overstates what they will see. | Verify `items/createMethodMaterial` against a live API spec (a trial or paid instance) and write the stock line. Find a supported document path (a signed upload or a documents operation). Until then, label the status and site evidence "DB test backend" and list the HTTP gaps beside it. |
| G046 | carbon / security | minor | IT/security | Document upload on the test instance uses Carbon's storage **service-role key**, which bypasses RLS. | If someone copies the test configuration into production, a superuser key ends up on the app box. | The backend refuses a service-role key unless it is explicitly marked as a test instance. Docs warn about it (added to on-prem-itar.md this round). Prefer a scoped upload credential. |
| G047 | api | major | Quality manager | **No separation of duties.** An approver may approve a draft they edited themselves; in local mode one person holds every role. | Many AS9100 quality manuals, and some customer flow-downs, require independent review of inspection plans. | An optional `MFGR_INDEPENDENT_APPROVAL=1`: the approver must not be the uploader or the author of any routing or inspection edit since the last approval. Optionally, split the sign-off: quality signs the plan, the ME signs the routing. |
| G048 | exports | minor | Quality manager, ops manager | Exports are not audited, and a traveler carries no print control: printed by, printed at, approval hash on the face, superseded check. | Uncontrolled copies of travelers and FAI forms are a classic audit finding; a reprint after a new revision must be detectable. | An audit row per export (user, kind, units, content hash). A traveler footer with the print timestamp and user, plus a "superseded" watermark when the draft has a newer revision. (My area; held because this round is read-only for code.) |
| G049 | docs / status | minor | Shop owner | The testbench headline status is held until the rerun after the accuracy fixes (3d5148f). The site badge points at `status/testbench.json`. | A badge pointing at a missing or held file reads as broken, or as hidden results. | After the rerun, publish the file. Until then, have the badge show "pending rerun" rather than 404. |
| G050 | carbon / status | minor | Quality manager | The hero release evidence (OT-1001: 95 characteristics, no drawing attached, 2 open flags) predates both the drawing merge and fix/routing-realism. | The README screenshot and status are the first things a skeptic checks. | After fix/routing-realism merges, re-release OT-1001 and update `carbon_db.json`: the characteristic count, the critical count (the H7 bores), the drawing PDF attached and the remaining flags. |

## Priority for the next round

1. Merge fix/routing-realism, then re-review G001, G003, G004, G007, G010 and G030 against the re-released OT-1001 (G050).
2. Drawings: the remaining 6 hero sheets (G002), starting with the heatsink once its two plan rows are fixed.
3. The production Carbon path (G045), so the evidence matches what a hosted-Carbon customer gets.
4. Inch mode on the drawing and UI (G009) and a tolerance scheme choice (G028): the US-shop blocker.
5. Separation of duties (G047) and title-block signing / markings (G029): the aerospace and defense blockers.
6. Exports and CSV upload in the web (G034).

## Fixed after the round-2 review (this branch)

- **G048, closed.**
  - Every API export writes an audit row: user, identity mode and roles, kind, units, file SHA-256, approval hash and superseded-by.
  - The traveler footer carries printed at and printed by.
  - AS9102 Form 1 gets an "Exported" row.
  - A superseded draft exports with a SUPERSEDED watermark or stamp naming the newer revision, which takes priority over NOT APPROVED.
  - Tests: `test_exports`, `test_api_exports`.
- **G036, closed.**
  - The approve dialog says: "By approving, you take responsibility for this routing, inspection plan and drawing as released."
  - QUICKSTART's review rules state that the approver owns the approved content, and that `ready` means the automated checks passed.

## Changed on this branch in round 2 (docs only)

- `docs/on-prem-itar.md`:
  - the access-control section now describes the built proxy mode (`MFGR_AUTH_HEADER`, `MFGR_AUTH_PROXY_SECRET`, role groups or a static map) in place of the hand-written authenticator snippet;
  - the MCP note is updated;
  - a warning against the storage service-role key in production (G046) is added;
  - the checklist is updated.
- `docs/reviews/panel-round-2.md`: this file.
