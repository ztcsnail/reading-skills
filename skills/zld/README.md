# zld

Batch ebook resolver and downloader for Z-Library, packaged as an agent skill
for [Claude Code](https://code.claude.com) and
[Codex](https://developers.openai.com/codex). One folder serves both tools.

It wraps the [heartleo/zlib](https://github.com/heartleo/zlib) command-line
client. You hand it a list of `Title :: Author` lines; it picks one healthy
Z-Library domain, logs in once, finds the best-matching edition for every line
behind a fixed confidence gate, downloads the matches one at a time, and prints
a Markdown table with exactly one row per requested line.

Policy lives in the helper script, not in the model that calls it. The model
cannot lower the gate, hand-pick a candidate, or change the format order,
because the helper exposes no flag for any of that.

## Layout

| Path | Purpose |
|---|---|
| `SKILL.md` | Skill instructions loaded by Claude Code and Codex |
| `agents/openai.yaml` | Codex sidecar: display name and invocation policy |
| `scripts/zld.py` | The helper. Python 3, standard library only |
| `tests/test_zld.py` | Offline unit tests; nothing in them touches the network, `zlib`, or `brew` |

## Install

Requirements: macOS or Linux, Python 3, the `zlib` CLI on your `PATH`, and a
Z-Library account. Nothing else is needed; the helper uses only the Python
standard library.

### 1. Install the zlib CLI

zld drives [heartleo/zlib](https://github.com/heartleo/zlib), a Go program
distributed through its own Homebrew tap. Either let zld install it or do it
yourself.

**Let the doctor do it.** On a machine with Homebrew, the first `doctor` run
(step 4) notices that `zlib` is missing and runs:

```bash
brew tap heartleo/tap && brew install heartleo/tap/zlib
```

**Or install it by hand,** using any of the upstream methods:

```bash
# Homebrew (macOS / Linux)
brew install heartleo/tap/zlib

# upstream installer script (macOS / Linux)
curl -fsSL https://raw.githubusercontent.com/heartleo/zlib/main/install.sh | sh

# Go 1.25 or newer
go install github.com/heartleo/zlib/cmd/zlib@latest
```

Whichever way, confirm the binary is on your `PATH`:

```bash
zlib version     # prints e.g. "zlib version 0.0.8"
```

Upgrade later with `brew upgrade heartleo/tap/zlib`.

On Windows, install it with winget, or unpack the `windows_x86_64` or
`windows_arm64` zip from the
[releases page](https://github.com/heartleo/zlib/releases) and put `zlib.exe`
on your `PATH`:

```powershell
winget install heartleo.zlib
```

Building from source is covered in the
[upstream README](https://github.com/heartleo/zlib#install). The doctor's
automatic install is Homebrew-only, so on Windows install the CLI first; once
it is on `PATH` the doctor finds it and carries on. See
[Windows](#windows) below for what else differs there.

### 2. Give zld your credentials

Create `~/.config/zlib/.env`, the same file the `zlib` CLI keeps its own
settings in, and make it readable by you alone:

```bash
mkdir -p ~/.config/zlib
touch ~/.config/zlib/.env && chmod 600 ~/.config/zlib/.env
```

```dotenv
EMAIL=you@example.com
PASSWORD=your-password
# optional
ZLIB_PROXY=http://127.0.0.1:6152
ZLIB_DOWNLOAD_RETRIES=3
```

Environment variables with the same names take precedence over the file. The
file is read as literal `KEY=value` pairs and is never executed. `EMAIL` and
`PASSWORD` are read by zld, which hands them to `zlib login`; the CLI keeps a
session, not your password.

You do not need to pick a mirror or log in by hand. On every run zld probes
the candidate mirrors with `zlib doctor --eapi --json`, takes the first one
reported `healthy`, remembers it for 45 minutes, and logs in over the EAPI
with that domain. A `ZLIB_DOMAIN` line that a manual `zlib login` may have
written into the same file is ignored for that reason.

If you have already logged in with the CLI, the session in
`~/.config/zlib/session.json` is reused and the credentials become optional;
the doctor then reports `warn` for credentials rather than `FAIL`.

### 3. Install the skill

The authoritative skill folder on this machine is `D:\AI\Codex\skills\zld`
(WSL: `/Users/tiancongzhao/AI/.agents/skills/zld`). Edit and update that folder directly.
Codex loads it through its global discovery entry, which is a symbolic link
to this folder, not another copy. The previous D-drive and Claude skill paths
are no longer used.

Credentials stay in `~/.config/zlib/`, the mirror cache in `~/.cache/zld/`,
and downloads in `~/zld-books` or the directory specified with `--dir`.

### 4. Run the doctor

| Where | Command |
|---|---|
| Claude Code | `/zld doctor` |
| Codex | `$zld doctor` |
| Shell | `python3 /Users/tiancongzhao/AI/.agents/skills/zld/scripts/zld.py doctor` |

It checks the CLI, the credentials, the mirror, and the login session, and
installs the CLI if it is missing. What each row means is under
[What the doctor checks](#what-the-doctor-checks).

### Windows

The zlib CLI supports Windows. zld itself is standard-library Python with no
macOS-only calls, but it has only ever been run on macOS, so treat Windows as
untested rather than unsupported. What is known:

- The doctor cannot install the CLI for you there, because its installer is
  Homebrew. Install `zlib` first (step 1); once it is on `PATH` the doctor
  proceeds normally.
- The credentials file is in the same place on every platform. Both zld and
  the CLI resolve `~/.config/zlib/.env` from your home directory, which on
  Windows is `%USERPROFILE%`, not the AppData folder.
- The Codex symlink in step 3 needs `mklink /D` from an elevated prompt or
  with Developer Mode on. The test that checks the symlink is skipped when
  the Codex entry is absent.
- The test suite is written to run on Windows but has not been run there.

## Use

Give the skill one book per line. The author is optional; the first `::`
separates title from author.

```text
Pride and Prejudice :: Jane Austen
Frankenstein :: Mary Shelley
The Odyssey
```

In Claude Code, `/zld` followed by the list resolves it and asks before
downloading. In Codex, mention `$zld` in a message that contains the list.

From a shell, the helper reads the list on stdin:

```bash
python3 /Users/tiancongzhao/AI/.agents/skills/zld/scripts/zld.py resolve <<'BOOKS'
Pride and Prejudice :: Jane Austen
Frankenstein :: Mary Shelley
BOOKS

python3 /Users/tiancongzhao/AI/.agents/skills/zld/scripts/zld.py download --dir ~/Books <<'BOOKS'
Pride and Prejudice :: Jane Austen
BOOKS
```

| Subcommand | Input | Effect |
|---|---|---|
| `doctor` | none | Check the CLI, credentials, domain, and session; install the CLI if missing |
| `resolve` | title list on stdin | Report the best match per line; download nothing |
| `download [--dir DIR]` | title list on stdin | Resolve, then download every match (default `~/zld-books`) |

Exit status is `0` when every row is fine, `1` when at least one row `failed`
(the table is still complete), and `2` on a fatal error (`Error: …` on stderr,
no table).

## What the doctor checks

| Check | `ok` | `warn` | `FAIL` |
|---|---|---|---|
| zlib CLI | found and reports a version | | missing and not installable, or does not run |
| credentials | `EMAIL` and `PASSWORD` present | absent; relying on an existing session | |
| domain | a healthy EAPI domain was found | | no healthy domain |
| session | authenticated, quota left | authenticated, daily quota spent | no session and login failed |

The doctor re-probes the domain every time. Ordinary runs reuse the last
healthy domain for 45 minutes.

## How a match is chosen

1. **Formats in order** `epub`, `mobi`, `pdf`. The first format with a gated
   match wins, and a later format is never searched after one matched. A
   format whose only hits are ambiguous stops the search rather than falling
   through to the next format.
2. **Confidence gate.** Title similarity, blended with author similarity when
   an author was given (80% title, 20% author). Below 0.60 the hit is dropped.
   A clearly wrong or missing author drops it regardless of the title score.
3. **Derivatives are rejected** unless the request asked for one: study
   guides, summaries, workbooks, companions, abridgements, anthologies and the
   like.
4. **Ambiguity is reported, not guessed.** Hits within 0.04 of the best score
   that are materially different works (different title, volume number, or
   author) produce `skipped-ambiguous` with the contenders listed.
5. **Same work, several uploads:** the smallest file wins.

## Outcomes

| Outcome | Meaning |
|---|---|
| `resolved` | A match passed the gate (`resolve` mode; nothing downloaded) |
| `downloaded` | Saved; the row shows the final path |
| `skipped-existing` | The same work is already in the destination, or was requested twice in this batch |
| `skipped-no-match` | Nothing passed the gate in any format |
| `skipped-ambiguous` | Two or more different works scored too close to call |
| `failed` | The search or download errored; the detail is sanitized |

Downloads run one at a time with a random 2–5 second pause between them. A
saved `Name (Author).epub` is renamed to `Name.epub`; an existing file is never
overwritten.

## Safety properties

- Every external command is an argv list run without a shell.
- The `zlib` child process gets a minimal environment: never `EMAIL`,
  `PASSWORD`, or unrelated tokens from the parent shell.
- Credentials, proxy user-info, and `--password` / `--email` arguments are
  redacted from every error the helper prints.
- The domain cache (`~/.cache/zld/domain.json`) is written atomically with
  mode `0600`, keyed by a hash of the proxy setting, and expires after 45
  minutes.
- Only three subcommands exist. There is no flag to lower the gate, pick a
  candidate, or change the format order.

## Tests

```bash
python3 -m pytest tests -q        # or: python3 -m unittest discover tests
```

The suite is offline. It also checks that `SKILL.md` documents every
subcommand and outcome the helper actually has, and that the Codex entry is a
symlink, not a copy, and shows the same files as this folder.

## Legal

Downloading a book is your responsibility under the copyright law that applies
to you. This tool automates the `zlib` client; it does not change what you are
entitled to download.
