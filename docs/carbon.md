# Releasing into Carbon

A release writes an approved draft into Carbon ERP and reads it back. It succeeds only
if the read-back diff is empty.

**A real approval is required, on every backend.** `mfgr.model.approval_problems` is checked
by `mfgr.carbon.release`, the durable queue and the API's local release before anything is
written. The draft must carry:
- a named approver, a person and not a script or a path (`testbench/release_hero.py` is
  refused);
- an approval time;
- the signed content hash (`approval_sha256`), which `Service.approve` sets and which must still
  match the draft. Any edit after approval needs a new approval.

Scripts approve through the same `Service.approve` flow as the web review, with flags, reasons
and confirmations. `testbench/release_hero.py` uses a named test approver (`OT_TEST_APPROVER`,
default "Test Approver"). It accepts flagged lines only with `--accept-flags "<reason>"`, and
records each one under that name.

**Overhead.** A work center's `overheadRate` comes from the shop config
(`physics.overhead_rate_per_hr`, a shop CSV column). It is used when a work center is created
and compared, never written, when one exists.

If the shop's labor and machine rates are fully burdened, set `rates_include_overhead: true` in
the shop config. The overhead then counts as mapped: there is no warning, and work centers a
release creates get `overheadRate` 0. A Carbon work center that adds its own overhead on top
still gets a warning.

If the config gives neither, every release warns: "overhead unmapped ... Carbon's costs for it
carry no overhead". The demo shop gives neither. Its machine rates leave out plant overhead
(`mfgr/routing/shop.py`), so it keeps the warning.

**Stock mapping on the test instance.** `testbench/carbon/mapping.test-instance.json` maps
the demo shop's AL6061-T6 to the Material item `AL6061-T6-PLATE`, counted in kg.
`testbench/carbon/seed_test_material.py` creates that item. `release_hero.py` uses the file
unless `MFGR_CARBON_MAPPING` is set, and `--dry-run` shows the stock line it would write.
The same file maps the demo shop's tools (`T-SPOT`, `T-DR6.8`, ...) to Tool items of the same
id, which `testbench/carbon/seed_test_tools.py --create` makes (an admin's records, so it is
not run by the tests). Until they exist, a release lists those tools in a `tools:` flag.

## Backends

| Backend | Who it is for | Path |
|---|---|---|
| `http` (HttpBackend) | Customers, including carbon.ms | Carbon's official API v1 with an API key (`crbn_...`) |
| `db` (DbBackend) | **Our self-hosted test instance only** | Direct Postgres, plus the storage service-role key for files |
| `mock` | Development and tests | In-process fake |

Evidence produced with DbBackend is labelled **"DB test backend"** wherever it is shown
(`docs/status/carbon_db.json`, `docs/carbon-test-instance.md`). It shows our records satisfy
Carbon's schema and invariants. It does not show the API path a customer uses.

## What a release writes over the API

All of these are checked against the live OpenAPI document of the pinned Carbon
(`78c72afe1`). `scripts/gen_carbon_ops.py --spec openapi.json --check` reports 0 problems
for the 43 operations HttpBackend calls; `tests/test_carbon_http_gen.py` runs that check
whenever the document is on the machine.

**Part and revision.** The part is matched by part number and revision. It is created with
`items/createPart`, or a new revision with `items/createRevision`, which takes the item
record from `items/getItem`.

**Operations.** `items/createMethodOperation` and `items/updateMethodOperation` write into
a Draft make-method version, matched by Op No. Times are rounded to Carbon's 2 decimals
before they are sent.

**Inspection plan.** Written with `quality/*`, then activated.

**Stock line.** One `methodMaterial` line:
- written with `items/createMethodMaterial`, `items/updateMethodMaterial` and
  `items/deleteMethodMaterial`;
- tagged `customFields.mfgr.stock`;
- the mapped Material item comes from `items/getMaterials` and is confirmed with `items/getItem`;
- quantity and unit follow the same rules as DbBackend.

**Outside processing.** The supplier process comes from the mapping, and is confirmed with
`purchasing/getSupplierProcessesByProcess`. Lead time and minimum cost come from it unless
the mapping overrides them.
- The API takes no empty number. A value we don't know is not sent, so Carbon shows its
  column default (0), and a flag says so.
- The read-back diff accepts a 0 lead time only when that flag is present.
- If the terms a version carried are no longer sent, the operation is replaced, not
  updated, so old terms are not carried over.

**Approval record, flags, mapping fingerprint.** The API has no write for a make method's
custom fields. These go into `customFields.mfgr.release` on the first operation of the
Draft version, and are read back and compared like DbBackend's record on the make method.

