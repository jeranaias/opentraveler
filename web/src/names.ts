// Typed names (local mode). Mirrors name_problem in src/mfgr/api/auth.py: the API refuses
// the same names, this check only says so before the request is sent.

const NAME = /^[\p{L}\p{N}][\p{L}\p{N}\p{M}_ .,'@()-]*$/u;
export const MAX_NAME = 80;

/** Why `name` cannot be recorded as the person acting, or null when it can. */
export function nameProblem(name: string | null | undefined): string | null {
  const n = (name ?? "").trim();
  if (!n) return "a name is required";
  if (n.length > MAX_NAME) return `a name is at most ${MAX_NAME} characters`;
  if (!NAME.test(n)) return "a name may hold letters, digits, spaces and . , ' - _ @ ( ), and starts with a letter or digit";
  if (!/\p{L}/u.test(n)) return "a name needs at least one letter";
  return null;
}

let localMode = true;
let typed = "";
/** App calls this on every render: the auth mode (from GET /me) and the Name field as typed.
 *  In proxy mode the name comes from the sign-in, not the field. */
export function setActing(local: boolean, typedName: string) {
  if (localMode === local && typed === typedName) return;
  localMode = local;
  typed = typedName;
}

/** Throws when approving would record an empty or script-like typed name (local mode only). */
export function guardApproverName(explicitName?: string) {
  if (!localMode) return;
  const candidate = explicitName !== undefined ? explicitName : typed;
  const p = nameProblem(candidate);
  if (p) throw new Error(`Approval needs a person's name in the Name field: ${p}.`);
}
