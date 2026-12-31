#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "keyring>=25",
#     "truststore>=0.10",
# ]
# ///
"""arXiver: a digest of new arXiv papers, sorted into your own categories.

Everything lives in the folder that holds this file, wherever that is:
config.toml (your settings), summaries/ (the digests, and one page for each
week that puts its digests together) and data/ (state, cache and log).
All dates and times are UTC.

How a run decides what to fetch
-------------------------------
arXiv only exposes a paper (API and RSS alike) after its nightly
announcement, often days after the paper's submission date.  Asking for
"papers submitted since yesterday" therefore misses whole batches.  Instead,
every run

1. searches a submission-date window that starts some days (lookback_days)
   before the last *successful* run, but never further back than
   max_catchup_days, and
2. keeps only papers that no earlier digest listed (data/seen.json).

The latest announcement is cross-checked too: from the RSS feed or, when the
feed is down or empty, from the listing page.  Papers there that the window
missed are added.

A run only counts as successful when arXiv answered completely.  Otherwise
nothing is lost: the next run looks at the same window again.

Usage
-----
    arxiver.py                      menu (in a terminal), otherwise a run
    arxiver.py run                  fetch whatever is new since the last run
    arxiver.py run --dry-run        fetch and count only: no AI calls, no files
    arxiver.py run --since DATE     report everything submitted since DATE
    arxiver.py week                 open the page of the latest week's papers
    arxiver.py icon                 put arXiver's icon on the desktop
    arxiver.py setup                enter or change the API key
    arxiver.py schedule on|off|status
"""

import argparse
import concurrent.futures
import datetime
import getpass
import hashlib
import html
import json
import os
import plistlib
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import tomllib
import traceback
import unicodedata
import webbrowser
import xml.etree.ElementTree as ET
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, getproxies, urlopen

APP = "arXiver"
VERSION = "1.6"

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.toml"
SUMMARY_DIR = BASE_DIR / "summaries"
DATA_DIR = BASE_DIR / "data"
STATE_PATH = DATA_DIR / "state.json"
SEEN_PATH = DATA_DIR / "seen.json"
SEARCH_INDEX_PATH = DATA_DIR / "search_index.json"
SEARCH_DATA_NAME = "search-data.js"  # in summaries/, read by index.html
THEME_FILE_NAME = "theme.css"  # in summaries/, linked from every page
ICON_DIR = BASE_DIR / "icons"  # arXiver's icon: see make_icon
# In summaries/, a week's papers together: this, the week's Monday, ".html".
WEEK_FILE_PREFIX = "arXiver_week_"
# What each digest holds, kept as data: a week's page is put together from
# it.  Kept longer than a week, so that a page that was deleted can be made
# again.
DIGEST_DATA_DIR = DATA_DIR / "digests"
DIGEST_DATA_KEEP_DAYS = 35
SEARCH_KEEP_DIGESTS = 500
CACHE_PATH = DATA_DIR / "analysis_cache.json"
LOG_PATH = DATA_DIR / "arxiver.log"
LOCK_PATH = DATA_DIR / "run.lock"

KEYRING_SERVICE = "arxiver"

# The services that can do the classification.  OpenAI and Anthropic each
# have their own key, kept under its own name, so switching back and forth
# loses nothing.  Claude Code has no key ("env" is None): arXiver runs the
# `claude` command, which uses the sign-in that command already has.
PROVIDERS = {
    "openai": {
        "label": "OpenAI",
        "env": "OPENAI_API_KEY",
        "keyring_user": "openai-api-key",
        "keys_url": "https://platform.openai.com/api-keys",
    },
    "anthropic": {
        "label": "Anthropic",
        "env": "ANTHROPIC_API_KEY",
        "keyring_user": "anthropic-api-key",
        "keys_url": "https://platform.claude.com/settings/keys",
    },
    "claude_code": {
        "label": "Claude Code",
        "env": None,
        "keyring_user": None,
        "keys_url": None,
    },
}
ANTHROPIC_API_VERSION = "2026-10-21"
# Lets Anthropic pass a request that one of its newer models declines to
# another of its models, instead of returning no answer.
ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"
ANTHROPIC_FALLBACK_MODELS = (
    "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-6",
    "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-6",
    "claude-sonnet-5-5")
# Room for the model's thinking as well as its two-line answer.
ANTHROPIC_MAX_TOKENS = 4096
ANTHROPIC_EFFORTS = ("", "low", "medium", "high", "xhigh", "max")

EX_OK = 0
EX_FAILED = 1
EX_CONFIG = 2
EX_TEMPFAIL = 75  # sysexits.h: try again later

# arXiv announces on Sunday-Thursday evenings at 20:00 US/Eastern, which is
# 00:00 or 01:00 UTC on Monday-Friday depending on daylight saving.  Taking
# the later of the two keeps everything in UTC without a time-zone database.
ANNOUNCE_HOUR_UTC = 1
ANNOUNCE_WEEKDAYS_UTC = (0, 1, 2, 3, 4)  # Monday-Friday

# arXiv asks clients to identify themselves and to send at most one request
# every three seconds.
ARXIV_API_ENDPOINTS = (
    "https://export.arxiv.org/api/query",
    "https://arxiv.org/api/query",
)
ARXIV_RSS_ENDPOINTS = (
    "https://rss.arxiv.org/rss/{categories}",
    "https://arxiv.org/rss/{categories}",
)
ARXIV_LISTING_URL = "https://arxiv.org/list/{category}/new"
ARXIV_TIMEOUT_SECONDS = 45
ARXIV_MAX_RETRIES = 5
ARXIV_PAGE_SIZE = 100
ARXIV_REQUEST_INTERVAL = 3.0
WATCHED_NAMES_PER_QUERY = 40
# The colours a digest page may have: ([digest] theme, what the menu says
# about it, whether it is a light or a dark page, its colours).  Every
# theme gives the same eight colours in the same order:
#   bg      the page                 accent  links, buttons
#   card    the box around a paper   soft    a quiet fill: warnings, score
#   fg      the text                         chips, a button under the mouse
#   muted   the small print          mark    what stands out: a high score,
#   line    borders                          the counts, a watched author
# In most themes the mark is the accent once more.
# Nord, Dracula, Gruvbox and Solarized are the published palettes of those
# names; where a published colour was too faint to read as small print or
# as a link, a darker or lighter one of the same hue stands in for it.
# "nico" is the author's own: Gruvbox's cream text and warm small print on
# the colours of his Emacs (spacemacs-dark's two backgrounds, its
# line-number grey for borders, its tooltip fill), the orange of his
# cursor's trail, and spacemacs-dark's blue, a little lighter, as the mark.
# The tests hold every theme to the usual contrast for text.
THEME_COLOURS = ("bg", "card", "fg", "muted", "line", "accent", "soft",
                 "mark")
THEMES = (
    ("light", "always light", "light",
     "faf9f6 ffffff 1d1c1a 68645d e4e0d8 a51d1d f3efe7 a51d1d"),
    ("dark", "always dark", "dark",
     "171614 1f1e1b ece8e1 a09a90 34322d f08c7d 26241f f08c7d"),
    ("pink", "dark, with pink", "dark",
     "1d141a 271b23 f7e8ef bfa5b3 44303c ff85b8 33222d ff85b8"),
    ("nord", "dark blue-grey (Nord)", "dark",
     "2e3440 3b4252 eceff4 b8c0cf 4c566a 88c0d0 3f4657 88c0d0"),
    ("dracula", "dark, with purple (Dracula)", "dark",
     "21222c 282a36 f8f8f2 a9afcb 44475a bd93f9 343746 bd93f9"),
    ("gruvbox", "dark and warm, with orange (Gruvbox)", "dark",
     "1d2021 282828 ebdbb2 a89984 3c3836 fe8019 32302f fe8019"),
    ("solarized", "light, cream (Solarized)", "light",
     "fdf6e3 fffbf0 073642 526970 e0d9c3 1b6497 eee8d5 1b6497"),
    ("nico", "Nico's: dark, orange with light blue", "dark",
     "212026 292b2e ebdbb2 a89984 44505c fc831b 34323e 69a7dd"),
)
# "auto" is light or dark, whichever the reader's computer is set to.
THEME_CHOICES = (("auto", "light or dark, following your computer"),) \
    + tuple((name, label) for name, label, _, _ in THEMES)
ARXIV_RETRYABLE_HTTP = (408, 429, 500, 502, 503, 504)

AI_TIMEOUT_SECONDS = 90
AI_ATTEMPTS = 4
# One run of the `claude` command: it has to start up as well as answer.
CLAUDE_CODE_TIMEOUT_SECONDS = 180

LOCK_STALE_SECONDS = 3 * 3600
LOG_MAX_BYTES = 2_000_000
CACHE_KEEP_DAYS = 45

_ATOM = "{http://www.w3.org/2005/Atom}"
_OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"
_DC = "{http://purl.org/dc/elements/1.1/}"


class ConfigError(Exception):
    """config.toml is missing, unreadable or does not make sense."""


class ArxivUnavailable(Exception):
    """arXiv could not give a complete answer, even after retries."""


class _TransientArxivError(Exception):
    """A response that looked fine at the HTTP level but was not."""


class FatalAIError(Exception):
    """Retrying cannot help (bad key, no quota, unknown model)."""


class _AIHTTPError(Exception):
    def __init__(self, status, code, message, retry_after=None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


# --------------------------------------------------------------------------
# Settings (config.toml)
# --------------------------------------------------------------------------

_DEFAULTS = {
    "you": {"name": "", "contact_email": ""},
    "arxiv": {"categories": ["quant-ph"]},
    "digest": {"title": "arXiv digest", "format": "html", "theme": "auto",
               "open_in_browser": "manual", "top_picks": 5,
               "top_picks_min_score": 7},
    "week": {"page": True, "top_picks": 10},
    "ai": {"provider": "claude_code", "parallel_requests": 4},
    "openai": {"model": "gpt-6-luna",
               "base_url": "https://api.openai.com/v1"},
    "anthropic": {"model": "claude-opus-5-6",
                  "base_url": "https://api.anthropic.com/v1",
                  "effort": "low"},
    "claude_code": {"model": "claude-opus-5-6", "effort": "low",
                    "command": "claude"},
    "fetch": {"first_run_days": 10, "max_catchup_days": 30,
              "lookback_days": 10},
    "schedule": {"hour_utc": 6, "max_start_delay_minutes": 20},
    "classification": {"reader": "a researcher", "extra_rules": ""},
    "watched_authors": {"heading": "Authors you follow", "names": [],
                        "after": ""},
}


class Config:
    """The settings, checked and with defaults filled in."""

    def __init__(self, raw):
        if not isinstance(raw, dict):
            raise ConfigError("the settings are not a table")

        def value(section, key):
            default = _DEFAULTS[section][key]
            table = raw.get(section, {})
            if not isinstance(table, dict):
                raise ConfigError(f"[{section}] should be a section, "
                                  "not a single value")
            found = table.get(key, default)
            if key == "open_in_browser":
                ok = isinstance(found, (bool, str))
            elif isinstance(default, bool):
                ok = isinstance(found, bool)
            elif isinstance(default, int):  # true/false is not a number
                ok = isinstance(found, int) and not isinstance(found, bool)
            else:
                ok = isinstance(found, type(default))
            if not ok:
                raise ConfigError(
                    f"[{section}] {key} should be "
                    f"{_kind_name(default)}, but it is {found!r}")
            return found

        def number(section, key, low, high):
            found = value(section, key)
            if not low <= found <= high:
                raise ConfigError(f"[{section}] {key} should be between "
                                  f"{low} and {high}, but it is {found}")
            return found

        self.name = value("you", "name").strip()
        self.contact_email = value("you", "contact_email").strip()

        self.arxiv_categories = [str(c).strip()
                                 for c in value("arxiv", "categories")]
        if not self.arxiv_categories:
            raise ConfigError("[arxiv] categories is empty; name at least "
                              'one, for example ["quant-ph"]')
        for category in self.arxiv_categories:
            if not re.fullmatch(r"[a-z-]+(\.[A-Za-z-]+)?", category):
                raise ConfigError(
                    f"[arxiv] categories: {category!r} does not look like "
                    'an arXiv category (examples: "quant-ph", "cs.LG")')

        self.title = value("digest", "title").strip() or "arXiv digest"
        self.format = value("digest", "format").strip().lower()
        if self.format not in ("html", "org", "both"):
            raise ConfigError('[digest] format should be "html", "org" or '
                              f'"both", but it is {self.format!r}')
        self.theme = value("digest", "theme").strip().lower()
        if self.theme not in dict(THEME_CHOICES):
            raise ConfigError(
                "[digest] theme should be one of "
                + ", ".join(f'"{name}"' for name, _ in THEME_CHOICES)
                + f", but it is {self.theme!r}")
        opening = value("digest", "open_in_browser")
        if isinstance(opening, bool):
            opening = "manual" if opening else "never"
        self.open_in_browser = str(opening).strip().lower()
        if self.open_in_browser not in ("manual", "always", "never"):
            raise ConfigError('[digest] open_in_browser should be "manual", '
                              '"always" or "never"')

        self.top_picks = number("digest", "top_picks", 0, 50)
        self.top_picks_min_score = number("digest", "top_picks_min_score",
                                          1, 10)

        self.week_top_picks = number("week", "top_picks", 0, 50)
        # A week's page is a web page: there is none where only Org is
        # written.
        self.week_page = value("week", "page") and self.format != "org"

        self.provider = (value("ai", "provider").strip().lower()
                         .replace("-", "_"))
        if self.provider not in PROVIDERS:
            raise ConfigError(
                '[ai] provider should be "openai", "anthropic" or '
                f'"claude_code", but it is {self.provider!r}')
        self.provider_label = PROVIDERS[self.provider]["label"]
        self.needs_key = PROVIDERS[self.provider]["env"] is not None
        self.parallel_requests = number("ai", "parallel_requests", 1, 16)
        # Every section is checked, so a mistake in one not in use shows
        # up now and not on the day somebody switches.
        for section in PROVIDERS:
            model = value(section, "model").strip()
            if not model:
                raise ConfigError(f"[{section}] model is empty")
            base_url = ""
            if "base_url" in _DEFAULTS[section]:
                base_url = value(section, "base_url").strip().rstrip("/")
                if not base_url.startswith(("https://", "http://")):
                    raise ConfigError(
                        f"[{section}] base_url should start with https://")
            if section == self.provider:
                self.model, self.base_url = model, base_url
        efforts = {}
        for section in ("anthropic", "claude_code"):
            efforts[section] = value(section, "effort").strip().lower()
            if efforts[section] not in ANTHROPIC_EFFORTS:
                raise ConfigError(
                    f'[{section}] effort should be "low", "medium", "high", '
                    '"xhigh" or "max" (or "" to leave it out), but it is '
                    f"{efforts[section]!r}")
        # The effort of the service in use; OpenAI has no such setting.
        self.effort = efforts.get(self.provider, "")
        self.claude_command = (value("claude_code", "command").strip()
                               or "claude")

        self.lookback_days = number("fetch", "lookback_days", 0, 30)
        self.max_catchup_days = number("fetch", "max_catchup_days", 1, 60)
        self.first_run_days = number("fetch", "first_run_days", 1, 60)

        self.schedule_hour = number("schedule", "hour_utc", 0, 23)
        self.max_start_delay_minutes = number(
            "schedule", "max_start_delay_minutes", 0, 59)

        self.reader = _clean_space(value("classification", "reader"))
        self.extra_rules = value("classification", "extra_rules").strip()

        self.watched_authors = [
            str(name).strip() for name in value("watched_authors", "names")
            if str(name).strip()
        ]
        self.watched_heading = (_clean_space(
            value("watched_authors", "heading")) or "Authors you follow")

        categories = raw.get("category", [])
        if not isinstance(categories, list) or not categories:
            raise ConfigError("there are no [[category]] sections; the "
                              "digest needs at least one")
        self.categories = []
        known = set()
        for index, item in enumerate(categories, 1):
            if not isinstance(item, dict):
                raise ConfigError(f"[[category]] number {index} is not a "
                                  "section")
            name = _clean_space(item.get("name", ""))
            rule = _clean_space(item.get("rule", ""))
            if not name or not rule:
                raise ConfigError(f"[[category]] number {index} needs both "
                                  "a name and a rule")
            label = _norm_label(name)
            if not label or label in known:
                raise ConfigError(f"[[category]] name {name!r} is used "
                                  "twice (names must differ in their "
                                  "letters and digits)")
            known.add(label)
            self.categories.append({
                "name": name,
                "heading": _clean_space(item.get("heading", "")) or name,
                "rule": rule,
                "collapsed": bool(item.get("collapsed", False)),
            })

        # Where the watched authors' section goes: after the category
        # named in [watched_authors] after or, with none named, after the
        # sections asked for and before the folded ones at the end (before
        # the last section if none is folded).
        after = _norm_label(value("watched_authors", "after"))
        labels = [_norm_label(c["name"]) for c in self.categories]
        if after:
            if after not in labels:
                raise ConfigError(
                    "[watched_authors] after should be the name of a "
                    "[[category]] (or \"\"), but it is "
                    f"{value('watched_authors', 'after')!r}")
            self.watched_index = labels.index(after) + 1
        else:
            index = len(self.categories)
            while index and self.categories[index - 1]["collapsed"]:
                index -= 1
            if index == len(self.categories):
                index -= 1
            self.watched_index = index

        self.system_prompt = _build_system_prompt(self)
        self.prompt_hash = hashlib.sha256(
            "\n".join(self._prompt_hash_parts()).encode("utf-8")
        ).hexdigest()[:16]

    def _prompt_hash_parts(self):
        """What an analysis depends on: change any of it and papers are
        classified afresh.  (OpenAI keeps the two-part form it always had,
        so existing caches stay valid.)"""
        if self.provider == "openai":
            return [self.model, self.system_prompt]
        return [self.provider, self.model, self.effort, self.system_prompt]

    @property
    def user_agent(self):
        contact = (f"; contact: {self.contact_email}"
                   if self.contact_email else "")
        return f"{APP}/{VERSION} (research digest script{contact})"


def _kind_name(default):
    return {str: "text in quotes", int: "a whole number", bool: "true or "
            "false", list: "a list in square brackets"}.get(
                type(default), "a different kind of value")


def load_config(path=CONFIG_PATH):
    try:
        # utf-8-sig: Windows Notepad may put a byte-order mark at the start.
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ConfigError(f"{path} is missing; it should sit next to "
                          "arxiver.py") from None
    except (OSError, UnicodeError) as error:
        raise ConfigError(f"could not read {path}: {error}") from None
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"config.toml has a typing mistake: {error}. "
                          "Text needs quotes around it and lists need "
                          "commas between their items.") from None
    return Config(raw)


