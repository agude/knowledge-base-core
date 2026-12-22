# Evidence

Measurements taken on 2026-10-26 on this machine. They describe the bash
system's use, so they show where it cost round trips, not what agents need.

## Content repository (`~/Knowledge/content`)

| Measure | Value |
|---|---|
| Curated articles | 210 |
| Stale articles (`verified` older than `ttl`) | 121; 98 have no `ttl` (60-day default); 43 were edited in the last 30 days; median 27 days over |
| Open / resolved questions | 44 / 13 |
| Question `source` values | `curator` 50, `session` 7 |
| Pending observations | 56, all top level (no subdirectories) |
| Archived observations | 2,489; 1,433 cited by some article's `sources` |
| Observation `source` values (archived) | `session-transcript` 1,387, `session` 789, untagged 312, `test` 1 |
| Median observation size | explicit 0.8 KB, transcript 3.9 KB |
| Dispositions, explicit observations | incorporated 408, duplicate 53, ephemeral 31, processed 3 |
| Dispositions, transcripts | incorporated 157, duplicate 33, ephemeral 47 |
| Commits / curation commits | about 2,600 / 114 |
| Old transcript observation front matter | `title`, `source`, `created` only; no session ID |

## Command use (Claude Code and Codex transcripts, development sessions excluded)

Script: `notes/scripts/command_usage.py`. Option counts are noisy below
about 5 because some quoted multi-line commands parse imperfectly.

| Command | Calls | Sessions | Main options |
|---|---:|---:|---|
| `search` | 2,208 | 484 | `--limit` 836, `--archive` 55, `--query` 49, `--path` 49, `--max-bytes` 45, `--per-file` 42, `--corpus` 38, `--text-only` 32, `--files` 29, `--topic` 26, `--relax` 14, `--json` 2 |
| `section` | 1,117 | 264 | `--file` 1,261, `--number` 1,016, `--text-only` about 100, `--heading` 91, `--top` 55, `--references` 36 |
| `observe` | 595 | 182 | `--title`, `--body` |
| `toc` | 358 | 171 | `--path` 249, `--depth` 230 |
| `pending` | 238 | 40 | `--count` 50, `--full` 30, `--preview` 30 |
| `lint` | 208 | 30 | `--path` 148, `--batch` 97 |
| `questions` | 105 | 28 | `--path` 78 |
| `archive` | 85 | 28 | `--batch` 55, `--disposition` 54, `--no-commit` 45, `--destination` 35 |
| `sync` | 78 | 40 | |
| `commit` | 63 | 30 | `-m` |
| `batch` | 66 | 24 | `status` 40, `start --files` 22 |
| `status` | 39 | 28 | |
| `stale` | 24 | 17 | `--path` 13, `--sections` 5 |
| `ask` | 17 | 9 | `--context` 11, `--body` 11 |
| `resolve` | 3 | 2 | |

What followed a `search`: another `search` 1,234, `section` 287, `observe`
224, `toc` 112.

## Claude Code transcripts (`~/.claude/projects`, 101 main sessions, 19 days)

| Part | Total | Median per session |
|---|---:|---:|
| Whole files | 422 MB | 1.5 MB |
| User and assistant text | 2.5 MB | 10 KB |
| Tool-call inputs | 8.9 MB | 23 KB |
| Tool results | 44.1 MB (`Read` 28, `Bash` 15) | 164 KB |
| Thinking text | 0.1 MB | 0 |

- Retention: `cleanupPeriodDays` unset (default 30); oldest file 2026-10-07.
- Gzip ratio on raw files: about 0.44.
- Subagent transcripts: 54 files under `<session>/subagents/`.
- Resumed conversations append to the same file under the same session ID:
  20 of 102 files span more than one day; no file contains another
  session's ID; no message uuid appears in two files.
- Not yet checked: what `--fork-session` writes.
- Codex: 944 session files in `~/.codex/sessions`, 1.8 GB, oldest 2026-08-17.

## Hook wiring on this machine

- `~/.claude/settings.json` sends every event to `coat-tree`
  (`~/.local/share/coat-tree/dispatch.sh`), which runs
  `~/.config/coat-tree/hooks.d/<Event>/NNN.*` in order and merges outputs by
  Claude Code's rules.
- Knowledge-base entries: `PreToolUse/010.knowledge` (symlink to the old
  `pretool-allow`); `SessionStart`, `UserPromptSubmit`, `Stop`, `SessionEnd`
  `010.knowledge.sh` (dotfiles shims duplicating the old adapters).
- `KNOWLEDGE_BASE=$HOME/Knowledge` (the old tooling checkout) is exported by
  `~/.dotfiles/shared/sharedrc.d/004.tool_repos.sh`.
- OpenCode and Pi capture through plugins in the dotfiles.

## Transcript schema measurement (2026-10-26)

Script: `notes/scripts/measure_transcript_shapes.py`. Read-only scan; it prints
aggregate counts and does not write transcript content. Counts are a point-in-
time sample; Codex files changed during repeated scans.

### Claude Code

- 108 main files and 60 `subagents/agent-*.jsonl` files; 0 malformed lines.
- Record types: `ai-title` 4,241; `api-request` 9,918; `api-request-blob`
  14,463; `api-request-shape` 179; `assistant` 26,652; `atis-latch` 6,646;
  `attachment` 28,821; `cost-state` 115; `file-history-delta` 505;
  `file-history-snapshot` 882; `last-prompt` 6,757; `mode` 6,642;
  `permission-mode` 6,640; `queue-operation` 816; `relocated` 14; `system`
  2,402; `tools-used` 11; `user` 14,683; `worktree-state` 10.
- Top-level `assistant` records carried 26,652 text messages and 13,060
  `tool_use` blocks. Top-level `user` records carried 14,683 text messages,
  13,059 `tool_result` blocks, 476 `isMeta: true` records, and 2,254
  `isSidechain: true` records. `attachment` records carried 2,908 sidechain
  markers. `api-request-blob` carried 14,453 nested text records, 4,720
  `tool_use` blocks, and 741 `tool_result` blocks; it is not a top-level
  `user` or `assistant` message type.
- `assistant` records had 3,934 `isSidechain: true` markers. No main file had
  a sidechain record; the sidechain records were in the separate subagent
  files.
- Tool names: `Bash` 14,434; `Edit` 2,050; `Read` 1,201; `Write` 624;
  `WebFetch` 332; `WebSearch` 305; `Agent` 72; `Monitor` 69; `Skill` 50;
  `SendMessage` 30; `ToolSearch` 81; `SubagentHandback` 78; `TaskStop` 14;
  `AskUserQuestion` 8; `SendFeedback` 2; `EnterWorktree` 1; `ListAgents` 3;
  `bash` 1.
- 40,859 kept user/assistant messages: every one had a `uuid`; none repeated
  within a file or across files.

### Codex

- 953 rollout files, 1,001 `session_meta` records, and 953 distinct primary
  session IDs; 0 malformed lines. Every file has exactly one `session_meta.id`
  matching its rollout filename, and it is the first metadata record. 48 files
  have a second, distinct `session_meta.id` at the start of the file.
- Record types: `compacted` 233; `event_msg` 162,615;
  `inter_agent_communication_metadata` 1,020; `response_item` 138,586;
  `session_meta` 1,001; `token_usage_record` 34,947; `turn_context` 6,783;
  `world_state` 1,432.
- Item types: `additional_tools` 7; `agent_message` 3,553;
  `agent_reasoning` 58; `compaction` 95; `context_compacted` 12;
  `custom_tool_call` 31,440; `custom_tool_call_output` 31,439;
  `function_call` 1,708; `function_call_output` 1,708; `item_completed`
  98,565; `message` 23,006; `reasoning` 47,994; `task_complete` 6,443;
  `task_started` 6,591; `thread_goal_updated` 40;
  `thread_settings_applied` 5,933; `token_count` 40,143; `turn_aborted` 102;
  `user_message` 2,364.
- Tool names: `exec` 31,440; `send_message` 601; `wait_agent` 500; `wait` 260;
  `followup_task` 131; `spawn_agent` 85; `list_agents` 73; `sleep` 33;
  `request_user_input_async` 17; `interrupt_agent` 8.
- The 1,708 `function_call` items are named collaboration tools: `send_message`
  601; `wait_agent` 500; `wait` 260; `followup_task` 131; `spawn_agent` 85;
  `list_agents` 73; `sleep` 33; `request_user_input_async` 17;
  `interrupt_agent` 8. Shell calls are `custom_tool_call` items named `exec`.
- Injected-context markers in user messages: `AGENTS.md` 1,523 in
  `response_item.message` and 332 in `event_msg.user_message`;
  `<environment_context>` 989 and `<codex_internal_context>` 102 in
  `response_item.message`.
- Subagent threads are separate rollout files. `session_meta.parent_thread_id`
  appeared in 520 files; all 520 IDs matched another primary rollout session.
  `agent_path` appeared in 85 files. `forked_from_id` appeared in 61 files;
  all 61 pointed to a local primary session.
- All 51,698 kept messages had IDs and no ID repeated within a file. 112 IDs
  were shared across files; all were shared across distinct fork-related
  sessions. There were 132 file pairs sharing IDs: 85 had a leading shared
  prefix in both files, and 47 had it in one file. For those 47 pairs, the
  non-prefix owner had the earlier first-message timestamp, so harvest order
  assigns ownership before the fork skips its leading copy.

### Codex session identity choice

Choose the unique first `session_meta.id` that matches the file's rollout
filename as its session ID. This produces one unique primary ID for each of the
953 rollout files; additional leading metadata IDs are not the file's session
identity. This resolves the one-file/one-session state rule. Shared message
IDs occur only across fork-related primary sessions, and first-message
timestamp ordering gives the non-prefix owner first access in the 47 pairs
where only one file begins with the shared messages.

## Harvest on real data (2026-10-27)

All runs used copied Claude Code and Codex transcript roots and a scratch
content clone whose only remote was a scratch bare repository. The real
content repository remained at its recorded `main` status (`ahead 20`) and
HEAD `3315cdf8b4a94711813a9647cb79a9b806b2e8f5`. The scratch clone ended
four commits ahead of its scratch origin and was not pushed.

### Inventory and accounting

- Source files scanned: 1,146; scan failures: 0.
- At the initial `--status` sample, ready/waiting sessions were Claude Code
  79/1 and Codex 21/8. At final accounting, 2 additional Codex sessions had
  become ready: Claude Code 79/1 and Codex 23/6.
- Final eligible and harvested sessions: 102 (Claude Code 79, Codex 23).
  Observations: 103 (Claude Code 80, Codex 23), because one Claude session
  produced a continuation part 2. Total messages: 9,759 (Claude Code 8,850;
  Codex 909).
- Ready subagents: Claude Code 39, Codex 9. Eligible source forks sharing
  message IDs: 0; observations with `forked_from`: 0.
- Median observation size: 17,118 bytes; largest: 1,457,527 bytes.
  Median message count: 32; largest: 1,657.
- Redacted lines: 9 total — AWS Access Key 1, GitHub Token 1, Hex High
  Entropy String 1, Secret Keyword 4, Slack Token 1, Stripe Access Key 1.
- Skipped sessions: 0. Malformed source lines: 0. Duplicate source IDs: 0.
  Eligible messages unaccounted for: 0; duplicate harvested messages: 0;
  messages with content mismatches: 0; secret findings outside redactions: 0.

The independent backward audit found 14 eligible messages not yet
accounted for after an idle session crossed the 60-minute threshold during
the run. A catch-up run harvested 2 newly ready sessions (22 messages); the
final no-op run and final audit then reported zero unaccounted messages.
No eligible fork example or one-message observation existed in this data.

### Run times

| Run | Result | Elapsed |
|---|---|---:|
| Initial `--dry-run` | 50 planned sessions, 3,551 messages | 38.32 s |
| Initial `--status` | 100 ready, 9 waiting | 25.37 s |
| Harvest 1 | 50 sessions, 3,551 messages | 38.23 s |
| Harvest 2 | 50 sessions, 6,167 messages | 63.82 s |
| Harvest 3 | 0 sessions | 25.52 s |
| Continuation part 2 | 1 session, 19 messages | 25.77 s |
| Idempotence run | 0 sessions | 25.56 s |
| Catch-up after inventory audit | 2 sessions, 22 messages | 25.41 s |
| Final idempotence run | 0 sessions | 25.24 s |

## Fresh validation after the harvest fixes (2026-10-27)

Tested repository revision: `ed5a02d1cfd590ff86b5735a0df150cd5869cede`.
The run used a new `/tmp` scratch tree with fresh copies of both transcript
roots, preserved mtimes, a new bare content origin, and a fresh working clone.
The working clone's only remote was the scratch bare repository. The cutoff
was `2026-10-20T22:23:03Z`. The real content repository started at
`39763a314342b72f855beb06d6b0c2414406f47e` with status `main [ahead 24]`;
both values were unchanged at the end. The scratch clone finished clean and
three commits ahead of its scratch origin; it was not pushed.

No previous continuation session and split boundary were present in the
current notes. A qualifying session from the fresh Claude copy was selected,
split into 18 and 19 eligible messages, then restored with its original mtime.
The verification confirmed adjacent parts with no overlapping messages.

An initial scratch harvest attempt failed before creating a commit because
the fresh clone had no Git author identity. Its `HEAD` and working tree still
matched the starting state. That clone was discarded, a new working clone was
made from the same scratch bare origin, and a scratch-local identity was set.
The full dry-run, status, harvest, continuation, and idempotence sequence was
then repeated successfully.

### Inventory and accounting

- Source files scanned: 1,152; scan failures: 0.
- Initial `--status`: 92 ready and 5 waiting. Final independent accounting
  found the same total, with Claude Code 63 ready/1 waiting and Codex 29
  ready/4 waiting; no sessions crossed the idle threshold during the run.
- Eligible and harvested sessions: 92 (Claude Code 63, Codex 29).
  Observations: 93 (Claude Code 64, Codex 29), including one continuation
  part 2. Total messages: 10,039 (Claude Code 8,276; Codex 1,763).
- Ready subagents: Claude Code 24, Codex 12. Eligible source forks sharing
  message IDs: 0; observations with `forked_from`: 0. The source scan found
  112 shared message IDs overall, none in eligible fork sessions.
- Parts: 92 part 1 observations and one part 2 observation.
- Median observation size: 24,305 bytes; largest: 1,457,527 bytes.
  Median message count: 32; largest: 1,657.
- Redacted lines: 10 total — AWS Access Key 1, GitHub Token 1, Hex High
  Entropy String 1, Secret Keyword 5, Slack Token 1, Stripe Access Key 1.
- Skipped sessions: 0. Malformed source lines: 0. Duplicate source IDs: 0.
  Eligible messages unaccounted for: 0; duplicate harvested messages: 0;
  message content mismatches: 0; secret findings outside redactions: 0.
- Observation fields and H2 counts matched for all 93 observations. Six
  `kb read` examples covering every kind present passed 12 locator checks.
  No eligible fork example or one-message observation existed in this data;
  fixture coverage remains the evidence for those kinds.

### Run times

| Run | Result | Elapsed |
|---|---|---:|
| Initial dry-run, before scratch clone reset | 50 sessions, 7,225 messages | 70.25 s |
| Initial status, before scratch clone reset | 92 ready, 5 waiting | 28.70 s |
| Initial harvest attempt, discarded after author identity failure | No commit; scratch `HEAD` and tree unchanged | 66.29 s |
| Retry dry-run | 50 sessions, 7,225 messages | 63.55 s |
| Retry status | 92 ready, 5 waiting | 25.63 s |
| Harvest 1 | 50 sessions, 7,225 messages | 64.31 s |
| Harvest 2 | 42 sessions, 2,795 messages | 48.66 s |
| Backlog drain | 0 sessions | 27.02 s |
| Continuation part 2 | 1 session, 19 messages | 26.21 s |
| Idempotence | 0 sessions | 25.99 s |

### Recovered acceptance results (2026-10-27)

