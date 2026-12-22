# Architecture

```
 React UI (ui/)  ──HTTP──>  FastAPI (app/api)  ── one browser task at a time ──┐
                                 │                                            │
        ┌────────────────────────┼──────────────────────────┐                 │
        │                        │                          │                 │
  Discovery (app/discovery)  Application workflow        Profile & memory     │
  site adapters, pacing,     (app/workflow, LangGraph)   (app/profile)        │
  blockers, dedup            open → fill → ask/learn →   facts, items,        │
        │                    review → submit             preferences (A),     │
        │                        │                       approved answers     │
        ▼                        ▼                                             │
  Matching (app/matching)   Form engine (app/forms)      Skills (app/skills)  │
  explained score,          rules → inventory hints →    procedural memory (B)│
  resume selection          Qwen hints → plan → batch    draft → validated →  │
                            fill → verify                trusted              │
        │                        │                                             │
  Qwen3 4B (app/llm)        RAG (app/rag)               Mirage (app/vision)   │
  schema-constrained JSON,  PDF/DOCX → sections →       evidence only, for    │
  grounding check in code   chunks → FTS + pgvector     unlabelled fields     │
                                 │                                             │
                            PostgreSQL (app/storage): facts, documents, chunks, jobs, analysis,
                            applications, answers, domains, skills, audit log, LangGraph checkpoints
                                                                                │
 BrowserGateway (app/browser) <─────────────────────────────────────────────────┘
   tool allowlist · domain approvals · upload path policy · single-use submit approval
        │
 Playwright MCP + harness init script (browser-harness/) → dedicated browser profile
```

## Rules enforced in code

- The model never drives the browser. It returns validated JSON; the planner and gateway act.
- Rules decide first. Model and inventory hints only apply to fields the rules left unknown, and can't turn a declaration, credential or protected attribute into a fillable field.
- Only verified facts and stated preferences are typed. Sensitive values (CTC, DOB, work authorization) need per-application approval.
- Every fill is checked by a fresh snapshot; one retry, then a question.
- Generated answers pass a deterministic grounding check against their cited chunks.
- Navigation only to approved hosts; redirects are re-checked on every snapshot.
- Uploads only from the read-only document store, by document id, verified after upload.
- Submission needs the review nonce, once. Learned skills can't click submit-like controls.
- Interrupt-only nodes for human input; checkpoints in PostgreSQL survive restarts.
- Preference memory (`preferences`, `approved_answers`) and procedural memory (`skills*`) are separate tables and modules.

## Data model (PostgreSQL)

`candidate_facts` (history, status, source, confidence) · `profile_items` · `preferences` (soft-delete) · `approved_answers` · `documents` (sha256, version, parent) · `chunks` (tsvector, REAL[] and optional pgvector column) · `jobs` (canonical key) · `job_analysis` · `applications` (one live per job) · `application_answers` · `audit_events` (append-only trigger) · `domains` · `skills`, `skill_versions`, `skill_runs` · LangGraph checkpoint tables.