def _build_system_prompt(cfg):
    """The instructions to the model, built from the settings.

    Cached analyses are tied to a hash of this text and the model name, so
    changing either makes arXiver classify afresh.
    """
    lines = [
        f"You classify new arXiv papers for {cfg.reader}.",
        "",
        "Choose exactly one category. Check the rules in this order and "
        "take the first that applies:",
        "",
    ]
    for number, category in enumerate(cfg.categories, 1):
        lines.append(f"{number}. {category['name']}: {category['rule']}")
    if cfg.extra_rules:
        lines += ["", cfg.extra_rules]
    lines += [
        "",
        "Reply in exactly three lines:",
        "Line 1: the category name only, exactly as written above.",
        'Line 2: "Score: " and a whole number from 1 to 10 for how much '
        "this reader would want to read the paper: 10 is essential to "
        "their own work, 7 is well worth their time, 4 is background, 1 is "
        "of no interest. Use the whole range; most papers are not a 10.",
        'Line 3: a one- or two-sentence summary starting with "This paper '
        'discusses".',
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

_log_handle = None
_log_lock = threading.Lock()


def _prepare_streams():
    """Make printing safe everywhere.

    On Windows, output that is redirected uses a legacy encoding that cannot
    represent every character in a paper title, and a windowless scheduled
    run has no output streams at all.
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace",
                               line_buffering=True)
        except (AttributeError, ValueError, OSError):
            pass


def _open_log():
    global _log_handle
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
            os.replace(LOG_PATH, LOG_PATH.with_suffix(".log.1"))
        _log_handle = open(LOG_PATH, "a", encoding="utf-8")
    except OSError:
        _log_handle = None


def _close_log():
    global _log_handle
    if _log_handle is not None:
        try:
            _log_handle.close()
        except OSError:
            pass
        _log_handle = None


def log(message=""):
    """Print a line and, during a run, append it to data/arxiver.log."""
    text = str(message)
    with _log_lock:
        try:
            print(text, flush=True)
        except (OSError, ValueError):
            pass
        if _log_handle is not None:
            stamp = _utc_now().strftime("%Y-%m-%d %H:%M:%S")
            try:
                for line in text.splitlines() or [""]:
                    _log_handle.write(f"{stamp}  {line}\n")
                _log_handle.flush()
            except (OSError, ValueError):
                pass


def _utc_now():
    return datetime.datetime.now(timezone.utc)


def _parse_utc(value):
    if not value:
        return None
    try:
        result = datetime.datetime.fromisoformat(
            str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def _clean_space(text):
    return " ".join(str(text).split())


def _interactive():
    try:
        return bool(sys.stdin and sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, ValueError):
        return False


def _replace_file(temporary_path, path):
    """os.replace, patient with a virus scanner or sync client that holds
    the destination open for a moment (common on Windows)."""
    for attempt in range(6):
        try:
            os.replace(temporary_path, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.3 * (attempt + 1))


def _atomic_write(path, text, mode=None):
    """Write a file in full or not at all, so an interrupted run cannot
    leave half a file behind."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(temporary_path, mode)
        _replace_file(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


def _atomic_json_write(path, data):
    _atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False,
                                   sort_keys=True) + "\n")


def _load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError, TypeError):
        return default


def _load_state():
    state = _load_json(STATE_PATH, {})
    return state if isinstance(state, dict) else {}


def _versioned_id(raw):
    """'http://arxiv.org/abs/2611.00144v1' or 'oai:arXiv.org:2611.00144v1'
    -> '2611.00144v1' (old-style ids keep their 'quant-ph/' part)."""
    text = str(raw).strip()
    if text.startswith("oai:arXiv.org:"):
        text = text[len("oai:arXiv.org:"):]
    return text.rsplit("/abs/", 1)[-1]


def _paper_key(raw):
    """Version-less id used to recognise a paper across runs."""
    return re.sub(r"v\d+$", "", _versioned_id(raw))


def _abs_url(arxiv_id):
    return f"https://arxiv.org/abs/{arxiv_id}"


def _ago(moment, now=None):
    seconds = ((now or _utc_now()) - moment).total_seconds()
    if seconds < 90 * 60:
        return f"{max(1, round(seconds / 60))} min ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


# --------------------------------------------------------------------------
# Schedule (all in UTC)
# --------------------------------------------------------------------------


def latest_slot(now, hour):
    """The most recent Monday-Friday HOUR:00 UTC at or before NOW."""
    day = now.date()
    for _ in range(8):
        if day.weekday() < 5:
            slot = datetime.datetime.combine(day, datetime.time(hour),
                                             tzinfo=timezone.utc)
            if slot <= now:
                return slot
        day -= timedelta(days=1)
    raise RuntimeError("no weekday in the last 8 days?")


def is_due(state, cfg, now=None):
    """True if a scheduled slot has passed since the last successful run."""
    now = now or _utc_now()
    last_success = _parse_utc(state.get("last_success"))
    return (last_success is None
            or last_success < latest_slot(now, cfg.schedule_hour))


def announcement_between(start, end):
    """True if an arXiv announcement fell in (start, end - 1 hour].

    The hour of margin gives the API index time to catch up.  Holidays are
    not modelled; the cross-check against the latest announcement in run()
    covers those.
    """
    day = start.date()
    latest = end - timedelta(hours=1)
    while True:
        announced = datetime.datetime.combine(
            day, datetime.time(ANNOUNCE_HOUR_UTC), tzinfo=timezone.utc)
        if announced > latest:
            return False
        if announced > start and day.weekday() in ANNOUNCE_WEEKDAYS_UTC:
            return True
        day += timedelta(days=1)


def wait_for_network(max_seconds):
    """After boot or resume, wait until arXiv's hostname resolves."""
    if getproxies():
        return True  # behind a proxy, local name lookups prove nothing
    deadline = time.monotonic() + max_seconds
    announced = False
    while True:
        try:
            socket.getaddrinfo("export.arxiv.org", 443)
            return True
        except OSError as error:
            if time.monotonic() > deadline:
                log(f"Warning: no network ({error}); giving up for now.")
                return False
            if not announced:
                log(f"Warning: no network ({error}); waiting up to "
                    f"{max(1, round(max_seconds / 60))} min...")
                announced = True
            time.sleep(min(20, max(1, max_seconds / 4)))


def _acquire_lock():
    """True if this is the only run.  A lock older than three hours is
    taken to be left over from a run that was killed."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - LOCK_PATH.stat().st_mtime
            except OSError:
                continue
            if age < LOCK_STALE_SECONDS:
                return False
            try:
                LOCK_PATH.unlink()
            except OSError:
                return False
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()} {_utc_now().isoformat()}\n")
        return True
    return False


def _release_lock():
    try:
        LOCK_PATH.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------
# arXiv access
# --------------------------------------------------------------------------

_last_request = 0.0


def _retry_delay(error, attempt):
    """Return a polite delay, honouring Retry-After from the server."""
    headers = getattr(error, "headers", None)
    retry_after = headers.get("Retry-After") if headers else None
    if retry_after:
        try:
            return max(1.0, min(float(retry_after), 120.0))
        except ValueError:
            try:
                retry_date = parsedate_to_datetime(retry_after)
                return max(1.0, min((retry_date - _utc_now()).total_seconds(),
                                    120.0))
            except (TypeError, ValueError, OverflowError):
                pass
    return min(5.0 * (2**attempt), 60.0)


def _arxiv_get(cfg, url, accept, handle):
    """GET URL from arXiv and return HANDLE(body), retrying transient
    failures (HANDLE may raise _TransientArxivError for a bad body), and
    keeping to arXiv's one request every three seconds."""
    global _last_request
    last_error = None
    for attempt in range(ARXIV_MAX_RETRIES):
        wait = ARXIV_REQUEST_INTERVAL - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        retryable = True
        try:
            request = Request(url, headers={"User-Agent": cfg.user_agent,
                                            "Accept": accept})
            try:
                with urlopen(request,
                             timeout=ARXIV_TIMEOUT_SECONDS) as response:
                    body = response.read()
            finally:
                _last_request = time.monotonic()
            return handle(body)
        except HTTPError as error:
            last_error = error
            retryable = error.code in ARXIV_RETRYABLE_HTTP
        except (_TransientArxivError, URLError, TimeoutError,
                OSError) as error:
            last_error = error
        if not retryable:
            break
        if attempt + 1 < ARXIV_MAX_RETRIES:
            delay = _retry_delay(last_error, attempt)
            log(f"Warning: arXiv: {last_error}; retrying in {delay:.0f}s...")
            time.sleep(delay)
    raise ArxivUnavailable(f"{url.split('?')[0]}: {last_error}")


def _xml_root(body):
    try:
        return ET.fromstring(body)
    except ET.ParseError as error:
        raise _TransientArxivError(f"unparseable response ({error})")


def _text(element, tag):
    return element.findtext(tag) or ""


def _parse_atom(body):
    """(totalResults or None, papers) from an arXiv API answer."""
    root = _xml_root(body)
    if root.tag != _ATOM + "feed":
        raise _TransientArxivError(f"unexpected response <{root.tag}>")
    papers = []
    for entry in root.findall(_ATOM + "entry"):
        ident = _text(entry, _ATOM + "id")
        # The API reports some failures as HTTP 200 with a fake entry.
        if "/api/errors" in ident:
            raise _TransientArxivError(
                "API error entry: " +
                _clean_space(_text(entry, _ATOM + "summary"))[:120])
        arxiv_id = _versioned_id(ident)
        published = (_parse_utc(_text(entry, _ATOM + "published"))
                     or _parse_utc(_text(entry, _ATOM + "updated")))
        papers.append({
            "title": _clean_space(_text(entry, _ATOM + "title")),
            "authors": [
                _clean_space(_text(author, _ATOM + "name"))
                for author in entry.findall(_ATOM + "author")
            ],
            "date": published or _utc_now(),
            "arxiv_id": arxiv_id,
            "url": _abs_url(arxiv_id),
            "abstract": _clean_space(_text(entry, _ATOM + "summary")),
        })
    total = root.findtext(_OPENSEARCH + "totalResults")
    try:
        total = int(total)
    except (TypeError, ValueError):
        total = None
    return total, papers


def _parse_rss(body):
    """New and cross-listed papers in an arXiv RSS feed (no replacements)."""
    root = _xml_root(body)
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise _TransientArxivError(f"unexpected response <{root.tag}>")
    papers = []
    for item in channel.findall("item"):
        kind = (_text(item, _ARXIV_NS + "announce_type") or "new").strip()
        if kind not in ("new", "cross"):
            continue
        arxiv_id = _versioned_id(_text(item, "guid") or _text(item, "link"))
        if not arxiv_id:
            continue
        abstract = re.sub(
            r"^arXiv:\S+\s+Announce Type:\s*\S+\s*(Abstract:)?\s*", "",
            _text(item, "description").strip())
        try:
            date = parsedate_to_datetime(_text(item, "pubDate")).astimezone(
                timezone.utc)
        except (TypeError, ValueError):
            date = _utc_now()
        papers.append({
            "title": _clean_space(_text(item, "title")),
            "authors": [name.strip() for name in
                        _text(item, _DC + "creator").split(",")
                        if name.strip()],
            # RSS has no submission date; this is the announcement date.
            "date": date,
            "arxiv_id": arxiv_id,
            "url": _abs_url(arxiv_id),
            "abstract": _clean_space(abstract),
        })
    return papers


def _html_text(fragment):
    """Text of an HTML fragment: tags dropped, entities decoded."""
    return _clean_space(html.unescape(re.sub(r"<[^>]+>", " ", fragment)))


def _parse_listing(page):
    """(announcement date, papers) from arXiv's /list/<category>/new page:
    its "New submissions" and "Cross submissions" (not replacements)."""
    day = None
    match = re.search(r"Showing new listings for \w+,\s*(\d{1,2}) (\w+) "
                      r"(\d{4})", page)
    if match:
        months = ("january february march april may june july august "
                  "september october november december").split()
        try:
            day = datetime.datetime(int(match.group(3)),
                                    months.index(match.group(2).lower()) + 1,
                                    int(match.group(1)), tzinfo=timezone.utc)
        except ValueError:
            day = None
    date = day or _utc_now()
    papers = []
    parts = re.split(r"<h3>\s*(New submissions|Cross submissions|Cross-lists|"
                     r"Replacement submissions|Replacements)", page)
    for kind, body in zip(parts[1::2], parts[2::2]):
        if kind.startswith("Replacement"):
            continue
        for item in re.finditer(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", body,
                                re.DOTALL):
            ident = re.search(r'/abs/([^"\s]+)"', item.group(1))
            title = re.search(
                r"<div class='list-title[^']*'>\s*"
                r"<span class='descriptor'>Title:</span>(.*?)</div>",
                item.group(2), re.DOTALL)
            authors = re.search(r"<div class='list-authors'>(.*?)</div>",
                                item.group(2), re.DOTALL)
            abstract = re.search(r"<p class='mathjax'>(.*?)</p>",
                                 item.group(2), re.DOTALL)
            if not (ident and title):
                continue
            papers.append({
                "title": _html_text(title.group(1)),
                "authors": [_html_text(a) for a in
                            re.findall(r"<a [^>]*>(.*?)</a>",
                                       authors.group(1) if authors else "",
                                       re.DOTALL)],
                "date": date,  # the announcement's date, as RSS gives
                "arxiv_id": ident.group(1),
                "url": _abs_url(ident.group(1)),
                "abstract": _html_text(abstract.group(1)) if abstract else "",
            })
    return day, papers


def _fetch_all_pages(cfg, endpoint, search_query):
    """All papers for a query from one endpoint, checked for completeness.

    arXiv sometimes returns a short or empty page in the middle of a result
    set, so a page is retried until it matches the server's own total.
    """
    papers, seen, start, total = [], set(), 0, None
    while total is None or start < total:
        url = endpoint + "?" + urlencode({
            "search_query": search_query,
            "sortBy": "submittedDate",
            "sortOrder": "ascending",
            "start": start,
            "max_results": ARXIV_PAGE_SIZE,
        })
        for page_attempt in range(3):
            total, page = _arxiv_get(cfg, url, "application/atom+xml",
                                     _parse_atom)
            if total is None:
                raise ArxivUnavailable(f"{endpoint}: no totalResults")
            expected = max(0, min(ARXIV_PAGE_SIZE, total - start))
            if len(page) >= expected:
                break
            log(f"Warning: arXiv: short page ({len(page)} of {expected} at "
                f"offset {start}); retrying...")
            time.sleep(10 * (page_attempt + 1))
        else:
            raise ArxivUnavailable(
                f"{endpoint}: page at offset {start} stayed short")
        for paper in page:
            key = _paper_key(paper["arxiv_id"])
            if key not in seen:
                seen.add(key)
                papers.append(paper)
        if not page:
            break
        start += len(page)
    return papers


def fetch_api_query(cfg, search_query):
    """Complete results for a query, trying each endpoint in turn."""
    problems = []
    for endpoint in ARXIV_API_ENDPOINTS:
        try:
            return _fetch_all_pages(cfg, endpoint, search_query)
        except ArxivUnavailable as error:
            log(f"Warning: {error}")
            problems.append(str(error))
    raise ArxivUnavailable("; ".join(problems))


def fetch_rss_latest(cfg):
    """Papers (new + cross-lists) in arXiv's latest announcement.

    Returns None when no feed could be read, [] when the feed is empty
    (weekends and holidays have no announcement).
    """
    result = None
    joined = "+".join(cfg.arxiv_categories)
    for template in ARXIV_RSS_ENDPOINTS:
        url = template.format(categories=joined)
        try:
            papers = _arxiv_get(cfg, url, "application/rss+xml", _parse_rss)
        except ArxivUnavailable as error:
            log(f"Warning: RSS: {error}")
            continue
        if not papers:
            log(f"RSS feed is empty: {url}")
            result = []
            continue
        log(f"RSS: the latest announcement lists {len(papers)} new and "
            "cross-listed papers")
        return papers
    return result


def fetch_listing_latest(cfg):
    """The latest announcement from the listing pages: for when the RSS
    feed is down or empty.  None if no page could be read."""
    papers, seen, any_read = [], set(), False
    for category in cfg.arxiv_categories:
        url = ARXIV_LISTING_URL.format(category=category)
        try:
            page = _arxiv_get(cfg, url, "text/html",
                              lambda body: body.decode("utf-8", "replace"))
        except ArxivUnavailable as error:
            log(f"Warning: listing page: {error}")
            continue
        day, found = _parse_listing(page)
        if not found:
            log(f"Warning: listing page: no papers found on {url}")
            continue
        any_read = True
        when = f"{day:%A %d %B}" if day else "latest"
        log(f"Listing page: the {when} announcement for {category} lists "
            f"{len(found)} new and cross-listed papers")
        for paper in found:
            key = _paper_key(paper["arxiv_id"])
            if key not in seen:
                seen.add(key)
                papers.append(paper)
    return papers if any_read else None


def _date_range(start, end):
    return f"submittedDate:[{start:%Y%m%d%H%M} TO {end:%Y%m%d%H%M}]"


def _category_query(cfg):
    terms = [f"cat:{category}" for category in cfg.arxiv_categories]
    return terms[0] if len(terms) == 1 else "(" + " OR ".join(terms) + ")"


# --------------------------------------------------------------------------
# Papers already reported
# --------------------------------------------------------------------------


def load_seen():
    """Ids earlier digests listed, as (topic papers, watched authors)."""
    data = _load_json(SEEN_PATH, {})
    if not isinstance(data, dict):
        data = {}
    return set(data.get("topics", [])), set(data.get("watched", []))


def save_seen(topics, watched):
    _atomic_json_write(SEEN_PATH, {"topics": sorted(topics),
                                   "watched": sorted(watched)})


# --------------------------------------------------------------------------
# Watched authors
# --------------------------------------------------------------------------


def _normalize_author_name(name):
    text = unicodedata.normalize("NFKD", name).encode("ascii",
                                                      "ignore").decode()
    return " ".join("".join(char if char.isalnum() else " "
                            for char in text.lower()).split())


def _author_matches(configured_name, actual_name):
    configured = _normalize_author_name(configured_name).split()
    actual = _normalize_author_name(actual_name).split()
    if not configured or not actual or configured == actual:
        return bool(configured and configured == actual)
    if configured_name.lstrip().startswith("="):
        return False  # "=Name": only as written
    if configured[-1] != actual[-1]:
        return False
    def same_given_name(ours, theirs):
        # An initial matches any name that starts with it; two full names
        # must agree, or one be short for the other (Chris, Christopher).
        if len(ours) == 1 or len(theirs) == 1:
            return ours[0] == theirs[0]
        return ours.startswith(theirs) or theirs.startswith(ours)

    return bool(configured[:-1]
                and all(any(same_given_name(ours, theirs)
                            for theirs in actual[:-1])
                        for ours in configured[:-1]))


def _initials_form(name):
    """NAME as it is signed with initials: "Chris Monroe" gives
    "C. Monroe".  Particles such as van or de stay as they are."""
    parts = name.split()
    given = [part if part[:1].islower() or len(part.rstrip(".")) == 1
             else part[0] + "." for part in parts[:-1]]
    return " ".join([part if part[:1].islower() or part.endswith(".")
                     else part + "." for part in given] + parts[-1:])


def _author_search_names(cfg):
    """The names to ask arXiv for.  Its author search finds a name only
    as it is spelled, so each watched name is asked for as written and
    with initials; _matching_author then keeps the right people."""
    names, known = [], set()
    for name in cfg.watched_authors:
        # "=Name" is asked for only as written: for a name whose initials
        # are common ("=Xiaoyang Shi", or every X. Shi turns up).
        exact = name.startswith("=")
        name = name.lstrip("= ")
        for form in ((name,) if exact else (name, _initials_form(name))):
            if form.casefold() not in known:
                known.add(form.casefold())
                names.append(form)
    return names


def _matching_author(cfg, paper):
    for watched in cfg.watched_authors:
        if any(_author_matches(watched, name) for name in paper["authors"]):
            return watched.lstrip("= ")
    return None


# --------------------------------------------------------------------------
# The AI service (OpenAI or Anthropic)
# --------------------------------------------------------------------------


def _use_system_certificates():
    """Trust what the operating system trusts.  Offices that inspect web
    traffic install their own certificate there, which Python's bundled
    list does not know about."""
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:  # optional: the default certificates usually work
        pass


def get_api_key(cfg):
    """The key for the service in use: its environment variable if set
    (OPENAI_API_KEY or ANTHROPIC_API_KEY), else the system's credential
    store (Windows Credential Manager, macOS Keychain, Secret Service)."""
    provider = PROVIDERS[cfg.provider]
    key = os.environ.get(provider["env"], "").strip()
    if key:
        return key
    try:
        import keyring
        return (keyring.get_password(KEYRING_SERVICE,
                                     provider["keyring_user"])
                or "").strip() or None
    except Exception as error:
        log(f"Warning: could not read the credential store ({error}).")
        return None


