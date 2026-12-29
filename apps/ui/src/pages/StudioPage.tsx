import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { AnswerRowsTable } from "@/components/AnswerRowsTable";
import { SqlSourcePanel } from "@/components/SqlSourcePanel";
import { SourcesPanel } from "@/components/studio/SourcesPanel";
import { SpaceCleanPanel } from "@/components/studio/SpaceCleanPanel";
import { useFeature } from "@/lib/features";
import { CreateDocsPanel, seedsFromMessages } from "@/components/studio/CreateDocsPanel";
import { ForecastActionPanel } from "@/components/studio/ForecastActionPanel";
import { CatalogPanel } from "@/components/studio/CatalogPanel";
import { GovConsole } from "@/components/studio/GovConsole";
import { PeopleMapPanel } from "@/components/studio/PeopleMapPanel";
import { ReadyGuide } from "@/components/studio/ReadyGuide";
import { ChatTurn } from "@/components/studio/ChatTurn";
import { CreateSurface } from "@/components/studio/CreateSurface";
import { CreateAppPanel } from "@/components/studio/CreateAppPanel";
import { SkillRunnerPanel } from "@/components/studio/SkillRunnerPanel";
import { SkillsGate } from "@/pages/SkillsPanel";
import { useApp } from "@/context/AppContext";
import { emitGuide } from "@/lib/studioGuide";
import { chatVisibilityLine, fileNote, isRefused, shapeLabel } from "@/lib/receiptLines";
import { lgMedia } from "@/lib/viewport";
import {
  describeApiError,
  fetchLibraryTree,
  fetchTablePreview,
  fetchVerifiedQueries,
  PREVIEW_PAGE_SIZE,
  previewForNode,
  registerVerifiedQuery,
  type LibraryTree,
  type TablePreview,
  type TreeNode,
  type VerifiedQueryAsset,
} from "@/lib/api";

type FileRow = {
  file: string;
  classification?: string;
  reason?: string;
  fix?: string;
  table?: string | null;
  header_row?: number | null;
  ingested?: boolean;
};

type Receipt = {
  files_seen: number;
  ingested: number;
  quarantined: number;
  need_attention?: number;
  reasons: { file: string; reason: string; fix?: string }[];
  ingest_id: string;
  table?: string | null;
  summary?: string | null;
  per_class?: Record<string, number> | null;
  files?: FileRow[] | null;
  serving_sync?: string | null;
  serving_sync_detail?: string | null;
  chat_can_see_it?: boolean | null;
};

/** Starter questions. Retrieved suggestions replace this list when that data exists. */
const STARTER_QUESTIONS = [
  "What is our total spend by supplier country?",
  "What is total stock value by category?",
  "Which SKUs are below reorder level in warehouse A?",
  "Show warehouse capacity utilisation",
  "Which locations are cold storage?",
] as const;