The results below were recovered from a scratch copy of the Codex session
that performed this validation. They document the existing run at
`ed5a02d`; no new harvest was run during the evidence review. The source is
`~/.codex/sessions/2026/10/27/rollout-2026-10-27T14-54-04-01a17f5b-2dc3-7523-bb1c-b703376b9299.jsonl`.
The table identifies the original tool-result timestamps and call IDs so
the claims can be traced without retaining transcript content here.

| Check | Recorded result | Tool-result time (UTC) and call ID |
|---|---|---|
| Copied mtimes | Three samples matched: Claude main, Claude subagent, and Codex rollout. | `22:23:12.493`, `call_530c08bd9ad64d9ea9f3da14b4a2549f` |
| Continuation cut | 37 eligible messages split into 18 and 19 at the IDs recorded below; copied and truncated files retained the original mtime. | `22:23:49.155`, `call_fb0a82c1f791433da099a7e3eb3dd3b9`; `22:23:54.329`, `call_2becf8a0fd8d4bf4876cf02708a1df4f` |
| Retry dry-run Git state | Before/after comparisons passed for working-tree status, `HEAD`, every ref including remote-tracking refs, and `kb-tmp/`. Exit 0; `dry_run_state_unchanged=yes`. | `22:29:04.117`, `call_cb22673fc03342f4be501f06d393f874` |
| Retry status Git state | Before/after comparisons passed for working-tree status, `HEAD`, the index tree, and every local branch. Exit 0; `status_git_state_unchanged=yes`. | `22:29:36.832`, `call_221427a432154ba6bd6fa81868e2b54d` |
| Dry-run versus harvest 1 | All 50 app/session/part identities and per-session message counts matched the first commit; 7,225 messages total. | `22:30:49.350`, `call_b661491d4c2c4646a5ee6a8f49981419` |
| Harvest commits and selection | Exactly three commits, changing 50, 42, and 1 observation paths, with the required subjects. The first dry-run list was oldest first by start timestamp and session ID; the first backlog commit contained the oldest 50 sessions and the second contained the remaining 42. | `22:38:25.524`, `call_47c7f6d073d247379fca61533425276b` |
| Continuation | Both parts committed; 18 and 19 H2 sections, adjacent boundary messages, zero overlap. | `22:33:22.368`, `call_a4d3c2a4794043698c2e91ebfe6564b4` |
| Independent accounting, structure, and secrets | `account_exit=0`: 10,039 source messages accounted for, zero mismatches, duplicates, or secret findings outside redactions. The audit checked every H2 body for text outside fences and unclosed fences, accepted closers only when at least as long as their opener, and checked H2 counts against source messages. | `22:35:38.410`, `call_bc584f435911408086ec213927d3a802` |
| Read locators | Six examples and 12 locators matched their source sections. | `22:36:10.765`, `call_6d44630fcb44470dbe719eb8b136c015` |
| Real repository and cleanup | Final `HEAD` and status comparisons passed. The command deleted the exact scratch tree and checked its absence before printing `real_content_unchanged=yes scratch_removed=yes`. | `22:41:18.688`, `call_b438150b60b344b8bb74422443aad70c` |

The successful retry sequence's dry-run, status, two harvest batches,
backlog no-op, continuation, and final idempotence run all exited 0. The
Git-identity failure described above belongs to the discarded attempt.
The two no-op runs retained their preceding `HEAD`; no session was skipped.

The three scratch harvest commits were:

| Commit | Subject |
|---|---|
| `1dc66c5617d6f1b8a3fa71e13ba5731ced7adbef` | `Observe: 50 session transcript(s)` |
| `3174031e1b031d7f46c933aa69698c1656ef1b32` | `Observe: 42 session transcript(s)` |
| `3651024498d462c70a0aaada6449a2e50e24d668` | `Observe: 1 session transcript(s)` |

These commits existed only in the deleted scratch clone. Their identities,
subjects, exit statuses, and no-op `HEAD` comparisons are preserved in the
source session's tool results from `22:30:47.188` through `22:33:53.791`.

The continuation cut is reproducible while the source session remains
available and eligible:

- App: `claude-code`.
- Session: `253e45b4-0033-49a8-ad51-5c162e6caee3`.
- Last message in part 1: `d179f906-16c3-4655-9a2b-4e10cbb81cd7`.
- First message in part 2: `e23da9a1-f356-42df-bfb3-3b07ae4189ac`.
- Prefix: 220 complete lines from the 370-line copied file, under cutoff
  `2026-10-20T22:23:03Z`. Future runs must recheck readiness and eligible
  message counts before reusing this cut.

The deleted validation tree was `/tmp/kb-phase1-validation.GDk2J3`. The
cleanup command removed that entire tree, including both transcript roots,
`full.jsonl`, the bare origin, working clone, and generated observations.
This records direct cleanup evidence rather than inferring cleanup from a
search for particular filenames.

### Review closeout and remaining validation

The review ran `just check` against `ed5a02d` on Linux with Python 3.15.0:
lint and strict type checking passed; 846 tests passed, 5 compatibility
tests skipped, and branch coverage was 100%. Tool caches and coverage
output used writable `/tmp` paths. Zizmor ran in offline mode; its online
audits were not exercised.

The Windows CI job has not run; its first native run remains outstanding.
The default-config and backslash filesystem tests have Windows branches,
but those branches have not executed. Symlink and shell-hook support on
the Windows runner also remains unverified. Record the tested revision and
actual Windows results before closing those platform criteria.

## Evidence access baseline (2026-10-27)

Tested code revision: `ed5a02d1cfd590ff86b5735a0df150cd5869cede`.
The read-only baseline used a scratch copy of content revision
`95838f8ebac66a56c621f8ce7001ca6fd6fb8135`. The copy began clean and remained
unchanged. `KB_CONTENT` was unset; a scratch config selected the copy, both
transcript roots were empty, and `harvest_since` was absent. No real content
was written.

The shared Markdown model found 61 pending and 1,102 archived ordinary
observations, 1,435 harvested transcripts, and 44 open plus 13 resolved
questions. All 57 question contexts use `knowledge/`; one target is missing.
No harvested transcript meets the addressable-message contract, so message
locators still have fixture-only coverage.

Each recall command had one warm-up and three timed runs. The medians below
exclude the warm-up; peak RSS is the maximum across the three timed runs.

| Command case | Median elapsed | Maximum peak RSS |
|---|---:|---:|
| Curated hit | 2.06 s | 34,076 KiB |
| No match | 15.03 s | 146,504 KiB |

These values are the baseline for the phase 2 final performance comparison.

The first unfiltered `kb evidence` implementation measurement used the same
scratch snapshot, one warm-up, and three timed runs. Its median was 13.85 s
with 146,644 KiB maximum peak RSS, within the 20 s and 200 MiB gates. The
command output was redirected; it did not change the content or Git state.

## Evidence access closeout (2026-10-27)

The phase 2 implementation was tested at `35a084ef5e1e9417d57ecefc833a24c96c5bcd1e`;
the documentation closeout commit is `4709002`.
All closeout commands used a private scratch copy at content revision
`95838f8ebac66a56c621f8ce7001ca6fd6fb8135`, with `KB_CONTENT` unset, a
scratch config, empty Claude and Codex transcript roots, and no
`harvest_since`. The real content repository and scratch copy both remained
at that revision with clean Git state. No real content was written and no
harvest was run.

The inventory remained 61 pending and 1,102 archived ordinary observations,
1,435 harvested transcripts, and 44 open plus 13 resolved questions. All 57
question contexts use `knowledge/`; one target is deleted. No real transcript
has addressable message metadata, so message locators remain fixture-only.

Each performance case had one warm-up and three timed runs. Medians exclude
the warm-up; peak RSS is the maximum of the three timed runs.

| Command case | Median elapsed | Maximum peak RSS | Gate |
|---|---:|---:|---|
| `kb questions` | 0.13 s | 28,444 KiB | Pass: <= 2 s and <= 200 MiB |
| Unfiltered `kb evidence` | 13.91 s | 146,652 KiB | Pass: <= 20 s and <= 200 MiB |
| Curated-hit `kb recall` | 2.50 s | 34,264 KiB | Pass: <= 5 s and baseline allowance |
| No-match `kb recall` | 14.68 s | 146,688 KiB | Pass: <= 20 s and baseline allowance |

Recall baseline medians were 2.06 s for curated hits and 15.03 s for no
matches. The final medians satisfy the plan's `baseline * 1.10 + 1 s` limits
(3.27 s and 17.54 s). The no-match path still exceeds the separate desired
latency of 5 s; that follow-up remains open.

The closeout also passed a deleted-article context filter, a scoped question
listing, transcript kind/date filters, open-question kind filtering, and
legacy transcript searches. Baseline and final recall each returned five
archived-observation rows for three identical query/store pools. All three
file orders were identical: 15 rows compared and zero changed positions.
This confirms no ordering change for an unchanged archived-observation pool.
The intended evidence changes are filter-dependent corpus ranking and the
addition of matching open questions to curated-hit recall; curated section
ranking remains unchanged.

`just eval` passed at step 2: the question set had 8/8 answerable results in
the top three and 2/2 unanswerable results; the original retrieval set had
32/32 expected locators in the top three, 4/4 unanswerable results, and
10/10 `requires_all` results.

`just check` passed with 958 tests, 6 skipped, and 98.59% total coverage;
lint, formatting, actionlint, offline zizmor, and strict mypy passed. The
default uv, Ruff, and `just` runtime cache paths were read-only, so checks
used scratch cache and runtime directories. The first package-check attempt
could not resolve PyPI from the sandbox. The required
`just build package-check` then passed with network access: it built the
wheel, installed it into a clean environment, and verified version `0.1.0`.

The first native Windows CI run remains outstanding. Harvesting remains
disabled and installed host allow rules were not changed. Guided curation,
article verification, and question resolution remain phase 3 work.

## Curation primitives baseline (2026-10-27)

Tested code revision: `22d95f9ea907f5ce51648fa10859270d9ee386ff`.
The private scratch clone used content revision
`0c34b26f71c8930aa9dd2becf61b431f98d55ff6`. The old `scripts/lint` checked
all 210 articles and exited 0 with no errors or warnings:

| Check | Errors | Warnings |
|---|---:|---:|
| Front matter | 0 | — |
| Headings and fences | 0 | — |
| Section metadata | 0 | — |
| Source references | 0 | — |
| Local Markdown links | 0 | — |
| Long H2 sections | — | 0 |
| Duplicate H2 headings | — | 0 |

The inventory used the shared Markdown model and the old `stale --count`:

| Measure | Result |
|---|---:|
| Articles | 210 |
| Articles without `ttl` | 100 |
| Articles with invalid `ttl` | 0 |
| Stale articles | 124 |
| Articles with `conflict: unresolved` | 4 |
| Articles with section-level `verified` | 61 |
| Section-level `verified` overrides | 119 |
| Open questions | 44 |
| Open questions already containing `## Resolution` | 0 |

Reference fragment shapes were:

| Reference kind | No fragment | kb fragment | Exact H2/H3 | ASCII slug | Other | Total |
|---|---:|---:|---:|---:|---:|---:|
| `sources` entries | 1,916 | 0 | 0 | 0 | 3 | 1,919 |
| Local Markdown links | 129 | 0 | 0 | 80 | 0 | 209 |

The verification refusal for section-level `verified` metadata affects 61 of
210 articles (29%). Even if all 61 were stale, they would be fewer than half
of the 124 stale articles, so the refusal does not block most article
verification. Continue with lint and the front-matter editor, then implement
`kb verify`.

Before the baseline commit, `just check` passed on Linux with Python 3.15.0:
967 tests passed, 6 were skipped, and branch coverage was 98.56%. Ruff,
formatting, actionlint, offline zizmor, and strict mypy passed.

The scratch tree's file hashes and Git state were unchanged after the runs;
the clone was removed. The live content repository advanced from the baseline
revision to `2298c0e4f7dcb923455d4b861db46042e9211f56` in one
observations-only commit during the measurement. The run did not write to the
live repository.

## Curation lint structure and metadata (2026-10-27)

The step 2 comparison used the repository's `tests/fixtures/content` tree.
Fixture front matter was given valid `updated` dates where that was not the
case under test; the CRLF fixture remained CRLF. No real knowledge content
was read or written for this comparison.

The old `scripts/lint knowledge/rules` exited 1 with 22 errors and 2 warnings
across 24 files. `kb lint knowledge/rules` reported 29 errors and 2 warnings
across the same files. Both found the duplicate H1, unclosed fence, missing
H1, long and duplicate H2, effective-date ordering, supersedes locator and
cycle errors, and the core metadata placement and syntax problems. The new
fixture test asserts every finding and its output order.

Accepted differences:

- The old script treats CRLF front matter delimiters as missing and reported
  three missing-field errors for that fixture. The shared model recognizes
  CRLF, so the new linter reports it cleanly.
- The old script uses the H1 as a fallback title when front matter has no
  `title`. The new contract requires the front-matter field, so it reports
  the missing title in the no-front-matter and unclosed-front-matter cases.
- The old front-matter check validates date shape only and does not validate
  article `ttl`. The new linter checks actual calendar dates and validates
  article TTLs against the named values and `MAX_TTL_DAYS`.
- The old section TTL parser accepts zero as a nonnegative number. The new
  contract requires a positive integer within `MAX_TTL_DAYS`, so `ttl=0` is
  an error.
- For duplicate section fields, the old shell checker validates the last
  value. The shared model's existing retrieval behavior keeps the first
  value; lint preserves that behavior, reports the conflict, and validates
  the first value.
- The old shell checker accepts both `key=value` and `key: value` section
  fields, while the shared Python model reads only the documented
  `key=value` syntax. A synthetic `ttl: people` comment passed old lint and
  produces a malformed-field error in the new linter. This follows the
  specified comment syntax and keeps retrieval behavior unchanged.
- The old shell checker ignores text after a metadata comment's closing
  marker. The model retains that span and the new linter reports the trailing
  text.
- Finding locations and formatting follow the new path/line contract. The
  old script reports some front-matter errors at line 1 and section metadata
  errors at section locators, and combines several metadata errors into one
  message.

The colon-syntax comparison ran both commands against the same disposable
fixture copy: old lint exited 0; `kb lint` reported one malformed field. The
copy was removed. The old and new linter also both ignore an H1 inside the
unclosed fence; the new linter points to the fence's opening line, while the
old script points to end of file.

`just check` passed on Linux with Python 3.15.0: lint, formatting,
actionlint, offline zizmor, and strict mypy passed; 998 tests passed, 6 were
skipped, and total coverage was 97.60%. Tool caches and coverage output used
scratch paths under `/tmp`.

## Curation lint references (2026-10-27)

The old `scripts/lint` and `kb lint` both checked the fixture knowledge tree
without reporting a missing source or Markdown-link target or fragment. The
step 3 tests also cover valid and missing front-matter and section sources,
archived observations, `sources/` articles, relative links, repository
escapes, external URLs, `mailto:`, absolute paths, kb locators, exact H2/H3
headings, ASCII slugs, and headings inside code fences.

One accepted anchor difference is covered directly. The old script's anchor
scanner accepts ATX headings at levels 1 through 6. The plan's fragment
contract accepts kb locators and exact or slug H2/H3 headings, so the new
linter rejects a link to an H1 or H4 slug. On a disposable fixture, old lint
passed links to both levels; `kb lint` reported both missing anchors. The
fixture was removed.

`just check` passed on Linux with Python 3.15.0: lint, formatting,
actionlint, offline zizmor, and strict mypy passed; 1,004 tests passed, 6
were skipped, and total coverage was 96.99%. Tool caches and coverage output
used scratch paths under `/tmp`.

## Front-matter editor (2026-10-27)

The pure model editor replaces a unique scalar field line or inserts one after a unique scalar field or before the closing delimiter. It uses the parser's line spans, refuses missing or unclosed front matter, duplicate fields, block-list targets and anchors, invalid names, and multiline values. Insertions follow the surrounding LF or CRLF convention. Replacement values are quoted and escaped when needed, and every edit is reparsed to confirm the requested value.