def _store_api_key(cfg, key):
    """(stored?, explanation)"""
    provider = PROVIDERS[cfg.provider]
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, provider["keyring_user"], key)
        return True, "Saved in this computer's credential store."
    except Exception as error:
        return False, (
            f"Could not save the key in the credential store ({error}).\n"
            f"Set the environment variable {provider['env']} instead; "
            "arXiver reads that first.")


def _ai_call(cfg, key, method, path, payload=None, beta=None):
    """One request to the service in use; the decoded JSON answer."""
    headers = {"Content-Type": "application/json",
               "Accept": "application/json",
               "User-Agent": f"{APP}/{VERSION}"}
    if cfg.provider == "anthropic":
        headers["x-api-key"] = key
        headers["anthropic-version"] = ANTHROPIC_API_VERSION
        if beta:
            headers["anthropic-beta"] = beta
    else:
        headers["Authorization"] = f"Bearer {key}"
    request = Request(
        cfg.base_url + path,
        data=(json.dumps(payload).encode("utf-8")
              if payload is not None else None),
        method=method, headers=headers)
    try:
        with urlopen(request, timeout=AI_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        code, message = None, error.reason
        try:
            detail = json.loads(error.read().decode("utf-8", "replace"))
            problem = detail["error"]
            code = (problem.get("code")
                    or (problem.get("details") or {}).get("error_code")
                    or problem.get("type"))
            message = problem.get("message") or message
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            pass
        retry_after = None
        try:
            retry_after = float(error.headers.get("Retry-After"))
        except (TypeError, ValueError, AttributeError):
            pass
        raise _AIHTTPError(error.code, code, _clean_space(message),
                           retry_after) from None


def check_key(cfg, key):
    """'ok', 'rejected', 'model' (key fine, model unknown) or 'unknown'
    (could not tell), with a line of explanation."""
    try:
        _ai_call(cfg, key, "GET", "/models/" + quote(cfg.model, safe=""))
        return "ok", ""
    except _AIHTTPError as error:
        if error.status in (401, 403):
            return "rejected", error.message
        if error.status == 404:
            return "model", error.message
        return "unknown", str(error)
    except (URLError, OSError, ValueError) as error:
        return "unknown", str(error)


# Set once Anthropic has turned down a request that asked for fallbacks,
# so the rest of the run goes without them.
_fallbacks_refused = threading.Event()


def _wants_fallbacks(cfg):
    return (cfg.provider == "anthropic"
            and cfg.model.startswith(ANTHROPIC_FALLBACK_MODELS)
            and not _fallbacks_refused.is_set())


def _classification_request(cfg, paper, fallbacks=False):
    """(path, payload, beta header or None) for one paper."""
    question = (f"Title: {paper['title']}\n\n"
                f"Abstract: {paper['abstract']}")
    if cfg.provider == "anthropic":
        payload = {
            "model": cfg.model,
            "max_tokens": ANTHROPIC_MAX_TOKENS,
            # The instructions are the same for every paper; marking them
            # lets Anthropic bill repeats at its lower cached rate when
            # they are long enough to qualify.
            "system": [{"type": "text", "text": cfg.system_prompt,
                        "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": question}],
        }
        if cfg.effort:
            payload["output_config"] = {"effort": cfg.effort}
        if fallbacks:
            payload["fallbacks"] = "default"
        return ("/messages", payload,
                ANTHROPIC_FALLBACK_BETA if fallbacks else None)
    return ("/chat/completions", {
        "model": cfg.model,
        "messages": [{"role": "system", "content": cfg.system_prompt},
                     {"role": "user", "content": question}],
    }, None)


def _answer_text(cfg, answer, paper):
    """The model's text in a successful response, or None when it holds
    no usable answer (the reason is logged)."""
    if cfg.provider != "anthropic":
        return (answer["choices"][0]["message"].get("content")
                or "").strip() or None
    reason = answer.get("stop_reason")
    if reason == "refusal":
        category = (answer.get("stop_details") or {}).get("category")
        log(f"Warning: the model declined to classify {paper['arxiv_id']}"
            + (f" ({category})." if category else "."))
        return None
    if reason == "max_tokens":
        log(f"Warning: the answer for {paper['arxiv_id']} was cut off "
            "before it was complete.")
        return None
    return "".join(block.get("text", "") for block in answer["content"]
                   if block.get("type") == "text").strip() or None


# --------------------------------------------------------------------------
# Claude Code: no key.  arXiver runs the `claude` command once per paper,
# under whatever sign-in that command has on this computer.
# --------------------------------------------------------------------------

_claude_code_lock = threading.Lock()


def _find_claude(cfg):
    """Full path of the Claude Code command, or None."""
    command = cfg.claude_command
    if os.sep in command or (os.altsep and os.altsep in command):
        path = Path(command).expanduser()
        return str(path) if path.is_file() else None
    extra = [Path.home() / ".claude" / "local"]
    if os.environ.get("APPDATA"):
        extra.append(Path(os.environ["APPDATA"]) / "npm")
    return _find_program(command, extra)


def _claude_code_env():
    """The environment for the claude command.  It would use an API key
    found there in place of the sign-in, and bill that key, so the key
    is left out."""
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    return env


def _run_claude(cfg, arguments, text=None,
                timeout=CLAUDE_CODE_TIMEOUT_SECONDS):
    """(exit status, standard output) of one claude command."""
    program = _find_claude(cfg)
    if not program:
        raise FatalAIError(claude_code_problem(cfg))
    # A folder of its own, so that no project's instructions or settings
    # are picked up from wherever arXiver happens to be.
    folder = DATA_DIR / "claude-code"
    folder.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(
        [program] + arguments, input=text, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False,
        cwd=folder, env=_claude_code_env(),
        # On Windows a scheduled run has no console; without this every
        # paper would flash one up.
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return done.returncode, done.stdout


def check_claude_code(cfg):
    """'ok', 'missing' (no claude command), 'signed_out' or 'unknown'
    (could not tell).  Costs nothing: no request goes to a model."""
    if not _find_claude(cfg):
        return "missing"
    try:
        _, output = _run_claude(cfg, ["auth", "status", "--json"],
                                timeout=30)
        status = json.loads(output)
    except (OSError, subprocess.SubprocessError, ValueError):
        return "unknown"
    if not isinstance(status, dict) or "loggedIn" not in status:
        return "unknown"
    if status["loggedIn"]:
        return "ok"
    # Reached through a cloud provider there is no sign-in to report.
    if status.get("apiProvider", "firstParty") != "firstParty":
        return "unknown"
    return "signed_out"


def claude_code_problem(cfg):
    """What stops the Claude Code provider from working, as a sentence or
    two for the user, or None if nothing is known to be wrong."""
    verdict = check_claude_code(cfg)
    if verdict == "missing":
        return (f"The Claude Code command ({cfg.claude_command!r}) was not "
                "found. Install Claude Code, or give its full path as "
                "[claude_code] command in config.toml.")
    if verdict == "signed_out":
        return ("Claude Code is not signed in. Open a terminal, run "
                "\"claude auth login\", sign in, then start arXiver again.")
    return None


def _claude_code_prompt_file(cfg):
    """The instructions go to the claude command in a file: they are too
    long, and too full of quotes and line breaks, to pass as an argument
    on every system."""
    path = DATA_DIR / "claude-code" / "system-prompt.txt"
    with _claude_code_lock:
        try:
            if path.read_text(encoding="utf-8") == cfg.system_prompt:
                return path
        except (OSError, ValueError):
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(cfg.system_prompt, encoding="utf-8")
    return path


def _classify_with_claude_code(cfg, paper, stop):
    """classify_paper for the Claude Code provider."""
    question = (f"Title: {paper['title']}\n\n"
                f"Abstract: {paper['abstract']}")
    arguments = [
        "-p", "--model", cfg.model,
        # Replaces Claude Code's own instructions for programming work.
        "--system-prompt-file", str(_claude_code_prompt_file(cfg)),
        # A plain question and answer: no tools, no saved session, and
        # none of the user's own Claude Code add-ons or instructions.
        "--tools", "", "--output-format", "json",
        "--no-session-persistence", "--strict-mcp-config",
        "--disable-slash-commands", "--setting-sources", "project",
    ]
    if cfg.effort:
        arguments += ["--effort", cfg.effort]
    for attempt in range(AI_ATTEMPTS):
        if stop.is_set():
            return None
        delay = 10 * (2**attempt)
        output = ""
        try:
            _, output = _run_claude(cfg, arguments, question)
            answer = json.loads(output)
            if not isinstance(answer, dict):
                raise ValueError("not a result")
        except subprocess.TimeoutExpired:
            problem = (f"no answer within {CLAUDE_CODE_TIMEOUT_SECONDS} "
                       "seconds")
        except (OSError, subprocess.SubprocessError) as error:
            problem = error
        except ValueError:
            problem = ("unexpected answer: "
                       + (_clean_space(output)[:200] or "nothing"))
        else:
            text = str(answer.get("result") or "").strip()
            if not answer.get("is_error"):
                if answer.get("stop_reason") == "refusal" or not text:
                    log("Warning: the model gave no answer for "
                        f"{paper['arxiv_id']}.")
                    return None
                return text
            status = answer.get("api_error_status")
            lowered = text.lower()
            if (status in (401, 403) or "authenticate" in lowered
                    or "auth login" in lowered or "/login" in lowered):
                raise FatalAIError(
                    "Claude Code is not signed in (open a terminal and "
                    f"run \"claude auth login\"): {text}")
            if status == 404 or "selected model" in lowered:
                raise FatalAIError(
                    f"Claude Code cannot use the model {cfg.model!r} (see "
                    f"[claude_code] in config.toml): {text}")
            if "limit" in lowered and any(
                    words in lowered for words in (
                        "usage limit", "session limit", "weekly limit",
                        "hit your", "resets")):
                raise FatalAIError(
                    f"The Claude plan is at its usage limit: {text}")
            if status == 400:
                raise FatalAIError(
                    "Claude did not accept the request (see [claude_code] "
                    f"in config.toml): {text}")
            problem = text or "an error with no explanation"
        if attempt + 1 < AI_ATTEMPTS:
            log(f"Warning: Claude Code: {problem}; retrying "
                f"{paper['arxiv_id']} in {delay:.0f}s...")
            stop.wait(delay)
    return None


def classify_paper(cfg, key, paper, stop):
    """The model's three-line answer for PAPER, or None if it could not be
    obtained.  Raises FatalAIError when no paper can succeed."""
    if not cfg.needs_key:
        return _classify_with_claude_code(cfg, paper, stop)
    who = cfg.provider_label
    fallbacks = _wants_fallbacks(cfg)
    path, payload, beta = _classification_request(cfg, paper, fallbacks)
    for attempt in range(AI_ATTEMPTS):
        if stop.is_set():
            return None
        delay = 10 * (2**attempt)
        try:
            answer = _ai_call(cfg, key, "POST", path, payload, beta)
            return _answer_text(cfg, answer, paper)
        except _AIHTTPError as error:
            if error.status in (401, 403):
                raise FatalAIError(
                    f"{who} rejected the API key: {error.message}")
            if error.status == 404:
                raise FatalAIError(
                    f"{who} does not know the model {cfg.model!r} (see "
                    f"[{cfg.provider}] in config.toml): {error.message}")
            if (error.status == 402
                    or (error.status == 429 and error.code in (
                        "insufficient_quota", "billing_error",
                        "enforced_spend_limit_reached"))):
                raise FatalAIError(
                    f"The {who} account is out of credit or at its "
                    f"spending limit: {error.message}")
            if error.status == 400 and cfg.provider == "anthropic":
                if fallbacks:
                    # Most likely the account cannot use fallbacks; they
                    # are a nicety, so carry on without.
                    _fallbacks_refused.set()
                    return classify_paper(cfg, key, paper, stop)
                # Nothing about one paper makes a request invalid, so
                # every other paper would fail the same way.
                raise FatalAIError(
                    f"{who} did not accept the request (see [anthropic] "
                    f"in config.toml): {error.message}")
            if error.status not in (408, 409, 429) and error.status < 500:
                log(f"Warning: {who} refused {paper['arxiv_id']}: {error}")
                return None
            problem = error
            if error.retry_after:
                delay = max(1.0, min(error.retry_after, 120.0))
        except (URLError, OSError) as error:
            problem = error
        except (ValueError, KeyError, IndexError, TypeError,
                AttributeError) as error:
            problem = f"unexpected answer ({error})"
        if attempt + 1 < AI_ATTEMPTS:
            log(f"Warning: {who}: {problem}; retrying {paper['arxiv_id']} "
                f"in {delay:.0f}s...")
            stop.wait(delay)
    return None


def _cached_analysis(cfg, cache, paper):
    cached = cache.get(paper["arxiv_id"])
    if (isinstance(cached, dict)
            and cached.get("prompt_hash") == cfg.prompt_hash
            and cached.get("analysis")):
        return cached["analysis"]
    return None


def classify_all(cfg, key, cache, papers):
    """{arxiv_id: analysis or None}, a few papers at a time.

    The cache is saved as results come in, so a run that is interrupted or
    hits a fatal error does not pay for the same papers twice.
    """
    results, todo = {}, []
    for paper in papers:
        cached = _cached_analysis(cfg, cache, paper)
        if cached:
            results[paper["arxiv_id"]] = cached
        else:
            todo.append(paper)
    if len(todo) < len(papers):
        log(f"{len(papers) - len(todo)} papers were classified in an "
            "earlier run; reusing those.")
    stop = threading.Event()
    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=cfg.parallel_requests)
    futures = {pool.submit(classify_paper, cfg, key, paper, stop): paper
               for paper in todo}
    try:
        for done, future in enumerate(
                concurrent.futures.as_completed(futures), 1):
            paper = futures[future]
            analysis = future.result()
            results[paper["arxiv_id"]] = analysis
            if analysis:
                cache[paper["arxiv_id"]] = {
                    "analysis": analysis,
                    "model": cfg.model,
                    "prompt_hash": cfg.prompt_hash,
                    "cached_at": _utc_now().isoformat(),
                }
            if done % 25 == 0 or done == len(todo):
                log(f"  classified {done} of {len(todo)}")
                _atomic_json_write(CACHE_PATH, cache)
    except BaseException:
        stop.set()
        for future in futures:
            future.cancel()
        _atomic_json_write(CACHE_PATH, cache)
        raise
    finally:
        pool.shutdown(wait=True)
    return results


def _prune_cache(cache):
    cutoff = _utc_now() - timedelta(days=CACHE_KEEP_DAYS)
    for arxiv_id in [k for k, v in cache.items()
                     if not isinstance(v, dict)
                     or (_parse_utc(v.get("cached_at")) or cutoff) < cutoff]:
        del cache[arxiv_id]


def _norm_label(text):
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", str(text).upper()).split())


def category_of(analysis, names):
    """The category named on the first line of the model's answer."""
    first = next((line for line in analysis.splitlines() if line.strip()),
                 "")
    label = _norm_label(first)
    candidates = [label, re.sub(r"^(CATEGORY\s+|LINE\s+1\s+|\d+\s+)+", "",
                                label)]
    # Longest first, so "TRAPPED ION QUDITS" is not taken for "TRAPPED ION".
    for name in sorted(names, key=lambda n: len(_norm_label(n)),
                       reverse=True):
        if any(c.startswith(_norm_label(name)) for c in candidates):
            return name
    return None


# A line that holds the score and nothing else: "Score: 8", "8/10", ...
_SCORE_LINE = re.compile(
    r"^\W*(?:line\s*2\W*)?(?:score\W*)?(\d{1,2})(?:\s*/\s*10)?\W*$",
    re.IGNORECASE)


def _answer_lines(analysis):
    return [line.strip() for line in str(analysis or "").splitlines()
            if line.strip()]


def score_of(analysis):
    """The 1-10 score in the model's answer, or None if it gave none."""
    for line in _answer_lines(analysis)[1:]:
        found = _SCORE_LINE.match(line)
        if found:
            score = int(found.group(1))
            return score if 1 <= score <= 10 else None
    return None


def _paper_score(paper):
    return score_of(paper.get("analysis"))


def _by_score(papers):
    """PAPERS with the highest score first; ties keep their order."""
    return sorted(papers, key=lambda paper: -(_paper_score(paper) or 0))


def _analysis_body(paper):
    """The model's summary: its answer without the category and score
    lines."""
    return " ".join(line for line in _answer_lines(paper.get("analysis"))[1:]
                    if not _SCORE_LINE.match(line))


def top_picks(cfg, digest):
    """[(paper, section heading)]: the best-scored papers of the digest,
    across all sections."""
    if not cfg.top_picks:
        return []
    found = [(paper, category["heading"])
             for category in cfg.categories
             for paper in digest["buckets"][category["name"]]
             if (_paper_score(paper) or 0) >= cfg.top_picks_min_score]
    found.sort(key=lambda pick: -_paper_score(pick[0]))
    return found[:cfg.top_picks]


# --------------------------------------------------------------------------
# Output: HTML
# --------------------------------------------------------------------------

def _theme_rule(name, scheme=None):
    """The CSS rule that gives a page the colours of the theme NAME."""
    _, _, own_scheme, colours = next(t for t in THEMES if t[0] == name)
    return (f":root {{ color-scheme: {scheme or own_scheme};"
            + "".join(f" --{key}: #{colour};" for key, colour
                      in zip(THEME_COLOURS, colours.split())) + " }")


def theme_css(theme):
    """The colours of a page, as CSS, for one of the THEME_CHOICES.  Each
    rule sets every colour, so that a later one replaces an earlier one
    in full."""
    if theme != "auto":
        return _theme_rule(theme)
    return (_theme_rule("light", "light dark")
            + "\n@media (prefers-color-scheme: dark) {\n  "
            + _theme_rule("dark", "light dark") + " }")


_THEME_LINK = f'<link rel="stylesheet" href="{THEME_FILE_NAME}">\n'


def _link_theme(path):
    """Add the link to the colours' file to a digest page from before
    there were themes, so that it follows the theme like the others."""
    text = path.read_text(encoding="utf-8")
    head_end = "</style>\n</head>\n"
    if _THEME_LINK in text or text.count(head_end) != 1:
        return
    _atomic_write(path, text.replace(
        head_end, "</style>\n" + _THEME_LINK + "</head>\n"), mode=0o644)


def apply_theme(cfg, state=None, index=True):
    """Give the pages in the digests' folder the colours of [digest]
    theme.  The colours are kept in one file there, which every page
    links to, so a change of theme shows in the digests that are there
    already.  A page opened without that file (one sent to somebody
    else, say) keeps the colours it was made with, so a failure here is
    not worth stopping for.

    Does nothing if the colours on file are the ones wanted.  Otherwise
    it also writes the list of digests and the latest week's page again,
    unless INDEX is false, and adds the link to digests from before there
    were themes; those are
    left alone as long as the theme is "auto", which is how they look
    anyway."""
    path = SUMMARY_DIR / THEME_FILE_NAME
    text = (f"/* Written by {APP} from [digest] theme in config.toml. */\n"
            + theme_css(cfg.theme) + "\n" + _MARK_CSS)
    try:
        if not SUMMARY_DIR.is_dir():
            return  # no digests yet
        # Unchanged: leave the files alone, for folders that are synced.
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return
        _atomic_write(path, text, mode=0o644)
        if state is None:
            state = _load_state()
        if cfg.theme != "auto":
            for item in state.get("digests", []):
                if not isinstance(item, dict):
                    continue
                page = SUMMARY_DIR / Path(str(item.get("file", ""))).name
                if page.suffix == ".html" and page.is_file():
                    _link_theme(page)
        if index and (SUMMARY_DIR / "index.html").is_file():
            write_lists(cfg, state)
    except (OSError, UnicodeError) as error:
        log(f"Could not save the digests' colours in {SUMMARY_DIR}: "
            f"{error}")


# The rules for the eighth colour, the mark.  They are in the colours' file
# as well as in every page, so that a digest from before there was a mark
# shows it too.
_MARK_CSS = """nav a b { color: var(--mark); }
.badge { background: var(--mark); }
.score.high { color: var(--mark); border-color: var(--mark); }
"""

_CSS = """
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 16px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 52rem; margin: 0 auto; padding: 2rem 1.25rem 4rem; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
header h1 { font: 600 1.7rem/1.25 Georgia, "Iowan Old Style", serif;
  margin: 0 0 .3rem; }
header p { margin: .15rem 0; color: var(--muted); font-size: .92rem; }
.warning { background: var(--soft); border-left: 3px solid var(--accent);
  padding: .5rem .8rem; margin: .8rem 0; font-size: .92rem; }
nav { display: flex; flex-wrap: wrap; gap: .45rem; margin: 1.3rem 0 .5rem; }
nav a { border: 1px solid var(--line); border-radius: 999px;
  padding: .2rem .75rem; font-size: .88rem; color: var(--fg);
  background: var(--card); }
nav a b { margin-left: .3rem; }
details.section { margin-top: 1.6rem; }
details.section > summary { cursor: pointer; padding: .35rem 0;
  border-bottom: 2px solid var(--line); }
details.section > summary h2 { display: inline; margin: 0;
  font: 600 1.2rem/1.3 Georgia, "Iowan Old Style", serif; }
.count { color: var(--muted); font-weight: 400; font-size: .95rem;
  margin-left: .4rem; }
.empty { color: var(--muted); font-size: .92rem; margin: .7rem 0; }
.paper { background: var(--card); border: 1px solid var(--line);
  border-radius: 8px; padding: .85rem 1rem; margin: .8rem 0; }
.paper h3 { margin: 0 0 .25rem; font-size: 1.02rem; line-height: 1.35; }
.paper h3 a { color: var(--fg); }
.paper p { margin: .3rem 0; }
.badge { display: inline-block; color: var(--bg); border-radius: 4px;
  padding: 0 .45rem; font-size: .8rem; font-weight: 600; }
.score { float: right; margin-left: .6rem; border: 1px solid var(--line);
  border-radius: 4px; padding: 0 .4rem; font-size: .8rem; font-weight: 600;
  color: var(--muted); background: var(--soft); }
.meta, .links { color: var(--muted); font-size: .86rem; }
.button { display: inline-block; padding: .3rem .9rem; font: inherit;
  font-size: .9rem; color: var(--accent); background: var(--card);
  border: 1px solid var(--accent); border-radius: 999px; cursor: pointer;
  white-space: nowrap; }
.button:hover { background: var(--soft); text-decoration: none; }
.button.small { padding: .05rem .7rem; font-size: .82rem;
  margin: .3rem .4rem 0 0; }
form.search-row { display: flex; gap: .6rem; align-items: center;
  margin-top: .8rem; }
form.search-row input.search { margin: 0; flex: 1; min-width: 0; }
input.search { width: 100%; margin: 1rem 0 .3rem; padding: .55rem .8rem;
  font: inherit; color: var(--fg); background: var(--card);
  border: 1px solid var(--line); border-radius: 8px; }
.summary { font-size: .96rem; }
details.abstract > summary { cursor: pointer; color: var(--muted);
  font-size: .86rem; }
details.abstract p { font-size: .92rem; border-left: 2px solid var(--line);
  padding-left: .8rem; }
header p.range { margin: .1rem 0 .45rem; color: var(--fg);
  font: 600 1.3rem/1.3 Georgia, "Iowan Old Style", serif; }
.days { display: flex; flex-wrap: wrap; align-items: center;
  margin-top: .9rem; }
.days .button b { margin-left: .35rem; }
.days .button.on, .days .button.on:hover { color: var(--bg);
  background: var(--accent); }
.new { display: inline-block; margin-right: .45rem; padding: 0 .4rem;
  border: 1px solid var(--mark); border-radius: 4px; color: var(--mark);
  font-size: .72rem; font-weight: 600; vertical-align: .12em; }
ul.digests { list-style: none; padding: 0; }
ul.digests li { padding: .55rem 0; border-bottom: 1px solid var(--line); }
ul.digests span { color: var(--muted); font-size: .9rem; margin-left: .6rem; }
.columns { display: grid; grid-template-columns: 1fr 1fr; gap: 0 2.4rem;
  margin-top: 1.2rem; }
.columns[hidden] { display: none; }
.columns h2 { margin: 0; padding-bottom: .35rem;
  border-bottom: 2px solid var(--line);
  font: 600 1.2rem/1.3 Georgia, "Iowan Old Style", serif; }
.columns ul.digests { margin: 0; }
.columns ul.digests span { display: block; margin-left: 0; }
@media (max-width: 40rem) { .columns { grid-template-columns: 1fr; }
  .columns section + section { margin-top: 1.6rem; } }
footer { margin-top: 3rem; color: var(--muted); font-size: .82rem; }
""" + _MARK_CSS


# At the top of every digest: a search box and its button.  They lead to
# the list of all digests, which runs the search as if it had been typed
# there (index.html?q=...); with the box empty, it just opens that page.
# A plain form, so a digest page needs no script of its own.
_SEARCH_FORM = (
    '<form class="search-row" action="index.html" method="get">'
    '<input class="search" name="q" type="search" autocomplete="off" '
    'placeholder="Words from a title, an author, a summary or a section">'
    '<button class="button" type="submit">Search past and present papers'
    "</button></form>")


def _h(text):
    return html.escape(str(text), quote=True)


def _page(title, body, theme, script=""):
    # The colours are in the page itself, and once more in the file that
    # apply_theme keeps; that one comes later, so it wins where it exists.
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
            "<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, "
            "initial-scale=1\">\n"
            f"<title>{_h(title)}</title>\n"
            f"<style>\n{theme_css(theme)}{_CSS}</style>\n"
            f"{_THEME_LINK}</head>\n"
            f"<body>\n<main>\n{body}\n</main>\n"
            + (f"<script>{script}</script>\n" if script else "")
            + "</body>\n</html>\n")


