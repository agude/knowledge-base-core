# knowledge-base

`kb` lets LLM agent sessions read and search a knowledge base: curated
articles and source documents, and the observations and questions behind them.
`recall`, `read`, `map`, `questions`, and `evidence` are read-only. `kb observe`
records an observation, `kb gap` records an open question, and `kb sync` can
record finished Claude Code, Codex, Goose, and Antigravity transcripts. `kb lint`,
`kb edit`, and `kb resolve` provide curator checks and explicit
updates.
`kb curate` runs resumable batches: `start` synchronizes with `origin`, and
`finish` validates a batch, commits it once, and pushes it. The content
pre-commit hook, `kb hook pre-commit`, checks every content commit. `kb setup`
configures a machine and installs that hook, and `kb doctor` names each problem
with its fix.

## Installation

Use [uv](https://docs.astral.sh/uv/) to install a
[release tag](https://github.com/agude/knowledge-base-core/tags) over HTTPS.
You can install `kb` without an SSH key or a local source checkout.
`kb` is not on PyPI.

**On Windows, follow the [PowerShell instructions](#windows)** for both
first installs and upgrades.

On macOS and Linux, replace `vX.Y.Z` with the tag you want. For a first
install, replace `PATH` with the path to your local content repository.
For an upgrade, run `kb setup` without `--content PATH` to keep that path.

```sh
uv tool install --reinstall --refresh git+https://github.com/agude/knowledge-base-core@vX.Y.Z
kb setup --content PATH
kb --version
kb doctor
```

- The installed `kb` is a copy of the release, not a link to a checkout. A
  source change takes effect only after a reinstall.
- To upgrade, rerun the install command for your platform with the new tag.
  `uv tool upgrade` keeps the tag you installed.
- Run `kb setup` after every install. It refreshes the content repository's
  hook and the packaged skills. `kb doctor` compares the installed skills with
  the installed package, not with a source checkout.
- Upgrade `kb` on every machine before any machine writes a new content
  format. `kb` has no forward-compatibility machinery.

## Usage

```sh
kb recall QUERY...    # find the curated sections that answer a query
kb read LOCATOR...    # print the text that each locator names
kb map [PATH...]      # list the articles under each PATH, with their sections
kb questions [--context PATH] [--all] [--limit N]
kb evidence QUERY... [--kind KIND] [--since DATE] [--until DATE] [--limit N]
kb lint [PATH...] [--strict]  # check articles before publication
kb lint --stale [N]           # list the oldest dates in Status and Open items
kb edit {replace,append,insert,move,remove,sub} ...  # place section text in an article
kb resolve QUESTION --answer TEXT [--destination LOCATOR | --obsolete]
kb curate {start,status,next,complete,amend,defer,drop,finish} ...
kb observe --title TITLE --body TEXT  # record an observation and commit it
kb gap --title TITLE --body TEXT --context PATH  # record a question and commit it
kb sync [--status | --no-push | --dry-run]  # harvest transcripts and sync content
kb --help             # every command
```

Locators look like `knowledge/infra/nas.md#2` (an H2 section), `#1.1` (an H3
section), `#top` (the prose before the first H2), `#title`, or a bare path. Every
locator that `recall` and `map` print is accepted by `read` unchanged.
Curated headers in `kb read` and `kb recall` show the article's
`updated` date or the `synced` date for a file under `sources/`.
An article without an `updated` date shows a header such as
`knowledge/infra/nas.md#2 | Power loss | updated unknown`.
When the displayed text contains dated facts, the header also shows the
oldest `as of YYYY-MM-DD` date. Use the date beside each fact to judge
whether it is still current.

The content repository comes from the `KB_CONTENT` environment variable, or
from `content = "PATH"` in `config.toml`. That file is
`$XDG_CONFIG_HOME/kb/config.toml`, or `~/.config/kb/config.toml` without
`XDG_CONFIG_HOME`, and `%LOCALAPPDATA%\kb\config.toml` on Windows.

### `kb recall` matching

`kb recall` ranks curated sections by BM25. A section normally needs at
least half the distinct query terms. If a term occurs nowhere in the
searched articles and a section matches only in body text, the matched
terms must also account for at least half the query's total inverse
document frequency. This limits incidental matches on common words when
a name is missing. Matches in titles, aliases or headings keep the usual
term count rule. Evidence search uses its existing matching rules.

A curated result can include
matching pending observations and open questions under `Uncurated (pending,
not yet verified)`. Curated results never scan archived observations or
resolved questions. When there is no curated result, recall searches all
observations and questions and shows the best matches as evidence. Each row
shows its locator, date, kind, and title or excerpt. An addressable harvested
message uses `PATH#N`; older transcripts without addressable messages keep a
file locator.

After the Uncurated block, a curated result also prints up to three matching
session transcript rows, from pending and archived transcripts, under `From
sessions (raw, unverified, may be superseded):`. Each row shows its locator,
date, and a match excerpt of at most 86 characters. Recall never adds a
reply preview, even in the evidence fallback. A transcript that already
appears under Uncurated is left
out. The block is omitted when no session row matches, and when no curated
section matches, because the evidence list already holds the sessions.
`--no-sessions` omits the block. Curated sections are the same with or without
it.

`--in PATH` scopes curated files and observations by their content paths. If
the scope is under `knowledge/` or `sources/`, questions are selected by
context instead: a question matches when its context is the same area, an
ancestor, or a descendant. Other scopes filter questions by their storage
paths. Observation scope continues to use storage paths, so `--in
knowledge/infra` can include a question about that area but excludes stored
observations. Evidence files excluded by storage path are not read; questions
selected by context must be read to inspect that field.

Query words and curated section words are matched the same way:

- Words are lowercased, and English stopwords are dropped.
- Dates, paths, flags, and negation words such as `not` are kept.
- Other words are Porter-stemmed, so `backups` matches `backup`.
- A derived noun maps to its base verb before stemming, so `retention` matches
  `retained`. The table is in `src/kb/derivations.py`.
- A flag such as `--rename` is indexed under the whole flag and under its bare
  word, so a query for `rename` finds it.
- A numeric identifier such as `50-59` or `192.168.1.10` is matched whole, and
  its parts also match. A query for `50-59` finds only sections that contain
  that identifier, and a query for `50 59` finds sections that contain the parts.

### `kb questions`

`kb questions` lists open questions by default. `--all` includes resolved
questions, and `--limit N` selects how many rows to print (default 20). The
header reports the total number of matches before the limit. Rows show the
question locator, creation date, status, stored context, and title; use
`kb read LOCATOR` to inspect the question body.

`--context PATH` selects questions whose context is that area or one of its
descendants. A shorthand such as `infra` is read as `knowledge/infra`. Contexts
may name an area that does not exist yet, including a deleted article. Deleted
paths remain visible and filterable as stored; the command does not infer a
moved article's new location. Missing or unsafe stored contexts display as `-`
and appear only in an unfiltered listing. Existing question files are not
rewritten. Rows sort by creation date, newest first, then by content-relative
path; invalid or missing dates sort last.

```sh
kb questions
kb questions --context infra --limit 10
kb questions --context knowledge/projects/shapez2/routing.md --all
```

### `kb evidence`

`kb evidence` searches pending and archived observations, transcripts, and
open and resolved questions, even when curated knowledge matches. Kinds are
`observation`, `transcript`, `open-question`, and `resolved-question`;
`--kind` restricts the search to one. Date bounds use strict `YYYY-MM-DD`
values and include both endpoints. Files use the valid date portion of
`created`. Addressable harvested messages use the message timestamp's UTC
date. Records with unknown dates are excluded when a date bound is present.

Kind and date filters are applied before ranking, so they change BM25 corpus
statistics and can change result order. No order is promised to stay the same
across different filters. Results are limited to five by default; `--limit N`
accepts any positive count. Each result is a file locator or, for a qualifying
addressable transcript message, `PATH#N`. `kb read` accepts the printed locator
unchanged. Legacy transcripts that lack addressable message metadata keep file
locators.

When `kb evidence` matches a numbered user message, the
same result can include `Reply (unverified, may be outdated)`, a second readable locator
and up to 160 characters of assistant text. The search score and date
belong to the original match. The reply adds no result slot. Session
evaluation credits either locator at that row's rank. Combined evaluation
follows `kb recall` and credits only the matched messages.

The search looks for the last assistant text before the next user
message, the end of the file or a date boundary. It skips stored shell
commands and raw JSON objects, and filters common progress messages by wording. This is a
heuristic. A reply may be incomplete, incorrect or superseded. Check the
full exchange with `kb read` before relying on it.

```sh
kb evidence "backup disk"
kb evidence --kind transcript --since 2026-10-01 --until 2026-10-31 "session transcript"
```

### `kb gap`

`kb gap` records an attributed question in
`questions/open/<YYYYmmddTHHMMSS>-<8 hex digits>.md` and commits only that
file with subject `Ask: TITLE`. The commit exists before the command reports
success. Other staged files stay staged, and unstaged files remain untouched.
The question stores `title`, `context`, `source: session`, `project`, `host`,
and `created` fields in that order.

All three options are required. Title and body follow the same rules as
`kb observe`; `--body -` reads UTF-8 text from standard input, drops a leading
byte-order mark, and stores CRLF line endings as LF. `--context` is the
best-known area that lacks knowledge. No `kb map` call is required, and the area
need not exist. Bare names resolve under `knowledge/`; content-relative paths
and unique filenames are accepted under `knowledge/` or `sources/`. Paths
use `/` separators, and the writer rejects blank, absolute or drive-letter,
traversal, fragmented, or control-character contexts. A missing or deleted path
is kept as a normalized literal; a shorthand is stored under `knowledge/`. The
context is metadata: the writer does not open context targets, and it stores an
external symlink as a literal path.

Before writing, `kb gap` checks the title, body, and canonical context for
possible secrets. A refusal identifies the detector and field (or body line)
without printing the secret; there is no override. The generated project, host,
timestamp, and random ID fields are not scanned. Locking uses the shared
`KB_LOCK_WAIT` policy documented for `kb observe`.

If the command is hard-terminated after publishing but before its commit,
inspect the content repository's `git status` before retrying. Deliberately
retain and commit, or remove, the uncommitted question first. The command does
not deduplicate retries. A handled staging or commit failure removes only the
new question and its staging, including edits made by a rejecting hook. If Git
prevents rollback, the command reports the failure and retains the question.
Inspect both its staged and working-tree contents before deciding to commit or
remove it, then retry.

```sh
kb gap --title "Where is the backup disk?" \
  --body "The backup disk location is not recorded." \
  --context knowledge/infra
kb questions --context infra
kb evidence --kind open-question "backup disk location"
kb read questions/open/20261027T120000-0123abcd.md  # use the file printed by kb gap
```

On success stdout is `Wrote: questions/open/<file>` and the exit status is 0.
Usage errors print the usage line. Other failures print nothing to stdout, use
the `gap:` prefix on stderr, and exit 1.

`kb observe` and `kb gap` use the current UTC time for both `created` and the
filename. Set `KB_NOW` to a timezone-aware ISO timestamp to fix that clock;
offsets are normalized to UTC. An invalid value refuses the command before
publication.

### Curation commands

`kb lint` is read-only and works without locks, Git, or network access.
`kb edit` leaves its edits in the worktree. `kb resolve` commits the question
move outside an open curation batch. Both use the shared writer lock and wait
according to `KB_LOCK_WAIT`,
which is a non-negative number of seconds and defaults to 30.

#### `kb lint`

```sh
kb lint [PATH...] [--strict]
kb lint --stale [N]
```

With no path, `kb lint` checks the fact records and their relationships
along with every Markdown article under `knowledge/`. Run `kb lint facts`
to check only the records and their links. Article paths can name one
article or a directory under `knowledge/`.
The command reports errors for missing or invalid
front matter, H1 and code-fence problems, missing local Markdown-link targets, and
unresolved fragments. It warns when an H2 repeats another H2 or contains a
date, and when `## Related` precedes another H2. Article and section length
are not checked.
External URLs, `mailto:`, and absolute paths
are not checked. A local link that escapes the content repository is an error.

`updated` must be a valid `YYYY-MM-DD` date. Lint warns once per legacy
`<!-- kb-section: ... -->` marker and once per legacy `sources`, `ttl`, or
`verified` field in front matter. An unclosed marker, malformed opener, or
text after the closing delimiter is a syntax error.

Write `as of YYYY-MM-DD` in plain text next to facts that change. Lint warns
about date-like text after `as of` that uses another format or gives an invalid
calendar date. It skips fenced and inline code.

Use named Markdown footnotes for Decisions entries, History entries, and
facts with an `as of` date. Write a reference such as `[^3gen-paid]` beside
the claim and put its definition after the last section. Indent continuation
lines by four spaces.

```markdown
The invoice is paid in full as of 2026-10-14.[^3gen-paid]

[^3gen-paid]: Receipt photo, Alex, 2026-10-14;
    observation `observations/archived/20261014T205754-bd258adc.md#3`.
```

A citation can use an inline-code `observations/archived/` locator relative to the content root, or plain
text `Alex, YYYY-MM-DD` for a fact Alex supplied. Observation locators may
include a numbered section or heading slug. Use the archived path during
curation too. Lint checks the pending copy if the archived file does not
exist yet. Lint reports a pending path as an error and prints the archived
path to use.
Lint reports undefined references, unused or duplicate definitions, and
unresolved observation locators. An observation locator written in a
definition without backticks is an error, because only inline-code locators
are checked; fenced examples and Markdown link targets are left alone. Place definitions outside blockquotes and
list items. Markdown links inside definitions use the
same checks as links in article prose. `kb read ARTICLE#SECTION` and
`kb recall` print the cited definitions after each displayed section.

Articles use Quartz Markdown, and pages link with wikilinks:
`[[file-name]]`, `[[file-name#Heading]]`, or `[[file-name|label]]`, with
`\|` in place of the pipe inside a table. Resolution follows Quartz's
`shortest` setting. A target that equals the file name of exactly one article
under `knowledge/` names that article. Any other target is a path under
`knowledge/`, with or without `.md`. Spaces read as hyphens. Lint reports a
wikilink that names no article, more than one article, or a heading that the
article lacks, using GitHub heading slugs. Block references (`#^id`) and
image or PDF targets are not checked. Markdown links stay valid.

`kb lint --stale [N]` lists up to N dates (20 by default) from H2 or H3
sections titled Status or Open items, regardless of capitalization.
Each row shows the locator, heading, and date, oldest first. If a date is
inside two matching sections, the row uses the H3 locator.

Each finding is printed as `PATH:LINE: error|warning: MESSAGE`, followed by a
summary such as `Lint: 2 errors, 1 warning in 4 file(s)`. A clean run prints
`Lint: 0 errors, 0 warnings in N file(s)`. The command exits 1 when it finds
an error or cannot read its input. Warnings alone exit 0. Deprecation warnings
have a `deprecated:` prefix. With `--strict`, lint reports and counts them as
errors. Usage errors print the usage line.

#### `kb edit`

```sh
kb edit replace LOCATOR < SECTIONS
kb edit append LOCATOR < PARAGRAPHS
kb edit insert ARTICLE --after FRAGMENT < SECTIONS
kb edit insert ARTICLE --before FRAGMENT < SECTIONS
kb edit move LOCATOR --after FRAGMENT
kb edit move LOCATOR --before FRAGMENT
kb edit remove LOCATOR
kb edit sub LOCATOR --old TEXT --new TEXT
```

The writer supplies the text; `kb edit` decides where it lands. `LOCATOR` is an
article under `knowledge/` with a numbered section, `ARTICLE#N` (an H2 with its
H3s) or `ARTICLE#N.M` (one H3). `replace`, `append`, and `sub` also take
`ARTICLE#top`, the lead between the H1 and the first H2. `FRAGMENT` is a
section number, or `top` with `--after` for a new first H2.

- `replace` swaps the whole section for the sections on stdin. The text must
  start with a heading of the same level. Several sections split one. To edit
  one entry or add a bullet mid-section, use `sub`.
  `replace` strips valid legacy section markers from stdin, including markers
  copied from `kb read`.
  With `#top`, the prose on stdin replaces the lead and the H1 stays. The text
  must not contain an H2 or H3. A leading copy of the article's own H1, as
  `kb read ARTICLE#top` prints it, is dropped; any other H1 is refused.
- `append` adds paragraphs to the end of the section's own text, before any
  H3 it holds, or to the end of the lead with `#top`. The text must not
  contain an H2 or H3.
- `insert` adds sections after or before an anchor. An H2 is placed relative
  to an H2. An H3 goes before or after an H3, or `--after` an H2 as its last
  H3.
- `move` takes a whole section to a new place under the same rules.
- `remove` deletes a whole section.
- `sub` replaces the one literal occurrence of `--old` in the section with
  `--new`. The search covers the section after its heading, H3s included, or
  the lead after the H1 with `#top`; it skips footnote definitions. `--old`
  must be nonempty and occur exactly once, or nothing is written. Either text
  may span lines, and `--new` may be empty. The edit must leave every H1, H2,
  and H3 unchanged; use `replace` to change the outline. To add a footnote,
  put its reference and definition in `--new`. The definition goes to the end
  of the article, so the match can be in the middle of a paragraph.

Section edits keep footnote definitions at the end of the article and remove
definitions whose last reference an edit removes. Include new definitions
with new references on stdin. To update a definition, supply it with the
existing label. Labels match case-insensitively. The new text applies to
every section that cites the label. You can also include its unchanged
definition when copying a section from `kb read`.

Text on stdin, and `--new`, is scanned for possible secrets before anything is
written. `sub` also scans the lines it changes as they read in the edited
article, because the words around `--new` can complete a secret. The text
must not start with `---`, contain an H1, or leave a code fence open. CRLF
input is normalized and written with the article's line ending. Outside the
edited prose and footnote definitions, lines keep their bytes. The edited
article is linted in memory, and an edit
that adds a lint error is refused. The file is replaced atomically under the
shared writer lock and left uncommitted.

Success prints `Edited: PATH`, then the locator and heading of each section the
edit wrote, starting with the one that holds its first line, one
`Renumbered: PATH#OLD -> #NEW | HEADING` line for each section whose number
changed, and any lint warning the edit added. A `sub` that only deletes text
prints the section that `LOCATOR` names. A missing section lists the
article's sections. Failures use the `edit:` prefix on stderr and exit 1.

#### `kb resolve`

```sh
kb resolve QUESTION --answer TEXT --destination LOCATOR
kb resolve QUESTION --answer - --destination LOCATOR
kb resolve QUESTION --answer TEXT --obsolete
```

`QUESTION` must resolve to one file under `questions/open/`. Supply exactly
one of `--destination` and `--obsolete`. An answered question's destination
must be a locator that `kb read` resolves under `knowledge/`, including a
valid section fragment. The command stores its canonical content-relative
locator. `--obsolete` marks a question that no longer needs an answer and does
not store a destination. `--answer -` reads UTF-8 text from standard input,
drops a leading byte-order mark, and stores CRLF line endings as LF; the answer
must contain non-whitespace text.

The resolved copy keeps the open question's filename under
`questions/resolved/`. It preserves the original text and appends `resolved`
and `resolution` front matter fields, plus a quoted `destination` field for
answered questions. It then adds `## Resolution (YYYY-MM-DD)` and the answer.
The command scans the destination and answer for possible secrets. A refusal
names the detector and either `at destination` or `at answer line N`, without
printing the secret.

`kb resolve` refuses a question outside `questions/open/`, an invalid
destination, or an existing resolved copy. It publishes the resolved file
atomically, then removes the open file. Outside an open batch it commits
only the question paths, under the shared writer lock. It refuses staged
changes to either question path. For an answered question, the destination
article must exist in HEAD and have no uncommitted changes. Commit or finish
the article first. During an open batch, `kb curate finish` includes the move
in the batch commit.

If Git rejects the commit and HEAD is unchanged, `kb resolve` unstages the
question paths, restores the open question, and removes the resolved copy.
If unstaging fails or the commit outcome is uncertain, the command preserves
the files and index for inspection. If the process is hard terminated between
publication and removal, both files remain and another `kb resolve` refuses the
existing resolved copy. Inspect the resolved copy, then remove the duplicate
open file manually before continuing.

Success prints
`Resolved: questions/open/<file> -> questions/resolved/<file>`. During an open
batch, it also prints `Not committed: kb curate finish <run id> will include it.`
Failures print nothing to stdout, use the `resolve:` prefix on stderr, and
exit 1. A usage error prints the usage line.

Example gap-to-resolution flow:

```sh
kb gap --title "Where is the backup disk?" \
  --body "The backup disk location is not recorded." \
  --context knowledge/infra
# Replace this example path with the Wrote path returned above.
kb resolve questions/open/REPLACE_WITH_FILE.md --answer "The disk is stored on the NAS." \
  --destination knowledge/infra/nas.md#1
kb questions --context infra
kb questions --context infra --all
```

#### Private fact deliveries

Each independent durable claim has a Markdown record with a stable
`fact:ID`. The observation remains the original evidence. The receiving
wiki, repository, skill or document owns the maintained answer. Fact
records are historical receipts. They stay out of ordinary recall.
Use `kb evidence` to search original messages, including ephemeral ones.

**Upgrade all writers before the first extraction.** Finish legacy batches
first. After verifying every host, the operator enables extraction by
committing this exact line in the content repository's `AGENTS.md`.

```text
Durable fact extraction is enabled. All writers support schema 4.
```

`kb curate next` shows extraction when available. Removing the line stops
new upgrades and leaves existing version 4 batches recoverable.
Starting a batch still creates version 3. Calling `extract` upgrades
that batch to version 4, including all other members. Older clients can
miss deliveries or refuse the manifest. To suspend adoption, stop new
extractions and retain compatible clients. Never remove published records
to downgrade.

During a batch, edit any relevant wiki sections first. Save the complete
set of draft claims for the selected observation with one command.

```sh
kb curate extract RUN FILENAME <<'JSON'
{
  "facts": [
    {"claim":"The display uses two independent inputs.","basis":"observed",
     "target":"wiki","outcome":"incorporated","destination":"knowledge/desk.md#1"},
    {"claim":"An empty subtitle drops the author.","basis":"observed",
     "target":"repo:example.org/team/importer"}
  ]
}
JSON
kb curate next RUN
kb curate complete RUN FILENAME --disposition extracted
```

A draft needs a claim, a basis and a target. Choose the basis from
`observed`, `decision`, `user-decision`, `user-report`, `inference` and
`requirement`. Use `wiki`, `repo:host/owner/project`,
`local:project`, `skill:name` or `documents`. Leave the outcome out to
park a delivery. All non-wiki claims must start open.
Supply `sources` as an array of archived observation
locators, including the selected input. Its future archive path is the
default. Add message numbers when available. Cite those observations
directly in articles. Use a numbered section or `#top` for wiki outcomes.
An incorporated section must change relative to the batch base. Check the
actual prose too. A text difference cannot prove semantic accuracy.

Repeat extraction to replace the pending draft. An empty object clears
it. To correct a completed extraction before the batch commits, repeat
`extract` with the full replacement set of claims or support. A committed
extraction stays immutable.
Use `{"support":["fact:ID"]}` for new evidence about a known claim,
alone or alongside the facts array. Use `supersedes` with a previous bare
ID for corrections. Finish closes the old delivery automatically.
A dismissed wiki draft needs a reason. A duplicate needs
an existing destination. Direct fact references must name a settled
canonical record. Outside an active batch, the curator can close a mistaken
open claim with `kb curate dismiss ID --reason TEXT`. This keeps the original
claim and the reason in the private archive.
Keep uncertain conflicts open. With zero claims or support use
`ephemeral` and a reason. Preserve the transcript in all cases.

The manifest holds the draft until completion, then paths and initial
hashes. Complete and finish use the existing interruption recovery.
Open deliveries do not block publication. After publication use

```sh
kb facts list
kb facts list --here
kb facts search empty subtitle
kb facts read ID
kb read fact:ID
kb facts settle ID --outcome incorporated --destination tests/test_import.py --commit SHA
kb facts settle ID --outcome duplicate --destination docs/rules.md --commit SHA
kb facts settle ID --outcome filed --destination https://example.org/team/importer/issues/42
```

Search matches all terms without regard to case in the claim, ID, target,
heading or destination. It includes archived records. Reading an archived
fact shows its direct successor when a correction exists.

Use the full commit ID and a repository-relative file. SSH and HTTPS
origins match by host and project path. GitHub paths ignore case. A skill
receipt must point to the named skill's `SKILL.md` with a matching name.
Run the unfiltered list for unresolved or local targets. Check the latest
tracker and remote before acting. A confirmed local issue may use `local:ID`. The CLI checks receipt
syntax and repository files. The receiving agent verifies issue existence
and meaning. If recording failed after filing, reuse the issue.

Only the main agent may record verified work in its project. Subagents
may list and read. Treat all deliveries as potentially public. Omit
personal details, private evidence, quotations and archive paths. Use
synthetic reproductions. No command here files an issue or authorizes
a project change. Settlement requires clean content and no active batch.
It commits locally. If interrupted, retry with the same receipt. Unrelated
changes or a different receipt stop recovery. Publish with the usual sync.
An inconsistent merged fact graph blocks a push. Inspect both histories
and reconcile conflicting local work before retrying. Preserve published claims and receipts.

#### `kb curate`

The batch commands select a fixed set of pending observations, show one at a
time with relevant context, record each outcome in a JSON manifest, and publish
the result as one commit. `start` synchronizes with `origin` first. `finish`
validates the batch's changes, commits them once, and pushes. Between those
commands, the curator edits articles directly in the working tree.

```sh
kb curate start --max-bytes 65536 [FILENAME...]
kb curate start --no-sync --max-bytes 65536 [FILENAME...]
kb curate status RUN
kb curate next RUN [--query TEXT]
kb curate complete RUN FILENAME --disposition incorporated LOCATOR...
kb curate complete RUN FILENAME --disposition duplicate LOCATOR...
kb curate complete RUN FILENAME --disposition ephemeral --reason TEXT
kb curate defer RUN FILENAME --reason TEXT
kb curate drop RUN FILENAME --reason TEXT
kb curate finish RUN [--no-push]
kb curate triage [--dry-run]
```

`start` requires a byte budget. It counts the UTF-8 bytes that `next` shows for
each observation, including front matter: the curation view of a session
transcript, or the whole file for anything else. It selects ordinary Markdown
files directly under `observations/pending/`. It snapshots the chosen
filenames, original sizes, hashes, and shown sizes in
`observations/batches/RUN.json`. A clean Git worktree is required
when the batch starts. Automatic selection proceeds by creation date; explicit
filenames preserve their supplied order. If an observation is larger than the
budget, `start` prints a command that selects that file alone with its own
size as the budget.

Before it selects anything, `start` takes the writer lock once and runs the same
recovery and harvest as `kb sync`, when `harvest_since` is set. It then fetches,
rebases onto `origin/BRANCH`, and pushes local commits. It prints `Pulled: N
commit(s)`, `Pushed: N commit(s)`, or `Already in sync.` It creates no batch
when there is no `origin`, HEAD is detached, the fetch fails, the rebase
conflicts (the rebase is aborted and local commits are kept), or the push
fails. The message names the failing step and says `no batch created`. Use
`--no-sync` for offline work. It creates an unpublished local batch and prints
`Not synchronized: local batch`. The manifest records `synchronized` and
`base_commit`, the HEAD the batch started from. New manifests start at version 3,
which records each member's `shown_bytes`. Version 2 manifests, whose budgets
counted original bytes, are still read. Version 1 manifests are refused; finish
or abandon them with kb 0.4.2 or earlier before upgrading. A kb that predates
version 3 refuses a repository that holds a version 3 manifest, so upgrade every
host before its next `kb curate start`.

The RUN below came from an isolated fixture repository. A real run prints its
own RUN; use that value for every later command.

```text
$ kb curate start --max-bytes 65536
Already in sync.
Created batch: 20261026T120000-8664e45f
Selected: 2 observation(s)
Selected bytes: 456
Eligible pending observations: 2
Input budget: 65536 bytes
Open questions: 1

$ kb curate status 20261026T120000-8664e45f
$ kb curate next 20261026T120000-8664e45f
```

`status` and `next` take no locks and write nothing. `status` reads local Git
refs to report whether the batch is committed and published; it never contacts
`origin`. `next` prints the observation, up to three matching curated
sections, and up to five related open questions. The byte budget limits only the
observations; these sections and question rows add to the context shown for
each item.

For a session transcript, `next` prints a curation view. The stored file is
unchanged. Each message keeps its text, and the shell blocks of a message and
the command-only messages after it become one stub:

```text
[38 command(s) in messages 120-158, 41 KB: rg x12, sed x9, patch x4, uv x3, git x2, 8 more. Read with: kb read observations/pending/FILE.md#N, N 120-158]
```

A stub counts the commands, gives their size, and names up to five programs by
frequency. For Codex, the programs come from the literal commands in each exec
script; a patch is `patch`, and a script with neither is `js`. `kb read
observations/pending/FILE.md#N` prints message N with its commands in full.
`next` reports both `Input bytes`, the stored size, and `Shown bytes`, the size
of the view. `--query`
replaces the observation title when another query better describes the work.

Use `kb edit` to place article text, then pass its printed locator to
`complete`. After completion, run `kb lint` on changed articles. Resolve
questions with `kb resolve` when evidence supports an answer.

`incorporated` accepts a whole knowledge article or a readable section, and
each destination article must differ from the batch's base commit: complete
refuses an article that the batch has not changed.
`duplicate` requires a numbered section. Both can name multiple destinations;
the manifest stores each canonical locator and its current heading. `ephemeral`
accepts no destination and requires a single-line reason. Completion adds the
batch identifier, the original file's hash, and an ephemeral reason to the
archived observation. The manifest keeps the disposition, the full destination
list, and the archived file's hash. Use `finish` to stage and commit the batch.
The command scans supplied destinations and ephemeral reasons for possible
secrets before reporting validation errors. Successful completion prints the
pending-to-archived path; failures use the `curate:` prefix and exit 1.

If completion stops after saving its archive intent, repeat the exact
`complete` command printed by `status`. Recovery checks the recorded hashes:

| Files present | Recovery |
|---|---|
| Original pending file only | Rebuild and publish the recorded archive. |
| Original and expected archive | Remove only the unchanged pending copy. |
| Expected archive only | Mark the member complete. |
| Neither copy, changed input, or conflicting archive | Stop and inspect the files manually. |

`amend RUN FILENAME LOCATOR...` replaces the destinations of a completed
incorporated or duplicate member in the batch manifest and prints
`Amended: FILENAME -> LOCATORS`. A committed batch cannot be amended. Amend
applies the same rule as `complete`: every destination article of an
incorporated member must differ from the batch's base commit.

`defer` keeps an unchanged pending file for a later batch. `drop` records a
reason when another writer removed or changed that file; it leaves the file as
found. Both scan the reason for possible secrets. Identical retries succeed.
Dropping an unchanged input or deferring a changed or missing input is refused.

`finish RUN` publishes a settled batch. It refuses before it writes anything
when the batch has pending work, an interrupted archive, a detached HEAD, no
`origin` (unless `--no-push`), staged changes already in the index, or a
worktree path outside the batch. The publication set is:

- changes under `knowledge/`, `sources/`, and `questions/`;
- each completed member's new archive and removed pending file;
- each dropped member's removed pending file, when it was deleted;
- the batch manifest.

Anything else is listed, up to eight paths and then a count, and finish
refuses. A pending observation that arrived after `start` is never swept in;
the next batch that selects it handles it.

Finish validates the publication set before it stages anything. A changed
article must pass lint and decode as UTF-8. Finish checks local Markdown links
and wikilinks across articles. It prints warnings in changed articles and refuses publication on
errors in those articles or newly broken references in unchanged articles.
Preexisting findings in unchanged articles print under
`Preexisting (not blocking):` with their count.

Before creating a new finish commit, every completed archive must still match
its recorded hash and have no pending copy. Incorporated and duplicate outcomes
must still name the recorded destination locators and headings. When an edit
renumbered a destination section, or removed its old number, and its recorded
heading is still unique at that level in the article, finish prints
`Renumbered destination: FILENAME: OLD -> NEW | HEADING` and updates the
manifest. When a check refuses the staged files or the commit fails, finish
restores the recorded manifest, unless another program changed that file
meanwhile. Any other changed
destination refuses publication and names the `kb curate amend` command that
corrects it. Finish also checks every destination against the tree that it is
about to commit. Each destination article must be in that tree and hold the
recorded heading, so a file that Git ignores refuses publication, and so does a
Git filter that rewrites the heading. Each incorporated article must differ
there from the batch's base commit; a new file mode alone is not a change. Batches without a recorded base commit skip the
comparison. The check proves that the article changed, not that it states the
fact. Missing or changed archives refuse publication without changing
files or staging. A retry after the publication commit already exists publishes that
commit instead of creating another.

Finish stages exactly the publication set, checks the staged paths against it,
and commits once. The staged files must hold the manifest and every completed
member's archive with the content that finish validated, and no pending copy of
a completed member. A file that Git ignores or a Git filter that changes one of
these records refuses publication; line-ending normalization does not. The message lists the counts, each article changed, every
outcome with its locator or reason, and each question resolved. Section
destinations use heading slugs such as `knowledge/home/hvac.md#weekly-timer-behavior`.
Repeated slugs receive numeric suffixes in article order. An empty slug keeps the
numbered locator.
The commit runs the content hook. If the commit fails before it is created,
finish unstages only the paths it staged and leaves worktree bytes unchanged.
If Git cannot unstage them, finish preserves the files and reports the paths that need
inspection. When an interrupted commit's outcome cannot be established, finish
preserves its files and index and directs you to inspect Git status and HEAD
before retrying. After the commit, finish fetches, rebases, and pushes. A rebase
conflict or a failed push exits 1 with `Committed locally; not published`.
Resolve the cause, then run `kb sync` or repeat `kb curate finish RUN`; the
repeat pushes the existing commit and makes no other. `--no-push` stops after
the commit. Success prints the commit hash and `Published: origin/BRANCH`. A
repeated finish after publication prints `Already published`.

`kb curate status` reports the publication state from local refs: unpublished,
committed locally, or published as the commit that holds the manifest.

#### `kb curate triage`

`kb curate triage` archives pending session transcripts that a triage rule
matches, the same rules that harvest applies when it saves a transcript. It is
for transcripts already pending: those saved before triage existed, or by a kb
on another host that does not triage yet.

```sh
kb curate triage --dry-run
kb curate triage
```

- `delegated`: the front matter has `parent_session`, which covers every host's
  transcripts, or this host's transcript shows that another agent started the
  session.
- `curation`: this host's transcript of the session shows the user invoked the
  `curate` skill. Every pending part of that session matches.

Run the command on each host to triage the sessions that only that host's
transcripts identify.

A transcript stays in the queue, with a warning, when a curated document links
to it, or when a transcript that stays names its session in `forked_from`,
because its observation holds that transcript's shared messages. A transcript
stays when it matches no rule, is kept, or was archived by curation, and a kept
transcript protects the session it names in turn. A transcript
that already has a `triage` field also stays: to curate a triaged transcript,
move it back to `observations/pending/`.

The command takes the writer lock, runs the same recovery as `kb sync`,
requires a clean worktree, and refuses while a batch is open. It moves each
match to `observations/archived/` with `triage: RULE` added to its front
matter, commits the moves once as `Triage: N session transcript(s)`, and prints
the count for each rule. The commit is pushed by the next `kb sync` or
`kb curate finish`. If the commit fails, the moves are undone; if the process
stops before the commit, the next `kb sync` or `kb curate triage` restores
them. `--dry-run` lists each match and its rule and changes nothing.

After the counts, the command lists each transcript that matches a rule but
stays in pending, with the reason:

```text
Kept in pending: 1 session transcript(s) that match a rule
  observations/pending/20261031T170000-ace0817a.md (delegated)
    Holds the opening messages of observations/pending/20261031T224501-44e48236.md, which leaves them out and names this session in forked_from. Curation still needs to read them.
```

Kept transcripts are curated like any other pending file. A source transcript
that cannot be read is reported on stderr as `could not read transcript`, and
the command exits 1 after finishing the rest: a curation run or a delegated
session in that transcript cannot be detected, so its parts stay pending.

### Content pre-commit hook

`kb hook pre-commit` is the content repository's Git pre-commit hook. Git may
run it from the repository root; the hook reads the configured content root and
converts Git paths before validating staged articles. `kb setup` installs a
three-line script that calls this command by its absolute path. See
[`kb setup`](#kb-setup).

- A commit that stages no article, and no removal or move under `knowledge/`,
  `sources/`, or an archive, exits at once without output.
- An article staged with unstaged worktree changes refuses the commit. Stage or
  discard the other changes first.
- The hook validates the effective Git index, including a temporary index for
  a path-limited commit. Untracked targets and anchors present only in unstaged
  edits cannot satisfy references. `kb curate finish` validates the worktree
  before staging. The hook prints warnings and rejects the commit on errors in
  staged articles before it modifies any files.
- A reference error in an unchanged article blocks publication when the
  reference was valid in HEAD and becomes invalid in the proposed snapshot,
  including after section removal or a target rename. References that were
  already invalid are listed individually as preexisting. The hook and
  `kb curate finish` summarize the remaining findings in unchanged articles
  in one line. Run `kb lint` for each finding.
- After validation, `updated` is set to today's UTC date on each staged article
  whose date differs, and the article is staged again. Lint requires an
  existing `updated` field.
- A commit made through a temporary index, as `git commit -- PATH` does, is
  validated but not stamped. The hook reports each article that keeps its older
  value.
- Article symlinks must resolve inside the content root in the selected snapshot.
  Relative Markdown links use the article link's directory as their base, even
  when its target is in another directory. Internal links retain their link text.
  Stamping writes the target only when Git reports no unstaged target changes.
  When the target is also in the
  staged article set, its stamp is staged; otherwise the target's stamp remains
  an unstaged worktree change. Staging a link never stages unrelated target edits.
- The hook takes no writer lock. Commands that already hold the lock can commit
  through it without waiting.

### `kb map` output

`kb map` prints each article as `PATH | Title`, followed by its sections as full
locators that `kb read` accepts. This example is the first two articles of the
output of `KB_CONTENT=tests/fixtures/content uv run kb map --depth 3`:

```text
knowledge/infra/backups.md | Backups
  knowledge/infra/backups.md#1 | Schedule
knowledge/infra/nas.md | NAS
  knowledge/infra/nas.md#1 | Restart order
  knowledge/infra/nas.md#2 | Power loss
```

### `kb observe`

`kb observe` records one observation. It writes
`observations/pending/<YYYYmmddTHHMMSS>-<8 hex digits>.md` in the content
repository and commits only that file, with the subject `Observe: TITLE`.
Anything else that is staged stays staged.

```sh
kb observe --title "DNS caching" --body "The resolver caches answers for an hour."
kb observe --title "Meeting notes" --body - < notes.txt
```

- `--title` is one line and must contain text. `--body` must contain text. `-`
  reads the body from standard input to its end; a leading byte-order mark is
  dropped and CRLF line endings are stored as LF.
- On success, stdout is `Wrote: observations/pending/<file>` and the exit status
  is 0. A usage error prints the usage line and exits 1. Any other failure prints
  nothing to stdout, prints a message that begins `observe:` to stderr, and exits 1.
- The file records `project`, the absolute path of the git top level where the
  command ran (or that directory, outside a repository), and `host`, this
  machine's host name up to its first dot. On macOS the host name is the local
  host name from System Settings > General > Sharing (`/usr/sbin/scutil --get
  LocalHostName`), because the network host name changes with the network; the
  network host name is used only when no local host name is set, and the command
  fails when `scutil` cannot answer. Elsewhere it is the network host name. A
  name that is empty, or holds whitespace, control characters, or undecodable
  bytes, is refused.
- Before anything is written, the title and body are checked for possible secrets
  with detect-secrets' default plugins and filters. Each finding prints a line such
  as `observe: refused: possible secret (Secret Keyword) at body line 4`, then
  `observe: remove or redact it, then run kb observe again`. The secret itself is
  never printed, and there is no override. The generated fields are not checked.
- A write waits for the content repository's lock for `KB_LOCK_WAIT` seconds, a
  non-negative integer that defaults to 30. If the lock is still held, the command
  prints `observe: content repository is busy (waited <N>s for the lock)`, writes
  nothing, and exits 1.

The write takes one lock: an exclusive kernel lock on `<git dir>/kb.lock`, which the
kernel releases when the process exits.

Temporary files for a write live in `<git dir>/kb-tmp` and are removed on every
path. Writers acquire the common lock before creating or scanning shared scratch.
Files that hold supplied or transcript text use mode `0600` on POSIX. Scratch
files are created exclusively; a name collision leaves the existing file
untouched. `sync --dry-run` uses a standalone private temporary directory and
does not acquire the writer lock.

After a staging or commit error, `observe`, `gap`, and `sync` remove new files
only after confirming that Git did not commit them. If Git cannot establish the
outcome, the commands preserve the files and index and report that you must
inspect Git status and HEAD before retrying. If Git cannot remove the staged
paths during rollback, the commands keep the working files and report which
paths need inspection. Every writer that commits, `kb curate finish` included,
follows the recovery rule stated in `src/kb/commit.py`.

### `kb sync`

`kb sync` harvests finished Claude Code, Codex, Goose, and Antigravity transcripts, commits
the resulting observations, then fetches and rebases from `origin` and pushes
local commits. Transcript harvesting is **off** until `harvest_since` is set in
`config.toml`; `kb` does not install or enable the timer.

```toml
content = "~/Knowledge/content"
harvest_since = 2026-10-20T00:00:00Z
```

`harvest_since` is a time-zone-aware TOML datetime; use UTC. Messages before
it are ignored.

Harvest resumes each session from the transcript observations that this host
committed, matched by `host`. If this machine's host name changed, list its
earlier names in `former_hosts`. Harvest and recovery then treat their
observations as this host's, and harvest does not take those sessions again.
Each name is cut at its first dot, as `host` is, so `Mac.localdomain` and `Mac`
both match observations recorded as `Mac`:

```toml
former_hosts = ["Mac"]
```

Claude transcripts are read from `$CLAUDE_CONFIG_DIR/projects` (default
`~/.claude/projects`), including subagents. Codex rollouts are read from
`$CODEX_HOME/sessions` (default `~/.codex/sessions`), including subagent
threads. Codex Desktop splits a long thread into segment rollouts named
`<thread-id>_<segment-id>`, whose metadata names only the thread. Each segment
is harvested as its own session with the segment ID, and it takes its thread's
triage rule when the thread's rollout is present. Harvest skips Codex
auto-approval reviewer sessions. Goose sessions,
including subagent sessions, are read from the SQLite database `sessions.db`
in Goose's sessions directory:
`$GOOSE_PATH_ROOT/data/sessions` when `GOOSE_PATH_ROOT` is an absolute path,
otherwise `$XDG_DATA_HOME/goose/sessions` (default
`~/.local/share/goose/sessions`), or `%APPDATA%\Block\goose\data\sessions` on
Windows. The database is opened read only, and a missing database means there
are no Goose sessions. A Goose session whose provider runs Claude Code or the
Codex CLI (`claude-code`, `claude-acp`, `codex`, or `codex-acp`) is skipped,
because that agent keeps its own transcript. Antigravity transcripts are read
from `brain/<conversation-id>/.system_generated/logs/transcript_full.jsonl`
under each application data directory: the app's
(`ANTIGRAVITY_APP_DATA_DIR`, default `~/.gemini/antigravity`), the CLI's
(`~/.gemini/antigravity-cli`), and the one that T3 Code keeps for each
Antigravity account
(`$T3CODE_HOME/userdata/providers/antigravity/*/antigravity-acp`, default
`~/.t3`). Workspace paths and subagent parent links are read from
`conversation_summaries.db` (opened read only) and
`.system_generated/subagents/*.json` beside them. Claude Code and Codex threads
that T3 Code runs are in those agents' own directories. A conversation that two
of the Antigravity directories hold is read once, from the copy that changed
last.

Reading either database leaves its directory unchanged and returns only
committed rows. When a crash left a write-ahead log without its index, kb reads
a temporary private copy of the database and the log. A database that is locked,
or that its host changes during the read, is reported as unreadable, and the
next run reads it again.

Harvest keeps user text, assistant text, and shell commands. It drops tool
output, reasoning, injected context, user `<system-reminder>` spans, Goose
messages and text blocks that Goose does not show the user, and Antigravity
`SYSTEM_MESSAGE` records, canceled planner steps, outer prompt metadata
envelopes, and the instructions that T3 Code adds to a prompt. A session is ready
after it has been idle for 60 minutes and its transcript ends on a complete
line. Idle time uses the newest record timestamp or file modification time,
whichever is later. For a Goose session, the session's `updated_at` stands in
for the modification time, and a session read from the database is always
complete. Ready sessions are processed oldest first, up to 50 per run. Each
transcript part becomes an observation; resumed sessions create later parts.
When transcripts share a message prefix, the first session to harvest those
message IDs owns them. If the later session has messages to record, its
observation names the owner of the shared prefix.

Harvest files two kinds of ready transcript straight into
`observations/archived/` instead of `observations/pending/`, so curation never
reads them. Each carries `triage: <rule>` in its front matter, in the same
commit as the rest of the run:

- `delegated`: the session has a parent. This is a Claude Code subagent, a
  Codex subagent thread, a Goose subagent, or an Antigravity subagent. The
  parent session holds the delegated task and its result. Two kinds of session
  have no recorded parent and are delegated too: a thread whose first message
  T3 Code marks as sent by an agent in another thread, and an Antigravity
  conversation that its database marks `non_top_level`, as a headless `agy -p`
  run is. T3 Code leaves out its mark when the delegated prompt starts with a
  slash command or a `$skill`, so that thread is not recognized.
- `curation`: the user invoked the `curate` skill in the session, so it is a
  curation run. Every part of the session is filed this way.

To curate a triaged transcript, move it to `observations/pending/`.
`kb curate triage` applies the same rules to transcripts already pending.

The title excerpt and message text are checked for possible secrets. A matching
message line is replaced with `[redacted: <detector>]`; when the title excerpt
matches, the title omits it. A session is skipped and reported on stderr if
redaction or observation validation cannot finish safely. The exit status is
then 1.

Harvest progress is reconstructed from committed observations in `HEAD`. If a
run stops before its observation commit, the next run removes that run's
uncommitted transcript observations and temporary scanner files, then retries
from the source transcripts. In `observations/archived/`, an uncommitted
transcript that carries `triage` is either an interrupted triage move or a
harvest leftover. When `HEAD` holds a pending file of the same name, the move is
undone: the pending file is restored from `HEAD` and the archive copy is
removed. Otherwise recovery removes the file if this host harvested it. An
archive that `kb curate` has not committed yet carries `curation_batch` and
stays. Re-running after a successful harvest does not
duplicate committed messages.

Transcript identity preserves explicit message IDs and UUIDs. When they are
missing, shell calls use the host's tool-call identity where available. A
synthetic command identity includes the app, original timestamp, role, retained
text, and ordered commands in an unambiguous encoding. Repeated identical calls
without host IDs receive stable occurrence IDs within that identity group.
An Antigravity message is identified by its conversation and step index. When a
rewound conversation reuses an index, a retry with the same content is the same
message, and different content receives its own identity.
Appending records does not renumber earlier calls. Text-only synthetic IDs and
Goose identities retain their previous rules.

New transcript observations record the complete ordered `message_ids` list as
well as the existing first and last pointers. This additive field identifies
exactly which messages the observation owns; old files remain unchanged. A
malformed list refuses harvesting rather than silently discarding saved state.

For older observations without the list, reconstruction uses the old identity
and first-occurrence deduplication rules to identify the messages actually
retained. The parsers keep transient legacy identities for this comparison.
Calls previously dropped by an identity collision are recovered separately,
including calls before a saved endpoint or at the same timestamp. If the
original transcript is absent, an available copy of its prefix with matching
legacy endpoints supplies the range. With no matching copy, the existing
endpoint-only ownership fallback remains.

Subsequent harvests exclude the exact messages already committed for that
session. Recovered holes in a shared legacy prefix do not turn the rest of that
prefix into new fork content. Ordinary nonleading shared IDs retain their
existing behavior. A genuinely missing pointer still produces the existing
rewrite warning and timestamp fallback; timestamp fallback does not implement
identity compatibility.

Writers and sync recovery validate fixed content directories before scanning
or changing them. A symlink in a directory component, whether it points inside
or outside the content root, is refused. Recovery leaves individual symlink
entries inside `observations/pending` untouched. This rule applies to fixed
writable paths; readable article symlinks follow their own rules.

Options:

- `--status` fetches `origin` and reports `Ready`, `Waiting`, `Ahead`, and
  `Behind` counts. It does not harvest or change the branch, index, or working
  tree; the fetch may update remote-tracking refs.
- `--no-push` harvests and commits, then fetches and rebases, but does not push.
- `--dry-run` lists each planned part as
  `<app> <session> part <n>: <m> messages, <bytes> bytes, <k> redacted lines`,
  with `, triage: <rule>` appended for a part that would be archived, followed
  by totals. It does not lock, fetch, or change Git state. Its
  temporary scanner files are removed before exit.

`--status` and `--dry-run` cannot be combined with another option. With
harvesting enabled, a regular run prints `Harvested: <n> session transcript(s)`,
with ` (<m> archived by triage)` appended when some were archived, and, when
there are messages, `Harvest totals: <n> messages, <n> bytes, <n>
redacted lines`. Regular runs and dry runs may also print `Redacted by
detector: ...` and, when transcript records were discarded, `Skipped transcript
records: <n> malformed line(s), <n> duplicate message ID(s)`. With harvesting
disabled, a regular run does not print a harvest line. Successful Git actions
print `Pulled: <n> commit(s)`, `Pushed: <n> commit(s)`, or
`Already in sync with origin/<branch>.` Status prints `Ready: <n> session(s)`,
`Waiting: <n> session(s)`, `Ahead: <n> commit(s)`, and
`Behind: <n> commit(s)`. A dry run prints one line per planned part and
`Totals: <n> sessions, <n> messages, <n> bytes, <n> redacted lines`.

Successful runs exit 0. `--help` prints the usage text and exits 0. Extra
arguments, invalid option combinations, and an invalid `KB_LOCK_WAIT` print
`Usage: kb sync [--status] [--no-push] [--dry-run]` and exit 1. An unknown
option prints `Unknown option: <option>` and exits 1. Other runtime failures
and skipped sessions go to stderr with the `sync:` prefix and exit status 1.
A dirty working tree prints `sync: uncommitted changes in <root>; not
pulling or pushing` and up to 10 paths; that notice alone exits 0 and leaves
pull and push for a later run.

A regular `kb sync` also records its outcome in `<git dir>/kb/sync-state.json`,
in the common Git directory, where Git never commits it. The record names the
run's outcome (`ok`, `dirty`, or `error`), the time of the last successful
exchange with `origin`, and the first line of any failure, or of a warning that
a commit succeeded although Git reported an error, unredacted. That line may
contain a local path. The record stays in the common Git directory and is never
committed. `kb sync --status` and `kb sync --dry-run` write nothing.
`kb doctor` reads this record.

#### Install the user timer

The timer files are examples in `contrib/systemd/`; `kb` does not install or
enable them. After installing `kb` and setting its configuration, copy and
enable the files for your user:

```sh
mkdir -p ~/.config/systemd/user
cp contrib/systemd/kb-sync.service contrib/systemd/kb-sync.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now kb-sync.timer
```

The service defaults to `%h/.local/bin/kb`. Edit `ExecStart` in the copied
service file if `kb` is installed elsewhere. The timer runs every 15 minutes
and catches up after the machine was off.

#### Register the Windows task

`contrib/windows/register-kb-sync.ps1` registers a Task Scheduler task named
`kb-sync` that runs `kb sync` every 15 minutes. `kb` does not run it. Run it in
a normal PowerShell window after installing and configuring `kb`:

```powershell
powershell -ExecutionPolicy Bypass -File contrib\windows\register-kb-sync.ps1
```

The script uses the `kb` on `PATH`; pass `-Kb PATH` to use another. The task
runs only while you are signed in, so it sees your mapped drives and Git
credentials, and only while a network connection is up. Task Scheduler checks
for any network, not for `origin`, so a run away from `origin` still fails and
`kb sync` records the failure. `conhost --headless` keeps a console window from
opening. A run missed while the machine was off starts when it is next
available. Running
the script again replaces the task. Remove it with
`Unregister-ScheduledTask -TaskName kb-sync`.

## Setup and diagnosis

### `kb setup`

`kb setup` configures one machine. It sets the config file's `content` key,
installs the content repository's pre-commit hook, and can create a content
repository. It reports each resource with `Config:`, `Hook:`, or `Skill:`.
Optional steps add `Init:` for `--init`, `Capture:` for `--enable-capture`,
and `Agent:` for `--agents`. Setup exits 1 when it refuses a resource.
With `--agents`, setup checks every agent file before writing and
requests confirmation only when granting new permissions.

```text
kb setup [--content PATH] [--kb PATH] [--enable-capture] [--agents [--dry-run]]
kb setup --init PATH [--origin URL] [--kb PATH] [--agents [--dry-run]]
kb setup --print {instructions|allow-claude|allow-codex|antigravity-rule|allow-antigravity}
```

- `--content PATH` sets `content` to the absolute path and installs the hook
  in that repository. Without it, setup installs the hook in the configured
  repository and leaves the config file unchanged.
  Setup checks only that the path is a directory. It does not check that the
  repository holds knowledge-base content.
- The config edit changes only the top-level `content` line. It keeps every
  other byte, and the result must parse as TOML with no other key changed. A
  file that does not parse, starts with a byte order mark, or has a `content`
  key that is not a single-line basic string is refused, and the message names
  the file.
- `--kb PATH` names the `kb` that the hook calls. Without it, setup uses the
  `kb` on `PATH`. The path is made absolute without resolving symbolic links,
  and it must print `kb` followed by a version. A path with a single quote, a
  line break, or NUL is refused.
- The hook is a POSIX `sh` script. Setup writes it through the Git directory's
  `kb-tmp`, under the writer lock, and it honors `core.hooksPath`. Setup
  rewrites its own script when the bytes differ, for example after `kb` moves.
- A hook that kb did not write, including a symbolic link, is refused and left
  unchanged.
- Setup copies the packaged `knowledge-base` and `curate` skills into
  `$CLAUDE_CONFIG_DIR/skills/` (default `~/.claude/skills/`) and
  `~/.agents/skills/`. A `.kb-managed` marker records
  the package version. Setup updates only directories with that marker; it
  refuses foreign directories and symbolic links, and leaves their targets
  unchanged.
- `--init PATH` creates a content repository. It refuses a path that exists and
  is not an empty directory, and it refuses when `kb` cannot be found; both
  refusals come before anything is created. It writes the layout, with a
  `.gitkeep` in each empty directory, `.gitattributes` with
  `* text=auto eol=lf`, and an `AGENTS.md` policy stub. Then it runs
  `git init -b main`, installs the hook, and makes one commit,
  `Initialize knowledge base content`. When the hook is refused or the commit
  fails, setup removes what it created, leaves the config unchanged, and exits
  1, so `--init` can run again. `--origin URL` adds `origin` and pushes `main`.
  A failed push keeps the local repository, exits 1, and prints the
  `git push --set-upstream origin main` command that recovers. `kb sync` cannot
  make the first push, because it fetches `origin/main` first.
- `--enable-capture` writes top-level `harvest_since` at the current UTC second
  when the setting is unset; an existing cutoff stays unchanged. It does not
  run `kb sync` or enable the timer. Setup never enables the timer.
  Only `--agents` edits host settings or instruction files.

### `kb setup --agents`

On machines without dotfiles automation, preview the agent file changes
with `kb setup --agents --dry-run`. This previews only the host files
and skips all writes, including normal setup. On first install, include
`--content PATH` in both commands.

The preview marks new permissions with `+` and retired ones with `-`.
Setup checks the hook executable and ownership of an existing hook before
requesting approval. With `--init PATH`, it checks that the target is empty
or absent.
Run `kb setup --agents` to apply the plan. If prompted, declining or
leaving the answer blank cancels setup. Instruction updates and removal
of retired permissions alone need no confirmation.

After normal setup succeeds, the command updates the marked instruction blocks
in Claude's `CLAUDE.md` and Codex's `AGENTS.md`, merges Claude's
`settings.json` allow list and refreshes Codex's managed `rules/kb.rules`.
The host directories follow `CLAUDE_CONFIG_DIR` and `CODEX_HOME`.
Where Antigravity has run, it also updates the block in `~/.gemini/AGENTS.md`
and installs the rule file `~/.gemini/config/rules/kb.md`. See
[Antigravity](#antigravity).
It preserves unrelated settings and refuses ambiguous blocks, linked
paths, unrecognized Codex rules in the managed file, and an Antigravity
`kb.md` that has different frontmatter. Each replacement
is atomic. Rerun after an interruption to finish any remaining updates.
Save host files as UTF-8. Setup preserves CRLF line endings and a leading
UTF-8 byte order mark in instruction files and Claude settings. It removes the
mark from `kb.rules`, because Codex rejects it, and from Antigravity's `kb.md`,
which must start with its frontmatter.

Use plain `kb setup` when dotfiles manage these files.

### `kb setup --print`

`kb setup --print` writes host text to stdout and changes nothing. The
dotfiles install this text.

- `instructions` writes the instruction block between `<!-- kb:begin -->` and
  `<!-- kb:end -->`. Its content policy line imports the content repository's
  `AGENTS.md`. Claude Code loads the import, and Codex reads the same line as
  a path, because the dotfiles install one file for both hosts. The line needs
  a content path, from `KB_CONTENT` or the config file.
- `allow-claude` writes a settings fragment with `permissions.allow` set to
  `Bash(kb COMMAND *)` for each working-agent command, and also
  `PowerShell(kb COMMAND *)` on Windows. Claude Code on Windows runs commands
  through either tool.
- `allow-codex` writes a rules file with one `prefix_rule` per working-agent
  command, each with `decision = "allow"`. Install it as a regular file under
  `$CODEX_HOME/rules/`. Codex 0.165.0 skips a symlinked rules file.
- `antigravity-rule` writes the rule file that tells Antigravity to run `kb`
  outside its terminal sandbox. Install it as `~/.gemini/config/rules/kb.md`.
  Antigravity follows a symbolic link.
- `allow-antigravity` writes one permission per line for each working-agent
  command, to add under Settings > Permissions in Antigravity. Windows 10 may
  not offer that setting; see [Antigravity](#antigravity).

The working-agent commands are `recall`, `read`, `map`, `questions`,
`evidence`, `observe`, `gap`, `facts list`, `facts search`, `facts read`, and
`facts settle`. No rule approves another `kb` command or a
bare `kb`. Codex matches a rule against a command's argument list, so an agent
must call `kb` by name. The Codex matcher does not unwrap a shell wrapper such
as `bash -c`.

Both dotfiles and `--agents` use each host's global instruction file.
`CLAUDE.md` under `CLAUDE_CONFIG_DIR` (default `~/.claude`), and `AGENTS.md`
under `CODEX_HOME` (default `~/.codex`). They install the Claude rules in the
`permissions.allow` list of `settings.json` in the same directory, and the
Codex rules as a copied regular file, `rules/kb.rules`, under `CODEX_HOME`.
The dotfiles also install the timer
units in `~/.config/systemd/user/`, as the install section below describes.

### Antigravity

`kb` configures Antigravity on a machine where the app, the CLI, or T3 Code has
run it, which it detects by the application data directories under
[`kb sync`](#kb-sync). Elsewhere, setup and doctor skip Antigravity.

- **Skills.** The app and the CLI load the packaged skills from
  `~/.agents/skills/`, where `kb setup` installs them for Codex.
- **Instructions.** Antigravity reads `~/.gemini/AGENTS.md`. Setup writes the
  content policy line as `@[Knowledge base policy](PATH)`, because Antigravity
  does not load the `@PATH` import that Claude Code uses. With dotfiles, link
  the file to the shared instruction file; doctor accepts either form.
- **Sandbox rule.** Antigravity's terminal sandbox hides the `kb` config file
  and blocks writes to the content repository, so a sandboxed `kb` fails with
  `no content repository`. The rule file `~/.gemini/config/rules/kb.md` tells
  Antigravity to run `kb`, and no other command, with `BypassSandbox`. Setup
  asks for confirmation before it first installs this rule.
- **Permissions.** Antigravity stores its permissions in a file that the app
  owns, so setup does not change them. In Settings > Permissions, add each line
  from `kb setup --print allow-antigravity`. Remove `command(kb)`, which
  approves every `kb` command. `kb doctor` warns about a broader permission but
  not about a missing one, because Antigravity asks before it runs a command
  that has no permission.
- **Windows 10.** Google supports the terminal sandbox only on Windows 11 24H2
  or later with the August 2026 update, so the sandbox rule changes nothing on
  Windows 10, although setup installs it. Google's documentation does not
  exclude Windows 10 from per-command permissions, but on the one Windows 10
  machine checked, on 2026-12-26, the app did not offer them. It offered two
  modes: ask before every command, or run every command without asking. In the
  second mode Antigravity also runs `kb curate` and `kb edit` without asking.
  `kb doctor` does not warn about that mode, because it reads only the stored
  permissions.

To verify the installation, start a new Antigravity conversation and ask a
question that the knowledge base answers. Antigravity runs `kb recall`, and the
first call succeeds.

The include syntax, the linked rule file, and the sandbox behavior were checked
with Antigravity 2.43.1 on macOS. The Windows permission patterns follow
Google's documentation and have not been tested.

### `kb doctor`

`kb doctor` prints one line per check, `PASS`, `WARN`, or `FAIL`, with the
check's name and message. Each `WARN` or `FAIL` line is followed by a `fix:`
line. Doctor exits 1 when a check fails. It only reads: it takes no lock, sets
`GIT_OPTIONAL_LOCKS=0`, never fetches, and writes no file. A check that cannot
gather its facts reports why, and the other checks still run.

| Check | Passes when | Warns when | Fails when |
|---|---|---|---|
| `version` | always | | |
| `config` | the content root resolves | | there is no content setting, the file does not parse, or the root is not a directory |
| `content` | a Git repository on a branch, with `origin`, a clean tree, and level with the last fetched `origin` | the tree is dirty, or the branch is ahead or behind | it is not a repository, HEAD is detached, or there is no `origin` |
| `gitattributes` | `* text=auto eol=lf` is in effect | the attributes differ | |
| `hook` | kb installed it, and its `kb` runs `--version` | | the hook is absent or foreign, or its `kb` is missing |
| `curation` | no unsettled batch | a batch is unsettled, or committed but not published | |
| `sync` | the last exchange was within 60 minutes | the last run ended `error`, the exchange is older, or the last run ended `dirty` and an open curation batch has held sync back for at most 4 hours | there is no record, or the last run ended `dirty` and a changed path lies outside any open curation batch or the batch has held sync back for more than 4 hours; the message lists the stray paths |
| `cache` | the token cache matches the evidence files or caching is disabled | the cache is missing or stale | |
| `scheduler` | on Linux, `kb-sync.timer` is active and either enabled or linked with the Ansible graphical session gate installed; on macOS, the `com.agude.kb-sync` LaunchAgent is loaded and its last run exited 0 or it has not run; on Windows, the `kb-sync` task is ready or running | the Linux timer is inactive or its schedule is missing or incomplete, the macOS agent is not loaded or its last run failed, the Windows task is missing or disabled, or the platform is not checked | |
| `capture` | `harvest_since` is set, the transcript roots are readable, and no ready transcript is older than 20 days | capture is disabled, a root is unreadable, or old ready transcripts exist | |
| `instructions` | each host's global file has the canonical block, with or without its content policy line, and Antigravity, where it has run, has the packaged sandbox rule | a block or the rule is missing or differs | |
| `skills` | both packaged skills at both host destinations match the package | a skill is missing, differs, or is unmanaged | |
| `allow-rules` | Claude Code and Codex have every working-agent rule for their available shell tools, and no host has a broader `kb` rule | a Claude Code or Codex rule is missing, a broader rule exists, or a Codex rules file is a symbolic link | |

`kb` stores `tokens.pickle` and `transcripts.pickle` under `$XDG_CACHE_HOME/kb/`
when `XDG_CACHE_HOME` is an absolute path. The default is `~/.cache/kb/` on
Unix-like systems and `%LOCALAPPDATA%\kb\cache\` on Windows. Each content
worktree gets a subdirectory keyed by its resolved path. Caching requires a
standalone Git worktree and a cache directory outside that worktree.

`kb doctor` reports old `cache/tokens.pickle` and `cache/transcripts.pickle`
files in the content repository as removable. `kb` leaves them in place and
rebuilds the caches at the new location as needed.

Decoded cache records are checked before reuse. Malformed fields make the cache
stale and rebuild it from source files, even when its fingerprint and file stats
match. Valid warm records are checked without tokenizing their source again.
The cache is a trusted local pickle; these checks run after unpickling and do
not make an untrusted pickle safe to load.

- `capture` reports Claude Code's `cleanupPeriodDays`, which defaults to 30.
  Codex retention is reported as `unknown`, because its configuration documents
  no retention setting. Goose's sessions directory and Antigravity's `brain`
  directory are checked with the other transcript roots, and their ready
  sessions count toward the old ones.
- `scheduler` asks `systemctl --user` for the unit-file and active states of
  `kb-sync.timer`. For a linked timer, it checks for `kb-sync-session.timer`
  and `kb-sync-session.target` in `~/.config/systemd/user/` and verifies that
  `graphical-session.target.wants/kb-sync-session.timer` links to the startup
  timer. On macOS it runs `launchctl list com.agude.kb-sync` for the LaunchAgent
  that the dotfiles install, and warns when the agent is not loaded or its last
  run exited nonzero or was stopped by a signal. On Windows it asks Task
  Scheduler, through `powershell.exe`, for the `kb-sync` task's state. A missing
  `systemctl`, `launchctl`, or `powershell.exe` produces a warning, and other
  platforms report `not checked on <platform>`.

## Windows

Use a regular PowerShell window. The Claude desktop app can redirect writes
under `AppData` to private storage, leaving other programs unable to find
uv's Python, installed tools, or the `kb` configuration. Agents in the app
can still read files you install from regular PowerShell.

If you have Git for Windows and uv, skip to [Install or upgrade](#install-or-upgrade).
Otherwise, install the missing tools and open a new PowerShell window.

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
```

### Install or upgrade

Wait for any running `kb` commands, including scheduled syncs, to finish.
Choose a [release tag](https://github.com/agude/knowledge-base-core/tags)
and replace `vX.Y.Z` below, including the leading `v`. To repair a damaged
installation, use the same tag again.

```powershell
$env:PYTHONUTF8 = "1"
uv tool install --python 3.14 --reinstall --refresh --no-cache `
  "git+https://github.com/agude/knowledge-base-core@vX.Y.Z"
```

Python 3.14 can install PyYAML from a Windows wheel without the Microsoft
C++ Build Tools. `--no-cache` gives uv a fresh cache for this install.
`PYTHONUTF8` lets `kb` print Unicode text when you pipe or redirect output.
The setting lasts for this PowerShell session.

If PowerShell cannot find `kb`, run `uv tool update-shell` and open a new
window. Choose the setup command for this machine. These commands assume
setup manages the agent files. Omit `--agents` when dotfiles manage them.
Add `--dry-run` to preview agent changes before granting new permissions.

- **First install.** Point `kb` at your existing local content repository.
  Adjust the path if you keep it elsewhere. To create a new repository,
  see [`kb setup`](#kb-setup).

  ```powershell
  kb setup --agents --content "$HOME\Knowledge"
  ```

- **Upgrade or repair.** Keep the configured content path and refresh the
  Git hook and agent skills.

  ```powershell
  kb setup --agents
  ```

Check that the version matches the tag and review the diagnostics.

```powershell
kb --version
kb doctor
```

If `kb doctor` flags instructions or allow rules and you omitted `--agents`,
run `kb setup --agents` on hosts without dotfiles automation. If setup
refused a file, correct the reported problem before retrying. For hosts
managed by dotfiles, use [`kb setup --print`](#kb-setup---print) to update
the source files instead.

If a write fails with `ModuleNotFoundError` even though the hook check
passed, reinstall the same tag and run `kb setup` again. The hook check
runs `kb --version`, which only loads some of the dependencies.

### Windows configuration

- `kb observe`, `kb gap`, and harvesting commit to the content repository, so
  Git needs an identity. A fresh Git for Windows install has none:

  ```powershell
  git config --global user.name "Your Name"
  git config --global user.email "you@example.com"
  ```

- Git refuses a repository on a network share owned by another account, such
  as an `origin` on a NAS, with "detected dubious ownership". Trust each such
  repository by the UNC path that Git prints:

  ```powershell
  git config --global --add safe.directory '%(prefix)///server/share/content.git'
  ```

- Write paths in a hand-edited `config.toml` with `/`, or in a literal string:
  `content = 'C:\Users\me\Knowledge'`. In a basic string, each backslash
  must be doubled. `kb setup` writes the escaped form.
- Git for Windows sets `core.autocrlf=true` system-wide. A content repository
  made by `kb setup --init` has `* text=auto eol=lf`, which overrides it, and
  `kb doctor` checks it. `kb` writes LF, stores CRLF from standard input as
  LF, and drops the byte-order mark that Windows PowerShell adds to piped UTF-8.
- The pre-commit hook is a POSIX `sh` script. Git for Windows runs it with its
  own `sh`.
- `kb setup --print allow-claude` includes `PowerShell(kb COMMAND *)` rules,
  because Claude Code on Windows runs commands through either its Bash or its
  PowerShell tool.
- Register the sync task as described in
  [Register the Windows task](#register-the-windows-task).
- A cloned `knowledge-base-core` keeps `.python-version` at 3.15; pass
  `--python 3.14` to `uv sync` and `uv run` on Windows. Tests that create
  symbolic links are skipped unless Developer Mode is on.

## Development

Requires [uv](https://docs.astral.sh/uv/) 0.13 or newer and [just](https://just.systems/).

The `.python-version` file selects Python 3.15. uv 0.13 or newer can
download its final release. The lower uv minimum in `pyproject.toml` lets
Dependabot update the lock on Python 3.11; CI tests that minimum.

```sh
just sync           # Install the locked development environment.
just hooks-install  # Install the pre-commit hook, which runs `just lint`.
just check          # Run lint, type-check, and test.
just eval           # Score retrieval against the question sets under tests/fixtures.
just eval-live      # Score private retrieval sets against the configured content repository.
```

`just eval-live` discovers `benchmarks/retrieval/*/questions.json` under the
same content root as `kb recall`. Each file uses the fixture question format.
Keep supporting files beside it. Only `questions.json` is scored.
Discovery selects sets declaring the requested mode (default `curated`).
Use `just eval-live --mode combined` for combined sets. Naming a directory
with `just eval-live SET` allows any mode, as with an explicit file.
For a historical comparison, run `just eval QUESTIONS CONTENT` with a
question file and a separate checkout of the desired content revision.
Keep private benchmark data and reports in the private repository.

Run `just` to list every recipe.

Test coverage includes branches and Python subprocesses, including CLI and Git
hook executions. The E2E harness passes coverage's configuration into its isolated
environments. `just test tests/e2e --cov-fail-under=0` reports E2E coverage alone;
`just check` enforces the 90% floor across the full suite. `just package-check`
separately validates the installed wheel in a clean environment.

## Releasing

```sh
just release patch  # Or minor or major. Runs `just check`, then commits and tags.
git push origin HEAD vX.Y.Z
```

## License

[CC0 1.0 Universal](LICENSE.md)
