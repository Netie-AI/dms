import { describe, expect, it } from "vitest";
import { ASK_ADDRESS_MAX, askAddress, readAsk } from "@/lib/askLink";

const DMS = "https://dms.example.test";

function back(address: string) {
  return readAsk(new URL(address).hash);
}

describe("a question in an address", () => {
  it("comes back as it was, in its Space", () => {
    for (const question of ["Revenue by region last month?", "50% & more + less = ?#", "上个月哪个客户付款最晚？", "one\ntwo"]) {
      expect(back(askAddress(DMS, question, "sp_shop & more")!)).toEqual({ question, spaceId: "sp_shop & more" });
    }
    expect(back(askAddress(DMS, " Who pays late? ", null)!)).toEqual({ question: "Who pays late?", spaceId: null });
  });

  it("stands behind the #, so no server sees it", () => {
    expect(askAddress(DMS, "Who pays late?", "sp_shop")!.split("#")[0]).toBe(`${DMS}/`);
  });

  it("is never cut: a question too long for an address opens DMS without it", () => {
    expect(askAddress(DMS, "如何".repeat(400), "sp_shop")).toBe(`${DMS}/`);
    expect(askAddress(DMS, "x".repeat(1900), "sp_shop")!.length).toBeLessThanOrEqual(ASK_ADDRESS_MAX);
    expect(askAddress(DMS, "   ", "sp_shop")).toBeNull();
  });

  it("shows all that it holds", () => {
    expect(readAsk(`#ask=${encodeURIComponent("Who pays late?\u200b\u202eevil")}`)!.question).toBe("Who pays late?evil");
    for (const none of ["", "#", "#section", "#ask=", "#ask=%20", "#space=sp_shop"]) expect(readAsk(none)).toBeNull();
  });
});