def _paper_html(paper, watched_name=None, section=None, high_score=10,
                digest=None, new=False):
    """One paper's box.  On a week's page, DIGEST is (file name, when it
    was made) of the digest the paper came in, and NEW says that this is
    the latest one."""
    authors = paper["authors"]
    shown = ", ".join(authors[:12])
    if len(authors) > 12:
        shown += f" and {len(authors) - 12} more"
    url = paper["url"]
    came_in = ""
    if digest:
        file_name, made = digest
        out = [f'<article class="paper" data-day="{made:%Y%m%d}">']
        came_in = f"digest of {made:%a %d %b}"
        if file_name.endswith(".html"):
            came_in = f'<a href="{_h(file_name)}">{came_in}</a>'
    else:
        out = ['<article class="paper">']
    if watched_name:
        out.append(f'<p><span class="badge">{_h(watched_name)}</span></p>')
    score = _paper_score(paper)
    chip = ""
    if score:
        chip = (f'<span class="score{" high" if score >= high_score else ""}'
                f'" title="How much this is worth your time, from 1 to 10">'
                f'Relevance {score}/10</span>')
    marker = '<span class="new">New</span>' if new else ""
    out.append(f'<h3>{chip}{marker}<a href="{_h(url)}">{_h(paper["title"])}'
               "</a></h3>")
    out.append(f'<p class="meta">{_h(shown or "Unknown authors")}</p>')
    summary = _analysis_body(paper)
    if summary:
        out.append(f'<p class="summary">{_h(summary)}</p>')
    if paper["abstract"]:
        out.append('<details class="abstract"><summary>Read the abstract'
                   "</summary>"
                   f'<p>{_h(paper["abstract"])}</p></details>')
    # arXiv has an HTML version of most papers, but not of every one.
    out.append(
        f'<p class="links"><a href="{_h(url)}">Abstract</a> &middot; '
        f'<a href="{_h(url.replace("/abs/", "/pdf/"))}">PDF</a> &middot; '
        f'<a href="{_h(url.replace("/abs/", "/html/"))}">HTML</a> &middot; '
        f'arXiv:{_h(paper["arxiv_id"])}'
        + (f' &middot; {paper["date"]:%Y-%m-%d}' if paper["date"] else "")
        + (f" &middot; {_h(section)}" if section else "")
        + (f" &middot; {came_in}" if came_in else "") + "</p>")
    out.append("</article>")
    return "\n".join(out)


def _section_html(cfg, anchor, heading, papers, collapsed, watched=False):
    """PAPERS are papers, or (paper, section heading) pairs for the top
    picks."""
    out = [f'<details class="section" id="{anchor}"'
           f'{"" if collapsed else " open"}>',
           f'<summary><h2>{_h(heading)}</h2>'
           f'<span class="count">{len(papers)}</span></summary>']
    if not papers:
        out.append('<p class="empty">Nothing new here.</p>')
    for paper in papers:
        section = None
        if isinstance(paper, tuple):
            paper, section = paper
        out.append(_paper_html(
            paper, paper.get("watched_name") if watched else None, section,
            cfg.top_picks_min_score))
    out.append("</details>")
    return "\n".join(out)


def build_html(cfg, digest):
    sections = []
    picks = top_picks(cfg, digest)
    if picks:
        sections.append(("Top picks", picks, False, False))
    for index, category in enumerate(cfg.categories + [None]):
        if cfg.watched_authors and index == cfg.watched_index:
            sections.append((cfg.watched_heading, digest["watched"], False,
                             True))
        if category:
            sections.append((category["heading"],
                             digest["buckets"][category["name"]],
                             category["collapsed"], False))
    if digest["unclassified"]:
        sections.append(("Unclassified (the analysis failed)",
                         digest["unclassified"], False, False))
    total = digest["total"]
    out = ["<header>", f"<h1>{_h(cfg.title)}</h1>",
           f"<p>{digest['now']:%A %d %B %Y}, {digest['now']:%H:%M} UTC"
           + (f" &middot; {_h(cfg.name)}" if cfg.name else "") + "</p>",
           f"<p>{total} new paper{'' if total == 1 else 's'}. "
           f"{_h(digest['coverage'])}</p>"]
    out += [f'<p class="warning">{_h(w)}</p>' for w in digest["warnings"]]
    out.append(_SEARCH_FORM)
    out.append("</header>")
    out.append("<nav>" + "".join(
        f'<a href="#s{i}">{_h(heading)}<b>{len(papers)}</b></a>'
        for i, (heading, papers, _, _) in enumerate(sections, 1)) + "</nav>")
    for i, (heading, papers, collapsed, watched) in enumerate(sections, 1):
        out.append(_section_html(cfg, f"s{i}", heading, papers, collapsed,
                                 watched))
    out.append(f'<footer>Made by {APP} with {_h(cfg.model)}. '
               + (f'<a href="{_week_file(_week_start(digest["now"]))}">'
                  'The whole week on one page</a> &middot; '
                  if cfg.week_page else "")
               + '<a href="index.html">All digests, and search</a></footer>')
    return _page(f"{cfg.title} - {digest['now']:%Y-%m-%d}", "\n".join(out),
                 cfg.theme)


def build_index(cfg, state):
    """The list of everything: the weeks' pages on the left and the
    digests on the right, the newest first, under one search box."""
    days = []
    for item in reversed(state.get("digests", [])):
        if not (SUMMARY_DIR / str(item.get("file", ""))).exists():
            continue
        when = _parse_utc(item.get("date"))
        label = f"{when:%A %d %B %Y}" if when else item["file"]
        detail = f"{item.get('total', 0)} papers"
        if item.get("watched"):
            detail += f", {item['watched']} by authors you follow"
        days.append(f'<li><a href="{_h(item["file"])}">{_h(label)}</a>'
                    f"<span>{_h(detail)}</span></li>")
    weeks = []
    for monday, found in reversed(_weeks(state) if cfg.week_page else []):
        if not (SUMMARY_DIR / _week_file(monday)).is_file():
            continue
        count = len({when.date() for when, _, _ in found})
        # The digests' own numbers, so the two columns agree.
        total = sum(item.get("total", 0) for _, _, item in found
                    if isinstance(item.get("total", 0), int))
        weeks.append(
            f'<li><a href="{_week_file(monday)}">'
            f"{_range_text(found[0][0], found[-1][0], short=True)}</a>"
            f"<span>{count} day{'' if count == 1 else 's'}, {total} "
            f"paper{'' if total == 1 else 's'}</span></li>")
    days = "\n".join(days) or "<li>No digests yet.</li>"
    if cfg.week_page:
        lists = ('<div class="columns" id="digests">\n'
                 "<section><h2>Weeks</h2>\n"
                 '<ul class="digests">\n'
                 + ("\n".join(weeks) or "<li>No weeks yet.</li>")
                 + "\n</ul></section>\n<section><h2>Days</h2>\n"
                 f'<ul class="digests">\n{days}\n</ul></section>\n</div>')
        about = ("On the left, each week's digests together on one page; "
                 "on the right, each day's digest. The newest first.")
    else:
        lists = f'<ul class="digests" id="digests">\n{days}\n</ul>'
        about = "All digests, newest first."
    body = (f"<header><h1>{_h(cfg.title)}</h1><p>{about}</p></header>\n"
            '<input class="search" id="q" type="search" autocomplete="off" '
            'placeholder="Search every digest: words from a title, an '
            'author, a summary or a section">\n'
            '<p class="empty" id="note"></p>\n<div id="results"></div>\n'
            + lists)
    return _page(cfg.title, body, cfg.theme, _SEARCH_SCRIPT)


# The search on the index page.  The list of papers is a second file, which
# is fetched only once somebody uses the search box; a <script> element is
# the one way a page opened straight from disk may read another file.
# Results are built with textContent, never as HTML, so a paper's title
# cannot inject markup.
_SEARCH_SCRIPT = """
(function () {
  var box = document.getElementById('q');
  var list = document.getElementById('digests');
  var out = document.getElementById('results');
  var note = document.getElementById('note');
  var state = 'none';
  function add(parent, tag, cls, text, href) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text) { node.textContent = text; }
    if (href) { node.href = href; }
    parent.appendChild(node);
    return node;
  }
  function card(paper, digest) {
    var article = document.createElement('article');
    article.className = 'paper';
    var heading = add(article, 'h3');
    if (paper[5]) { add(heading, 'span', 'score', 'Relevance ' + paper[5] + '/10'); }
    add(heading, 'a', '', paper[1], 'https://arxiv.org/abs/' + paper[0]);
    var names = paper[2].split(', ');
    add(article, 'p', 'meta', names.length > 12 ?
        names.slice(0, 12).join(', ') + ' and ' + (names.length - 12) + ' more' :
        paper[2]);
    if (paper[3]) { add(article, 'p', 'summary', paper[3]); }
    var links = add(article, 'p', 'links', paper[4] + ', in the digest of ');
    add(links, 'a', '', digest.date, digest.file);
    var buttons = add(article, 'p', 'links');
    add(buttons, 'a', 'button small', 'arXiv page',
        'https://arxiv.org/abs/' + paper[0]);
    add(buttons, 'a', 'button small', 'PDF',
        'https://arxiv.org/pdf/' + paper[0]);
    return article;
  }
  // The rules of the search, the same as Emacs's helm uses:
  // every word has to be found, in any order and anywhere in the paper;
  // a word is a regular expression (plain text if it is not a valid one);
  // "!word" means the paper must not have it; and capitals count only
  // when the search has a capital letter in it.
  function tests(query) {
    var flags = query === query.toLowerCase() ? 'i' : '';
    return query.split(/\\s+/).filter(Boolean).map(function (word) {
      var without = word.length > 1 && word.charAt(0) === '!';
      if (without) { word = word.slice(1); }
      var pattern;
      try { pattern = new RegExp(word, flags); }
      catch (error) {
        pattern = new RegExp(word.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&'), flags);
      }
      return function (text) { return pattern.test(text) !== without; };
    });
  }
  function show() {
    var words = tests(box.value);
    out.textContent = '';
    if (!words.length) { list.hidden = false; note.textContent = ''; return; }
    list.hidden = true;
    var digests = window.arxiverDigests || [];
    var found = 0, shown = 0;
    for (var i = digests.length - 1; i >= 0; i--) {
      var papers = digests[i].papers;
      for (var j = 0; j < papers.length; j++) {
        // In this order (it matters to a pattern such as "ion.*gate"):
        // file name, arXiv id, title, authors, section, date, summary.
        var paper = papers[j];
        var text = [digests[i].file.replace(/[.][a-z]+$/, ''), paper[0],
                    paper[1], paper[2], paper[4], digests[i].date,
                    paper[3]].join('\\t');
        if (words.every(function (test) { return test(text); })) {
          found++;
          if (shown < 200) { shown++; out.appendChild(card(papers[j], digests[i])); }
        }
      }
    }
    note.textContent = !found ? 'No paper matches.' :
      found + (found === 1 ? ' paper' : ' papers') + ' found' +
      (found > shown ? '; the newest ' + shown + ' are shown.' : '.');
  }
  function load() {
    if (state === 'ready') { show(); return; }
    if (state === 'loading') { return; }
    state = 'loading';
    var script = document.createElement('script');
    script.src = '%s';
    script.onload = function () { state = 'ready'; show(); };
    script.onerror = function () {
      state = 'none';
      note.textContent = 'The search list is missing; the next digest writes it.';
    };
    document.head.appendChild(script);
  }
  box.addEventListener('input', load);
  box.addEventListener('focus', load);
  // The search box of a digest leads here with ?q=its words: run that
  // search as if it had been typed here.  With no words, start in the box.
  var asked = new URLSearchParams(location.search).get('q');
  if (asked !== null) {
    box.value = asked;
    box.focus();
    if (asked.trim()) { load(); }
  }
})();
""" % SEARCH_DATA_NAME


def _search_rows(cfg, digest):
    """One short row per paper of DIGEST:
    [arXiv id, title, authors, summary, section heading, score or 0]."""
    sections = [(category["heading"], digest["buckets"][category["name"]])
                for category in cfg.categories]
    sections.append(("Unclassified", digest["unclassified"]))
    sections.append((cfg.watched_heading, digest["watched"]))
    rows, listed = [], set()
    for heading, papers in sections:
        for paper in papers:
            if paper["arxiv_id"] in listed:
                continue
            listed.add(paper["arxiv_id"])
            # Every author, so that a search finds each of them; the page
            # shows the first twelve.
            rows.append([paper["arxiv_id"], paper["title"],
                         ", ".join(paper["authors"]),
                         _analysis_body(paper), heading,
                         _paper_score(paper) or 0])
    return rows


def update_search(cfg, digest, file_name):
    """Add DIGEST to the list of papers that the index page searches."""
    entries = _load_json(SEARCH_INDEX_PATH, [])
    if not isinstance(entries, list):
        entries = []
    entries = [entry for entry in entries
               if isinstance(entry, dict) and entry.get("file") != file_name
               and (SUMMARY_DIR / str(entry.get("file", ""))).exists()]
    entries.append({"file": file_name, "date": f"{digest['now']:%Y-%m-%d}",
                    "papers": _search_rows(cfg, digest)})
    entries = entries[-SEARCH_KEEP_DIGESTS:]
    _atomic_json_write(SEARCH_INDEX_PATH, entries)
    # ensure_ascii, so the file reads the same under any encoding.
    _atomic_write(SUMMARY_DIR / SEARCH_DATA_NAME,
                  "window.arxiverDigests = "
                  + json.dumps(entries, separators=(",", ":")) + ";\n",
                  mode=0o644)


