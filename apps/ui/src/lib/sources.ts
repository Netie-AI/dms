/** The connect page: what the API sends, and the words for it (DMS_SOURCES_PAGE). */

export type SourceKindInfo = {
  kind: string;
  label: string;
  port: number;
  place: string;
  files: boolean;
  available: boolean;
  why: string;
};

export type SourceProblem = { code: string; said: string; fix: string; at?: string | null };

export type FoundTable = {
  name: string;
  rows: number | null;
  about: boolean;
  view: boolean;
  files?: number;
  bytes?: number;
  problem: string;
};

export type TestResult =
  | {
      ok: true;
      login: string;
      line: string;
      tables: FoundTable[];
      left_out: { name: string; why: string }[];
      left_out_count?: number;
      listing_complete?: boolean;
    }
  | { ok: false; problem: SourceProblem };

export type SourceMode = "live" | "daily";

export type ConnectedSource = {
  source_id: string;
  name: string;
  kind: string;
  label: string;
  address: string;
  line: string;
  mode: SourceMode;
  tables: { name: string; rows: number | null; cut: boolean }[];
  last_read_at: string | null;
  copying: boolean;
  missing: string[];
  problem: SourceProblem | null;
};

export type SourcePlace = {
  kind: string;
  host: string;
  port: number;
  database: string;
  line: "verified" | "encrypted" | "off";
};

export type LoginWords = { user: string; password: string; hint: string };

/** What the two login boxes are called for each kind. */
export function loginWords(kind: string): LoginWords {
  if (kind === "s3") {
    return {
      user: "Access key ID",
      password: "Secret access key",
      hint: "Use a key that may only list and read this bucket.",
    };
  }
  if (kind === "azure_blob") {
    return {
      user: "Storage account",
      password: "Account key",
      hint: "An account key can also write. DMS only reads with it.",
    };
  }
  return {
    user: "User name",
    password: "Password",
    hint: "Use a login that may only read.",
  };
}

export function hostHint(kind: string): string {
  if (kind === "s3") return "s3.ap-southeast-1.amazonaws.com";
  if (kind === "azure_blob") return "youraccount.blob.core.windows.net";
  return "db.company.com";
}

const number = new Intl.NumberFormat("en-US");

function size(bytes: number): string {
  if (bytes < 1_000_000) return `${Math.max(1, Math.round(bytes / 1000))} KB`;
  return `${number.format(Math.round(bytes / 1_000_000))} MB`;
}

/** How long a table is, and how sure that is. Never a guess shown as a count. */
export function tableSize(t: FoundTable): string {
  if (t.files !== undefined) {
    return `${number.format(t.files)} ${t.files === 1 ? "file" : "files"}, ${size(t.bytes ?? 0)}`;
  }
  if (t.view) return "view";
  if (t.rows === null) return "rows not known";
  if (t.about) return `about ${number.format(t.rows)} rows`;
  return `${number.format(t.rows)} ${t.rows === 1 ? "row" : "rows"}`;
}

/** Why a table of a bucket cannot be ticked. */
export function tableProblem(code: string): string {
  if (code === "byte_limit") return "too large for the limit set here";
  if (code === "listing_cut") return "more files than DMS lists";
  return code ? "cannot be read" : "";
}

const LEFT_OUT: Record<string, string> = {
  empty_file: "empty",
  not_csv_or_parquet: "not CSV or Parquet",
  mixed_kinds_in_one_place: "CSV and Parquet with one name",
  no_usable_name: "no name a table can have",
};

export function leftOutWhy(why: string): string {
  if (why.startsWith("name_taken_by:")) return `same table name as ${why.slice(14)}`;
  return LEFT_OUT[why] ?? "not a table";
}

