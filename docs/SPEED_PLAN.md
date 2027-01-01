# Answer speed: find the AI's share of the wait (plan, 2027-01-01)

**Status: a plan. Nothing was run on staging, no AI was called.**

## What is known

| Fact | Source |
|---|---|
| A first chat answer took about 1 min 45 s, a second one about 1 min | `docs/evidence/S8-T07.md` |
| A chat answer that used a specialist took about 2 min 45 s. It is three tasks in a row: the Lead plans, the specialist works, the Lead writes the answer | `docs/evidence/S8-T09.md` |
| One small task without AI takes 36 to 39 s on staging because of the distance to the database, and about 2 s when simulated in one region | `docs/evidence/S8-T08.md`, Part 4 |

**Estimate, not measured:** three tasks carry roughly 110 s of distance, so the AI's share of the 2 min 45 s is at most about 55 s. In one region
the same answer would take about 1 minute. The AI would then be most of the wait.

## Step 1: read the times staging already has (free, no AI call)
The database keeps when each task and step started and ended. The owner runs this read-only query in the Supabase SQL editor of
staging (`duddzxdyknwjbxcfnhwr`) and pastes the rows. It shows ids, times and token counts, never a text.

```sql
SELECT t.id AS task,
       t.created_at,
       round(extract(epoch FROM t.started_at - t.created_at)) AS waited_s,
       round(extract(epoch FROM t.completed_at - t.started_at)) AS task_s,
       s.steps_s,
       u.tokens
FROM nexoro.tasks t
JOIN LATERAL (
  SELECT sum(quantity)::bigint AS tokens FROM nexoro.usage_records
  WHERE task_id = t.id AND unit ILIKE '%token%'
) u ON u.tokens > 0
CROSS JOIN LATERAL (
  SELECT round(sum(extract(epoch FROM completed_at - started_at))) AS steps_s
  FROM nexoro.task_steps WHERE task_id = t.id
) s
WHERE t.status = 'completed'
ORDER BY t.created_at DESC
LIMIT 30;
```

- `steps_s` holds the AI call plus about 2 to 4 s of distance per step. `task_s` minus `steps_s` is the opening and closing of the task.
- **Result:** the AI's share for real answers, split by task.
- **Stop here if** the AI needs under 10 s per task: then one region is the whole fix, and no model needs to be compared.

## Step 2: compare two models (only if step 1 says the AI is slow; needs its own approval)
- **Where:** on this computer, calling the AI provider directly. No staging, no client data, no Nexoro database.
- **What:** three made-up prompts like the real ones: plan a goal, do a specialist's part, write the final answer. Each three times.
- **Models:** the present one, and one faster candidate the owner picks. Each needs its own key, typed at a hidden prompt.
- **Measured:** seconds until the full answer, middle and slowest value, tokens, and whether the answer was usable.
- **Hard limits:** 9 calls per model, 18 in all, no retries, at most 1,000 output tokens per call, so at most 18,000 output tokens. The tool stops at the first
  limit, and after 60 s for one call.
- **Cost:** the tool prints the highest possible cost from the provider's own price page before the first call. The approval names that number.
- Nine calls per model show a clear difference, not small ones, and only for that hour.

## Step 3: choose

| Result | What to do |
|---|---|
| Distance is most of it | Nothing now. Production is already decided in one region. Time it there before the first client. |
| The model is slow | Use the faster model if its answers are as good. It is a setting of the worker, no code. |
| Long answers are slow | Ask for shorter plans between agents. Small change, tested offline first. |
| Three tasks in a row are slow | Let the Lead answer simple questions itself more often. A design of its own, because it changes who does the work. |

Showing progress while the client waits ("Planning", "Writing the answer") helps in every case and can be built separately.

## Not part of this plan
Moving staging's database, changing a model on staging, and fewer database questions in the code (about 6 s on staging, hardly noticeable in one region).