# --------------------------------------------------------------------------
# Output: Org
# --------------------------------------------------------------------------


def _paper_org(paper, watched_name=None):
    first_author = (paper["authors"][0].split()[-1]
                    if paper["authors"] else "Unknown")
    score = _paper_score(paper)
    if watched_name:
        heading = f"*** {watched_name}: {paper['title']}\n"
    else:
        # The score leads the heading, so it shows with the outline folded.
        mark = f"[{score}/10] " if score else ""
        heading = f"*** {mark}{first_author} et al. - {paper['title']}\n"
    url = paper["url"]
    text = heading
    text += ":PROPERTIES:\n"
    text += f":PDF: [[{url.replace('/abs/', '/pdf/')}][Link to paper PDF.]]\n"
    text += f":URL: [[{url}][Link to arXiv post.]]\n"
    text += (f":HTML: [[{url.replace('/abs/', '/html/')}]"
             "[Link to arXiv's HTML version.]]\n")
    if score:
        text += f":SCORE: {score}/10\n"
    text += f":ARXIV_ID: {paper['arxiv_id']}\n"
    text += f":SUBMITTED: {paper['date']:%Y-%m-%d %H:%M}\n"
    text += f":AUTHORS: {', '.join(paper['authors'])}\n"
    text += f":TITLE: {paper['title']}\n"
    text += ":END:\n"
    summary = _analysis_body(paper)
    if summary:
        text += f"**** Analysis\n{summary}\n"
    text += f"**** Abstract\n{paper['abstract']}\n\n"
    return text


def _pick_line(number, score, paper, heading):
    """One numbered line of the Top picks list in Org: score, first and
    last author, the start of the title as a link, and the section."""
    authors = paper["authors"] or ["Unknown"]
    names = (f"{authors[0]}, {authors[-1]}" if len(authors) > 1
             else authors[0])
    words = paper["title"].replace("[", "(").replace("]", ")").split()
    title = " ".join(words[:5]) + ("..." if len(words) > 5 else "")
    return (f"{number}. [{score}/10] {names} - "
            f"[[{paper['url']}][{title}]] ({heading})\n")


def build_org(cfg, digest):
    out = [f"#+TITLE: {cfg.title}\n"]
    if cfg.name:
        out.append(f"#+AUTHOR: {cfg.name}\n")
    out.append(f"#+DATE: {digest['now']:%Y-%m-%d}\n\n")
    out.append(f"{digest['coverage']}\n")
    out += [f"- Warning: {warning}\n" for warning in digest["warnings"]]
    picks = top_picks(cfg, digest)
    if picks:
        out.append(f"\n* Top picks ({len(picks)})\n")
        out += [_pick_line(number, _paper_score(paper), paper, heading)
                for number, (paper, heading) in enumerate(picks, 1)]
    out.append(f"\n* New papers ({digest['total']} total)\n")
    for index, category in enumerate(cfg.categories + [None]):
        if cfg.watched_authors and index == cfg.watched_index:
            out.append(f"** {cfg.watched_heading} "
                       f"({len(digest['watched'])})\n")
            out += [_paper_org(paper, paper.get("watched_name"))
                    for paper in digest["watched"]]
        if category:
            papers = digest["buckets"][category["name"]]
            out.append(f"** {category['heading']} ({len(papers)})\n")
            out += [_paper_org(paper) for paper in papers]
    if digest["unclassified"]:
        out.append("** Unclassified - analysis failed "
                   f"({len(digest['unclassified'])})\n")
        out += [_paper_org(paper) for paper in digest["unclassified"]]
    return "".join(out)


# --------------------------------------------------------------------------
# Output: a week's papers on one page (summaries/arXiver_week_<Monday>.html)
#
# A digest holds what one run found.  A week's page puts the digests of one
# week, Monday to Sunday, together: one set of top picks, each section with
# its papers from all those days, the best-scored first.  Every run writes
# the page of its week again, so that page grows from Monday on and says at
# its top which days it has; the first digest of the next week starts a new
# page and the old one stays as it is.  A page is made from the papers that
# write_digest keeps as data beside the state.
# --------------------------------------------------------------------------


def _week_start(when):
    """The Monday of the week that WHEN is in, as a date."""
    return when.date() - timedelta(days=when.weekday())


def _week_file(monday):
    return f"{WEEK_FILE_PREFIX}{monday:%Y%m%d}.html"


def _range_text(first, last, short=False):
    """The days from FIRST to LAST, as HTML: "Monday 28 December &ndash;
    Thursday 31 December 2026", or "Mon 28 Dec &ndash; Thu 31 Dec 2026" if
    SHORT.  One day is named once, and the year twice only where it
    changes."""
    names = ("%a", "%b") if short else ("%A", "%B")

    def text(day, year):
        return (f"{day.strftime(names[0])} {day.day} "
                f"{day.strftime(names[1])}" + (f" {day.year}" if year else ""))

    first, last = first.date(), last.date()
    if first == last:
        return text(last, True)
    return (f"{text(first, first.year != last.year)} &ndash; "
            f"{text(last, True)}")


def _weeks(state):
    """The weeks that have a digest, the oldest first, as (Monday, digests)
    with the digests as (when, file name, entry in the state), the oldest
    first.  A digest that somebody deleted is left out."""
    weeks = {}
    for item in state.get("digests", []):
        if not isinstance(item, dict):
            continue
        name = Path(str(item.get("file", ""))).name
        when = _parse_utc(item.get("date"))
        if name and when is not None and (SUMMARY_DIR / name).exists():
            weeks.setdefault(_week_start(when), []).append(
                (when, name, item))
    return [(monday, sorted(found, key=lambda digest: digest[:2]))
            for monday, found in sorted(weeks.items())]


def _digest_data_path(file_name):
    return DIGEST_DATA_DIR / (Path(str(file_name)).stem + ".json")


def save_digest_data(cfg, state, digest, file_name):
    """Keep the papers of DIGEST as data, for the page of its week, and
    drop the data of digests from long before."""
    papers, listed = [], {}

    def keep(paper, section, heading):
        key = _paper_key(paper["arxiv_id"])
        if key not in listed:
            listed[key] = {
                "arxiv_id": paper["arxiv_id"], "title": paper["title"],
                "authors": list(paper["authors"]),
                "date": paper["date"].isoformat() if paper["date"] else "",
                "url": paper["url"], "abstract": paper["abstract"],
                "analysis": paper.get("analysis") or "",
                # The [[category]] it was sorted into, by name and by the
                # title its section had: "" and "Unclassified" if the
                # analysis failed, "" and "" for a watched author's paper
                # from outside the arXiv categories that are read.
                "section": section, "heading": heading, "watched_name": ""}
            papers.append(listed[key])
        return listed[key]

    for category in cfg.categories:
        for paper in digest["buckets"][category["name"]]:
            keep(paper, category["name"], category["heading"])
    for paper in digest["unclassified"]:
        keep(paper, "", "Unclassified")
    for paper in digest["watched"]:
        keep(paper, "", "")["watched_name"] = paper.get("watched_name") or ""
    _atomic_json_write(_digest_data_path(file_name), {
        "file": file_name, "date": digest["now"].isoformat(),
        "warnings": list(digest["warnings"]), "papers": papers})

    oldest = digest["now"] - timedelta(days=DIGEST_DATA_KEEP_DAYS)
    wanted = {Path(str(item.get("file", ""))).stem
              for item in state.get("digests", [])
              if isinstance(item, dict)
              and (_parse_utc(item.get("date")) or oldest) >= oldest}
    for path in DIGEST_DATA_DIR.glob("*.json"):
        if path.stem not in wanted:
            try:
                path.unlink()
            except OSError:
                pass


def _stored_papers(cfg, file_name, search_list):
    """(papers, warnings) of the digest FILE_NAME, from the data kept with
    it.  A digest from before that data was kept is read from the list
    that the search uses (SEARCH_LIST() gives it), which knows less: no
    abstract, no date, and not which author was the watched one, which is
    worked out again here."""
    data = _load_json(_digest_data_path(file_name), None)
    papers = []
    if isinstance(data, dict) and isinstance(data.get("papers"), list):
        for record in data["papers"]:
            if not isinstance(record, dict) or not record.get("arxiv_id"):
                continue
            arxiv_id = str(record["arxiv_id"])
            papers.append({
                "arxiv_id": arxiv_id,
                "title": str(record.get("title") or ""),
                "authors": [str(a) for a in record.get("authors") or []],
                "date": _parse_utc(record.get("date")),
                "url": str(record.get("url") or _abs_url(arxiv_id)),
                "abstract": str(record.get("abstract") or ""),
                "analysis": str(record.get("analysis") or ""),
                "section": str(record.get("section") or ""),
                "heading": str(record.get("heading") or ""),
                "watched_name": str(record.get("watched_name") or "")})
        warnings = data.get("warnings")
        return papers, [str(w) for w in warnings] if isinstance(
            warnings, list) else []
    for entry in search_list():
        if not isinstance(entry, dict) or entry.get("file") != file_name:
            continue
        for row in entry.get("papers") or []:
            if not isinstance(row, list) or len(row) < 6:
                continue
            arxiv_id, title, authors, summary, heading, score = (
                str(field) for field in row[:6])
            paper = {
                "arxiv_id": arxiv_id, "title": title,
                "authors": [name.strip() for name in authors.split(",")
                            if name.strip()],
                "date": None, "url": _abs_url(arxiv_id), "abstract": "",
                "analysis": (f"{heading}\n"
                             + (f"Score: {score}\n" if score != "0" else "")
                             + summary),
                "section": "", "heading": heading}
            paper["watched_name"] = _matching_author(cfg, paper) or ""
            if heading == cfg.watched_heading:
                paper["heading"], paper["analysis"] = "", ""
            papers.append(paper)
    return papers, []


def _search_list_reader():
    """A function that gives the list the search uses, read once."""
    cache = []

    def search_list():
        if not cache:
            found = _load_json(SEARCH_INDEX_PATH, [])
            cache.append(found if isinstance(found, list) else [])
        return cache[0]

    return search_list


def week_digests(cfg, found, search_list):
    """The digests FOUND of one week (see _weeks) with their papers, the
    newest first, each as {"file", "when", "papers", "warnings"}."""
    digests = []
    for when, name, _ in reversed(found):
        papers, warnings = _stored_papers(cfg, name, search_list)
        digests.append({"file": name, "when": when, "papers": papers,
                        "warnings": warnings})
    return digests


def week_sections(cfg, digests):
    """The papers of DIGESTS (newest first) as the sections of one page:
    (sections, papers per day, number of papers).  A section is (heading,
    entries, starts folded, is the watched authors'), and an entry is
    (paper, digest, heading of the paper's own section or None).  Within
    a section the best-scored papers come first and, of equals, the
    newest.  A paper that two digests list is taken from the newer."""
    by_name = {category["name"]: [] for category in cfg.categories}
    names = {_norm_label(name): name for name in by_name}
    headings = {category["heading"]: category["name"]
                for category in cfg.categories}
    others, unclassified, watched, per_day, listed = {}, [], [], {}, set()
    for digest in digests:
        for paper in digest["papers"]:
            key = _paper_key(paper["arxiv_id"])
            if key in listed:
                continue
            listed.add(key)
            day = f"{digest['when']:%Y%m%d}"
            per_day[day] = per_day.get(day, 0) + 1
            entry = (paper, digest, None)
            if paper["watched_name"]:
                watched.append(entry)
            name = (names.get(_norm_label(paper["section"]))
                    or headings.get(paper["heading"]))
            if name:
                by_name[name].append(entry)
            elif paper["heading"] == "Unclassified":
                unclassified.append(entry)
            elif paper["heading"]:
                # Sorted into a section that the settings no longer have.
                others.setdefault(paper["heading"], []).append(entry)

    def best_first(entries):
        return sorted(entries,
                      key=lambda entry: -(_paper_score(entry[0]) or 0))

    sections = []
    if cfg.week_top_picks:
        picks = [(paper, digest, category["heading"])
                 for category in cfg.categories
                 for paper, digest, _ in by_name[category["name"]]
                 if (_paper_score(paper) or 0) >= cfg.top_picks_min_score]
        # Of equal scores the newest first, whatever their sections.
        picks.sort(key=lambda entry: (-_paper_score(entry[0]),
                                      -entry[1]["when"].timestamp()))
        if picks:
            sections.append(("Top picks", picks[:cfg.week_top_picks], False,
                             False))
    for index, category in enumerate(cfg.categories + [None]):
        if cfg.watched_authors and index == cfg.watched_index:
            sections.append((cfg.watched_heading, watched, False, True))
        if category:
            sections.append((category["heading"],
                             best_first(by_name[category["name"]]),
                             category["collapsed"], False))
    if watched and not cfg.watched_authors:
        sections.append((cfg.watched_heading, watched, False, True))
    for heading, entries in others.items():
        sections.append((heading, best_first(entries), True, False))
    if unclassified:
        sections.append(("Unclassified (the analysis failed)", unclassified,
                         False, False))
    return sections, per_day, len(listed)


# On a week's page: the buttons that show one day's papers only, with the
# counts to match.  Without the script the page shows everything, which is
# the whole week.  "New" marks what the latest digest added; once the week
# is over there is no latest any more, and the script takes the marks away.
_WEEK_SCRIPT = """
(function () {
  var buttons = document.querySelectorAll('#days button');
  var sections = document.querySelectorAll('details.section');
  function show(day) {
    var s, p, papers, shown, hide, part;
    for (s = 0; s < sections.length; s++) {
      papers = sections[s].querySelectorAll('article.paper');
      shown = 0;
      for (p = 0; p < papers.length; p++) {
        hide = day !== '' && papers[p].getAttribute('data-day') !== day;
        papers[p].hidden = hide;
        if (!hide) { shown++; }
      }
      sections[s].querySelector('.count').textContent = shown;
      part = sections[s].querySelector('.empty');
      if (part) { part.hidden = shown > 0; }
      part = document.querySelector(
        'nav a[href="#' + sections[s].id + '"] b');
      if (part) { part.textContent = shown; }
    }
    for (s = 0; s < buttons.length; s++) {
      hide = buttons[s].getAttribute('data-day') === day;
      buttons[s].classList.toggle('on', hide);
      buttons[s].setAttribute('aria-pressed', hide ? 'true' : 'false');
    }
  }
  function choose() { show(this.getAttribute('data-day')); }
  for (var b = 0; b < buttons.length; b++) {
    buttons[b].addEventListener('click', choose);
  }
  var ends = Date.parse(
    document.querySelector('header').getAttribute('data-week-ends'));
  if (Date.now() >= ends) {
    var marks = document.querySelectorAll('.new, #newnote');
    for (var m = 0; m < marks.length; m++) {
      marks[m].parentNode.removeChild(marks[m]);
    }
  }
})();
"""

# Where a week's page gets the link to the week after it, once that week
# has a page (see _link_next_week).
_NEXT_WEEK_MARK = "<!-- the next week -->"


def _next_week_link(monday):
    return (f' &middot; <a href="{_week_file(monday)}">The week after</a>')


def build_week(cfg, monday, found, earlier=None, later=None,
               search_list=None):
    """The page of the week that starts on MONDAY, from its digests FOUND
    (see _weeks).  EARLIER and LATER are the Mondays of the weeks before
    and after it that have a page."""
    digests = week_digests(cfg, found, search_list or _search_list_reader())
    sections, per_day, total = week_sections(cfg, digests)
    newest = digests[0] if len(digests) > 1 else None
    first, last = digests[-1]["when"], digests[0]["when"]
    ends = datetime.datetime.combine(
        monday + timedelta(days=7), datetime.time(), datetime.timezone.utc)
    count = len({digest["when"].date() for digest in digests})
    out = [f'<header data-week-ends="{ends.isoformat()}">',
           f"<h1>{_h(cfg.title)}</h1>",
           f'<p class="range">{_range_text(first, last)}</p>',
           f"<p>{total} paper{'' if total == 1 else 's'} from the "
           + ("digest of 1 day" if count == 1
              else f"digests of {count} days")
           + f" &middot; updated {last:%A} {last.day} {last:%B}, "
           f"{last:%H:%M} UTC"
           + (f" &middot; {_h(cfg.name)}" if cfg.name else "") + "</p>",
           "<p>The best-scored first."
           + (' <span id="newnote"><span class="new">New</span>marks the '
              "papers of the latest digest.</span>" if newest else "")
           + "</p>",
           "<p>"
           + (f'<a href="{_week_file(earlier)}">The week before</a> '
              "&middot; " if earlier else "")
           + '<a href="index.html">All weeks and days</a>'
           + (_next_week_link(later) if later else _NEXT_WEEK_MARK)
           + "</p>"]
    out += [f'<p class="warning">{last:%a %d %b}: {_h(warning)}</p>'
            for warning in digests[0]["warnings"]]
    out.append(_SEARCH_FORM)
    if len(per_day) > 1:
        out.append(
            '<div class="days" id="days"><button class="button small on" '
            'type="button" data-day="" aria-pressed="true">All '
            f"{len(per_day)} days<b>{total}</b></button>"
            + "".join(
                '<button class="button small" type="button" '
                f'data-day="{day}" aria-pressed="false">'
                f"{datetime.datetime.strptime(day, '%Y%m%d'):%a %d %b}"
                f"<b>{per_day[day]}</b></button>"
                for day in sorted(per_day)) + "</div>")
    out.append("</header>")
    out.append("<nav>" + "".join(
        f'<a href="#s{i}">{_h(heading)}<b>{len(entries)}</b></a>'
        for i, (heading, entries, _, _) in enumerate(sections, 1)) + "</nav>")
    for i, (heading, entries, collapsed, watched) in enumerate(sections, 1):
        out.append(f'<details class="section" id="s{i}"'
                   f'{"" if collapsed else " open"}>')
        out.append(f"<summary><h2>{_h(heading)}</h2>"
                   f'<span class="count">{len(entries)}</span></summary>')
        out.append(f'<p class="empty"{" hidden" if entries else ""}>'
                   "Nothing here.</p>")
        for paper, digest, own_heading in entries:
            out.append(_paper_html(
                paper, paper["watched_name"] if watched else None,
                own_heading, cfg.top_picks_min_score,
                digest=(digest["file"], digest["when"]),
                new=digest is newest))
        out.append("</details>")
    out.append(f"<footer>Made by {APP}. "
               '<a href="index.html">All weeks and days, and search</a>'
               "</footer>")
    return _page(f"{cfg.title} - week of {monday:%Y-%m-%d}", "\n".join(out),
                 cfg.theme, _WEEK_SCRIPT)


def _write_if_changed(path, text):
    """Write TEXT to PATH unless the file has it already (a folder that
    is synced is better left alone).  True if the file is new."""
    is_new = not path.is_file()
    if is_new or path.read_text(encoding="utf-8") != text:
        _atomic_write(path, text, mode=0o644)
    return is_new


def _link_next_week(path, monday):
    """Give the week's page at PATH, which was the latest one when it was
    made, the link to the week that starts on MONDAY."""
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    if text.count(_NEXT_WEEK_MARK) == 1:
        _atomic_write(path, text.replace(
            _NEXT_WEEK_MARK, _next_week_link(monday)), mode=0o644)


