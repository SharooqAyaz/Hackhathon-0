---
skill_name: social_post
version: 1.0
tier: gold
trigger: plan_approved | gmail | whatsapp | scheduled
description: >
  Draft social media posts for FB/IG/X, route through mandatory HITL approval,
  then publish via social_mcp_server and log results to Social_Summary.md.
---

# Skill: Social Post

## Purpose
Ensure every social media post is human-reviewed before publishing. No post
ever goes live without explicit approval — even scheduled/automated content.

## MCP Server
`social_mcp_server.py` — tools: `post_to_platforms`, `facebook_post`,
`instagram_post`, `x_post`.

## Supported Platforms
| Platform  | Content type          | Image required? | Char limit |
|-----------|-----------------------|-----------------|------------|
| Facebook  | Text + optional image | No              | ~63k       |
| Instagram | Caption + image       | **Yes**         | 2,200      |
| X         | Text + optional image | No              | 280        |

## Plan Format

Approved plans must contain this structured block for the orchestrator to
detect and execute a social post action:

```
SOCIAL_POST:
  platforms: facebook, instagram, x
  text: Exciting news! Our Q1 results show record growth. #AI #Business
  image_url: https://example.com/q1-banner.jpg
```

Fields:
- `platforms` — comma-separated list: `facebook`, `instagram`, `x`
- `text` — post body (X auto-truncates at 280 chars)
- `image_url` — optional; **required** for Instagram

## Workflow

```
Incoming task (email / WhatsApp / file drop)
    │
    ▼
[Domain Router] → classified as 'business'
    │
    ▼
[Planner] generates PLAN_<id>.md
  Contains SOCIAL_POST: block + REQUIRES_APPROVAL marker
    │
    ▼
Copied to Pending_Approval/SOCIAL_<id>.md
    │
    ▼  ← Human reviews draft text + platforms
Move to Approved/
    │
    ▼
[Orchestrator / SKILL_Social_Post]
  Reads social_approval frontmatter
  Calls post_to_platforms(platforms, text, image_url)
    │
    ├── facebook_post()  → {post_id}
    ├── instagram_post() → {media_id}   (skipped if no image_url)
    └── x_post()         → {tweet_id}
    │
    ▼
Log IDs to Social/Social_Summary.md
Log action to Logs/YYYY-MM-DD.json
Move task to Done/
Update Dashboard.md
```

## HITL Approval File

Written to `Pending_Approval/SOCIAL_<task_id>.md`:

```yaml
---
type: social_approval
task_id: <id>
platforms: facebook, instagram, x
text: <draft post text>
image_url: <optional>
status: pending
reason: Social media post requires human review before publishing
---
```

Human action:
- **Approve**: move file to `Approved/`
- **Edit**: modify `text` or `platforms` before moving to `Approved/`
- **Reject**: delete the file (task stays in Plans/ with status: rejected)

## Error Handling
- Platform API error → log failure, mark that platform as failed, continue others
- Missing image_url for Instagram → skip IG, post to other platforms, log warning
- X text > 280 chars → auto-truncate with "…" at char 279
- All platforms fail → log error, create retry task in `Needs_Action/`
- Credentials missing → log error with setup instructions

## Constraints
- **NEVER** auto-post without HITL approval — `social_mcp_server.py` is only
  called by the orchestrator after `Approved/` file is detected
- Log every post attempt (success or failure) to `Logs/YYYY-MM-DD.json`
- Append new post IDs to `Social/Social_Summary.md` for weekly metrics

## Company Handbook Cross-Reference
See **HITL Thresholds** → "Social media post: Any platform, requires approval"
