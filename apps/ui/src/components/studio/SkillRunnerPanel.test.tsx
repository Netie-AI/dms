import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  fetchSkillRunnerEnabled,
  postSkillRun,
  SkillRunnerPanel,
  SkillRunnerView,
  type SkillCard,
  type SkillPack,
  type SkillRunView,
} from "./SkillRunnerPanel";

const SKILL: SkillCard = {
  pack_id: "pack-alpha",
  skill_id: "inspect-schema",
  name: "inspect-schema",
  description: "Summarize the granted schema of the active Space.",
  declared_connectors: ["sql-catalog"],
};

const PACKS: SkillPack[] = [
  {
    pack_id: "pack-alpha",
    name: "Pack Alpha",
    description: "Generic Space inspection skills.",
    skills: [SKILL],
  },
];

const RUN: SkillRunView = {
  run_id: "run-1",
  pack_id: "pack-alpha",
  skill_id: "inspect-schema",
  space_id: "space-1",
  status: "succeeded",
  steps: [
    { name: "Load Skill", status: "done", detail: "inspect-schema" },
    { name: "Inspect Space", status: "done", detail: "schema supplied" },
    { name: "Pure-AI Execute", status: "done", detail: "completion received" },
    { name: "Verify Output", status: "done", detail: "1 read-only statement(s)" },
  ],
  answer_markdown: "The Space lists two granted tables.",
  verified_sql: ["SELECT COUNT(*) AS n FROM items"],
  recommended_actions: ["Review the remaining grants"],
  audit_digest: "abc123",
  created_at: "2026-12-18T00:00:00Z",
  proof: true,
};

function view(
  overrides: Partial<Parameters<typeof SkillRunnerView>[0]> = {},
): string {
  return renderToStaticMarkup(
    createElement(SkillRunnerView, {
      enabled: true,
      packs: PACKS,
      query: "",
      onQuery: () => undefined,
      selected: null,
      onSelect: () => undefined,
      onClose: () => undefined,
      prompt: "",
      onPrompt: () => undefined,
      onRun: () => undefined,
      running: false,
      error: "",
      result: null,
      history: [],
      spaceId: "space-1",
      ...overrides,
    }),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SkillRunnerPanel", () => {
  it("is hidden when disabled", () => {
    expect(view({ enabled: false })).toBe("");
    expect(renderToStaticMarkup(createElement(SkillRunnerPanel, { spaceId: "space-1" }))).toBe(
      "",
    );
  });

  it("treats a disabled status probe as off", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("missing", { status: 404 })) as typeof fetch,
    );
    expect(await fetchSkillRunnerEnabled()).toBe(false);
  });

  it("renders skill pack cards", () => {
    const html = view();
    expect(html).toContain('data-testid="skill-runner-panel"');
    expect(html).toContain('data-testid="skill-pack-pack-alpha"');
    expect(html).toContain('data-testid="skill-card-inspect-schema"');
    expect(html).toContain("inspect-schema");
    expect(html).toContain("sql-catalog");
    expect(html).toContain("Run Skill");
  });

  it("executes a skill and displays step trace, output, and history", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(RUN), { status: 200 })) as typeof fetch,
    );
    const outcome = await postSkillRun({
      pack_id: "pack-alpha",
      skill_id: "inspect-schema",
      space_id: "space-1",
      prompt: "Summarize the granted schema.",
    });
    expect(outcome).toMatchObject({
      status: "succeeded",
      answer_markdown: "The Space lists two granted tables.",
    });
    const html = view({
      selected: SKILL,
      result: "error" in outcome ? null : outcome,
      history: "error" in outcome ? [] : [outcome],
    });
    expect(html).toContain('data-testid="skill-runner-drawer"');
    expect(html).toContain('data-testid="skill-runner-stages"');
    expect(html).toContain("Load Skill");
    expect(html).toContain("Inspect Space");
    expect(html).toContain("Pure-AI Execute");
    expect(html).toContain("Verify Output");
    expect(html).toContain("The Space lists two granted tables.");
    expect(html).toContain("SELECT COUNT(*) AS n FROM items");
    expect(html).toContain("Review the remaining grants");
    expect(html).toContain("Audit abc123");
    expect(html).toContain('data-testid="skill-history-run-1"');
    expect(html).toContain("Verified proof");
  });

  it("hides the proof badge when SQL was not executed", () => {
    const html = view({
      selected: SKILL,
      result: { ...RUN, proof: false, verified_sql: [] },
    });
    expect(html).toContain("The Space lists two granted tables.");
    expect(html).not.toContain("Verified proof");
  });
});
