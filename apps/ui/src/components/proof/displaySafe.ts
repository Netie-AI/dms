/**
 * Display-only scrub for the open proof panel. Cortex still owns grants and
 * execute. This file never decides intent, lane, or abstain.
 *
 * SQL: credential shapes (DSN, password= / token= assignments, provider key
 * prefixes). Copy uses the same string as the Query tab.
 * Sources: allowlisted labels only. origin_uri and snippet are dropped.
 * member is shown only when it is a column on the executed rows.
 */

const REDACT = "[redacted]";

/** Same DSN family as dms_core.harness_sec._URL_SECRET_RE. */
const DSN_RE =
  /\b(?:postgres(?:ql)?|mysql|mongodb|redis|amqp|sqlite):\/\/\S+/gi;

/** user:pass@ in any URL, after DSN replacement. */
const USERINFO_RE = /:\/\/[^/\s]+:[^@/\s]+@/g;

/**
 * Assignment of a secret-like key. Column names such as token stay; only
 * `token=` / `password:` values are replaced.
 */
const ASSIGN_RE =
  /\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|credential|dsn)\s*[=:]\s*(?:'[^']*'|"[^"]*"|[^\s,;]+)/gi;

/** Same prefixes as dms_core.harness_sec._KEY_RE plus Bearer. */
const KEY_RE =
  /\b(?:Bearer\s+|ov_|sk-ant-|sk-|gsk_|cursor_|crsr_)[A-Za-z0-9_\-]{8,}/gi;

export function displaySql(sql: string): string {
  if (!sql) return sql;
  let out = sql.replace(DSN_RE, REDACT);
  out = out.replace(USERINFO_RE, `://${REDACT}@`);
  out = out.replace(ASSIGN_RE, (m) => {
    const sepAt = m.search(/[=:]/);
    return `${m.slice(0, sepAt + 1)}${REDACT}`;
  });
  return out.replace(KEY_RE, REDACT);
}

export type DisplaySource = {
  ref_id: string;
  container: string;
  member?: string;
};

/**
 * Labels for the Sources tab. Never copies origin_uri, snippet, or extra
 * envelope keys. member only when it is in grantedMembers (row columns).
 */
export function displaySource(
  raw: unknown,
  grantedMembers: ReadonlySet<string>,
): DisplaySource | null {
  if (!raw || typeof raw !== "object") return null;
  const rec = raw as Record<string, unknown>;
  if (typeof rec.ref_id !== "string" || typeof rec.container !== "string") {
    return null;
  }
  const out: DisplaySource = { ref_id: rec.ref_id, container: rec.container };
  if (typeof rec.member === "string" && grantedMembers.has(rec.member)) {
    out.member = rec.member;
  }
  return out;
}
