---
skill_name: social_summary
version: 1.0
tier: gold
trigger: scheduled_weekly | manual
description: >
  Fetch engagement metrics from Facebook, Instagram, and X for all tracked
  posts, generate a formatted weekly summary, and append to Dashboard.md.
---

# Skill: Social Summary

## Purpose
Every week (Sunday), pull engagement data for all recent posts across platforms
and write a concise report to `Social/Social_Summary.md` and `Dashboard.md`.

## MCP Server
`social_mcp_server.py` — tools: `get_post_summary`, `generate_weekly_summary`.

## Trigger
- **Weekly scheduled**: `scheduled_daily.py` — runs Sunday on Windows Task Scheduler
- **Manual**: drop a task file in `Needs_Action/` with `task_type: social_summary`

## Data Sources
| Platform  | API call                              | Metrics returned                    |
|-----------|---------------------------------------|-------------------------------------|
| Facebook  | GET /{post_id}?fields=likes,comments  | likes, comments, shares             |
| Instagram | GET /{media_id}?fields=like_count     | likes, comments                     |
| X         | GET /2/tweets/{id}?tweet.fields=...   | likes, retweets, replies, impressions |

## Workflow

```
Sunday 08:00 (scheduled_daily.py)
    │
    ▼
Read Social/Social_Summary.md
Extract post_ids from "Post Log" table
    │
    ▼
For each (platform, post_id):
    get_post_summary(platform, post_id)
    │
    ▼
Build metrics table
Write to Social/Social_Summary.md
    │
    ▼
Append weekly summary section to Dashboard.md
    │
    ▼
log_action("social_weekly_summary", "success", ...)
```

## Output: Social_Summary.md

```markdown
# Social Media Weekly Summary — Week of February 16, 2026

## Engagement Metrics

### Facebook
| Post ID | Likes | Comments | Shares |
|---------|-------|----------|--------|
| 123_456 | 142   | 23       | 18     |

### Instagram
| Post ID | Likes | Comments |
|---------|-------|----------|
| 789abc  | 504   | 41       |

### X
| Tweet ID | Likes | Retweets | Replies | Impressions |
|----------|-------|----------|---------|-------------|
| 12345678 | 89    | 34       | 12      | 4,201       |
```

## Post ID Tracking

After every successful social post via `SKILL_Social_Post`, the orchestrator
appends a row to the **Post Log** table in `Social/Social_Summary.md`:

```
| 2026-02-18 | facebook  | 123_456  | Q1 results are in!... |
| 2026-02-18 | instagram | 789abc   | Q1 results are in!... |
| 2026-02-18 | x         | 12345678 | Q1 results are in!... |
```

This table is the input for the next weekly summary run.

## Error Handling
- API rate limit hit → log warning, skip platform, continue
- Post ID no longer exists (deleted) → mark as "removed" in table
- Credentials expired → log error with token refresh instructions
- Never raise exceptions that would block the daily scheduler

## Dashboard Integration
`scheduled_daily.py` appends a `## Social Media` section to `Dashboard.md`
with the top-line weekly totals:
```
## Social Media (Week of Feb 16)
- Facebook: 142 likes, 23 comments, 18 shares
- Instagram: 504 likes, 41 comments
- X: 89 likes, 34 retweets, 4,201 impressions
```
