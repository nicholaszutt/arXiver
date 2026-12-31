"""Tests for the parts of arXiver that need no network.

Run from the arXiver folder:  python3 -m unittest discover -s tests
"""

import datetime
import email.message
import io
import json
import os
import re
import sys
import threading
import tomllib
import unittest
import urllib.error
from datetime import timezone
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import arxiver  # noqa: E402


def utc(*parts):
    return datetime.datetime(*parts, tzinfo=timezone.utc)


# The tests work on a settings file of their own, so that they do not
# depend on the topics arXiver happens to ship with.
EXAMPLE = Path(__file__).parent / "example_config.toml"
SHIPPED = Path(arxiver.__file__).parent / "config.toml"


def shipped_config():
    return arxiver.load_config(EXAMPLE)


ATOM = b"""<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom"
      xmlns="http://www.w3.org/2005/Atom">
  <opensearch:totalResults>194681</opensearch:totalResults>
  <entry>
    <id>http://arxiv.org/abs/2612.41438v1</id>
    <title>Quantum optics with native
      excitations of a quantum magnet</title>
    <updated>2026-12-25T10:00:00Z</updated>
    <summary>Controlled quantum   excitations offer a way.</summary>
    <published>2026-12-24T18:58:18Z</published>
    <author><name>Evgeny Pyshkin</name></author>
    <author><name>Leonid Levitov</name></author>
  </entry>
</feed>"""

ATOM_ERROR = b"""<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/api/errors#incorrect_id_format</id>
    <title>Error</title>
    <summary>incorrect id format</summary>
  </entry>
</feed>"""

RSS = b"""<?xml version='1.0' encoding='UTF-8'?>
<rss xmlns:arxiv="http://arxiv.org/schemas/atom"
     xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">
  <channel>
    <title>quant-ph updates on arXiv.org</title>
    <item>
      <title>A qudit gate</title>
      <link>https://arxiv.org/abs/2611.00144</link>
      <description>arXiv:2611.00144v1 Announce Type: new
Abstract: We show a gate.</description>
      <guid isPermaLink="false">oai:arXiv.org:2611.00144v1</guid>
      <arxiv:announce_type>new</arxiv:announce_type>
      <dc:creator>Ada Lovelace, Chris Monroe</dc:creator>
      <pubDate>Tue, 03 Nov 2026 00:00:00 -0500</pubDate>
    </item>
    <item>
      <title>An older paper, revised</title>
      <guid isPermaLink="false">oai:arXiv.org:2501.00001v3</guid>
      <arxiv:announce_type>replace</arxiv:announce_type>
      <dc:creator>Someone Else</dc:creator>
    </item>
    <item>
      <title>A cross-listed paper</title>
      <guid isPermaLink="false">oai:arXiv.org:2611.00150v1</guid>
      <arxiv:announce_type>cross</arxiv:announce_type>
      <dc:creator>Grace Hopper</dc:creator>
    </item>
  </channel>
</rss>"""

LISTING = """<h3>Showing new listings for Friday, 25 December 2026</h3>
<dl id='articles'>
<h3>New submissions (showing 1 of 1 entries)</h3>
<dt><a name='item1'>[1]</a>
  <a href ="/abs/2612.40001" title="Abstract" id="2612.40001">arXiv:2612.40001</a>
</dt>
<dd><div class='meta'>
 <div class='list-title mathjax'><span class='descriptor'>Title:</span>
   Ions &amp; qudits
 </div>
 <div class='list-authors'><a href="/search/?q=A">Ada Lovelace</a>, <a href="/search/?q=B">Bob B&ouml;hm</a></div>
 <p class='mathjax'>An abstract with <i>markup</i>.</p>
</div></dd>
</dl>
<dl>
<h3>Replacement submissions (showing 1 of 1 entries)</h3>
<dt><a href ="/abs/2501.00001" title="Abstract">arXiv:2501.00001</a></dt>
<dd><div class='meta'>
 <div class='list-title mathjax'><span class='descriptor'>Title:</span> Old</div>
</div></dd>
</dl>"""


class Parsers(unittest.TestCase):
    def test_atom(self):
        total, papers = arxiver._parse_atom(ATOM)
        self.assertEqual(total, 194681)
        self.assertEqual(len(papers), 1)
        paper = papers[0]
        self.assertEqual(paper["arxiv_id"], "2612.41438v1")
        self.assertEqual(paper["url"], "https://arxiv.org/abs/2612.41438v1")
        self.assertEqual(paper["title"], "Quantum optics with native "
                         "excitations of a quantum magnet")
        self.assertEqual(paper["authors"],
                         ["Evgeny Pyshkin", "Leonid Levitov"])
        self.assertEqual(paper["date"], utc(2026, 12, 24, 18, 58, 18))
        self.assertEqual(paper["abstract"],
                         "Controlled quantum excitations offer a way.")

    def test_atom_error_entry_is_transient(self):
        with self.assertRaises(arxiver._TransientArxivError):
            arxiver._parse_atom(ATOM_ERROR)

    def test_garbage_is_transient(self):
        for parse in (arxiver._parse_atom, arxiver._parse_rss):
            with self.assertRaises(arxiver._TransientArxivError):
                parse(b"<html><body>Rate exceeded.</body>")
            with self.assertRaises(arxiver._TransientArxivError):
                parse(b"<html><body>Rate exceeded.</body></html>")

    def test_rss_drops_replacements(self):
        papers = arxiver._parse_rss(RSS)
        self.assertEqual([p["arxiv_id"] for p in papers],
                         ["2611.00144v1", "2611.00150v1"])
        self.assertEqual(papers[0]["authors"],
                         ["Ada Lovelace", "Chris Monroe"])
        self.assertEqual(papers[0]["abstract"], "We show a gate.")
        self.assertEqual(papers[0]["date"], utc(2026, 11, 3, 5))

    def test_listing(self):
        day, papers = arxiver._parse_listing(LISTING)
        self.assertEqual(day, utc(2026, 12, 25))
        self.assertEqual(len(papers), 1)
        self.assertEqual(papers[0]["arxiv_id"], "2612.40001")
        self.assertEqual(papers[0]["title"], "Ions & qudits")
        self.assertEqual(papers[0]["authors"], ["Ada Lovelace", "Bob Böhm"])
        self.assertEqual(papers[0]["abstract"], "An abstract with markup .")

    def test_paper_key(self):
        self.assertEqual(arxiver._paper_key("oai:arXiv.org:2611.00144v12"),
                         "2611.00144")
        self.assertEqual(
            arxiver._paper_key("http://arxiv.org/abs/quant-ph/0601001v2"),
            "quant-ph/0601001")


class Schedule(unittest.TestCase):
    def test_latest_slot_is_utc_weekday(self):
        # Saturday 26 Dec 2026 -> Friday's slot.
        self.assertEqual(arxiver.latest_slot(utc(2026, 12, 26, 22), 6),
                         utc(2026, 12, 25, 6))
        # Monday before the slot -> the Friday before.
        self.assertEqual(arxiver.latest_slot(utc(2026, 12, 28, 5, 59), 6),
                         utc(2026, 12, 25, 6))
        self.assertEqual(arxiver.latest_slot(utc(2026, 12, 28, 6), 6),
                         utc(2026, 12, 28, 6))

    def test_is_due(self):
        cfg = shipped_config()
        now = utc(2026, 12, 28, 9)  # Monday
        self.assertTrue(arxiver.is_due({}, cfg, now))
        self.assertTrue(arxiver.is_due(
            {"last_success": "2026-12-25T07:00:00+00:00"}, cfg, now))
        self.assertFalse(arxiver.is_due(
            {"last_success": "2026-12-28T06:30:00+00:00"}, cfg, now))

    def test_announcement_between(self):
        # Friday 14:00 to Sunday: nothing is announced at the weekend.
        self.assertFalse(arxiver.announcement_between(
            utc(2026, 12, 25, 14), utc(2026, 12, 27, 20)))
        # ...but Monday 01:00 UTC (Sunday evening US/Eastern) is.
        self.assertTrue(arxiver.announcement_between(
            utc(2026, 12, 25, 14), utc(2026, 12, 28, 3)))
        # Within the hour of margin: not yet.
        self.assertFalse(arxiver.announcement_between(
            utc(2026, 12, 25, 14), utc(2026, 12, 28, 1, 30)))


class Classification(unittest.TestCase):
    NAMES = ["TRAPPED-ION QUDITS", "TRAPPED-IONS", "OTHER QUDITS",
             "OTHER PLATFORMS", "UNRELATED"]

    def test_category_of(self):
        cases = {
            "TRAPPED-IONS\nThis paper discusses...": "TRAPPED-IONS",
            "Trapped-Ion Qudits\nThis paper...": "TRAPPED-ION QUDITS",
            "**OTHER PLATFORMS**\nThis paper...": "OTHER PLATFORMS",
            "\n2. TRAPPED-IONS\nThis paper...": "TRAPPED-IONS",
            "Category: UNRELATED.\nThis paper...": "UNRELATED",
            "I cannot tell.": None,
        }
        for answer, expected in cases.items():
            self.assertEqual(arxiver.category_of(answer, self.NAMES),
                             expected, answer)

    def test_prompt_follows_the_settings(self):
        cfg = shipped_config()
        prompt = cfg.system_prompt
        self.assertIn("You classify new arXiv papers for a researcher who "
                      "builds trapped-ion", prompt)
        self.assertIn("1. TRAPPED-ION QUDITS: trapped ions AND qudits",
                      prompt)
        self.assertIn("5. UNRELATED: everything else", prompt)
        self.assertIn("Strict tests:", prompt)
        self.assertIn('Line 2: "Score: " and a whole number', prompt)
        self.assertTrue(prompt.rstrip().endswith('"This paper discusses".'))

    def test_score(self):
        cases = {
            "TRAPPED-IONS\nScore: 8\nThis paper discusses gates.": 8,
            "TRAPPED-IONS\n**Score:** 10/10\nThis paper...": 10,
            "TRAPPED-IONS\nLine 2: Score: 3\nThis paper...": 3,
            "TRAPPED-IONS\n7\nThis paper...": 7,
            "TRAPPED-IONS\nScore: 0\nThis paper...": None,
            "TRAPPED-IONS\nScore: 11\nThis paper...": None,
            # A number in the summary, or on the category line, is no score.
            "TRAPPED-IONS\nThis paper discusses 5 gates.": None,
            "9\nThis paper discusses gates.": None,
            None: None,
        }
        for answer, expected in cases.items():
            self.assertEqual(arxiver.score_of(answer), expected, answer)
        paper = {"analysis": "UNRELATED\nScore: 2\nThis paper discusses\n"
                             "stars."}
        self.assertEqual(arxiver._analysis_body(paper),
                         "This paper discusses stars.")

    def test_author_matching(self):
        match = arxiver._author_matches
        self.assertTrue(match("C. Monroe", "Christopher Monroe"))
        self.assertTrue(match("Clemens M. Löschnauer", "C. M. Loschnauer"))
        self.assertFalse(match("C. Monroe", "Marilyn Monroe"))
        self.assertFalse(match("R. Islam", "Rajibul Islamov"))
        # Full first names have to agree, not just start alike.
        self.assertTrue(match("Chris Monroe", "Christopher Monroe"))
        self.assertTrue(match("Chris Monroe", "C. Monroe"))
        self.assertTrue(match("Jungsang Kim", "J. Kim"))
        self.assertFalse(match("Jungsang Kim", "Jaewan Kim"))
        self.assertFalse(match("Chris Monroe", "Charles Monroe"))

    def test_names_asked_of_arxiv(self):
        form = arxiver._initials_form
        self.assertEqual(form("Chris Monroe"), "C. Monroe")
        self.assertEqual(form("Clemens M. Löschnauer"), "C. M. Löschnauer")
        self.assertEqual(form("T. H. Taminiau"), "T. H. Taminiau")
        self.assertEqual(form("Jan van der Meer"), "J. van der Meer")
        self.assertEqual(form("Madonna"), "Madonna")
        raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["watched_authors"]["names"] = ["Chris Monroe", "c. monroe",
                                           "R. Blatt", "Crystal Senko",
                                           "=Xiaoyang Shi"]
        cfg = arxiver.Config(raw)
        self.assertEqual(
            arxiver._author_search_names(cfg),
            ["Chris Monroe", "C. Monroe", "R. Blatt", "Crystal Senko",
             "C. Senko", "Xiaoyang Shi"])
        # "=Name": only as written, and shown without the mark.
        match = arxiver._author_matches
        self.assertTrue(match("=Xiaoyang Shi", "Xiaoyang Shi"))
        self.assertFalse(match("=Xiaoyang Shi", "X. Shi"))
        self.assertEqual(arxiver._matching_author(
            cfg, {"authors": ["A. Other", "Xiaoyang Shi"]}), "Xiaoyang Shi")
        self.assertIsNone(arxiver._matching_author(
            cfg, {"authors": ["X. Shi"]}))


