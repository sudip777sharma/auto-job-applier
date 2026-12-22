# Test strategy

## Layers

| Layer | Where | Needs | Runs by default |
| --- | --- | --- | --- |
| Unit: parser, classifier corpus, planner, verifier, policy | `tests/test_snapshot.py`, `test_classifier.py`, `test_planner.py`, `test_policy.py` | nothing | yes |
| Gateway + engine against a fake MCP | `tests/test_gateway_engine.py` | nothing | yes |
| LangGraph workflow: pause, handoff, approval nonce, checkpoint resume, bounded rounds | `tests/test_workflow.py` | nothing | yes |
| PostgreSQL: migrations, fact history, dedup, append-only audit | `tests/test_storage_pg.py` | `AJA_TEST_DATABASE_URL` | when set |
| Live services: real MCP fill on the test page, Qwen JSON round trip, Mirage load | `tests/test_integration_live.py` | laptop services | `-m integration` |

## Rules

- Synthetic candidate data only. The fixtures use `Demo Candidate` / `candidate@example.com`.
- No test needs a live job portal or account.
- The fake MCP is a double, not a browser: it does not run page JavaScript. Anything that depends on site scripts belongs in the integration layer.
- Adversarial cases live next to the feature they attack: injected instructions in page text, forged YAML in text nodes, URL tricks, path traversal and symlink escape, replayed approval nonce, relayed declaration answers.

## Commands

```
cd agent-service
python -m pytest                     # unit + fake-browser + workflow
AJA_TEST_DATABASE_URL=postgresql://USER:PASS@localhost:5432/aja_test python -m pytest
python -m pytest -m integration      # on the laptop, with MCP, Ollama, test page running
python ../benchmark/plan_benchmark.py
```
