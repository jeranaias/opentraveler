import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { opsApi } from "../ops/opsApi";
import type { ConnTest, ConnectionStatus } from "../ops/types";
import "../ops/ops.css";

type StepState = "done" | "todo" | "mock" | "unknown";

const errMsg = (e: unknown): string => (e instanceof Error ? e.message : String(e ?? "unexpected error"));

function Step(props: { n: number; state: StepState; title: string; children: ReactNode }) {
  const sr = props.state === "done" ? " (done)" : props.state === "mock" ? " (mock mode)" : " (not done)";
  return (
    <li className={`fr-step ${props.state}`}>
      <span className="fr-mark" aria-hidden="true">
        {props.state === "done"
          ? <svg width="12" height="12" viewBox="0 0 12 12"><path d="M2.5 6.3l2.3 2.3L9.5 3.8" stroke="currentColor" strokeWidth="1.8" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
          : props.n}
      </span>
      <div className="fr-body">
        <div className="fr-title">{props.title}<span className="sr-only">{sr}</span></div>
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
  const seqRef = useRef(0);
  const testCtl = useRef<AbortController | null>(null);

  const loadConn = useCallback(async () => {
    const seq = ++seqRef.current;
    const ac = new AbortController();
    setErr(null);
    try {
      const st = await opsApi.connection(ac.signal);
      if (ac.signal.aborted || seq !== seqRef.current) return;
      setS(st);
      setTest(st.last_test);
    } catch (e) {
      if ((e as Error)?.name === "AbortError" || seq !== seqRef.current) return;
      setErr(errMsg(e));
    }
  }, []);

  useEffect(() => {
    const seq = ++seqRef.current;
    const ac = new AbortController();
    setErr(null);
    void opsApi.connection(ac.signal).then(
      (st) => {
        if (ac.signal.aborted || seq !== seqRef.current) return;
        setS(st);
        setTest(st.last_test);
      },
      (e) => {
        if ((e as Error)?.name === "AbortError" || seq !== seqRef.current) return;
        setErr(errMsg(e));
      },
    );
    return () => {
      ac.abort();
      testCtl.current?.abort();
    };
  }, []);

  const runTest = async () => {
    testCtl.current?.abort();
    const ac = new AbortController();
    testCtl.current = ac;
    const seq = ++seqRef.current;
    setBusy(true);
    try {
      const res = await opsApi.testConnection(ac.signal);
      if (!ac.signal.aborted && seq === seqRef.current) setTest(res);
    } catch (e) {
      if ((e as Error)?.name === "AbortError" || seq !== seqRef.current) return;
      const msg = errMsg(e);
      setTest({
        at: new Date().toISOString(),
        ok: false,
        backend: s?.carbon.backend || "unknown",
        instance: s?.carbon.instance ?? null,
        error: msg || "connection probe failed",
        message: msg || "connection probe failed",
      });
    } finally {
      if (seq === seqRef.current) setBusy(false);
    }
  };

  const shop: StepState = !s ? "unknown" : s.shop.configured ? "done" : "todo";
  const carbon: StepState = !s ? "unknown" : s.carbon.is_mock ? "mock" : test?.ok ? "done" : "todo";
  const done = [shop === "done", carbon === "done"].filter(Boolean).length;
  const shopName = s?.shop.name || "unnamed shop";
  const shopWcs = s?.shop.work_centers ?? 0;
  const shopMats = s?.shop.materials ?? 0;

  return (
    <section className="card firstrun" aria-label="Set up OpenTraveler">
      <header>
        <h2>Set up</h2>
        <span className="faint num">{done} of 2 prerequisites done</span>
      </header>
      {err && (
        <div className="err-box" role="alert">
          Could not read the server's setup status.{" "}
          <button type="button" className="btn small" onClick={() => void loadConn()}>Retry</button>
        </div>
      )}
      <ol>
        <Step n={1} state={shop} title="Configure your shop">
          {s?.shop.configured
            ? <>Shop <b>{shopName}</b>: {shopWcs} work centers, {shopMats} materials. <a href="#/shop">Shop</a></>
            : s?.shop.source === "error"
              ? <>The shop configuration could not be parsed cleanly — review it on <a href="#/shop">Shop</a>.</>
              : <>Drafts are routed on the built-in demo shop until you enter your work centers, rates and materials. <a href="#/shop">Configure the shop</a></>}
        </Step>
        <Step n={2} state={carbon} title={`Connect ${erpLabel}`}>
          {!s ? "Reading the connection…"
            : s.carbon.is_mock ? <>Mock {erpLabel} backend active (in-memory only — configure a live target in server settings when ready). <a href="#/settings">Settings</a></>
              : test?.ok ? <>{test.message || "Connected"}. <a href="#/settings">Settings</a></>
                : <>
                  {test ? <span className="ops-bad">Last test failed ({test.error || test.message || "check Settings"}). </span> : "Not tested since the server started. "}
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
