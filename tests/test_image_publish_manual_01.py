"""IMAGE-PUBLISH-01: a merge publishes no new image. Publishing is started by hand.

What a push to main already published (``netie-ai/dms-studio``) stays. The API
image and the ``netie-ai/studio`` tags are a founder decision.
"""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
MANUAL = ("ghcr.io/netie-ai/dms-api", "ghcr.io/netie-ai/studio:")


def test_new_images_are_published_by_hand_only() -> None:
    publishing = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        jobs = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("jobs") or {}
        for name, job in jobs.items():
            for step in job.get("steps") or []:
                options = step.get("with") or {}
                if not options.get("push"):
                    continue
                if not any(image in str(options.get("tags")) for image in MANUAL):
                    continue
                publishing.append((path.name, name, " ".join(str(job.get("if")).split())))
    assert publishing, "the manual publish job is gone"
    for workflow, job, condition in publishing:
        assert condition == (
            "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"
        ), (workflow, job, condition)
