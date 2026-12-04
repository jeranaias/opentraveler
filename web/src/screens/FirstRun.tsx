import { useEffect, useState, type ReactNode } from "react";
import { opsApi } from "../ops/opsApi";
import type { ConnTest, ConnectionStatus } from "../ops/types";
import "../ops/ops.css";

type StepState = "done" | "todo" | "unknown";

function Step(props: { n: number; state: StepState; title: string; children: ReactNode }) {
  return (
    <li className={`fr-step ${props.state}`}>
      <span className="fr-mark" aria-hidden="true">
        {props.state === "done"
          ? <svg width="12" height="12" viewBox="0 0 12 12"><path d="M2.5 6.3l2.3 2.3L9.5 3.8" stroke="currentColor" strokeWidth="1.8" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
          : props.n}
      </span>
      <div className="fr-body">
        <div className="fr-title">{props.title}<span className="sr-only">{props.state === "done" ? " (done)" : " (not done)"}</span></div>
        <div className="fr-text">{props.children}</div>
      </div>
    </li>
  );
}

/** Shown on Parts instead of an empty grid when the store has no drafts (never with sample data). */
export function FirstRun(props: { onUpload: () => void; erpLabel?: string }) {
  const erpLabel = props.erpLabel || "ERP";
  const [s, setS] = useState<ConnectionStatus | null>(null);
  const [test, setTest] = useState<ConnTest | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      try { const st = await opsApi.connection(); setS(st); setTest(st.last_test); }
      catch (e) { setErr(String((e as Error).message ?? e)); }
    })();
  }, []);

  const runTest = async () => {
    setBusy(true);
    try { setTest(await opsApi.testConnection()); }
    catch (e) { setTest({ at: new Date().toISOString(), ok: false, backend: s?.carbon.backend ?? "", instance: null, error: String((e as Error).message ?? e) }); }
    finally { setBusy(false); }
  };

  const shop: StepState = !s ? "unknown" : s.shop.configured ? "done" : "todo";
  const carbon: StepState = !s ? "unknown" : !s.carbon.is_mock && test?.ok ? "done" : "todo";
  const done = [shop, carbon].filter((x) => x === "done").length;

  return (
    <section className="card firstrun" aria-label="Set up OpenTraveler">
      <header>
        <h2>Set up</h2>
        <span className="faint num">{done} of 3 done</span>
      </header>
      {err && <div className="err-box">Could not read the server's setup: {err}</div>}
      <ol>
        <Step n={1} state={shop} title="Configure your shop">
          {s?.shop.configured
            ? <>Shop <b>{s.shop.name}</b>: {s.shop.work_centers} work centers, {s.shop.materials} materials. <a href="#/shop">Shop</a></>
            : s?.shop.source === "error"
              ? <>The shop config could not be read ({s.shop.error}). <a href="#/shop">Shop</a></>
              : <>Drafts are routed on the built-in demo shop until you enter your work centers, rates and materials. <a href="#/shop">Configure the shop</a></>}
        </Step>
        <Step n={2} state={carbon} title={`Connect ${erpLabel}`}>
          {!s ? "Reading the connection…"
            : s.carbon.is_mock ? <>The server releases to an in-memory mock. Set the {erpLabel} backend in the server's environment. <a href="#/settings">Settings</a></>
              : test?.ok ? <>{test.message}. <a href="#/settings">Settings</a></>
                : <>
                  {test ? <span className="ops-bad">Last test failed: {test.error ?? test.message}. </span> : "Not tested since the server started. "}
                  <button className="btn small" disabled={busy} onClick={() => void runTest()}>{busy ? "Testing…" : "Test connection"}</button>
                  {" "}<a href="#/settings">Settings</a>
                </>}
        </Step>
        <Step n={3} state="todo" title="Upload your first STEP">
          The draft gets a routing, an inspection plan and a drawing for an engineer to review.{" "}
          <button className="btn small primary" onClick={props.onUpload}>Upload STEP…</button>
        </Step>
      </ol>
    </section>
  );
}