/** Fixed demo-warehouse questions: shown only when the demo dataset is what the user is on. */
export function StarterQuestions({ demo }: { demo: boolean }) {
  const navigate = useNavigate();
  return (
    <section
      data-testid="starter-questions"
      className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-4 py-4"
    >
      {demo ? (
        <>
          <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
            Questions to start from
          </p>
          <p className="mt-2 max-w-3xl text-sm text-[var(--color-ink-muted)]">
            Click a question to open it in Chat. The answer uses only the data this space can see.
          </p>
          <ul className="mt-3 grid gap-2 sm:grid-cols-2">
            {STARTER_QUESTIONS.map((q) => (
              <li key={q}>
                <button
                  type="button"
                  onClick={() => navigate("/", { state: { draftQuestion: q } })}
                  className="h-full w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-left text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)]"
                >
                  {q}
                </button>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="text-sm text-[var(--color-ink-muted)]">
          Add your files above, then ask a question about them.
        </p>
      )}
    </section>
  );
}

/** Flatten the tree to the leaves that can actually be previewed and asked about. */
function askableLeaves(nodes: TreeNode[], out: TreeNode[] = []): TreeNode[] {
  for (const n of nodes) {
    if (n.kind === "leaf" && previewForNode(n.id)) out.push(n);
    if (n.children?.length) askableLeaves(n.children, out);
  }
  return out;
}

export function StudioPage() {
  const { setActivity, activeSpaceId, messages, askMode } = useApp();
  const sourcesPage = useFeature("sources_page");
  const navigate = useNavigate();
  const { hash } = useLocation();
  // React Router does not scroll to a hash on client navigation (e.g. /studio#connector).
  useEffect(() => {
    if (hash) document.getElementById(hash.slice(1))?.scrollIntoView({ block: "start" });
  }, [hash]);

  const receiptRef = useRef<HTMLDivElement | null>(null);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  // On a phone the receipt lands far below the Add files button: bring it to the top of the screen.
  // (At lg it is already in view and the page is left alone.)
  useEffect(() => {
    if (receipt && !lgMedia()?.matches) receiptRef.current?.scrollIntoView({ block: "start" });
  }, [receipt]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [vqQuestion, setVqQuestion] = useState("");
  const [vqSql, setVqSql] = useState("");
  const [vqBusy, setVqBusy] = useState(false);
  const [vqErr, setVqErr] = useState<string | null>(null);
  const [vqOk, setVqOk] = useState<string | null>(null);
  const [vqAssets, setVqAssets] = useState<VerifiedQueryAsset[]>([]);

  const [tree, setTree] = useState<LibraryTree | null>(null);
  const [treeErr, setTreeErr] = useState<string | null>(null);
  const [openFolders, setOpenFolders] = useState<Set<string>>(new Set(["folder:sources"]));
  const [activeId, setActiveId] = useState<string | null>(null);
  const [preview, setPreview] = useState<TablePreview | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  const [previewOffset, setPreviewOffset] = useState(0);
  const [previewTarget, setPreviewTarget] = useState<{
    kind: "bronze" | "warehouse";
    table: string;
  } | null>(null);
  // Files the next question should be grounded in. Empty means the whole Space.
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [studioSourcesOpen, setStudioSourcesOpen] = useState(false);

  const fileInput = useRef<HTMLInputElement | null>(null);
  const folderInput = useRef<HTMLInputElement | null>(null);

  const loadTree = useCallback(async () => {
    try {
      setTree(await fetchLibraryTree(activeSpaceId));
      setTreeErr(null);
    } catch (e) {
      setTreeErr(e instanceof Error ? e.message : "could not load the repository");
    }
  }, [activeSpaceId]);

  const loadVerified = useCallback(async () => {
    try {
      setVqAssets(await fetchVerifiedQueries(activeSpaceId));
    } catch (e) {
      setVqErr(e instanceof Error ? e.message : "could not list certified questions");
    }
  }, [activeSpaceId]);

  useEffect(() => {
    // Switching Space must not leave the previous Space's tree/preview/selection.
    setTree(null);
    setTreeErr(null);
    setActiveId(null);
    setPreview(null);
    setPreviewErr(null);
    setPreviewTarget(null);
    setPreviewOffset(0);
    setSelected(new Set());
    setVqQuestion("");
    setVqSql("");
    setVqErr(null);
    setVqOk(null);
    setVqAssets([]);
    void loadTree();
    void loadVerified();
  }, [loadTree, loadVerified]);

  const openPreview = useCallback((node: TreeNode) => {
    const target = previewForNode(node.id);
    setActiveId(node.id);
    setPreview(null);
    setPreviewErr(null);
    setPreviewOffset(0);
    if (!target) {
      setPreviewTarget(null);
      setPreviewErr("No stored copy of this file yet — preview its bronze table instead.");
      return;
    }
    setPreviewTarget(target);
  }, []);

  useEffect(() => {
    if (!previewTarget) return;
    setPreviewBusy(true);
    setPreviewErr(null);
    void fetchTablePreview(previewTarget, PREVIEW_PAGE_SIZE, previewOffset, activeSpaceId)
      .then(setPreview)
      .catch((e) => {
        setPreview(null);
        setPreviewErr(e instanceof Error ? e.message : "preview failed");
      })
      .finally(() => setPreviewBusy(false));
  }, [previewTarget, previewOffset, activeSpaceId]);

  const onFiles = async (list: FileList | null) => {
    if (!list?.length) return;
    setBusy(true);
    setErr(null);
    setActivity({
      label: `Ingesting ${list.length} file${list.length === 1 ? "" : "s"}…`,
      progress: 20,
    });
    try {
      const fd = new FormData();
      const files = Array.from(list);
      setActivity({ label: "Classifying sheets…", progress: 45 });
      if (activeSpaceId) {
        fd.append("space_id", activeSpaceId);
      }
      if (files.length === 1) {
        fd.append("file", files[0]);
        const res = await fetch("/api/v1/studio/ingest", { method: "POST", body: fd });
        if (!res.ok) throw new Error(describeApiError(await res.text()));
        setReceipt((await res.json()) as Receipt);
      } else {
        for (const f of files) fd.append("files", f);
        const res = await fetch("/api/v1/studio/ingest-batch", { method: "POST", body: fd });
        if (!res.ok) throw new Error(describeApiError(await res.text()));
        setReceipt((await res.json()) as Receipt);
      }
      setActivity({ label: "Receipt ready", progress: 100 });
      await loadTree();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "ingest failed");
    } finally {
      setBusy(false);
      window.setTimeout(() => setActivity(null), 600);
    }
  };

  const toggleSelected = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const leaves = useMemo(() => (tree ? askableLeaves(tree.nodes) : []), [tree]);
  const selectedLabels = useMemo(
    () => leaves.filter((l) => selected.has(l.id)).map((l) => l.label),
    [leaves, selected],
  );

  const askAboutSelection = () => {
    // Carried to Chat as an explicit grounding scope. The answer path still
    // decides what it can answer; this only narrows what it may look at.
    const tables = leaves
      .filter((l) => selected.has(l.id))
      .map((l) => previewForNode(l.id)?.table)
      .filter(Boolean) as string[];
    navigate("/", { state: { groundedTables: tables, groundedLabels: selectedLabels } });
  };

  const registerCertified = async () => {
    const question = vqQuestion.trim();
    const sql = vqSql.trim();
    if (!question || !sql) return;
    setVqBusy(true);
    setVqErr(null);
    setVqOk(null);
    try {
      const asset = await registerVerifiedQuery({
        spaceId: activeSpaceId,
        question,
        sql,
      });
      setVqOk(`Registered ${asset.asset_id} for this Space.`);
      setVqQuestion("");
      setVqSql("");
      await loadVerified();
    } catch (e) {
      setVqErr(e instanceof Error ? e.message : "register failed");
    } finally {
      setVqBusy(false);
    }
  };

  const attention = receipt?.need_attention ?? receipt?.quarantined ?? 0;
  // lg:contents joins files + SQLSRC to the desktop grid. Below lg the same
  // node is a drawer so an open Sources column cannot push the ask surface off.
  const sourcesDrawerClass = studioSourcesOpen
    ? "max-lg:fixed max-lg:inset-x-0 max-lg:top-12 max-lg:bottom-0 max-lg:z-40 max-lg:overflow-y-auto max-lg:overscroll-contain max-lg:bg-[var(--color-paper)] max-lg:px-4 max-lg:pb-8 lg:contents"
    : "max-lg:hidden lg:contents";
  const fileRows: FileRow[] = receipt?.files?.length
    ? receipt.files
    : (receipt?.reasons.map((r) => ({
        file: r.file,
        reason: r.reason,
        fix: r.fix,
        classification: "NEED_ATTENTION",
        table: null,
      })) ?? []);

  const renderNode = (node: TreeNode, depth = 0) => {
    const isFolder = node.kind === "folder";
    const open = openFolders.has(node.id);
    const askable = !isFolder && !!previewForNode(node.id);
    return (
      <li key={node.id}>
        <div
          className={`flex items-center gap-2 py-1 pr-2 text-sm ${
            activeId === node.id ? "bg-[var(--color-accent)]/10" : ""
          }`}
          style={{ paddingLeft: `${depth * 0.85 + 0.25}rem` }}
        >
          {askable && (
            <input
              type="checkbox"
              aria-label={`Ground answers in ${node.label}`}
              checked={selected.has(node.id)}
              onChange={() => toggleSelected(node.id)}
              className="h-3.5 w-3.5 shrink-0 accent-[var(--color-accent)]"
            />
          )}
          <button
            type="button"
            onClick={() =>
              isFolder
                ? setOpenFolders((prev) => {
                    const next = new Set(prev);
                    if (next.has(node.id)) next.delete(node.id);
                    else next.add(node.id);
                    return next;
                  })
                : openPreview(node)
            }
            className={`flex-1 truncate text-left hover:text-[var(--color-accent)] ${
              isFolder
                ? "font-medium text-[var(--color-ink)]"
                : "text-[var(--color-ink-muted)]"
            }`}
          >
            {isFolder ? (open ? "▾ " : "▸ ") : ""}
            {node.label}
            {isFolder && node.children?.length ? (
              <span className="ml-1 text-[10px] text-[var(--color-ink-muted)]">
                ({node.children.length})
              </span>
            ) : null}
          </button>
        </div>
        {isFolder && open && node.children?.length ? (
          <ul>{node.children.map((c) => renderNode(c, depth + 1))}</ul>
        ) : null}
      </li>
    );
  };

  return (
    <div className="h-full overflow-y-auto px-8 py-8">
      <div className="flex items-start justify-between gap-4">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-[var(--color-ink-muted)]">
            Your files
          </p>
          <h1 className="mt-2 font-[family-name:var(--font-display)] text-3xl font-semibold tracking-tight">
            Studio
          </h1>
          <p className="mt-3 max-w-xl text-[var(--color-ink-muted)]">
            Bring files and databases in, see what was made of them, and start a question from here.
          </p>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            data-testid="studio-guide-open"
            className="border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-sm font-medium text-[var(--color-ink)] hover:border-[var(--color-accent)]"
            aria-label="Replay Studio guide"
            onClick={() => emitGuide("intro")}
          >
            Guide
          </button>
          <button
            type="button"
            title="Upload a whole folder, including nested workbooks"
            disabled={busy}
            onClick={() => folderInput.current?.click()}
            className="border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-sm font-medium text-[var(--color-ink)] hover:border-[var(--color-accent)] disabled:opacity-50"
          >
            Folder
          </button>
          <button
            type="button"
            aria-label="Add files"
            title="Add CSV or Excel files"
            disabled={busy}
            onClick={() => fileInput.current?.click()}
            className="flex h-10 items-center justify-center rounded-full max-lg:h-11 max-lg:min-w-11 bg-[var(--color-accent)] px-3 text-sm font-semibold leading-none text-[var(--color-on-accent)] hover:opacity-90 disabled:opacity-50"
          >
            {busy ? "…" : "Add"}
          </button>
        </div>
      </div>

      <div id="studio-guide-slot" data-testid="studio-guide-slot" />

      <div data-testid="studio-create" data-tour="create">
        <CreateSurface spaceId={activeSpaceId} />
        <ForecastActionPanel spaceId={activeSpaceId} seeds={seedsFromMessages(messages)} />
        <CreateDocsPanel seeds={seedsFromMessages(messages)} spaceId={activeSpaceId} startOpen />
        <CreateAppPanel spaceId={activeSpaceId} />
        <SkillsGate />
        <SkillRunnerPanel spaceId={activeSpaceId} />
      </div>
      <GovConsole />
      <CatalogPanel />

      <button
        type="button"
        data-testid="studio-sources-toggle"
        aria-expanded={studioSourcesOpen}
        aria-controls="studio-files"
        onClick={() => setStudioSourcesOpen((o) => !o)}
        className="sticky top-0 z-20 mt-4 min-h-11 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 text-sm font-medium text-[var(--color-ink)] hover:border-[var(--color-accent)] lg:hidden"
      >
        {studioSourcesOpen ? "Hide sources" : "Sources"}
      </button>

      <StarterQuestions demo={askMode === "demo"} />

      <ChatTurn spaceId={activeSpaceId} />

      <input
        ref={fileInput}
        type="file"
        accept=".csv,.xlsx,.xlsm"
        multiple
        className="hidden"
        disabled={busy}
        onChange={(e) => void onFiles(e.target.files)}
      />
      <input
        type="file"
        multiple
        className="hidden"
        disabled={busy}
        ref={(el) => {
          folderInput.current = el;
          // Not a React prop — must be set on the element to pick a directory.
          if (el) el.setAttribute("webkitdirectory", "");
        }}
        onChange={(e) => void onFiles(e.target.files)}
      />

      {err && <p className="mt-4 text-sm text-[var(--color-danger)]">{err}</p>}

      {selected.size > 0 && (
        <div className="mt-6 flex flex-wrap items-center gap-3 border border-[var(--color-accent)]/40 bg-[var(--color-accent)]/5 px-4 py-3 text-sm">
          <span className="text-[var(--color-ink)]">
            Grounding next question in <strong>{selected.size}</strong>{" "}
            {selected.size === 1 ? "file" : "files"}: {selectedLabels.slice(0, 3).join(", ")}
            {selectedLabels.length > 3 ? ` +${selectedLabels.length - 3}` : ""}
          </span>
          <button
            type="button"
            onClick={askAboutSelection}
            className="border border-[var(--color-accent)] px-3 py-1.5 text-sm font-medium text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]"
          >
            Ask about these →
          </button>
          <button
            type="button"
            onClick={() => setSelected(new Set())}
            className="text-sm text-[var(--color-ink-muted)] hover:underline"
          >
            Clear
          </button>
        </div>
      )}

      <ReadyGuide />

      <div className="mt-6 grid gap-6 lg:grid-cols-[22rem_1fr]">
        <div className={sourcesDrawerClass}>
          {studioSourcesOpen ? (
            <div className="sticky top-0 z-10 -mx-4 mb-3 flex items-center justify-between border-b border-[var(--color-line)] bg-[var(--color-paper)] px-4 py-2 lg:hidden">
              <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
                Sources
              </span>
              <button
                type="button"
                data-testid="studio-sources-close"
                onClick={() => setStudioSourcesOpen(false)}
                className="min-h-11 border border-[var(--color-line)] bg-[var(--color-panel)] px-3 text-sm font-medium text-[var(--color-ink)]"
              >
                Hide sources
              </button>
            </div>
          ) : null}
          {/* Repository ------------------------------------------------------ */}
          <div
            id="studio-files"
            data-testid="studio-files"
            className="border border-[var(--color-line)] bg-[var(--color-surface)]/60 lg:col-start-1 lg:row-start-1"
          >
            <div className="flex items-center justify-between border-b border-[var(--color-line)] px-3 py-2">
              <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
                {tree?.space_name ? `${tree.space_name} · files` : "Files"}
              </span>
              <button
                type="button"
                onClick={() => void loadTree()}
                className="text-sm text-[var(--color-ink-muted)] hover:text-[var(--color-accent)]"
              >
                Refresh
              </button>
            </div>
            {treeErr && <p className="px-3 py-3 text-xs text-[var(--color-danger)]">{treeErr}</p>}
            {!tree && !treeErr && (
              <p className="px-3 py-3 text-xs text-[var(--color-ink-muted)]">Loading…</p>
            )}
            {tree && tree.nodes.length === 0 && (
              <p className="px-3 py-6 text-center text-xs text-[var(--color-ink-muted)]">
                Nothing here yet. Press + to add a CSV or workbook.
              </p>
            )}
            {tree && tree.nodes.length > 0 && (
              <ul className="max-h-[32rem] overflow-y-auto py-2 max-lg:max-h-none">
                {tree.nodes.map((n) => renderNode(n))}
              </ul>
            )}
          </div>
          <div
            id="connector"
            data-testid="studio-sql-source"
            data-tour="connect"
            className="max-lg:mt-4 lg:col-span-2 lg:row-start-2"
          >
            {sourcesPage ? (
              <SourcesPanel spaceId={activeSpaceId} onCopied={loadTree} />
            ) : (
              <SqlSourcePanel spaceId={activeSpaceId} onExtracted={loadTree} />
            )}
            <SpaceCleanPanel spaceId={activeSpaceId} />
          </div>
        </div>

        {/* Preview --------------------------------------------------------- */}
        <div
          data-testid="studio-preview"
          className="border border-[var(--color-line)] bg-[var(--color-surface)]/60 lg:col-start-2 lg:row-start-1"
        >
          <div className="border-b border-[var(--color-line)] px-4 py-2 text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
            {activeId ? activeId.split(":").slice(1).join(":") : "Preview"}
          </div>
          {!activeId && (
            <p className="px-4 py-10 text-center text-sm text-[var(--color-ink-muted)]">
              Pick a file in Sources to see what is actually in it.
            </p>
          )}
          {previewBusy && (
            <p className="px-4 py-6 text-sm text-[var(--color-ink-muted)]">Reading…</p>
          )}
          {previewErr && (
            <p className="px-4 py-6 text-sm text-[var(--color-warn)]">{previewErr}</p>
          )}
          {preview && preview.rows.length > 0 && (
            <div className="px-2 py-2">
              <AnswerRowsTable
                rows={preview.rows}
                totalRows={preview.row_count ?? preview.rows.length}
                pageOffset={preview.offset ?? previewOffset}
                pageSize={preview.limit ?? PREVIEW_PAGE_SIZE}
                onPageChange={setPreviewOffset}
              />
            </div>
          )}
          {preview && preview.rows.length === 0 && (
            <p className="px-4 py-6 text-sm text-[var(--color-ink-muted)]">
              This table is empty.
            </p>
          )}
        </div>
      </div>

      <PeopleMapPanel spaceId={activeSpaceId} />

      <div
        className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-4 py-4"
        data-tour="sql"
        data-testid="studio-certified"
      >
        <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
          Certified question
        </p>
        <p className="mt-2 max-w-2xl text-sm text-[var(--color-ink-muted)]">
          Register a verified question and the SQL that answers it. Chat in this Space
          will use that SQL under a confident badge. Other Spaces do not inherit it.
        </p>
        <div className="mt-4 grid gap-3 lg:grid-cols-2">
          <label className="block text-xs text-[var(--color-ink-muted)]">
            Question
            <textarea
              value={vqQuestion}
              onChange={(e) => setVqQuestion(e.target.value)}
              rows={3}
              className="mt-1 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-sm text-[var(--color-ink)]"
              placeholder="What is the capacity of warehouse A?"
            />
          </label>
          <label className="block text-xs text-[var(--color-ink-muted)]">
            SQL
            <textarea
              value={vqSql}
              onChange={(e) => setVqSql(e.target.value)}
              rows={3}
              className="mt-1 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 font-mono text-sm text-[var(--color-ink)]"
              placeholder="SELECT name, capacity_kg FROM locations"
            />
          </label>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button
            type="button"
            disabled={vqBusy || !vqQuestion.trim() || !vqSql.trim()}
            onClick={() => void registerCertified()}
            className="border border-[var(--color-accent)] bg-[var(--color-accent)] px-3 py-1.5 text-sm font-medium text-[var(--color-on-accent)] hover:opacity-90 disabled:opacity-50"
          >
            {vqBusy ? "Registering…" : "Register for this Space"}
          </button>
          {vqOk && <span className="text-xs text-[var(--color-ink)]">{vqOk}</span>}
          {vqErr && <span className="text-xs text-[var(--color-danger)]">{vqErr}</span>}
        </div>
        {vqAssets.length > 0 && (
          <ul className="mt-4 space-y-2 text-xs">
            {vqAssets.map((a) => (
              <li key={a.asset_id} className="border-t border-[var(--color-line)]/70 pt-2">
                <p className="font-medium text-[var(--color-ink)]">{a.question}</p>
                <p className="mt-1 truncate font-mono text-[var(--color-ink-muted)]">{a.sql}</p>
              </li>
            ))}
          </ul>
        )}
      </div>

      {receipt && (
        <div
          ref={receiptRef}
          data-testid="ingest-receipt"
          className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-4 py-4 text-sm"
        >
          <p data-testid="receipt-summary" className="font-medium text-[var(--color-ink)]">
            {receipt.summary ??
              `Receipt · ${receipt.files_seen} files · ${receipt.ingested} ingested · ${attention} need attention`}
          </p>
          {/* PHONE-PATH-01 B1: the API said it cannot confirm Chat sees this; say it in words. */}
          {receipt.chat_can_see_it === false && (
            <p
              data-testid="receipt-chat-visibility"
              role="status"
              className="mt-1 text-[var(--color-ink)] [overflow-wrap:anywhere] lg:hidden"
            >
              {chatVisibilityLine(receipt)}
            </p>
          )}
          {receipt.per_class && (
            <p className="mt-1 text-[var(--color-ink-muted)]">
              {Object.entries(receipt.per_class)
                .map(([k, v]) => `${shapeLabel(k)}: ${v}`)
                .join(" · ")}
            </p>
          )}

          {fileRows.length > 0 && (
            <div className="mt-4 overflow-x-auto">
              <table className="w-full min-w-[36rem] border-collapse text-left text-sm">
                <thead>
                  <tr className="border-b border-[var(--color-line)] text-[10px] uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
                    <th className="py-2 pr-3 font-semibold">File</th>
                    <th className="py-2 pr-3 font-semibold">Type</th>
                    <th className="py-2 pr-3 font-semibold">What we found</th>
                    <th className="py-2 font-semibold">Table</th>
                  </tr>
                </thead>
                <tbody>
                  {fileRows.map((f) => (
                    <tr
                      key={`${f.file}-${f.classification ?? ""}`}
                      className="border-b border-[var(--color-line)]/70"
                    >
                      <td className="py-2 pr-3 font-medium text-[var(--color-ink)]">
                        {f.file}
                        {/* PHONE-PATH-01 B5: at 390px the Reason column is off screen. */}
                        {isRefused(f) && fileNote(f) && (
                          <span
                            data-testid="receipt-row-reason"
                            className="mt-1 block w-[min(18rem,70vw)] font-normal [overflow-wrap:anywhere] lg:hidden"
                          >
                            Not ingested: {fileNote(f)}
                          </span>
                        )}
                      </td>
                      <td className="py-2 pr-3 tabular-nums text-[var(--color-ink-muted)]">
                        {shapeLabel(f.classification)}
                      </td>
                      <td className={`py-2 pr-3 ${isRefused(f) ? "text-[var(--color-warn)]" : "text-[var(--color-ink)]"}`}>
                        {fileNote(f) || "—"}
                      </td>
                      <td className="py-2 font-mono text-[var(--color-ink-muted)]">
                        {f.table ?? "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className="mt-4">
            <Link to="/library" className="text-sm text-[var(--color-accent)] hover:underline">
              View in Library →
            </Link>
          </div>
        </div>
      )}
    </div>
  );
}
