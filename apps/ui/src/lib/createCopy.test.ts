import { describe, expect, it } from "vitest";
import { CREATE_COPY, createFailure } from "./createCopy";

describe("createFailure", () => {
  it("maps repo missing, harness refused, and a failed run", () => {
    expect(createFailure("cursor_repo_missing")).toBe(CREATE_COPY.cursor_repo_missing);
    expect(createFailure("cursor_direct_refused")).toBe(CREATE_COPY.cursor_direct_refused);
    expect(createFailure("cursor_failed")).toBe(CREATE_COPY.cursor_failed);
    expect(createFailure("cursor_http_500")).toBe(CREATE_COPY.cursor_failed);
  });

  it("never prints provider JSON or key material", () => {
    expect(createFailure('{"error":"nope","key":"crsr_live"}')).toBe("Create could not finish.");
    expect(createFailure("CURSOR_API_KEY=secret")).toBe("Create could not finish.");
    expect(createFailure("Bearer crsr_live_key_abc")).toBe("Create could not finish.");
    expect(createFailure("ov_customer_test_key")).toBe("Create could not finish.");
  });

  it("keeps a plain sentence and hides an unknown token", () => {
    expect(createFailure("The Create repo is not set, so nothing was sent to Cursor.")).toBe(
      "The Create repo is not set, so nothing was sent to Cursor.",
    );
    expect(createFailure("model_unreadable")).toBe(CREATE_COPY.model_unreadable);
    expect(createFailure("weird_token_xyz")).toBe("Create could not finish.");
  });
});
