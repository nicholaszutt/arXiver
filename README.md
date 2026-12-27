# arXiver

arXiver reads the new papers on arXiv, asks an AI model (from OpenAI or
Anthropic, your choice) to sort each one into categories you define, and writes a digest you open in your web browser.
It can also watch for new papers by people you name.

Everything stays in this folder. Put the folder wherever you like and rename
it if you wish.

## Setting up (once, about five minutes)

You need two things:

- **An API key** from OpenAI (<https://platform.openai.com/api-keys>) or
  from Anthropic (<https://platform.claude.com/settings/keys>). arXiver
  uses OpenAI unless you change that; see *Choosing the AI model* below.
- A free helper tool called **uv**, which fetches the right version of
  Python for arXiver so you do not have to install Python yourself.

### Windows

1. Install uv: press the Windows key, type `cmd`, press Enter, then type
   `winget install --id=astral-sh.uv -e` and press Enter. Close that window
   when it finishes.
   If `winget` is refused, open PowerShell instead and run
   `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`.
2. Double-click **arXiver.bat** in this folder. If Windows shows a blue
   "Windows protected your PC" box, choose *More info*, then *Run anyway*.
3. Press `k`, paste your API key, press Enter.

### Mac

1. Install uv: open Terminal, paste
   `curl -LsSf https://astral.sh/uv/install.sh | sh` and press Return.
2. Double-click **arXiver.command** in this folder. The first time, macOS
   may refuse because the file was downloaded: right-click it, choose
   *Open*, then *Open* again.
3. Press `k`, paste your API key, press Return.

### Linux

1. Install uv: `curl -LsSf https://astral.sh/uv/install.sh | sh`
2. Run `./arXiver.sh` in this folder.
3. Press `k`, paste your API key, press Enter.

The first start takes a minute while uv downloads what it needs. The key is
stored in your computer's own password store (Windows Credential Manager,
macOS Keychain, or the Linux keyring), not in this folder.

## Using it

Start arXiver the same way each time. The menu shows when it last ran:

| Key | What it does |
|---|---|
| Enter | Fetch new papers now, then open the digest in your browser |
| `k` | Enter or change the API key |
| `s` | Turn the automatic daily fetch on or off |
| `c` | Open the settings file |
| `d` | Open the list of all digests |
| `q` | Quit |

**Fetching by hand.** Each fetch picks up from the last successful one, so
it does not matter whether you run it daily or after a week away. After a
long break it goes back at most 14 days. The very first run reports the last
3 days. Papers are never repeated between digests.

**Fetching automatically.** Press `s` and arXiver fetches by itself once per
weekday, shortly after the hour set in the settings (06:00 UTC unless you
change it), or as soon as your computer is next on. Turning it on needs no
administrator rights. If you later move or rename the folder, press `s`
twice to turn it off and on again. On a Mac, keep the folder outside
Documents, Desktop and Downloads if you use this, because macOS restricts
background programs there.

Digests are saved in `summaries/`; `summaries/index.html` lists them all.

## Making it yours

Press `c` to open `config.toml`. The notes inside explain each setting. The
ones you are most likely to change:

- **`[arxiv] categories`**: which parts of arXiv to read. List one or
  several, for example `["quant-ph", "physics.atom-ph"]`.
- **`[digest] title`**: the title at the top of each digest.
- **`[classification] reader`**: one sentence about who the digest is for.
- **`[[category]]` blocks**: the sections of your digest. Each has a `name`,
  a `heading` (the section title you see), and a plain-English `rule` for
  what belongs there. Add, remove, rename or reorder them freely; a paper
  goes into the first one whose rule fits. `collapsed = true` makes a
  section start folded shut.
- **`[watched_authors]`**: `names` lists people whose new papers you want
  flagged, and `heading` is the title of their section.

The file ships with a worked example for trapped-ion and qudit quantum
computing. Changing the categories or the model makes arXiver sort papers
afresh from the next run on; old digests stay as they are.

## Choosing the AI model

The `[ai]` section of `config.toml` says whose model does the sorting:

```toml
[ai]
provider = "anthropic"    # or "openai"
```

Each provider has its own section, `[openai]` and `[anthropic]`, where
`model` names the model to use. The file lists the usual Claude choices;
any model your account can use will work.

After changing the provider, start arXiver and press `k` to enter that
provider's key. The two keys are stored separately, so switching back later
needs no retyping. The menu shows which model and provider are in use.

## Cost

Each paper is one short request to the AI provider. A normal day in one
arXiv category is on the order of a hundred to two hundred papers. Check the
price of the model named in `config.toml` on the provider's pricing page;
the difference between a provider's largest and smallest model is large.

## If something goes wrong

- **"Problem with the settings"**: `config.toml` has a mistake. The message
  names the line. Text needs "quotes" and lists need commas.
- **"... rejected the API key"**: press `k` and enter a working key. The
  key has to belong to the provider named in `[ai]`: an OpenAI key does
  not work for Anthropic, or the other way round.
- **Nothing happens on a schedule**: start arXiver and check that the menu
  says *Automatic daily fetch: on*.
- **Anything else**: `data/arxiver.log` records every run. Send that file
  along when you ask for help; it never contains your API key.

To start completely fresh, delete the `data` folder. Your digests in
`summaries` are kept, but the next run counts as a first run.

## For the command line

```
arxiver.py                      menu
arxiver.py run                  fetch whatever is new
arxiver.py run --dry-run        fetch and count only: no AI calls, no files
arxiver.py run --since DATE     report everything submitted since YYYY-MM-DD
arxiver.py setup                enter or change the API key
arxiver.py schedule on|off|status
```

Run these through the launcher (`arXiver.bat run --dry-run`,
`./arXiver.sh run --dry-run`) or with `uv run --script arxiver.py ...`.
Setting the environment variable `OPENAI_API_KEY` (or `ANTHROPIC_API_KEY`,
when Anthropic is the provider) overrides the stored key.
All dates and times are UTC.
