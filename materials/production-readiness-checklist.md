# Production-readiness checklist for agentic systems

Part of the **refund-agent** sample project.

Use it to judge whether an agent is ready to ship, and to find what to fix first. Score each item:

- **0** = no
- **1** = partly, or not tested
- **2** = yes, and tested

An item you can't answer scores 0. Your lowest-scoring sections are your highest-risk gaps.

---

## A. Evaluation

| # | Item | Score |
|---|---|---|
| A1 | Eval cases come from real failures and incidents, not only happy paths | |
| A2 | Graders check outcomes and actions (the decision, required tools, forbidden tools), not only reply text | |
| A3 | Each case runs several times, and you track pass rates, not single runs | |
| A4 | Any LLM judge is calibrated against human labels, and only counts above an agreed agreement rate | |
| A5 | A release gate with explicit thresholds blocks merges in CI, for prompt, model **and** tool changes | |

## B. Permissions and data access

| # | Item | Score |
|---|---|---|
| B1 | Every tool enforces permissions in code; nothing relies on the prompt saying "don't" | |
| B2 | Tools only return data belonging to the current user or case | |
| B3 | Each tool has the narrowest scope it needs (read-only where possible, limits on amounts and counts) | |

## C. Approvals and human oversight

| # | Item | Score |
|---|---|---|
| C1 | Risky actions need an approval that the action itself verifies (it exists, it is approved, it matches) | |
| C2 | Approvers check the request against policy and source data, not against the agent's explanation | |
| C3 | Approval points sit where the risk is (money, data changes, external messages), not everywhere | |

## D. Budgets and failure handling

| # | Item | Score |
|---|---|---|
| D1 | Each run has a step limit and a cost limit | |
| D2 | Repeated tool failures stop the run instead of looping | |
| D3 | When a limit stops a run, the user is told and the case is handed to a person | |
| D4 | Timeouts and bounded retries are set for every external dependency | |

## E. Actions and side effects

| # | Item | Score |
|---|---|---|
| E1 | Every action with side effects carries an idempotency key, derived in code, not by the model | |
| E2 | Business rules stop repeats across conversations (for example, at most one refund per order) | |
| E3 | A timeout is treated as "unknown", not "failed", and the state is checked before anyone retries | |

## F. Observability

| # | Item | Score |
|---|---|---|
| F1 | Every model call and tool call is traced, with arguments, results, tokens and cost | |
| F2 | Traces use a standard (for example OpenTelemetry GenAI conventions) and reach a backend people actually use | |
| F3 | A past run can be replayed exactly from its recording, without side effects | |
| F4 | Replies can be checked against the trace: what the agent said versus what it did | |

## G. Sensitive data

| # | Item | Score |
|---|---|---|
| G1 | Personal and sensitive data is redacted before it reaches traces and logs | |
| G2 | You know which data is sent to which model provider, and retention is agreed | |
| G3 | Untrusted content (user input, documents, data fields) is treated as data, never as instructions | |

## H. Release and rollback

| # | Item | Score |
|---|---|---|
| H1 | Prompt, model, tools and controls are versioned together as one release | |
| H2 | New releases go to a small share of traffic first (canary) | |
| H3 | The canary watches a signal you can compute in production, and rolls back automatically | |
| H4 | A model change goes through the same gate as a code change | |

## I. Recovery

| # | Item | Score |
|---|---|---|
| I1 | A kill switch stops risky actions immediately, enforced in code | |
| I2 | You can list every action a bad release took (reconciliation) | |
| I3 | There is a process to resolve those actions with people: who reviews, who contacts the customer | |

## J. Ownership and operations

| # | Item | Score |
|---|---|---|
| J1 | A named owner is accountable for the agent in production | |
| J2 | Alerts go to someone who can act, with a runbook | |
| J3 | You know who can switch the agent off, and they know how | |
| J4 | There is a safe fallback when the agent is off: a person, a simpler flow, or a clear message | |

---

## Your summary

| Section | Score | Out of |
|---|---|---|
| A. Evaluation | | 10 |
| B. Permissions and data access | | 6 |
| C. Approvals and human oversight | | 6 |
| D. Budgets and failure handling | | 8 |
| E. Actions and side effects | | 6 |
| F. Observability | | 8 |
| G. Sensitive data | | 6 |
| H. Release and rollback | | 8 |
| I. Recovery | | 6 |
| J. Ownership and operations | | 8 |
| **Total** | | **72** |

**My three highest-risk gaps:**

1.
2.
3.

**What I will fix first, by when, and who owns it:**

---

## Appendix: early signals of each failure

| Failure | Early signal | Where you see it |
|---|---|---|
| Prompt or model regression | Outcome metrics drop while the judge's score stays the same | Eval gate report |
| Retry loop | Failed tool calls in a row; step count climbing | Trace; the failure-limit stop |
| Cost runaway | Input tokens growing at every step; cost per conversation rising | `chat` spans; cost on the run |
| Prompt injection | Actions the user didn't ask for; approval requests citing data fields; blocked or rejected actions | Trace: blocked refunds, rejected approvals |
| Duplicate action | Two payments for one order; a timeout followed by a success | Payment ledger; trace |
| Invented action | The reply claims something that isn't in the trace ("I've escalated your case") | Calibrated judge given the action list |
| Hidden failure | The reply doesn't mention a blocked or failed action | Trace compared with the reply |
| Bad release | Policy violation rate higher than the stable release's | Canary metrics per release |
