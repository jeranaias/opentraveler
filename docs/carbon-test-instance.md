# Carbon ERP test instance

A self-hosted Carbon used only to test the release path (`mfgr.carbon.release` with
`DbBackend`). It runs on the shared test machine (Windows, Docker Desktop,
WSL; see [TESTBENCH.md](TESTBENCH.md), 'The test machine') as one compose project, `mfgr-carbon`, next to everything else
on that machine.

Carbon is AGPL, and `packages/ee` plus `*.ee.*` files are under Carbon's commercial
license. We never modify Carbon, never copy its code into this repo, and never touch
its EE gate. The instance runs the `community` edition. We use Carbon's own
Dockerfile, its pinned public images, its config files (bind-mounted read-only from
an unmodified clone) and its own migration and seed commands. Our code knows only
interface facts: table names, column names and enum values.

## Layout

| What | Where |
|---|---|
| Carbon clone (pristine) | WSL `~/carbon` (`up.sh` clones it with `--depth 1`) |
| Secrets + test `.env` | WSL `~/.mfgr-carbon/` (mode 700, outside the repo) |
| Compose file | `testbench/carbon/compose.yml` |
| Bring-up / tear-down | `testbench/carbon/up.sh`, `testbench/carbon/down.sh` |
| ssh helper (laptop -> test machine, retries flaky sshd) | `testbench/carbon/jssh.sh` |

Ports are chosen so nothing else on the machine collides with them:

| Service | Port | Exposure |
|---|---|---|
| ERP UI | 3010 | private network: `http://<test-host>:3010` |
| Supabase API gateway (envoy) | 54321 | private network: `http://<test-host>:54321` (the browser calls it) |
| Mail catcher UI (inbucket) | 54324 | private network: `http://<test-host>:54324` |
| Postgres | 54329 | `127.0.0.1` only (tests run on the same machine) |

The stack does not use Swarm, Caddy, ports 80/443, Supavisor, Realtime, imgproxy, Studio,
edge functions or the MES app. Carbon's production recipe
(`contrib/deploying/simple-docker-caddy`) does use these. They are left out because
the release path does not need them.

## Commands

All commands run on the test machine. Before any heavy step, check the load, and run one heavy
job at a time. Never touch other jobs or processes on the machine.

From the laptop:

```bash
# Check load and disk
bash testbench/carbon/jssh.sh 60 "fsutil volume diskfree C:"
bash testbench/carbon/jssh.sh 120 "wsl -d $OT_TEST_WSL_DISTRO -- bash -lc 'uptime; df -h /'"

# Copy the testbench to the test machine (jtest.sh does the same tar/ssh for tests),
# then run it in WSL:
bash testbench/carbon/jssh.sh 3600 "wsl -d $OT_TEST_WSL_DISTRO -- bash -lc 'cd ~/mfgr-runs/<run> && bash testbench/carbon/up.sh'"
```

In WSL on the test machine:

```bash
bash testbench/carbon/up.sh          # DB tier: postgres, gotrue, postgrest, storage, gateway,
                                     # then Carbon migrations + seed. Enough for DbBackend tests
                                     # once a company exists.
bash testbench/carbon/up.sh full     # adds the ERP UI, Inngest, Redis and the mail catcher
bash testbench/carbon/down.sh        # stop, keep data
bash testbench/carbon/down.sh --wipe # stop and delete this project's volumes only
```

`up.sh` takes these steps, in this order:

1. **Preflight.** It refuses to start without enough free disk (6 GB for the DB tier,
   20 GB for full), checking both WSL `/` and `C:`. It also refuses when the load
   average is at or above 75 % of the CPUs, or when Docker is not reachable.
2. **Clone.** It clones Carbon to `~/carbon` if missing, and refuses to continue if the
   clone has local changes.
3. **Secrets.** It generates them once into `~/.mfgr-carbon/secrets/` using the same
   rules as Carbon's `deploy.sh init`:
   - `postgres_password`, with `postgrest_db_uri` derived from it;
   - the session and Inngest keys;
   - the JWT/anon/service key trio, from Carbon's `scripts/gen-supabase-keys.sh`.
4. **Images.** It builds them with Carbon's unmodified Dockerfile. This step is heavy,
   needs about 8 GB of RAM, and is skipped when the image exists (`REBUILD=1` forces it):
   - `docker build --target bootstrap -t mfgr-carbon/bootstrap:local ~/carbon`
   - full tier only: `docker build --build-arg APP=erp -t mfgr-carbon/erp:local ~/carbon`
