# Claude API cost logger

[![tests](https://github.com/callumparker-ai/claude-cost-logger/actions/workflows/tests.yml/badge.svg)](https://github.com/callumparker-ai/claude-cost-logger/actions/workflows/tests.yml)

A small Python module that records the cost of every Claude API call your scripts make, and sums it up in one line you can post to a chat channel each day.

This is a cleaned-up, standalone version of the logger I run in my own business. There, my automations use Claude every day: picking clips from my live streams, checking them against a rulebook, writing recaps and weekly reports. My API use comes to about $70 a month, and this logger is how I know that.

## The problem

Once you have more than a handful of scripts calling an AI model, the monthly bill tells you *how much* you spent but not *which job* spent it. One badly written prompt in a loop can quietly cost more than everything else put together.

## What it does

- **Wrap once, log everything.** `instrument(client)` wraps an Anthropic client so every `messages.create` and `messages.stream` call is logged automatically. No changes inside each script.
- **Real numbers from the API.** Token counts come from the response's own usage figures, including prompt-cache reads and writes, so cached prompts are costed correctly.
- **Credits the right script.** Calls made through shared helper functions are credited to the script that called the helper, not the helper itself.
- **Groups by job.** A simple mapping turns script names into jobs (clips, recaps, weekly), so you can see what each part of the system costs.
- **Never breaks the pipeline.** If logging fails for any reason, the call still goes through. Cost tracking should never stop real work.
- **Never under-counts.** A model it does not recognise is costed at the dearest rate.

## Example

```python
from anthropic import Anthropic
import cost_logger

client = cost_logger.instrument(Anthropic())
client.messages.create(model="claude-sonnet-4-5", max_tokens=300, messages=[{"role": "user", "content": "Hello"}])

print(cost_logger.daily_line())
```

```
Claude API today: $0.84 (37 calls) | top: clip_ranker $0.41, recap $0.30, weekly_report $0.08 | by job: clips $0.49, recaps $0.30, weekly $0.05
```

For a breakdown by script over the last week:

```
python cost_logger.py 7
```

## How I use it

A scheduled job posts the daily line to a private Discord channel every evening. It has helped me:

- Choose models on evidence. I test cheaper and dearer models side by side on the same task, then compare quality against the logged cost.
- Spot runaway jobs the same day, not at the end of the month.
- Split spend across separate API keys per job type, so each budget can be capped on its own.

## Run the tests

No API key or network needed: the tests use a fake client.

```
python -m unittest -v
```

## Notes

- Prices are list prices per million tokens in the `PRICES` table. Check the current figures on Anthropic's pricing page and update the table when they change.
- The log is plain JSONL (one JSON object per call), so it is easy to load into a spreadsheet or a dashboard.
- Set the `COST_LOG` environment variable to log somewhere other than `logs/api_usage.jsonl`.
