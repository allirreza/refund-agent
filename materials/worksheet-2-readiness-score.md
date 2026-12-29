# Worksheet 2: Score your agent's production readiness

**Part 5 · Release, rollback and recovery · 10 minutes**

Use the **production-readiness checklist** (`materials/production-readiness-checklist.md`). Score your own agent, or the sample refund agent in its fragile and hardened versions.

## Step 1: Score each section (6 minutes)

Score every item 0 (no), 1 (partly or untested) or 2 (yes, and tested). Don't spend long on any one item: a quick honest score beats a careful optimistic one. An item you can't answer scores 0.

| Section | Your score | Out of |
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

## Step 2: Find your highest-risk gaps (2 minutes)

Look for low scores where a failure would be expensive: money, data, customers, regulators. A 0 in Section E or I usually matters more than a 0 in Section F.

| # | Gap (the item and why it matters) | What could go wrong |
|---|---|---|
| 1 | | |
| 2 | | |
| 3 | | |

## Step 3: Plan the first fix (2 minutes)

| What I will fix first | Who owns it | By when | How I'll know it works |
|---|---|---|---|
| | | | |

**How I'll know it works** should be a test, not a feeling. For example: an eval case, a `--repeat` run, a replayed incident, or a canary signal.

---

**For reference:** the fragile agent scores low in C, D, E and I. The hardened agent closes most of those gaps, but still has two found in testing: there is no rule against refunding the same order twice across conversations (E2), and no real handoff tool, so the agent sometimes invents one (D3, J4).