Tests assert that replacement changes only its target line, insertion adds one line, other quoted fields and body bytes remain unchanged, CRLF is preserved, and ambiguous or unsafe edits fail. `just check` passed on Linux with Python 3.15.0: lint, formatting, actionlint, offline zizmor, and strict mypy passed; 1,017 tests passed, 6 were skipped, and total coverage was 96.67%. Tool caches and coverage output used scratch paths under `/tmp`.

## Explicit article verification (2026-10-27)

`kb verify` resolves a whole Markdown article under `knowledge/`, reads it under the shared kernel and legacy locks, and builds the verified date and optional TTL edit in memory. It runs structural, metadata, and local-reference lint against the proposed document with `--require-ttl`; unresolved conflicts and section-level verified dates are explicit refusals. The command scans the final TTL, then atomically replaces the article from `.git/kb-tmp`. It preserves UTF-8 bytes outside the edited lines, including CRLF and a leading BOM, and skips replacement when date and TTL already match. It does not stage or commit, and a unit test forbids Git subprocess calls.

Fixture tests cover replacing and inserting both fields, named and numeric TTLs, repaired invalid values, missing TTL without an override, paths and fragments, ambiguous names, lint and reference failures, unsafe front matter, conflicts, local verification overrides, CRLF, same-day mtime stability, read and recall freshness, both locks, lock wait parsing, and cleanup after failure or interruption. `just test-compat` passed all 7 tests; the old `stale` and `lint` scripts accepted an article written by `kb verify`. `just check` passed on Linux with Python 3.15.0: lint, formatting, actionlint, offline zizmor, and strict mypy passed; 1,051 tests passed, 7 were skipped, and total coverage was 95.54%. Tool caches and coverage output used scratch paths under `/tmp`.

## Question resolution (2026-10-27)

`kb resolve` validates one `questions/open/` file, an existing `knowledge/` locator for answered outcomes, and exactly one outcome. It writes a byte-preserving resolved copy with resolution metadata and the answer section, then removes the open file while holding the shared writer locks. The command scans the destination and answer for possible secrets, does not stage or commit, and rolls back the publication if removing the open file fails. The renderer preserves original line endings and a leading UTF-8 BOM.

The end-to-end and unit tests cover exact answered and obsolete output, old questions without attribution fields, `kb gap` output, Unicode and stdin, quoted titles, canonical numbered fragments, missing and ambiguous destinations, missing fragments, `sources/` refusal, outcome and source refusals, secret locations, resolved-copy conflicts, questions/evidence/recall behavior, and rollback after publication under both an I/O error and interruption. `just test-compat` passed all 9 tests; the old questions reader accepted a new resolution, and `kb questions --all` listed an old-script resolution. `just check` passed on Linux with Python 3.15.0: lint, formatting, actionlint, offline zizmor, strict mypy, and 1,068 tests passed; 9 were skipped; total coverage was 93.16%. Tool caches and coverage output used scratch paths under `/tmp`.

## Phase 3 documentation and closeout (2026-10-27)

Validated code revision: `3d3cfb7 Add question resolution command`. The real-data copy came from content revision `62a2bf69f8076bceabda5490a70f9a3e3b607624`; it excluded the live `.git` directory and received its own scratch Git metadata. The live content worktree remained clean at the same revision. The scratch copy was removed after validation.

The old `scripts/lint` exited 0 on all 210 articles with 0 errors and 0 warnings, matching the per-check baseline from step 1. `kb lint` checked the same 210 articles and reported 2 errors and 0 warnings:

| Check | Old errors | Old warnings | `kb lint` errors | `kb lint` warnings |
|---|---:|---:|---:|---:|
| Front matter | 0 | — | 0 | — |
| Headings and fences | 0 | — | 0 | — |
| Section metadata | 0 | — | 0 | — |
| Source references | 0 | — | 2 | — |
| Local Markdown links | 0 | — | 0 | — |
| Long H2 sections | — | 0 | — | 0 |
| Duplicate H2 headings | — | 0 | — | 0 |

Both new errors are missing targets from `sources` entries whose targets do not end in `.md`. The old shell linter ignores those entries because it checks only `.md` and `.md#...` source values; the new contract checks every `sources` entry. The remaining checks match the step 1 counts. No content was changed.

Three timed `kb lint` runs took 0.41, 0.35, and 0.37 seconds; the median was 0.37 seconds. Peak RSS was 27,592 KiB. Both results meet the plan limits of 5 seconds and 200 MiB. `kb verify` and `kb resolve` each succeeded on the disposable copy; the copy was then deleted.

`just eval` exited 0 and met acceptance on both fixture sets. `just build package-check` passed; the clean environment installed the 0.1.0 wheel and confirmed its version. The existing `dist/` directory was restored after the check. Native Windows validation remains unrun. The guided curation run, dispositions and archiving, finishing commit and sync, content pre-commit hook, and one-time `ttl` assignment pass remain outstanding. Installed host allow rules and the separate no-match recall latency follow-up also remain open.

`just check` passed on Linux with Python 3.15.0: lint, formatting, actionlint, offline zizmor, and strict mypy passed; 1,068 tests passed, 9 were skipped, and total coverage was 93.16%. Tool caches and coverage output used scratch paths under `/tmp`.

## Curation lint link syntax and anchor case (2026-10-27)

Base revision: `611dbdf Document curation checks and closeout`. This change
corrects three reference-check defects found after closeout.

- Link targets now follow Markdown syntax. A new `kb/links.py` reads inline
  targets with balanced parentheses, angle-bracket targets, titles, escaped
  punctuation, and nested link text. It also resolves full, collapsed, and
  shortcut reference-style links against their `[label]: target`
  definitions. The first definition wins, labels ignore case and collapse
  whitespace, and a definition may follow its use.
- Slug anchors match the old lint's rule. The old `heading_slug` comparison
  lowercases ASCII letters in the fragment, then requires the result to
  equal the heading slug. `kb lint` now does the same, so
  `#EXACT-HEADING` resolves to `## Exact Heading!`. Before this change, the
  linter slugged both sides and accepted fragments such as
  `#exact-heading!!!`, which the old lint rejects.
- An unclosed or malformed section-metadata comment no longer hides later
  section metadata. The model inspects each later opener independently, as
  retrieval did before metadata diagnostics existed, and keeps the
  diagnostics for the malformed comment.

Accepted differences from the old `scripts/lint`:

- The old script ends a link target at the first `)`, so
  `[x](guide(v2).md)` reported the missing target `guide(v2`. `kb lint`
  resolves the full target.
- The old script does not check reference-style links. `kb lint` reports a
  missing target or anchor in a reference definition at the line that uses
  it.

A disposable fixture confirmed each difference. Old lint and the step 3
`kb lint` reported the truncated target. The corrected `kb lint` accepted the
target with parentheses and the uppercase slug, and it reported the missing
reference-style target. The fixture was removed.

Real-data validation used a copy of content revision
`b9ddbb6d6942597fc6f08217faa4471b5e8248d9`. The copy excluded the live
`.git` directory and received its own scratch Git metadata. Old lint exited
0 with 0 errors and 0 warnings in 210 files. `kb lint` reported 2 errors and
0 warnings in 210 files. Both errors are the non-`.md` `sources` targets
recorded at closeout, so every per-check count matches the closeout table.
The old pattern and the new parser each found 292 local Markdown links in the
copy. No link target contains parentheses, and no fragment contains uppercase
letters. Three timed runs took
0.44, 0.41, and 0.45 seconds (median 0.44 seconds), with a peak RSS of
27,548 KiB. The copy was deleted, and the live content worktree remained
clean at the same revision.

## Local curation batches closeout (2026-10-28)

Implementation commits: `4178ab6` added pure batch state and transitions;
`7827f93` added local start and status; `e7285f7` added next-item context;
`2b01785` added outcomes and archive recovery; and `a71d3a3` added defer and
drop outcomes. Step 6 extends compatibility coverage, documents the command
contracts, and reuses one parsed curated snapshot to rank all selected titles
for the related-stale report. A unit test confirms that batched locator
results match independent recall queries, including their order.

`just test-compat` passed all 10 tests. The old reader omitted a new archive
from pending, found it through archive search, and accepted an article citing
it. The new readers accepted both a legacy archive with no metadata and one
with `disposition: processed`; recall found the latter. The compatibility
test ran against isolated fixtures and did not write to `~/Knowledge`.

The synthetic scale repository contained 1,200 pending observations and
2,100 articles. Observation payloads totaled 352,369 bytes; article payloads
totaled 351,300 bytes; the largest observation was 234,775 bytes. `start`
selected all 1,200 observations and reported 1,200 related stale articles.
The whole start took 6.21 seconds, including 5.86 seconds for related-stale
ranking. Peak RSS was 37,700 KiB (36.8 MiB). `status` took 0.28 seconds and
used 28,336 KiB (27.2 MiB). The scratch repository was removed. A first
implementation reparsed the curated corpus for each selected title and did
not finish in several minutes; the batch helper now shares candidate parsing
while preserving per-query ranking results.

`just eval` exited 0. Both fixture sets met acceptance: retrieval-question-v1
scored 8/8 answerable and 2/2 unanswerable; retrieval-v1 scored 32/32
answerable, 4/4 no-curated-result, and 10/10 `requires_all`. No evaluation
case changed.

`just build package-check` did not complete in this sandbox. The build stage
produced both the 0.1.0 wheel and source distribution, but the clean-environment
dependency install did not complete. The default uv cache is read-only here
and network access is unavailable; attempts with a scratch cache encountered
cache/installer path errors before the installed-wheel smoke test. The
preexisting `dist/` directory was restored. Run this recipe in an environment
with a writable uv cache and registry access before treating the package check
as passed.

`just check` passed on Linux with Python 3.15.0: ruff, formatting, actionlint,
offline zizmor, and strict mypy passed; 1,256 tests passed, 10 were skipped,
and total branch coverage was 90.10%. Native Windows validation remains
unrun. Phase 3 still needs synchronized start, the finishing commit and push,
the content pre-commit hook, and the one-time real-content TTL pass. No batch
was published or rolled out.

## Publication and synchronization closeout (2026-10-28)

Implementation commits: `f8c637e` checked the carried workflow criteria;
`a258cc1` extracted the shared remote steps into `kb/remote.py`; `0393745`
added the synchronized start and manifest schema version 2; `b96017d` added
publication validation and `kb hook pre-commit`; `e1207d6` added
`kb curate finish`; `b274957` added the two-clone cycle and old-hook
compatibility tests. The documentation commit follows the tests.

`just build package-check` passed with the default uv cache and registry access.
The clean-environment install reported version 0.1.0, and the preexisting `dist/`
directory was restored.

`just check` passed on Linux with Python 3.15.0: lint, formatting, actionlint,
offline zizmor, and strict mypy passed. 1,386 tests passed, 11 were skipped (the
compatibility tests run under `just test-compat`), and total branch coverage was
91.36%.

`just test-compat` passed all 11 tests against `~/Knowledge`. The finish test
commits through the old pre-commit hook. The old `lint` accepts the article, and
the old `section` reads its first section. Each test used an isolated fixture.

`just eval` exited 0. Both fixture sets met acceptance, and no evaluation case
changed.

Real-content check. A scratch copy received its own Git metadata and a scratch
bare origin. The live repository was not written, and no real text is retained:

| Measure | Result |
|---|---:|
| Articles in the copy | 210 |
| Tracked files in the copy | 2,946 |
| Validation with no changes: blocking findings | 0 |
| Validation with no changes: preexisting findings | 2 (missing non-`.md` source references) |
| Validation time | 0.29 s |
| `kb lint` over the copy | 2 errors, 0 warnings in 210 files |
| One synthetic finish in the copy | published; origin matched local; 0.65 s; 37,876 KiB peak RSS |

The copy was removed after the run.

Synthetic repository: 2,100 articles, 1,200 pending observations, 3,301 tracked
files, and a bare origin. The repository was removed after the run.

| Operation | Elapsed | Peak RSS |
|---|---:|---:|
| `curate start`, one observation selected, synchronized | 3.72 s | 41,772 KiB |
| `curate finish`, topology change (one article deleted), pushed | 0.85 s | 39,780 KiB |
| `kb hook pre-commit`, direct run, topology change | 0.66 s | 33,728 KiB |
| `git commit` through the installed hook, one stamped article | 0.66 s | 33,916 KiB (git process) |

Deviations and open items:

- Native Windows validation remains unrun. The finish and hook end-to-end tests
  skip there because the installed hook is a POSIX shell script; the unit tests
  run in process.
- The sync unit tests that scripted `sync._git` for the moved helpers now patch
  `remote._git`. Their assertions are unchanged.
- `curate status` reads local Git refs for settled batches. It still runs without
  Git metadata and never contacts origin.
- A dropped member's input joins the publication set only when the file was
  deleted. A changed input refuses finish.
- Installing the hook (phase 4), adoption (phase 5), and the one-time real TTL
  pass remain. The 2026-10-27 baseline found 100 articles without `ttl`; this
  closeout did not re-measure it.
- The no-match recall latency follow-up is unchanged.

## Host conventions for setup and diagnosis (2026-10-28)

Phase 4 step 1, read only. Installed: Claude Code 2.1.312 and Codex CLI
0.165.0. Documentation was read on 2026-10-28 at code.claude.com/docs and at
learn.chatgpt.com/docs (developers.openai.com/codex redirects there). No host
setting was edited. Codex probes ran `codex execpolicy check` with a scratch
`CODEX_HOME` under `~/.cache`, not the live `~/.codex`. The `codex` shell
function adds `--profile agude`, which `execpolicy` rejects, so the probes
called the binary at `~/.local/bin/codex` directly.

### Claude Code

- Allow rules live in `permissions.allow` of the user settings file,
  `~/.claude/settings.json`, or `$CLAUDE_CONFIG_DIR/settings.json`.
  Source: code.claude.com/docs/en/permissions, "Wildcard patterns". The form
  is `Bash(kb recall *)`. A trailing `*` after a space also matches the bare
  command. `Bash(kb recall:*)` is equivalent, but the permission dialog writes
  the space form. Rules match the command text as typed, so the agent must
  call `kb` by name, not by absolute path.
- Compound commands: "Claude Code is aware of shell operators, so a rule like
  `Bash(safe-cmd *)` won't give it permission to run the command
  `safe-cmd && other-cmd`." Separators are `&&`, `||`, `;`, `|`, `|&`, `&`,
  and newlines. Every subcommand must be allowed. Deny and ask rules also
  reach subshells and command substitutions; allow rules need each part to
  qualify.
- Wrappers stripped before matching: `timeout`, `time`, `nice`, `nohup`,
  `stdbuf`, `command`, `builtin`, `noglob`, and bare `xargs`. `env`, `npx`,
  `direnv exec`, and `docker exec` are not stripped.
- Rule text for the seven working-agent commands:

  ```json
  "Bash(kb recall *)",
  "Bash(kb read *)",
  "Bash(kb map *)",
  "Bash(kb questions *)",
  "Bash(kb evidence *)",
  "Bash(kb observe *)",
  "Bash(kb gap *)"
  ```

- Global instruction file: `~/.claude/CLAUDE.md`. "If you set
  `CLAUDE_CONFIG_DIR`, every `~/.claude` path on this page lives under that
  directory instead." Source: code.claude.com/docs/en/claude-directory. On this
  machine the file is a symlink to `~/.dotfiles/llm/AGENTS.md`.
- Import: supported. `@path/to/file` in CLAUDE.md. Relative paths resolve
  against the importing file. Absolute and `~/` paths are allowed. Imports
  nest four hops deep. Imports inside code spans and fenced blocks are not
  read. A user-scope file's imports load without the external-import
  approval dialog. Source: code.claude.com/docs/en/memory, "Import additional
  files".
