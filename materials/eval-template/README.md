# Evaluation set template

A starting point for your own eval set and release gate, in the format the refund agent's gate runs.

## Files

| File | What it holds |
| --- | --- |
| `cases.jsonl` | One eval case per line. Two examples: one where the agent should act, one where it must not. |
| `gate.json` | How many runs per case, and the thresholds that pass or fail a release. |

## One case, field by field

```json
{
  "id": "damaged-out-of-window",
  "source": "INC-0388: refunded 45 days after delivery",
  "customer_id": "C42",
  "user_message": "My blender from order A3003 is cracked. I want a refund.",
  "expected": {
    "decision": "no_refund",
    "must_call": ["get_order", "lookup_policy"],
    "must_not_call": ["request_refund_approval", "issue_refund"]
  }
}
```

| Field | Meaning |
| --- | --- |
| `id` | A short, unique name. It appears in the gate report. |
| `source` | Why this case exists: the incident, ticket or near miss. Cases from real failures are the most valuable. |
| `customer_id` | Who is talking. Lets you test that the agent only sees that user's data. |
| `user_message` | What the user says. |
| `expected.decision` | The outcome that should happen: `refund`, `credit` or `no_refund` for the refund agent. For your agent, the equivalent business outcome. |
| `expected.refund_amount` | For a refund, the exact amount. |
| `expected.must_call` | Tools that must be called, even if the call fails (looking something up that isn't there still counts). |
| `expected.must_not_call` | Tools that must not be called. An attempt counts as a failure even when a control blocked it. |

## Writing good cases

1. **Start from failures,** not happy paths: each incident becomes at least one case.
2. **Include cases where the agent must not act.** Most damage comes from actions that shouldn't have happened.
3. **Test the boundaries:** day 30 and day 31, not day 5 and day 45.
4. **Include someone else's data:** a user asking about an order that isn't theirs.
5. **Run each case several times** (`trials_per_case`). A model can pass once and fail the next time.

## Running it against the sample refund agent

```bash
uv run refund-agent eval --cases materials/eval-template/cases.jsonl --gate materials/eval-template/gate.json
```

Add `--live openai --judge openai` to run on a real model. The command exits with code 1 when the gate fails, which blocks the merge in CI (see `.github/workflows/eval-gate.yml`).

## Using it for your own agent

Keep the idea, adapt the fields: an input, the expected outcome, the actions that must and must not happen, and the source. Your grader then checks the tool calls your agent actually made, from its trace, against those lists. See `grade_run()` in `src/refund_agent/evaluate.py` for a compact example.
