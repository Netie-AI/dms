"""Install from nothing with netie.py, then ask the sample question. STAND-IN model.

    python3 scripts/verify/from_zero.py --data /tmp/netie-from-zero

Needs what the installer needs (Linux, not root, git, uv, PostgreSQL, Node 22) and
free default ports. Exit 0 only when sign-in, the file, the figures and doctor are right.
"""

from __future__ import annotations

import argparse
import secrets
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "install"))
import netie  # noqa: E402 - sibling folder, stdlib only

MODEL_PORT = 11500
QUESTION = "How much stock is in each warehouse?"
WANT = {"JHB": 15, "KL1": 200, "SHA": 245}


def installer(data: Path, *args: str, stdin: str = "", want: int = 0) -> None:
    command = [sys.executable, str(HERE.parent / "install" / "netie.py"), "--data", str(data)]
    started = time.monotonic()
    done = subprocess.run(
        [*command, *args], input=stdin, text=True, check=False, timeout=1800
    )
    print(f"[{args[0]}: {time.monotonic() - started:.0f} s, exit {done.returncode}]", flush=True)
    if done.returncode != want:
        raise SystemExit(f"{args[0]} exited {done.returncode}, expected {want}")


def ask(inst: netie.Install) -> None:
    auth = inst.session()
    status, listed = netie.call("GET", inst.url("dms") + "/v1/spaces", headers=auth)
    assert status == 200, (status, listed)
    space = next(s["id"] for s in listed["spaces"] if s["name"] == "First Space")
    status, env = netie.call(
        "POST", inst.url("dms") + "/v1/chat/ask",
        {"question": QUESTION, "space_id": space}, auth,
    )  # fmt: skip
    print("answer:", env.get("text"), flush=True)
    assert status == 200 and env.get("abstained") is False, env
    got = {row["warehouse"]: int(row["total_qty"]) for row in env["rows"]}
    assert got == WANT, got
    assert all(f"{name} {total}" in env["text"] for name, total in WANT.items()), env["text"]


def crew(inst: netie.Install) -> None:
    status, _ = netie.call("GET", inst.url("crew") + "/api/spaces")
    assert status == 401, f"Crew answered {status} to a caller who has not signed in"
    open_files = [
        str(p.relative_to(inst.data))
        for p in (inst.data / "crew").rglob("*")
        if p.is_file() and p.stat().st_mode & 0o077
    ]
    assert not open_files, f"Crew files other users can read: {open_files[:5]}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path, help="a folder that does not exist")
    data = parser.parse_args().data.resolve()
    if data.exists():
        raise SystemExit(f"{data} exists. This proves an install from nothing.")
    passphrase = secrets.token_urlsafe(18) + "\n"
    installer(data, "install", "--sample", "--crew", want=3)  # stops for a person at the vault
    installer(data, "unseal", stdin=passphrase)
    model = subprocess.Popen(
        [sys.executable, str(HERE / "standin_model.py"), str(MODEL_PORT)]
    )
    try:
        installer(data, "install", "--sample")
        inst = netie.Install(data)
        inst.vault(
            "POST", "/api/keys",
            {"label": "STAND-IN", "provider": "groq", "secret": "stand-in-not-a-key",
             "base_url": f"http://127.0.0.1:{MODEL_PORT}/v1", "role": "free"},
        )  # fmt: skip
        ask(inst)
        crew(inst)
        installer(data, "doctor")
    finally:
        model.terminate()
        model.wait(timeout=20)
        installer(data, "stop")
    print("FROM-ZERO OK (stand-in model: this says nothing about answer quality)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
