import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApp } from "@/context/AppContext";

export type MappedPerson = {
  person_id: string;
  name: string;
  role: string;
  team: string;
  location: string;
  chat_channel: string;
  can_gather: boolean;
  gather_scope: string[];
  owned_sources: { source_id: string; name: string; kind: string; in_place: boolean }[];
  queryable_source_ids: string[];
  pending_requests_count: number;
};

export type MappedDataSource = {
  source_id: string;
  name: string;
  kind: string;
  owner_person_id: string;
  owner_name: string;
  owner_role: string;
  owner_team: string;
  owner_chat_channel: string;
  location: string;
  tables: string[];
  origin_uri: string;
  in_place: boolean;
  can_caller_query: boolean;
  query_people_names: string[];
};

export type SpaceDataRequest = {
  request_id: string;
  title: string;
  description: string;
  status: "requested" | "received" | "overdue";
  is_pending: boolean;
  due_date: string | null;
  days_overdue: number;
  responsible_person_id: string;
  responsible_name: string;
  responsible_role: string;
  responsible_team: string;
  responsible_location: string;
  responsible_chat_channel: string;
  requested_by_person_id: string;
  requested_by_name: string;
  received_at: string | null;
};

export type SpacePeopleMap = {
  space_id: string;
  as_of_date: string;
  caller: {
    person_id: string | null;
    name: string | null;
    role: string | null;
    can_gather: boolean;
    queryable_source_ids: string[];
  };
  counts: {
    people: number;
    sources: number;
    inplace_sources: number;
    requests_total: number;
    requests_pending: number;
    requests_overdue: number;
  };
  people: MappedPerson[];
  sources: MappedDataSource[];
  data_requests: SpaceDataRequest[];
  persona_switch_allowed?: boolean;
};

const INPUT_CLS =
  "mt-1 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-2.5 py-1.5 text-xs text-[var(--color-ink)]";

function statusTone(status: SpaceDataRequest["status"]): string {
  if (status === "overdue") return "text-[var(--color-danger)] font-semibold";
  if (status === "requested") return "text-[var(--color-warn)] font-medium";
  return "text-[var(--color-ink-muted)]";
}

export function asSpacePeopleMap(body: unknown): SpacePeopleMap | null {
  if (!body || typeof body !== "object" || Array.isArray(body)) return null;
  const candidate = body as Partial<SpacePeopleMap>;
  if (
    typeof candidate.space_id !== "string" ||
    !Array.isArray(candidate.people) ||
    !Array.isArray(candidate.sources) ||
    !Array.isArray(candidate.data_requests)
  ) {
    return null;
  }
  return candidate as SpacePeopleMap;
}

