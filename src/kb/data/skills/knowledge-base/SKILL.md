---
name: knowledge-base
description: Read the knowledge base and record durable facts, questions, and proposals.
---

# Knowledge base

Use this skill to read the KB or record facts, observations, gaps, and
proposals. Every session loads this skill and the repository instructions. The
user starts curation. Do not start a batch or edit pages during ordinary work.
When the user asks to curate observations or edit pages, follow the separate
`curate` skill.

## Page model

Follow the `curate` skill for the wiki page model and all page-writing rules.

## Read

Start with a focused `kb recall` query. Read matching curated sections before
using uncurated observations, transcripts, or questions as evidence.
`kb read` accepts a path, locator, exact page title, or alias. Title and alias
matching ignores case and repeated whitespace; an existing path takes
precedence. If there is no exact name match, `kb read` lists up to five
similar names.

`kb read` and `kb recall` show cited footnote definitions and dates on facts
in the displayed text. An open conflict appears as `Disputed: TITLE` under
its target. Keep the current best value on the page; the question holds the
competing claims.

Use `kb links` to follow links and backlinks. Add `--mentions` to find pages
that name the target's title or aliases. Use `kb questions` to find open
questions in an area and `kb evidence` to search observations, transcripts,
and resolved questions. Read a returned locator unchanged.

## Record facts and gaps

Record durable facts that are not already in the KB with `kb observe`. Do not
record secrets, temporary task details, or facts already present.

Before recording a gap, answer it from public sources or the machine when
possible. Record only what requires Alex or an unreachable source, and name
which person or source is needed. Do not record values that change on their
own, such as balances, pay, or prices. Set `--context` to the closest
existing area that contains the question.

Facts go in the KB through `kb observe` or `kb gap`. Use a proposal when an
instruction for agents needs a change in a skill, a governing `AGENTS.md`, or
another file outside the KB:

`kb propose --title T --target TARGET --body TEXT|-`

`--target` accepts a POSIX or Windows absolute path, a `~/` path, or
`REPO:PATH`, where `REPO` is an absolute or `~/` repository root and `PATH`
is relative to it. Targets must be outside the content repository except its
root `AGENTS.md`. Do not edit the target. Proposals wait for Alex's review run
(`kb questions --kind proposal`, then `kb resolve --applied TEXT` or
`kb resolve --answer TEXT --obsolete`).

Re-file any existing gap titled `Proposal: ...` with `kb propose`, then resolve
that gap with `kb resolve --answer TEXT --obsolete`.

## Record conflicts

Use a conflict question when new evidence disagrees with a page. Keep the
current best value on the page and record both claims against the affected
heading. Name the target with a heading slug, not a numbered section.

Use a `sources/` path, an `observations/archived/` locator, or plain text
`Alex, YYYY-MM-DD` for each claim source. A Markdown citation link is not a
valid claim source. Use the archived observation path while its observation is
still pending.

For example:
`kb gap --title "Backup schedule conflict" --body "The sources give different schedules." --context knowledge/fixtures/backups.md --kind conflict --target knowledge/fixtures/backups.md#schedule --claim "Runs Sunday.=sources/vendor-guide.md#1" --claim "Runs Saturday=Alex, 2026-06-15"`.

## Resolve questions

Use `kb resolve QUESTION --answer TEXT --destination ARTICLE#N` when evidence
supports an answer. The destination must use a numbered locator such as
`knowledge/fixtures/backups.md#1`; heading slugs are refused. Use
`--obsolete` instead of `--destination` when the question no longer applies.
These options are mutually exclusive.

Finish an open page batch before running `kb resolve`. During an observation
batch, `kb curate finish` commits the question move with the batch. Outside
a batch, `kb resolve` commits the move itself, and its destination article
must already be committed.

## Commands

- `kb recall QUERY...` — find curated sections that answer a query.
- `kb read LOCATOR...` — read a section, page, title, or alias.
- `kb map [PATH]` — list pages and section locators in an area.
- `kb links ARTICLE [--mentions]` — list page links, backlinks, and optional name mentions.
- `kb questions [--context PATH] [--all] [--limit N]` — list open questions, optionally including resolved ones.
- `kb evidence QUERY... [--kind KIND] [--since DATE] [--until DATE] [--limit N]` — search observations, transcripts, and questions.
- `kb observe --title TITLE --body TEXT` — record and commit one observation.
- `kb gap --title TITLE --body TEXT --context PATH` — record and commit an open question.
- `kb gap --title TITLE --body TEXT --context PATH --kind conflict --target ARTICLE#SLUG --claim TEXT=SOURCE --claim TEXT=SOURCE` — record competing claims against a heading.
- `kb propose --title TITLE --target TARGET --body TEXT|-` — queue a proposal for an external change.
- `kb resolve QUESTION --answer TEXT --destination ARTICLE#N` — answer and resolve a question.
- `kb resolve QUESTION --answer TEXT --obsolete` — resolve a question that no longer applies.
- `kb resolve QUESTION --applied TEXT` — record an applied proposal.
- `kb export DIR [--git-dir BARE] [--root CONTENT] [--commit FULL_SHA] [--force]` — build a publishable Markdown tree. `--force` requires the directory to match the previous export's inventory. Remove a directory with an older marker by hand once before exporting again.