def write_weeks(cfg, state=None):
    """Write the page of the latest week that has a digest, and the page
    of any earlier week that has none yet.  Returns the path of the
    latest week's page, or None if there is none: the pages are switched
    off, or there are no digests yet.

    The page of a week that is over is left as it was made: only the link
    to the week after it is added.  The digests are what a run is for and
    these pages are made from them, so a failure here is reported and no
    more."""
    if not cfg.week_page or not SUMMARY_DIR.is_dir():
        return None
    weeks = _weeks(_load_state() if state is None else state)
    search_list = _search_list_reader()
    latest = None
    try:
        for position, (monday, found) in enumerate(weeks):
            path = SUMMARY_DIR / _week_file(monday)
            is_last = position == len(weeks) - 1
            if path.is_file() and not is_last:
                continue
            earlier = weeks[position - 1][0] if position else None
            later = None if is_last else weeks[position + 1][0]
            is_new = _write_if_changed(path, build_week(
                cfg, monday, found, earlier, later, search_list))
            if is_new and earlier:
                _link_next_week(SUMMARY_DIR / _week_file(earlier), monday)
            if is_last:
                latest = path
    except (OSError, UnicodeError) as error:
        log(f"Could not write the weeks' pages in {SUMMARY_DIR}: {error}")
    return latest


def write_lists(cfg, state=None):
    """Write the weeks' pages (see write_weeks) and then the list of all
    weeks and digests, which names them.  Returns the path of the latest
    week's page, or None."""
    if state is None:
        state = _load_state()
    latest = write_weeks(cfg, state)
    _write_if_changed(SUMMARY_DIR / "index.html", build_index(cfg, state))
    return latest


def _digest_stem(now):
    """summaries/arXiver_YYYYMMDD, or _2, _3... if that day has one.

    An existing digest is never overwritten: a second run on the same day
    only ever adds the papers the first one did not have.
    """
    base = f"arXiver_{now:%Y%m%d}"
    stem, number = base, 2
    while any((SUMMARY_DIR / f"{stem}.{ext}").exists()
              for ext in ("html", "org")):
        stem, number = f"{base}_{number}", number + 1
    return stem


def write_digest(cfg, state, digest):
    """Write the digest file(s) and the index; return the one to open."""
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    stem = _digest_stem(digest["now"])
    written = []
    if cfg.format in ("html", "both"):
        path = SUMMARY_DIR / f"{stem}.html"
        _atomic_write(path, build_html(cfg, digest), mode=0o644)
        written.append(path)
    if cfg.format in ("org", "both"):
        path = SUMMARY_DIR / f"{stem}.org"
        _atomic_write(path, build_org(cfg, digest), mode=0o644)
        written.append(path)
    digests = [d for d in state.get("digests", []) if isinstance(d, dict)]
    digests.append({
        "file": written[0].name,
        "date": digest["now"].isoformat(),
        "total": digest["total"],
        "watched": len(digest["watched"]),
    })
    state["digests"] = digests[-SEARCH_KEEP_DIGESTS:]
    update_search(cfg, digest, written[0].name)
    try:
        save_digest_data(cfg, state, digest, written[0].name)
    except OSError as error:
        log(f"Could not keep the digest's papers in {DIGEST_DATA_DIR}: "
            f"{error}")
    apply_theme(cfg, state, index=False)  # the index is written next
    write_lists(cfg, state)
    return written


# --------------------------------------------------------------------------
# Desktop notifications (scheduled runs only)
# --------------------------------------------------------------------------