export function PeopleMapPanelView({
  map,
  busy,
  note,
  expanded,
  actAsPerson,
  onActAsChange,
  onExpand,
  onMarkReceived,
  onAddPerson,
  onCreateRequest,
}: {
  map: SpacePeopleMap;
  busy?: boolean;
  note?: string | null;
  expanded?: boolean;
  actAsPerson?: string;
  onActAsChange?: (personId: string) => void;
  onExpand?: () => void;
  onMarkReceived?: (requestId: string) => void;
  onAddPerson?: (person: {
    person_id: string;
    name: string;
    job_role: string;
    team: string;
    location: string;
    chat_channel: string;
    can_gather: boolean;
  }) => void;
  onCreateRequest?: (req: {
    title: string;
    target_person_id: string;
    due_date: string;
  }) => void;
}) {
  const [personId, setPersonId] = useState("");
  const [personName, setPersonName] = useState("");
  const [jobRole, setJobRole] = useState("");
  const [team, setTeam] = useState("");
  const [location, setLocation] = useState("");
  const [channel, setChannel] = useState("");
  const [canGather, setCanGather] = useState(false);

  const [reqTitle, setReqTitle] = useState("");
  const [reqTarget, setReqTarget] = useState("");
  const [reqDue, setReqDue] = useState("");
  const [showForms, setShowForms] = useState(false);

  const isEmpty =
    map.people.length === 0 && map.sources.length === 0 && map.data_requests.length === 0;

  if (isEmpty && !expanded && !showForms) {
    return (
      <section
        id="people-map"
        data-testid="people-map-panel"
        className="mt-6 flex flex-wrap items-center justify-between gap-3 border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-4 py-3"
      >
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
            People &amp; data map
          </p>
          <p className="mt-1 text-xs text-[var(--color-ink-muted)]">
            Track who owns each connected database or file, who can query it, and pending data requests.
          </p>
        </div>
        <button
          type="button"
          data-testid="people-map-setup"
          onClick={() => {
            setShowForms(true);
            onExpand?.();
          }}
          className="border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink)] hover:border-[var(--color-accent)]"
        >
          Set up people map
        </button>
      </section>
    );
  }

  const pending = map.data_requests.filter((r) => r.status !== "received");
  const received = map.data_requests.filter((r) => r.status === "received");

  const submitPerson = (e: FormEvent) => {
    e.preventDefault();
    if (!personId.trim() || !personName.trim() || !jobRole.trim()) return;
    onAddPerson?.({
      person_id: personId.trim(),
      name: personName.trim(),
      job_role: jobRole.trim(),
      team: team.trim() || "operations",
      location: location.trim() || "Headquarters",
      chat_channel: channel.trim(),
      can_gather: canGather,
    });
    setPersonId("");
    setPersonName("");
    setJobRole("");
    setTeam("");
    setLocation("");
    setChannel("");
    setCanGather(false);
  };

  const submitRequest = (e: FormEvent) => {
    e.preventDefault();
    if (!reqTitle.trim() || !reqTarget.trim()) return;
    onCreateRequest?.({
      title: reqTitle.trim(),
      target_person_id: reqTarget.trim(),
      due_date: reqDue.trim(),
    });
    setReqTitle("");
    setReqTarget("");
    setReqDue("");
  };

  return (
    <section
      id="people-map"
      data-testid="people-map-panel"
      className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-4 py-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
            People &amp; distributed data map
          </p>
          <p className="mt-1 text-xs text-[var(--color-ink-muted)]">
            {map.counts.people} people · {map.counts.sources} owned sources ({map.counts.inplace_sources}{" "}
            query-in-place) · {map.counts.requests_pending} awaiting delivery
            {map.counts.requests_overdue > 0
              ? ` (${map.counts.requests_overdue} overdue)`
              : ""}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {map.persona_switch_allowed && map.people.length > 0 && onActAsChange && (
            <label
              data-testid="people-map-persona-switcher"
              className="inline-flex items-center gap-1.5 text-xs text-[var(--color-ink-muted)]"
            >
              Acting as (demo):
              <select
                value={actAsPerson ?? map.caller.person_id ?? ""}
                onChange={(e) => onActAsChange(e.target.value)}
                className="border border-[var(--color-line)] bg-[var(--color-panel)] px-2 py-1 text-xs text-[var(--color-ink)]"
              >
                <option value="">Default user</option>
                {map.people.map((p) => (
                  <option key={p.person_id} value={p.person_id}>
                    {p.name} ({p.location})
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            type="button"
            onClick={() => setShowForms((v) => !v)}
            data-testid="people-map-toggle-forms"
            className="border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink)] hover:border-[var(--color-accent)]"
          >
            {showForms ? "Hide forms" : "Add person / request data"}
          </button>
        </div>
      </div>

      {note ? (
        <p role="status" className="mt-2 text-xs text-[var(--color-ink-muted)]">
          {note}
        </p>
      ) : null}

      {/* Data requests: who has not yet sent data and who is responsible */}
      {map.data_requests.length > 0 && (
        <div className="mt-4" data-testid="people-map-requests">
          <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--color-ink-muted)]">
            Data requests ({pending.length} not yet sent · {received.length} received)
          </p>
          <div className="mt-2 overflow-x-auto">
            <table className="w-full min-w-[36rem] border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[var(--color-line)] text-[10px] uppercase tracking-[0.08em] text-[var(--color-ink-muted)]">
                  <th className="py-1.5 pr-3 font-semibold">Request</th>
                  <th className="py-1.5 pr-3 font-semibold">Status</th>
                  <th className="py-1.5 pr-3 font-semibold">Responsible owner</th>
                  <th className="py-1.5 pr-3 font-semibold">Channel</th>
                  <th className="py-1.5 pr-3 font-semibold">Due</th>
                  <th className="py-1.5 font-semibold">Action</th>
                </tr>
              </thead>
              <tbody>
                {[...pending, ...received].map((req) => (
                  <tr
                    key={req.request_id}
                    data-testid="data-request-row"
                    className="border-b border-[var(--color-line)]/60"
                  >
                    <td className="py-2 pr-3 font-medium text-[var(--color-ink)]">
                      {req.title}
                      <span className="block text-[11px] font-normal text-[var(--color-ink-muted)]">
                        Requested by {req.requested_by_name}
                      </span>
                    </td>
                    <td className={`py-2 pr-3 uppercase ${statusTone(req.status)}`}>
                      {req.status}
                    </td>
                    <td className="py-2 pr-3 text-[var(--color-ink)]">
                      {req.responsible_name}
                      <span className="text-[var(--color-ink-muted)]">
                        {" "}
                        · {req.responsible_role} ({req.responsible_location})
                      </span>
                    </td>
                    <td className="py-2 pr-3 font-mono text-[var(--color-ink-muted)]">
                      {req.responsible_chat_channel || "-"}
                    </td>
                    <td className="py-2 pr-3 tabular-nums text-[var(--color-ink-muted)]">
                      {req.due_date || "-"}
                    </td>
                    <td className="py-2">
                      {req.status !== "received" && onMarkReceived ? (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => onMarkReceived(req.request_id)}
                          data-testid={`mark-received-${req.request_id}`}
                          className="border border-[var(--color-line)] bg-[var(--color-panel)] px-2 py-1 text-[11px] text-[var(--color-ink)] hover:border-[var(--color-accent)] disabled:opacity-50"
                        >
                          Mark received
                        </button>
                      ) : (
                        <span className="text-[11px] text-[var(--color-ink-muted)]">Sent</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Sources & query access */}
      {map.sources.length > 0 && (
        <div className="mt-5" data-testid="people-map-sources">
          <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--color-ink-muted)]">
            Owned data sources &amp; query access
          </p>
          <div className="mt-2 overflow-x-auto">
            <table className="w-full min-w-[36rem] border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[var(--color-line)] text-[10px] uppercase tracking-[0.08em] text-[var(--color-ink-muted)]">
                  <th className="py-1.5 pr-3 font-semibold">Source</th>
                  <th className="py-1.5 pr-3 font-semibold">Mode</th>
                  <th className="py-1.5 pr-3 font-semibold">Owner &amp; location</th>
                  <th className="py-1.5 pr-3 font-semibold">Who can query</th>
                  <th className="py-1.5 font-semibold">Your access</th>
                </tr>
              </thead>
              <tbody>
                {map.sources.map((src) => (
                  <tr
                    key={src.source_id}
                    data-testid="mapped-source-row"
                    className="border-b border-[var(--color-line)]/60"
                  >
                    <td className="py-2 pr-3 font-medium text-[var(--color-ink)]">
                      {src.name}
                      {src.tables.length > 0 && (
                        <span className="block font-mono text-[11px] font-normal text-[var(--color-ink-muted)]">
                          {src.tables.join(", ")}
                        </span>
                      )}
                    </td>
                    <td className="py-2 pr-3 text-[var(--color-ink-muted)]">
                      {src.in_place ? `in-place (${src.kind})` : src.kind}
                    </td>
                    <td className="py-2 pr-3 text-[var(--color-ink)]">
                      {src.owner_name}{" "}
                      <span className="text-[var(--color-ink-muted)]">· {src.location}</span>
                    </td>
                    <td className="py-2 pr-3 text-[var(--color-ink-muted)]">
                      {src.query_people_names.join(", ")}
                    </td>
                    <td className="py-2">
                      {src.can_caller_query ? (
                        <span className="font-medium text-[var(--color-accent)]">Queryable</span>
                      ) : (
                        <span className="text-[var(--color-warn)]">Restricted</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* People directory */}
      {map.people.length > 0 && (
        <div className="mt-5" data-testid="people-map-directory">
          <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--color-ink-muted)]">
            People directory
          </p>
          <ul className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {map.people.map((p) => (
              <li
                key={p.person_id}
                data-testid="person-card"
                className="border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-[var(--color-ink)]">{p.name}</span>
                  <span className="text-[11px] text-[var(--color-ink-muted)]">{p.location}</span>
                </div>
                <p className="mt-0.5 text-[var(--color-ink-muted)]">
                  {p.role} · {p.team}
                  {p.chat_channel ? ` · ${p.chat_channel}` : ""}
                </p>
                <p className="mt-1 text-[11px] text-[var(--color-ink-muted)]">
                  Owns {p.owned_sources.length} · Can query {p.queryable_source_ids.length}
                  {p.can_gather ? " · Can gather data" : ""}
                  {p.pending_requests_count > 0
                    ? ` · ${p.pending_requests_count} pending to send`
                    : ""}
                </p>
              </li>
            ))}
          </ul>
        </div>
      )}

      {showForms && (
        <div className="mt-5 grid gap-4 border-t border-[var(--color-line)] pt-4 lg:grid-cols-2">
          <form onSubmit={submitPerson} data-testid="add-person-form" className="space-y-2 text-xs">
            <p className="font-semibold text-[var(--color-ink)]">Register person</p>
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="block text-[var(--color-ink-muted)]">
                Person ID
                <input
                  required
                  value={personId}
                  onChange={(e) => setPersonId(e.target.value)}
                  className={INPUT_CLS}
                  placeholder="ali_johor"
                />
              </label>
              <label className="block text-[var(--color-ink-muted)]">
                Full name
                <input
                  required
                  value={personName}
                  onChange={(e) => setPersonName(e.target.value)}
                  className={INPUT_CLS}
                  placeholder="Ali Rahman"
                />
              </label>
              <label className="block text-[var(--color-ink-muted)]">
                Role
                <input
                  required
                  value={jobRole}
                  onChange={(e) => setJobRole(e.target.value)}
                  className={INPUT_CLS}
                  placeholder="Warehouse Lead"
                />
              </label>
              <label className="block text-[var(--color-ink-muted)]">
                Team
                <input
                  value={team}
                  onChange={(e) => setTeam(e.target.value)}
                  className={INPUT_CLS}
                  placeholder="warehouse"
                />
              </label>
              <label className="block text-[var(--color-ink-muted)]">
                Location
                <input
                  value={location}
                  onChange={(e) => setLocation(e.target.value)}
                  className={INPUT_CLS}
                  placeholder="Johor"
                />
              </label>
              <label className="block text-[var(--color-ink-muted)]">
                Chat channel
                <input
                  value={channel}
                  onChange={(e) => setChannel(e.target.value)}
                  className={INPUT_CLS}
                  placeholder="#wh-johor"
                />
              </label>
            </div>
            <label className="inline-flex items-center gap-2 text-[var(--color-ink)]">
              <input
                type="checkbox"
                checked={canGather}
                onChange={(e) => setCanGather(e.target.checked)}
              />
              May gather and request data from others
            </label>
            <div>
              <button
                type="submit"
                disabled={busy}
                className="border border-[var(--color-accent)] bg-[var(--color-accent)] px-3 py-1 text-xs font-medium text-white disabled:opacity-50"
              >
                Save person
              </button>
            </div>
          </form>

          <form
            onSubmit={submitRequest}
            data-testid="create-data-request-form"
            className="space-y-2 text-xs"
          >
            <p className="font-semibold text-[var(--color-ink)]">Request data from a colleague</p>
            <label className="block text-[var(--color-ink-muted)]">
              What data is needed
              <input
                required
                value={reqTitle}
                onChange={(e) => setReqTitle(e.target.value)}
                className={INPUT_CLS}
                placeholder="Q3 Bangkok Offline Sales File"
              />
            </label>
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="block text-[var(--color-ink-muted)]">
                Responsible person
                <select
                  required
                  value={reqTarget}
                  onChange={(e) => setReqTarget(e.target.value)}
                  className={INPUT_CLS}
                >
                  <option value="">Select person</option>
                  {map.people.map((p) => (
                    <option key={p.person_id} value={p.person_id}>
                      {p.name} ({p.location})
                    </option>
                  ))}
                </select>
              </label>
              <label className="block text-[var(--color-ink-muted)]">
                Due date
                <input
                  type="date"
                  value={reqDue}
                  onChange={(e) => setReqDue(e.target.value)}
                  className={INPUT_CLS}
                />
              </label>
            </div>
            <div>
              <button
                type="submit"
                disabled={busy || map.people.length === 0}
                className="border border-[var(--color-accent)] bg-[var(--color-accent)] px-3 py-1 text-xs font-medium text-white disabled:opacity-50"
              >
                Send request
              </button>
            </div>
          </form>
        </div>
      )}
    </section>
  );
}

export function PeopleMapPanel({ spaceId }: { spaceId: string | null }) {
  const { actAsPerson, setActAsPerson } = useApp();
  const [map, setMap] = useState<SpacePeopleMap | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const actAs = actAsPerson;

  const actHeaders = useCallback(
    (jsonBody = false): Record<string, string> => {
      const h: Record<string, string> = {};
      if (jsonBody) h["Content-Type"] = "application/json";
      if (actAs.trim()) h["X-DMS-Act-As"] = actAs.trim();
      return h;
    },
    [actAs],
  );

  const load = useCallback(async () => {
    if (!spaceId) {
      setMap(null);
      return;
    }
    const res = await fetch(`/api/v1/spaces/${encodeURIComponent(spaceId)}/people-map`, {
      headers: actHeaders(false),
    }).catch(() => null);
    if (!res || !res.ok) {
      setMap(null);
      return;
    }
    const parsed = asSpacePeopleMap(await res.json().catch(() => null));
    setMap(parsed);
  }, [spaceId, actHeaders]);

  useEffect(() => {
    setMap(null);
    setNote(null);
    void load();
  }, [load]);

  if (!spaceId || !map) return null;

  const markReceived = async (requestId: string) => {
    setBusy(true);
    setNote(null);
    const res = await fetch(
      `/api/v1/spaces/${encodeURIComponent(spaceId)}/data-requests/${encodeURIComponent(requestId)}`,
      {
        method: "PATCH",
        headers: actHeaders(true),
        body: JSON.stringify({ status: "received" }),
      },
    ).catch(() => null);
    if (res && res.ok) setNote("Data request marked as received.");
    else setNote("Could not update data request.");
    await load();
    setBusy(false);
  };

  const addPerson = async (person: {
    person_id: string;
    name: string;
    job_role: string;
    team: string;
    location: string;
    chat_channel: string;
    can_gather: boolean;
  }) => {
    setBusy(true);
    setNote(null);
    const res = await fetch(`/api/v1/spaces/${encodeURIComponent(spaceId)}/people`, {
      method: "POST",
      headers: actHeaders(true),
      body: JSON.stringify(person),
    }).catch(() => null);
    if (res && res.ok) setNote(`Saved ${person.name}.`);
    else setNote("Could not save person.");
    await load();
    setBusy(false);
  };

  const createRequest = async (req: {
    title: string;
    target_person_id: string;
    due_date: string;
  }) => {
    setBusy(true);
    setNote(null);
    const res = await fetch(`/api/v1/spaces/${encodeURIComponent(spaceId)}/data-requests`, {
      method: "POST",
      headers: actHeaders(true),
      body: JSON.stringify({
        title: req.title,
        target_person_id: req.target_person_id,
        due_date: req.due_date || null,
      }),
    }).catch(() => null);
    if (res && res.ok) setNote("Data request sent.");
    else setNote("Could not create data request (check gather permission).");
    await load();
    setBusy(false);
  };

  return (
    <PeopleMapPanelView
      map={map}
      busy={busy}
      note={note}
      actAsPerson={actAs}
      onActAsChange={setActAsPerson}
      onMarkReceived={(id) => void markReceived(id)}
      onAddPerson={(p) => void addPerson(p)}
      onCreateRequest={(r) => void createRequest(r)}
    />
  );
}
