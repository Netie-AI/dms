import { describe, expect, it } from "vitest";
import { askFailure, describeApiError } from "./api";

describe("askFailure", () => {
  it("says a too busy or database refusal as a plain sentence", () => {
    const body = JSON.stringify({ detail: { code: "too_busy", message: "Please try again." } });
    expect(askFailure("ask", 429, body)).toBe("Please try again.");
    expect(askFailure("ask", 500, "boom")).toBe("ask 500: boom");
  });
});

describe("describeApiError", () => {
  it("translates a fail-closed gate into an action", () => {
    expect(describeApiError('{"detail":"gate_unavailable"}')).toMatch(/Start Cortex before writing/);
    expect(describeApiError('{"detail":"gate_task_unknown"}')).toMatch(/does not know this task/);
  });

  it("does not echo a password that landed in a 422 body", () => {
    const secret = "p;w}d";
    expect(describeApiError(`{"detail":"bad ${secret}"}`, secret)).toBe("bad [redacted]");
  });

  it("empty fail-closed body still produces a sentence", () => {
    expect(describeApiError("", "p;w}d")).toBe(
      "The write was refused. No error detail was returned.",
    );
  });

  it("turns a closed plan body into a sentence and drops the transport class", () => {
    const body = JSON.stringify({
      ok: false,
      sql_ran: false,
      code: "cortex_unavailable",
      message: "unreachable: ConnectError",
    });
    const sentence = describeApiError(body);
    expect(sentence).toMatch(/not reachable/);
    expect(sentence).not.toContain("ConnectError");
    expect(sentence).not.toContain("{");
  });
});
