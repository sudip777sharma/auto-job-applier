"""Time the deterministic path (parse snapshot + classify + plan) with no browser or model.

Run from agent-service:  python ../benchmark/plan_benchmark.py
"""

import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent-service"))

from app.browser.snapshot import parse_tool_response  # noqa: E402
from app.forms.planner import build_plan  # noqa: E402
from app.profile.models import CandidateFact, CandidateProfile, FactKey, FactStatus  # noqa: E402
from tests.fakes import application_page  # noqa: E402


def main(runs: int = 2000) -> None:
    text = application_page().render()
    profile = CandidateProfile.from_facts([
        CandidateFact(key=FactKey.FULL_NAME, value="Demo Candidate", status=FactStatus.VERIFIED, source="bench"),
        CandidateFact(key=FactKey.EMAIL, value="candidate@example.com", status=FactStatus.VERIFIED, source="bench"),
        CandidateFact(key=FactKey.SKILLS, value=["Java", "Spring Boot"], status=FactStatus.VERIFIED, source="bench"),
    ])
    samples = []
    for _ in range(runs):
        t = time.perf_counter()
        plan = build_plan(parse_tool_response(text).form_fields(), profile)
        samples.append((time.perf_counter() - t) * 1000)
    samples.sort()
    print(f"fields={len(plan.decisions)} runs={runs} median={statistics.median(samples):.3f}ms "
          f"p95={samples[int(runs * 0.95)]:.3f}ms llm_calls=0")


if __name__ == "__main__":
    main()