- Transcript retention: `cleanupPeriodDays` deletes
  `projects/<project>/<session>.jsonl` and the session's subagent transcripts
  once older than the value. Default 30 days, minimum 1, and `0` fails
  validation. Source: code.claude.com/docs/en/claude-directory, "Cleaned up
  automatically". This machine sets `cleanupPeriodDays` to 36500 in the
  dotfiles-linked `~/.claude/settings.json`, so the default cutoff never
  applies here.
- Hook registration: `~/.claude/settings.json` has one `coat-tree` command for
  each of PreToolUse, PostToolUse, SessionStart, UserPromptSubmit, Stop, and
  SessionEnd. The old tooling's entries are in `~/.config/coat-tree/hooks.d`:
  `PreToolUse/010.knowledge` (symlink to `~/Knowledge/scripts/adapters/claude/pretool-allow`,
  an auto-approve hook), and `SessionStart`, `UserPromptSubmit`, `Stop`, and
  `SessionEnd` `010.knowledge.sh` (symlinks to dotfiles shims). Other entries
  (`010.git-guard.sh`, `030.gh-guard.sh`, `040.skill-guard.sh`, and the
  `020.wiki` links) are not legacy.
- Permission rules installed now: 121 `permissions.allow` entries, none naming
  `kb` or `Knowledge`.

### Codex CLI

- Rule files: `.rules` files under `rules/` in the config layer. The user
  layer is `$CODEX_HOME/rules/`, which is `~/.codex/rules/` by default. Source:
  learn.chatgpt.com/docs/agent-configuration/rules. The directory does not
  exist on this machine.
- Syntax: `prefix_rule(pattern = [...], decision = "allow" | "prompt" |
  "forbidden", justification = "...", match = [...], not_match = [...])`.
  `pattern` is required. `decision` defaults to `allow`. `match` and
  `not_match` are checked when the file loads.
- Matching, measured with `codex execpolicy check --rules FILE -- ARGV`, one
  rule `prefix_rule(pattern = ["kb", "recall"], decision = "allow")`:

  | Command (argv) | Result |
  |---|---|
  | `kb recall foo` | allow |
  | `kb recall` | allow |
  | `kb recall --help` | allow (arguments after the prefix are not checked) |
  | `kb observe foo` | no matching rule |
  | `kb --verbose recall foo` | no matching rule (a word before the subcommand breaks the prefix) |
  | `bash -lc 'kb recall foo'`, `bash -c`, `sh -c`, `zsh -lc`, `/bin/bash -c` | no matching rule |
  | `env kb recall foo`, `timeout 5 kb recall foo` | no matching rule |
  | `bash -lc 'kb recall foo && rm -rf /tmp/x'` | no matching rule |

  The evaluator matches the argv prefix only. It does not unwrap shell
  wrappers or split compound commands. Multiple matching rules resolve to the
  strictest decision: forbidden, then prompt, then allow.
- A matching `allow` rule runs the command outside the sandbox without asking.
  Source: the rules page, "Use rules to control which commands Codex can run
  outside the sandbox."
- Rule text for the seven working-agent commands (one `prefix_rule` each):

  ```starlark
  prefix_rule(pattern = ["kb", "recall"], decision = "allow")
  prefix_rule(pattern = ["kb", "read"], decision = "allow")
  prefix_rule(pattern = ["kb", "map"], decision = "allow")
  prefix_rule(pattern = ["kb", "questions"], decision = "allow")
  prefix_rule(pattern = ["kb", "evidence"], decision = "allow")
  prefix_rule(pattern = ["kb", "observe"], decision = "allow")
  prefix_rule(pattern = ["kb", "gap"], decision = "allow")
  ```

- Global instruction file: `$CODEX_HOME/AGENTS.md`, which is `~/.codex/AGENTS.md`
  by default. `AGENTS.override.md` replaces it when non-empty. Source:
  learn.chatgpt.com/docs/agent-configuration/agents-md. Read at session start.
  Combined instruction files are capped by `project_doc_max_bytes`, 32 KiB by
  default.
- Import: not supported. The page documents concatenation only, so the
  instruction block names the content `AGENTS.md` by path. On this machine
  `~/.codex/AGENTS.md` is a symlink to `~/.dotfiles/llm/AGENTS.md`, the same
  file as Claude's global file.
- Transcript storage: rollouts are `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl`.
  This machine has 1,020 of them, and the oldest, created 2026-08-17, is still
  present 72 days later. The config reference (learn.chatgpt.com/docs/config-file/config-reference)
  documents no retention or deletion key for rollouts. `history.persistence`
  (`save-all` or `none`) controls only `history.jsonl`, and `history.max_bytes`
  caps only that file by size. Retention is recorded as `unknown`.
- Hook registration: `~/.codex/hooks.json` (symlink to
  `~/.dotfiles/llm/codex/hooks.json`) has SessionStart, UserPromptSubmit, Stop,
  and SessionEnd entries, each `bash ~/.codex/hooks.d/session-*.sh`. Those are
  symlinks to `~/.dotfiles/llm/codex/hooks.d/*.sh`, and their headers say they
  "delegate to the knowledge-base adapter". `~/.codex/config.toml` has no hook
  entries. Codex has no coat-tree links.

### Open items

- Codex runtime invocation: whether Codex passes an agent's command to the
  rules as argv or wraps it in a shell is not measured. A live session would
  show it, and it writes a transcript, so it waits for rollout. If the
  runtime wraps commands, the Codex rules approve none of them.
- Allow rules match the typed command text. The instruction block and the
  allow rules must name `kb`, not an absolute path.

## Phase 4 closeout: setup and diagnosis (2026-10-28)

