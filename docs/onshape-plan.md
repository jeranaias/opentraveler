# Onshape drawings: build plan

Status: **plan only, nothing built. Planned after v0.1; P0 (auth + read part) starts December 2026.** Researched 2026-11-28 against the Onshape REST API
1.224.94820 (the live OpenAPI document) and the Drawing JSON schemas at
`onshape-public/onshapedrawingjson` commit `b91c1ac` (2026-11-23). The Drawing API changes
every release (1.223 and 1.224 both added large pieces), so each "supported" below is
true as of those versions only.

## The ask, and what we commit to

A shop has to make drawings to ASME Y14.5 and to its own drafting standard **inside
Onshape**. After launch we build:

- drawings created natively in an Onshape document, associative to the Onshape part;
- content driven by our inspection plan, datum reference frame and tolerances;
- styled and checked to ASME Y14.5-2018 plus the shop's standard, through a **shop drafting
  profile** that drives both our own generator and the Onshape writer;
- engineer approval still in our GUI, then release to Carbon with the Onshape drawing attached.

Short answer on feasibility: **the Onshape Drawing API can do most of this today.** It creates
drawings from a template, makes top-level, projected, section, auxiliary and detail views, and
creates and edits dimensions with every tolerance type we use, native feature control frames,
datum feature symbols, surface finish symbols, hole callouts, centermarks, notes, inspection
symbols (balloons) and BOM and revision tables. It exports to Drawing JSON, PDF, DXF and DWG.
Gaps: the content of a feature control frame is an encoded text string (not structured
fields); hole tables are not in the API; drawing-wide styles cannot be set through the API (they
come from the template); and geometry has to be referenced by Onshape's own view-edge IDs, not
by our STEP-derived topology. The largest risks are not API coverage. They are (1) the annual API
call limits, (2) re-anchoring our features to Onshape edges, and (3) getting the shop's standard
in writing.

---

## 1. Auth, distribution, limits, terms

### Authentication

| Option | What it is | Use it for | Source |
|---|---|---|---|
| API keys, Basic auth | `Authorization: Basic base64(access:secret)` | Local testing only ("Lowest security. For local testing only.") | [API Keys][keys] |
| API keys, request signature | HMAC-SHA256 over method, nonce, date, content type and path; `On <AccessKey>:HmacSHA256:<sig>`; date within 5 min | P0-P4 dev and the live-sandbox lane; a single shop's self-hosted install | [API Keys][keys] |
| OAuth2, authorization code | `/oauth/authorize`, `/oauth/token`, refresh tokens; scopes `OAuth2Read`, `OAuth2Write`, `OAuth2Delete`, ... | Production. **Required** for any App Store app | [OAuth2][oauth], OpenAPI `securitySchemes` |

Facts that shape the design:
- Keys are bound to the stack they were made on. A key made on `company.onshape.com` does not
  work on `cad.onshape.com`. Enterprise accounts use their company domain in place of `cad`.
  The base URL must be config, never a constant. ([API Keys][keys], [Drawings][drw])
- Individual accounts are capped at two active API keys; company and enterprise accounts are
  not capped. ([API Keys][keys])
- Scopes we need: `OAuth2Read` (part, body details, exports, drawing JSON) and `OAuth2Write`
  (`modifyDrawing` declares `OAuth2Write`). We do not need `Delete`, `Purchase`, `Share` or
  `ReadPII`. Asking for no more than this is an App Store test criterion. (OpenAPI;
  [Testing Guidelines][tg] Addendum B)
- OAuth2 needs a redirect URL that the user's browser reaches and our server handles. For a
  self-hosted install that is the shop's own web GUI origin. Whether Onshape accepts
  `http://localhost` or a private hostname as a redirect is **not stated in the docs**. Verify in P0.

### Distribution

| Route | Who owns the app | Whose API calls it spends | Gate |
|---|---|---|---|
| Private OAuth app, made in the **shop's** Company/Enterprise Developer settings | The shop's company | The shop's company limit | None. Admins assign users or teams to it |
| Private OAuth app made in a personal account | That user | That user's limit | None |
| Public App Store app | Us | **Not counted** against anyone's annual limit | Launch checklist, QA testing, **developer agreement** |

Sources: [App Store][store], [API Limits][limits], [Launch Checklist][launch].

An open-source, self-hosted tool fits the first row: each shop registers its own private OAuth
app (or uses company API keys) and puts the credentials into its own deployment. A public App
Store app needs us to run a hosted service. The test criteria say: "To be promoted to the
Production stack, and hosted service must be on a monitored production server with worldwide
24/7 availability" ([Testing Guidelines][tg] Addendum A). The App Store also requires a free
monthly plan for every app ([Billing][billing]). That is a business decision (section 8), not
an engineering one.

### Limits

- **Rate limits:** per endpoint, values not published; going over gives `429`. ([API Limits][limits])
  Whether a `Retry-After` header is sent is not stated. We reuse the Carbon client's 429
  handling, which honours `Retry-After` when present and backs off when not.
- **Annual call limits** (count only 2xx/3xx responses; 4xx and 5xx are free) ([API Limits][limits]):

  | Plan | Calls per year |
  |---|---|
  | Enterprise, Enterprise GOV | 10,000 per full user in the company |
  | Professional | 5,000 per user in the company |
  | Standard / Free / EDU student | 2,500 per user |

  Past the limit, calls get `402`. More can be bought from Onshape sales. Calls made with API keys
  or through private apps count against the **app owner's** limit. Calls through public App
  Store apps do not count.
- **Polling counts.** `getModificationStatus` and `getTranslation` polls return 200, so they are
  counted. The docs ask for backoff ("avoid polling multiple times a second"). ([Drawings][drw])

**Call budget (our estimate, to be measured in P1).** One drawing run, from reading the part to
exporting JSON, PDF and DXF, is about 60 to 100 counted calls: part and body details (≈3), STEP
export (≈5), create from template (≈2), title-block metadata (≈2), views and their geometry
(≈12), four or five annotation batches with polls (≈12-20), three exports (≈15), one fix-up
pass and its re-export (≈13). A five-seat Professional company has 25,000 calls a year, so
**roughly 250 to 400 drawing runs a year if nothing else uses the API.** That is enough for a
pilot. It is tight for a shop that redraws often. Mitigations: batch annotations (one
`modifyDrawing` takes many `jsonRequests`), poll with backoff, export only what the gate needs,
use webhooks where Onshape sends one (`onshape.model.translation.complete` is a listed event
([Webhooks][wh]); **verify** that it fires for drawing exports. No webhook for drawing
modification status was found, so `modifyDrawing` is still polled), and keep a per-run call counter in the
release record.

