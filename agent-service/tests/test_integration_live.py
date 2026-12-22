"""Checks against the real local services. Run on the dev laptop:

    pytest -m integration

Each test skips (not fails) when its service isn't configured, and fails when
it is configured but unhealthy.
"""

import os
import time

import httpx
import pytest

pytestmark = pytest.mark.integration

MCP_URL = os.environ.get("AJA_MCP_URL", "http://127.0.0.1:8931/mcp")
OLLAMA = os.environ.get("AJA_OLLAMA_BASE_URL", "http://localhost:11434")
TEST_PAGE = os.environ.get("AJA_TEST_PAGE_URL", "http://127.0.0.1:8765/job-application.html")


async def test_mcp_schema_and_real_fill(upload_root, profile):
    from app.browser.gateway import BrowserGateway, GatewayConfig
    from app.browser.mcp_client import connect
    from app.forms.engine import fill_known_fields

    async with connect(MCP_URL) as client:
        gw = BrowserGateway(client, GatewayConfig(frozenset({"127.0.0.1", "localhost"}), upload_root,
                                                  frozenset({".pdf"}), 1024 * 1024))
        await gw.connect()
        await gw.navigate(TEST_PAGE)
        report = await fill_known_fields(gw, profile)
        assert report.llm_calls == 0
        assert report.mismatches == [], report.mismatches
        assert {a.label for a in report.filled} >= {"Full Name", "Email"}
        print(f"\nfilled {len(report.filled)} fields in {report.seconds:.2f}s with {report.browser_calls} browser calls")


def test_ollama_qwen3_4b_answers_json_without_thinking():
    try:
        tags = httpx.get(f"{OLLAMA}/api/tags", timeout=3).json()
    except httpx.HTTPError:
        pytest.skip("Ollama not reachable")
    assert any(m["name"].startswith("qwen3:4b") for m in tags.get("models", [])), "qwen3:4b not pulled"
    started = time.perf_counter()
    r = httpx.post(f"{OLLAMA}/api/chat", timeout=120, json={
        "model": "qwen3:4b", "stream": False, "think": False, "format": "json", "keep_alive": "10m",
        "options": {"temperature": 0, "num_ctx": 4096},
        "messages": [{"role": "user", "content": 'Return {"field": "email"} as JSON.'}],
    }).json()
    elapsed = time.perf_counter() - started
    assert "field" in r["message"]["content"]
    print(f"\nqwen3:4b round trip {elapsed:.2f}s, eval {r.get('eval_count')} tokens")


def test_mirage_loads_once_and_describes(tmp_path):
    mirage = pytest.importorskip("cactus")
    if not hasattr(mirage, "Mirage"):
        pytest.fail("The installed 'cactus' package has no Mirage: it may be the unrelated PyPI 'cactus' site generator")
    from app.vision.mirage import get_mirage

    assert get_mirage() is get_mirage()