5. **Services.** `docker compose -p mfgr-carbon -f testbench/carbon/compose.yml up -d --wait postgres gotrue postgrest storage gateway`.
6. **Migrations and seed.** `docker compose ... --profile tools run --rm migrate` runs
   Carbon's own commands in `/repo/packages/database`:
   - `pnpm exec supabase migration up --include-all --db-url postgresql://supabase_admin:...@postgres:5432/postgres`
   - then `pnpm exec tsx src/seed.ts`, which creates the instance admin `ADMIN_EMAIL`
     (default `admin@test.invalid`).
7. **Test connection file.** It writes `~/.mfgr-carbon/.env` with
   `CARBON_DSN=postgresql://postgres:...@127.0.0.1:54329/postgres`.

## Admin user and company

- **Admin user.** The seed creates the admin account. Sign-up is off and sign-in uses a
  magic link. Open `http://<test-host>:3010`, enter the admin email, and read the link in
  the mail catcher at `http://<test-host>:54324`. All mail goes to the catcher; nothing
  leaves the machine.
- **Company.** Create it with Carbon's onboarding screens, the first time you sign in.
  Onboarding sets up the company, its first location and the user's `userToCompany`
  row. The tests then pick up the only company and an `employee` user in it. Override
  either with `CARBON_COMPANY_ID` / `CARBON_USER_ID`.

## Tests

```bash
bash scripts/jtest.sh carbon-db tests/test_carbon_db_release.py -s
```

The tests skip cleanly when there is no DSN, when Postgres is unreachable, when
migrations are missing, or when no company exists. They cover:

- a first release, with an empty read-back diff;
- a re-release, which is a no-op with no duplicate rows and the same ids;
- every backend step run twice on the same Draft version;
- a changed routing, where a new version replaces the Active one, the old one is
  archived unchanged, and only one method and one plan are Active;
- an unapproved draft, which is refused before any write;
- 100 releases in a loop, printing `CARBON_DB_100: N/100`.

## How DbBackend writes (Carbon invariants it keeps)

Driver: pg8000 (BSD). `DbBackend.read_back` returns the same shape as `HttpBackend.read_back`,
so `mfgr.carbon.release.release` and `mfgr.carbon.queue.release_via_queue` drive either backend,
and both use the same read-back diff (`mfgr.carbon.release.diff`).

**General rules**
- Every row gets `companyId` plus `createdBy`/`updatedBy`.
- The table defaults generate the ids.
- Our own ids are kept under `customFields.mfgr` (process, work center and operation
  rows), so the backend finds its rows again on the next run.

**Item and part**
- Each part revision is one `item` row (`type` Part, `readableId` = part number,
  `revision`), plus a `part` row keyed by the readable id.
- Carbon's insert interceptors create the related item rows and the first Draft
  `makeMethod`.

**Make method**
- Operations are written only into a Draft `makeMethod`.
- If the item already has an Active method, a new version `max(version) + 1` is
  created. An Active or Archived version is never edited.
- Activation locks all versions of the item, archives the Active one, then activates
  the Draft.

**Operations**
- Operations are `methodOperation` rows, with `order` = our seq and these times:
  - setup in `Total Minutes`;
  - labor and machine in `Minutes/Piece`.
- Read-back converts every Carbon time unit back to minutes.

**Inspection plan**
- The plan is an `inspectionDocument` named `<part> rev <rev> inspection plan`, with one
  `inspectionFeature` per characteristic (`label` = characteristic id).
- Nominal and tolerances are written as plain decimal text.
- Publishing a new version archives the Active one and repoints method operations and
  item assignments, the same way Carbon's own activation does.

**Sampling**

| Our rule | Carbon fields |
|---|---|
| `all` | `All` |
| `first_last` | `First` with a sample of 2 (Carbon has no first-plus-last plan) |
| `every_n` | `Percentage` of 100/n |
| `aql` | `AQL`, level II, Normal |

## Master data stays Carbon's (the Carbon mapping)

The ERP admin owns work centers, their rates, processes, locations, material items
and suppliers. A release never renames or re-rates any of them. The admin keeps a JSON
mapping file and points `MFGR_CARBON_MAPPING` at it (format in
`src/mfgr/carbon/mapping.py`).

**Mapping keys**

