import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { MOCK, api } from "../api";
import { fmtTime } from "../format";
import { opsApi } from "../ops/opsApi";
import type { ConnTest, ConnectionStatus, MappingCheck, People, PersonRow } from "../ops/types";
import "../ops/ops.css";

function backendLabel(backend: string, erpLabel: string): string {
  if (backend === "http") return `${erpLabel} API`;
  if (backend === "db") return `${erpLabel} database (test instance)`;
  if (backend === "mock") return `Mock (in-memory, no ${erpLabel})`;
  return backend;
}

function Row(props: { k: string; children: ReactNode }) {
  return <><dt>{props.k}</dt><dd>{props.children}</dd></>;
}

function SetChip(props: { on: boolean; yes?: string; no?: string }) {
  return props.on
    ? <span className="chip ok"><span className="dot" />{props.yes ?? "Set"}</span>
    : <span className="chip neutral">{props.no ?? "Not set"}</span>;
}

function TestLine(props: { t: ConnTest | null; busy: boolean; erpLabel: string }) {
  const { t, erpLabel } = props;
  if (props.busy) return <span className="muted">Testing…</span>;
  if (!t) return <span className="faint">Not tested since the server started.</span>;
  return (
    <span className={t.ok ? "ops-ok" : t.mock ? "warn-text" : "ops-bad"}>
      {t.ok ? "Connected" : t.mock ? `Not connected (${erpLabel} mock)` : "Failed"}
      <span className="muted"> · {t.message ?? t.error}</span>
      <span className="faint num"> · {fmtTime(t.at)}</span>
    </span>
  );
}