### Terms that matter

- Use of the API is governed by the Onshape Terms of Use and the **Onshape API Terms of Use**.
  We found **no public URL for the API Terms of Use** (the obvious legal-page path returns 404;
  third-party summaries say the terms are shown when the Developer Portal is first opened, which
  we could not confirm). The limits page says "Reach out to your Onshape representative for the
  latest version of the agreements." ([API Limits][limits], [Terms of Use][tou]) **Action:** the maintainers read and keep the terms accepted on the
  developer account before any live call.
- Stated restriction: no robots, spiders or scrapers mining **Onshape Public Documents**. We only
  touch the shop's own documents, through its own credentials. ([API Limits][limits])
- Stated acceptable use: "applications or tools that enhance productivity for you or other
  Onshape users by interacting responsibly with user content". ([API Limits][limits])
- **App Store developer agreement: not public.** "Email the Developer Relations team to obtain
  yours." Revenue share and commercial terms are unknown until then. ([Launch Checklist][launch])
- Developer licences for App Store work are by request form. ([Launch Checklist][launch])

### Licences of Onshape's own material

| Material | Licence | How we use it |
|---|---|---|
| OpenAPI document (`https://cad.onshape.com/api/openapi`) | Not stated | Fetched at test time into a local cache outside the repo, never committed. Interface facts (paths, field names, enums) only |
| `onshape-public/onshapedrawingjson` (the `jsonRequests` schemas) | **No licence file** (GitHub reports none; `package.json` has no `license`) | Treat as all rights reserved: **do not vendor** the schemas. Fetch at a pinned commit into the local cache at test time. Field names are interface facts |
| `onshape-public/onshape-ts-drawing-client` | MIT | Read and cite by URL. We write our own Python client and paste no code |

This is the same rule CONTRACTS.md sets for Carbon: interface facts only, no code.

---

## 2. Drawing API capability map

Endpoints (OpenAPI 1.224; [Drawings guide][drw]):

| Operation | Path |
|---|---|
| `createDrawingAppElement` | `POST /drawings/d/{did}/w/{wid}/create` |
| `modifyDrawing` | `POST /drawings/d/{did}/w/{wid}/e/{eid}/modify` (body `{description, jsonRequests[]}`) |
| `getModificationStatus` | `GET /drawings/modify/status/{mrid}` (`ACTIVE` / `DONE` / `FAILED`) |
| `getDrawingViews_1` | `GET /drawings/d/{did}/{wvm}/{wvmid}/e/{eid}/views` |
| `getDrawingViewJsonGeometry_1` | `GET /drawings/d/{did}/{wvm}/{wvmid}/e/{eid}/views/{viewid}/jsongeometry` |
| `createDrawingTranslation` | `POST /drawings/d/{did}/{wv}/{wvid}/e/{eid}/translations` |
| `getDrawingTranslatorFormats` | `GET /drawings/d/{did}/w/{wid}/e/{eid}/translationformats` |

Two facts to design around:
1. "The jsonRequests schema is not defined in the Glassworks API Explorer; see the
   OnshapeDrawingJson repository." So validation has two layers: the OpenAPI envelope, then the
   Drawing JSON schemas for what is inside `jsonRequests`. ([Drawings][drw])
2. A batch returns 200 if **any** item succeeds, with a per-item `OK | Partial_success |
   Failed` status. A 200 does not mean the drawing is right. We check every item, and then the
   read-back. ([Drawings][drw])

`modifyDrawing` takes a **workspace** only (`/w/`). Drawings are written in a workspace and
versioned afterwards.

Legend: **S** = supported, **P** = partial, **N** = not supported. "Schema" means
`onshapedrawingjson/definitions/...` at `b91c1ac`.