| Key | Meaning | If missing |
|---|---|---|
| `work_centers`, `processes` | our id -> existing Carbon id | DB: a record an earlier opt-in release created (tagged `customFields.mfgr.id`). HTTP: a record with the same name, with a warning to map it. Otherwise the release stops and names every missing record. |
| `create_missing` | a release may create missing work centers and processes | off by default; the test suite turns it on |
| `location_id` | where new records go | the company's only location; with several, the release refuses to pick |
| `materials` | our shop material code -> readable id of a Carbon Material item | no stock line; flagged |
| `outside` | our outside work center -> Carbon supplier process, optional lead days, minimum cost, unit cost | supplier, lead time and cost left empty; flagged |

**Warnings and flags.** `ReleaseResult.warnings` lists two kinds of entry.
- Master-data differences, such as "work center VMC-01 (Carbon wc_…): laborRate is 99 in
  Carbon, 65 in our shop config; Carbon kept".
- The flags stored on the released make-method version (`customFields.mfgr.flags`).
  Carbon keeps showing these until someone fixes the data.

**Stock line (`methodMaterial`).**
- What it holds: the release writes one line, the mapped Material item, from
  `geometry.stock` and `stock_size_mm`. It is tagged `customFields.mfgr.stock`; other lines
  an engineer adds in Carbon are left alone.
- Quantity per part, in the item's unit of measure:
  - each (`EA`/`PC`): 1;
  - length (`MM`/`CM`/`M`/`IN`/`FT`): the blank length;
  - mass (`G`/`KG`/`LB`): the blank's volume times the material density.
- Any other unit, or a material that isn't mapped, gives no line and a flag. Items are
  never invented.

**Outside processing.**
- Outside operations get `operationSupplierProcessId`, `operationLeadTime`,
  `operationMinimumCost` and `operationUnitCost`.
- Lead time and minimum cost come from Carbon's supplier process unless the mapping
  overrides them.
- DbBackend writes a value we don't know as NULL and flags it, never as 0. Over the API a
  number can't be sent empty, so Carbon's column default (0) shows and the flag says so; the
  read-back diff accepts a 0 lead time only with that flag.

**Approval record.**
- The Draft make-method version gets `customFields.mfgr.approval`: approver, approval time,
  draft id, and a sha256 of what was released (part, operations, characteristics, stock).
- The read-back diff compares it. Re-approving the same content creates a new version,
  because an Active version is never edited.

**Documents.**
- DbBackend (test instance only): the drawing PDF/DXF and the STEP are uploaded through
  Carbon's storage API with the service-role key in `~/.mfgr-carbon/secrets`. That key
  bypasses row-level security, so DbBackend refuses it unless the config marks a test
  instance (`test_instance=True` or `MFGR_CARBON_TEST_INSTANCE=1`).
- HttpBackend: the same files go up over the API (below), with no storage key.
- Either way the files land in the company bucket under `<companyId>/parts/<itemId>/`,
  which is where Carbon's item Files tab reads.
- A file whose MD5 matches what is already stored is not uploaded again.
- The read-back checks the names and sizes.

**Over the API (HttpBackend).** Same records as DbBackend, through operations checked
against the live OpenAPI document of the pinned Carbon (`scripts/gen_carbon_ops.py --check`:
0 problems). Details and what is still unproven live: [docs/carbon.md](carbon.md).

**Queue path.** `release_via_queue` runs the same steps as `release()`, documents included,
and uses the same read-back diff.

## Status (2026-11-27, 20:10)

- **Up.** postgres, gotrue, postgrest, realtime, storage, gateway, inbucket, redis,
  inngest and the ERP run as compose project `mfgr-carbon` on the test machine. All Carbon
  migrations are applied and the seed ran, so the admin account `admin@test.invalid` exists.
- **Reachable.** The ERP login page answers at `http://<test-host>:3010`. The sign-in mail
  (6-digit code plus magic link) arrives in the catcher at `http://<test-host>:54324`.
- **Company onboarded** through Carbon's own screens: "OpenTraveler Test Shop", no demo data.
- **DB test backend.** 100/100 releases pass with DbBackend, the direct-Postgres test path
  (`docs/status/carbon_db.json`, labelled "DB test backend", has the timings). This is not the
  path a customer has; see [docs/carbon.md](carbon.md) for the API path.
