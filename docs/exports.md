# Exports: FAI forms, traveler, QIF, quote, print files

All exports read an existing draft. They compute nothing new: every number on them comes from the draft and the shop config. Add `?units=in` for inches (limits converted and rounded inward; see [units-imperial.md](units-imperial.md)).

| Export | API | File | Library |
|---|---|---|---|
| AS9102 Forms 1-3 | `GET /drafts/{id}/exports/fai` | `<PN>_rev<R>_AS9102.xlsx` (sheets Form 1, Form 2, Form 3, Warnings) | openpyxl (MIT) |
| Shop-floor traveler | `GET /drafts/{id}/exports/traveler` | `<PN>_rev<R>_traveler.pdf` | reportlab (BSD) |
| QIF 3 characteristics | `GET /drafts/{id}/exports/qif` | `<PN>_rev<R>.qif` | stdlib |
| Quote sheet | `GET /drafts/{id}/exports/quote` | `<PN>_rev<R>_quote.csv` | stdlib |
| Print files (printed parts) | `GET /drafts/{id}/exports/print` | `<PN>_rev<R>_print.zip` (STL, `plate_NN.3mf`, `plates.json`) | stdlib (+ build123d to mesh) |

From the command line, on a `draft.json` that the pipeline wrote:

```sh
python -m mfgr.exports out/drafts/<id>/draft.json --out exports/ --units in --shop shop.json
```

## Unapproved drafts

Every export works on a draft in review, because quality wants to see the FAI forms before approving, but it is marked:
- **traveler:** a red NOT APPROVED watermark on every page, and the reason in the header;
- **FAI forms:** a red stamp row on each sheet, and the first warning;
- **approved drafts:** the approver, the time and the first 12 characters of the signed content hash.

## Print control and audit

Every export through the API is written to the draft's audit trail. Each audit row records:
- who exported it, and how they were identified;
- the kind and the units;
- the file's SHA-256;
- the approval hash;
- whether the draft was superseded.

The documents carry the same control:
- the traveler footer on every page: printed at, printed by, draft id and approval hash;
- AS9102 Form 1: an "Exported" row.

A draft that a newer revision has replaced exports with a SUPERSEDED watermark (traveler) or stamp (FAI forms), naming the newer revision. That stamp takes priority over NOT APPROVED, because a superseded plan is never the plan to work to.

## AS9102

- **Form 1:** filled from the draft: part number, name, revision, drawing number and revision (default: the part's), and the manufacturing process reference (routing and hash). Left blank for you: serial number, FAI report number, organization, supplier code, PO and signatures.
- **Form 2:** the material and every outside process in the routing. Specification numbers are picked out of the material and finish text (MIL-, AMS, ASTM, ISO, SAE, QQ-). Where none is found, the row says "enter the process specification". Supplier codes and cert numbers are for you to fill.
- **Form 3:** one row per characteristic.
  - The number is the drawing balloon when the characteristic is ballooned, otherwise its id.
  - The reference location is the view and balloon.
  - The designator is "Key" for critical characteristics.
  - The requirement is shown as nominal and tolerance, and supplementary columns give the lower and upper limits, unit, gauge, sampling, op and characteristic id.
  - Pass measured results in code (`build_forms(..., results={"C004": 30.012})`) and each row is judged accept or REJECT against the limits.
  - A characteristic that is not on the drawing is listed in Warnings. That is an FAI finding to fix, not to hide.

## Traveler

The traveler has a header, an operation table and a checks table:
- **Header:** part, revision, material, finish, stock, lot quantity, a Code 128 barcode of `PN|REV`, and blanks for the job number and due date.
- **Operation table:** op, work center, description (outside ops say "PO required"), setup, run per part, lot hours = (setup + qty × max(run, machine)) / 60, and the balloon numbers checked at the op. Sign-off columns for operator, date, qty good and qty scrap.
- **Checks by operation:** requirement, gauge, sampling (KEY rows highlighted) and result boxes.
- **Print record (printed parts):** every print setting with where it came from (the part, the shop default, a built-in starting point, or drafted), then one sign-off row per print: printer ID, spool / lot, plate position, actual print time and mass.

## Print files

For printed parts only (`routing.print_spec` is set):
- **STL**, one per part, turned so that its build-orientation axis points up, resting on the plate and centred.
- **Plates**: parts that share the plate-level settings go on the same plate. Those settings are process, material and grade, nozzle, layer height and printer. Each part's lot quantity is placed as copies with a simple 2D shelf nest of the oriented footprints. The plate size comes from the shop's `printing.printers` (default 250 × 250 mm) and the gap from `printing.plate_spacing_mm`. A part bigger than the plate is listed in `plates.json`, never squeezed onto it.
- **3MF**, one per plate, written to the open 3MF Core Specification with the standard library. Each part is one object, with its settings as namespaced object metadata (`ot:layer_mm`, `ot:walls`, `ot:infill_pct` ...). Each copy is a build item at its nested position. A slicer that ignores the metadata still loads the geometry and the layout.

Several parts at once:

```sh
python -m mfgr.exports.printfiles out/drafts/<a>/draft.json out/drafts/<b>/draft.json --out plates/ --shop shop.json
```

## QIF 3

Characteristic definitions (tolerance), nominals (target) and items (named with the characteristic id, balloon and description; key characteristics carry `KeyCharacteristic`), in mm with angles in degrees.

The scope is limited, and the file says so in its docstring:
- no product geometry, feature nominals or datum frame (the plan has none yet, panel G003);
- not validated against the official XSD in CI (G043).

Use it to seed a CMM program's characteristic list, not as the program.

## Quote

- **Per op:** setup cost = setup hours × (labor + machine rate); run cost per part = run hours × labor rate + machine hours × machine rate.
- **Per part** at quantities 1, 5, 25 and 100: (setup + q × run) / q.
- Ops whose time is not confirmed say so.
- Outside processing and material are left blank, with a note: the shop config holds no prices yet (panel G025). An estimator adds them; the sheet never guesses.
