# arXiver

arXiver reads the new papers on arXiv, asks an AI model (from OpenAI or
Anthropic, your choice) to sort each one into categories you define, and writes a digest you open in your web browser.
It can also watch for new papers by people you name. Left to fetch by
itself every weekday, it also keeps one page per week that shows the week's
papers together, the best first, and grows as the week goes on.

Everything stays in this folder. Put the folder wherever you like and rename
it if you wish.

## Setting up (once, about five minutes)

You need three things:

- **This folder on your computer.** On the project's GitHub page, press the
  green **Code** button, choose **Download ZIP**, and unpack the ZIP file
  (on Windows: right-click it and choose *Extract All*; do not run arXiver
  from inside the ZIP). If you use git, `git clone` works as well.
- **A way to reach an AI model.** One of:
  - **Claude Code**, installed and signed in on this computer (through a
    company plan, for example). There is then no key to enter; see
    *Without an API key* below.
  - **An API key from Anthropic** (<https://platform.claude.com/settings/keys>).
  - **An API key from OpenAI** (<https://platform.openai.com/api-keys>).

  arXiver asks which of the three you want the first time you start it.
- A free helper tool called **uv**, which fetches the right version of
  Python for arXiver so you do not have to install Python yourself.

### Windows

1. Install uv: press the Windows key, type `cmd`, press Enter, then type
   `winget install --id=astral-sh.uv -e` and press Enter. Close that window
   when it finishes.
   If `winget` is refused, open PowerShell instead and run
   `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`.
2. Double-click **arXiver.bat** in this folder. Windows usually hides the
   `.bat` ending, so several files there look like they are all called
   "arXiver": the one to open is the one whose *Type* is **Windows Batch
   File** (its icon is a small window with gears). If Windows shows a blue
   "Windows protected your PC" box, choose *More info*, then *Run anyway*.
3. Answer the questions: first which AI model to use (type `1`, `2` or
   `3`; if you chose a key, paste it and press Enter), then whose papers to
   watch for, which topics to sort by, which arXiv categories to read, and
   whether arXiver should also fetch by itself every weekday.
   Pressing Enter at any of these takes what is shown.

### Mac

1. Install uv: open Terminal, paste
   `curl -LsSf https://astral.sh/uv/install.sh | sh` and press Return.
2. Double-click **arXiver.command** in this folder. The first time, macOS
   may refuse because the file was downloaded: right-click it, choose
   *Open*, then *Open* again.
3. Answer the questions: first which AI model to use (type `1`, `2` or
   `3`; if you chose a key, paste it and press Return), then whose papers to
   watch for, which topics to sort by, which arXiv categories to read, and
   whether arXiver should also fetch by itself every weekday.
   Pressing Return at any of these takes what is shown.

### Linux

1. Install uv: `curl -LsSf https://astral.sh/uv/install.sh | sh`
2. Run `./arXiver.sh` in this folder.
3. Answer the questions: first which AI model to use (type `1`, `2` or
   `3`; if you chose a key, paste it and press Enter), then whose papers to
   watch for, which topics to sort by, which arXiv categories to read, and
   whether arXiver should also fetch by itself every weekday.
   Pressing Enter at any of these takes what is shown.

The first start takes a minute while uv downloads what it needs. A key is
stored in your computer's own password store (Windows Credential Manager,
macOS Keychain, or the Linux keyring), not in this folder.

Afterwards, press `i` in the menu if you want an arXiver icon on your
desktop that opens your digests.

## Using it

Start arXiver the same way each time. The menu shows when it last ran:

| Key | What it does |
|---|---|
| Enter | Fetch new papers now, then open the page of the week so far in your browser |
| `w` | Open the latest week: its papers together on one page |
| `k` | Enter or change the API key (or check the Claude Code sign-in) |
| `p` | Choose again between Claude sign-in, Claude API key and OpenAI API key |
| `t` | Change the authors to watch, the topics and the arXiv categories |
| `s` | Turn the automatic daily fetch on or off |
| `a` | Appearance: choose the colours of the digests |
| `c` | Open the settings file |
| `d` | Open the list of all weeks and digests |
| `i` | Put arXiver's icon on your desktop and among your programs |
| `q` | Quit |

**Fetching by hand.** Each fetch picks up from the last successful one, so
it does not matter whether you run it daily or after a week away. After a
long break it goes back at most 30 days. The very first run reports the last
10 days, which is about 600 papers in quant-ph and takes a while (longest
through Claude Code); to start smaller, lower `first_run_days` in
`config.toml` before that run. Papers are never repeated between digests.

**Fetching automatically.** arXiver can fetch by itself every weekday, so
that each morning's papers are waiting for you and the week's page (below)
grows day by day. The first start asks whether you want this, and pressing
Enter there says yes; `s` in the menu turns it off or on again later. It
fetches shortly after the hour set in the settings (06:00 UTC unless you
change it), or as soon as your computer is next on. Turning it on needs no
administrator rights. If you later move or rename the folder, press `s`
twice to turn it off and on again. On a Mac, keep the folder outside
Documents, Desktop and Downloads if you use this, because macOS restricts
background programs there.

Digests are saved in `summaries/`. `summaries/index.html` lists everything
in two columns: each week's page on the left, each day's digest on the
right, the newest first, under one search box.

**An icon on your desktop.** Press `i` in the menu and arXiver puts its
icon where you start programs and on your desktop. Opening the icon shows
the list of your weeks and digests in your browser. It does not fetch
anything, and no window with text appears: that is what the automatic
fetch is for, or arXiver's menu.

One step further is this menu, in a window of its own, to fetch now or to
change the settings without your having to find the folder. On Linux it is
under the icon's right mouse button, as "Settings, and fetch now": find
arXiver in the list of your applications and click it there with the right
mouse button (the file on the Desktop has no such entry). If the entry is
missing, press `i` once more; if it still is, log out and in again. Windows
and Mac give an icon no entry of its own there, so on those a second entry
called **arXiver settings** sits beside the icon.

| | The icon | This menu |
|---|---|---|
| Windows | on the Desktop and in the Start menu | "arXiver settings" in the Start menu |
| Mac | in the Applications folder of your home folder, with a link on the Desktop (drag it to the Dock if you like) | "arXiver settings" in the same Applications folder |
| Linux | among your applications, and a file on the Desktop (some desktops ask you to allow it before it starts) | the icon's right mouse button, among your applications |

The icon remembers where this folder is, so press `i` again if you move or
rename the folder. To be rid of it, delete it like any other file.

**A week on one page.** Besides the daily digests, every week (Monday to
Sunday) gets a page of its own that puts its digests together, so that you
need not open each day's digest: one set of **Top picks** for the whole
week, then every section with its papers from all the week's days, the
best-scored first. The page says at its top which days it has, for example
"Monday 28 December – Thursday 31 December 2026". arXiver writes it again
after every fetch: Monday's fetch starts the page, Tuesday's papers are
sorted into it on Tuesday, and so on. The first fetch of the next week
starts a new page, and the finished one stays as it is. Each paper says
which digest it came in, and during the week those of the latest digest
are marked **New**. The buttons under the search box show one day's papers
only, and each week's page links to the week before and the week after.
Press `w` in the menu to open the latest week; it is also the page that
opens after a fetch you start yourself. The pages are files named
`arXiver_week_` and the date of the week's Monday.
`[week]` in `config.toml` sets how many top picks a week has; `page =
false` switches these pages off, and a fetch then opens its own digest.
Weeks from before arXiver had these pages get one too, without the papers'
abstracts. With `format = "org"` there are no such pages.

**Reading a digest.** Every paper has a score from 1 to 10: the model's
estimate of how much you would want to read it. A digest opens with **Top
picks**, the best-scored papers of the day from any section, and each
section lists its best-scored papers first. Sections you marked as
`collapsed` show only their title and a count until you click them. Under
each paper are links to its arXiv abstract page, its PDF and arXiv's HTML
version (arXiv has no HTML version of some papers, mostly older ones or
ones submitted as a PDF only; the link then leads to a "not available"
page).

**Colours.** Press `a` to choose how the digests look: `auto` (light or
dark, whichever your computer is set to), `light`, `dark`, `pink` (dark,
with pink), one of four well-known colour schemes: `nord`, `dracula`,
`gruvbox` (all three dark) and `solarized` (light), or `nico`, the
author's own (dark, orange with light blue). The choice shows at
once in the list of digests and in the digests you already have; reload a
page that is open in your browser. A digest you send to somebody as a
single file has the colours it was made with.

**Searching old digests.** The box at the top of the list of all digests
(`d` in the menu) searches every paper in every digest you still have:
type words from a title, an author's name, a summary or a section title.
It finds papers from digests made from this version on.
Every digest has the same search box at its top: type there and press
"Search past and present papers" to see the results in the list of all
digests (with the box empty, the button just opens that list). Each result
has buttons for the paper's arXiv page and its PDF. Words may come in any
order; `!word` leaves out papers that have it; capitals count only if you
type one.

## Making it yours

The first start asks for the three things most people change: the authors
to watch, the topics, and the arXiv categories. `t` in the menu asks them
again. A topic you type becomes a section with a one-line rule ("... is a
main subject of the paper"); for a rule that sorts better, write a fuller
one in `config.toml`.

Press `c` to open `config.toml`. The notes inside explain each setting. The
ones you are most likely to change:

- **`[arxiv] categories`**: which parts of arXiv to read. List one or
  several, for example `["quant-ph", "physics.atom-ph"]`.
- **`[digest] title`**: the title at the top of each digest.
- **`[digest] theme`**: the colours of the digests (`a` in the menu sets
  this too).
- **`[week] page`** and **`top_picks`**: whether each week gets a page
  with its digests together (`false` switches that off), and how many top
  picks such a page has.
- **`[digest] top_picks`** and **`top_picks_min_score`**: how many papers
  the Top picks section may hold (0 leaves it out), and the score a paper
  needs to get in.
- **`[classification] reader`**: one sentence about who the digest is for.
- **`[[category]]` blocks**: the sections of your digest. Each has a `name`,
  a `heading` (the section title you see), and a plain-English `rule` for
  what belongs there. Add, remove, rename or reorder them freely; a paper
  goes into the first one whose rule fits. `collapsed = true` makes a
  section start folded shut.
- **`[watched_authors]`**: `names` lists people whose new papers you want
  flagged, and `heading` is the title of their section. arXiv finds a name only as it is spelled, so
  arXiver also searches for each name with initials ("Chris Monroe" finds
  "C. Monroe" too); a different first name on some papers ("Christopher
  Monroe") needs an entry of its own.

The file ships with a worked example for trapped-ion quantum computing:
sections for trap design, two-qubit gates and scaling, and three authors
to watch. Changing the categories or the model makes arXiver sort papers
afresh from the next run on; old digests stay as they are.

## Choosing the AI model

arXiver asks whose model does the sorting the first time you start it, and
`p` in the menu asks again. Your answer is kept in the `[ai]` section of
`config.toml`, where you can also set it by hand:

```toml
[ai]
provider = "anthropic"    # or "openai", or "claude_code"
```

Each provider has its own section, `[openai]` and `[anthropic]`, where
`model` names the model to use. The file lists the usual Claude choices;
any model your account can use will work.

If you change the provider by hand, start arXiver and press `k` to enter
that provider's key. The two keys are stored separately, so switching back later
needs no retyping. The menu shows which model and provider are in use.

### Without an API key: Claude Code

If Claude Code is installed on your computer and signed in (through a
company plan, for example), arXiver can sort the papers through it:
choose "Claude sign-in" when arXiver asks. This is also what
`config.toml` is set to as it ships (`provider = "claude_code"`).

There is then no key to enter. arXiver runs the `claude` program once per
paper, and that program uses its own sign-in. Things to know:

- **Signing in** is done in Claude Code, not in arXiver: open a terminal
  and run `claude auth login`. The arXiver menu shows whether Claude Code
  is signed in, and `k` checks it again.
- **Usage** counts against your Claude plan, like anything else you do in
  Claude Code. The `[claude_code]` section of `config.toml` lists lighter
  models.
- **It is slower**: each paper starts Claude Code afresh, so a normal day
  takes several minutes.
- **Sign-ins expire.** When that happens a scheduled run reports that
  Claude Code is not signed in; sign in again and the next run catches up.
- **Whose access it is**: this is meant for your own use under your own
  sign-in. If your Claude access comes from your employer, ask whoever
  manages it before relying on this.
- If an `ANTHROPIC_API_KEY` is set on your computer, arXiver hides it from
  Claude Code for these runs, so that the sign-in is used and the key is
  not billed.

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
- **"Claude Code is not signed in"** or **"... was not found"** (only
  with `provider = "claude_code"`): open a terminal and run
  `claude auth login`, or install Claude Code. If it is installed but not
  found, put its full path in `[claude_code] command` in `config.toml`.
- **Nothing happens on a schedule**: start arXiver and check that the menu
  says *Automatic daily fetch: on*.
- **Anything else**: `data/arxiver.log` records every run. Send that file
  along when you ask for help; it never contains your API key.

To start completely fresh, delete the `data` folder. Your digests in
`summaries` are kept, but the next run counts as a first run, and the page
of the current week starts again from that run.

## For the command line

```
arxiver.py                      menu
arxiver.py run                  fetch whatever is new
arxiver.py run --dry-run        fetch and count only: no AI calls, no files
arxiver.py run --since DATE     report everything submitted since YYYY-MM-DD
arxiver.py week                 open the page of the latest week
arxiver.py icon                 put arXiver's icon on the desktop
arxiver.py setup                enter or change the API key
arxiver.py schedule on|off|status
```

Run these through the launcher (`arXiver.bat run --dry-run`,
`./arXiver.sh run --dry-run`) or with `uv run --script arxiver.py ...`.
Setting the environment variable `OPENAI_API_KEY` (or `ANTHROPIC_API_KEY`,
when Anthropic is the provider) overrides the stored key.
All dates and times are UTC.

## Licence

MIT. See [LICENSE](LICENSE).
