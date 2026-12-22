# Test strategy

| Layer | Files | Needs |
| --- | --- | --- |
| Parser, classifier corpus, planner, verifier, policy | `test_snapshot`, `test_classifier`, `test_planner`, `test_policy` | nothing |
| Gateway + engine on a fake MCP | `test_gateway_engine` | nothing |
| Reasoning tasks with a scripted model, including adversarial invention attempts | `test_llm_tasks` | nothing |
| Matching and resume selection | `test_matching` | nothing |
| Harness script in jsdom, console parsing | `test_observer` | node + `npm install` in `browser-harness` |
| Inventory hints, upload detection, vision cross-check | `test_inventory_vision` | nothing |
| Storage, RAG, discovery, skills, full workflow journey, restart from Postgres checkpoint, API | `test_storage_pg`, `test_rag`, `test_discovery`, `test_skills`, `test_workflow_product`, `test_api` | `AJA_TEST_DATABASE_URL` (PostgreSQL 16, pgvector optional) |
| Live services | `test_integration_live` (`-m integration`) | MCP, Ollama, Mirage on the laptop |

Synthetic candidate data only. No test touches a live job site or account.

## Commands

```
cd agent-service
python -m pytest                                   # everything except live services
python -m pytest -m integration                    # on the laptop
```
