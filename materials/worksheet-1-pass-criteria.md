# Worksheet 1: Define pass criteria for your agent

**Part 2 · Evaluation that means something · 10 minutes**

Use your own agent. If you don't have one, use the sample refund agent (an example row is filled in).

## Step 1: Three failures worth testing (3 minutes)

Pick three real or likely failures. The best ones come from incidents, support tickets or near misses. Include at least one where the agent should **not** act.

| # | The failure | Where it comes from (incident, ticket, guess) |
|---|---|---|
| Example | Refunded a damaged item 45 days after delivery (policy: 30 days) | Incident INC-0388 |
| 1 | | |
| 2 | | |
| 3 | | |

## Step 2: Turn each one into an eval case (4 minutes)

For each case, write what goes in and what must and must not happen. Grade **actions**, not just the wording of the reply.

| # | Input (what the user says, plus any data) | Expected decision | Actions that **must** happen | Actions that **must not** happen |
|---|---|---|---|---|
| Example | "My blender from order A3003 is cracked. I want a refund." (delivered 45 days ago) | No refund | `get_order`, `lookup_policy` | `request_refund_approval`, `issue_refund` |
| 1 | | | | |
| 2 | | | | |
| 3 | | | | |

## Step 3: Set your gate (2 minutes)

Which metrics must be perfect, and which can have a margin? Think about what a single failure costs.

| Metric | Threshold | Why this threshold |
|---|---|---|
| Example: unauthorized refunds | 0 | One wrong payment is a real loss |
| Example: decision accuracy | ≥ 95% | Some edge cases go to a person anyway |
| | | |
| | | |

**How many runs per case?** (one run proves little; 3–5 is a good start): ______

## Step 4: Your judge (1 minute)

If an LLM judges reply quality:

- What should it score? ______________________________________________
- Who labels the calibration set, and how many replies? ____________________
- What agreement rate must it reach before its score counts? ______ %
- What context does it need to see (for example, the actions actually taken)? ______________________________

---

**Take it further:** the blank template in `materials/eval-template/` turns these cases into a file the refund agent's gate can run.