def _desktop_notify(message):
    try:
        if sys.platform == "win32":
            script = (
                "Add-Type -AssemblyName System.Windows.Forms;"
                "Add-Type -AssemblyName System.Drawing;"
                "$n = New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon = [System.Drawing.SystemIcons]::Information;"
                "$n.Visible = $true;"
                "$n.ShowBalloonTip(10000, 'arXiver', $env:ARXIVER_NOTE, "
                "'Info');"
                "Start-Sleep -Seconds 8; $n.Dispose()")
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive",
                 "-WindowStyle", "Hidden", "-Command", script],
                env={**os.environ, "ARXIVER_NOTE": message}, timeout=40,
                check=False, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000)  # CREATE_NO_WINDOW
        elif sys.platform == "darwin":
            escaped = message.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(
                ["osascript", "-e", f'display notification "{escaped}" '
                 f'with title "{APP}"'],
                timeout=15, check=False, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        else:
            subprocess.run(["notify-send", f"--app-name={APP}", APP,
                            message], timeout=10, check=False,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass


def _notify(state, slot, kind, message, scheduled):
    """Desktop notification, at most once per scheduled slot and kind.
    A run started by hand already shows its messages in the window."""
    if not scheduled:
        return
    marker = f"{slot.isoformat()}:{kind}"
    if state.get("notified") == marker:
        return
    state["notified"] = marker
    _desktop_notify(message)


# --------------------------------------------------------------------------
# One run
# --------------------------------------------------------------------------


def run(cfg, args, state, scheduled):
    now = _utc_now()
    slot = latest_slot(now, cfg.schedule_hour)
    last_success = _parse_utc(state.get("last_success"))
    seen_topics, seen_watched = load_seen()
    lookback = timedelta(days=cfg.lookback_days)

    # Papers submitted before report_from are noted as seen, not reported:
    # only the first run uses this, to start from "recent" instead of from
    # the whole lookback window.
    report_from = None
    if args.since:
        window_start = args.since
        coverage = (f"Papers submitted {window_start:%Y-%m-%d} to "
                    f"{now:%Y-%m-%d} (UTC) that no earlier digest lists.")
    elif last_success is None and not seen_topics:
        report_from = now - timedelta(days=cfg.first_run_days)
        window_start = min(now - lookback, report_from)
        coverage = (f"First run: papers submitted in the last "
                    f"{cfg.first_run_days} days, plus arXiv's latest "
                    "announcement.")
    else:
        window_start = max((last_success or now) - lookback,
                           now - timedelta(days=cfg.max_catchup_days))
        coverage = (f"Papers submitted {window_start:%Y-%m-%d} to "
                    f"{now:%Y-%m-%d} (UTC) that no earlier digest lists.")

    if last_success:
        log(f"Last successful run: {last_success:%Y-%m-%d %H:%M} UTC "
            f"({_ago(last_success, now)})")
    else:
        log("Last successful run: never")
    log(f"Window: submitted {window_start:%Y-%m-%d %H:%M} to "
        f"{now:%Y-%m-%d %H:%M} UTC, minus papers in earlier digests")
    if report_from:
        log(f"First run: reporting the last {cfg.first_run_days} days and "
            "the latest announcement only.")

    if not wait_for_network(600 if scheduled else 20):
        _notify(state, slot, "network",
                "No network: will try again next hour.", scheduled)
        return EX_TEMPFAIL

    key = None
    if not args.dry_run and not cfg.needs_key:
        problem = claude_code_problem(cfg)
        if problem:
            log(f"Error: {problem}")
            _notify(state, slot, "ai", problem.split(". ")[0] + ".",
                    scheduled)
            return EX_FAILED
    elif not args.dry_run:
        who = cfg.provider_label
        key = get_api_key(cfg)
        if not key and not scheduled and _interactive():
            log(f"There is no {who} API key yet.")
            key = setup_key(cfg)
        if not key:
            log(f"Error: no {who} API key. Start arXiver and choose "
                f"\"Enter or change the {who} API key\".")
            _notify(state, slot, "ai", f"No {who} API key is stored.",
                    scheduled)
            return EX_FAILED
        verdict, detail = check_key(cfg, key)
        if verdict == "rejected":
            log(f"Error: {who} rejected the API key ({detail}). Enter a "
                "new one from the arXiver menu.")
            _notify(state, slot, "ai", f"{who} rejected the API key.",
                    scheduled)
            return EX_FAILED
        if verdict == "model":
            log(f"Error: {who} does not know the model {cfg.model!r}; "
                f"check [{cfg.provider}] in config.toml.")
            _notify(state, slot, "ai",
                    f"Unknown {who} model {cfg.model}.", scheduled)
            return EX_FAILED

    complete = True
    warnings = []
    log(f"{len(seen_topics)} papers are in earlier digests.")

    # Topic search -------------------------------------------------------
    log("")
    log(f"Searching {', '.join(cfg.arxiv_categories)}...")
    try:
        api_papers = fetch_api_query(
            cfg, f"{_category_query(cfg)} AND "
            f"{_date_range(window_start, now)}")
    except ArxivUnavailable as error:
        api_papers, complete = [], False
        warnings.append(f"The arXiv search was unavailable ({error}); this "
                        "digest holds the latest announcement only.")
    api_keys = {_paper_key(p["arxiv_id"]) for p in api_papers}
    new_papers = [p for p in api_papers
                  if _paper_key(p["arxiv_id"]) not in seen_topics]
    log(f"Search: {len(api_papers)} papers in the window, "
        f"{len(new_papers)} not reported before.")

    # Cross-check against the latest announcement -------------------------
    latest = fetch_rss_latest(cfg)
    if not latest:
        # The feed failed or was empty: read the latest announcement from
        # the listing page.  If everything on it was already reported, no
        # announcement came since (arXiv skips holidays), so this run is
        # not missing anything.
        latest = fetch_listing_latest(cfg)
    latest_keys = {_paper_key(p["arxiv_id"]) for p in latest or []}
    latest_covered = False
    if latest:
        missing = [p for p in latest
                   if _paper_key(p["arxiv_id"]) not in seen_topics
                   and _paper_key(p["arxiv_id"]) not in api_keys]
        latest_covered = not missing
        if missing:
            # Usually papers held in moderation, announced long after their
            # submission date and so outside any date window.
            log(f"Latest announcement: added {len(missing)} papers the "
                "search window did not contain.")
            new_papers += missing

    expected = (last_success is None
                or announcement_between(last_success, now))
    if not new_papers and expected and not latest_covered:
        log("Warning: arXiv announced papers since the last successful "
            "run, but nothing new came back. Writing nothing; the next "
            "run will look again.")
        if not args.dry_run:
            _notify(state, slot, "empty",
                    "No new papers found although arXiv announced some. "
                    "Will try again next hour.", scheduled)
        return EX_TEMPFAIL

    baseline_topics, baseline_watched = set(), set()
    if report_from:
        kept = []
        for paper in new_papers:
            paper_key = _paper_key(paper["arxiv_id"])
            if paper["date"] >= report_from or paper_key in latest_keys:
                kept.append(paper)
            else:
                baseline_topics.add(paper_key)
        new_papers = kept
        log(f"First run: {len(new_papers)} papers to report"
            + (f"; {len(baseline_topics)} older ones are left out (a first "
               f"run reports the last {cfg.first_run_days} days only)."
               if baseline_topics else "."))

    # Watched authors -----------------------------------------------------
    watched_papers = []
    if cfg.watched_authors:
        log("")
        log("Searching for papers by authors you follow...")
        names = _author_search_names(cfg)
        found = set()
        try:
            # Some names at a time, so that no request grows too long.
            for start in range(0, len(names), WATCHED_NAMES_PER_QUERY):
                query = ("(" + " OR ".join(
                    f'au:"{name}"' for name in
                    names[start:start + WATCHED_NAMES_PER_QUERY]) +
                    f") AND {_date_range(window_start, now)}")
                found_papers = fetch_api_query(cfg, query)
                for paper in found_papers:
                    paper_key = _paper_key(paper["arxiv_id"])
                    if paper_key in seen_watched or paper_key in found:
                        continue
                    found.add(paper_key)
                    paper["watched_name"] = _matching_author(cfg, paper)
                    if not paper["watched_name"]:
                        continue
                    if (report_from and paper["date"] < report_from
                            and paper_key not in latest_keys):
                        baseline_watched.add(paper_key)
                        continue
                    log(f"  {paper['watched_name']}: {paper['title'][:60]}")
                    watched_papers.append(paper)
        except ArxivUnavailable as error:
            complete = False
            warnings.append(f"The search for authors you follow was "
                            f"unavailable ({error}); the next run repeats "
                            "it.")
        log(f"{len(watched_papers)} new "
            f"paper{'' if len(watched_papers) == 1 else 's'} by authors "
            "you follow.")

    if args.dry_run:
        log("")
        log(f"[dry run] {len(new_papers)} new papers, "
            f"{len(watched_papers)} by authors you follow, "
            f"complete={complete}. Nothing written.")
        for paper in new_papers[:15]:
            log(f"  {paper['arxiv_id']:<16} {paper['title'][:70]}")
        for warning in warnings:
            log(f"  Warning: {warning}")
        return EX_OK

    def remember(papers, watched):
        save_seen(
            seen_topics | baseline_topics
            | {_paper_key(p["arxiv_id"]) for p in papers},
            seen_watched | baseline_watched
            | {_paper_key(p["arxiv_id"]) for p in watched})

    if not new_papers and not watched_papers:
        log("Nothing new since the last run.")
        if complete:
            remember([], [])
            state["last_success"] = now.isoformat()
            return EX_OK
        return EX_TEMPFAIL

    # Classification ------------------------------------------------------
    log("")
    log(f"Classifying {len(new_papers)} papers with {cfg.model} "
        f"({cfg.provider_label}), {cfg.parallel_requests} at a time...")
    cache = _load_json(CACHE_PATH, {})
    if not isinstance(cache, dict):
        cache = {}
    try:
        analyses = classify_all(cfg, key, cache, new_papers)
    except FatalAIError as error:
        log(f"Error: {error}")
        _notify(state, slot, "ai", str(error), scheduled)
        return EX_FAILED
    _prune_cache(cache)
    _atomic_json_write(CACHE_PATH, cache)

    names = [category["name"] for category in cfg.categories]
    buckets = {name: [] for name in names}
    unclassified = []
    for paper in new_papers:
        analysis = analyses.get(paper["arxiv_id"])
        category = category_of(analysis, names) if analysis else None
        if category:
            paper["analysis"] = analysis
            buckets[category].append(paper)
        else:
            paper["analysis"] = "UNCLASSIFIED\n" + (
                analysis or "(The analysis request failed; see the log.)")
            unclassified.append(paper)
    # Within a section, the papers most worth reading come first.
    for name in names:
        buckets[name] = _by_score(buckets[name])

    log("")
    for category in cfg.categories:
        log(f"{category['heading']}: {len(buckets[category['name']])}")
    if unclassified:
        log(f"Unclassified: {len(unclassified)}")
        warnings.append(
            "1 paper could not be classified; it is listed under "
            "Unclassified." if len(unclassified) == 1 else
            f"{len(unclassified)} papers could not be classified; they "
            "are listed under Unclassified.")
    if cfg.watched_authors:
        log(f"By authors you follow: {len(watched_papers)}")

    digest = {
        "now": now,
        "coverage": coverage,
        "warnings": warnings,
        "buckets": buckets,
        "unclassified": unclassified,
        "watched": watched_papers,
        "total": len(new_papers),
    }
    written = write_digest(cfg, state, digest)
    remember(new_papers, watched_papers)
    log("")
    for path in written:
        log(f"Digest saved: {path}")

    first = cfg.categories[0]
    _notify(state, slot, "digest",
            f"{len(new_papers)} new papers, "
            f"{len(buckets[first['name']])} under {first['heading']}.",
            scheduled)
    # The page to open: the week so far, which marks what this digest
    # added, or else the digest itself.
    page = next((p for p in written if p.suffix == ".html"), None)
    week = SUMMARY_DIR / _week_file(_week_start(now))
    if page and cfg.week_page and week.is_file():
        page = week
        log(f"The week so far: {week}")
    if page and (cfg.open_in_browser == "always" or
                 (cfg.open_in_browser == "manual" and not scheduled)):
        _open_path(page)

    if complete:
        state["last_success"] = now.isoformat()
        return EX_OK
    _notify(state, slot, "partial",
            "Saved a partial digest; the next run fetches the rest.",
            scheduled)
    return EX_TEMPFAIL


def _open_path(path):
    try:
        webbrowser.open(Path(path).resolve().as_uri())
    except (OSError, webbrowser.Error, ValueError):
        pass


def cmd_run(cfg, args):
    scheduled = args.scheduled
    if scheduled:
        if not is_due(_load_state(), cfg):
            return EX_OK
        # Colleagues behind the same office address would otherwise all
        # reach arXiv in the same minute.
        if not args.no_delay and cfg.max_start_delay_minutes:
            time.sleep(random.uniform(0, cfg.max_start_delay_minutes * 60))

    locked = False
    if not args.dry_run:
        locked = _acquire_lock()
        if not locked:
            if not scheduled:
                print("Another arXiver run seems to be in progress. If you "
                      f"are sure it is not, delete {LOCK_PATH} and try "
                      "again.")
            return EX_OK if scheduled else EX_FAILED
    try:
        state = _load_state()
        if scheduled and not is_due(state, cfg):
            return EX_OK  # another run finished during the delay
        if not args.dry_run:
            _open_log()
        log("")
        log(f"===== {APP} run, {_utc_now():%Y-%m-%d %H:%M} UTC"
            f"{' (scheduled)' if scheduled else ''} =====")
        try:
            status = run(cfg, args, state, scheduled)
        except KeyboardInterrupt:
            log("Stopped.")
            status = 130
        except Exception:  # keep the state, log the failure, try again later
            log(traceback.format_exc())
            _notify(state, latest_slot(_utc_now(), cfg.schedule_hour),
                    "crash", f"{APP} hit an error; see data/arxiver.log.",
                    scheduled)
            status = EX_FAILED
        if not args.dry_run:
            state["last_run"] = {"at": _utc_now().isoformat(),
                                 "status": status}
            _atomic_json_write(STATE_PATH, state)
        if status == EX_OK:
            log("Done.")
        elif status == EX_TEMPFAIL:
            log("Incomplete: the next run picks up where this one stopped.")
        elif status != 130:
            log(f"Failed. Details are above and in {LOG_PATH}.")
        return status
    finally:
        _close_log()
        if locked:
            _release_lock()


# --------------------------------------------------------------------------
# The API key
# --------------------------------------------------------------------------


def setup_key(cfg):
    """Ask for the key of the service in use, check it, store it.  Returns
    the key, or None if nothing usable was entered.  (Claude Code has no
    key: its sign-in is checked instead.)"""
    who = cfg.provider_label
    print()
    if not cfg.needs_key:
        print("With provider = \"claude_code\" there is no API key: arXiver "
              "uses the\nClaude Code sign-in on this computer.")
        problem = claude_code_problem(cfg)
        print(problem or "Claude Code is installed, and nothing looks wrong "
              "with its sign-in.")
        return None if problem else "signed-in"
    print(f"Paste your {who} API key and press Enter. Nothing appears while")
    print("you paste or type: that is deliberate, so the key stays off the")
    print(f"screen. Keys are made at {PROVIDERS[cfg.provider]['keys_url']}")
    for _ in range(3):
        try:
            key = getpass.getpass(f"{who} API key: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if not key:
            print("Nothing entered; nothing changed.")
            return None
        verdict, detail = check_key(cfg, key)
        if verdict == "rejected":
            print(f"{who} rejected that key ({detail}). Try again, or "
                  "press Enter to stop.")
            continue
        if verdict == "ok":
            print(f"{who} accepted the key.")
        elif verdict == "model":
            print(f"The key works, but {who} does not know the model "
                  f"{cfg.model!r}: check [{cfg.provider}] in config.toml.")
        else:
            print(f"Could not reach {who} to check the key ({detail}); "
                  "saving it unchecked.")
        _, explanation = _store_api_key(cfg, key)
        print(explanation)
        return key
    return None


# --------------------------------------------------------------------------
# Which service sorts the papers
# --------------------------------------------------------------------------

# In the order they are offered: (provider, what the menu calls it, what
# the person needs for it).
PROVIDER_CHOICES = (
    ("claude_code", "Claude sign-in",
     "no key: uses Claude Code, signed in on this computer"),
    ("anthropic", "Claude API key", "a key from Anthropic"),
    ("openai", "OpenAI API key", "a key from OpenAI"),
)

_SECTION_LINE = re.compile(r"^[ \t]*\[", re.M)
_AI_SECTION = re.compile(r"^[ \t]*\[ai\][^\n]*\n", re.M)
_PROVIDER_LINE = re.compile(
    r"^([ \t]*provider[ \t]*=[ \t]*)(\"[^\"\n]*\"|'[^'\n]*')", re.M)


def _with_provider(text, provider):
    """The text of config.toml with [ai] provider set to PROVIDER and
    nothing else changed: the notes and the layout stay as they were."""
    line = f'provider = "{provider}"\n'
    section = _AI_SECTION.search(text)
    if not section:
        return text.rstrip("\n") + "\n\n\n[ai]\n" + line
    following = _SECTION_LINE.search(text, section.end())
    end = following.start() if following else len(text)
    body, count = _PROVIDER_LINE.subn(
        lambda found: f'{found.group(1)}"{provider}"',
        text[section.end():end], count=1)
    if not count:
        body = line + body
    return text[:section.end()] + body + text[end:]


def set_provider(provider, path=None):
    """Write PROVIDER into config.toml.  Returns the settings as they are
    now, or raises ConfigError and leaves the file alone."""
    path = CONFIG_PATH if path is None else path
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise ConfigError(f"could not read {path}: {error}") from None
    changed = _with_provider(text, provider)
    try:
        written = tomllib.loads(changed).get("ai", {}).get("provider")
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"config.toml has a typing mistake: {error}") \
            from None
    if written != provider:
        raise ConfigError("could not find the provider line in "
                          "config.toml; set it there by hand")
    if changed != text:
        try:
            _atomic_write(path, changed)
        except OSError as error:
            raise ConfigError(f"could not write {path}: {error}") from None
    return load_config(path)


def _remember_provider_choice():
    state = _load_state()
    state["provider_chosen"] = True
    try:
        _atomic_json_write(STATE_PATH, state)
    except OSError:
        pass  # asked again next time: a nuisance, not a failure


def choose_provider(cfg, first_time=False):
    """Ask which service sorts the papers, write the answer into
    config.toml and set that service up.  Returns the settings to go on
    with."""
    print()
    if first_time:
        print(f"Welcome to {APP}. First, how should it reach an AI model "
              "to sort the papers?")
    else:
        print("How should arXiver reach an AI model to sort the papers?")
    print()
    for number, (provider, title, needs) in enumerate(PROVIDER_CHOICES, 1):
        now = "  (the setting now)" if provider == cfg.provider else ""
        print(f"  {number}  {title + ':':<16} {needs}{now}")
    print()
    print("You can change this later: p in the menu, or [ai] provider in "
          "config.toml.")
    while True:
        try:
            answer = input("Type 1, 2 or 3 (Enter keeps the setting "
                           "now): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return cfg
        if answer == "":
            break
        if answer in ("1", "2", "3"):
            provider = PROVIDER_CHOICES[int(answer) - 1][0]
            try:
                cfg = set_provider(provider)
            except ConfigError as error:
                print(f"That could not be saved: {error}")
                return cfg
            break
        print("Please type 1, 2 or 3.")
    _remember_provider_choice()
    if not cfg.needs_key or not get_api_key(cfg):
        setup_key(cfg)
    return cfg


# --------------------------------------------------------------------------
# The first questions: whom to watch, which topics, which arXiv categories.
# The answers are written into config.toml as text, so that its notes and
# layout survive.
# --------------------------------------------------------------------------

_CATEGORY_LINE = re.compile(r"^[ \t]*\[\[category\]\]", re.M)


def _toml_text(text):
    return json.dumps(text, ensure_ascii=False)


def _toml_list(key, items):
    one_line = f"{key} = [{', '.join(_toml_text(item) for item in items)}]"
    if len(one_line) <= 76:
        return one_line
    return (f"{key} = [\n"
            + "".join(f"    {_toml_text(item)},\n" for item in items) + "]")


def _value_end(text, start):
    """Where the value that starts at START ends: a [list], which may run
    over several lines, or else the rest of the line."""
    if text[start:start + 1] != "[":
        end = text.find("\n", start)
        return len(text) if end < 0 else end
    depth, quote, at = 0, None, start
    while at < len(text):
        char = text[at]
        if quote:
            if char == "\\" and quote == '"':
                at += 1
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "#":
            at = text.find("\n", at)
            if at < 0:
                break
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if not depth:
                return at + 1
        at += 1
    return len(text)


def _with_list(text, section, key, items):
    """The text of config.toml with [SECTION] KEY set to the list ITEMS."""
    return _with_setting(text, section, key, _toml_list(key, items))


def _with_setting(text, section, key, line):
    """The text of config.toml with LINE ("key = value") as the setting
    KEY of [SECTION]."""
    header = re.search(rf"^[ \t]*\[{re.escape(section)}\][^\n]*\n", text,
                       re.M)
    if not header:
        return text.rstrip("\n") + f"\n\n\n[{section}]\n{line}\n"
    following = _SECTION_LINE.search(text, header.end())
    end = following.start() if following else len(text)
    found = re.compile(rf"^[ \t]*{re.escape(key)}[ \t]*=[ \t]*",
                       re.M).search(text, header.end(), end)
    if not found:
        return text[:header.end()] + line + "\n" + text[header.end():]
    return (text[:found.start()] + line
            + text[_value_end(text, found.end()):])


def _category_block(category):
    block = ("[[category]]\n"
             f"name = {_toml_text(category['name'])}\n"
             f"heading = {_toml_text(category['heading'])}\n"
             f"rule = {_toml_text(category['rule'])}\n")
    if category.get("collapsed"):
        block += "collapsed = true\n"
    return block


def _with_categories(text, categories):
    """The text of config.toml with its [[category]] blocks replaced by
    CATEGORIES."""
    blocks = "\n".join(_category_block(category) for category in categories)
    first = _CATEGORY_LINE.search(text)
    if not first:
        return text.rstrip("\n") + "\n\n\n" + blocks
    end = len(text)
    for header in _SECTION_LINE.finditer(text, first.end()):
        if not _CATEGORY_LINE.match(text, header.start()):
            end = header.start()
            break
    # Notes and blank lines in front of the next section stay with it.
    lines = text[first.start():end].split("\n")
    kept = len(lines)
    while kept and (not lines[kept - 1].strip()
                    or lines[kept - 1].lstrip().startswith("#")):
        kept -= 1
    rest = "\n".join(lines[kept:])
    return text[:first.start()] + blocks + rest + text[end:]


def _rewrite_config(change, path=None):
    """Put CHANGE(text) in place of config.toml's text, if the result is
    a sound settings file.  Returns the settings as they are now, or
    raises ConfigError and leaves the file alone."""
    path = CONFIG_PATH if path is None else path
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise ConfigError(f"could not read {path}: {error}") from None
    changed = change(text)
    try:
        cfg = Config(tomllib.loads(changed))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"config.toml has a typing mistake: {error}") \
            from None
    if changed != text:
        try:
            _atomic_write(path, changed)
        except OSError as error:
            raise ConfigError(f"could not write {path}: {error}") from None
    return cfg


def _topic_categories(cfg, topics):
    """The [[category]] list for TOPICS: a topic that is a section already
    keeps its block (and its rule); a new one gets a short rule; the last
    category, which catches everything else, stays."""
    existing = {category["heading"].casefold(): category
                for category in cfg.categories[:-1]}
    last = cfg.categories[-1]
    used = {_norm_label(last["name"])}
    result = []
    for topic in topics:
        category = existing.get(topic.casefold())
        if category is None:
            name = _clean_space(re.sub(r"[^A-Za-z0-9 -]+", " ",
                                       topic)).upper() or "TOPIC"
            category = {"name": name, "heading": topic[:1].upper() + topic[1:],
                        "rule": f"{topic} is a main subject of the paper."}
        base, number = category["name"], 2
        while _norm_label(category["name"]) in used:
            category = dict(category, name=f"{base} {number}")
            number += 1
        used.add(_norm_label(category["name"]))
        result.append(category)
    return result + [last]


def _ask_list(question, current, allow_none=False):
    """Ask for a list, typed with commas.  Returns the list, CURRENT on a
    bare Enter, or None if the question was closed."""
    print()
    print(question)
    print(f"  Now: {', '.join(current) if current else 'none'}")
    extra = ', or type "none"' if allow_none else ""
    while True:
        try:
            answer = input("Type yours with commas between them, or press "
                           f"Enter to keep these{extra}:\n> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        answer = _clean_space(answer)
        if not answer:
            return list(current)
        if allow_none and answer.casefold() in ("none", '"none"'):
            return []
        items = []
        for item in answer.split(","):
            item = _clean_space(item.strip(" \"'"))
            if item and item.casefold() not in (x.casefold() for x in items):
                items.append(item)
        if items:
            return items
        print("Nothing to use in that; please try again.")


def _ask_and_save(cfg, question, current, change, allow_none=False):
    """One question of the three: ask, write the answer into config.toml,
    and ask again if it cannot be used.  Returns the settings to go on
    with, or None if the question was closed."""
    while True:
        items = _ask_list(question, current, allow_none)
        if items is None:
            return None
        if items == list(current):
            return cfg
        try:
            return _rewrite_config(lambda text: change(text, items))
        except ConfigError as error:
            print(f"That cannot be used: {error}")


def ask_authors(cfg):
    return _ask_and_save(
        cfg, "Whose new papers should always be pointed out to you? Give "
        "full\nnames; the form with initials (C. Monroe) is searched "
        "for as well.",
        cfg.watched_authors,
        lambda text, names: _with_list(text, "watched_authors", "names",
                                       names),
        allow_none=True)


def ask_topics(cfg):
    return _ask_and_save(
        cfg, "Which topics should the digest be organised by? Each becomes "
        "a section;\npapers on none of them go under "
        f"\"{cfg.categories[-1]['heading']}\".",
        [category["heading"] for category in cfg.categories[:-1]],
        lambda text, topics: _with_categories(
            text, _topic_categories(cfg, topics)),
        allow_none=True)


def ask_arxiv_categories(cfg):
    return _ask_and_save(
        cfg, "Which arXiv categories should be read? (Their names, such as "
        "quant-ph\nor physics.atom-ph, are listed at "
        "https://arxiv.org/category_taxonomy)",
        cfg.arxiv_categories,
        lambda text, names: _with_list(text, "arxiv", "categories", names))


def ask_what_to_read(cfg):
    """The three questions in a row.  Returns the settings to go on with,
    or None if one of them was closed."""
    for ask in (ask_authors, ask_topics, ask_arxiv_categories):
        cfg = ask(cfg)
        if cfg is None:
            return None
    return cfg


def ask_schedule(cfg):
    """Ask whether arXiver should also fetch by itself, every weekday,
    and turn the automatic fetch on or off.  Enter says yes.  Returns the
    settings to go on with, or None if the question was closed."""
    scheduled = schedule_status()
    print()
    print("Should arXiver also fetch by itself every weekday? Each "
          "morning's papers are\nthen waiting for you"
          + (", and the week's page (w in the menu) grows day by day"
             if cfg.week_page else "")
          + ".\nThat is about 100 papers a day in quant-ph, each sorted "
          "by the AI model.")
    while True:
        try:
            answer = input("Type y or n (Enter: yes): ")
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        answer = answer.strip().lower()
        if answer in ("", "y", "yes"):
            if not scheduled:
                print(schedule_on()[1])
            return cfg
        if answer in ("n", "no"):
            if scheduled:
                print(schedule_off()[1])
            return cfg
        print("Please type y or n.")


def ask_theme(cfg):
    """Ask which colours the digests should have; write the answer into
    config.toml and into the digests' folder.  Returns the settings to go
    on with, or None if the question was closed."""
    print()
    print("Which colours should the digests have?")
    for number, (name, label) in enumerate(THEME_CHOICES, 1):
        print(f"  {number}  {name:<10} {label}")
    names = [name for name, _ in THEME_CHOICES]
    while True:
        try:
            answer = input(f"Type a number from 1 to {len(names)} "
                           f"(Enter keeps: {cfg.theme}): ")
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        answer = answer.strip().lower()
        if answer == "":
            return cfg
        if answer.isdecimal() and 1 <= int(answer) <= len(names):
            answer = names[int(answer) - 1]
        if answer in names:
            try:
                cfg = _rewrite_config(lambda text: _with_setting(
                    text, "digest", "theme", f'theme = "{answer}"'))
            except ConfigError as error:
                print(f"That could not be saved: {error}")
                return cfg
            apply_theme(cfg)
            print(f"Saved: {answer}. Press d to see it. A digest that is "
                  "open in your browser\nshows it once you reload the "
                  "page.")
            return cfg
        print(f"Please type a number from 1 to {len(names)}.")


def first_setup(cfg):
    """What a new folder is asked before anything else: the AI service,
    the three questions about what to read, and whether to fetch every
    weekday without being started.  Returns the settings to go on with,
    or None if a question was closed; it is then asked again at the next
    start."""
    if not _load_state().get("provider_chosen"):
        cfg = choose_provider(cfg, first_time=True)
        if not _load_state().get("provider_chosen"):
            return None
    print()
    print("Four more questions: three about what you want to read, and "
          "whether arXiver\nshould fetch by itself. Enter takes what is "
          "shown; all of it can be changed\nlater (t and s in the menu, "
          "or config.toml).")
    cfg = ask_what_to_read(cfg)
    if cfg is None:
        return None
    cfg = ask_schedule(cfg)
    if cfg is None:
        return None
    state = _load_state()
    state["setup_done"] = True
    try:
        _atomic_json_write(STATE_PATH, state)
    except OSError:
        pass  # asked again next time: a nuisance, not a failure
    print()
    print("Saved. For finer control (the rule that says what belongs in "
          "each section,\nthe digest's title, who it is for), press c in "
          "the menu. For an icon on\nyour desktop that opens your digests, "
          "press i.")
    return cfg


# --------------------------------------------------------------------------
# The schedule: hourly triggers, of which only the first after each
# weekday slot does anything (see is_due)
# --------------------------------------------------------------------------

_SYSTEMD_UNIT = "arxiver"
_LAUNCHD_LABEL = "com.arxiver.digest"
_WINDOWS_TASK = "arXiver"


def _find_program(name, extra=()):
    """Full path of a command: on the PATH, or in one of the folders
    where installers put things (a scheduled run has a short PATH)."""
    found = shutil.which(name)
    if found:
        return found
    suffixes = (".exe", ".cmd") if os.name == "nt" else ("",)
    for folder in (Path.home() / ".local" / "bin",
                   Path.home() / ".cargo" / "bin",
                   Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
                   *extra):
        for suffix in suffixes:
            if (folder / (name + suffix)).is_file():
                return str(folder / (name + suffix))
    return None


def _find_uv(name="uv"):
    return _find_program(name)


def _scheduled_command():
    """The command the system scheduler runs, with absolute paths."""
    tail = [str(BASE_DIR / "arxiver.py"), "run", "--scheduled"]
    if os.name == "nt":
        # uvw and --gui-script: no console window flashing up every hour.
        uvw = _find_uv("uvw")
        if uvw:
            return [uvw, "run", "--gui-script"] + tail
    uv = _find_uv("uv")
    if uv:
        return [uv, "run", "--script"] + tail
    return [sys.executable] + tail


def _run_quiet(command):
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              errors="replace", timeout=60, check=False)
        return done.returncode, (done.stderr or done.stdout or "").strip()
    except (OSError, subprocess.SubprocessError) as error:
        return 1, str(error)


def _systemd_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user"


def _systemd_quote(argument):
    return '"' + (argument.replace("\\", "\\\\").replace('"', '\\"')
                  .replace("%", "%%").replace("$", "$$")) + '"'


def _systemd_units(command):
    service = (
        "[Unit]\n"
        f"Description={APP} (arXiv digest)\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"WorkingDirectory={str(BASE_DIR).replace('%', '%%')}\n"
        f"ExecStart={' '.join(_systemd_quote(a) for a in command)}\n"
        "# Exit 75 means \"incomplete, try again later\": the next hourly\n"
        "# trigger does.\n"
        "SuccessExitStatus=75\n"
        "TimeoutStartSec=3h\n"
        "Nice=10\n")
    timer = (
        "[Unit]\n"
        f"Description=Trigger {APP} hourly and after login\n\n"
        "[Timer]\n"
        "OnStartupSec=5min\n"
        "OnCalendar=*-*-* *:00:00\n"
        "AccuracySec=1min\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n")
    return service, timer


def _windows_task_xml(command):
    def esc(text):
        return html.escape(text, quote=False)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{APP}: fetches new arXiv papers once per weekday.</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT1H</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT3H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{esc(command[0])}</Command>
      <Arguments>{esc(subprocess.list2cmdline(command[1:]))}</Arguments>
      <WorkingDirectory>{esc(str(BASE_DIR))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _launchd_plist_path():
    return (Path.home() / "Library" / "LaunchAgents" /
            f"{_LAUNCHD_LABEL}.plist")


def schedule_status():
    """True if this computer runs arXiver automatically."""
    if sys.platform == "win32":
        return _run_quiet(["schtasks", "/Query", "/TN", _WINDOWS_TASK])[0] == 0
    if sys.platform == "darwin":
        return _launchd_plist_path().exists()
    return _run_quiet(["systemctl", "--user", "is-enabled",
                       f"{_SYSTEMD_UNIT}.timer"])[0] == 0


def schedule_on():
    """(worked?, message)"""
    command = _scheduled_command()
    if sys.platform == "win32":
        fd, xml_path = tempfile.mkstemp(suffix=".xml")
        try:
            with os.fdopen(fd, "w", encoding="utf-16") as handle:
                handle.write(_windows_task_xml(command))
            code, output = _run_quiet(["schtasks", "/Create", "/TN",
                                       _WINDOWS_TASK, "/XML", xml_path,
                                       "/F"])
        finally:
            try:
                os.unlink(xml_path)
            except OSError:
                pass
    elif sys.platform == "darwin":
        plist = _launchd_plist_path()
        plist.parent.mkdir(parents=True, exist_ok=True)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(plist, "wb") as handle:
            plistlib.dump({
                "Label": _LAUNCHD_LABEL,
                "ProgramArguments": command,
                "WorkingDirectory": str(BASE_DIR),
                "StartCalendarInterval": {"Minute": 0},
                "RunAtLoad": True,
                "ProcessType": "Background",
                "StandardOutPath": str(DATA_DIR / "launchd.log"),
                "StandardErrorPath": str(DATA_DIR / "launchd.log"),
            }, handle)
        domain = f"gui/{os.getuid()}"
        _run_quiet(["launchctl", "bootout", f"{domain}/{_LAUNCHD_LABEL}"])
        code, output = _run_quiet(["launchctl", "bootstrap", domain,
                                   str(plist)])
        if code != 0:
            code, output = _run_quiet(["launchctl", "load", "-w",
                                       str(plist)])
    else:
        if not shutil.which("systemctl"):
            return False, (
                "This system has no systemd. Add this line to your crontab "
                "(crontab -e) instead:\n  0 * * * * "
                + " ".join(f"'{a}'" for a in command))
        folder = _systemd_dir()
        folder.mkdir(parents=True, exist_ok=True)
        service, timer = _systemd_units(command)
        (folder / f"{_SYSTEMD_UNIT}.service").write_text(service,
                                                         encoding="utf-8")
        (folder / f"{_SYSTEMD_UNIT}.timer").write_text(timer,
                                                       encoding="utf-8")
        _run_quiet(["systemctl", "--user", "daemon-reload"])
        code, output = _run_quiet(["systemctl", "--user", "enable", "--now",
                                   f"{_SYSTEMD_UNIT}.timer"])
    if code != 0:
        return False, f"Could not turn the schedule on: {output}"
    state = _load_state()
    state["schedule_folder"] = str(BASE_DIR)
    _atomic_json_write(STATE_PATH, state)
    return True, ("The schedule is on: arXiver checks every hour and "
                  "fetches once per weekday. If you move or rename this "
                  "folder, turn the schedule on again.")


def schedule_off():
    """(worked?, message)"""
    if sys.platform == "win32":
        code, output = _run_quiet(["schtasks", "/Delete", "/TN",
                                   _WINDOWS_TASK, "/F"])
    elif sys.platform == "darwin":
        plist = _launchd_plist_path()
        code, output = _run_quiet(
            ["launchctl", "bootout",
             f"gui/{os.getuid()}/{_LAUNCHD_LABEL}"])
        if code != 0:
            _run_quiet(["launchctl", "unload", "-w", str(plist)])
        try:
            plist.unlink()
        except FileNotFoundError:
            pass
        code = 0
    else:
        code, output = _run_quiet(["systemctl", "--user", "disable", "--now",
                                   f"{_SYSTEMD_UNIT}.timer"])
        for suffix in ("service", "timer"):
            try:
                (_systemd_dir() / f"{_SYSTEMD_UNIT}.{suffix}").unlink()
            except FileNotFoundError:
                pass
        _run_quiet(["systemctl", "--user", "daemon-reload"])
    if code != 0 and schedule_status():
        return False, f"Could not turn the schedule off: {output}"
    state = _load_state()
    if state.pop("schedule_folder", None) is not None:
        _atomic_json_write(STATE_PATH, state)
    return True, "The schedule is off: arXiver only runs when you start it."


def cmd_schedule(action):
    if action == "status":
        print("The schedule is on." if schedule_status()
              else "The schedule is off.")
        return EX_OK
    worked, message = schedule_on() if action == "on" else schedule_off()
    print(message)
    return EX_OK if worked else EX_FAILED


# --------------------------------------------------------------------------
# Menu
# --------------------------------------------------------------------------


def _open_in_editor(path):
    try:
        if sys.platform == "win32":
            subprocess.Popen(["notepad", str(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-t", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    except OSError as error:
        print(f"Could not open {path}: {error}")


# --------------------------------------------------------------------------
# The icon: on the desktop and among the computer's programs, it opens the
# list of weeks and digests in the browser
#
# What the icon starts is the page itself, not arXiver: nothing has to
# start up, and no window with text appears.  arXiver's menu, in a
# terminal window, is one step further: on Linux under the icon's right
# mouse button, on Windows and macOS as a second entry beside it,
# "arXiver settings".  (Those two give an icon no entry of its own under
# the right button, and Windows's "Run as administrator" would mean just
# that.)
# Both hold this folder's place, so they are made again after the folder
# has moved.
# --------------------------------------------------------------------------

SETTINGS_NAME = f"{APP} settings"
_SETTINGS_ABOUT = "Fetch now, or change what arXiver reads and when"


def _icon_file(ending):
    """arXiver's icon as a file of the kind ENDING, or None if this
    folder came without it."""
    path = ICON_DIR / f"{APP}.{ending}"
    return path if path.is_file() else None


def _desktop_dir():
    """The folder that the desktop shows, or None if there is none."""
    path = None
    try:
        if sys.platform == "win32":
            # Asked of Windows, because OneDrive often moves the folder.
            import winreg
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                    r"\User Shell Folders") as key:
                path = Path(os.path.expandvars(
                    winreg.QueryValueEx(key, "Desktop")[0]))
        elif sys.platform != "darwin":
            code, output = _run_quiet(["xdg-user-dir", "DESKTOP"])
            if code == 0 and output:
                path = Path(output)
    except (OSError, ImportError, ValueError):
        path = None
    # xdg-user-dir names the home folder where there is no desktop folder.
    if path is None or path == Path.home():
        path = Path.home() / "Desktop"
    return path if path.is_dir() else None


def _windows_shortcut(index, icon):
    """The text of a Windows shortcut (.url) that opens the page INDEX."""
    lines = ["[InternetShortcut]", f"URL={index.as_uri()}"]
    if icon:
        lines += [f"IconFile={icon}", "IconIndex=0"]
    return "\r\n".join(lines) + "\r\n"


def _launcher():
    """The file in this folder that starts arXiver's menu on this
    computer, or None if the folder came without it."""
    name = {"win32": f"{APP}.bat", "darwin": f"{APP}.command"}.get(
        sys.platform, f"{APP}.sh")
    path = BASE_DIR / name
    return path if path.is_file() else None


def _exec_argument(path):
    """PATH as one quoted argument of a desktop entry's Exec line."""
    # First as a quoted argument, then as a value of the file: each step
    # puts a backslash before the characters it gives a meaning to.
    argument = str(path)
    for char in '\\"`$':
        argument = argument.replace(char, "\\" + char)
    return '"' + argument.replace("\\", "\\\\").replace("%", "%%") + '"'


def _desktop_entry(index, icon, settings=None):
    """The text of a Linux desktop entry that opens the page INDEX.
    SETTINGS is the entry that starts arXiver's menu (see
    _settings_entry), if there is one: the icon then offers it under the
    right mouse button."""
    lines = ["[Desktop Entry]", "Type=Application", "Version=1.0",
             f"Name={APP}",
             "Comment=The digests of new arXiv papers, by week and by day",
             f"Exec=xdg-open {_exec_argument(index)}"]
    if icon:
        lines.append("Icon=" + str(icon).replace("\\", "\\\\"))
    lines += ["Terminal=false", "Categories=Science;"]
    if settings:
        # An entry of this kind cannot ask for a terminal itself, so it
        # starts the one that can.
        lines += ["Actions=settings;", "", "[Desktop Action settings]",
                  "Name=Settings, and fetch now",
                  f"Exec=gio launch {_exec_argument(settings)}"]
    return "\n".join(lines) + "\n"


def _settings_entry(launcher, icon):
    """The text of a Linux desktop entry that starts arXiver's menu, by
    LAUNCHER, in a terminal.  It is not shown among the programs: the
    icon's entry under the right mouse button starts it."""
    lines = ["[Desktop Entry]", "Type=Application", "Version=1.0",
             f"Name={SETTINGS_NAME}", f"Comment={_SETTINGS_ABOUT}",
             # Through sh: a desktop takes an entry whose program has a
             # "%" in its path for broken.
             f"Exec=sh {_exec_argument(launcher)}"]
    if icon:
        lines.append("Icon=" + str(icon).replace("\\", "\\\\"))
    lines += ["Terminal=true", "NoDisplay=true", "Categories=Science;"]
    return "\n".join(lines) + "\n"


def _mac_app(target, name=APP):
    """What a macOS application called NAME that opens TARGET (a page, or
    the file that starts arXiver's menu) consists of: (the program it
    runs, its Info.plist)."""
    quoted = "'" + str(target).replace("'", "'\\''") + "'"
    program = f"#!/bin/sh\nexec /usr/bin/open {quoted}\n"
    about = plistlib.dumps({
        "CFBundleName": name, "CFBundleDisplayName": name,
        "CFBundleIdentifier": "com.arxiver."
        + ("digests" if name == APP else "settings"),
        "CFBundleExecutable": APP, "CFBundleIconFile": APP,
        "CFBundlePackageType": "APPL", "CFBundleVersion": VERSION,
        "CFBundleShortVersionString": VERSION})
    return program, about


def _windows_link(link, target, icon):
    """Make the Windows shortcut LINK (.lnk) that starts TARGET in its
    own folder.  True if it is there afterwards.  Windows writes such a
    file itself; the names reach it as environment variables, so that no
    character in them needs guarding."""
    script = (
        "$s = (New-Object -ComObject WScript.Shell)"
        ".CreateShortcut($env:ARXIVER_LINK);"
        "$s.TargetPath = $env:ARXIVER_TARGET;"
        "$s.WorkingDirectory = $env:ARXIVER_FOLDER;"
        "$s.Description = $env:ARXIVER_ABOUT;"
        "if ($env:ARXIVER_ICON) { $s.IconLocation = $env:ARXIVER_ICON };"
        "$s.Save()")
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             script],
            env={**os.environ, "ARXIVER_LINK": str(link),
                 "ARXIVER_TARGET": str(target),
                 "ARXIVER_FOLDER": str(Path(target).parent),
                 "ARXIVER_ABOUT": _SETTINGS_ABOUT,
                 "ARXIVER_ICON": f"{icon},0" if icon else ""},
            timeout=60, check=False, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000)  # CREATE_NO_WINDOW
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return Path(link).is_file()


def _make_icon_windows(index):
    text = _windows_shortcut(index, _icon_file("ico"))
    try:  # the encoding Windows reads such a file in
        data = text.encode("mbcs", "replace")
    except LookupError:
        data = text.encode("utf-8")
    programs = None
    if os.environ.get("APPDATA"):
        programs = (Path(os.environ["APPDATA"]) / "Microsoft" / "Windows"
                    / "Start Menu" / "Programs")
    made = []
    for folder in (_desktop_dir(), programs):
        if folder and folder.is_dir():
            path = folder / f"{APP}.url"
            path.write_bytes(data)
            made.append(path)
    if programs and programs.is_dir() and _launcher():
        link = programs / f"{SETTINGS_NAME}.lnk"
        if _windows_link(link, _launcher(), _icon_file("ico")):
            made.append(link)
    return made


def _write_mac_app(app, program, about):
    (app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
    (app / "Contents" / "Resources").mkdir(parents=True, exist_ok=True)
    (app / "Contents" / "Info.plist").write_bytes(about)
    script = app / "Contents" / "MacOS" / APP
    script.write_text(program, encoding="utf-8")
    script.chmod(0o755)
    if _icon_file("icns"):
        shutil.copyfile(_icon_file("icns"),
                        app / "Contents" / "Resources" / f"{APP}.icns")
    os.utime(app)  # so that the Finder looks at it again
    return app


def _make_icon_mac(index):
    folder = Path.home() / "Applications"
    app = _write_mac_app(folder / f"{APP}.app", *_mac_app(index))
    made = [app]
    desktop = _desktop_dir()
    if desktop:
        link = desktop / APP
        if link.is_symlink():
            link.unlink()
        if not link.exists():
            link.symlink_to(app)
            made.append(link)
    if _launcher():
        # A file of this kind opens in the Terminal.
        made.append(_write_mac_app(
            folder / f"{SETTINGS_NAME}.app",
            *_mac_app(_launcher(), SETTINGS_NAME)))
    return made


# GNOME's desktop keeps what it first read of an entry for as long as the
# name, the command, the note and the icon stay the same: a right-button
# menu that is new or changed never reaches it (stale_app_remove_func in
# its shell-app-system.c).  An entry that is gone it does drop, some
# 5 seconds after.
GNOME_FORGETS_AFTER = 8  # seconds


def _replace_entry(entry, text):
    """Write a program's entry so that GNOME's desktop reads it afresh: an
    earlier, different one is taken away first, and the new one written
    once the desktop has dropped it."""
    try:
        earlier = entry.read_text(encoding="utf-8")
    except (OSError, ValueError):
        earlier = None
    if (earlier not in (None, text)
            and "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "")):
        entry.unlink()
        print("Replacing the earlier icon: a few seconds ...", flush=True)
        time.sleep(GNOME_FORGETS_AFTER)
    entry.write_text(text, encoding="utf-8")


def _make_icon_linux(index):
    data_home = Path(os.environ.get("XDG_DATA_HOME")
                     or Path.home() / ".local" / "share")
    folder = data_home / "applications"
    folder.mkdir(parents=True, exist_ok=True)
    icon = _icon_file("svg")
    settings = None
    if _launcher():
        settings = folder / "arxiver-settings.desktop"
        settings.write_text(_settings_entry(_launcher(), icon),
                            encoding="utf-8")
    text = _desktop_entry(index, icon, settings)
    entry = folder / "arxiver.desktop"
    _replace_entry(entry, text)
    made = [entry]
    desktop = _desktop_dir()
    if desktop:
        path = desktop / f"{APP}.desktop"
        path.write_text(text, encoding="utf-8")
        # A desktop only starts what is marked as a program and trusted.
        path.chmod(0o755)
        _run_quiet(["gio", "set", str(path), "metadata::trusted", "true"])
        made.append(path)
    if settings:
        made.append(settings)
    return made


def make_icon(cfg):
    """Put arXiver's icon among the computer's programs and on the
    desktop.  Returns (it worked, what to tell the user)."""
    index = SUMMARY_DIR / "index.html"
    try:
        if not index.is_file():  # no digest yet: a list that says so
            SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
            apply_theme(cfg, index=False)
            write_lists(cfg)
        index = index.resolve()
        if sys.platform == "win32":
            made = _make_icon_windows(index)
        elif sys.platform == "darwin":
            made = _make_icon_mac(index)
        else:
            made = _make_icon_linux(index)
    except (OSError, ValueError) as error:
        return False, f"Could not make the icon: {error}"
    if not made:
        return False, ("Could not make the icon: found neither a desktop "
                       "folder nor a place for programs.")
    words = "It opens the list of your weeks and digests in your browser."
    if any("settings" in path.name for path in made):
        words += (f' For this menu, open "{SETTINGS_NAME}" beside it among '
                  "your programs."
                  if sys.platform in ("win32", "darwin") else
                  " For this menu, find arXiver in the list of your "
                  "applications, click it there with the right mouse button "
                  'and choose "Settings, and fetch now".')
    words += (" If you move or rename this folder, make the icon again. To "
              "be rid of it, delete it like any other file.")
    return True, (f"{APP}'s icon is made:\n"
                  + "".join(f"  {path}\n" for path in made)
                  + textwrap.fill(words, 76))


def menu():
    while True:
        # Settings are read afresh each time, so edits take effect at once.
        try:
            cfg = load_config()
            problem = None
        except ConfigError as error:
            cfg, problem = None, str(error)
        state = _load_state()
        last_success = _parse_utc(state.get("last_success"))
        # A new folder: ask once which service to use and what to read,
        # before anything else.  A folder that has fetched before made its choice long ago.
        if cfg and not last_success and not state.get("setup_done"):
            cfg = first_setup(cfg)
            if cfg is None:
                return EX_OK  # a question was closed, not answered
            state = _load_state()
        if cfg:
            apply_theme(cfg)  # after an edit of [digest] theme by hand
        scheduled = schedule_status()
        print()
        print(f"{APP}  ({BASE_DIR})")
        print("-" * 60)
        if problem:
            print(f"  Problem with the settings: {problem}")
        print("  Last successful fetch: " +
              (f"{last_success:%Y-%m-%d %H:%M} UTC ({_ago(last_success)})"
               if last_success else "never"))
        who = cfg.provider_label if cfg else "API"
        if cfg:
            print(f"  AI model:              {cfg.model} ({who})")
        if cfg and cfg.needs_key:
            print(f"  {who + ' API key:':<23}" +
                  ("stored" if get_api_key(cfg) else "not entered yet"))
        elif cfg:
            print("  Claude Code sign-in:   " + {
                "ok": "signed in", "signed_out": "not signed in",
                "missing": "Claude Code not found",
                "unknown": "could not check"}[check_claude_code(cfg)])
        print("  Automatic daily fetch: " + ("on" if scheduled else "off"))
        moved = state.get("schedule_folder")
        if scheduled and moved and moved != str(BASE_DIR):
            print("  Note: this folder has moved since the schedule was "
                  "turned on.\n  Turn it off and on again to repair it.")
        print()
        print("  Enter  Fetch new papers now")
        if cfg and cfg.week_page:
            print("  w      Open the latest week: its papers "
                  "together on one page")
        if cfg and not cfg.needs_key:
            print("  k      Check the Claude Code sign-in")
        else:
            print(f"  k      Enter or change the {who} API key")
        print("  p      Choose between Claude sign-in, Claude API key "
              "and OpenAI API key")
        print("  t      Change the authors, topics and arXiv categories")
        print(f"  s      Turn the automatic daily fetch "
              f"{'off' if scheduled else 'on'}")
        print("  a      Appearance: choose the colours of the digests")
        print("  c      Open the settings file (config.toml)")
        print("  d      Open the list of weeks and digests")
        print("  i      Icon: put arXiver on your desktop and among your "
              "programs")
        print("  q      Quit")
        try:
            choice = input("> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return EX_OK
        if choice in ("q", "quit", "exit"):
            return EX_OK
        if choice == "c":
            _open_in_editor(CONFIG_PATH)
        elif choice == "d":
            index = SUMMARY_DIR / "index.html"
            if index.exists():
                _open_path(index)
            else:
                print("There are no digests yet.")
        elif cfg is None:
            print("Fix the settings first (press c to open them).")
        elif choice == "":
            return cmd_run(cfg, argparse.Namespace(
                scheduled=False, dry_run=False, since=None, no_delay=True))
        elif choice == "k":
            setup_key(cfg)
        elif choice == "p":
            choose_provider(cfg)
        elif choice == "t":
            ask_what_to_read(cfg)
        elif choice == "s":
            print((schedule_off() if scheduled else schedule_on())[1])
        elif choice == "a":
            ask_theme(cfg)
        elif choice == "w":
            open_week(cfg)
        elif choice == "i":
            print(make_icon(cfg)[1])
        else:
            print("Press Enter, or type one of the letters above.")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def open_week(cfg):
    """Open the page of the latest week that has a digest, after making
    the weeks' pages that are missing."""
    if not cfg.week_page:
        print("The weeks' pages are switched off: see [week] page and "
              "[digest] format in config.toml.")
        return EX_FAILED
    path = write_lists(cfg) if SUMMARY_DIR.is_dir() else None
    if path is None:
        print("There are no digests yet.")
        return EX_FAILED
    _open_path(path)
    return EX_OK


def _date_argument(text):
    return datetime.datetime.strptime(text, "%Y-%m-%d").replace(
        tzinfo=timezone.utc)


def main(argv=None):
    _prepare_streams()
    parser = argparse.ArgumentParser(
        prog="arxiver.py", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command")
    run_parser = commands.add_parser(
        "run", help="fetch whatever is new since the last run")
    run_parser.add_argument(
        "--scheduled", action="store_true",
        help="for the system scheduler: do nothing unless a weekday slot "
        "has passed since the last successful run")
    run_parser.add_argument(
        "--dry-run", action="store_true",
        help="fetch and count only: no AI calls, nothing written")
    run_parser.add_argument(
        "--since", type=_date_argument, metavar="YYYY-MM-DD",
        help="report everything submitted since this date (UTC)")
    run_parser.add_argument("--no-delay", action="store_true",
                            help=argparse.SUPPRESS)
    commands.add_parser("setup", help="enter or change the API key")
    commands.add_parser(
        "week", help="open the page with the latest week's papers together")
    commands.add_parser(
        "icon", help="put arXiver's icon on the desktop and among the "
        "computer's programs")
    schedule_parser = commands.add_parser(
        "schedule", help="turn the automatic daily fetch on or off")
    schedule_parser.add_argument("action", choices=("on", "off", "status"))
    args = parser.parse_args(argv)

    _use_system_certificates()
    command = args.command
    if command is None:
        if _interactive():
            return menu()
        command = "run"
        args = argparse.Namespace(scheduled=False, dry_run=False, since=None,
                                  no_delay=True)
    if command == "schedule":
        return cmd_schedule(args.action)
    try:
        cfg = load_config()
    except ConfigError as error:
        print(f"Problem with the settings: {error}")
        if command == "run" and args.scheduled:
            _open_log()
            log(f"Problem with the settings: {error}")
            _close_log()
        return EX_CONFIG
    if command == "setup":
        return EX_OK if setup_key(cfg) else EX_FAILED
    if command == "week":
        return open_week(cfg)
    if command == "icon":
        worked, message = make_icon(cfg)
        print(message)
        return EX_OK if worked else EX_FAILED
    return cmd_run(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
