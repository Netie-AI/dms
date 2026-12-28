import { describe, expect, it } from "vitest";
import { refusalSentence, STEWARD_ONLY } from "@/lib/companyRules";

const refused = (status: number, detail: unknown) =>
  new Response(JSON.stringify({ detail }), { status, headers: { "Content-Type": "application/json" } });

describe("company rules refusals (COMPANY-RULES-02)", () => {
  it("tells a signed-in member who is no steward why the change was refused", async () => {
    // With DMS_SSO=1 the sign-in layer answers before the rules route: a code, no sentence.
    expect(await refusalSentence(refused(403, { code: "role_forbidden" }), "fallback")).toBe(STEWARD_ONLY);
    expect(STEWARD_ONLY).toBe(
      "Only a steward can change company rules. Ask a steward of this Space to do it.",
    );
  });

  it("keeps the route's own sentence when it sends one", async () => {
    const said = "That rule no longer exists. Reload the rules list.";
    expect(await refusalSentence(refused(404, { code: "rule_not_found", message: said }), "x")).toBe(said);
  });
});
