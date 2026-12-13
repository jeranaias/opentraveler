import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

const dialogStack: symbol[] = [];
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Modal dialog. Closes with the X button, Esc, or a click on the backdrop. */
export function Dialog(props: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
  isDirty?: boolean;
}) {
  const { onClose, isDirty } = props;
  const ref = useRef<HTMLDivElement>(null);
  const downOnBackdrop = useRef(false);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [portalHost, setPortalHost] = useState<HTMLElement | null>(null);

  const attemptClose = useCallback(() => {
    if (isDirty && !confirmDiscard) {
      setConfirmDiscard(true);
      return;
    }
    onClose();
  }, [isDirty, confirmDiscard, onClose]);

  useEffect(() => {
    if (!isDirty) setConfirmDiscard(false);
  }, [isDirty]);

  useEffect(() => {
    setPortalHost(typeof document !== "undefined" ? document.body : null);
  }, []);

  useEffect(() => {
    const id = Symbol("dialog");
    dialogStack.push(id);
    const prevFocus = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;

    const focusInit = () => {
      const root = ref.current;
      if (!root) return;
      const af = root.querySelector<HTMLElement>("[autofocus]:not([disabled])");
      if (af) { af.focus(); return; }
      const first = root.querySelector<HTMLElement>("input:not([disabled]), select:not([disabled]), textarea:not([disabled]), button.primary:not([disabled]), button:not([disabled])");
      first?.focus();
    };
    focusInit();

    const onKey = (e: KeyboardEvent) => {
      if (dialogStack[dialogStack.length - 1] !== id) return;
      if (e.key === "Escape") {
        if (e.defaultPrevented) return;
        e.stopPropagation();
        e.stopImmediatePropagation?.();
        e.preventDefault();
        attemptClose();
        return;
      }
      if (e.key === "Tab" && ref.current) {
        const nodes = [...ref.current.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el.offsetParent !== null || el === document.activeElement);
        if (nodes.length === 0) { e.preventDefault(); return; }
        const first = nodes[0], last = nodes[nodes.length - 1];
        const active = document.activeElement as HTMLElement | null;
        if (!ref.current.contains(active)) {
          e.preventDefault();
          (e.shiftKey ? last : first).focus();
        } else if (e.shiftKey && active === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && active === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey, false);
    return () => {
      const idx = dialogStack.lastIndexOf(id);
      if (idx >= 0) dialogStack.splice(idx, 1);
      document.removeEventListener("keydown", onKey, false);
      if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === "function") {
        prevFocus.focus();
      }
    };
  }, [attemptClose]);

  const content = (
    <div
      className="backdrop"
      onMouseDown={(e) => { downOnBackdrop.current = e.target === e.currentTarget; }}
      onMouseUp={(e) => {
        if (downOnBackdrop.current && e.target === e.currentTarget) attemptClose();
        downOnBackdrop.current = false;
      }}
    >
      <div className={`dialog${props.wide ? " wide" : ""}`} role="dialog" aria-modal="true" aria-label={props.title} ref={ref}>
        <header>
          <h2>{props.title}</h2>
          <button type="button" className="btn icon ghost" aria-label="Close" title="Close (Esc)" onClick={attemptClose}>
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
              <path d="M3 3l8 8M11 3l-8 8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
            </svg>
          </button>
        </header>
        <div className="body">
          {confirmDiscard && (
            <div className="warn-box" role="alert" style={{ marginBottom: 10 }}>
              Unsaved changes — press Escape or click outside again to discard, or continue editing.
            </div>
          )}
          {props.children}
        </div>
        {props.footer && <footer>{props.footer}</footer>}
      </div>
    </div>
  );
  return portalHost ? createPortal(content, portalHost) : content;
}

/** True while any modal dialog is open; review shortcuts are suspended then. */
export function dialogOpen(): boolean {
  return dialogStack.length > 0;
}