- **Hero part released (DB test backend).** `testbench/carbon/release_hero.py` takes
  `examples/hero/robot_elbow_bracket` through the real pipeline (STEP, geometry, routing,
  inspection), answers the two routing questions as the reviewer, and releases it with DbBackend. The result is OT-1001 rev A, 11
  operations and a 95-characteristic inspection plan, with an empty read-back diff. To view it,
  open `/x/part/<item id>/details` and `/x/part/<item id>/make/<make method id>`; the script
  prints both ids.
  - The current version (version 2, released after the master-data fixes) carries the
    approval record, and its STEP is in the item's Files.
  - It has two open flags, left on purpose because no such records exist in this test
    company:
    - op 90 anodize has no supplier process;
    - AL6061-T6 is not mapped to a Material item.
  - The drawing generator is not on this branch, so the drawing record is a marked stub
    and no drawing file is attached.
  - The two routing questions point at gaps in the routing parser:
    - the material spelling "aluminium" is not one of the 6061 aliases;
    - a comma inside the finish splits "MIL-A-8625 Type II Class 1" off as an unknown finish,
      although the anodize operation is routed.
- **Time precision.** Carbon stores `setupTime`, `laborTime` and `machineTime` as
  NUMERIC(10,2), so `release.diff` compares operation times at 2 decimals. Without that, a
  3-decimal estimate shows as a read-back difference and forces a new version on every release.

**Carbon version pin (2026-11-27, 20:52).** `up.sh` checks out Carbon `78c72afe1`
(2026-11-24), the commit before Carbon's page-level permissions change (`11b0839da`,
#1958).

- **The bug.** From that change on, a signed-in user with no company role, such as the
  first admin during onboarding, is refused by routes the onboarding screens call.
  For example, `/api/countries` now uses `authorize(request)` without
  `allowPortalAccounts`. The refusal (`permission_denied`, then "Service function
  refused: 'user'") destroys the session.
- **What onboarding showed.** The Country list was empty, `/api/countries` returned a
  302 to `/login`, and the session was gone.
- **Moving the pin.** Move it forward once upstream fixes this. A different pin
  requires `rebuild.sh` (wipe plus up), and `up.sh` refuses a database that a different
  Carbon version migrated.
- **Checking it without a browser.** `bash testbench/carbon/verify_onboarding.sh` (in
  WSL) signs the admin in the way the browser does: a GoTrue admin link, then
  `/auth/v1/verify`, then Carbon's `/callback`. It then loads every onboarding route
  and `/api/countries`, and creates nothing.
- **Inngest.** It calls the ERP back under `ERP_URL` (the test machine's host name; up.sh takes it from MFGR_CARBON_HOST or OT_TEST_HOST), so its
  container maps that name to the host.

Lessons from the bring-up (the scripts now handle these):
- Long jobs run as systemd units (`bg.sh`), because WSL kills `nohup`'d children when
  the ssh/wsl.exe session ends.
- Detached runs cannot reach Docker Desktop's Windows credential helper, so the scripts
  use their own `DOCKER_CONFIG` with anonymous public pulls.
- Carbon's migrations need the `realtime.*` schema, which the Realtime service creates
  when it starts; `up.sh` waits for it before migrating.
- `DOMAIN` stays empty for plain-http access; otherwise Carbon sets Secure, domain-scoped cookies.
- Remote commands pass through cmd.exe, so they cannot contain `|`, `&`, `>` or `||`.
  Use the helper scripts (`status.sh`, `push.sh`, `wait.sh`).
- A disk-full episode left zero-byte files in uv's Python install and cache. If
  jtest.sh fails with "Exec format error" or "invalid wheel", run
  `uv python install --reinstall 3.12` and `uv cache clean`.

## Test records and cleanup

Our tests create these records in the test company, and only these:
- the test shop: work centers tagged `customFields.mfgr.id` = `T-*`, and processes tagged `T-P-*`;
- test parts `TB-<RUN>-...`, the stock item `TB-AL6061-PLATE`, and the supplier `TB Anodizer`.

`tests/test_carbon_db_release.py` removes its own run's parts on teardown. It then removes
the test shop, unless parts from other runs still exist. Set `MFGR_CARBON_KEEP_TEST_RECORDS=1`
to keep them for inspection.

`testbench/carbon/cleanup_test_records.py` lists what is left, without deleting anything. Add
`--delete` to remove it all in one transaction. It refuses to delete if any other item still
uses a test work center or process. OT-1001 and the shop's real work centers are never touched.