| Capability | | Detail | Source |
|---|---|---|---|
| Create drawing from a template | S | `templateDocumentId/WorkspaceId/ElementId` (or `templateName`), plus `standard`, `units`, `size`, `projection`, `partId`, `elementId`, `views`, `showMbdAnnotations` | [Drawings][drw] "Create a drawing from a template"; OpenAPI `BTDrawingParams` |
| Initial views at create | S | `views: one \| four \| suggested` (default four: Top, Right, Front, Isometric; `suggested` uses MBD data) | [Drawings][drw] |
| Top-level (named) view | S | `onshapeCreateViews`, `viewType: TopLevel`, `orientation`: top/left/right/front/back/bottom/isometric/**custom** (+ `customOrientation` string), `rotation`, `scale`, `reference {elementId, idTag=partId}` | [Drawings][drw] "Add a view"; schema `view.schema.json` |
| Custom orientation | P | `customOrientation` is a bare string. Its format is **not documented**. Our chosen orientation may have to be expressed as a named view in the Part Studio, or as front/top plus `rotation`. Verify in P1 | schema `view.schema.json` |
| Projected views | S | `viewType: Projected`, `parentView {logicalId}`, `showHiddenLines`, `showCentermarks`, `showViewLabel` | [Drawings][drw] "Add projected views" |
| Section view | S | `viewType: Section`, `sectionType: Vertical \| Horizontal \| Angular`, `attachmentPoints` (view-edge point refs), `cutAngle`; edit with `onshapeEditViews` | [Drawings][drw] "Add or edit a section view" |
| Auxiliary view | S | Added 1.222 | [Drawings][drw], [Changelog][chg] |
| Detail view | S | Create and edit added 1.224 | [Drawings][drw], [Changelog][chg] |
| Other view types (broken-out, crop, ...) | N | "only TopLevel, Projected, Section, Auxiliary, and Detail view types are supported for creating and editing ... Other view types ... are available for export only" | [Drawings][drw] |
| Isometric view | S | `orientation: isometric`. Linear and circular pattern centermarks are refused in isometric views | [Drawings][drw] |
| Linear, point-to-point, point-to-line, line-to-line dimensions | S | `Onshape::Dimension::LineToLine`, `PointToPoint`, `PointToLine`, `Smart` (1.224) | schema `annotations/dimensions/*` |
| Diameter, radius, true radius | S | `Diametric`, `Radial`, true radius (1.224) | schema; [Changelog][chg] |
| Angular | S | `LineToLineAngular`, `ThreePointAngular`, conjugate (1.224) | schema |
| Ordinate | S | `Ordinate`, jogs (1.224) | [Drawings][drw] |
| Chamfer, arc length, min/max, thread length, wall thickness, foreshortened | S | 1.193 to 1.224 | [Changelog][chg] |
| Tolerances on dimensions | S | `tolerance.type`: None, Symmetrical, Deviation, Limits, **Basic**, MIN, MAX, Fit, FitWithTolerance, FitToleranceOnly; `upperValue`, `lowerValue`, `precision` (0-8), `fitType`, `holeClass`, `shaftClass`, `fitStandard: Auto \| ISO \| ANSI` | schema `types/tolerance.schema.json` |
| Dimension text | S | `prefix`, `suffix`, text above and below (1.208), dual dimension (1.224) | [Drawings][drw] "Add text or symbols to a dimension" |
| Reference dimension `(…)` | P | No dedicated flag found in the docs. Use `prefix "("` and `suffix ")"` until one is confirmed | [Drawings][drw] |
| GD&T feature control frame | P | Native `Onshape::GeometricTolerance` with `frames[]` (one string per frame, so composite frames work), `textAbove`, `subText`, `leaderPosition`, `leaderType: leader \| all around \| all over`, `parentAnnotation` (to hang under a dimension). **Each frame is an MText string** with font switches and `%%v` cell separators (for example `{\fDrawing Symbols Sans;⌖}%%v...`). There are no structured fields for characteristic, zone, modifiers or datum references. The datum letters in a frame are text, not links to datum symbols. The full encoding is **not documented**; the guide points to ODA documentation "if you have access" | schema `annotations/geometrictolerance.schema.json`; [Drawings][drw] "Add a geometric tolerance" |
| Datum feature symbol | S | `Onshape::Datum`: `contents` (letter), `targetPosition` (associative view-edge point), `arrowType: datumFilled \| datumBlank`; may attach to an edge, a feature control frame, a dimension or a leader | schema `annotations/datum.schema.json` |
| Datum targets | S | `isDatumTarget: true`, areas point/dot/circle/rectangle/custom (1.224) | [Drawings][drw] "Add a datum target" |
| Surface texture symbol | S | `Onshape::SurfaceFinishSymbol`: `maxRoughness`, `minRoughness`, `roughnessCutoff`, `methodWaviness`, `matRemovalAllowance`, `surfaceDirectionLayType`, `surfaceTextType`, `isAllAround`, parentheses. The standard it follows (Y14.36 or ISO 1302) **is not stated**; check its look in P3 | schema; [Drawings][drw] |
| Hole callout | S/P | `Onshape::HoleCallout` on a view edge that is a hole: diameter, depth, cbore, csink, `threadSpecification`, `tappedDepth`, `holeCountType`, prefix/suffix. Since 1.223 a callout "can no longer be tagged on edges that don't represent a hole". Whether a hole in **imported** geometry (not made with the Hole feature) counts as a hole is not stated. If not, we write a `Note` with a leader and our own callout text | schema `holecallout.schema.json`; [Changelog][chg] 1.223 |
| Centermarks | S | `Centermark`, linear pattern (1.223), circular pattern with bolt circle (1.224) | [Drawings][drw] |
| Centerlines | S | line-to-line, point-to-point, single edge, 2- and 3-point circle | [Drawings][drw] |
| Notes and leaders | S | `Onshape::Note` (MText contents), `Callout`, leaders on view edges, snap points | [Drawings][drw] |
| Notes linked to properties | P | Linked notes and title blocks update from properties in the UI. Whether the API can **create** a property-linked field in a note is not documented. Fill the title block through properties instead (below) | [Tech tip: linking properties][linkprops] |
| Inspection symbol (balloon) | S | `Onshape::InspectionSymbol`: number, `borderShape`, `borderSize`, `parentAnnotation` + `parentLineIndex` (ties the balloon to one dimension or frame line, or to a hole-callout parameter) | schema `inspectionsymbol.schema.json` |
| BOM table | S | Needs an assembly-sourced BOM. Not used for single parts | [Drawings][drw] |
| Revision table and callouts | S | Rows come from Onshape revision history; **cell text is read-only**; one per drawing (1.224) | [Drawings][drw] |
| General table | S | Rows, columns and cell `content` can be set (non-associative) | schema `tables/generaltable.schema.json` |
| Custom table | S | Content from a FeatureScript table function; read-only (1.224) | [Drawings][drw] |
| **Hole table** | **N** | No hole-table type in the API (types are BOM, Revision, Custom, General). Workaround: a General table we fill ourselves (not associative), or a Custom table driven by FeatureScript (associative, more work) | schema `annotations/tables/` |
| Hatch | S | Manual hatches; section hatches come with the view | [Drawings][drw] |
| Sheets: size, scale, zones, border, format | S | `onshapeCreateSheets` / `onshapeEditSheets`: ANSI A-D, ISO A4-A0, custom; scale; `formatReference` (template). With a format, size and zones come from the format | [Drawings][drw] "Create and edit sheets" |
| Drawing-wide styles (fonts, arrowheads, text height, precision, leading zeros) | **N** (write) | `drawingproperties.schema.json` exposes only `standard` (ANSI/ISO/JIS) and `units`. Styles come from the **template**. Some annotations accept per-item overrides (`textHeight`, `font`, `arrowType` on GD&T since 1.224) | schema `drawingproperties.schema.json` |
| Title block content | P | Not an annotation: `titleBlock.schema.json` carries only its bounding box. Fields come from the template, linked to part, drawing and custom properties. We write the **properties** through the Metadata API (`POST /metadata/d/{did}/{wvm}/{wvmid}/e/{eid}[/p/{pid}]`) | schema; [Metadata][meta]; [Custom templates][tmpl] |
| Delete entities | S | `onshapeDeleteEntities` | [Drawings][drw] |
| Read back: Drawing JSON | S | `formatName: DRAWING_JSON`; logicalIds, `isDangling`, view `errorState`, bounding boxes for annotations, views and title block | [Drawings][drw]; [Translation][xlate] |
| Export PDF / DXF / DWG | S | Since 1.102. Options include `pdfVersion`, `selectablePdfText`, `dxfVersion`, `textAsGeometry`, `excludeTitleBlockAndFrame`, `sheetIndices`, `hideInspectionItems`. Exact format names come from `getDrawingTranslatorFormats` per drawing | [Changelog][chg] 1.102; OpenAPI `BTTranslateFormatParams` |
| Export SVG | N (unconfirmed) | Not listed anywhere we found. Plan on PDF and DXF | n/a |

Coordinates ([schema `types/point.schema.json`][pointschema]):
- **View coordinates are model coordinates in meters** ("as we see in the view DWG/JSON files").
  That is the hook for re-anchoring our features (section 3).
- Sheet coordinates (no `viewId`) are in drawing units. The B-size example places views at x 7,
  y 6, which reads as inches. **Verify in P0** for both ANSI-inch and metric templates.

---

## 3. Mapping our drawing to Onshape calls

### What we produce today

`mfgr.drawing.draft_drawing` (src/mfgr/drawing/draft.py) projects views by exact HLR from the
STEP (`views.project_view`: front/top/right/iso, plus bottom/left/rear when holes only show from
there), adds sections (`section.py`: full section plus removed sections), and a detail view
(`_add_detail`). It builds annotations as `annotate.Ann` (`linear | ordinate | callout | note`)
from rules and from the plan (`engineer.py`, `gdt.py` frames and datum boxes, `surface.py`).
It numbers balloons from the plan (`number_balloons`), lays everything out (`layout.py`), draws
the border and title block (`titleblock.py`), and writes SVG/PDF/DXF (`export.py`).
`drawing_lint` reads the **SVG** as printed: line classes from stroke weight and dash, text,
and balloons with `data-balloon` / `data-characteristic-id`.

### Element map

| We produce | Source in our code | Onshape call | Notes / workaround |
|---|---|---|---|
| Sheet size A3/A4/B/C, scale from ISO 5455 series | `draft.SHEETS`, `SCALES` | Template per size (`createDrawingAppElement` with template IDs); `onshapeEditSheets.scale` | Sheet size comes from the shop's template. The profile maps size to template |
| Border, zones | `titleblock.draw_border` | Template format | Not drawn by us |
| Title block fields: title, P/N, rev, material, finish, scale, size, sheet, date, drawn/checked/approved | `titleblock.draw_title_block` | Metadata API: part properties (Part number, Revision, Description, Material) and drawing properties; template links show them | Scale, sheet and size are automatic in Onshape templates. Drawn/checked/approved: properties, filled at approval (P5) |
| General tolerance block and units note | `fmt.general_block_lines`, `inspection/tolerances.py` | Template text (static) **or** a `Note` we write | The shop's tolerance block is usually part of its template. The profile holds the values so the linter and the plan agree with it |
| Third-angle symbol | `titleblock.third_angle_symbol` | Template (`projection` at create) | |
| Front/top/right views | `_views`, `choose_orientation` | `onshapeCreateViews` TopLevel (front) + Projected children | Our orientation (A, V axes) must map onto a named or custom orientation. See "Orientation" below |
| Extra bottom/left/rear views | `_extra_views` | Projected | |
| Isometric | `_views` (`hidden=False`) | TopLevel `isometric` | |
| Full section A-A | `section.plan_section` | Section view, `attachmentPoints` on view edges, `sectionType` | Our cut plane through a feature axis becomes two snap points on edges of the parent view |
| Removed sections | `plan_removed_sections` | Section view, then moved (`position`) | Alignment to parent may need `suppressAlignmentWithParent` |
| Detail view | `_add_detail` | Detail view (1.224) | |
| Hidden lines | `project_view(hidden=True)` | `showHiddenLines` per view | |
| Linear and ordinate dims | `Ann(kind=linear/ordinate)` | `Dimension::PointToPoint` / `LineToLine` / `Ordinate` with references to view edges or snap points | Needs Onshape edge `uniqueId`s (below) |
| Diameter, radius | `Ann` callouts on circles | `Diametric`, `Radial` | |
| Tolerances (±, deviation, limits) | `fmt.tol_suffix`, `Characteristic.plus/minus` | `tolerance {type, upperValue, lowerValue, precision}` | Our "limits not ±" unit rule (docs/units-imperial.md) decides the values; Onshape only displays them |
| Fits (H7 with limits) | `annotate.fit_of` | `tolerance.type: FitWithTolerance`, `holeClass`/`shaftClass` | Onshape computes the fit limits itself. Check them against ours (P2 gate) |
| Basic dims (true position) | `Ann.basic`, `Characteristic.basic` | `tolerance.type: Basic` | Native box |
| Reference dims `(…)` | `Ann.ref` | prefix/suffix parentheses | Until a flag is found |
| Thread callouts | `annotate.thread_of` | `HoleCallout.threadSpecification` if Onshape sees a hole; else `Note` + leader | |
| Counterbore / countersink / depth callouts | `CON-08` rules, `SYM_*` glyphs | `HoleCallout` cbore/csink/depth fields | Same fallback |
| Bolt circle `nX Ø EQ SP ON Ø PCD` | `patterns.py`, `Characteristic.pattern` | `CircularCentermarkPattern` (bolt circle) + `HoleCallout` with `holeCountType: Pattern` + a `Diametric` basic dim on the bolt circle | |
| Feature control frame | `gdt.Fcf` (symbol, Ø zone, tolerance, datums) | `GeometricTolerance.frames[]` encoded string, leader to the feature edge or `parentAnnotation` = the size dimension | We build the encoding in one small module with golden tests (P3) |
| Datum feature symbol | `gdt.DatumBox`, `InspectionPlan.datums` | `Datum {contents, targetPosition}` on the datum feature's edge, or on its size dimension (axis datums) | |
| Surface texture | `surface.Surface` | `SurfaceFinishSymbol` with leader, or on an extension line | General "elsewhere" finish goes to a note or title-block property |
| Centre marks, centrelines | `CON-03/04` handled in layout | `Centermark`, `Centerline::*`, or view `showCentermarks` | Onshape's automatic centermarks may already satisfy CON-03 |
| Notes, numbered | `draft._wrap_notes`, `PartInput.notes` | One `Note` (MText, numbered lines) | |
| Balloons tied to characteristics | `number_balloons`, `Ann` → `Characteristic.id` | `InspectionSymbol {number, parentAnnotation, parentLineIndex}` | The characteristic id is kept in **our** record: `{characteristic_id → logicalId}`. Onshape has no free-form tag field on annotations that we found |
| Range balloons `7-9` | `layout.balloon_label` | One InspectionSymbol per number, stacked | Onshape has no range balloon that we found. INS-04 changes for Onshape sheets (profile option) |
| Hole table | (not produced today) | N, use General table | Only if the shop's standard wants one |
| Overlap-free layout | `layout.Layout` | Positions we compute and send; then bounding boxes from the JSON export | Onshape does not lay out for us |

### Geometry references: why our STEP topology cannot be used directly

Every associative Onshape reference is a **view edge or point in a drawing view**:
`{viewId, uniqueId | deterministicId, snapPointType, coordinate}`
([schema `types/point.schema.json`][pointschema]). Our `Feature.face_ids` are B-rep face
indices in *our* import of a STEP file. They mean nothing to Onshape, and they are faces, while
drawings reference edges.

The plan:
1. **One geometry, two readers.** For an Onshape part we do not take a STEP from the user. We
   export the part from Onshape (`createPartStudioExportStep`, or `exportPS` for Parasolid) and
   run our existing `mfgr.geometry.analyze` on that export. Routing, the plan and our own sheet
   then come from the same solid Onshape holds, in the same coordinate frame (P0 verifies that
   the STEP export keeps the Part Studio frame).
2. **Bind features to Onshape topology in 3D.** `getPartStudioBodyDetails`
   (`includeGeometricData`) returns every face (`id`, surface type, origin, direction, box,
   loops of edge ids) and every edge (`id`, curve type, start/mid/end points). We match each
   `Feature` to Onshape face and edge ids by geometry (axis, radius, location, plane normal,
   within tolerance). Where the REST data is not enough (cylinder radius, cone angle), we use
   `evalFeatureScript` (read-only, `OAuth2Read`) to query surface definitions. Every
   characteristic whose feature cannot be bound gets a flag, never a guess.
3. **Bind to view edges.** For each view, `getDrawingViewJsonGeometry` returns segments with
   `uniqueId`, `deterministicId`, type (line/circle/arc), `visible`, `holeId`, `isCylindrical`,
   `cylinderOrigin/Radius`. Because view coordinates are model coordinates in meters, a feature's
   3D anchor (from step 2) finds its segment by coordinate match. **Open:** whether a view
   segment's `deterministicId` equals the Part Studio edge id from step 2. If it does, the match is
   exact; if not, the coordinate match is the method. This is the first thing P0 tests.
4. **Stay associative after model changes.** When the part changes, Onshape keeps annotations
   attached or marks them `isDangling`. We re-export the Drawing JSON and fail the gate on any
   dangling item. For our own feature ids we can use `translateIds`
   (`POST /partstudios/.../idtranslations`) to follow faces and edges across microversions
   (OK / SPLIT / FAILED_TO_RESOLVE) ([Associativity][assoc]).

Code change this implies: `Ann` needs an optional 3D anchor (feature id plus model point or
edge) next to its 2D view points. The drawing module already knows the feature behind each
annotation. Today it only keeps the projection.

**Orientation.** `choose_orientation` picks the front axis (A) and up axis (V) from the part.
In Onshape, front/top/right are the Part Studio planes. If our front is not Onshape's front, we
need `orientation: custom` (format undocumented), a Part Studio named view
(`getPartStudioNamedViews` exists; whether a drawing view can *use* one through the API is not
documented), or a rule that the shop models parts in their drawing orientation. P1 decides with
the shop.

**MBD alternative.** Onshape shipped MBD in February 2026, and `createDrawingAppElement` can
pull MBD annotations into views (`showMbdAnnotations`, `views: suggested`)
([PTC news][mbd]). The public REST API has no endpoints for **creating** MBD annotations
(none in the 1.224 OpenAPI). So MBD is a read source (a shop that already annotates in 3D can
feed our plan: section 8), not a write path for us.

---

## 4. Shop standards

### How a shop's standard lives in Onshape

- **Drawing template** = format (border, zones, title block) + properties + styles + standard
  (ANSI/ISO/JIS) + units + projection ([Custom templates][tmpl]). A template can be built from a
  public template or from the shop's DWG/DXF title block, and saved as a DWT.
- **Title block fields** link to drawing properties and to the referenced part's properties,
  including company **custom properties** ([Tech tip][linkprops]).
- **Enforcement:** Professional can share templates with teams or the company, but users can
  still pick others. Only **Enterprise** can require approved templates
  ([Tech tip: approved templates][reqtmpl]).
- **Release:** Professional and Enterprise both have release management; only Enterprise has
  custom workflows ([Release Management][relmgmt]). The API can create release packages
  (`createReleasePackage`), which matters for P5.
- What the API **cannot** set: drawing-wide styles. So the template is the only place the
  shop's styles (font, text height, arrowheads, leading or trailing zeros, decimal places,
  dual units) can live. Our job is to use the template and to **check** the result.

### The shop drafting profile

One file per shop, in the shop's deployment config next to `work_centers.csv` and
`materials.csv` (docs/shop-setup.md). Format: YAML, validated by a pydantic model
`DraftingProfile` (`src/mfgr/drawing/profile.py`). A built-in default profile (ASME Y14.5-2018,
our current conventions) is used when the shop has none, so nothing changes for current users.

```yaml
# drafting_profile.yaml (illustrative; values come from the shop's standard)
profile: shop-standard
revision: "C"                      # of the shop's drafting standard
base_standard: ASME Y14.5-2018
projection: third-angle
units: in                          # design unit of printed dimensions (see units-imperial.md)
dual_units: none                   # none | brackets | below
decimals:                          # display and title-block tolerance classes
  linear: { ".X": 0.030, ".XX": 0.010, ".XXX": 0.005 }   # the shop's numbers, not ours
  angular: { "X": 0.5 }            # degrees
zeros: { leading: false, trailing: per-asme }           # inch: no leading zero
tolerance_style: plus-minus        # plus-minus | limits, the default for toleranced sizes
fits: limits-only                  # limits-only | class-and-limits
datum_letters: { skip: [I, O, Q] }
text: { min_height_mm: 3.0, title_label_min_mm: 1.8, font: "as template" }
balloons: { shape: circle, range_balloons: false }
callouts:
  hole: "{n}X Ø{d} THRU"           # order and wording the standard wants
  thread: "{designation}-{class} ↧ {depth}"
surface_finish: { standard: ASME Y14.36, units: uin }
required_notes:                    # numbered, in this order
  - "INTERPRET DIMENSIONS AND TOLERANCES PER ASME Y14.5-2018."
  - "BREAK ALL SHARP EDGES .005-.015."
  - "REMOVE ALL BURRS."
views: { iso_required: true, section_label: "SECTION {L}-{L}" }
scales: [1, 0.5, 0.25, 2, 4]
sheets:                            # size -> Onshape template
  B: { onshape_template: { did: "…", wid: "…", eid: "…" } }
  C: { onshape_template: { did: "…", wid: "…", eid: "…" } }
title_block:                       # our field -> Onshape property
  part_number: { onshape: "Part number" }
  revision:    { onshape: "Revision" }
  material:    { onshape: "Material" }
  finish:      { onshape: "custom:FINISH" }
  drawn_by:    { onshape: "custom:DRAWN BY" }
  checked_by:  { onshape: "custom:CHECKED BY" }
  approved_by: { onshape: "custom:APPROVED BY" }
lint:                              # severity overrides and extra rules
  severity: { LAY-07: minor }
  forbid_text: ["TAP DRILL", "PCD"]  # an ASME shop says "BC", not "PCD"
```

What the profile controls:

| Consumer | Uses |
|---|---|
| Our generator (`mfgr.drawing`) | units, decimals and zero rules (`fmt.py` today hard-codes mm and our general class), tolerance style, callout templates, notes, datum letters, balloon style, scale series, title-block fields |
| Inspection plan (`mfgr.inspection`) | the general tolerance classes (today `inspection/tolerances.py`). **One source**, so the plan and the printed block cannot disagree |
| Onshape writer | template per size, property map, precision per dimension, callout text, note text, balloon shape |
| Linter (`mfgr.drawing_lint`) | `Config` values (text heights, scales), which rule variant applies (for example INS-04 range balloons off), severity overrides, and the `SHOP-*` rules below |

The profile carries **facts the shop wrote down**. When a value is not in the shop's standard,
the profile says `unspecified` and the linter reports it as a question, not a pass.

### Checking a sheet against ASME plus the profile

- The existing ASME/ISO rule ids stay as they are (docs/drawing-checklist.md). Some read
  ISO-flavoured today: line types per ISO 128, 3.5 mm text, "PCD". With a profile whose
  `base_standard` is ASME, the rules read their thresholds from the profile, so an ASME
  shop's minimum lettering height or "BC" wording is what is checked.
- New `SHOP-*` rules check the profile: SHOP-01 required notes present, in order, numbered;
  SHOP-02 title-block properties filled and equal to the part record; SHOP-03 decimals and zero
  rules on every dimension and tolerance; SHOP-04 the template used is the one for the sheet size;
  SHOP-05 forbidden wording; SHOP-06 callout text matches the template; SHOP-07 datum letters
  allowed; SHOP-08 sheet scale in the shop's series.
- The pass bar stays the same: 0 critical, 0 major, at most 2 minor, plus the visual review.

---

## 5. Architecture

Copy the Carbon pattern, which already works (docs/carbon.md, `src/mfgr/carbon/`):
`CarbonBackend` ABC (base.py), `HttpBackend` with Pydantic request models per operation
(`OPERATIONS`, `REQUEST_MODELS`), a token bucket and 429/5xx retry classes, lookup-before-create
idempotency, a read-back diff that must be empty, an in-memory FastAPI mock
(`testbench/carbon_mock`) that validates every body and injects faults, and
`scripts/gen_carbon_ops.py --check` against the live OpenAPI document.

```
src/mfgr/onshape/                       (new module, owns its directory)
  base.py        OnshapeBackend ABC: read_part, export_step, body_details,
                 create_drawing, create_views, view_geometry, modify, export, set_properties
  http_backend.py  httpx client: base URL from config (cad. or company domain), HMAC
                 API-key signing or OAuth2 bearer with refresh; OPERATIONS table with
                 request models + retry class; poll with backoff; per-run call counter
  auth.py        API-key signer; OAuth2 code flow + token store (encrypted at rest)
  intent.py      DrawingIntent -> jsonRequests (pure functions, no I/O)
  gdt_text.py    feature control frame -> Onshape frame string (golden-tested)
  bind.py        Feature <-> Part Studio face/edge ids <-> view segment uniqueIds
  readback.py    Drawing JSON -> normalized record + diff against the intent
  mock.py        (or testbench/onshape_mock/) in-memory Onshape: documents, part,
                 drawing state, logicalIds, async modify/translation with polling,
                 429/402/5xx faults
scripts/gen_onshape_ops.py  --spec openapi.json --drawing-schemas <dir> --check
src/mfgr/drawing/profile.py   DraftingProfile (owned by the drawing module)
src/mfgr/drawing_lint/dxfsheet.py  DXF -> SheetModel adapter (see section 6)
```

**The key refactor: a drawing intent.** Today layout, annotation and SVG rendering are
interleaved in `draft.py` and `layout.py`. We pull out a `DrawingIntent`: sheet and template,
views (type, orientation, parent, scale, position), annotations (kind, feature id, 3D anchors,
value and tolerance, text, position on the sheet, balloon number, characteristic id), notes and
title properties. Our SVG renderer and the Onshape writer both consume it. Our own sheet stays
the reference and the fallback. This is the biggest single piece of work in the plan and it
touches only `mfgr.drawing`.

**Model changes (optional fields only, per CONTRACTS.md):** `PartInput.onshape`
(`{did, wvm, wvmid, eid, partId}`), `Drawing.onshape` (`{did, wid, eid, microversion,
annotation_map{characteristic_id: logicalId}, exports{pdf, dxf, json}}`), `Drawing.source:
"mfgr" | "onshape"`.

**Tests, in three lanes:**
1. **Unit and contract (always):** `intent.py` and `gdt_text.py` golden tests;
   every request body validated against (a) the OpenAPI document's request schemas and (b) the
   Drawing JSON schemas at the pinned commit, both fetched into a local cache directory outside the repo and
   skipped when absent, as `tests/test_carbon_http_gen.py` does today. A drift test mutates the
   spec and proves the checker reports it.
2. **Mock E2E (always):** the hero parts through the mock, with faults (429, 402, 5xx before
   and after a write, `Partial_success` batches, polls that stay `ACTIVE`), read back after each.
   The mock serves our own fixtures, recorded from our own sandbox document (no shop data).
3. **Live sandbox (gated):** runs only when `ONSHAPE_BASE_URL` and credentials are set. It uses
   a dedicated sandbox document. It creates a drawing for each hero part, exports it, lints it,
   and deletes its drawing elements afterwards. It is counted against a call budget and runs
   rarely (nightly at most), because every call spends the annual limit. Evidence is labelled
   "live Onshape" or "Onshape mock", the same way Carbon evidence is labelled today.

---

## 6. Read-back and checking

An Onshape sheet passes the same gate as our own sheet, using three independent read-backs:

1. **Drawing JSON (semantic, primary).** Export `DRAWING_JSON`, normalize, and diff it against
   the intent. Every characteristic must have its annotation with the same nominal, tolerance
   type and limits, and its balloon number. Every datum letter must have a datum symbol. Nothing
   may be `isDangling`. No view may have an `errorState`. Title-block properties must equal the
   part record. This covers TOL-01/04/05/08/09-11, INS-01..06, TBN-02 and SHOP-02/03/07 exactly,
   without reading pixels. Annotation, view and title-block `boundingBoxPoints` give LAY-02,
   LAY-06 and LAY-10 (overlaps, inside the frame) directly.
2. **DXF (geometric lint).** `drawing_lint` reads our SVG today. Onshape gives PDF/DXF/DWG,
   and no SVG that we found. Add `drawing_lint/dxfsheet.py`, which builds the same `SheetModel`
   from a DXF with `ezdxf` (MIT, already a dependency): line class from lineweight and linetype,
   text with MText codes stripped, circles, arrowheads. The rules then run unchanged. Balloons
   come from the JSON (step 1), not the DXF. **Risk:** how Onshape's DXF encodes GD&T frames,
   symbols and fonts (MText font switches, maybe SHX) is unknown. Export with and without
   `textAsGeometry` in P1 and see.
3. **PDF (visual).** Export PDF, render with `pypdfium2` (Apache-2.0/BSD) to the same
   full-sheet and quadrant PNGs `scripts/review_drawings.py` makes, for the visual checker and
   for the GUI. The PDF is what we attach to Carbon.

All three are pinned to the drawing's **microversion**. If the drawing or the part changes in
Onshape after the check (an engineer touches it up, which they will), the approval is stale and
the check runs again before release.

---

## 7. Phased plan

Effort is engineer-weeks for one engineer who knows this codebase, including tests and docs.
It assumes the shop's inputs (below) arrive on time.

| Phase | Scope | Exit criteria | Effort |
|---|---|---|---|
| **P0: auth + read part** | `onshape` module skeleton; API-key signing; OAuth2 code flow against our own private app; read the part, body details, STEP export; run `analyze` on the export; bind features to face/edge ids; spec fetch + `gen_onshape_ops --check`; mock skeleton. **Spikes:** sheet units, view `deterministicId` vs Part Studio edge id, STEP frame, localhost OAuth redirect | Hero parts imported into our sandbox read back; ≥95% of hero features bound to Onshape ids, the rest flagged; 0 schema problems; spike answers written into this doc | 2 |
| **P1: template + views + title block** | `DrawingIntent` refactor (our SVG output byte-stable or reviewed); create a drawing from a template; front + projected + iso + section + detail views; title block through properties; export JSON/PDF/DXF; DXF adapter first cut; call counter | Each hero part gets an Onshape drawing with the right views and a filled title block; read-back diff empty for views and properties; call count measured against the 60-100 estimate | 4 |
| **P2: dims + tolerances from the plan** | Bind to view edges; linear, diameter, radius, angle, ordinate, chamfer; ±/deviation/limits/fit/basic; hole and thread callouts (with Note fallback); notes; inspection symbols tied to dimensions; layout positions from our engine, then a fix-up pass from exported bounding boxes. Needs inch mode (docs/units-imperial.md) if the shop is an inch shop | Every characteristic of every hero part on the Onshape sheet with the right value, tolerance and balloon (JSON diff empty); INS-01..06 pass; no dangling items; LAY-02/06/10 pass from bounding boxes | 4 |
| **P3: GD&T + datums** | `gdt_text.py` frame encoding (all symbols we emit: position, profile, flatness, perpendicularity, parallelism, runout, total runout; Ø zone; MMC/LMC if the plan has them; composite frames); datum symbols on edges and dimensions; surface texture symbols; bolt-circle centermark patterns | Frames render in Onshape exactly like our goldens (visual check against reference PDFs); TOL-04/08/09/10/11 pass from JSON; datum letters follow the profile | 3 |
| **P4: shop profile + lint gate** | `DraftingProfile` model + default; generator, plan and writer read it; linter reads it (`Config` and rule variants) and gains `SHOP-*` rules; DXF adapter hardened; the shop's sample drawings re-created and compared | The shop's own sample parts (or our equivalents, if the samples cannot leave the shop) pass ASME + profile lint with 0 critical / 0 major / ≤2 minor; a checker at the shop signs off three sheets as "to our standard" | 3 |
| **P5: GUI approve → push → release** | Drawing tab shows the Onshape PDF render, the lint findings and a link to open the drawing in Onshape; "Create in Onshape" and "Re-check" actions; approval pins the drawing microversion and fills drawn/checked/approved properties; optional Onshape version and release package; Carbon release attaches the Onshape PDF (and DXF) through the existing `attach_documents` step; an `onshape.model.lifecycle.changed` webhook ([Webhooks][wh]) or a poll marks the approval stale | End to end on the sandbox: upload → plan → Onshape drawing → edit in Onshape → re-check → approve → Carbon item has the Onshape PDF, and the read-back diff is empty | 2-3 |

**Total: about 18-19 engineer-weeks** to a shop-usable P5. P0-P2 (≈10 weeks) give a useful
"plan-driven dimensioned drawing in Onshape" demo. GD&T and the shop profile make it
something the shop can release from.

### Risks

| Risk | Likelihood / impact | Mitigation |
|---|---|---|
| Annual API limit spent by drawing runs (≈60-100 calls each, polls counted) | High / high | Measure in P1; batch; back off; webhooks; budget per run; tell the shop its number up front; App Store route or purchased calls (section 8) |
| View edges cannot be matched to our features reliably (edge merging, silhouettes, `altUniqueIds`) | Medium / high | 3D-coordinate match with tolerances; flag unbound characteristics; never place a non-associative dimension that looks associative |
| Frame string encoding undocumented; changes between releases | Medium / medium | Golden tests from exported frames (export what the UI makes, compare); one module owns it |
| Hole callouts refuse imported (non-Hole-feature) holes | Medium / medium | Note + leader fallback with our callout text; ask the shop whether it models holes with the Hole feature |
| Custom view orientation not usable through the API | Medium / medium | Named views or a modelling rule agreed with the shop |
| Drawing API is young and changes every release (1.223 and 1.224 were large) | High / medium | Pin the schema commit; drift check on every run of the contract lane; small adapter surface |
| Styles only in the template; the shop's template is not to its own standard | Medium / medium | P4 lint catches it; we report it as a template finding, not a drawing finding |
| Engineers edit the drawing in Onshape after the check | Certain / medium | Approval pinned to the microversion; re-check before release |
| API terms or the developer agreement restrict the commercial use | Unknown / high | Maintainers read both before P0 live calls (section 1) |
| ITAR/CUI parts: Onshape is a cloud service outside the shop's boundary | Shop-dependent / high | This integration is off by default; docs/on-prem-itar.md gets an Onshape section; Enterprise GOV is listed by Onshape as a plan, and whether it fits a shop's boundary is the shop's decision |

### What we need from the shop

1. **Their drafting standard document** (or, failing that, 3-5 released sample drawings with the
   parts, which we treat as confidential and keep out of the repo). Without it the profile is a
   guess and P4 cannot exit.
2. **Their Onshape drawing template(s)**, one per sheet size, shared to our sandbox account (or
   copied into it), and the list of company custom properties the title block uses.
3. **Plan tier**: Professional or Enterprise, number of users, and whether other tools already
   spend API calls. This sets the call budget.
4. **A sandbox**: an Onshape document they are happy for us to write into, plus credentials:
   either a company API key pair scoped `OAuth2Read` + `OAuth2Write`, or permission to register a
   private OAuth app in their company Developer settings. Credentials are configured in their
   deployment, never sent to us in plain text and never in the repo.
5. **Modelling conventions**: do they use the Hole feature, named views, configurations, and
   multi-part Part Studios? Do they already put MBD/PMI on parts?
6. **Who signs**: who checks and approves, so drawn/checked/approved map to real people.

---

## 8. Open questions

1. **Distribution.** Self-hosted with the shop's own private app (calls spend the shop's limit,
   no agreement with Onshape needed beyond the API terms) **or** a public App Store app (calls
   are free for users, but we must run a monitored 24/7 hosted service, sign a non-public
   developer agreement and offer a free plan)? This changes the product, not just the code.
2. **Who is the drawing master?** The Onshape drawing (we write it once, the engineer owns it,
   and we only check) or our intent (we can regenerate and overwrite, which loses hand edits)?
   Recommended: we write the first version, then only check and suggest. Never overwrite a drawing
   an engineer has edited.
3. **Does our approval trigger an Onshape release?** The API can create a release package. Some
   shops will want Onshape to stay the system of record for revisions. Others will want our GUI to
   drive it.
4. **Our own sheet for Onshape parts:** keep generating it as the reference and fallback (costs
   nothing in API calls), or stop once the Onshape sheet passes?
5. **MBD as an input.** If the shop already annotates in 3D, should those annotations feed our
   plan (read via the drawing's MBD views) ahead of our own tolerance proposals?
6. **Inch mode first.** A US ASME shop prints in inches. docs/units-imperial.md is a plan, not
   code. It has to land before or with P2. Confirm that ordering.
7. **Call budget policy.** What happens at the limit: stop drawing runs, warn at 80%, or
   let the shop buy more calls? Who pays if we host?
8. **Hole tables.** Build the General-table workaround only if the shop's standard asks for one?
9. **Terms review.** Who reads the Onshape API Terms of Use (and the developer agreement, if
   we choose the App Store) before P0 live calls?

---

## Sources

- [drw]: https://onshape-public.github.io/docs/api-adv/drawings/ (Drawings API guide)
- [keys]: https://onshape-public.github.io/docs/auth/apikeys/ (API keys)
- [oauth]: https://onshape-public.github.io/docs/auth/oauth/ (OAuth2)
- [limits]: https://onshape-public.github.io/docs/auth/limits/ (API limits and terms)
- [errors]: https://onshape-public.github.io/docs/api-adv/errors/ (response codes: 402, 429)
- [store]: https://onshape-public.github.io/docs/app-store/ (App Store)
- [launch]: https://onshape-public.github.io/docs/app-store/checklist/ (Launch checklist)
- [tg]: https://onshape-public.github.io/docs/app-store/testingguidelines/ (Testing guidelines)
- [billing]: https://onshape-public.github.io/docs/api-adv/billing/ (Billing)
- [meta]: https://onshape-public.github.io/docs/api-adv/metadata/ (Metadata)
- [xlate]: https://onshape-public.github.io/docs/api-adv/translation/ (Import and export)
- [assoc]: https://onshape-public.github.io/docs/api-adv/associativity/ (Associativity, `idtranslations`)
- [relmgmt]: https://onshape-public.github.io/docs/api-adv/relmgmt/ (Release management)
- [wh]: https://onshape-public.github.io/docs/app-dev/webhook/ (Webhooks: event names)
- [chg]: https://onshape-public.github.io/docs/changelog/ (API changelog, rel-1.102 to rel-1.224)
- OpenAPI document: https://cad.onshape.com/api/openapi (version 1.224.94820 when read)
- API Explorer, Drawing: https://cad.onshape.com/glassworks/explorer/#/Drawing
- [pointschema] and the other Drawing JSON schemas: https://github.com/onshape-public/onshapedrawingjson (commit `b91c1ac`, no licence file)
- TypeScript drawing client (MIT): https://github.com/onshape-public/onshape-ts-drawing-client
- [tmpl]: https://cad.onshape.com/help/Content/Drawing/custom_drawing_templates.htm (Custom drawing templates)
- [linkprops]: https://www.onshape.com/en/resource-center/tech-tips/tech-tip-linking-properties-to-notes
- [reqtmpl]: https://www.onshape.com/en/resource-center/tech-tips/tech-tip-how-to-require-only-approved-onshape-drawing-templates
- [tou]: https://www.onshape.com/en/legal/terms-of-use (Terms of Use; the API Terms of Use are given in the Developer Portal, not on a public page)
- [mbd]: https://www.ptc.com/en/news/2026/ptc-launches-onshape-mbd-capabilites (MBD launch, 2026-02-26)

[drw]: https://onshape-public.github.io/docs/api-adv/drawings/
[keys]: https://onshape-public.github.io/docs/auth/apikeys/
[oauth]: https://onshape-public.github.io/docs/auth/oauth/
[limits]: https://onshape-public.github.io/docs/auth/limits/
[store]: https://onshape-public.github.io/docs/app-store/
[launch]: https://onshape-public.github.io/docs/app-store/checklist/
[tg]: https://onshape-public.github.io/docs/app-store/testingguidelines/
[billing]: https://onshape-public.github.io/docs/api-adv/billing/
[meta]: https://onshape-public.github.io/docs/api-adv/metadata/
[xlate]: https://onshape-public.github.io/docs/api-adv/translation/
[assoc]: https://onshape-public.github.io/docs/api-adv/associativity/
[relmgmt]: https://onshape-public.github.io/docs/api-adv/relmgmt/
[wh]: https://onshape-public.github.io/docs/app-dev/webhook/
[chg]: https://onshape-public.github.io/docs/changelog/
[pointschema]: https://github.com/onshape-public/onshapedrawingjson/blob/master/definitions/annotations/types/point.schema.json
[tmpl]: https://cad.onshape.com/help/Content/Drawing/custom_drawing_templates.htm
[linkprops]: https://www.onshape.com/en/resource-center/tech-tips/tech-tip-linking-properties-to-notes
[reqtmpl]: https://www.onshape.com/en/resource-center/tech-tips/tech-tip-how-to-require-only-approved-onshape-drawing-templates
[tou]: https://www.onshape.com/en/legal/terms-of-use
[mbd]: https://www.ptc.com/en/news/2026/ptc-launches-onshape-mbd-capabilites
