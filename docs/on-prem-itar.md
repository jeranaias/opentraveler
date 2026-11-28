# On-prem, air-gapped and ITAR / CUI deployment notes

This page is for shops whose parts are export-controlled (ITAR/EAR) or Controlled Unclassified Information, and who must meet NIST SP 800-171 / CMMC Level 2. It covers deployment practice. It is not legal advice, and it does not make anyone compliant on its own: your System Security Plan decides.

## What leaves the building: nothing, if you configure it so

Verified in the code as of round 1:
- **No model calls, telemetry, analytics, CDN fonts or update checks** in `src/` or `web/src`. Every number is computed locally. The review UI is a static bundle served by the API.
- The **only outbound connection** is the configured Carbon backend:
  - `CARBON_BACKEND=mock` (the default) keeps everything in-process;
  - `http` talks to `CARBON_API_URL`;
  - `db` talks to `CARBON_DB_URL`.
- **For CUI, Carbon must be self-hosted inside the same boundary.** A hosted ERP outside your enclave is an outbound CUI flow and needs its own authorization (FedRAMP Moderate equivalency, a DFARS 252.204-7012 flow-down).

### Verify it yourself

Run the container on a network with no route out, then draft and release a part:

```sh
docker network create --internal opentraveler-isolated
docker run --rm --network opentraveler-isolated -p 127.0.0.1:8000:8000 -v opentraveler-data:/data opentraveler:local
```

Upload, draft, approve and release (to the mock). Every step works. Anything that tried to reach the internet would fail loudly.

## Air-gapped install

The Dockerfile downloads node, npm packages, PyPI wheels and the uv binary at **build** time. Build outside the enclave, then move the image across with a hash:

```sh
# connected build machine
docker compose build
docker save opentraveler:local | gzip > opentraveler.tar.gz
sha256sum opentraveler.tar.gz > opentraveler.tar.gz.sha256

# transfer by your approved media procedure; inside the enclave:
sha256sum -c opentraveler.tar.gz.sha256
docker load < opentraveler.tar.gz
docker compose up -d          # no build step: the image is already present
```

Do the same for the Carbon images if you self-host Carbon. Record the image digest in your SSP's software inventory. Signed release images and an SBOM per release are on the gap list (G008).

## Access control and identity (800-171 3.1, 3.5)

The API does not sign anyone in itself. With no configuration it runs in **local mode**: the acting user is whatever name the client sends, every role is granted, and the UI and every audit row say `local`. That is only acceptable on a single-user laptop. Compose binds the API to `127.0.0.1` only. To serve the shop LAN, use **proxy mode**:

1. Put a reverse proxy in front: Caddy, nginx, Traefik or IIS ARR.
   - Terminate **TLS** there (FIPS-validated modules if your SSP requires them).
   - Authenticate there against your IdP (AD/LDAP, Entra ID, Okta, Keycloak) with OIDC or forward-auth.
2. The proxy passes the authenticated user name in a header and strips any copy the client sent. Optionally it also passes the user's groups.
3. Tell the API to trust that header, and only from the proxy:

   ```sh
   MFGR_AUTH_HEADER=X-Forwarded-User          # the identity header the proxy sets
   MFGR_AUTH_PROXY_SECRET=<random>            # the proxy sends it as X-Proxy-Secret
   MFGR_AUTH_ROLES_HEADER=X-Forwarded-Groups  # optional: groups from the IdP
   MFGR_ROLE_REVIEWER_GROUP=mfg-reviewers
   MFGR_ROLE_APPROVER_GROUP=mfg-approvers
   # or a static map instead of groups:
   # MFGR_AUTH_ROLES="ann=approver,bo=reviewer"   (or a path to a JSON file)
   ```

   In proxy mode the API answers 401 without the header (or with a wrong secret), and ignores names in request bodies. Every edit, approval and release in the audit trail is a signed-in identity, with how it was established (`auth.mode`, `auth.roles`).

**Roles** (800-171 3.1.2, 3.1.5): `reviewer` uploads, edits, confirms and answers questions; `approver` also approves and releases. Signed-in users with no mapped group are reviewers. Approval needs a reason for every flagged line accepted as drafted, and critical lines and the drawing each need their own confirmation and reason (G006).

**Separation of duties** (800-171 3.1.4, panel gap G047): set

```sh
MFGR_INDEPENDENT_APPROVAL=1
```

and the API refuses approval (409) by anyone who edited, confirmed, resolved a merge or answered a question in the revision being approved. The refusal is logged in the audit trail as `approval_refused`, and the review UI shows the reason in the approve dialog. Authorship counts per revision: a change to a released draft starts a new revision, and only what was done in that revision counts. It is off by default, so a one-person shop can still approve its own work. With it on, plan for at least two approvers.

The **MCP server** (`--profile mcp`) lets an assistant act through the API as the same signed-in identity, with the same roles and the same independent-approval rule; no tool takes a person's name (G033). In a CUI environment, either don't run it, or run it behind the same proxy with only a local, approved model client inside the boundary.

## Data at rest

- Everything lives in the `opentraveler-data` volume:
  - the SQLite database (drafts, audit, jobs);
  - the uploaded STEP files;
  - the generated drawings and exports.
- Put the volume on an encrypted disk (BitLocker, LUKS) inside the boundary.
- Back it up with your other CUI data. The audit table is append-only: SQLite triggers abort UPDATE and DELETE.
- Retention: the audit trail is needed for as long as your quality records are (often 10 years or more in aerospace). Export it with `GET /drafts/{id}/audit`.

## Secrets

- `CARBON_API_KEY` and `CARBON_DB_URL` are read from the environment.
  - Keep them out of `docker-compose.yml`: use an `.env` file with mode 600, or your orchestrator's secret store.
  - Don't paste them into support tickets.
  - `*_FILE` variables for Docker secrets are on the gap list (G038).
- Give the Carbon API key the smallest scope Carbon allows for items, methods and quality documents, and rotate it on staff changes.
- Document upload (drawing and STEP into the item's Files) uses Carbon's storage API. On the test instance it runs with the storage **service-role key**, which bypasses row-level security. Never configure that key on a production install. Keep the secrets file outside the repository and the data volume, readable only by the service account.
- The `db` backend is for a self-hosted **test** instance only. It connects with a role that bypasses Carbon's row-level security; never point it at production.

## Logs and audit (800-171 3.3)

- The application audit trail lives in the database. Container logs (`docker logs`) carry request lines.
- Ship both to your SIEM. A JSONL/syslog exporter for the audit table is on the gap list (G039).
- Uploaded file names are sanitised before they touch the disk; part numbers and descriptions appear in logs and in Carbon, so treat logs as CUI.

## Markings

Drawings, travelers and AS9102 forms carry part data. Today they have no field for:
- an export-control statement;
- a distribution statement;
- a CUI banner.

That is panel gap G029. Until it is closed, mark printed and exported documents per your marking procedure.

## Checklist

- [ ] Image built outside, digest recorded, loaded inside.
- [ ] API reachable only through the TLS proxy; the proxy authenticates against the IdP.
- [ ] Proxy mode on (`MFGR_AUTH_HEADER`, `MFGR_AUTH_PROXY_SECRET`); roles from IdP groups; `/me` shows `mode: proxy`.
- [ ] Carbon self-hosted inside the boundary (or the mock); no other outbound route.
- [ ] `opentraveler-data` on encrypted storage, backed up, with retention set.
- [ ] Secrets out of compose files; Carbon key least-privilege.
- [ ] MCP server not running, or approved.
- [ ] Container and audit logs to the SIEM.