class Settings(unittest.TestCase):
    def raw(self):
        path = EXAMPLE
        return tomllib.loads(path.read_text(encoding="utf-8"))

    def test_shipped_config_loads(self):
        cfg = shipped_config()
        self.assertEqual(cfg.arxiv_categories, ["quant-ph"])
        self.assertEqual(len(cfg.categories), 5)
        cfg = arxiver.load_config(SHIPPED)
        self.assertEqual(cfg.arxiv_categories, ["quant-ph"])
        self.assertEqual([c["heading"] for c in cfg.categories],
                         ["Trap design", "Two-qubit gates in trapped ions",
                          "Scaling-related results", "Other papers"])
        self.assertEqual(cfg.watched_authors,
                         ["Chris Monroe", "Jungsang Kim", "Crystal Senko"])
        self.assertEqual(cfg.format, "html")
        self.assertEqual(cfg.provider, "claude_code")
        self.assertEqual(cfg.format, "html")
        self.assertEqual(cfg.max_catchup_days, 30)
        self.assertNotIn("contact", cfg.user_agent)

    def test_mistakes_are_explained(self):
        def broken(change):
            raw = self.raw()
            change(raw)
            with self.assertRaises(arxiver.ConfigError) as caught:
                arxiver.Config(raw)
            return str(caught.exception)

        self.assertIn("categories", broken(
            lambda raw: raw["arxiv"].update(categories=["Quantum Physics"])))
        self.assertIn("whole number", broken(
            lambda raw: raw["fetch"].update(max_catchup_days="14")))
        self.assertIn("between", broken(
            lambda raw: raw["schedule"].update(hour_utc=24)))
        self.assertIn("used twice", broken(
            lambda raw: raw["category"].append(
                {"name": "unrelated", "rule": "again"})))
        self.assertIn("at least one", broken(
            lambda raw: raw.pop("category")))
        self.assertIn("format", broken(
            lambda raw: raw["digest"].update(format="pdf")))
        self.assertIn('"pink"', broken(
            lambda raw: raw["digest"].update(theme="purple")))
        self.assertIn("provider", broken(
            lambda raw: raw["ai"].update(provider="claude")))
        self.assertIn("effort", broken(
            lambda raw: raw["anthropic"].update(effort="lots")))
        self.assertIn("[anthropic] model", broken(
            lambda raw: raw["anthropic"].update(model=" ")))
        self.assertIn("[claude_code] effort", broken(
            lambda raw: raw["claude_code"].update(effort="lots")))

    def test_theme(self):
        raw = self.raw()
        # Both settings files show the setting, for the menu to rewrite.
        self.assertEqual(raw["digest"]["theme"], "auto")
        shipped = tomllib.loads(SHIPPED.read_text(encoding="utf-8"))
        self.assertEqual(shipped["digest"]["theme"], "auto")
        self.assertEqual(arxiver.Config(raw).theme, "auto")
        raw["digest"]["theme"] = " Pink "
        self.assertEqual(arxiver.Config(raw).theme, "pink")
        # A settings file from before there were themes.
        del raw["digest"]["theme"]
        self.assertEqual(arxiver.Config(raw).theme, "auto")

    def test_changing_the_rules_changes_the_cache_key(self):
        raw = self.raw()
        before = arxiver.Config(raw).prompt_hash
        raw["category"][0]["rule"] += " And neutral atoms."
        self.assertNotEqual(before, arxiver.Config(raw).prompt_hash)

    def test_bom_from_notepad_is_accepted(self):
        import tempfile
        text = (EXAMPLE).read_text(
            encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text(text, encoding="utf-8-sig")
            self.assertEqual(arxiver.load_config(path).format, "html")


def config_for(provider, **anthropic):
    path = EXAMPLE
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    raw["ai"]["provider"] = provider
    raw["anthropic"].update(anthropic)
    return arxiver.Config(raw)


class FakeService:
    """Stands in for urlopen: records each request and plays back the
    queued answers (a dict is a JSON body, a number an HTTP error)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request, timeout=None):
        body = json.loads(request.data) if request.data else None
        headers = {k.lower(): v for k, v in request.header_items()}
        self.requests.append((request.full_url, headers, body))
        answer = self.answers.pop(0)
        if isinstance(answer, int):
            detail = {"type": "error", "error": {
                "type": "invalid_request_error", "message": "no"}}
            raise urllib.error.HTTPError(
                request.full_url, answer, "refused", email.message.Message(),
                io.BytesIO(json.dumps(detail).encode()))
        return io.BytesIO(json.dumps(answer).encode())


PAPER = {"arxiv_id": "2612.00001v1", "title": "A title",
         "abstract": "An abstract."}
CLAUDE_SAYS = {"stop_reason": "end_turn", "content": [
    {"type": "thinking", "thinking": ""},
    {"type": "text", "text": "TRAPPED-IONS\nA one-line summary."}]}


class Providers(unittest.TestCase):
    def setUp(self):
        arxiver._fallbacks_refused.clear()
        for name in ("log",):
            patch = mock.patch.object(arxiver, name, lambda *a, **k: None)
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, cfg, *answers):
        service = FakeService(*answers)
        with mock.patch.object(arxiver, "urlopen", service):
            try:
                result = arxiver.classify_paper(
                    cfg, "the-key", PAPER, threading.Event())
            except arxiver.FatalAIError as error:
                result = error
        return result, service.requests

    def test_each_provider_has_its_own_settings(self):
        openai, claude = config_for("openai"), config_for("anthropic")
        self.assertEqual((openai.model, openai.provider_label),
                         ("gpt-6-luna", "OpenAI"))
        self.assertEqual((claude.model, claude.provider_label),
                         ("claude-opus-5-6", "Anthropic"))
        self.assertTrue(claude.base_url.startswith("https://api.anthropic"))
        self.assertNotEqual(openai.prompt_hash, claude.prompt_hash)
        self.assertNotEqual(
            claude.prompt_hash,
            config_for("anthropic", model="claude-haiku-5-5").prompt_hash)

    def test_openai_request(self):
        answer = {"choices": [{"message": {"content": "UNRELATED\nNo."}}]}
        result, [(url, headers, body)] = self.ask(config_for("openai"), answer)
        self.assertEqual(result, "UNRELATED\nNo.")
        self.assertTrue(url.endswith("/v1/chat/completions"))
        self.assertEqual(headers["authorization"], "Bearer the-key")
        self.assertNotIn("x-api-key", headers)
        self.assertEqual(body["messages"][0]["role"], "system")

    def test_anthropic_request(self):
        cfg = config_for("anthropic")
        result, [(url, headers, body)] = self.ask(cfg, CLAUDE_SAYS)
        self.assertEqual(result, "TRAPPED-IONS\nA one-line summary.")
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(headers["x-api-key"], "the-key")
        self.assertNotIn("authorization", headers)
        self.assertEqual(headers["anthropic-version"], "2026-10-21")
        self.assertIn("fallback", headers["anthropic-beta"])
        self.assertEqual(body["model"], "claude-opus-5-6")
        self.assertEqual(body["system"][0]["text"], cfg.system_prompt)
        self.assertEqual(body["messages"][0]["role"], "user")
        self.assertIn("An abstract.", body["messages"][0]["content"])
        self.assertEqual(body["output_config"], {"effort": "low"})
        self.assertEqual(body["fallbacks"], "default")
        self.assertGreaterEqual(body["max_tokens"], 1024)
        for removed in ("temperature", "top_p", "top_k", "thinking"):
            self.assertNotIn(removed, body)

    def test_anthropic_settings_reach_the_request(self):
        cfg = config_for("anthropic", model="claude-haiku-5-5", effort="")
        _, [(_, headers, body)] = self.ask(cfg, CLAUDE_SAYS)
        self.assertEqual(body["model"], "claude-haiku-5-5")
        self.assertNotIn("output_config", body)
        self.assertNotIn("fallbacks", body)       # not offered for Haiku
        self.assertNotIn("anthropic-beta", headers)

    def test_no_answer_from_claude_is_not_an_answer(self):
        cfg = config_for("anthropic")
        declined = {"stop_reason": "refusal", "content": [],
                    "stop_details": {"category": "cyber"}}
        cut_off = {"stop_reason": "max_tokens",
                   "content": [{"type": "text", "text": "TRAPPED"}]}
        for answer in (declined, cut_off):
            result, requests = self.ask(cfg, answer)
            self.assertIsNone(result)
            self.assertEqual(len(requests), 1)    # and it is not retried

    def test_fallbacks_are_dropped_if_the_account_cannot_use_them(self):
        cfg = config_for("anthropic")
        result, requests = self.ask(cfg, 400, CLAUDE_SAYS)
        self.assertEqual(result, "TRAPPED-IONS\nA one-line summary.")
        self.assertIn("fallbacks", requests[0][2])
        self.assertNotIn("fallbacks", requests[1][2])
        self.assertNotIn("anthropic-beta", requests[1][1])
        _, [(_, _, body)] = self.ask(cfg, CLAUDE_SAYS)   # and stay off
        self.assertNotIn("fallbacks", body)

    def test_errors_that_no_retry_can_fix_stop_the_run(self):
        cfg = config_for("anthropic", model="claude-haiku-5-5")
        for status, words in ((401, "rejected the API key"),
                              (404, "does not know the model"),
                              (402, "out of credit"),
                              (400, "did not accept the request")):
            result, requests = self.ask(cfg, status)
            self.assertIsInstance(result, arxiver.FatalAIError, status)
            self.assertIn(words, str(result))
            self.assertIn("Anthropic", str(result))
            self.assertEqual(len(requests), 1)

    def test_each_provider_has_its_own_key(self):
        keys = {"OPENAI_API_KEY": "for-openai",
                "ANTHROPIC_API_KEY": "for-anthropic"}
        with mock.patch.dict(os.environ, keys):
            self.assertEqual(arxiver.get_api_key(config_for("openai")),
                             "for-openai")
            self.assertEqual(arxiver.get_api_key(config_for("anthropic")),
                             "for-anthropic")
        users = {p["keyring_user"] for p in arxiver.PROVIDERS.values()}
        self.assertEqual(len(users), len(arxiver.PROVIDERS))


def claude_code_config(**settings):
    path = EXAMPLE
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    raw["ai"]["provider"] = settings.pop("provider", "claude_code")
    raw["claude_code"].update(settings)
    return arxiver.Config(raw)


def result(text="", **fields):
    """What `claude -p --output-format json` prints."""
    return json.dumps({"type": "result", "is_error": False, "result": text,
                       "stop_reason": "end_turn", "api_error_status": None,
                       **fields})


SIGNED_OUT = ("Failed to authenticate: this login reached its time limit "
              "and cannot be renewed. Run `claude auth login` to sign in "
              "again")


class ClaudeCode(unittest.TestCase):
    """The provider that has no key: arXiver runs the claude command."""

    def setUp(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        for name, value in (("log", lambda *a, **k: None),
                            ("DATA_DIR", self.data)):
            patch = mock.patch.object(arxiver, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, cfg, *outputs):
        """Classify PAPER with the claude command replaced by OUTPUTS;
        the answer (or the fatal error) and the calls that were made."""
        calls, queue = [], list(outputs)

        def run_claude(cfg, arguments, text=None, timeout=None):
            calls.append((arguments, text))
            return 0, queue.pop(0)

        stop = mock.Mock()
        stop.is_set.return_value = False
        with mock.patch.object(arxiver, "_run_claude", run_claude):
            try:
                answer = arxiver.classify_paper(cfg, None, PAPER, stop)
            except arxiver.FatalAIError as error:
                answer = error
        return answer, calls

    def test_settings(self):
        cfg = claude_code_config(model="claude-haiku-5-5")
        self.assertEqual((cfg.model, cfg.provider_label, cfg.effort),
                         ("claude-haiku-5-5", "Claude Code", "low"))
        self.assertFalse(cfg.needs_key)
        self.assertTrue(config_for("anthropic").needs_key)
        # Written with a hyphen, as the program itself is.
        self.assertEqual(claude_code_config(provider="Claude-Code").provider,
                         "claude_code")
        # Same model and rules, different route: classified afresh.
        self.assertNotEqual(claude_code_config().prompt_hash,
                            config_for("anthropic").prompt_hash)

    def test_the_command(self):
        cfg = claude_code_config()
        answer, calls = self.ask(cfg, result("TRAPPED-IONS\nA summary."))
        self.assertEqual(answer, "TRAPPED-IONS\nA summary.")
        (arguments, text), = calls
        self.assertEqual(text, "Title: A title\n\nAbstract: An abstract.")

        def after(flag):
            return arguments[arguments.index(flag) + 1]

        self.assertEqual(arguments[0], "-p")
        self.assertEqual(after("--model"), "claude-opus-5-6")
        self.assertEqual(after("--effort"), "low")
        self.assertEqual(after("--tools"), "")
        self.assertEqual(after("--output-format"), "json")
        self.assertIn("--no-session-persistence", arguments)
        prompt = Path(after("--system-prompt-file"))
        self.assertEqual(prompt.parent, self.data / "claude-code")
        self.assertEqual(prompt.read_text(encoding="utf-8"),
                         cfg.system_prompt)
        _, calls = self.ask(claude_code_config(effort=""), result("X\ny"))
        self.assertNotIn("--effort", calls[0][0])

    def test_no_answer_is_not_an_answer(self):
        cfg = claude_code_config()
        self.assertIsNone(self.ask(cfg, result(""))[0])
        self.assertIsNone(
            self.ask(cfg, result("I cannot.", stop_reason="refusal"))[0])

    def test_errors_that_no_retry_can_fix_stop_the_run(self):
        cfg = claude_code_config()
        for fields, words in (
                (dict(text=SIGNED_OUT), "not signed in"),
                (dict(text="Invalid API key", api_error_status=401),
                 "not signed in"),
                (dict(text="There's an issue with the selected model",
                      api_error_status=404), "cannot use the model"),
                (dict(text="You've hit your session limit - resets 3pm"),
                 "usage limit")):
            answer, calls = self.ask(
                cfg, result(fields.pop("text"), is_error=True, **fields))
            self.assertIsInstance(answer, arxiver.FatalAIError, words)
            self.assertIn(words, str(answer))
            self.assertEqual(len(calls), 1)

    def test_a_passing_error_is_tried_again(self):
        answer, calls = self.ask(
            claude_code_config(),
            result("Overloaded", is_error=True, api_error_status=529),
            "not JSON at all",
            result("UNRELATED\nA summary."))
        self.assertEqual(answer, "UNRELATED\nA summary.")
        self.assertEqual(len(calls), 3)

    def test_an_api_key_is_kept_from_the_command(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a-key",
                                          "HTTPS_PROXY": "http://proxy"}):
            env = arxiver._claude_code_env()
            self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "a-key")
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(env["HTTPS_PROXY"], "http://proxy")

    def test_sign_in_check(self):
        cfg = claude_code_config()

        def verdict(output, found="/somewhere/claude"):
            with mock.patch.object(arxiver, "_find_claude",
                                   lambda cfg: found), \
                 mock.patch.object(arxiver, "_run_claude",
                                   lambda *a, **k: (0, output)):
                return arxiver.check_claude_code(cfg)

        self.assertEqual(verdict('{"loggedIn": true}'), "ok")
        self.assertEqual(verdict(
            '{"loggedIn": false, "apiProvider": "firstParty"}'),
            "signed_out")
        self.assertEqual(verdict(
            '{"loggedIn": false, "apiProvider": "bedrock"}'), "unknown")
        self.assertEqual(verdict("Usage: claude auth"), "unknown")
        self.assertEqual(verdict("{}", found=None), "missing")
        with mock.patch.object(arxiver, "check_claude_code",
                               lambda cfg: "signed_out"):
            self.assertIn("claude auth login",
                          arxiver.claude_code_problem(cfg))

    @unittest.skipUnless(os.name == "posix", "uses a shell script")
    def test_a_real_program_is_run(self):
        """A stand-in claude program, to check what really reaches it:
        the paper on standard input, a folder of its own, and no key."""
        program = self.data / "claude"
        program.write_text(
            "#!/bin/sh\n"
            "paper=$(cat | head -1)\n"
            "printf '{\"is_error\": false, \"result\": \"%s|%s|%s\"}' "
            "\"$paper\" \"$(basename \"$PWD\")\" "
            "\"${ANTHROPIC_API_KEY:-no key}\"\n", encoding="utf-8")
        program.chmod(0o755)
        cfg = claude_code_config(command=str(program))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a-key"}):
            answer = arxiver.classify_paper(
                cfg, None, PAPER, threading.Event())
        self.assertEqual(answer, "Title: A title|claude-code|no key")
        missing = claude_code_config(command=str(self.data / "nowhere"))
        self.assertEqual(arxiver.check_claude_code(missing), "missing")
        with self.assertRaises(arxiver.FatalAIError) as caught:
            arxiver.classify_paper(missing, None, PAPER, threading.Event())
        self.assertIn("was not found", str(caught.exception))


class ProviderChoice(unittest.TestCase):
    """The first-run question, and what it writes into config.toml."""

    def setUp(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.config = self.folder / "config.toml"
        shipped = SHIPPED
        self.config.write_text(shipped.read_text(encoding="utf-8"),
                               encoding="utf-8")
        self.setups = []
        self.schedule = []  # what was done to the system's scheduler

        def turn(on):
            self.schedule.append(on)
            return True, "Automatic fetch " + ("on." if on else "off.")
        for name, value in (
                ("schedule_status", lambda: bool(self.schedule)
                 and self.schedule[-1]),
                ("schedule_on", lambda: turn(True)),
                ("schedule_off", lambda: turn(False)),
                ("CONFIG_PATH", self.config),
                ("STATE_PATH", self.folder / "state.json"),
                ("get_api_key", lambda cfg: None),
                ("setup_key", lambda cfg: self.setups.append(cfg.provider))):
            patch = mock.patch.object(arxiver, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def choose(self, *typed, **options):
        import contextlib
        import io
        answers = iter(typed)
        with mock.patch("builtins.input", lambda prompt="": next(answers)), \
                contextlib.redirect_stdout(io.StringIO()):
            return arxiver.choose_provider(
                arxiver.load_config(self.config), **options)

    def test_only_the_provider_line_changes(self):
        before = self.config.read_text(encoding="utf-8")
        for provider in ("openai", "anthropic", "claude_code"):
            self.assertEqual(
                arxiver.set_provider(provider, self.config).provider,
                provider)
        after = self.config.read_text(encoding="utf-8")
        self.assertEqual(after, before.replace(
            'provider = "' + arxiver._DEFAULTS["ai"]["provider"] + '"',
            'provider = "claude_code"'))
        # Other sections' settings are never mistaken for the provider.
        self.assertEqual(arxiver._with_provider(
            '[x]\nprovider = "a"\n[ai]\n# note\n[y]\nprovider = "b"\n',
            "openai"),
            '[x]\nprovider = "a"\n[ai]\nprovider = "openai"\n# note\n'
            '[y]\nprovider = "b"\n')
        self.assertEqual(
            arxiver._with_provider("[ai]\nprovider = 'x'  # why\n", "openai"),
            '[ai]\nprovider = "openai"  # why\n')
        self.assertTrue(arxiver._with_provider('[you]\nname = ""\n', "openai")
                        .endswith('[ai]\nprovider = "openai"\n'))

    def test_the_question(self):
        # A wrong answer is asked again; 3 is the OpenAI key.
        cfg = self.choose("9", "3", first_time=True)
        self.assertEqual(cfg.provider, "openai")
        self.assertEqual(arxiver.load_config(self.config).provider, "openai")
        self.assertEqual(self.setups, ["openai"])
        self.assertTrue(arxiver._load_state()["provider_chosen"])
        # Enter keeps the setting, and still counts as an answer.
        self.assertEqual(self.choose("").provider, "openai")
        self.assertEqual(self.choose("1").provider, "claude_code")

    def test_closing_the_question_is_not_an_answer(self):
        def closed(prompt=""):
            raise EOFError
        import contextlib
        import io
        with mock.patch("builtins.input", closed), \
                contextlib.redirect_stdout(io.StringIO()):
            arxiver.choose_provider(arxiver.load_config(self.config))
        self.assertNotIn("provider_chosen", arxiver._load_state())
        self.assertEqual(self.setups, [])

    def test_shipped_default(self):
        self.assertEqual(arxiver.load_config(self.config).provider,
                         "claude_code")

    def answer(self, function, *typed):
        import contextlib
        import io
        answers = iter(typed)

        def typing(prompt=""):
            try:
                return next(answers)
            except StopIteration:
                raise EOFError from None
        with mock.patch("builtins.input", typing), \
                contextlib.redirect_stdout(io.StringIO()):
            return function(arxiver.load_config(self.config))

    def test_enter_three_times_changes_nothing(self):
        before = self.config.read_text(encoding="utf-8")
        cfg = self.answer(arxiver.ask_what_to_read, "", "", "")
        self.assertEqual(self.config.read_text(encoding="utf-8"), before)
        self.assertEqual(len(cfg.categories), 4)

    def test_the_three_answers_are_written(self):
        cfg = self.answer(
            arxiver.ask_what_to_read,
            'Ada Lovelace, "Emmy Noether" , ada lovelace',
            "scaling-related results, Error correction & decoding, Other",
            "quant-ph, physics.atom-ph")
        self.assertEqual(cfg.watched_authors, ["Ada Lovelace", "Emmy Noether"])
        self.assertEqual(cfg.arxiv_categories, ["quant-ph", "physics.atom-ph"])
        self.assertEqual(
            [(c["name"], c["heading"]) for c in cfg.categories],
            [("SCALING", "Scaling-related results"),
             ("ERROR CORRECTION DECODING", "Error correction & decoding"),
             ("OTHER 2", "Other"), ("OTHER", "Other papers")])
        # A topic that was a section already keeps its rule; a new one
        # gets a short one; the catch-all stays last and folded.
        self.assertIn("QCCD", cfg.categories[0]["rule"])
        self.assertEqual(cfg.categories[1]["rule"], "Error correction & "
                         "decoding is a main subject of the paper.")
        self.assertTrue(cfg.categories[-1]["collapsed"])
        after = self.config.read_text(encoding="utf-8")
        self.assertEqual(arxiver.load_config(self.config).watched_authors,
                         cfg.watched_authors)
        # The notes around the settings are still there.
        for note in ("# The sections of your digest", "[watched_authors]\n# Any",
                     "# Which arXiv categories to read", "[fetch]"):
            self.assertIn(note, after)
        self.assertEqual(after.count("\n[[category]]\n"), 4)
        self.assertIn('collapsed = true\n\n\n[watched_authors]', after)

    def test_none_and_wrong_answers(self):
        cfg = self.answer(arxiver.ask_authors, "none")
        self.assertEqual(cfg.watched_authors, [])
        self.assertIn("names = []", self.config.read_text(encoding="utf-8"))
        cfg = self.answer(arxiver.ask_topics, "none")
        self.assertEqual([c["name"] for c in cfg.categories], ["OTHER"])
        # Not an arXiv category: asked again, and the file is left alone.
        cfg = self.answer(arxiver.ask_arxiv_categories, "Quantum Physics!",
                          " , ", "cs.LG")
        self.assertEqual(cfg.arxiv_categories, ["cs.LG"])
        # Closing a question is not an answer.
        self.assertIsNone(self.answer(arxiver.ask_arxiv_categories))

    def test_first_setup(self):
        arxiver._atomic_json_write(arxiver.STATE_PATH,
                                   {"provider_chosen": True})
        self.assertIsNone(self.answer(arxiver.first_setup, "", "", ""))
        self.assertNotIn("setup_done", arxiver._load_state())
        before = self.config.read_text(encoding="utf-8")
        self.assertIsNotNone(self.answer(arxiver.first_setup,
                                         "", "", "", ""))
        self.assertTrue(arxiver._load_state()["setup_done"])
        # Enter at every question: nothing written, and the automatic
        # daily fetch is on.
        self.assertEqual(self.config.read_text(encoding="utf-8"), before)
        self.assertEqual(self.schedule, [True])

    def test_fetching_by_itself(self):
        before = self.config.read_text(encoding="utf-8")
        # An answer that is neither is asked again; y turns it on.
        self.assertIsNotNone(self.answer(arxiver.ask_schedule, "7", "Y"))
        self.assertEqual(self.schedule, [True])
        # On already: yes does nothing.  n turns it off.
        self.answer(arxiver.ask_schedule, "")
        self.assertEqual(self.schedule, [True])
        self.answer(arxiver.ask_schedule, "N")
        self.assertEqual(self.schedule, [True, False])
        # Off already: n does nothing.
        self.answer(arxiver.ask_schedule, "n")
        self.assertEqual(self.schedule, [True, False])
        self.assertIsNone(self.answer(arxiver.ask_schedule))
        # There is one schedule, every weekday; nothing is written, and
        # a setting from an earlier version is passed over.
        self.assertEqual(self.config.read_text(encoding="utf-8"), before)
        for path in (EXAMPLE, SHIPPED):
            self.assertNotIn("every", tomllib.loads(
                path.read_text(encoding="utf-8"))["schedule"])
        raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["schedule"]["every"] = "month"
        self.assertTrue(arxiver.is_due(
            {"last_success": "2026-12-25T07:00:00+00:00"},
            arxiver.Config(raw), utc(2026, 12, 28, 9)))

    def test_the_colours(self):
        folder = self.folder / "summaries"
        patch = mock.patch.object(arxiver, "SUMMARY_DIR", folder)
        patch.start()
        self.addCleanup(patch.stop)
        # No digests yet: the answer is saved, and no folder is made.
        cfg = self.answer(arxiver.ask_theme, "0", "10", "4")
        self.assertEqual(cfg.theme, "pink")
        self.assertEqual(self.config.read_text(encoding="utf-8")
                         .count('\ntheme = "pink"\n'), 1)
        self.assertFalse(folder.exists())
        # With digests, they get the new colours at once.  A name will do.
        folder.mkdir()
        cfg = self.answer(arxiver.ask_theme, "Nord")
        self.assertEqual(cfg.theme, "nord")
        self.assertIn("--bg: #2e3440;",
                      (folder / "theme.css").read_text(encoding="utf-8"))
        before = self.config.read_text(encoding="utf-8")
        self.assertEqual(self.answer(arxiver.ask_theme, "").theme, "nord")
        self.assertIsNone(self.answer(arxiver.ask_theme))
        self.assertEqual(self.config.read_text(encoding="utf-8"), before)
        # A settings file from before there were themes gets the line.
        self.assertEqual(
            arxiver._with_setting('[digest]\ntitle = "x"\n', "digest",
                                  "theme", 'theme = "dark"'),
            '[digest]\ntheme = "dark"\ntitle = "x"\n')

    def test_lists_in_the_settings_text(self):
        text = ('[a]\nnames = [\n  "x]", # [note]\n  \'y\',\n]\nk = 1\n'
                '[b]\nnames = ["z"]\n')
        self.assertEqual(
            arxiver._with_list(text, "a", "names", ["p", 'q "r"']),
            '[a]\nnames = ["p", "q \\"r\\""]\nk = 1\n[b]\nnames = ["z"]\n')
        self.assertEqual(arxiver._with_list("[a]\nk = 1\n", "a", "n", []),
                         "[a]\nn = []\nk = 1\n")
        self.assertTrue(arxiver._with_list("[a]\n", "b", "n", ["x"])
                        .endswith('[b]\nn = ["x"]\n'))


class Output(unittest.TestCase):
    def digest(self, cfg):
        paper = {
            "title": "Gates <for> qudits & more",
            "authors": ["Ada Lovelace", "Chris Monroe"],
            "date": utc(2026, 12, 24, 18),
            "arxiv_id": "2612.41438v1",
            "url": "https://arxiv.org/abs/2612.41438v1",
            "abstract": "We show a < b.",
            "analysis": "TRAPPED-IONS\nThis paper discusses gates.",
            "watched_name": "Chris Monroe",
        }
        buckets = {c["name"]: [] for c in cfg.categories}
        buckets["TRAPPED-IONS"].append(paper)
        return {"now": utc(2026, 12, 26, 9), "coverage": "Coverage.",
                "warnings": ["Something <odd>."], "buckets": buckets,
                "unclassified": [], "watched": [paper], "total": 1}

    def test_html_escapes_and_links(self):
        cfg = shipped_config()
        page = arxiver.build_html(cfg, self.digest(cfg))
        self.assertIn("Gates &lt;for&gt; qudits &amp; more", page)
        self.assertNotIn("<for>", page)
        self.assertIn("Something &lt;odd&gt;.", page)
        self.assertIn('href="https://arxiv.org/pdf/2612.41438v1"', page)
        self.assertIn('<a href="https://arxiv.org/abs/2612.41438v1">Abstract'
                      "</a>", page)
        self.assertIn('<a href="https://arxiv.org/html/2612.41438v1">HTML'
                      "</a>", page)
        # The paper has no score, so there is no chip and no top pick.
        self.assertNotIn('class="score', page)
        self.assertNotIn("Top picks", page)
        self.assertIn("This paper discusses gates.", page)
        self.assertNotIn("TRAPPED-IONS\n", page)
        self.assertIn('<span class="badge">Chris Monroe</span>', page)
        # The two catch-all categories start folded shut.
        self.assertEqual(page.count('<details class="section"'), 6)
        self.assertEqual(page.count('" open>'), 4)
        page.encode("ascii")  # the page itself is plain ASCII here

    def themed(self, theme):
        raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["digest"]["theme"] = theme
        return arxiver.Config(raw)

    def test_themes(self):
        cfg = shipped_config()
        page = arxiver.build_html(cfg, self.digest(cfg))
        # "auto" is the look arXiver had before there were themes: light,
        # or dark where the reader's computer is set to dark.
        self.assertIn(
            ":root { color-scheme: light dark; --bg: #faf9f6; "
            "--card: #ffffff; --fg: #1d1c1a; --muted: #68645d; "
            "--line: #e4e0d8; --accent: #a51d1d; --soft: #f3efe7; "
            "--mark: #a51d1d; }\n"
            "@media (prefers-color-scheme: dark) {\n"
            "  :root { color-scheme: light dark; --bg: #171614; "
            "--card: #1f1e1b; --fg: #ece8e1; --muted: #a09a90; "
            "--line: #34322d; --accent: #f08c7d; --soft: #26241f; "
            "--mark: #f08c7d; } }",
            page)
        # "dark" is the dark half of it, and "light" the light half.
        for name in ("light", "dark"):
            colours = arxiver.theme_css(name).split(";", 1)[1]
            self.assertIn(colours, arxiver.theme_css("auto"))
            self.assertIn(f"color-scheme: {name};", arxiver.theme_css(name))
        # The file with the chosen colours comes after the page's own.
        self.assertIn('<link rel="stylesheet" href="theme.css">', page)
        self.assertLess(page.index("</style>"), page.index("<link "))
        # The page uses the eight colours of a theme and no others.
        self.assertEqual(set(re.findall(r"var\(--([a-z]+)\)", arxiver._CSS)),
                         set(arxiver.THEME_COLOURS))
        self.assertNotIn(":root", arxiver._CSS)
        self.assertEqual([name for name, _ in arxiver.THEME_CHOICES],
                         ["auto", "light", "dark", "pink", "nord", "dracula",
                          "gruvbox", "solarized", "nico"])
        # Only "nico" marks in a colour of its own; elsewhere the mark is
        # the accent, as it was before there was a mark.
        for name, _, _, colours in arxiver.THEMES:
            colour = dict(zip(arxiver.THEME_COLOURS, colours.split(),
                              strict=True))
            self.assertEqual(colour["mark"] == colour["accent"],
                             name != "nico")
        for name, _ in arxiver.THEME_CHOICES[1:]:
            cfg = self.themed(name)
            css = arxiver.theme_css(name)
            # Every theme sets every colour, so one replaces another.
            self.assertEqual(re.findall(r"--([a-z]+): #[0-9a-f]{6};", css),
                             list(arxiver.THEME_COLOURS))
            for page in (arxiver.build_html(cfg, self.digest(cfg)),
                         arxiver.build_index(cfg, {"digests": []})):
                self.assertIn(f"<style>\n{css}\n", page)
                self.assertEqual(page.count(":root"), 1)
                self.assertNotIn("prefers-color-scheme", page)

    def test_themes_are_readable(self):
        def luminance(colour):
            parts = [int(colour[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            parts = [part / 12.92 if part <= 0.03928
                     else ((part + 0.055) / 1.055) ** 2.4 for part in parts]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

        def contrast(one, other):
            high, low = sorted((luminance(one), luminance(other)),
                               reverse=True)
            return (high + 0.05) / (low + 0.05)

        # The contrast that WCAG asks of text: 4.5 to 1 at least (AA),
        # and 7 to 1 (AAA) for what is read at length.
        for name, _, scheme, colours in arxiver.THEMES:
            colour = dict(zip(arxiver.THEME_COLOURS, colours.split(),
                              strict=True))
            with self.subTest(theme=name):
                for back in ("bg", "card", "soft"):
                    self.assertGreaterEqual(
                        contrast(colour["fg"], colour[back]), 7)
                    for text in ("muted", "accent", "mark"):
                        self.assertGreaterEqual(
                            contrast(colour[text], colour[back]), 4.5,
                            f"{text} on {back}")
                # A watched author's badge: the page's colour on the mark.
                self.assertGreaterEqual(
                    contrast(colour["bg"], colour["mark"]), 4.5)
                self.assertEqual(
                    luminance(colour["bg"]) < luminance(colour["fg"]),
                    scheme == "dark")

    def test_theme_file(self):
        import tempfile
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name) / "summaries"
        css, index = folder / "theme.css", folder / "index.html"
        old, new = folder / "old.html", folder / "new.html"
        state = {"digests": [{"file": "old.html"}, {"file": "new.html"},
                             {"file": "gone.html"}, {"file": "notes.org"}]}
        patch = mock.patch.multiple(
            arxiver, SUMMARY_DIR=folder, _load_state=lambda: state)
        patch.start()
        self.addCleanup(patch.stop)

        def read(path):
            return path.read_text(encoding="utf-8")

        arxiver.apply_theme(self.themed("pink"))
        self.assertFalse(folder.exists())  # no digests yet
        folder.mkdir()
        cfg = shipped_config()
        link = '<link rel="stylesheet" href="theme.css">\n'
        page = arxiver.build_html(cfg, self.digest(cfg))
        new.write_text(page, encoding="utf-8")
        # A digest from before there were themes has no link.
        before = page.replace(link, "")
        self.assertNotEqual(before, page)
        old.write_text(before, encoding="utf-8")
        (folder / "notes.org").write_text("* Notes", encoding="utf-8")
        index.write_text("an older list", encoding="utf-8")
        # "auto" is how such a digest looks anyway: it is left alone.
        arxiver.apply_theme(cfg)
        self.assertIn("prefers-color-scheme", read(css))
        self.assertEqual(read(old), before)
        self.assertIn(link, read(index))
        # Another theme reaches it too, and the list of digests.
        arxiver.apply_theme(self.themed("pink"))
        self.assertIn(arxiver.theme_css("pink"), read(css))
        # The file also has the rules for the mark, for older digests.
        self.assertIn(".score.high { color: var(--mark);", read(css))
        self.assertEqual(read(old), page)
        self.assertEqual(read(new), page)
        self.assertEqual(read(folder / "notes.org"), "* Notes")
        self.assertIn(arxiver.theme_css("pink"), read(index))
        # Unchanged colours: nothing is written again.
        with mock.patch.object(arxiver, "_atomic_write") as write:
            arxiver.apply_theme(self.themed("pink"))
            write.assert_not_called()
        # While a digest is being written, its index is left to that.
        arxiver.apply_theme(self.themed("nord"), state, index=False)
        self.assertIn(arxiver.theme_css("nord"), read(css))
        self.assertIn(arxiver.theme_css("pink"), read(index))
        # A folder that cannot be written to does not stop a run.
        with mock.patch.object(arxiver, "_atomic_write",
                               side_effect=OSError("read-only")), \
                mock.patch.object(arxiver, "log") as log:
            arxiver.apply_theme(self.themed("dark"))
            log.assert_called_once()

    def test_sections_follow_the_settings(self):
        raw = tomllib.loads((EXAMPLE).read_text(encoding="utf-8"))
        raw["arxiv"]["categories"] = ["quant-ph", "physics.atom-ph"]
        raw["digest"]["title"] = "Atoms & light"
        raw["watched_authors"]["heading"] = "Groups I track"
        raw["category"] = [
            {"name": "NEUTRAL ATOMS", "heading": "Tweezers & lattices",
             "rule": "neutral atoms"},
            {"name": "REST", "rule": "everything else", "collapsed": True},
        ]
        cfg = arxiver.Config(raw)
        self.assertEqual(arxiver._category_query(cfg),
                         "(cat:quant-ph OR cat:physics.atom-ph)")
        self.assertIn("1. NEUTRAL ATOMS: neutral atoms", cfg.system_prompt)
        self.assertNotIn("TRAPPED", cfg.system_prompt)
        digest = {"now": utc(2026, 12, 26, 9), "coverage": "Coverage.",
                  "warnings": [], "buckets": {"NEUTRAL ATOMS": [],
                                              "REST": []},
                  "unclassified": [], "watched": [], "total": 0}
        page = arxiver.build_html(cfg, digest)
        headings = __import__("re").findall(r"<h2>(.*?)</h2>", page)
        # A section without a heading of its own shows its name.
        # The watched authors come after the sections asked for and
        # before the folded ones at the end.
        self.assertEqual(headings, ["Tweezers &amp; lattices",
                                    "Groups I track", "REST"])
        self.assertIn("<h1>Atoms &amp; light</h1>", page)
        self.assertIn("** Tweezers & lattices (0)\n** Groups I track (0)\n"
                      "** REST (0)\n", arxiver.build_org(cfg, digest))

    def test_where_the_watched_authors_go(self):
        def index(after="", folded=(), count=4):
            raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
            raw["watched_authors"]["after"] = after
            raw["category"] = [
                {"name": f"TOPIC {n}", "rule": "x", "collapsed": n in folded}
                for n in range(1, count + 1)]
            return arxiver.Config(raw).watched_index
        self.assertEqual(index(folded=(3, 4)), 2)
        self.assertEqual(index(folded=(1, 4)), 3)
        # Nothing folded: before the last section, which catches the rest.
        self.assertEqual(index(), 3)
        self.assertEqual(index(count=1), 0)
        self.assertEqual(index(after="topic 1", folded=(3, 4)), 1)
        self.assertEqual(index(after="TOPIC 4"), 4)
        with self.assertRaises(arxiver.ConfigError):
            index(after="NOWHERE")
        self.assertEqual(arxiver.load_config(SHIPPED).watched_index, 3)

    def scored(self, cfg, top_picks=None):
        """A digest of five scored papers in two sections."""
        def paper(number, name, score):
            return {"title": f"Paper {number}", "authors": ["Ada Lovelace"],
                    "date": utc(2026, 12, 24, 18),
                    "arxiv_id": f"2612.0000{number}v1",
                    "url": f"https://arxiv.org/abs/2612.0000{number}v1",
                    "abstract": "An abstract.",
                    "analysis": f"{name}\nScore: {score}\nThis paper "
                                f"discusses thing {number}."}
        buckets = {c["name"]: [] for c in cfg.categories}
        buckets["TRAPPED-IONS"] = arxiver._by_score([
            paper(1, "TRAPPED-IONS", 6), paper(2, "TRAPPED-IONS", 9),
            paper(3, "TRAPPED-IONS", 7)])
        buckets["UNRELATED"] = [paper(4, "UNRELATED", 8),
                                paper(5, "UNRELATED", 1)]
        return {"now": utc(2026, 12, 26, 9), "coverage": "Coverage.",
                "warnings": [], "buckets": buckets, "unclassified": [],
                "watched": [], "total": 5}

    def test_top_picks_and_order(self):
        cfg = shipped_config()
        digest = self.scored(cfg)
        self.assertEqual(
            [p["title"] for p in digest["buckets"]["TRAPPED-IONS"]],
            ["Paper 2", "Paper 3", "Paper 1"])
        picks = arxiver.top_picks(cfg, digest)
        self.assertEqual(
            [(p["title"], heading) for p, heading in picks],
            [("Paper 2", "Trapped-ion papers"),
             ("Paper 4", "Unrelated papers"),
             ("Paper 3", "Trapped-ion papers")])
        page = arxiver.build_html(cfg, digest)
        headings = __import__("re").findall(r"<h2>(.*?)</h2>", page)
        self.assertEqual(headings[0], "Top picks")
        # Three picks, each shown again in its own section.
        self.assertEqual(page.count(">Paper 2</a>"), 2)
        self.assertEqual(page.count(">Paper 1</a>"), 1)
        self.assertIn('<span class="score high"', page)
        self.assertIn(">Relevance 6/10</span>", page)
        self.assertNotIn("Score:", page)
        self.assertIn("&middot; Unrelated papers</p>", page)
        org = arxiver.build_org(cfg, digest)
        self.assertIn("* Top picks (3)", org)
        self.assertRegex(org, r"(?m)^1\. \[9/10\] .+ - \[\[http.+\]\] \(.+\)$")
        self.assertRegex(org, r"(?m)^3\. \[")
        long = dict(authors=["A B", "C D", "E F"], url="u",
                    title="One two [three] four five six")
        self.assertEqual(arxiver._pick_line(2, 8, long, "S"),
                         "2. [8/10] A B, E F - "
                         "[[u][One two (three) four five...]] (S)\n")
        solo = dict(authors=["A B"], url="u", title="Short title")
        self.assertEqual(arxiver._pick_line(1, 7, solo, "S"),
                         "1. [7/10] A B - [[u][Short title]] (S)\n")
        self.assertIn(":SCORE: 9/10\n", org)
        self.assertRegex(org, r"(?m)^\*\*\* \[9/10\] \w+ et al\. - ")
        self.assertIn("arxiv.org/html/2612.00002v1", org)

        raw = tomllib.loads((EXAMPLE).read_text(encoding="utf-8"))
        raw["digest"]["top_picks"] = 0
        off = arxiver.Config(raw)
        self.assertEqual(arxiver.top_picks(off, digest), [])
        self.assertNotIn("Top picks", arxiver.build_html(off, digest))
        raw["digest"]["top_picks"] = 1
        raw["digest"]["top_picks_min_score"] = 10
        self.assertEqual(arxiver.top_picks(arxiver.Config(raw), digest), [])
        raw["digest"]["top_picks_min_score"] = 11
        with self.assertRaises(arxiver.ConfigError):
            arxiver.Config(raw)

    def test_search_list(self):
        import json
        import tempfile
        cfg = shipped_config()
        digest = self.scored(cfg)
        digest["buckets"]["UNRELATED"][0]["title"] = "</script> & <b>"
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            with mock.patch.multiple(
                    arxiver, SUMMARY_DIR=folder,
                    SEARCH_INDEX_PATH=folder / "search_index.json"):
                (folder / "one.html").write_text("x", encoding="utf-8")
                (folder / "two.html").write_text("x", encoding="utf-8")
                arxiver.update_search(cfg, digest, "one.html")
                arxiver.update_search(cfg, digest, "two.html")
                arxiver.update_search(cfg, digest, "two.html")  # no repeat
                (folder / "one.html").unlink()  # a digest somebody deleted
                arxiver.update_search(cfg, digest, "two.html")
                text = (folder / "search-data.js").read_text(
                    encoding="utf-8")
        prefix = "window.arxiverDigests = "
        self.assertTrue(text.startswith(prefix))
        entries = json.loads(text[len(prefix):].rstrip().rstrip(";"))
        self.assertEqual([entry["file"] for entry in entries], ["two.html"])
        self.assertEqual(entries[0]["date"], "2026-12-26")
        rows = entries[0]["papers"]
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0], [
            "2612.00002v1", "Paper 2", "Ada Lovelace",
            "This paper discusses thing 2.", "Trapped-ion papers", 9])
        index = arxiver.build_index(cfg, {"digests": []})
        self.assertIn('id="q"', index)
        self.assertIn("script.src = 'search-data.js'", index)
        self.assertIn("split(/\\s+/)", index)
        # Nothing in the page's script can end the script element early.
        script = index.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertNotIn("</", script)
        self.assertNotIn("innerHTML", script)
        page = arxiver.build_html(cfg, digest)
        self.assertIn('<form class="search-row" action="index.html" '
                      'method="get"><input class="search" name="q"', page)
        self.assertIn(">Search past and present papers</button>", page)
        self.assertIn("get('q')", index)
        self.assertIn("'https://arxiv.org/pdf/' + paper[0]", index)

    def test_search_keeps_every_author(self):
        cfg = shipped_config()
        digest = self.scored(cfg)
        many = [f"Author {n}" for n in range(1, 15)]
        digest["buckets"]["UNRELATED"][0]["authors"] = many
        rows = arxiver._search_rows(cfg, digest)
        self.assertEqual(rows[3][2], ", ".join(many))

    def test_org(self):
        cfg = shipped_config()
        text = arxiver.build_org(cfg, self.digest(cfg))
        self.assertIn("** Trapped-ion papers (1)", text)
        self.assertIn(":ARXIV_ID: 2612.41438v1", text)
        self.assertIn("*** Chris Monroe: Gates <for> qudits & more", text)


class Week(unittest.TestCase):
    """The pages that put the digests of one week together, and the list
    that names them."""

    MONDAY = utc(2026, 12, 28).date()

    def setUp(self):
        import tempfile
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.pages = folder / "summaries"
        self.data = folder / "data" / "digests"
        patch = mock.patch.multiple(
            arxiver, SUMMARY_DIR=self.pages, DIGEST_DATA_DIR=self.data,
            SEARCH_INDEX_PATH=folder / "data" / "search_index.json",
            STATE_PATH=folder / "data" / "state.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.raw["watched_authors"]["names"] = ["Chris Monroe"]
        self.cfg = arxiver.Config(self.raw)
        self.state = {}

    def paper(self, number, name=None, score=None, authors=("Ada Lovelace",)):
        paper = {"title": f"Paper {number}", "authors": list(authors),
                 "date": utc(2026, 12, 20, 18),
                 "arxiv_id": f"2612.0000{number}v1",
                 "url": f"https://arxiv.org/abs/2612.0000{number}v1",
                 "abstract": f"Abstract {number} <b>."}
        if name:
            paper["analysis"] = (f"{name}\nScore: {score}\nThis paper "
                                 f"discusses thing {number}.")
        return paper

    def digest(self, when, papers, watched=(), warnings=(), cfg=None):
        cfg = cfg or self.cfg
        buckets = {c["name"]: [] for c in cfg.categories}
        for paper in papers:
            buckets[paper["analysis"].split("\n")[0]].append(paper)
        for name in buckets:
            buckets[name] = arxiver._by_score(buckets[name])
        return arxiver.write_digest(cfg, self.state, {
            "now": when, "coverage": "Coverage.",
            "warnings": list(warnings), "buckets": buckets,
            "unclassified": [], "watched": list(watched),
            "total": len(papers)})

    def file(self, monday=MONDAY):
        return self.pages / f"arXiver_week_{monday:%Y%m%d}.html"

    def text(self, monday=MONDAY):
        return self.file(monday).read_text(encoding="utf-8")

    def week(self, monday=MONDAY, cfg=None):
        """The page of the week of MONDAY as it would be made now."""
        weeks = arxiver._weeks(self.state)
        mondays = [start for start, _ in weeks]
        at = mondays.index(monday)
        return arxiver.build_week(
            cfg or self.cfg, monday, weeks[at][1],
            mondays[at - 1] if at else None,
            mondays[at + 1] if at + 1 < len(mondays) else None)

    def three_digests(self):
        """Digests of Wednesday 23 December, in one week, and of Monday
        28 and Wednesday 30 December, in the next."""
        self.digest(utc(2026, 12, 23, 9), [self.paper(1, "TRAPPED-IONS", 10)])
        self.digest(utc(2026, 12, 28, 9), [
            self.paper(2, "TRAPPED-IONS", 9),
            self.paper(3, "UNRELATED", 5)])
        # Paper 4 is by a watched author; the search for those authors
        # brings it once more, without an analysis, and paper 6, which is
        # in none of the arXiv categories that are read.
        by_watched = ("Ada Lovelace", "C. Monroe")
        again = dict(self.paper(4, authors=by_watched),
                     watched_name="Chris Monroe")
        outside = dict(self.paper(6, authors=by_watched),
                       watched_name="Chris Monroe")
        self.digest(utc(2026, 12, 30, 9), [
            self.paper(4, "TRAPPED-IONS", 9, authors=by_watched),
            self.paper(5, "UNRELATED", 8)],
            watched=[again, outside], warnings=["Something <odd>."])

    def titles(self, page, section):
        """The papers under the section titled SECTION, in order."""
        return re.findall(r'">(Paper \d)</a></h3>',
                          self.section(page, section))

    def section(self, page, heading):
        # A section ends on a line of its own; an abstract's ends within.
        return page.split(f"<h2>{heading}</h2>", 1)[1].split(
            "\n</details>")[0]

    def test_the_days_of_a_week_together(self):
        self.three_digests()
        # Writing a digest writes the page of its week.
        page = self.text()
        self.assertEqual(page, self.week())
        # The days it has are named at the top.
        self.assertIn('<header data-week-ends="2027-01-04T00:00:00+00:00">\n'
                      "<h1>", page)
        self.assertIn('</h1>\n<p class="range">Monday 28 December &ndash; '
                      "Wednesday 30 December 2026</p>\n"
                      "<p>5 papers from the digests of 2 days &middot; "
                      "updated Wednesday 30 December, 09:00 UTC", page)
        self.assertNotIn("Paper 1", page)  # the week before
        # One set of top picks for all the days: the best-scored first
        # and, of equals, the newest.
        self.assertEqual(self.titles(page, "Top picks"),
                         ["Paper 4", "Paper 2", "Paper 5"])
        self.assertEqual(self.titles(page, "Trapped-ion papers"),
                         ["Paper 4", "Paper 2"])
        self.assertEqual(self.titles(page, "Unrelated papers"),
                         ["Paper 5", "Paper 3"])
        # A watched author's paper has its summary and score here, which
        # the search for the authors alone does not bring.
        self.assertEqual(self.titles(page, "Authors you follow"),
                         ["Paper 4", "Paper 6"])
        watched = self.section(page, "Authors you follow")
        self.assertEqual(watched.count(
            '<span class="badge">Chris Monroe</span>'), 2)
        self.assertIn("This paper discusses thing 4.", watched)
        self.assertIn("Relevance 9/10", watched)
        # Each paper says which digest it came in, and the latest
        # digest's are marked.
        self.assertIn('<article class="paper" data-day="20261230">\n'
                      '<h3><span class="score high" title="How much this '
                      'is worth your time, from 1 to 10">Relevance 9/10'
                      '</span><span class="new">New</span>'
                      '<a href="https://arxiv.org/abs/2612.00004v1">', page)
        self.assertIn('<a href="arXiver_20261230.html">digest of Wed 30 Dec'
                      "</a>", page)
        self.assertIn('data-day="20261228">\n<h3><span class="score high" '
                      'title="How much this is worth your time, from 1 to '
                      '10">Relevance 9/10</span><a href=', page)
        # The buttons that show one day only, Monday first.
        self.assertIn('data-day="" aria-pressed="true">All 2 days<b>5</b>'
                      "</button>", page)
        self.assertLess(page.index(">Mon 28 Dec<b>2</b></button>"),
                        page.index(">Wed 30 Dec<b>3</b></button>"))
        # Only the latest digest's warnings, with its day.
        self.assertIn('<p class="warning">Wed 30 Dec: Something &lt;odd&gt;.'
                      "</p>", page)
        self.assertIn("Abstract 5 &lt;b&gt;.", page)
        script = page.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertNotIn("</", script)
        self.assertNotIn("innerHTML", script)
        page.encode("ascii")
        # Each digest leads to the page of its own week.
        for day, monday in (("30", "20261228"), ("23", "20261221")):
            self.assertIn(
                f'<a href="arXiver_week_{monday}.html">The whole week on '
                "one page</a>",
                (self.pages / f"arXiver_202612{day}.html").read_text(
                    encoding="utf-8"))

    def test_a_week_grows_and_the_next_starts_a_new_page(self):
        def top(monday=self.MONDAY):
            return re.search(r'<p class="range">(.*?)</p>',
                             self.text(monday)).group(1)

        self.assertFalse(self.file().exists())
        self.digest(utc(2026, 12, 28, 9), [self.paper(1, "UNRELATED", 2)])
        self.assertEqual(top(), "Monday 28 December 2026")
        self.digest(utc(2026, 12, 29, 9), [self.paper(2, "UNRELATED", 2)])
        self.assertEqual(
            top(), "Monday 28 December &ndash; Tuesday 29 December 2026")
        self.digest(utc(2026, 12, 31, 14), [self.paper(3, "UNRELATED", 2)])
        self.assertEqual(
            top(), "Monday 28 December &ndash; Thursday 31 December 2026")
        self.assertIn("3 papers from the digests of 3 days &middot; updated "
                      "Thursday 31 December, 14:00 UTC", self.text())
        self.assertEqual(self.titles(self.text(), "Unrelated papers"),
                         ["Paper 3", "Paper 2", "Paper 1"])
        # A digest at the weekend belongs to the same week, and the year
        # is named where it changes.
        self.digest(utc(2027, 1, 3, 23), [self.paper(4, "UNRELATED", 2)])
        self.assertEqual(
            top(), "Monday 28 December 2026 &ndash; Sunday 3 January 2027")
        # The first digest of the next week starts a new page.  The old
        # one stays as it was but for the link to the new one.
        before = self.text()
        self.assertEqual(before.count(arxiver._NEXT_WEEK_MARK), 1)
        next_monday = utc(2027, 1, 4).date()
        self.digest(utc(2027, 1, 5, 9), [self.paper(5, "UNRELATED", 2)])
        self.assertEqual(top(next_monday), "Tuesday 5 January 2027")
        self.assertNotIn("Paper 4", self.text(next_monday))
        self.assertIn('<a href="arXiver_week_20261228.html">The week before'
                      "</a> &middot; ", self.text(next_monday))
        link = (' &middot; <a href="arXiver_week_20270104.html">The week '
                "after</a>")
        self.assertEqual(self.text(), before.replace(
            arxiver._NEXT_WEEK_MARK, link))
        self.assertIn(link, self.text())
        # From then on it is not written at all.
        linked = self.text()
        self.file().write_text(linked + "kept", encoding="utf-8")
        self.digest(utc(2027, 1, 6, 9), [self.paper(6, "UNRELATED", 2)])
        self.assertEqual(self.text(), linked + "kept")
        self.assertEqual(
            top(next_monday),
            "Tuesday 5 January &ndash; Wednesday 6 January 2027")

    def test_the_days_as_text(self):
        def text(first, last, **how):
            return arxiver._range_text(utc(*first), utc(*last), **how)

        self.assertEqual(text((2026, 12, 28, 9), (2026, 12, 28, 17)),
                         "Monday 28 December 2026")
        self.assertEqual(text((2026, 12, 1), (2026, 12, 4), short=True),
                         "Tue 1 Dec &ndash; Fri 4 Dec 2026")
        self.assertEqual(text((2026, 12, 28), (2027, 1, 1), short=True),
                         "Mon 28 Dec 2026 &ndash; Fri 1 Jan 2027")
        self.assertEqual(arxiver._week_start(utc(2027, 1, 3, 23, 59)),
                         self.MONDAY)
        self.assertEqual(arxiver._week_start(utc(2026, 12, 28, 0, 0)),
                         self.MONDAY)

    def test_the_list_has_the_weeks_beside_the_days(self):
        self.three_digests()
        index = (self.pages / "index.html").read_text(encoding="utf-8")
        self.assertEqual(index, arxiver.build_index(self.cfg, self.state))
        columns = index.split('<div class="columns" id="digests">\n', 1)[1]
        weeks, days = columns.split("<section><h2>Days</h2>")
        self.assertTrue(weeks.startswith("<section><h2>Weeks</h2>"))
        # The newest first, each with the days it has.
        self.assertEqual(re.findall(r"<li>.*</li>", weeks), [
            '<li><a href="arXiver_week_20261228.html">Mon 28 Dec &ndash; '
            "Wed 30 Dec 2026</a><span>2 days, 4 papers</span></li>",
            '<li><a href="arXiver_week_20261221.html">Wed 23 Dec 2026</a>'
            "<span>1 day, 1 paper</span></li>"])
        self.assertEqual(re.findall(r'<li><a href="([^"]*)"', days), [
            "arXiver_20261230.html", "arXiver_20261228.html",
            "arXiver_20261223.html"])
        # The search hides both lists at once.
        self.assertIn(".columns[hidden] { display: none; }", index)
        self.assertEqual(index.count('id="digests"'), 1)
        # A week whose page somebody deleted is not listed.
        self.file().unlink()
        self.assertNotIn("arXiver_week_20261228",
                         arxiver.build_index(self.cfg, self.state))
        # Before the first digest.
        empty = arxiver.build_index(self.cfg, {})
        self.assertIn("<li>No weeks yet.</li>", empty)
        self.assertIn("<li>No digests yet.</li>", empty)

    def test_earlier_weeks_get_their_pages(self):
        """Digests from before there were such pages, or whose week's
        page was deleted."""
        off = arxiver.Config(dict(self.raw, week={"page": False}))
        self.digest(utc(2026, 12, 16, 9), [self.paper(1, "UNRELATED", 8)],
                    cfg=off)
        self.digest(utc(2026, 12, 23, 9), [self.paper(2, "UNRELATED", 8)],
                    cfg=off)
        self.assertEqual(list(self.pages.glob("arXiver_week_*")), [])
        self.digest(utc(2026, 12, 30, 9), [self.paper(3, "UNRELATED", 8)])
        first, second = utc(2026, 12, 14).date(), utc(2026, 12, 21).date()
        self.assertEqual(self.titles(self.text(first), "Unrelated papers"),
                         ["Paper 1"])
        self.assertEqual(self.text(second), self.week(second))
        # They lead to each other; only the latest has no week after it.
        self.assertNotIn("The week before", self.text(first))
        self.assertIn('<a href="arXiver_week_20261221.html">The week after',
                      self.text(first))
        self.assertIn('<a href="arXiver_week_20261214.html">The week before',
                      self.text(second))
        self.assertIn('<a href="arXiver_week_20261228.html">The week after',
                      self.text(second))
        self.assertIn(arxiver._NEXT_WEEK_MARK, self.text())
        index = (self.pages / "index.html").read_text(encoding="utf-8")
        self.assertEqual(index.count('<li><a href="arXiver_week_'), 3)
        # Other settings reach the latest week's page only; a page that
        # is missing is made again.
        fewer = arxiver.Config(dict(self.raw, week={"top_picks": 0}))
        self.file(first).unlink()
        self.assertEqual(arxiver.write_weeks(fewer, self.state), self.file())
        self.assertNotIn("Top picks", self.text())
        self.assertNotIn("Top picks", self.text(first))
        self.assertIn("Top picks", self.text(second))

    def test_one_digest_and_none(self):
        self.assertIsNone(arxiver.write_weeks(self.cfg, self.state))
        self.pages.mkdir()
        self.assertIsNone(arxiver.write_weeks(self.cfg, self.state))
        self.digest(utc(2026, 12, 29, 9), [self.paper(4, "TRAPPED-IONS", 9)])
        page = self.text()
        self.assertIn("1 paper from the digest of 1 day &middot;", page)
        self.assertIn('<p class="range">Tuesday 29 December 2026</p>', page)
        # With one digest nothing is newer than the rest, and one day
        # needs no buttons.
        self.assertNotIn('class="new"', page)
        self.assertNotIn('id="days"', page)
        self.assertIn('<p class="empty">Nothing here.</p>', page)
        self.assertIn('<p class="empty" hidden>Nothing here.</p>', page)
        # Two digests on one day are one day.
        self.digest(utc(2026, 12, 29, 15), [self.paper(5, "UNRELATED", 9)])
        page = self.text()
        self.assertIn("2 papers from the digest of 1 day &middot; updated "
                      "Tuesday 29 December, 15:00 UTC", page)
        self.assertIn('<p class="range">Tuesday 29 December 2026</p>', page)
        self.assertEqual(page.count('<span class="new">New</span><a'), 2)
        self.assertNotIn('id="days"', page)

    def test_a_paper_in_two_digests_is_shown_once(self):
        self.digest(utc(2026, 12, 28, 9), [self.paper(2, "UNRELATED", 3)])
        self.digest(utc(2026, 12, 30, 9), [self.paper(2, "TRAPPED-IONS", 9)])
        page = self.text()
        self.assertEqual(self.titles(page, "Trapped-ion papers"), ["Paper 2"])
        self.assertEqual(self.titles(page, "Unrelated papers"), [])
        self.assertIn("1 paper from the digests of 2 days", page)

    def test_settings(self):
        self.three_digests()

        def cfg(**week):
            raw = dict(self.raw, week=week)
            return arxiver.Config(raw)

        self.assertEqual((self.cfg.week_page, self.cfg.week_top_picks),
                         (True, 10))
        # Both settings files show the settings.
        for path in (EXAMPLE, SHIPPED):
            self.assertEqual(
                tomllib.loads(path.read_text(encoding="utf-8"))["week"],
                {"page": True, "top_picks": 10})
        page = self.week(cfg=cfg(top_picks=1))
        self.assertEqual(self.titles(page, "Top picks"), ["Paper 4"])
        self.assertNotIn("Top picks", self.week(cfg=cfg(top_picks=0)))
        for wrong in ({"top_picks": 51}, {"page": "yes"}, {"page": 1}):
            with self.assertRaises(arxiver.ConfigError):
                cfg(**wrong)
        # A setting from an earlier version is passed over.
        self.assertTrue(cfg(days=7).week_page)
        # Switched off, or Org only: no such pages, and nothing leads to
        # them.
        off = cfg(page=False)
        self.assertFalse(off.week_page)
        self.assertIsNone(arxiver.write_weeks(off, self.state))
        index = arxiver.build_index(off, self.state)
        self.assertNotIn("arXiver_week_", index)
        self.assertIn('<ul class="digests" id="digests">', index)
        self.assertNotIn('class="columns"', index)
        self.raw["digest"]["format"] = "org"
        self.assertFalse(arxiver.Config(self.raw).week_page)
        self.raw["digest"]["format"] = "both"
        self.assertTrue(arxiver.Config(self.raw).week_page)

    def test_digests_from_before_the_data_was_kept(self):
        self.three_digests()
        # The page takes what the search list has of such a digest, and
        # finds the watched author again.
        (self.data / "arXiver_20261230.json").unlink()
        page = self.week()
        self.assertEqual(self.titles(page, "Top picks"),
                         ["Paper 4", "Paper 2", "Paper 5"])
        self.assertEqual(self.titles(page, "Authors you follow"),
                         ["Paper 4", "Paper 6"])
        self.assertIn("This paper discusses thing 5.", page)
        self.assertNotIn("Abstract 5", page)
        self.assertIn("Abstract 2", page)
        self.assertIn("5 papers from the digests of 2 days", page)
        # A digest that somebody deleted is gone from this page too.
        (self.pages / "arXiver_20261228.html").unlink()
        page = self.week()
        self.assertNotIn("Paper 3", page)
        self.assertIn('<p class="range">Wednesday 30 December 2026</p>', page)

    def test_changed_sections(self):
        self.three_digests()
        # A renamed section is still the same section.
        for category in self.raw["category"]:
            if category["name"] == "UNRELATED":
                category["heading"] = "The rest"
        self.assertEqual(
            self.titles(self.week(cfg=arxiver.Config(self.raw)), "The rest"),
            ["Paper 5", "Paper 3"])
        # A section that the settings no longer have keeps its papers,
        # under its old title, folded, after the others; they are no
        # longer picked.
        self.raw["category"] = [c for c in self.raw["category"]
                                if c["name"] != "TRAPPED-IONS"]
        page = self.week(cfg=arxiver.Config(self.raw))
        self.assertEqual(self.titles(page, "Trapped-ion papers"),
                         ["Paper 4", "Paper 2"])
        self.assertLess(page.index("<h2>The rest</h2>"),
                        page.index("<h2>Trapped-ion papers</h2>"))
        self.assertRegex(page, r'<details class="section" id="s\d">\n'
                               "<summary><h2>Trapped-ion papers</h2>")
        self.assertEqual(self.titles(page, "Top picks"), ["Paper 5"])

    def test_old_data_is_dropped(self):
        self.digest(utc(2026, 11, 20, 9), [self.paper(1, "UNRELATED", 2)])
        self.assertTrue((self.data / "arXiver_20261120.json").exists())
        self.digest(utc(2026, 12, 29, 9), [self.paper(2, "UNRELATED", 2)])
        self.assertEqual([path.name for path in self.data.iterdir()],
                         ["arXiver_20261229.json"])
        # The digests themselves stay, and the page of their week.
        self.assertTrue((self.pages / "arXiver_20261120.html").exists())
        self.assertIn("Abstract 1", self.text(utc(2026, 11, 16).date()))

    def test_a_change_of_theme_reaches_the_latest(self):
        self.three_digests()
        earlier = utc(2026, 12, 21).date()
        before = self.text(earlier)
        self.raw["digest"]["theme"] = "pink"
        with mock.patch.object(arxiver, "_load_state", lambda: self.state):
            arxiver.apply_theme(arxiver.Config(self.raw))
        self.assertIn(arxiver.theme_css("pink"), self.text())
        # An earlier week's page is not written again: it takes the
        # colours from the file that every page links to.
        self.assertEqual(self.text(earlier), before)
        self.assertIn(arxiver._THEME_LINK, before)

    def test_a_run_writes_it_and_opens_it(self):
        """A whole run, with arXiv and the AI model played by the test."""
        papers = [self.paper(2), self.paper(3)]
        seen, opened, logged = [set(), set()], [], []

        def remember(topics, watched):
            seen[:] = [set(topics), set(watched)]

        patch = mock.patch.multiple(
            arxiver,
            CACHE_PATH=self.data.parent / "analysis_cache.json",
            wait_for_network=lambda seconds: True,
            claude_code_problem=lambda cfg: None,
            fetch_api_query=lambda cfg, query: (
                [] if "au:" in query else [dict(p) for p in papers]),
            fetch_rss_latest=lambda cfg: [dict(p) for p in papers],
            classify_all=lambda cfg, key, cache, new: {
                p["arxiv_id"]: "UNRELATED\nScore: 8\nA summary."
                for p in new},
            load_seen=lambda: (set(seen[0]), set(seen[1])),
            save_seen=remember, _notify=lambda *a: None,
            _open_path=opened.append, log=logged.append,
            _utc_now=lambda: utc(2026, 12, 31, 14, 5))
        patch.start()
        self.addCleanup(patch.stop)

        def run(cfg=None, scheduled=False):
            return arxiver.run(cfg or self.cfg, arxiver.argparse.Namespace(
                scheduled=scheduled, dry_run=False, since=None,
                no_delay=True), self.state, scheduled)

        week = self.file()
        self.assertEqual(run(), arxiver.EX_OK)
        self.assertEqual(opened, [week])
        page = week.read_text(encoding="utf-8")
        self.assertIn('<p class="range">Thursday 31 December 2026</p>', page)
        self.assertIn("2 papers from the digest of 1 day", page)
        self.assertIn("A summary.", page)
        self.assertEqual(len(list(self.data.iterdir())), 1)
        self.assertIn('<a href="arXiver_week_20261228.html">',
                      (self.pages / "index.html").read_text(encoding="utf-8"))
        # Nothing new the next time: nothing is written, nothing opens.
        week.write_text(page + "kept", encoding="utf-8")
        self.assertEqual(run(), arxiver.EX_OK)
        self.assertIn("Nothing new since the last run.", logged)
        self.assertEqual(week.read_text(encoding="utf-8"), page + "kept")
        self.assertEqual(opened, [week])
        # A run that the schedule starts opens nothing, as before.
        papers.append(self.paper(4))
        self.assertEqual(run(scheduled=True), arxiver.EX_OK)
        self.assertEqual(opened, [week])
        self.assertIn("3 papers from the digest of 1 day",
                      week.read_text(encoding="utf-8"))
        # With the pages switched off, a run opens its own digest.
        papers.append(self.paper(5))
        self.raw["week"] = {"page": False}
        self.assertEqual(run(arxiver.Config(self.raw)), arxiver.EX_OK)
        self.assertEqual(len(opened), 2)
        self.assertRegex(opened[1].name, r"^arXiver_\d{8}(_\d)?\.html$")

    def test_opening_it(self):
        opened = []
        with mock.patch.multiple(
                arxiver, _open_path=opened.append,
                _load_state=lambda: self.state,
                load_config=lambda: self.cfg), \
                mock.patch("builtins.print"):
            self.assertEqual(arxiver.main(["week"]), arxiver.EX_FAILED)
            self.digest(utc(2026, 12, 23, 9),
                        [self.paper(1, "UNRELATED", 2)])
            self.digest(utc(2026, 12, 29, 9),
                        [self.paper(2, "UNRELATED", 2)])
            # The latest week's page, made again if it is missing, and
            # the list with it.
            self.file().unlink()
            (self.pages / "index.html").unlink()
            self.assertEqual(arxiver.main(["week"]), arxiver.EX_OK)
            self.assertEqual(opened, [self.file()])
            self.assertIn("Paper 2", self.text())
            self.assertIn("arXiver_week_20261228.html", (
                self.pages / "index.html").read_text(encoding="utf-8"))
            self.raw["week"] = {"page": False}
            self.assertEqual(arxiver.open_week(arxiver.Config(self.raw)),
                             arxiver.EX_FAILED)
            self.assertEqual(len(opened), 1)


class Icon(unittest.TestCase):
    """The icon for the desktop, which opens the list of weeks and
    digests.  What Windows and macOS make of the files is not tested
    here: only that the files are the ones meant."""

    def setUp(self):
        import tempfile
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name).resolve()
        self.home = folder / "home"
        self.desktop = self.home / "Desktop"
        self.desktop.mkdir(parents=True)
        self.pages = folder / "My $Docs" / "arXiver" / "summaries"
        self.index = self.pages / "index.html"
        self.ran = []
        self.user_dir = (1, "")  # what xdg-user-dir answers
        self.links = []  # the shortcuts that Windows was asked to make
        self.real_link = arxiver._windows_link

        def windows_link(link, target, icon):
            self.links.append((link, target, icon))
            link.write_bytes(b"a shortcut")
            return True

        def run_quiet(command):
            self.ran.append(command)
            return self.user_dir if command[0] == "xdg-user-dir" else (0, "")

        for patch in (
                mock.patch.multiple(
                    arxiver, SUMMARY_DIR=self.pages, _run_quiet=run_quiet,
                    _windows_link=windows_link,
                    DIGEST_DATA_DIR=folder / "data" / "digests",
                    SEARCH_INDEX_PATH=folder / "data" / "search_index.json",
                    STATE_PATH=folder / "data" / "state.json"),
                mock.patch.object(Path, "home", return_value=self.home),
                mock.patch.dict(os.environ, {
                    "XDG_DATA_HOME": "", "XDG_CURRENT_DESKTOP": "",
                    "APPDATA": str(self.home / "AppData" / "Roaming")})):
            patch.start()
            self.addCleanup(patch.stop)
        self.cfg = shipped_config()

    def make(self, platform):
        with mock.patch.object(sys, "platform", platform):
            return arxiver.make_icon(self.cfg)

    def test_the_icon_itself(self):
        import xml.etree.ElementTree as ET
        drawing = arxiver._icon_file("svg")
        root = ET.fromstring(drawing.read_text(encoding="utf-8"))
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        # No letters: they would need a font that the computer may lack.
        self.assertNotIn("<text", drawing.read_text(encoding="utf-8"))
        self.assertTrue(arxiver._icon_file("ico").read_bytes().startswith(
            b"\x00\x00\x01\x00"))
        icns = arxiver._icon_file("icns").read_bytes()
        self.assertEqual(icns[:4], b"icns")
        self.assertEqual(int.from_bytes(icns[4:8], "big"), len(icns))
        self.assertIsNone(arxiver._icon_file("bmp"))

    def test_linux(self):
        worked, message = self.make("linux")
        self.assertTrue(worked)
        entry = self.home / ".local/share/applications/arxiver.desktop"
        settings = entry.with_name("arxiver-settings.desktop")
        on_desktop = self.desktop / "arXiver.desktop"
        self.assertIn(f"  {entry}\n  {on_desktop}\n  {settings}\n", message)
        # The icon has arXiver's menu under the right mouse button.  The
        # entry that starts it in a terminal is not shown as a second
        # program.
        self.assertNotIn("beside it", message)
        self.assertIn("in the list of your applications, click it there "
                      "with the right mouse button", " ".join(message.split()))
        launcher = Path(arxiver.__file__).parent / "arXiver.sh"
        menu = settings.read_text(encoding="utf-8")
        self.assertIn('\nName=arXiver settings\n', menu)
        self.assertIn(f'\nExec=sh "{launcher}"\n', menu)
        self.assertIn("\nTerminal=true\nNoDisplay=true\n", menu)
        self.assertNotIn("NoDisplay", entry.read_text(encoding="utf-8"))
        text = entry.read_text(encoding="utf-8")
        self.assertTrue(text.endswith(
            "\nActions=settings;\n\n[Desktop Action settings]\n"
            "Name=Settings, and fetch now\n"
            f'Exec=gio launch "{settings}"\n'))
        self.assertEqual(text, on_desktop.read_text(encoding="utf-8"))
        # The page's path is one quoted argument, its "$" guarded.
        self.assertIn('\nExec=xdg-open "'
                      + str(self.index).replace("$", "\\\\$") + '"\n', text)
        self.assertIn(f"\nIcon={arxiver.ICON_DIR / 'arXiver.svg'}\n", text)
        self.assertTrue(text.startswith("[Desktop Entry]\nType=Application"))
        # A desktop starts only what is a program and trusted.
        self.assertTrue(on_desktop.stat().st_mode & 0o100)
        self.assertIn(["gio", "set", str(on_desktop), "metadata::trusted",
                       "true"], self.ran)
        # There was no digest yet: the icon opens a list that says so.
        self.assertIn("No digests yet.",
                      self.index.read_text(encoding="utf-8"))
        # A list that is there is left alone.
        self.index.write_text("mine", encoding="utf-8")
        self.assertTrue(self.make("linux")[0])
        self.assertEqual(self.index.read_text(encoding="utf-8"), "mine")

    def test_linux_an_earlier_entry(self):
        # GNOME's desktop keeps its first reading of an entry whose menu
        # alone changed, so the earlier entry is gone for some seconds
        # before the new one is written.
        entry = self.home / ".local/share/applications/arxiver.desktop"
        pauses = []

        def sleep(seconds):
            pauses.append((seconds, entry.exists()))

        def make(desktop):
            with mock.patch.dict(os.environ,
                                 {"XDG_CURRENT_DESKTOP": desktop}), \
                    mock.patch.object(arxiver.time, "sleep", sleep), \
                    mock.patch("builtins.print"):
                self.assertTrue(self.make("linux")[0])
            return entry.read_text(encoding="utf-8")

        entry.parent.mkdir(parents=True)
        without_menu = "[Desktop Entry]\nType=Application\nName=arXiver\n"
        entry.write_text(without_menu, encoding="utf-8")
        self.assertIn("\nActions=settings;\n", make("ubuntu:GNOME"))
        self.assertEqual(pauses, [(arxiver.GNOME_FORGETS_AFTER, False)])
        self.assertGreater(arxiver.GNOME_FORGETS_AFTER, 5)
        # The same entry again, or another desktop: written at once.
        make("ubuntu:GNOME")
        entry.write_text(without_menu, encoding="utf-8")
        self.assertIn("\nActions=settings;\n", make("KDE"))
        self.assertEqual(len(pauses), 1)

    def test_awkward_folder_names(self):
        text = arxiver._desktop_entry(
            Path('/home/a b/My $Docs "100%" `x`\\y/index.html'), None)
        self.assertIn('Exec=xdg-open "/home/a b/My \\\\$Docs \\\\"100%%\\\\" '
                      '\\\\`x\\\\`\\\\\\\\y/index.html"\n', text)
        self.assertNotIn("Icon=", text)
        self.assertNotIn("Actions", text)
        # The menu is started through sh: its own path may hold a "%",
        # and a desktop takes such a program for missing.
        self.assertIn('\nExec=sh "/home/a b/100%% sure/arXiver.sh"\n',
                      arxiver._settings_entry(
                          Path("/home/a b/100% sure/arXiver.sh"), None))
        program, about = arxiver._mac_app(Path("/Users/a b/it's/index.html"))
        self.assertEqual(program, "#!/bin/sh\nexec /usr/bin/open "
                                  "'/Users/a b/it'\\''s/index.html'\n")
        import plistlib
        self.assertEqual(plistlib.loads(about)["CFBundleExecutable"],
                         "arXiver")
        from pathlib import PureWindowsPath
        self.assertEqual(
            arxiver._windows_shortcut(
                PureWindowsPath(r"C:\Users\A B\arXiver\summaries\index.html"),
                PureWindowsPath(r"C:\Users\A B\arXiver\icons\arXiver.ico")),
            "[InternetShortcut]\r\n"
            "URL=file:///C:/Users/A%20B/arXiver/summaries/index.html\r\n"
            "IconFile=C:\\Users\\A B\\arXiver\\icons\\arXiver.ico\r\n"
            "IconIndex=0\r\n")

    def test_where_the_desktop_is(self):
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(arxiver._desktop_dir(), self.desktop)
            # Another folder, if the system names one that exists.
            other = self.home / "Schreibtisch"
            self.user_dir = (0, str(other))
            self.assertIsNone(arxiver._desktop_dir())
            other.mkdir()
            self.assertEqual(arxiver._desktop_dir(), other)
            # The home folder is what the system names if there is none.
            self.user_dir = (0, str(self.home))
            self.assertEqual(arxiver._desktop_dir(), self.desktop)
            self.desktop.rmdir()
            self.assertIsNone(arxiver._desktop_dir())
        # Without a desktop folder the two are among the programs only.
        worked, message = self.make("linux")
        self.assertTrue(worked)
        self.assertEqual(message.count("\n  "), 2)

    def test_a_folder_without_its_launchers(self):
        """Only arxiver.py was copied: the icon, and no second entry."""
        with mock.patch.object(arxiver, "BASE_DIR", self.home):
            for platform, count in (("linux", 2), ("darwin", 2),
                                    ("win32", 1)):
                worked, message = self.make(platform)
                self.assertTrue(worked)
                self.assertEqual(message.count("\n  "), count)
                self.assertNotIn("settings", message)
        self.assertEqual(self.links, [])
        self.assertNotIn("Actions", (self.desktop / "arXiver.desktop")
                         .read_text(encoding="utf-8"))

    def test_windows(self):
        programs = (self.home / "AppData" / "Roaming" / "Microsoft"
                    / "Windows" / "Start Menu" / "Programs")
        # Neither a desktop nor a Start menu: said, not hidden.
        self.desktop.rmdir()
        worked, message = self.make("win32")
        self.assertFalse(worked)
        self.assertIn("Could not make the icon", message)
        self.desktop.mkdir()
        programs.mkdir(parents=True)
        worked, message = self.make("win32")
        self.assertTrue(worked)
        expected = ("[InternetShortcut]\r\n"
                    f"URL={self.index.as_uri()}\r\n"
                    f"IconFile={arxiver.ICON_DIR / 'arXiver.ico'}\r\n"
                    "IconIndex=0\r\n").encode("utf-8")
        self.assertIn("My%20%24Docs", self.index.as_uri())
        for folder in (self.desktop, programs):
            self.assertEqual((folder / "arXiver.url").read_bytes(), expected)
        # In the Start menu, a second shortcut starts arXiver's menu.
        folder = Path(arxiver.__file__).parent
        self.assertEqual(self.links, [(
            programs / "arXiver settings.lnk", folder / "arXiver.bat",
            folder / "icons" / "arXiver.ico")])
        self.assertIn(f"  {programs / 'arXiver settings.lnk'}\n", message)
        self.assertIn('open "arXiver settings" beside it', message)
        self.assertNotIn("right mouse button", message)

    def test_asking_windows_for_a_shortcut(self):
        calls = []

        def run(command, **how):
            calls.append((command, how["env"]))
            if len(calls) == 2:
                Path(how["env"]["ARXIVER_LINK"]).write_bytes(b"made")

        link = self.home / "arXiver settings.lnk"
        target = Path(r"C:\Users\A & B\arXiver $1\arXiver.bat")
        with mock.patch.object(arxiver, "_windows_link", self.real_link), \
                mock.patch.object(arxiver.subprocess, "run", run):
            # Windows did not make it: said so, not taken for done.
            self.assertFalse(arxiver._windows_link(link, target, None))
            self.assertTrue(arxiver._windows_link(link, target, "i.ico"))
        command, env = calls[1]
        self.assertEqual(command[0], "powershell")
        # The names travel as environment variables, not in the command.
        self.assertNotIn("A & B", " ".join(command))
        self.assertEqual(env["ARXIVER_TARGET"], str(target))
        self.assertEqual(env["ARXIVER_ICON"], "i.ico,0")
        self.assertEqual(calls[0][1]["ARXIVER_ICON"], "")

    def test_mac(self):
        import plistlib
        for _ in range(2):  # the second time over the first
            worked, message = self.make("darwin")
            self.assertTrue(worked)
        app = self.home / "Applications" / "arXiver.app"
        about = plistlib.loads(
            (app / "Contents" / "Info.plist").read_bytes())
        program = app / "Contents" / "MacOS" / about["CFBundleExecutable"]
        self.assertEqual(program.read_text(encoding="utf-8"),
                         f"#!/bin/sh\nexec /usr/bin/open '{self.index}'\n")
        self.assertTrue(program.stat().st_mode & 0o100)
        self.assertEqual(
            (app / "Contents" / "Resources"
             / f"{about['CFBundleIconFile']}.icns").read_bytes(),
            arxiver._icon_file("icns").read_bytes())
        link = self.desktop / "arXiver"
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), app)
        # A second application starts arXiver's menu, in the Terminal.
        menu = self.home / "Applications" / "arXiver settings.app"
        about_menu = plistlib.loads(
            (menu / "Contents" / "Info.plist").read_bytes())
        self.assertEqual(about_menu["CFBundleName"], "arXiver settings")
        self.assertNotEqual(about_menu["CFBundleIdentifier"],
                            about["CFBundleIdentifier"])
        launcher = Path(arxiver.__file__).parent / "arXiver.command"
        self.assertEqual(
            (menu / "Contents" / "MacOS" / "arXiver").read_text(
                encoding="utf-8"),
            f"#!/bin/sh\nexec /usr/bin/open '{launcher}'\n")
        self.assertIn(f"  {menu}\n", message)
        # Something of the user's own with that name is left alone.
        link.unlink()
        link.write_text("mine", encoding="utf-8")
        worked, message = self.make("darwin")
        self.assertTrue(worked)
        self.assertEqual(link.read_text(encoding="utf-8"), "mine")
        self.assertNotIn(str(link), message)

    def test_from_the_command_line(self):
        with mock.patch.multiple(arxiver, load_config=lambda: self.cfg), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch("builtins.print") as printed:
            self.assertEqual(arxiver.main(["icon"]), arxiver.EX_OK)
        self.assertIn("arXiver's icon is made:", printed.call_args[0][0])
        self.assertTrue((self.desktop / "arXiver.desktop").exists())


class SchedulerFiles(unittest.TestCase):
    COMMAND = ["/home/a b/.local/bin/uv", "run", "--script",
               "/home/a b/My $Docs 100%/arxiver.py", "run", "--scheduled"]

    def test_systemd_quoting(self):
        service, timer = arxiver._systemd_units(self.COMMAND)
        self.assertIn('ExecStart="/home/a b/.local/bin/uv" "run" "--script" '
                      '"/home/a b/My $$Docs 100%%/arxiver.py" "run" '
                      '"--scheduled"', service)
        self.assertIn("OnCalendar=*-*-* *:00:00", timer)

    def test_windows_task_is_well_formed(self):
        import xml.etree.ElementTree as ET
        command = [r"C:\Users\A & B\.local\bin\uvw.exe", "run",
                   "--gui-script", r"C:\Users\A & B\Documents\arXiver <1>"
                   r"\arxiver.py", "run", "--scheduled"]
        text = arxiver._windows_task_xml(command)
        root = ET.fromstring(text.split("?>", 1)[1])
        ns = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
        self.assertEqual(root.find(f"{ns}Actions/{ns}Exec/{ns}Command").text,
                         command[0])
        self.assertEqual(
            root.find(f"{ns}Actions/{ns}Exec/{ns}Arguments").text,
            r'run --gui-script "C:\Users\A & B\Documents\arXiver <1>'
            r'\arxiver.py" run --scheduled')


if __name__ == "__main__":
    unittest.main()