**Documents.** The STEP is always attached. The drawing PDF/DXF are attached only when the
drawing passed review (`mfgr.carbon.mapping.drawing_review`):
- the generator's own checks passed, and
- the drawing checker (`mfgr.drawing_lint`) finds 0 critical, 0 major and at most 2 minor
  problems on the sheet.

Otherwise the release carries a `drawing:` flag that says why, and the read-back diff checks
that the flag agrees with the review. When the material is not mapped to a Carbon Material
item, there is no stock line, and a `stock line:` flag names the material and the stock size.

They are attached as item files over the API:
1. `items/createItemDocumentUploadUrl {itemId, name}` returns a presigned upload URL. Carbon
   signs it with upsert, in the company bucket under `<companyId>/parts/<itemId>/<name>`,
   which is what the item Files tab shows.
2. The bytes are PUT to that URL. The token in the URL is the grant, so the API key is not sent.
3. `items/getItemFiles {itemId}` lists the files with their ETag and size. A file whose MD5
   equals the stored ETag is not sent again, and the read-back compares the sizes.

A self-hosted Carbon may sign the URL with a host only its own containers can reach. For that
case, `signed_url_origin` (or `CARBON_SIGNED_URL_ORIGIN`) replaces the scheme and host.

## What a release writes for the shop floor

Everything here is derived from the approved draft at release time (`mfgr.carbon.floor`). No
field is added to `Operation`, so the approval's content hash does not change. Both backends
write the same projection (`floor_view`), and the read-back diff compares it
(`diff_floor`), so the API and DB paths stay in step (`tests/test_carbon_floor.py` releases
the drafted pump hub through both and compares the read-backs).

**Setup sheet.** Each operation's `workInstruction` (`items/setMethodOperationWorkInstruction`,
Markdown) carries, for a machining op:
- "Setup n of m, part seen from +Z" and the workholding (from the routing planner);
- the features cut, with sizes;
- the checks at the op, by balloon number, with limits, gauge and sampling;
- the tools, each with its Carbon tool item or "not mapped";
- notes: the stock on the first machining op, the part's notes, and the setup picture's name.

Other operations get the features and checks that apply. The read-back compares the plain
text with whitespace normalised.

**Setup picture.** For each machining op whose features have faces, a PNG of the part seen
along that setup's access direction. The setup's faces are tinted, and the op's own faces are
drawn in the setup's colour from the review page's viewer (`web/src/setups.ts`). It is drawn
from the draft's GLB by a small numpy rasteriser, with the same bytes for the same model. It is
attached as an item file named `<pn>_rev<rev>_op<seq>_setup.png`. The op's first step (a
`Task`, "Setup n: <workholding>") carries it as a slide (`imagePath` = the item file's storage
path), and the setup sheet names it. With no GLB on the machine, a `setup images:` flag says
so.

**Tools.** One `methodOperationTool` line per tool the routing planner names for the op
(`OpTimes.tools`, the same keys as `mfgr.routing.physics.feature_tools`: `drill_6.80`,
`tap_8.0`, `face_mill`, ...). Each line is written with quantity 1. A key maps to a Carbon
Tool item:
- through the shop's Tools section (`ShopConfig.tools`: kind, diameter, `carbon_item`), or
- through the mapping file's `tools` (by tool key or shop tool id).

The item is looked up by readable id (`items/getTools`, `items/getTool`; DbBackend reads
`item` and `tool`). A tool that is not mapped is not written and not invented. One `tools:`
flag names every such tool and its ops. A mapped item that is not an active Tool item gets its
own `tools:` flag. If the reviewer changed an op after drafting, the planner's list cannot be
matched, so the tools come from its features only and a flag says so. Ownership is kept in the
op's `customFields.mfgr.floor` (tool key -> readable id and item id, plus the step names),
because tool lines and steps carry no custom fields of their own. A re-release edits or
removes only its own lines and steps.

**Inspection plan.**
- Each characteristic's `label` is its balloon number on the drawing, the number the traveler
  and the AS9102 forms print. A characteristic with no balloon keeps its id, and a
  `balloons:` flag names it. `tests/test_carbon_floor.py` reads the balloons off the SVG and
  checks that balloon N is label N, range balloons included.
- `description` is `Characteristic.label`, the engineer's wording.
- `type` is `Checkbox` for a go/no-go check (thread, radius or weld gauge, visual, plug or
  ring gauge), `Measurement` otherwise.