/** "today 09:02", "yesterday 23:10" or "3 Jan 09:02", in the reader's own clock. */
export function whenRead(iso: string | null, now: Date = new Date()): string {
  if (!iso) return "never";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "never";
  const clock = at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(now) - day(at)) / 86_400_000);
  if (days === 0) return `today ${clock}`;
  if (days === 1) return `yesterday ${clock}`;
  return `${at.toLocaleDateString("en-GB", { day: "numeric", month: "short" })} ${clock}`;
}

export function statusLine(s: ConnectedSource, now: Date = new Date()): string {
  const n = s.tables.length;
  const tables = `${number.format(n)} ${n === 1 ? "table" : "tables"}`;
  if (s.copying) return `Copying ${tables} now.`;
  const how = s.mode === "live" ? "Live" : "Daily copy";
  if (!s.last_read_at) return `${how}, ${tables}. Not read yet.`;
  return `${how}, ${tables}. Last read ${whenRead(s.last_read_at, now)}.`;
}

/** The sentence under a failed daily copy: what questions are answered from meanwhile. */
export function meanwhile(s: ConnectedSource, now: Date = new Date()): string {
  if (s.mode === "live") return "Questions about it cannot be answered until this is fixed.";
  if (!s.last_read_at) return "There is no copy yet, so questions about it cannot be answered.";
  return `Questions still use the copy from ${whenRead(s.last_read_at, now)}. DMS tries again within the hour.`;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: init?.body ? { "Content-Type": "application/json" } : undefined,
  });
  const body = (await res.json().catch(() => null)) as (T & { detail?: unknown }) | null;
  if (!res.ok || body === null) throw new Error(refusal(res.status, body?.detail));
  return body;
}

/** A refusal of DMS itself. The body of a 422 can hold what was typed, so it is not shown. */
export function refusal(status: number, detail: unknown): string {
  if (detail === "steward_grant_required") {
    return "Only a steward may connect a source. Ask your administrator.";
  }
  if (detail === "bad_address") return "That address has a character an address cannot have.";
  if (status === 401) return "Sign in first.";
  if (status === 403) return "This was not allowed. Check with your administrator that Cortex is running.";
  if (status === 422) return "Something in the form is missing or too long.";
  return "DMS did not answer. Try again.";
}

const at = (spaceId: string) => `/v1/spaces/${encodeURIComponent(spaceId)}/connected-sources`;

export function fetchSources(
  spaceId: string,
): Promise<{ kinds: SourceKindInfo[]; sources: ConnectedSource[] }> {
  return call(at(spaceId));
}

export function testSource(
  spaceId: string,
  place: SourcePlace,
  user: string,
  password: string,
): Promise<TestResult> {
  return call(`${at(spaceId)}/test`, {
    method: "POST",
    body: JSON.stringify({ ...place, user, password }),
  });
}

export function connectSource(
  spaceId: string,
  body: SourcePlace & { name: string; login: string; tables: string[]; mode: SourceMode },
): Promise<{ source: ConnectedSource }> {
  return call(at(spaceId), { method: "POST", body: JSON.stringify(body) });
}

/** The tables as they are now. With a login, that login is tried and replaces the old one. */
export function lookAgain(
  spaceId: string,
  id: string,
  login: { user: string; password: string } | null,
): Promise<TestResult> {
  return call(`${at(spaceId)}/${id}/look`, { method: "POST", body: JSON.stringify(login ?? {}) });
}

export function copyNow(spaceId: string, id: string): Promise<{ source: ConnectedSource }> {
  return call(`${at(spaceId)}/${id}/copy`, { method: "POST" });
}

export function changeSource(
  spaceId: string,
  id: string,
  body: { tables?: string[]; mode?: SourceMode },
): Promise<{ source: ConnectedSource }> {
  return call(`${at(spaceId)}/${id}`, { method: "PATCH", body: JSON.stringify(body) });
}

export function disconnectSource(spaceId: string, id: string): Promise<{ disconnected: string }> {
  return call(`${at(spaceId)}/${id}`, { method: "DELETE" });
}
