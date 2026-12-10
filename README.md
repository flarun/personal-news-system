# Personal News Briefing

A Python application that collects recent articles from RSS/Atom feeds, groups
them by your chosen topics, optionally summarizes them with Gemini or Ollama,
and creates Markdown, HTML, and (optionally) PDF reports. Your topic names,
audience, prompt, and feed URLs live in a local TOML file rather than in the
Python source.

## Setup

Requires Python 3.11+. Tkinter is needed only for the desktop interface. Install
Python with Tk support (on Ubuntu, this is commonly the `python3-tk` OS package).

Create a virtual environment using the command for your shell:

**Windows PowerShell**
```bash
py -m venv .venv
.venv\Scripts\Activate.ps1
```

**macOS / Ubuntu (bash or zsh)**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

Then, on all platforms:
```bash
python -m pip install -e .
# Optional PDF generation:
python -m pip install -e '.[pdf]'
```

Create a generic private config, then edit it:

```bash
python weekly_briefing.py --init-config
```

This creates a generic per-user config outside the repository: under
`XDG_CONFIG_HOME` (or `~/.config`) on Linux, `%APPDATA%` on Windows, and
`~/Library/Application Support` on macOS. The config has restrictive
permissions where the platform supports them. It contains topics and feed
URLs, not API keys. The generic
[`newsbriefing/example.toml`](newsbriefing/example.toml) documents the TOML format. Add
one `[[topics]]` table per topic and one `[[topics.feeds]]` table per RSS/Atom
feed. Configuration is validated when loaded.

The checked-in template contains only placeholder interests and feed URLs.
The app's default config and report locations are outside the source directory;
avoid putting private config files or reports into the project tree.

## AI summaries

The default provider setting is `auto`: Gemini is used when
`GEMINI_API_KEY` is available, otherwise a running local Ollama server is
used if found. Set `backend` in the TOML file (or `SUMMARY_BACKEND`) to
`gemini`, `ollama`, or `none` to select explicitly.

For Gemini, the recommended option is the OS credential store (Windows
Credential Manager, macOS Keychain, or a Linux Secret Service keyring):

```bash
python weekly_briefing.py --store-gemini-key
```

The key is entered without echo and is not written to the project or config.
The command also imports a key from the legacy `~/.weekly_briefing.env` file
if present. On Linux, secure storage requires an available Secret Service
keyring. If that is unavailable, the command reports the issue; use an
environment variable or keep the legacy key file outside the project with
restrictive permissions instead. Environment variables take precedence.
`GEMINI_MODEL` optionally overrides model discovery. For Ollama, set
`OLLAMA_MODEL` and/or `OLLAMA_HOST` if needed. Summaries use headlines and
feed snippets, not full articles; source links remain in the report.

## Run

```bash
python weekly_briefing.py                  # Generate today's report
python weekly_briefing.py --gui             # Open desktop UI
python weekly_briefing.py --open            # Generate/open today's report
python weekly_briefing.py --open --fresh    # Rebuild today's report
python weekly_briefing.py --latest          # Open newest existing report
python weekly_briefing.py --store-gemini-key # Save Gemini key in OS credential store
python -m unittest discover -s tests         # Run tests without network calls
```

On Windows, use `py weekly_briefing.py` or `.venv\Scripts\news-briefing.exe`
in place of `python weekly_briefing.py`.

Reports are written to the standard per-user data location by default:
`XDG_DATA_HOME` (or `~/.local/share`) on Linux, `%LOCALAPPDATA%` on Windows,
and `~/Library/Application Support` on macOS. Change the destination and other
limits under `[settings]` in your private TOML config. Generated reports may
reveal your interests and should remain local.

## Privacy

- Personal topics, audience preferences, feed URLs, and prompts are stored in
  the per-user TOML file, not in application source or the generic template.
- Gemini credentials are stored in the OS credential store when configured,
  or may be provided through the process environment.
- Reports are written outside the project directory by default.
- `.gitignore` excludes local config, key files, and generated reports as a
  secondary safeguard. Never force-add these files or include them in an
  archive. Check staged changes before sharing with `git status`.