- In-process checks (`operation_seq` or the op's `inspection_characteristic_ids`) also become
  steps on that op: name "<balloon> <description>", the same type, and min/max limits for a
  measurement. Inspection and outside ops get no check steps; the full plan stays on the
  inspection op.

**Traveler and AS9102.**
- `<pn>_rev<rev>_traveler.pdf` is attached when the draft has a valid approval.
- `<pn>_rev<rev>_AS9102.xlsx` (Forms 1-3) is attached only when the drawing is attached too,
  because their characteristic numbers are the sheet's balloons.
- What is not sent gets a `traveler:` or `AS9102:` flag, and the read-back checks that the flag
  agrees.

Both files are byte-stable: the PDF is written with reportlab's invariant mode, and the
workbook's zip times and document dates are fixed to the approval time. They print "Carbon
release" and the approval time, not the wall clock, so an identical re-release uploads
nothing.

**Re-release.** Only differences are written: the setup sheet when its text changed, a tool
line or step when its fields changed, a slide when its picture changed. An identical
re-release makes no write calls (`test_re_release_writes_nothing`). On a new make-method
version, Carbon copies the tools and steps with the operation. The release edits the copy and
leaves steps the shop added itself.

### What Carbon cannot take over its API

| Wanted | What the API has | Source |
|---|---|---|
| A characteristic tied to the operation that checks it | `inspectionFeature` has no operation column; an operation links a whole plan (`inspectionDocumentId`). We write per-op check steps and keep the full plan on the inspection op. | migration `20260421120000_balloon-document-tables.sql` (`inspectionFeature` columns); `items/createMethodOperation` schema |
| An attribute (pass/fail) characteristic type | No "Attribute": step and feature types are `Checkbox, File, Inspection, List, Measurement, Person, Task, Timestamp, Value`. We use `Checkbox`. | `procedureStepType` enum (`20250216192838_procedures.sql`, `20250407130252_attribute-task.sql`); `items/createMethodOperationStep` `type` enum |
| A required step | The step's `required` flag is not in the create or update schema. Steps are written as Carbon's default. | `items/createMethodOperationStep`, `items/updateMethodOperationStep` request bodies |
| A picture inside the setup sheet | The work instruction is Markdown: headings, bold, italic, lists, links, quotes and code, with no images. The picture goes on the Setup step's slide and in the item files. | `items/setMethodOperationWorkInstruction` description |
| A documented slide image path | `imagePath` is a free string. We send the item file's storage path (`<companyId>/parts/<itemId>/<name>`), which the upload URL names. | `items/createMethodOperationStepSlide` schema; migration `20260719221229_step-model-slides.sql`; `items/createItemDocumentUploadUrl` response (`path`) |
| Creating tool items | Tools are the shop's master data. We map to existing Tool items and never create one. | `items/getTools`, `items/getTool` (no create in our scope) |

None of this is proven against a live API key (see below).


## What is not proven against a live Carbon yet

**No HTTP release has run against a live Carbon.** Our test instance runs Carbon's community
edition (`CARBON_EDITION: community`). Carbon creates an API key only with the `API_KEYS`
entitlement, and the community edition does not have it. We do not change the edition or work
around the check.

What we have instead (`testbench/carbon/http_hero_soak.py`, evidence in
`docs/status/carbon_http.json`, labelled "HTTP backend, Carbon API mock"):
- the hero part, OT-1001 (9 operations, 66 characteristics), is released over HTTP against the Carbon API mock 31 times, all passing: a new release,
  routing changes and identical re-releases, with random HTTP faults, read back after each;
- every request body is also validated against the live OpenAPI document of the pinned Carbon (886 bodies, 0 invalid; 0 drift).

Still open until a run against a live API key:
- Carbon's server-side rules beyond the published schema;
- how Carbon turns the setup sheet's Markdown into its rich text (the read-back compares the
  plain text, so a different conversion of the same words passes, a lost word does not);
- that a step slide's `imagePath` in the item-file form shows the picture in Carbon's
  operator view (the convention is not documented; DbBackend writes the same path);
- the shape of `items/getTools` rows (`readableIdWithRevision`, `id`);
- whether Carbon keeps unknown keys in `customFields` on operations and material lines;
- the host in the signed upload URL;
- whether the materials list's `id` is the item id.

To close this, the owner picks one of:
- an Enterprise or Test edition licence for the self-hosted instance;
- a carbon.ms account with an API key.

The soak script then needs a live mode that points HttpBackend at `CARBON_API_URL` and
`CARBON_API_KEY` instead of the mock. That mode is not written yet; today the script targets
only the mock.

## Release warnings

`ReleaseResult.warnings` lists two kinds of entry:
- master-data differences, which are never written to Carbon;
- the flags stored with the release, such as an unmapped material, missing outside terms,
  or Carbon's default 0 standing in for an unknown lead time.

An API release no longer reports missing stock lines or documents, because both are written.