function MappingTable(props: { m: MappingCheck; erpLabel: string; canSeePaths: boolean }) {
  const { m, erpLabel, canSeePaths } = props;
  if (!m.ok) return <div className="warn-box">{m.error}</div>;
  const wcs = m.work_centers ?? [];
  const mats = m.materials ?? [];
  const tools = m.tools ?? [];
  const wcUnmapped = m.unmapped?.work_centers?.length ?? wcs.filter((w) => !w.mapped).length;
  const matUnmapped = m.unmapped?.materials?.length ?? mats.filter((x) => !x.mapped).length;
  const toolUnmapped = m.unmapped?.tools?.length ?? tools.filter((t) => !t.mapped).length;
  return (
    <div className="map-check">
      <p className="muted">
        Shop <b>{m.shop}</b> against {m.mapping?.file_set ? (canSeePaths ? <>the mapping file <span className="num">{m.mapping.file}</span></> : "configured server mapping file") : "no mapping file (MFGR_CARBON_MAPPING is not set)"}.
        {" "}{wcUnmapped + matUnmapped + toolUnmapped === 0 ? "Everything is mapped." : `${wcUnmapped} work center(s), ${matUnmapped} material(s) and ${toolUnmapped} tool(s) are unmapped.`}
        {m.carbon_note && <span className="faint"> {m.carbon_note}.</span>}
        {" "}<a href="#/shop">Edit the shop</a>
      </p>
      <table className="grid compact">
        <thead><tr><th>Work center</th><th>Kind</th><th>{erpLabel} id</th><th>In {erpLabel}</th></tr></thead>
        <tbody>
          {wcs.map((w) => (
            <tr key={w.id} className={w.mapped ? "" : "flagged"}>
              <td><span className="num">{w.id}</span> <span className="muted">{w.name}</span></td>
              <td className="muted">{w.kind}{w.mapped_by === "outside" && <span className="faint"> (supplier process)</span>}</td>
              <td>{w.carbon_id ? <span className="num">{w.carbon_id}</span> : <span className="warn-text">unmapped</span>}</td>
              <td>{w.in_carbon == null ? <span className="faint">not checked</span> : w.in_carbon ? <span className="ops-ok">yes</span> : <span className="ops-bad">missing</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <table className="grid compact">
        <thead><tr><th>Material</th><th>{erpLabel} material item</th></tr></thead>
        <tbody>
          {mats.map((x) => (
            <tr key={x.code} className={x.mapped ? "" : "flagged"}>
              <td><span className="num">{x.code}</span> <span className="muted">{x.name}</span></td>
              <td>{x.carbon_id ? <span className="num">{x.carbon_id}</span> : <span className="warn-text">unmapped: no stock line is written</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <table className="grid compact">
        <thead><tr><th>Tool</th><th>Kind</th><th>{erpLabel} tool item</th><th>In {erpLabel}</th></tr></thead>
        <tbody>
          {tools.length === 0 && (
            <tr><td colSpan={4} className="muted">No tools in the shop. Releases list each operation's tools as unmapped. <a href="#/shop/tools">Add tools</a></td></tr>
          )}
          {tools.map((t) => (
            <tr key={t.id} className={t.mapped ? "" : "flagged"}>
              <td><span className="num">{t.id}</span> <span className="muted">{t.name}</span></td>
              <td className="muted">{t.kind}{t.diameter_mm != null && <span className="num"> Ø{t.diameter_mm} mm</span>}{t.mapped_by === "mapping file" && <span className="faint"> (mapping file)</span>}</td>
              <td>{t.carbon_item ? <span className="num">{t.carbon_item}</span> : <span className="warn-text">unmapped: flagged, not written</span>}</td>
              <td>{t.in_carbon == null ? <span className="faint">not checked</span> : t.in_carbon ? <span className="ops-ok">yes</span> : <span className="ops-bad">missing</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Connections(props: { erpLabel: string; canSeeAdmin: boolean }) {
  const { erpLabel, canSeeAdmin } = props;
  const [s, setS] = useState<ConnectionStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [mapErr, setMapErr] = useState<string | null>(null);
  const [test, setTest] = useState<ConnTest | null>(null);
  const [busy, setBusy] = useState<"" | "test" | "map">("");
  const [map, setMap] = useState<MappingCheck | null>(null);
  const runCtl = useRef<AbortController | null>(null);
  const seqRef = useRef(0);

  useEffect(() => {
    const ac = new AbortController();
    void (async () => {
      try {
        const st = await opsApi.connection(ac.signal);
        if (ac.signal.aborted) return;
        setS(st);
        setTest(st.last_test);
      } catch (e) {
        if (!ac.signal.aborted && (e as Error)?.name !== "AbortError") {
          setErr(e instanceof Error ? e.message : String(e));
        }
      }
    })();
    return () => { ac.abort(); runCtl.current?.abort(); };
  }, []);

  const run = async (what: "test" | "map") => {
    runCtl.current?.abort();
    const ac = new AbortController();
    runCtl.current = ac;
    const seq = ++seqRef.current;
    setBusy(what);
    if (what === "map") { setMapErr(null); setMap(null); }
    try {
      if (what === "test") {
        const res = await opsApi.testConnection(ac.signal);
        if (!ac.signal.aborted && seq === seqRef.current) setTest(res);
      } else {
        const res = await opsApi.checkMapping(ac.signal);
        if (!ac.signal.aborted && seq === seqRef.current) setMap(res);
      }
    } catch (e) {
      if (ac.signal.aborted || (e as Error)?.name === "AbortError" || seq !== seqRef.current) return;
      const msg = e instanceof Error ? e.message : String(e);
      if (what === "test") {
        setTest({
          at: new Date().toISOString(),
          ok: false,
          mock: !!s?.carbon.is_mock,
          backend: s?.carbon.backend ?? "unknown",
          instance: s?.carbon.instance ?? null,
          error: msg,
          message: msg,
        });
      } else {
        setMapErr(msg);
      }
    } finally {
      if (seq === seqRef.current) setBusy("");
    }
  };

  if (err && !s) return <div className="err-box">Could not load the connection: {err}</div>;
  if (!s) return <div className="empty">Loading…</div>;
  const c = s.carbon;
  const notLive = c.is_mock || c.backend !== "http";
  return (
    <>
      <section className="card ops-card">
        <header>
          <h2>{erpLabel} connection</h2>
          <span className="spacer" />
          <TestLine t={test} busy={busy === "test"} erpLabel={erpLabel} />
        </header>
        <dl className="kv">
          <Row k="Backend">{backendLabel(c.backend, erpLabel)} <span className="faint num">CARBON_BACKEND={c.backend}</span></Row>
          {c.backend !== "mock" && <Row k="Instance">{c.instance ? <span className="num">{c.instance}</span> : <span className="warn-text">not set</span>}<span className="faint"> (credentials removed)</span></Row>}
          {c.backend === "http" && <Row k="API key"><SetChip on={c.api_key_set} /> <span className="faint">never shown</span></Row>}
          {c.backend === "db" && <Row k="Database URL"><SetChip on={c.db_url_set} /> <span className="faint">never shown</span></Row>}
          <Row k={`Links to ${erpLabel}`}>{c.app_url ? <span className="num">{c.app_url}</span> : <span className="faint">off (set CARBON_APP_URL for links from the Releases page)</span>}</Row>
          <Row k="Mapping file">
            {c.mapping.file_set
              ? (canSeeAdmin ? <span className="num">{c.mapping.file}</span> : <span className="chip neutral">configured</span>)
              : <span className="faint">not set (MFGR_CARBON_MAPPING)</span>}
          </Row>
        </dl>
        {notLive && (
          <div className="warn-box">
            {MOCK ? `Sample data: no server, so no ${erpLabel} connection.` : `Releases do not go to a live HTTP ${erpLabel} backend (${c.backend}). Set CARBON_BACKEND=http, CARBON_API_URL and CARBON_API_KEY in the server's environment and restart it.`}
          </div>
        )}
        <div className="ops-actions">
          <button className="btn" disabled={!!busy} onClick={() => void run("test")} title={`A read-only call: lists ${erpLabel} work centers. Nothing is written.`}>Test connection</button>
          <button className="btn" disabled={!!busy} onClick={() => void run("map")} title={`Shop work centers, materials and tools with the ${erpLabel} record each maps to`}>{busy === "map" ? "Checking…" : "Check mapping"}</button>
          <span className="spacer" />
          <span className="faint ops-env">Set on the server ({(c.env ?? []).join(", ") || "none reported"}); the browser cannot change them.</span>
        </div>
        {mapErr && <div className="err-box" role="alert" style={{ marginTop: 10 }}>Could not check mapping: {mapErr}</div>}
        {map && <MappingTable m={map} erpLabel={erpLabel} canSeePaths={canSeeAdmin} />}
      </section>
      <section className="card ops-card disabled" aria-disabled="true">
        <header><h2>Onshape</h2><span className="spacer" /><span className="chip neutral">Planned</span></header>
        <p className="muted">{s.onshape.note}. Not available yet.</p>
      </section>
    </>
  );
}

function PeopleTable(props: { rows: PersonRow[]; seen?: boolean }) {
  return (
    <table className="grid compact">
      <thead><tr><th>Name</th><th>Roles</th><th>May approve</th>{props.seen && <><th>Last action</th><th>Actions</th></>}</tr></thead>
      <tbody>
        {props.rows.map((p) => (
          <tr key={p.user}>
            <td>{p.user}{props.seen && p.mode === "local" && <span className="auth-tag" title="Recorded under a typed name in local mode">typed</span>}</td>
            <td className="muted">{p.roles.join(", ") || "—"}</td>
            <td>{p.may_approve ? <span className="ops-ok">yes</span> : <span className="faint">no</span>}</td>
            {props.seen && <><td className="num">{fmtTime(p.last_at)}</td><td className="num">{p.actions}</td></>}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PeoplePanel(props: { canSeeAdmin: boolean }) {
  const [p, setP] = useState<People | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!props.canSeeAdmin) return;
    const ac = new AbortController();
    void (async () => {
      try {
        const res = await opsApi.people(ac.signal);
        if (!ac.signal.aborted) setP(res);
      } catch (e) {
        if (!ac.signal.aborted && (e as Error)?.name !== "AbortError") {
          setErr(e instanceof Error ? e.message : String(e));
        }
      }
    })();
    return () => ac.abort();
  }, [props.canSeeAdmin]);
  if (!props.canSeeAdmin) {
    return (
      <section className="card ops-card">
        <header><h2>People</h2><span className="spacer" /><span className="chip neutral">Restricted</span></header>
        <p className="muted">Auth configuration and the user directory require the approver role.</p>
      </section>
    );
  }
  if (err) return <div className="err-box">Could not load people: {err}</div>;
  if (!p) return <div className="empty">Loading…</div>;
  const src = p.roles_source;
  return (
    <>
      <section className="card ops-card">
        <header><h2>Sign-in</h2><span className="spacer" />
          {p.mode === "local" ? <span className="chip warn-soft">Local mode</span> : <span className="chip ok"><span className="dot" />Signed-in users</span>}
        </header>
        {p.mode === "local" ? (
          <div className="ops-prose">
            <p>There is no sign-in. Every edit, approval and release is recorded under the name typed in the <b>Name</b> field, and that person holds every role, including approver. Approval is refused for an empty name or one that holds markup or a formula.</p>
            <p>For production, run with a sign-in proxy (SSO, OIDC or client certificates) and set <span className="num">MFGR_AUTH_HEADER</span> on the server: the API then records the signed-in user and checks the approver role, and a typed name is ignored.</p>
          </div>
        ) : (
          <dl className="kv">
            <Row k="Identity">{p.mode === "proxy" ? <>from the sign-in proxy header <span className="num">{p.header}</span></> : "from a custom authenticator"}</Row>
            <Row k="Approver role">
              {src.kind === "groups_header" ? <>members of group <span className="num">{src.approver_group}</span> in <span className="num">{src.header}</span> (reviewers: <span className="num">{src.reviewer_group}</span>)</>
                : src.kind === "static_map" ? "the users listed below (MFGR_AUTH_ROLES)"
                  : src.kind === "default" ? <span className="warn-text">nobody: no roles are configured, so every signed-in user is a reviewer only</span>
                    : "set by the custom authenticator"}
            </Row>
          </dl>
        )}
        {p.configured.length > 0 && <><h3>Configured users</h3><PeopleTable rows={p.configured} /></>}
      </section>
      <section className="card ops-card">
        <header><h2>Names in the audit trail</h2></header>
        {p.seen.length ? <PeopleTable rows={p.seen} seen /> : <p className="faint">No one has acted yet.</p>}
        <p className="faint">Roles shown are the ones recorded with each person's latest action.</p>
      </section>
    </>
  );
}

export function SettingsPage(props: { tab: "connections" | "people"; erpLabel?: string }) {
  const erpLabel = props.erpLabel || "ERP";
  const [canSeeAdmin, setCanSeeAdmin] = useState(false);
  useEffect(() => {
    let off = false;
    void api().then((a) => a.me()).then((m) => {
      if (!off) setCanSeeAdmin(!!m && (m.mode === "local" || (m.roles ?? []).includes("approver")));
    }).catch(() => {
      if (!off) setCanSeeAdmin(false);
    });
    return () => { off = true; };
  }, []);
  const go = useCallback((t: string) => { location.hash = t === "people" ? "#/settings/people" : "#/settings"; }, []);
  return (
    <div className="page ops settings">
      <div className="page-head">
        <div className="ph-title">
          <h1>Settings</h1>
          <span className="muted">Read from the server's configuration. Secrets stay on the server.</span>
        </div>
      </div>
      <div className="toolbar">
        <div className="seg" role="tablist" aria-label="Settings section">
          <button role="tab" aria-selected={props.tab === "connections"} className={props.tab === "connections" ? "on" : ""} onClick={() => go("connections")}>Connections</button>
          <button role="tab" aria-selected={props.tab === "people"} className={props.tab === "people" ? "on" : ""} onClick={() => go("people")}>People</button>
        </div>
      </div>
      {props.tab === "connections" ? <Connections erpLabel={erpLabel} canSeeAdmin={canSeeAdmin} /> : <PeoplePanel canSeeAdmin={canSeeAdmin} />}
    </div>
  );
}