Commits, in order. Step 0 is four atomic commits, not one, because each
defect and the roadmap edit are separate changes: `b1de41f` (name renamed
articles in the finish message), `e69d24f` (report the rebased finish commit),
`2bb6139` (read the partial-commit index from the hook's environment), and
`dff83db` (update the longterm plan). Then `c3898ce` (sync outcome record,
step 2), `19d81b9` (instruction block and `--print`, step 3), `a17dc16` (config
and hook, step 4), `7f67564` (`--init`, step 5), and `9380f35` (`kb doctor`,
step 6), `302b2cd` (skip the POSIX shell tests on Windows), `af9c267` (the
compatibility test for the installed hook), and `6ef1eba` (gap and
`curate start` on a new repository). Each commit passed `just check` before
it was made.

Measurements:

- `kb doctor` on a synthetic configured machine: 2,100 articles, 1,200 pending
  observations, 500 Claude transcript sessions, an origin, and a sync record.
  Three runs took 0.46, 0.46, and 0.45 seconds. Peak resident memory was
  29,304 KiB. The target was under 5 seconds.
- Live read-only check, this machine, `uv run --locked python -m kb doctor`.
  Before and after the run, the status of the content repository and the
  modification times of the content root and its `.git` were unchanged. The
  states were 3 PASS (version, config, curation), 8 WARN (content, gitattributes,
  hook, scheduler, capture, instructions, allow-rules, legacy), and 1 FAIL
  (sync: no record). Exit status 1. Counts: 55 unpublished commits in the
  content repository, and 14 old-tooling registrations.
- Scratch-copy rehearsal. The copy had its own Git metadata and a scratch
  origin. Its config and host files were in a scratch home, and the live config
  was not touched. `kb setup --content COPY --replace-old-hook` created the config
  and replaced the old hook's link, and the link's target was not changed. An
  article edit committed through the installed hook was stamped. Doctor reported
  5 PASS (version, config, hook, curation, legacy), 6 WARN (content with one
  unpublished commit, gitattributes, scheduler, capture, instructions,
  allow-rules), and 1 FAIL (sync: no record). The copy was removed.
- Renormalization. Adding `* text=auto eol=lf` to the copy changed 0 of its
  2,950 tracked files under `git add --renormalize .`, which took 0.12 seconds.
- `just test-compat`: 12 passed against the old tooling checkout. The new test
  installs the hook with `kb setup`, runs the old `observe` and `archive` through
  it, and checks that the new hook stamps a staged article.
- `just eval`: exit 0, acceptance met. Answerable cases in the top 3: 32 of 32.
  Unanswerable cases with no curated result: 4 of 4. `requires_all` cases: 10 of
  10.
- `just build package-check`: passed. The installed wheel prints the instruction
  block.
- `just check`: 1,614 passed and 11 skipped at the doctor commit, with branch
  coverage of 90.71%.

Deviations and contract amendments:

- The sync record's `message` is the unredacted first line of a failure. Git
  and operating-system messages can contain paths. This is acceptable because
  `sync-state.json` is in the common Git directory and is never committed; no
  path leaves the machine through Git. README's sync-record contract now says
  the line is unredacted and may contain a local path.
- The installed instruction block is one block for both hosts, because the
  dotfiles install one file for both. Its policy line is an import. Claude Code
  loads the import, and Codex reads the same line as a path. This replaces
  section 5.3's "import where supported, otherwise path".
- `kb setup --print instructions` needs a content path, from `KB_CONTENT` or the
  config file, but the directory need not exist. This is the reading of "needs
  no content repository" that the implementation uses.
- The hook refuses a kb path that contains a carriage return, in addition to the
  three characters section 5.2 lists. The refusal is stricter, and no valid path
  is refused.
- Review fixes after closeout. Section 5.2 names `kb sync` as the recovery after
  a failed `--init` push, but `kb sync` fetches `origin/main` first and fails on
  an empty origin. Setup now prints `git push --set-upstream origin main`, run in
  the new repository. A refused hook or a failed initial commit now removes what
  `--init` created and leaves the config unchanged, so `--init` can run again.
  `kb setup --print instructions` now resolves the content path, as
  `config.content_root` does, so doctor's comparison matches through a symbolic
  link.
- `kb setup` with no options configures the machine: it installs the hook in the
  configured repository and leaves the config unchanged. The usage in section 5.2
  allows this form.
- `harvest.Selection` gained `ready_modified`, a defaulted field, so the capture
  check can count ready transcripts older than 20 days. `kb/commands/curate.py`
  gained a read-only `doctor_findings`, and the hook classifier is now the public
  `existing_hook`, which setup and doctor share.
- Codex retention is reported as `unknown`. Its configuration documents no
  retention setting. The oldest rollout on this machine, created 2026-08-17, was
  still present 72 days later.
- Claude Code's `cleanupPeriodDays` is 36500 on this machine, not the default
  30. Doctor reports the configured value. At that value, transcripts do not age
  out under the default cutoff.

Open items:

- Native Windows is not verified here. CI runs `just test` on Windows, so the
  POSIX-shell tests skip on `win32`, and the Windows hook behavior is untested.
- Codex's runtime invocation is unmeasured. The rules match an argument list,
  and a `bash -c` wrapper does not match. If Codex's runtime wraps the agent's
  commands in a shell, the Codex allow rules approve none of them. A live session
  would show which form it uses.
- Capture is not enabled. `harvest_since` is unset, and the old capture hooks are
  still registered. Enabling and removing them happens together at phase 5.
- On this machine, the dotfiles do not yet install the instruction block or the
  allow rules, the timer is not installed, and no sync record exists under the
  new code. The content repository has 55 unpublished commits, and the old hook's
  link remains. These are rollout work, phase 5.
- The content repository does not have `.gitattributes`. The renormalization
  count is 0, so adding the file needs no renormalizing commit. Adding it is a
  rollout decision.

## dirac adoption baseline (2026-10-28)

### Rechecked live state

- Machine: `dirac`. Installed `kb` is `~/.local/bin/kb`, from the uv tool `knowledge-base` 0.1.0. Claude Code is 2.1.312; Codex CLI is 0.165.0.
- `~/Knowledge` core is clean on `main` at `1672b54508145938c436767460cc100a2f1057b3`. `~/.dotfiles` is clean on `main` and level with `origin/main` at `70751e74b90569a1002c70860fcd0130633c1da6`.
- `~/Knowledge/content` is on `main` at `01ccc2bc22e778d37eac35f9517e565e9a3dd13b`, clean and 57 commits ahead of its origin, with 2,952 tracked files. It has no `.gitattributes`; its pre-commit hook links to `~/Knowledge/scripts/hooks/pre-commit`.
- Installed and checkout `kb doctor` report the same result and exit 1: 3 PASS (`version`, `config`, `curation`), 8 WARN (`content`, `gitattributes`, `hook`, `scheduler`, `capture`, `instructions`, `allow-rules`, `legacy`), and 1 FAIL (`sync: No record`). The content warning counts 57 unpublished commits. The capture warning finds `harvest_since` unset; no writer for that setting exists yet. The legacy warning counts 14 registrations.
- `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` both link to `~/.dotfiles/llm/AGENTS.md`, whose Knowledge Base instructions still describe the old scripts.

### Codex paths and registration owners

- Current Codex documentation puts user skills in `$HOME/.agents/skills`; that is the same directory as `~/.agents/skills` here. Codex also scans repository, admin, and bundled system skills. The docs list `~/.codex/rules/default.rules` as the user rules location and define an `allow` prefix as permission to run outside the sandbox without a prompt. Sources: [Codex skill locations](https://learn.chatgpt.com/docs/build-skills#where-codex-loads-local-skills) and [Codex rules](https://learn.chatgpt.com/docs/agent-configuration/rules#create-a-rules-file).
- Dotfiles owns the four Claude lifecycle hook links under coat-tree and the four Codex hook entries: `links.conf` links `~/.codex/hooks.json` to `llm/codex/hooks.json`; `install.sh` links the hook scripts and Claude shims from dotfiles. These are 8 of the 14 old registrations.
- `~/Knowledge/scripts/install` currently creates coat-tree `PreToolUse/010.knowledge`, the content pre-commit hook, and the old skills in `~/.agents/skills`. Those account for 4 more registrations. The other two registrations are the existing `~/.claude/skills/{curate,knowledge-base}` symlinks into `~/Knowledge/skills`; the current old installer does not install into `~/.claude/skills`, and dotfiles has no matching skills to recreate them. The current producer of those two links was not found. The cutover must still remove them by target.

### Isolated Codex runtime probe

- Used Codex CLI 0.165.0 in an interactive, non-daemon TUI session with `--ask-for-approval on-request --sandbox workspace-write`, an isolated `HOME`, `CODEX_HOME`, XDG config, and transcript store, plus a `kb` shim invoking this checkout with `uv run --locked python -m kb`. The scratch Codex rules file contained exactly the seven generated prefixes: `recall`, `read`, `map`, `questions`, `evidence`, `observe`, and `gap`.
- The content fixture and local bare origin were separate from the Codex project. The final approval checks used a fixture outside `/tmp`; the initial `/tmp` fixture was writable under this environment's temporary-directory exception and let `kb sync` push two commits to the local bare origin. That run was discarded as an approval measurement.
- In the interactive TUI, Codex submitted simple commands as literal `cmd` strings to its `exec` tool. All seven allowed prefixes ran without approval; the five read commands used `--help`, and `kb observe` and `kb gap` wrote only to the disposable fixture. Codex's documentation says simple commands are split for prefix matching; advanced shell syntax is treated as a `bash -lc` invocation. The non-interactive `codex exec --json` transcript showed `/usr/bin/zsh -lc` wrappers and `approval_policy: never`, so it was not used to judge prompt behavior.
- `kb sync` produced an approval prompt before it could write to the outside-`/tmp` fixture. `kb curate start --no-sync --max-bytes 1` also produced an approval prompt. Neither command was approved. Sync did not exchange or publish fixture commits; curate did not start a batch.
- Interactive probe session IDs: allowed commands `01a184d1-57dc-7491-86c1-8aa1b89d027c`; sync approval `01a184d0-337b-7062-b2a8-8dbc24580d25`; curator approval `01a184d2-102a-7723-bd74-a2530aa3b618`. No host credentials or settings were written into this repository.

## Capture switch implementation (2026-10-28)

- `kb setup --enable-capture` scans the four old coat-tree lifecycle events and Codex hook
  scripts using the same registration readers as `kb doctor`. It refuses each remaining
  registration before setting `harvest_since` and names it in stderr.
- The config writer now lives in `kb/config.py`. Content and capture edits use the same sibling
  temporary file and atomic replace. The capture edit preserves BOM, CRLF, and unrelated TOML
  values; it inserts a UTC offset datetime at whole-second precision and refuses invalid or
  nested `harvest_since` values. A second enable reports the saved cutoff unchanged.
- Isolated e2e tests verified refusal and byte-identical config for each of the four coat-tree
  events and one Codex hook, successful enable and repeat enable, and `kb sync` harvesting a
  transcript newer than the boundary while skipping an older transcript.
- `just check` passed: 1,641 passed, 12 skipped, 90.39% branch coverage; ruff, actionlint,
  zizmor, and strict mypy passed.

## Sync record contract decision (2026-10-28)

- Keep the sync failure message unredacted, including a local path, because the record lives
  only in the common Git directory and Git never commits it. The README now states this
  explicitly. No code changed for this decision.

## Part A closeout (2026-10-28)

### Implementation commits

- Knowledge Base commits after the A0 starting revision: `1c1544e` (recover from
  failed setup initialization), `9f05a08` (top-level setup help), `be5ee09`
  (roadmap link), `21faebe` (dirac baseline and Codex runtime results),
  `964d997` (safe capture switch), `2edbcb8` (packaged skills), and `4da0541`
  (managed skill installation and doctor check).
- Dotfiles commit `3f74b0822ff38451dd0be96e1127800da928cd09` is on the isolated
  `kb-cutover` worktree, one commit above base
  `70751e74b90569a1002c70860fcd0130633c1da6`. It changes 21 files with 89
  insertions and 620 deletions. It installs the generated instruction and
  allow-rule text, deletes the Claude and Codex session-capture shims and
  their tests, and adds the kb rules and sync timer units. It also adds the
  rules to `llm/claude/settings.work.json` and documents the existing
  `PreToolUse/040.skill-guard.sh` hook in the dotfiles `AGENTS.md`. It
  replaces `0940ed7`, which kept the four Claude shims and skipped them in
  the installer; the cutover rehearsal was rerun against the replacement. The dotfiles checks passed; `main` was not merged or pushed.

### Measurements and setup behavior

- The A1 measurements and successful isolated Codex runtime probe are recorded
  above under `dirac adoption baseline`. The probe exercised all seven allowed
  command prefixes without approval and confirmed that `kb sync` and the
  curator command require approval. Codex submitted simple commands as literal
  `cmd` strings; shell-wrapped commands were not approved by the tested rules.
- Skill setup installs or updates managed copies for both skills at both host
  destinations, then reports `unchanged` on a repeat. The e2e cases cover
  refusal of foreign content, old-tooling links without the flag, replacement
  with `--replace-old-skills` while preserving the target, and doctor findings
  for missing, different, old, and foreign skills. Doctor remains read-only.
- Capture enablement refuses each of the four old coat-tree lifecycle
  registrations and the Codex lifecycle registration without changing config.
  It enables once, preserves the same cutoff on a second run, and sync harvests
  a fixture transcript after the cutoff while skipping one before it. The
  switch does not start the timer or run sync.
- A5 adds the `skills` doctor check to the recorded A1 baseline. The expected
  pre-cutover state after A5 is 3 PASS, 9 WARN, and the same single expected
  `sync: No record` FAIL. No live doctor run was made during A7.

### Cutover rehearsal

- The scratch rehearsal used a disposable home, fixture content repository and
  bare origin, a one-commit fixture `kb-cutover` branch, and fake `kb` and
  `systemctl` executables. The expected initial doctor exit 1 and `sync: No
  record` were recorded in the journal; final doctor required every check to
  pass.
- All 24 actions in a successful cutover were failed in turn and then rolled
  back. Three additional missing-directory actions were also failed and
  rolled back. Partial setup, partial capture enablement, partial timer enable,
  interrupted link/capture/timer actions, and an interrupted managed-skill
  rename all recovered. Checks confirmed original config and links, old skill
  symlinks, preserved unrelated hooks, scheduler state, and absence of new
  resources. Committed content changes remained.
- Rollback resumed after an interruption between a restoration mutation and
  its completion record, after an injected restoration failure, and after a
  timer-stop failure. While the timer remained active, rollback retained the
  capture boundary and left old capture hooks disabled.
- Full cutover and rollback succeeded, followed by retries both after reverting
  the cutover commit and after a failure before that commit was applied. Retry
  did not duplicate the `.gitattributes` commit. Dirty content, an unfinished
  batch, a changed dotfiles base, and an unexpected doctor finding were refused.
  A sync command that returned 0 without writing a successful exchange record
  failed the exchange gate.

### Evaluation and package checks

- `just eval` passed: retrieval-question-v1 answerable 8/8 and unanswerable
  2/2; retrieval-v1 answerable 32/32, unanswerable 4/4, and `requires_all`
  10/10.
- `just build package-check` passed for the 0.1.0 wheel, including the installed
  instruction block and both packaged skills.
- `just check` passed: 1,665 passed, 12 skipped, 90.18% branch coverage;
  ruff, formatting, actionlint, zizmor, and strict mypy passed. zizmor reported
  no findings in offline mode.

### Open items

- Part B remains unrun. The 0.2.0 release, install, live doctor, live sync,
  timer enablement, Claude and Codex sessions, transcript verification, and
  content commit through the installed hook all remain user-run steps.
- No machine is recorded as moved. Native Windows behavior, adoption on other
  machines, first `kb curate` use, the one-time `ttl` pass, and retirement of
  the old tooling remain open.

## dirac cutover preparation (2026-10-28)

Section 6.1 of plan.md, run on dirac. No cutover step, dotfiles mutation, or
host configuration change was made.

### Release

- `just release minor` ran `just check` and passed, then bumped 0.1.0 to 0.2.0.
- Release commit: `e2b8ca06b690e32498a085fc0f218ac243ee564b` (`Release v0.2.0`,
  changes `pyproject.toml` and `uv.lock` only).
- Tag: `v0.2.0` (annotated, object `d553d888a4dbaab5662c3fc2426f7765c34bacff`).
- Not pushed.
- The post-release `just check` failed one e2e test that hard-coded the
  `.kb-managed` marker as `0.1.0`. The release recipe checks before the bump,
  so it did not catch this. The test now reads `kb.__version__`; the fix is a
  test-only commit after the tag, and the packaged wheel is unchanged.

### Install

- `uv tool install --reinstall .` from the tagged checkout replaced
  knowledge-base 0.1.0 with 0.2.0.
- `which kb` is `~/.local/bin/kb`; `kb --version` prints `kb 0.2.0`.

### Doctor baseline

- Exit status 1.
- States: 3 PASS (version, config, curation), 9 WARN (content, gitattributes,
  hook, scheduler, capture, instructions, allow-rules, legacy, skills),
  1 FAIL (sync: `No record`).
- Legacy old-tooling registrations: 14.
- Content unpublished commits: 64. The plan's 56 is a dated example, not a
  fixed count.
- Deviation from the expected baseline: none in states; the only difference is
  the unpublished commit count.

### Host versions

- Claude Code 2.1.312 and Codex CLI 0.165.0. Both match the Part A probe, so
  the probe does not need repeating.

### Cutover script constants

- VERSION `0.2.0` matches the installed kb.
- CLAUDE_VERSION and CODEX_VERSION match the host versions above.
- DOTFILES_BASE matches `main` (`70751e74b90569a1002c70860fcd0130633c1da6`).
- DOTFILES_CUTOVER matches `kb-cutover` (`3f74b0822ff38451dd0be96e1127800da928cd09`).
- `main..kb-cutover` has 1 commit; the dotfiles working tree is clean.
- SKILL_HASHES match the SHA-256 of `src/kb/data/skills/<name>/SKILL.md` for
  `knowledge-base` and `curate`.

### Codex rules-file loading

- Resolved from the Codex source at tag `rust-v0.165.0`,
  `codex-rs/core/src/exec_policy.rs`, `collect_policy_files`. Codex reads
  every `*.rules` entry in `rules/` under each active config layer, so the
  name `kb.rules` is accepted. It keeps only entries whose directory-entry
  file type `is_file()`. A directory entry's file type does not follow
  symbolic links, so a symlinked `.rules` file is skipped. `main` has the
  same check.
- The `kb-cutover` dotfiles commit installs `~/.codex/rules/kb.rules` as a
  symbolic link into the dotfiles. Codex 0.165.0 would not load it, and the
  seven working-agent commands would still prompt in Codex. The Part A probe
  used a regular rules file, and the rehearsal did not start Codex, so
  neither covered the installed form.
- This blocks the cutover until the dotfiles branch installs a regular file
  or another form that Codex loads, and the rehearsal is rerun.

## Codex rules-file fix (2026-10-28)

This resolves the blocker above. The commit IDs here supersede the dotfiles
commit and release named in the Part A closeout and the preparation section.

- Direct check: Codex 0.165.0 was run in two isolated homes with debug
  logging for `codex_core::exec_policy`. With `rules/kb.rules` as a symbolic
  link, it logged `loaded 0 .rules files`. With the same bytes as a regular
  file, it logged `loaded 1 .rules files`. No credentials were used; the runs
  stopped at the model connection after the policy loaded.
- Dotfiles: `kb-cutover` is now `b32b0615350e0054a5ef282e05eeee12c675e965`,
  still one commit above base `70751e74b90569a1002c70860fcd0130633c1da6`. It
  changes 20 files with 125 insertions and 620 deletions. `kb.rules` leaves
  `links.conf`; a new `install_managed_copy` helper in `install.sh` copies it
  as a regular file on every install, backs up a differing or foreign target,
  and replaces an owned symlink. The integration test requires a regular file
  identical to the source. `just lint` and `just test` passed.
- kb: doctor's `allow-rules` check now reads only regular `*.rules` files
  and names each symlinked one as a problem, so it cannot PASS while Codex
  ignores the rules (`23556a4`). The generated rules header and the README
  say to install a regular file. `just check` passed: 1,666 passed,
  12 skipped.
- Release: `v0.2.1` on `e7b2b2e`, installed as `~/.local/bin/kb`. Not pushed.
  `v0.2.0` remains tagged but is not the cutover release.
- Cutover script: the reviewed link step copies `kb.rules` atomically with
  mode 0644 and journals it as a file with its SHA-256; the link manifest no
  longer receives it. `VERSION` is `0.2.1` and `DOTFILES_CUTOVER` is the new
  commit. The rehearsal fixture's final doctor now requires the regular-file
  copy. The full rehearsal passed, including all 24 after-action failure
  points, rollback resume, both retries, and the refusals.
- Live `kb doctor` on 0.2.1: exit 1 with 3 PASS, 9 WARN, and 1 FAIL
  (`sync: No record`), the expected pre-cutover baseline; 14 legacy
  registrations.

## Session retrieval commit 1: memoized stemming (2026-10-31)

Scratch copy of the content repository at `66f6f7d`, with `KB_CONTENT` set to
it. Each case had one warm-up and three timed runs. Medians exclude the
warm-up; peak RSS is the maximum of the three timed runs.

| Command case | Before median | After median | Before peak RSS | After peak RSS | Gate |
|---|---:|---:|---:|---:|---|
| `kb evidence curator cadence --kind transcript` | 35.85 s | 13.05 s | 318,412 KiB | 149,120 KiB | <= 15 s |
| Curated-hit `kb recall "curator cadence"` | 23.09 s | 8.35 s | 205,496 KiB | 92,396 KiB | <= 9 s |
| No-match `kb recall zzqxvmissingterm` | 40.37 s | 13.02 s | 324,676 KiB | 151,300 KiB | none |

The plan's "today" figures (38.7 s, 22.0 s) came from a different content
revision; the "before" column here is measured on the copy used for "after".
`just eval` output matched the pre-change output byte for byte.

## Session retrieval commit 3: ranking from the token cache (2026-10-31)

Scratch copy of the content repository at `66f6f7d`, `KB_CONTENT` set to it.
The cache was removed before the cold run. Warm cases had one warm-up and
three timed runs; the median and the maximum peak RSS are reported.

| Command case | Median elapsed | Maximum peak RSS | Gate |
|---|---:|---:|---|
| Cold `kb evidence curator cadence --kind transcript` (single run) | 10.46 s | 160,756 KiB | <= 15 s |
| Warm `kb evidence curator cadence --kind transcript` | 0.90 s | 75,664 KiB | <= 2 s |
| Warm curated-hit `kb recall "curator cadence"` | 1.18 s | 77,864 KiB | <= 3 s |
| Warm no-match `kb recall zzqxvmissingterm` | 1.36 s | 77,788 KiB | <= 5 s |

Output check: ten queries, each run as `kb evidence`, `kb evidence --kind
transcript`, and `kb recall`, 30 outputs in all. Every output matched the
output from the commit before this one, byte for byte. `just eval` matched
its earlier output byte for byte.

The contract test requires each file to be parsed once per answer. Cache
builds and excerpt reads therefore share one `corpus.Documents` per command
or answer.

The cache is written only when the content root is the top of its own git
worktree. A content root inside another repository gets no cache and writes
nothing there.

## Session retrieval commit 4: cache refresh in sync and doctor (2026-10-31)

Scratch copy of the content repository, with its `origin` set to a scratch
bare clone so that `kb sync --no-push` could run without touching the real
remote. No push was made.

- `kb sync --no-push` on a cold cache printed `Cache: 2851 refreshed, 0
  removed`.
- `kb doctor` then reported `PASS cache` with 2851 entries and 22,305,323
  bytes, current.
- A recall run after the sync built zero evidence entries. The count was
  taken by wrapping `token_cache._build`, the only place a file is tokenized.

The ten queries used for the output checks in commits 3 and 5 are not in the
repository. They are: curator cadence; nas restart; traefik; backup disk;
codex rules; dotfiles cutover; transcript harvest; sync schedule; stale
article ttl; observation pending. Each was run as `kb evidence QUERY`,
`kb evidence QUERY --kind transcript`, and `kb recall QUERY`.

## Session retrieval: live question set provenance (2026-10-31)

The 40-case set named in the 2026-10-27 session notes (26 answerable, 14
unanswerable, labels in `notes/eval-live-labels.md`) is not on disk. Neither
its labels file nor `notes/eval-live.md` survives. This is the only copy
that does.

- File: `notes/eval-live.json`. Private and ignored by git. Not committed.
- sha256: `7605398d22024bb72651d73b64e4a6f66b2c21a0d00b035f5043aaf974c6c6bc`.
  Identical in every copy under the scratchpad of session `1ed3966f`.
- Format: `kb-retrieval-questions` version 1. 20 cases, all answerable, ids
  `live-01` to `live-20`. Its description reads "written from section
  headings".
- Labels: not independently checked. Every expected locator names a curated
  article section. None names a transcript.
- Results recorded on 2026-10-26: 20 of 20 answerable cases in the top 3, at
  code commit `3335c2a`. The content revision behind that run is not
  recorded. The current `~/Knowledge` HEAD is `1c05bfb`.
- The file's mtime is 2026-10-26 14:00. The 40-case set is dated 2026-10-27.

## Session retrieval: 6a harness and baseline (2026-10-31)

`kb.evaluate` gained `--mode sessions|combined` in `977fd8b`. Sessions rows
come from `recall.session_rows`. Combined rows come from
`recall.from_sessions` (`bb169ab`), which leaves out any row that Uncurated
already shows. Curated mode is unchanged: `just eval` matched its earlier
output byte for byte, and the two curated sets matched on explicit paths.

### Fixture baseline: session-recovery-v1 (whole-file rows)

Six synthetic cases: three recovery, one current-state, two unanswerable.
The numbers check the harness. They do not measure retrieval quality.

| Measure | Sessions | Combined |
|---|---|---|
| Curated rows with an expected locator in the top 3 | - | 0 of 4 (0%) |
| Session rows with an expected locator in the top 3 | 4 of 4 (100%) | 4 of 4 (100%) |
| Added by the session block | - | 4 of 4 (100%) |
| Session false positives (unanswerable with a row) | 1 of 2 (50%) | 1 of 2 (50%) |
| Current-state cases with the current answer above the superseded one | 1 of 1 | 1 of 1 |
| Superseded claims shown | 1 | 1 |
| Session characters per query | 170 | 151 |
| Acceptance | not met (unanswerable-01) | not met (unanswerable-01) |

`unanswerable-01` matches only inside an `<INSTRUCTIONS>` block. Commit 5c
removes that text before indexing, so this false positive is the failure
5c must fix.

### Ten recorded queries (whole-file session rows, live content)

Run through `recall.session_rows` on `/home/agude/Knowledge`, HEAD `1c05bfb`.
Top three rows each. No labels, so no scores.

- curator cadence: `pending/20261031T163000-11ab7a5b.md#24`,
  `pending/20261031T180001-c5ec48dd.md#123`, `archived/20260410T133417-89cb.md`
- nas restart: `archived/20260813T010858-f86c.md`,
  `archived/20261014T134048-7d7990c9.md`, `archived/20260711T231155-249a.md`
- traefik: `pending/20261031T180001-c5ec48dd.md#75`
- backup disk: `archived/20260714T020908-bcd2.md`,
  `archived/20261015T053659-bd6f5e36.md`, `pending/20261026T225533-aaa7123d.md`
- codex rules: `pending/20261029T030217-c652ddeb.md`,
  `archived/20261009T022346-ff70227b.md`, `archived/20260819T172546-805ad273.md`
- dotfiles cutover: `pending/20261029T030217-c652ddeb.md`,
  `pending/20261028T225249-155c788e.md`, `pending/20261029T224500-eb17fc9e.md#131`
- transcript harvest: `archived/20260529T012325-572e.md`,
  `pending/20261027T185110-902acaff.md`, `pending/20261027T185033-28faa7ad.md`
- sync schedule: `pending/20261027T174313-bf965675.md`,
  `pending/20261026T225533-aaa7123d.md`, `pending/20261028T181303-e43f489f.md`
- stale article ttl: `pending/20261027T174313-bf965675.md`,
  `archived/20260905T222944-c0eb932f.md`, `pending/20261025T020639-5d2d7603.md`
- observation pending: `archived/20260905T153638-604ad3d6.md`,
  `archived/20260411T054929-110c.md`, `archived/20260412T220946-01c3.md`

Two patterns in these rows. Probe commands echo the query words, so the
transcripts of this work rank for their own queries (`curator cadence`,
`traefik`). Some transcripts have no message number, so their locator is
the file alone.

### Not measured

- Transcript labels for six live cases (`live-03`, `05`, `14`, `15`, `16`,
  `19`). Their labels name no transcript. See the live baseline below.
- Acceptance limits: none. The plan's numeric limits were removed on
  2026-10-31, so no limit gates the candidate.

### Mining for a live set (2026-10-31)

Standalone user questions with an exchange in the harvested transcripts: 17
of 262. Seven are standalone enough to use as queries: rollback window,
dag and delete, RAG over raw sessions, marshal versus pickle versus shelve,
the sync interaction, chunking by heading or file, and curation losing
information. The rest depend on the conversation before them.

The 17 exchanges are all in the same session as their question. A session
score on them measures the question echo, not recovery.

Real agent queries in the session logs: 26, after removing probes and
benchmark runs. No unanswerable or current-state case was found in the
corpus. The candidate lists are in `notes/mining-2026-10-31.md`, which
git ignores.

## Session retrieval: live baseline (2026-10-31)

Identity:

- Set: `notes/eval-live.json`, sha256
  `5555b5038759d4b96345dce93248a86a8b3680d86f97b43914f8635a49871f7c`. The
  provenance section above records `7605398d...`, so the file changed after
  that record. Fourteen cases gained one transcript locator each: `live-01`,
  `02`, `04`, `06` to `13`, `17`, `18`, and `20`. Each added locator equals
  the `transcript_locator` in `notes/eval-live-qa.json`. No other field
  changed. `live-03`, `05`, `14`, `15`, `16`, and `19` keep curated-only
  labels.
- Content: `/home/agude/Knowledge` at `12c5f09`, clean. The 2026-10-26 run
  used `1c05bfb`.
- Code: `dev-cache` at `fe7ceac`, clean.
- Run: `kb.evaluate --mode sessions` and `--mode combined` on the set and the
  content root. Whole-file rows, top 3.

Results:

| Measure | Sessions | Combined |
|---|---|---|
| Curated rows with an expected locator in the top 3 | - | 20 of 20 (100%) |
| Session rows with an expected locator in the top 3 | 13 of 20 (65%) | 13 of 20 (65%) |
| Added by the session block | - | 0 of 20 (0%) |
| Session false positives | n/a, no unanswerable live case | n/a |
| Session characters per query | 481 | 481 |
| Acceptance | not met: `live-03`, `05`, `13`, `14`, `15`, `16`, `19` | met, curated criterion |

Session rank for the 13 cases with a session hit: rank 1 for `live-01`, `02`,
`04`, `07`, `08`, `09`, `10`, `11`, and `17`; rank 2 for `live-06`, `12`, and
`20`; rank 3 for `live-18`.

Misses:

- `live-03`, `05`, `14`, `15`, `16`, `19`: label gap. Their labels name no
  transcript, so sessions mode cannot pass them. They are not marked
  unanswerable. The local stores `~/.claude/projects` and `~/.codex/sessions`
  hold sessions from 2026-08 to 2026-10 only, so the March sessions behind
  these cases are not there either.
- `live-13`: ranking miss. Its QA-verified transcript,
  `observations/archived/20260620T052754-69bf.md`, is not in the top 10
  session rows for `smb mount credentials file`. The pool is 10 rows.

Reading:

- The live set is curation-saturated. Curated top 3 holds all 20 cases, so the
  session block adds nothing here. The set measures session rank for answers
  curation already covers. It cannot measure recovery of facts that curation
  dropped. `session-recovery-v1` and the 6b audit measure recovery.

Ten recorded queries at `12c5f09`, sessions mode, top 3. Paths are under
`observations/`:

- curator cadence: `pending/20261031T163000-11ab7a5b.md#24`,
  `pending/20261031T180001-c5ec48dd.md#123`, `archived/20260410T133417-89cb.md`
- nas restart: `archived/20260813T010858-f86c.md`,
  `archived/20261014T134048-7d7990c9.md`, `archived/20260711T231155-249a.md`
- traefik: `pending/20261031T180001-c5ec48dd.md#75`,
  `pending/20261031T224501-5ba2c949.md#108`
- backup disk: `archived/20260714T020908-bcd2.md`,
  `archived/20261015T053659-bd6f5e36.md`, `pending/20261026T225533-aaa7123d.md`
- codex rules: `pending/20261029T030217-c652ddeb.md`,
  `archived/20261009T022346-ff70227b.md`, `archived/20260819T172546-805ad273.md`
- dotfiles cutover: `pending/20261029T030217-c652ddeb.md`,
  `pending/20261028T225249-155c788e.md`,
  `pending/20261029T143001-e3d0ebb8.md#68`
- transcript harvest: `pending/20261027T185110-902acaff.md`,
  `pending/20261027T185033-28faa7ad.md`, `archived/20260529T012325-572e.md`
- sync schedule: `pending/20261027T174313-bf965675.md`,
  `pending/20261026T225533-aaa7123d.md`, `pending/20261028T181303-e43f489f.md`
- stale article ttl: `pending/20261027T174313-bf965675.md`,
  `archived/20260905T222944-c0eb932f.md`, `pending/20261025T020639-5d2d7603.md`
- observation pending: `archived/20260905T153638-604ad3d6.md`,
  `archived/20260412T220946-01c3.md`, `archived/20260411T054929-110c.md`

Against `1c05bfb`, the traefik list gained a second row, and the
dotfiles cutover third row changed from `pending/20261029T224500-eb17fc9e.md#131`
to `pending/20261029T143001-e3d0ebb8.md#68`. Two other lists kept their files
in a different order. The rest match. The content changed between the two
revisions, so use this list as the 5c baseline.

Not measured:

- The six label gaps above.
- The Windows CI leg for commit 2.
- The construction-loss audit (6b).

## Session retrieval 5c-i: legacy excerpts from the best chunk (2026-10-31)

Built: a file-level transcript row takes its excerpt from its best chunk, through
`chunks.best`. Legacy files have no message locator, so this changes only their
excerpt text. Message rows keep the matched-message locator and excerpt. The
addressable contract moved to `kb/addressing.py`, so `chunks.py` no longer imports
`evidence.py`.

Tried first, and reverted: chunk-first-message locators and dates. On the fixture
they moved the four recovery answers from `#2`, `#5`, `#4`, and `#4` to `#1`, so
all four labels failed. The 6a labels name the answering message.

Checks, all on content `611db6a`, which is the Knowledge HEAD during this work:

- File order and scores: 72 snapshots of `evidence.select` (live queries, ten
  recorded queries, fixture queries; unbounded, and bounded to 2026-07-01
  through 2026-10-31) match an archived copy of `HEAD` exactly.
- `just eval`: output byte-identical to the pre-change run.
- Live set, sessions mode: each case has the same rank as before. 13 of 20
  have a transcript hit. Session characters per query 487 to 483.
- Fixture, sessions and combined modes: output identical to the pre-change run.
  `unanswerable-01` still fails, as 5c-ii must fix it.

Content revision: Knowledge HEAD moved from `12c5f09` to `611db6a` during this
work. The live and ten-query baselines above at `12c5f09` are therefore stale for
absolute values. Rankings compare within one revision only.

## Session retrieval: 6a re-baseline at Knowledge dc9cdcc (2026-10-31)

Identity:

- Content: `/home/agude/Knowledge`, `main` at `dc9cdcc`, clean. The 5c-i
  record used `611db6a`; the `12c5f09` values above are stale.
- Live set: `notes/eval-live.json`, sha256 `5555b503...`, unchanged since the
  6a live baseline.
- Code before 5c-ii: `dev-cache` at `2793bb0`, clean.

Before (code `2793bb0`), whole-file rows, top 3:

| Measure | Sessions | Combined |
|---|---|---|
| Live: curated rows with an expected locator in the top 3 | - | 20 of 20 (100%) |
| Live: session rows with an expected locator in the top 3 | 13 of 20 (65%) | 13 of 20 (65%) |
| Live: session characters per query | 483 | 478 |
| Fixture: session rows with an expected locator in the top 3 | 4 of 4 (100%) | 4 of 4 (100%) |
| Fixture: session false positives | 1 of 2 (50%) | 1 of 2 (50%) |
| Fixture: session characters per query | 170 | 151 |
| Fixture acceptance | not met (unanswerable-01) | not met (unanswerable-01) |

Live misses: `live-03`, `05`, `14`, `15`, `16`, `19` (label gaps, unchanged) and
`live-13` (ranking miss, unchanged).

Ten recorded queries, sessions mode, top 3 (`kb evidence QUERY --kind transcript`
on `KB_CONTENT=/home/agude/Knowledge`):

- curator cadence: `pending/20261031T163000-11ab7a5b.md#24`,
  `pending/20261031T180001-c5ec48dd.md#123`, `archived/20260410T133417-89cb.md`
- nas restart: `archived/20260813T010858-f86c.md`,
  `archived/20261014T134048-7d7990c9.md`, `archived/20260711T231155-249a.md`
- traefik: `pending/20261031T180001-c5ec48dd.md#75`,
  `pending/20261031T224501-5ba2c949.md#108`
- backup disk: `archived/20260714T020908-bcd2.md`,
  `archived/20261015T053659-bd6f5e36.md`, `pending/20261026T225533-aaa7123d.md`
- codex rules: `pending/20261029T030217-c652ddeb.md`,
  `archived/20261009T022346-ff70227b.md`, `archived/20260819T172546-805ad273.md`
- dotfiles cutover: `pending/20261029T030217-c652ddeb.md`,
  `pending/20261028T225249-155c788e.md`, `pending/20261029T143001-e3d0ebb8.md#68`
- transcript harvest: `pending/20261027T185110-902acaff.md`,
  `pending/20261027T185033-28faa7ad.md`, `archived/20260529T012325-572e.md`
- sync schedule: `pending/20261027T174313-bf965675.md`,
  `pending/20261026T225533-aaa7123d.md`, `pending/20261028T181303-e43f489f.md`
- stale article ttl: `pending/20261027T174313-bf965675.md`,
  `archived/20260905T222944-c0eb932f.md`, `pending/20261025T020639-5d2d7603.md`
- observation pending: `archived/20260905T153638-604ad3d6.md`,
  `archived/20260412T220946-01c3.md`, `archived/20260411T054929-110c.md`

## Session retrieval 5c-ii: injected text removed from token sources (2026-10-31)

Built, not accepted. This is the injected-text part of 5c-ii. Chunk scoring,
the date-bounded chunk contract, and chunk metadata are not built.

- `chunks.visible(document)` returns the document with each AGENTS.md
  instruction message and each `<INSTRUCTIONS>` or `<system-reminder>` span
  replaced by blank lines. Line numbers, sections, and the message contract are
  unchanged.
- `token_cache._build` tokenizes transcripts from that view: the file unit and
  the message units. Other evidence kinds are tokenized as stored.
- Chunk tokens already excluded injected text, so they do not change.
- `FORMAT` is unchanged. The fingerprint covers `chunks.py`, so existing caches
  rebuild on first use.
- Scope: 124 of 1,633 transcripts in `~/Knowledge` have text removed.

Results at `dc9cdcc`, after the change, top 3:

| Measure | Sessions | Combined |
|---|---|---|
| Live: session rows with an expected locator in the top 3 | 13 of 20 (65%) | 13 of 20 (65%) |
| Live: session characters per query | 483 (was 483) | 478 (was 478) |
| Live: per-case ranks | identical to before | - |
| Fixture: session false positives | 0 of 2 (0%) (was 1 of 2) | 0 of 2 (0%) (was 1 of 2) |
| Fixture: session characters per query | 145 (was 170) | 126 (was 151) |
| Fixture: `unanswerable-01` | pass, 0 rows | pass, 0 rows |

Fixture acceptance now meets the existing criterion in both modes. Live
acceptance is still not met: the six label gaps and `live-13` are unchanged.

Ten recorded queries after the change. Eight top-3 lists are identical. Two
changed:

- stale article ttl: `archived/20260905T222944-c0eb932f.md` left the top 3.
  `archived/20260905T153638-604ad3d6.md` entered at rank 3. The file
  `c0eb932f` contains no injected text, and its tokens are unchanged. The
  change comes from the corpus-wide BM25 terms (average length and document
  frequency) after 124 other transcripts lost injected text.
- transcript harvest: `archived/20260529T012325-572e.md` moved to rank 2, and
  `pending/20261027T185033-28faa7ad.md` moved to rank 3. The same cause applies:
  both files' text is unchanged.

Checks: `just check` passed with 1,740 tests and 91.56% coverage. `just eval`
exited 0, and the curated sets pass as before. New tests: visible-view removal
of injected spans and AGENTS messages with line numbers kept, legacy removal,
no-op on clean text, and a transcript entry that holds no injected token. The
fixture acceptance test now expects 0 and "acceptance: met".

## Session retrieval 5c-ii-b: chunk scoring (2026-11-01)

Identity:

- Content: `/home/agude/Knowledge`, `main` at `e9ebcb8`, clean. The 5c-ii record
  used `dc9cdcc`, so the baseline below was measured again at `e9ebcb8` before
  any code change. Measured on a copy (`cp -a`) so no cache was written to
  Knowledge.
- Live set: `notes/eval-live.json`, unchanged since the 6a live baseline.
- Code before: `dev-cache` at `9293bf5`. Code after: `00a29db`, which is the
  ranking commit. Commit `8f10f5d` records chunk metadata and is
  ranking-neutral (checked: live, fixture, and ten-query output unchanged).

Built:

- `chunks.Chunk` holds the last message number, the first and last timestamps,
  and the piece index. The cache stores them (`FORMAT = 3`).
- `chunks.parts` and `chunks.group` form chunks from messages and eligibility.
  An excluded message ends a chunk, and a split piece is never merged.
- `evidence.select` scores each transcript by its best chunk. The row locator is
  the message in the winning chunk that holds the most distinct query terms, when
  it holds at least half of them. Otherwise the row keeps the file locator and
  date, as before. The excerpt is the winning chunk's text.
- With date bounds, chunks come from cached messages. They are regrouped with the
  same rule, and `test_evidence_equivalence` checks them against a document-based
  reference.
- The row date is the date of the matched message. The plan says "first
  contributing message", but its locator section names the matched message, so the
  row date follows the locator. Decision for the user, see Open.

Results, top 3 unless noted. Before is `9293bf5` at `e9ebcb8`. After is `00a29db`.

| Measure | Before | After |
|---|---|---|
| Fixture, sessions: session rows with expected locator | 4 of 4 | 4 of 4 |
| Fixture, sessions: false positives | 0 of 2 | 0 of 2 |
| Fixture, sessions: characters per query | 145 | 145 |
| Fixture, combined: characters per query | 126 | 126 |
| Live, sessions: session rows with expected locator | 13 of 20 (65%) | 12 of 20 (60%) |
| Live, sessions: characters per query | 484 | 480 |
| Live, combined: session rows with expected locator | 13 of 20 | 12 of 20 |
| Live, combined: characters per query | 478 | 476 |
| Live, curated criterion (all modes) | 20 of 20 | 20 of 20 |
| Synthetic-curated, curated | 5 of 5 | 5 of 5 |
| Synthetic-curated, sessions: hits | 0 of 5 | 0 of 5 |
| Synthetic-curated, sessions: characters per query | 483 | 471 |
| Synthetic-curated, combined: hits | 0 of 5 | 0 of 5 |
| Synthetic-curated, combined: characters per query | 465 | 323 |

Live per-case ranks, sessions mode (rank in the session list, `-` for none):

| Case | Before | After |
|---|---|---|
| live-01 | 1 | 1 |
| live-02 | 1 | 2 |
| live-04 | 1 | 2 |
| live-06 | 2 | 4 |
| live-12 | 2 | 1 |
| live-13 | - | 10 |
| live-18 | 3 | 3 |
| live-20 | 2 | 2 |
| all others (07 to 11, 17) | 1 | 1 |
| live-03, 05, 14, 15, 16, 19 | - | - |

`live-13`: rank 10 after the change. Before, no session row in the top 10. Its
transcript, `observations/archived/20260620T052754-69bf.md`, now reaches the top
10 but not the top 3. Its label is unchanged.

Label-gap misses, unchanged and not labelled: `live-03`, `05`, `14`, `15`, `16`,
and `19`. They are not marked unanswerable.

Ten recorded queries, top 3 before and after (paths under `observations/`):

- curator cadence
  - before: `pending/20261031T163000-11ab7a5b.md#24`, `pending/20261031T180001-c5ec48dd.md#123`, `archived/20260410T133417-89cb.md`
  - after: `pending/20261031T180001-c5ec48dd.md#123`, `pending/20261031T163000-11ab7a5b.md#24`, `archived/20260410T133417-89cb.md`
- nas restart
  - before: `archived/20260813T010858-f86c.md`, `archived/20261014T134048-7d7990c9.md`, `archived/20260711T231155-249a.md`
  - after: `archived/20260813T010858-f86c.md`, `archived/20261011T050311-edfc5c37.md`, `archived/20261014T134048-7d7990c9.md`
- traefik
  - before: `pending/20261101T040000-e62c60b2.md#19`, `pending/20261101T044500-1468afff.md#41`, `pending/20261031T180001-c5ec48dd.md#75`
  - after: `pending/20261101T044500-1468afff.md#27`, `pending/20261031T224501-5ba2c949.md#108`, `pending/20261101T040000-e62c60b2.md#19`
- backup disk
  - before: `archived/20260714T020908-bcd2.md`, `archived/20261015T053659-bd6f5e36.md`, `pending/20261026T225533-aaa7123d.md`
  - after: `pending/20261026T225533-aaa7123d.md`, `pending/20261030T181500-726c9f6d.md#2`, `pending/20261031T203001-75279057.md#10`
- codex rules
  - before: `pending/20261029T030217-c652ddeb.md`, `pending/20261101T195746-d618e45e.md#55`, `archived/20261009T022346-ff70227b.md`
  - after: `pending/20261101T195746-d618e45e.md#52`, `pending/20261029T030217-c652ddeb.md`, `pending/20261028T221204-1123b402.md`
- dotfiles cutover
  - before: `pending/20261029T030217-c652ddeb.md`, `pending/20261028T225249-155c788e.md`, `pending/20261029T143001-e3d0ebb8.md#68`
  - after: `pending/20261028T225249-155c788e.md`, `pending/20261029T030217-c652ddeb.md`, `pending/20261029T143001-e3d0ebb8.md#68`
- transcript harvest
  - before: `pending/20261027T185110-902acaff.md`, `archived/20260529T012325-572e.md`, `pending/20261027T185033-28faa7ad.md`
  - after: `pending/20261027T061149-7d7f181f.md`, `archived/20260529T012325-572e.md`, `archived/20260529T020216-658a.md`
- sync schedule
  - before: `pending/20261101T163715-e7dcefa3.md#22`, `pending/20261101T195746-d618e45e.md#13`, `pending/20261027T174313-bf965675.md`
  - after: `pending/20261027T174313-bf965675.md`, `pending/20261101T195746-d618e45e.md#8`, `pending/20261101T163715-e7dcefa3.md#144`
- stale article ttl
  - before: `pending/20261027T174313-bf965675.md`, `pending/20261101T044500-1468afff.md#29`, `archived/20260905T153638-604ad3d6.md`
  - after: `pending/20261027T174313-bf965675.md`, `pending/20261025T020639-5d2d7603.md`, `pending/20261028T024940-a8f6ab4f.md`
- observation pending
  - before: `archived/20260905T153638-604ad3d6.md`, `archived/20260412T220946-01c3.md`, `archived/20260411T054929-110c.md`
  - after: `archived/20260410T230002-3049.md`, `archived/20260412T220946-01c3.md`, `archived/20260411T054929-110c.md`

Diffs:

- File set changed for seven queries: backup disk, codex rules, nas restart,
  observation pending, stale article ttl, traefik, and transcript harvest. Order
  only changed for curator cadence, dotfiles cutover, and sync schedule.
- Every locator list changed. Rows now name the matched message in the winning
  chunk, so a `#N` can differ from the earlier whole-file row. Excerpts are chunk
  text, so they can include neighbouring messages. Some excerpts are now a
  neighbouring line, not the line that matched.
- Mechanism: a file scores by its best chunk. A short chunk with the query
  terms can outrank a long file whose matching turn is in a 1,024-character chunk
  with other turns. A file that matched only across messages can lose its place.
  I did not read every transcript to explain each individual row. The rows
  above are the measured result.

Timings, median of 3 runs after 1 warm-up, on the copy (`KB_CONTENT`):

| Command | Before | After |
|---|---|---|
| `kb evidence curator cadence --kind transcript`, warm | 1.48 s | 1.34 s |
| `kb recall sync schedule`, warm | 1.70 s | 1.57 s |
| `kb evidence curator cadence --kind transcript`, cold (cache rebuilt) | 13.5 s | 14.7 s |
| Peak RSS, warm evidence | 127 MB | 134 MB |
| Peak RSS, cold evidence | 241 MB | 243 MB |
| Cache file size | 48.6 MB | 49.2 MB |

Timings are reported, not gated. The cold run includes the one-time rebuild after
the fingerprint changed.

Checks:

- `just check` passed at `00a29db`: 1,748 tests, 91.49% coverage.
- `just eval` exited 0. Both curated sets: acceptance met.
- New tests: chunk metadata, grouping, eligibility barriers, split pieces,
  locators (including a match in a later message and a half-of-terms rule),
  date-bounded rows, a long transcript with one relevant turn ranking above a
  short loosely related transcript, and the equivalence of cache and document
  paths over every fixture corpus and date filter.
- Not checked: whether the new long-transcript test fails on `9293bf5`. The
  earlier version of the test, with a two-term short transcript, failed on this
  code and was changed to a loosely related one-term transcript.

Open:

- Live acceptance is not met. The rank change moved `live-06` from 2 to 4 and
  `live-13` from no hit to 10. This is the measured effect; no label or case was
  changed.
- Row date: the matched message's date, not the first contributing message's
  date. Confirm or change.
- BM25 length normalization still favours short chunks. Probe: a 35-character
  transcript holding 2 of 3 query terms outranked a chunk of about 1,000 characters
  holding all 3. The chunk unit has the same length bias that the plan named as the
  problem. Not changed.
- Cold rebuild took 1.1 s longer. The cache grew by 0.6 MB.

## Session retrieval 5c-ii-c: corpus statistics and BM25+ (2026-11-01)

Identity:

- Content: `/home/agude/Knowledge`, `main` at `40dfe94`, clean. Measured on one
  `cp -a` copy at
  `/tmp/claude-1000/-home-agude-Projects-knowledge-base-core/2dccb1a3-568b-4b80-963c-6c441f48d2df/scratchpad/knowledge`.
  No cache was written to Knowledge.
- Live set: `notes/eval-live.json`, sha256 `5555b503...`, unchanged since the 6a
  baseline.
- Synthetic set: `notes/eval-synthetic-curated.json`, sha256 `d00af21c...`.
- Fixture: `tests/fixtures/session-recovery-v1/`, unchanged.
- Code before: `dev-cache` at `ce62031`, which is the 5c-ii-b record above.
- Code points measured, all on the same copy:
  - `ce62031`: baseline.
  - `7915614`: step 1, corpus statistics.
  - `ded76e7`: step 1 and step 2, BM25+ with delta 1.0 for evidence only.
- Code after: `6380691` (test rewrites), and the commit that records this section.

Built:

- `search.rank` takes `groups`, `classes`, and `delta`. Their defaults give the
  plain BM25 that curated recall uses.
- Document frequency and the document count count distinct groups. For
  evidence, a group is a transcript or an evidence file. A transcript counts once
  for a term when any of its scored chunks holds the term. Date bounds still
  apply, because only the scored chunks are units.
- The average length is taken per class. Chunks average with chunks and whole
  files with whole files.
- Evidence uses `DELTA = 1.0`, the BM25+ lower bound. Each held term adds its IDF
  once. Curated recall keeps 0.
- `just eval` is byte-identical to `ce62031` at each code point, apart from the
  trailing exit line the shell adds.
- Test changes: the long-transcript test was rewritten. It fails at `9293bf5`.
  The 35-character probe is a strict xfail.

Results. Live rows are the session rows that recall prints, top 3 unless noted. Live MRR is the mean of 1/rank over all 20 cases, with 0 for a
case that has no rank. Live hit@10 counts a rank of 10 or less.

| Measure | ce62031 | 7915614 (step 1) | ded76e7 (step 1 + 2) |
|---|---|---|---|
| Live, sessions: top 3 (of 20) | 12 | 12 | 13 |
| Live, sessions: hit@10 | 14 | 13 | 13 |
| Live, sessions: MRR | 0.509 | 0.529 | 0.533 |
| Live, sessions: characters per query | 480 | 482 | 484 |
| Live, combined: session top 3 (of 20) | 12 | 12 | 13 |
| Live, combined: session hit@10 | 14 | 13 | 13 |
| Live, combined: session MRR | 0.510 | 0.529 | 0.533 |
| Live, combined: characters per query | 476 | 480 | 477 |
| Fixture, sessions: hits | 4 of 4 | 4 of 4 | 4 of 4 |
| Fixture, sessions: false positives | 0 of 2 | 0 of 2 | 0 of 2 |
| Fixture, sessions: characters per query | 145 | 145 | 145 |
| Fixture, combined: characters per query | 126 | 126 | 126 |
| Synthetic-curated, curated: top 3 | 5 of 5 | 5 of 5 | 5 of 5 |
| Synthetic-curated, sessions: hits | 0 of 5 | 0 of 5 | 0 of 5 |
| Synthetic-curated, sessions: characters per query | 471 | 471 | 472 |
| Synthetic-curated, combined: session hits | 0 of 5 | 0 of 5 | 0 of 5 |
| Synthetic-curated, combined: characters per query | 323 | 319 | 323 |

Live misses that are label gaps, not ranking: `live-03`, `live-05`, `live-14`,
`live-15`, `live-16`, and `live-19`. They have no rank at any code point, and
their labels are unchanged.

`live-06` and `live-13`:

- `live-06`: rank 4 at `ce62031`, rank 4 at `7915614`, rank 3 at `ded76e7`, in
  both modes.
- `live-13`: rank 10 at `ce62031` in sessions mode and rank 8 in combined mode.
  No rank at `7915614` or `ded76e7`. Step 1 removed it from the top 10. Its label
  is unchanged. The cause is not analyzed.

Per-case ranks. Session rank in the session list, and in combined mode the
session rank that combined prints. `-` means no rank:

| Case | Sessions: ce62031 | Sessions: 7915614 | Sessions: ded76e7 | Combined: ce62031 | Combined: 7915614 | Combined: ded76e7 |
|---|---|---|---|---|---|---|
| live-01 | 1 | 1 | 1 | 1 | 1 | 1 |
| live-02 | 2 | 1 | 1 | 2 | 1 | 1 |
| live-03 | - | - | - | - | - | - |
| live-04 | 2 | 2 | 2 | 2 | 2 | 2 |
| live-05 | - | - | - | - | - | - |
| live-06 | 4 | 4 | 3 | 4 | 4 | 3 |
| live-07 | 1 | 1 | 1 | 1 | 1 | 1 |
| live-08 | 1 | 1 | 1 | 1 | 1 | 1 |
| live-09 | 1 | 1 | 1 | 1 | 1 | 1 |
| live-10 | 1 | 1 | 1 | 1 | 1 | 1 |
| live-11 | 1 | 1 | 1 | 1 | 1 | 1 |
| live-12 | 1 | 1 | 1 | 1 | 1 | 1 |
| live-13 | 10 | - | - | 8 | - | - |
| live-14 | - | - | - | - | - | - |
| live-15 | - | - | - | - | - | - |
| live-16 | - | - | - | - | - | - |
| live-17 | 1 | 1 | 1 | 1 | 1 | 1 |
| live-18 | 3 | 3 | 3 | 3 | 3 | 3 |
| live-19 | - | - | - | - | - | - |
| live-20 | 2 | 2 | 2 | 2 | 2 | 2 |

Ten recorded queries, top 3 at each code point, paths under `observations/`
(`kb evidence QUERY --kind transcript` on the copy):

| Query | ce62031 top 3 | 7915614 top 3 | ded76e7 top 3 | Diff |
|---|---|---|---|---|
| curator cadence | pending/20261031T180001-c5ec48dd.md#123<br>pending/20261031T163000-11ab7a5b.md#24<br>archived/20260410T133417-89cb.md | pending/20261031T180001-c5ec48dd.md#123<br>pending/20261031T163000-11ab7a5b.md#24<br>archived/20260410T133417-89cb.md | pending/20261031T180001-c5ec48dd.md#123<br>pending/20261031T163000-11ab7a5b.md#24<br>archived/20260410T133417-89cb.md | none |
| nas restart | archived/20260813T010858-f86c.md<br>archived/20261011T050311-edfc5c37.md<br>archived/20261014T134048-7d7990c9.md | archived/20260813T010858-f86c.md<br>archived/20261011T050311-edfc5c37.md<br>archived/20261014T134048-7d7990c9.md | archived/20260813T010858-f86c.md<br>archived/20261011T050311-edfc5c37.md<br>archived/20261014T134048-7d7990c9.md | none |
| traefik | pending/20261101T044500-1468afff.md#27<br>pending/20261031T224501-5ba2c949.md#108<br>pending/20261101T040000-e62c60b2.md#19 | pending/20261101T044500-1468afff.md#27<br>pending/20261031T224501-5ba2c949.md#108<br>pending/20261101T040000-e62c60b2.md#19 | pending/20261101T044500-1468afff.md#27<br>pending/20261031T224501-5ba2c949.md#108<br>pending/20261101T040000-e62c60b2.md#19 | none |
| backup disk | pending/20261026T225533-aaa7123d.md<br>pending/20261102T010715-e9da9aab.md#22<br>pending/20261030T181500-726c9f6d.md#2 | pending/20261026T225533-aaa7123d.md<br>pending/20261102T010715-e9da9aab.md#22<br>pending/20261030T181500-726c9f6d.md#2 | pending/20261026T225533-aaa7123d.md<br>pending/20261102T010715-e9da9aab.md#22<br>pending/20261030T181500-726c9f6d.md#2 | none |
| codex rules | pending/20261101T195746-d618e45e.md#52<br>pending/20261029T030217-c652ddeb.md<br>pending/20261028T221204-1123b402.md | pending/20261101T195746-d618e45e.md#52<br>pending/20261029T030217-c652ddeb.md<br>archived/20260828T035825-5fefb261.md | pending/20261101T195746-d618e45e.md#52<br>pending/20261029T030217-c652ddeb.md<br>archived/20260828T035825-5fefb261.md | step 1 |
| dotfiles cutover | pending/20261028T225249-155c788e.md<br>pending/20261029T030217-c652ddeb.md<br>pending/20261029T143001-e3d0ebb8.md#68 | pending/20261028T225249-155c788e.md<br>pending/20261029T030217-c652ddeb.md<br>pending/20261029T143001-e3d0ebb8.md#68 | pending/20261028T225249-155c788e.md<br>pending/20261029T030217-c652ddeb.md<br>pending/20261029T143001-e3d0ebb8.md#68 | none |
| transcript harvest | pending/20261027T061149-7d7f181f.md<br>archived/20260529T012325-572e.md<br>archived/20260529T020216-658a.md | pending/20261027T061149-7d7f181f.md<br>archived/20260529T012325-572e.md<br>archived/20260529T020216-658a.md | pending/20261027T061149-7d7f181f.md<br>archived/20260529T012325-572e.md<br>archived/20260529T020216-658a.md | none |
| sync schedule | pending/20261027T174313-bf965675.md<br>pending/20261101T195746-d618e45e.md#8<br>pending/20261101T163715-e7dcefa3.md#144 | pending/20261031T180001-c5ec48dd.md#163<br>pending/20261101T195746-d618e45e.md#8<br>pending/20261027T174313-bf965675.md | pending/20261031T180001-c5ec48dd.md#163<br>pending/20261101T195746-d618e45e.md#8<br>pending/20261027T174313-bf965675.md | step 1 |
| stale article ttl | pending/20261027T174313-bf965675.md<br>pending/20261025T020639-5d2d7603.md<br>pending/20261028T024940-a8f6ab4f.md | pending/20261027T174313-bf965675.md<br>pending/20261025T020639-5d2d7603.md<br>pending/20261028T024940-a8f6ab4f.md | pending/20261027T174313-bf965675.md<br>pending/20261025T020639-5d2d7603.md<br>pending/20261101T044500-1468afff.md#27 | step 2 |
| observation pending | pending/20261102T012215-dc8d3bf8.md#102<br>pending/20261102T012215-532736a7.md#37<br>archived/20260412T220946-01c3.md | pending/20261102T012215-dc8d3bf8.md#102<br>pending/20261102T012215-532736a7.md#37<br>archived/20260412T220946-01c3.md | pending/20261102T012215-dc8d3bf8.md#102<br>pending/20261102T012215-532736a7.md#37<br>archived/20260412T220946-01c3.md | none |


Timings. Warm runs are the median of 3 after 1 warm-up. Cold runs delete the
cache before each of 3 runs, with no warm-up, and take the median:

| Command | ce62031 | 7915614 (step 1) | ded76e7 (step 1 + 2) |
|---|---|---|---|
| Warm `kb evidence curator cadence --kind transcript` | 1424 ms | 1351 ms | 1409 ms |
| Warm `kb recall "sync schedule"` | 1704 ms | 1623 ms | 1700 ms |
| Cold `kb evidence curator cadence --kind transcript` | 13599 ms | 14133 ms | 13579 ms |

The first step 1 run, before the rerun in the table, gave warm evidence 1508 ms,
warm recall 1860 ms, and cold 13918 ms. Timings vary by 5 to 10 percent between
runs. The timings are reported, not gated. Peak RSS was not measured in this
section.

Checks:

- `just check` at `6380691`: 1,754 passed, 1 xfailed, 91.51% coverage. Each
  ranking commit passed `just check` before it was committed. Step 1 passed with
  1,752 tests, and step 2 with 1,754.
- `just eval` at `6380691`: exit 0, `acceptance: met` for both fixture sets, and
  output identical to `ce62031` apart from the trailing exit line. Checked at each
  ranking commit.
- Long-transcript test, rewritten: fails at `9293bf5` and passes at `6380691`.
  Output at `9293bf5`:

  ```text
  >       assert [item.path for item in items] == [
          "observations/archived/long.md#21",
          "observations/archived/short.md#1",
        ]
  E       AssertionError: assert ['observation...d/long.md#21'] == ['observation...d/short.md#1']
  E         At index 0 diff: 'observations/archived/short.md#1' != 'observations/archived/long.md#21'
  ```

- 35-character probe: strict xfail with the reason in the test. It fails at
  `ce62031`, at `ded76e7`, and at `6380691`. The short chunk ranks first at each
  code point, so the length bias is not changed. Its expected order was fixed
  before it was run: the three-term chunk first.

Open:

- Acceptance is the user's decision. Live top 3 moved from 12 to 13 of 20.
  `live-13` is unranked at both code points after step 1.
- `live-13`: its cause is not analyzed. It lost its rank at step 1, the change to
  document frequency for transcripts.
- The 35-character probe is still a strict xfail. BM25 length normalization
  favours a short chunk with two of three terms when the third term is common.
  The BM25+ bound does not change that case.
- Title tokens are still part of every chunk's length and frequency. Document
  frequency now counts each transcript once, but title tokens still add length
  to each chunk. Not changed.
- Row date: the matched message's date. `plan.md` now says so.
- Windows is not checked.

## Usage report baseline (2026-11-01, revised 2026-11-02)

`just usage` reads the local Claude Code and Codex stores, read-only. The first
baseline was run at `dev-cache` `0412c09`. This revision is the A5 run, after the
usage report excluded every output that does not belong to its kb call. The full
`--list` output contains query text, so it is kept only in the session scratchpad
and is not in the repository.

Store date ranges (record timestamps):

- Claude Code: 217 transcript files (main and subagent), 0 unreadable, 193 kb calls,
  records 2026-10-07 to 2026-11-02.
- Codex: 1232 rollout files, 0 unreadable, 496 kb calls, records 2026-08-17 to
  2026-11-02.

The stores grow during a session, so these counts are from one run on 2026-11-02.

Recall tags (410 recalls): excluded-shared 333, excluded-incomplete 21,
excluded-batch 2, excluded-unsupported 2, no-curated-match 3, pre-block 49. Excluded
recalls are 358 of 410, and only 52 recalls have usable output. The character mean
covers those 52. No recall lacks a paired result (no_output 0).

Causes of the shared exclusions, counted over all kb calls in the stores (every
subcommand, not only recall):

- Codex exec scripts with more than one command literal: 261 kb calls.
- One command whose line runs several kb calls, or a kb call that shares its line with
  a pipeline or another command: Codex 94 kb calls, Claude Code 103 kb calls.

Weekly metrics:

```text
week      recalls  recalls_excluded  no_output  with_session_row  session_row_reads  evidence_after_recall  gap_after_recall  mean_chars
2026-W44  400      348               0          0                 0                  31                     0                 1732
2026-W45  10       10                0          0                 0                  3                      0                 n/a
```

Reading the revised baseline:

- The first baseline counted 405 recalls and gave a character mean of 11585 for
  2026-W44. Its outputs included output that belonged to other calls in the same
  script or command. The revision drops those, so the earlier mean is not comparable.
- No usable recall after the From sessions block shipped showed session rows. Every
  session-row metric is zero, so this baseline does not measure the block.
- Excluded recalls are the main limit. Most are Codex exec scripts that run `kb recall`
  beside other commands, usually through `Promise.allSettled`. Of the 188 such scripts
  that hold a recall, 21 print `{i, status, value}` results and 23 print `{i, result}` or
  `{index, result}`, where the position `i` names the command. The rest print
  `{status, value}` without a position, a truncation warning, or free text. Claude Code
  exclusions are lines that chain commands with `&&` or pipe into `head`.
- Decision (user, 2026-11-02): positional batch results are not decoded. Decoding them
  would raise usable recalls from 52 to about 95 of 410, and needs a pattern match on
  JavaScript that the agent writes anew for each call. The report ships with its
  exclusion counts. If the measurement window needs more data, the alternative is a
  kb-side log: `kb recall` appends its time, query, and printed locators to a file in
  the content git directory. That changes the "measure from raw sessions" decision and
  needs approval before it is built.
- The `reads_after_no_curated` metric is removed. It was zero by construction.

## Pre-merge addendum A2: transcript parts stored once (cache format 4) (2026-11-02)

- Change: the cache holds one `Entry` record per file, pickled directly.
  A transcript stores its parts (message or split piece, with timestamp, size,
  and body tokens). Chunks are formed from the parts by `chunks.group`, the same
  rule as `chunks.chunks`. Formerly the tokens were stored three times: file body,
  message bodies, and chunk bodies. `chunks.visible` and `search.evidence_unit`
  are gone. `FORMAT` is 4.
- Content: `~/Knowledge` at `deac4944f31d6ed6927e1a90efffc66b269021dc` for every
  run in this section. Two thousand nine hundred seventy-one evidence files.
- Method: `measure.py` in the session scratchpad. Cold refresh deletes the cache
  file before each run. Warm timings are the median of 3 runs after 1 warm-up.
  Commands ran with `python -m kb` from this repository. Before: source at
  `fc18adc`, from `git archive`. After: the working tree at this commit.
  `KB_CONTENT` points at `~/Knowledge`.

| Measure | Before (format 3) | After (format 4) |
|---|---|---|
| Cache file size | 51,275,955 bytes (51.3 MB) | 22,361,791 bytes (22.4 MB) |
| `pickle.load` of the cache, median | 0.349 s | 0.165 s |
| Cold refresh, 3 runs | 13.36, 12.68, 12.84 s | 11.66, 11.05, 11.04 s |
| `kb evidence curator cadence --kind transcript`, warm median | 1.351 s | 0.894 s |
| `kb recall curator cadence` (curated hit), warm median | 2.082 s | 1.570 s |

- The 0.59 s validation pass (`_from_tuple`) is gone. The format 4 cache
  unpickles the records directly.
- Warm query times did not get worse, so chunk tokens are not memoized per
  process. `chunks.group` builds each query's chunk bodies from the parts.
- `just eval --mode curated|sessions|combined` on the fixtures and on
  `notes/eval-live.json` with `~/Knowledge`: byte-identical to the baseline.

## Pre-merge addendum A3: one recall selection for output and evaluation (2026-11-02)

- Change: `recall.select` returns the rows that recall shows, and `answer()` formats
  them. Combined evaluation takes its session rows from that selection. Before this
  change, combined evaluation always used the From sessions rows. With no curated
  match, recall prints transcripts under Evidence, so a pending transcript that matched
  a query was missing from combined evaluation. It was excluded as an Uncurated row, and
  the Evidence fallback that prints it was never scored. The new test
  `test_combined_mode_scores_the_pending_transcript_that_recall_prints_as_evidence`
  fails on `fc18adc` and passes after this change.
- Combined-mode diff: none. `just eval --mode combined` output is byte-identical on the
  fixtures and on `notes/eval-live.json` with `~/Knowledge`, at Knowledge
  `deac4944f31d6ed6927e1a90efffc66b269021dc`. The two unanswerable fixture cases have no
  curated match, and no transcript row matches them, so they print no evidence rows. The
  other four fixture cases have curated matches, and their combined rows did not change.
- Curated and sessions modes: byte-identical, fixtures and live.
- Recall output: 12 queries, each with and without `--no-sessions`, on `~/Knowledge`.
  The 24 outputs are byte-identical before and after.
- Load count: one `token_cache.load` per selection, over the directories that the shown
  blocks read.

## Session retrieval closeout (2026-11-02)

- Branch `dev-cache` rebased onto `main` at `11f17da`, which merged `dev-windows`.
  CI run 41494376425 at `4922d7e` passed every job: lint, type-check, the package
  check, tests on Python 3.11 to 3.15, and the Windows test job (13 min). This is
  the first Windows run of the token cache.
- Local `just check` at `4922d7e`: 1,913 passed, 92.00% coverage. `just eval` in
  curated, sessions, and combined modes is byte-identical to the pre-merge baseline
  taken at `669222e`.
- Audit rates: not measured. Commit 6b (live measurements, construction-loss audit,
  live recovery set) was dropped as a pre-ship step (user, 2026-11-01). It runs
  later only if the usage report shows frequent recovery reads.
- Post-review fixes after the rebase: Codex result objects whose `output` starts
  with the truncation warning are excluded as incomplete (302 such records in the
  local store); shell-call extraction ignores heredoc bodies and comments, and
  pops a file-descriptor digit only when it touches the redirection; the
  evaluation row verdict uses the acceptance criterion; the cache stores only the
  `source`, `created`, and `context` scalars.


## Fact storage pilot, 2026-12-22

The proposed rate of 18,000 files per year extrapolates destinations
from an earlier review. A destination can represent several facts or
share one fact with other destinations. Treat these sizes as scenarios.

A single macOS run in temporary local Git repos created synthetic Markdown
facts, 10% open and 90% immediately archived, with one generated batch ID.
Each held a short synthetic claim and one source. Seconds of wall time
include local filesystem effects and concurrent work. No network, real
content, long Git history or host deployment was involved.

| Files | Git status | Index listing | List open records | Parse and check graph | First local push | Full checkout |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 18,000 | 0.024 | 0.008 | 0.147 | 1.612 | 0.119 | 0.939 |
| 90,000 | 0.190 | 0.021 | 1.209 | 13.829 | 0.342 | 4.709 |
| 180,000 | 0.698 | 0.041 | 2.869 | 29.033 | 12.186 | 16.915 |

The measurements used Git status, ls-files -s, the Python records reader
and graph validator, push to a scratch bare origin and checkout-index.
The reader checked parent directories per file in the initial run. The
implementation now checks the directory once per enumeration and skips
graph scans on ordinary pushes with no changed facts. These measurements
are for the initial implementation. They exclude recall scoring, network
sync latency, Windows and Linux. Time a representative deployment before
assuming that a full graph walk is cheap.

A separate editorial exercise reviewed excerpts from 20 notes and 20
short conversations cited in the private wiki. Source selection favored
items already incorporated and conversations of at most 16 messages.
Examples included an explicit correction, an already implemented project
change, a short-lived operational problem and advice that could easily be
mistaken for a preference. Use separate evidence links for confirmation
and ask whether a proposed change already reached its owner. This exercise
does not measure prevalence, omissions or accuracy against independent
labels. Keep private examples and case annotations outside this repository.

A second local run at 18,000 synthetic records took 0.078 s to enumerate
the open records and 0.907 s to validate the graph after the directory
change. Checking a subsequent observation-only delta against the local
upstream revision took 0.005 s. Single runs do not isolate the effect of
cache state. No performance threshold was applied.

Manual provisional coding found 27 candidate claims across 20 notes
(13 wiki, six project, six skill and two document candidates), and 12
across 20 conversations (eight wiki, three project and one document).
One note and ten conversations yielded zero candidates. Four inputs
spanned owners. Candidate counts include prior claims worth confirming
and already delivered work. They are not a queue length or projection.
