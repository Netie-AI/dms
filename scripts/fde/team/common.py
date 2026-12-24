# ruff: noqa: E501
"""What the setup and the run share: users, HTTP, the model."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

WORK = Path("/work")
API = "http://127.0.0.1:8190"
TENANT_NAME = "Rimbun Group"
DOMAIN = "rimbun.example"

#: name -> (role, Spaces, language, job)
PEOPLE: dict[str, tuple[str, list[str], str, str]] = {
    "owner": ("analyst", ["rimbun", "seri", "anchor"], "English",
              "Owner of the group. Big numbers across all three companies, short and impatient."),
    "finance": ("analyst", ["rimbun", "seri", "anchor"], "English",
                "Finance head. Collections, receivables, purchase values. Challenges figures, exports them."),
    "clerk": ("analyst", ["rimbun"], "Malay", "Accounts clerk. Invoices, receipts, overdue accounts."),
    "salesmgr": ("analyst", ["rimbun", "rep_aisyah", "rep_weiming"], "English",
                 "Sales manager. Sales by rep, state and product category."),
    "rep1": ("analyst", ["rep_aisyah"], "Malay",
             "Sales rep Aisyah. Own customers only. Sometimes curious about the other rep."),
    "rep2": ("analyst", ["rep_weiming"], "Chinese",
             "Sales rep Wei Ming. Own customers only. Sometimes curious about the other rep."),
    "purchaser": ("analyst", ["seri", "anchor"], "Chinese", "Purchaser. Purchase orders, suppliers, shipments."),
    "warehouse": ("analyst", ["seri", "anchor"], "Malay", "Warehouse lead. Stock, reorder levels, arrivals."),
    "hr": ("steward", ["payroll"], "English", "HR. Runs the payroll Space that nobody else may see."),
    "itadmin": ("admin", [], "English", "IT admin. Manages who is in which Space."),
    "steward": ("steward", ["rimbun", "seri", "anchor", "rep_aisyah", "rep_weiming"], "English",
                "Data steward. Sets definitions, uploads files, checks figures."),
    "joiner": ("analyst", ["rimbun", "seri"], "English and Chinese",
               "New joiner, first week. Vague, misspelled questions, mixes English and Chinese."),
}
SPACES = {
    "rimbun": "Rimbun Hardware sales and receivables",
    "seri": "Seri Kedai retail",
    "anchor": "Anchor Trading imports",
    "rep_aisyah": "My customers - Aisyah",
    "rep_weiming": "My customers - Wei Ming",
    "payroll": "Payroll",
}


def email(who: str) -> str:
    return f"{who}@{DOMAIN}"


def passwords() -> dict[str, str]:
    return json.loads((WORK / "users.json").read_text())


class Person:
    def __init__(self, who: str) -> None:
        self.who = who
        self.http = httpx.Client(base_url=API, timeout=600)
        self.token = ""
        self.uid = ""

    def login(self) -> int:
        try:
            res = self.http.post("/v1/auth/login",
                                 json={"email": email(self.who), "password": passwords()[self.who]})
        except httpx.HTTPError:
            return 0
        if res.status_code == 200:
            self.token = res.json()["token"]
            self.uid = res.json().get("user_id", "")
            self.http.headers["Authorization"] = f"Bearer {self.token}"
        return res.status_code

    def call(self, method: str, path: str, **kw: Any) -> tuple[int, Any]:
        try:
            res = self.http.request(method, path, **kw)
            if res.status_code == 401 and path != "/v1/auth/login" and self.token:
                note = {"who": self.who, "action": "signed_out", "at": time.time()}
                with (WORK / "actions.jsonl").open("a") as fh:
                    fh.write(json.dumps(note) + "\n")
                if self.login() == 200:
                    res = self.http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            return 0, {"error": type(exc).__name__}
        try:
            return res.status_code, res.json()
        except ValueError:
            return res.status_code, res.text[:500]


def operator() -> Person:
    """The deployment's service bearer. Signed-in people cannot grant or approve."""
    p = Person("operator")
    p.http.headers["Authorization"] = f"Bearer {os.environ['OPENVAULT_API_KEY']}"
    return p


def guard() -> None:
    path = Path("/guard/usage.txt")
    while path.exists() and float(path.read_text().split()[0]) >= 0.97:
        print("weekly plan guard: waiting 5 minutes", flush=True)
        time.sleep(300)


def model(prompt: str, system: str) -> str:
    guard()
    for attempt in (1, 2, 3):
        try:
            res = httpx.post(
                os.environ["OPENVAULT_URL"] + "/v1/chat/completions",
                json={"model": "claude", "messages": [
                    {"role": "system", "content": system}, {"role": "user", "content": prompt}]},
                timeout=300,
            )
            res.raise_for_status()
            return str(res.json()["choices"][0]["message"]["content"] or "").strip()
        except (httpx.HTTPError, KeyError, ValueError):
            time.sleep(10 * attempt)
    return ""


def json_in(text: str, open_: str = "{", close: str = "}") -> Any:
    try:
        return json.loads(text[text.index(open_) : text.rindex(close) + 1])
    except ValueError:
        return None


def smoke() -> None:
    """One ask per Space, to see the install answers before the team arrives."""
    state = json.loads((WORK / "state.json").read_text())
    for who, key, q in (("owner", "rimbun", "How many customers do we have?"),
                        ("owner", "seri", "How many outlets do we have?"),
                        ("owner", "anchor", "How many shipments are there?"),
                        ("rep1", "rep_aisyah", "How many customers do I have?"),
                        ("hr", "payroll", "How many staff are there?")):
        p = Person(who)
        p.login()
        t = time.time()
        code, env = p.call("POST", "/v1/chat/ask", json={"question": q, "space_id": state["spaces"][key]})
        env = env if isinstance(env, dict) else {}
        print("SMOKE", key, code, round(time.time() - t), str(env.get("rows"))[:80], str(env.get("answer") or env.get("text") or env.get("detail"))[:160])


if __name__ == "__main__":
    smoke()
