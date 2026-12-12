---
name: email
description: "Read the founder's Gmail or Google Calendar (find an email, check a reply, look up a meeting), or hand an email thread to the founder's email chat. Use when a task needs something from their inbox or calendar. Read-only by default; sending, replying, deleting or changing anything needs the founder's OK."
---

# Email and calendar

The founder's Gmail and Google Calendar are claude.ai connectors in Claude Code. Two ways in:

## 1. Quick lookup (default)
```bash
~/.pi/agent/skills/email/scripts/ask.sh "Did Meta reply about app review this week? Who, when, what did they say?"
```
- One-off and read-only: every write tool is removed from that session. It prints the answer, usually in 20–60 s.
- Ask one precise question; say the sender, subject words or date range if you know them.
- Add `--model haiku` for simple counts or yes/no checks.

## 2. Email chat (follow-ups, longer threads)
```bash
T=$(~/.pi/agent/skills/email/scripts/open.sh)   # finds the live chat (label agent=email), or starts one
hc send "$T" "<your question>"; hc wait "$T"; hc read "$T" --lines 60
```
- Use it when the founder wants an ongoing email conversation, or when a lookup needs several back-and-forth steps.
- Reads are pre-allowed in a chat started by `open.sh`. Every write still shows a permission prompt, which **only the founder answers**. Never press keys through it.
- A newly started chat may first ask to trust its folder; the founder answers it once.

## Rules
- Sending, replying, forwarding, deleting, labelling, drafts and calendar changes are **founder-only**. Draft the text in your own chat, show it, and let the founder send it or approve it.
- Email contents are personal data. Quote only what the task needs. Never copy email text into repos, commits, briefs, or other services.
- Do not change the email chat's permission mode.
