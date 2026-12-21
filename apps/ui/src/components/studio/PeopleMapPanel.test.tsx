import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import {
  asSpacePeopleMap,
  PeopleMapPanelView,
  type SpacePeopleMap,
} from "./PeopleMapPanel";

const SAMPLE_MAP: SpacePeopleMap = {
  space_id: "sp_trading",
  as_of_date: "2026-12-12",
  caller: {
    person_id: "farah_sg",
    name: "Farah Lim",
    role: "Regional Finance Controller",
    can_gather: true,
    queryable_source_ids: ["src_sales_pg", "src_wh_johor"],
  },
  counts: {
    people: 2,
    sources: 2,
    inplace_sources: 1,
    requests_total: 2,
    requests_pending: 1,
    requests_overdue: 1,
  },
  people: [
    {
      person_id: "ali_johor",
      name: "Ali Rahman",
      role: "Johor Warehouse Lead",
      team: "warehouse",
      location: "Johor",
      chat_channel: "#wh-johor",
      can_gather: true,
      gather_scope: ["warehouse"],
      owned_sources: [
        { source_id: "src_wh_johor", name: "Johor Warehouse Inventory", kind: "xlsx", in_place: false },
      ],
      queryable_source_ids: ["src_wh_johor"],
      pending_requests_count: 0,
    },
    {
      person_id: "niran_bkk",
      name: "Niran Srisai",
      role: "Thailand Country Sales Manager",
      team: "sales",
      location: "Bangkok",
      chat_channel: "#sales-bkk",
      can_gather: false,
      gather_scope: [],
      owned_sources: [],
      queryable_source_ids: ["src_sales_pg"],
      pending_requests_count: 1,
    },
  ],
  sources: [
    {
      source_id: "src_sales_pg",
      name: "Regional Sales Postgres DB",
      kind: "postgresql",
      owner_person_id: "mei_sg",
      owner_name: "Mei Lin Tan",
      owner_role: "Head of Regional Operations",
      owner_team: "sales",
      owner_chat_channel: "#ops-leadership",
      location: "Singapore",
      tables: ["sales_db.orders", "sales_db.order_lines"],
      origin_uri: "postgresql://db.sea.internal:5432/trading_sales",
      in_place: true,
      can_caller_query: true,
      query_people_names: ["Mei Lin Tan", "Farah Lim", "Niran Srisai"],
    },
    {
      source_id: "src_fin_secret",
      name: "Executive Treasury Vault",
      kind: "duckdb",
      owner_person_id: "mei_sg",
      owner_name: "Mei Lin Tan",
      owner_role: "Head of Regional Operations",
      owner_team: "finance",
      owner_chat_channel: "#ops-leadership",
      location: "Singapore",
      tables: ["treasury.reserves"],
      origin_uri: "duckdb:///treasury.duckdb",
      in_place: true,
      can_caller_query: false,
      query_people_names: ["Mei Lin Tan"],
    },
  ],
  data_requests: [
    {
      request_id: "req_bkk_q3",
      title: "Q3 Bangkok Offline Sales File",
      description: "Need offline distributor sheet for Q3 close",
      status: "overdue",
      is_pending: true,
      due_date: "2026-10-05",
      days_overdue: 68,
      responsible_person_id: "niran_bkk",
      responsible_name: "Niran Srisai",
      responsible_role: "Thailand Country Sales Manager",
      responsible_team: "sales",
      responsible_location: "Bangkok",
      responsible_chat_channel: "#sales-bkk",
      requested_by_person_id: "farah_sg",
      requested_by_name: "Farah Lim",
      received_at: null,
    },
    {
      request_id: "req_jhr_wh",
      title: "Q3 Johor Warehouse Inventory Workbook",
      description: "Q3 stock count",
      status: "received",
      is_pending: false,
      due_date: "2026-10-03",
      days_overdue: 0,
      responsible_person_id: "ali_johor",
      responsible_name: "Ali Rahman",
      responsible_role: "Johor Warehouse Lead",
      responsible_team: "warehouse",
      responsible_location: "Johor",
      responsible_chat_channel: "#wh-johor",
      requested_by_person_id: "farah_sg",
      requested_by_name: "Farah Lim",
      received_at: "2026-10-03T09:15:00Z",
    },
  ],
};

describe("PeopleMapPanelView", () => {
  it("renders people, in-place vs file sources, query permissions, and overdue data requests", () => {
    const html = renderToStaticMarkup(
      createElement(PeopleMapPanelView, {
        map: SAMPLE_MAP,
        onMarkReceived: () => {},
      }),
    );
    expect(html).toContain("People &amp; distributed data map");
    expect(html).toContain("Q3 Bangkok Offline Sales File");
    expect(html).toContain("overdue");
    expect(html).toContain("Niran Srisai");
    expect(html).toContain("#sales-bkk");
    expect(html).toContain("Mark received");
    expect(html).toContain("Regional Sales Postgres DB");
    expect(html).toContain("in-place (postgresql)");
    expect(html).toContain("Queryable");
    expect(html).toContain("Restricted");
    expect(html).toContain("Ali Rahman");
    expect(html).toContain("Johor");
  });

  it("collapses to a compact setup card when empty", () => {
    const empty: SpacePeopleMap = {
      ...SAMPLE_MAP,
      counts: {
        people: 0,
        sources: 0,
        inplace_sources: 0,
        requests_total: 0,
        requests_pending: 0,
        requests_overdue: 0,
      },
      people: [],
      sources: [],
      data_requests: [],
    };
    const html = renderToStaticMarkup(createElement(PeopleMapPanelView, { map: empty }));
    expect(html).toContain("Set up people map");
    expect(html).not.toContain("Data requests (");
  });

  it("validates payload shape in asSpacePeopleMap", () => {
    expect(asSpacePeopleMap(null)).toBeNull();
    expect(asSpacePeopleMap({ bad: true })).toBeNull();
    expect(asSpacePeopleMap(SAMPLE_MAP)?.space_id).toBe("sp_trading");
  });
});
