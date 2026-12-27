"""Tests for the parts of arXiver that need no network.

Run from the arXiver folder:  python3 -m unittest discover -s tests
"""

import datetime
import email.message
import io
import json
import os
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


def shipped_config():
    return arxiver.load_config(Path(arxiver.__file__).parent / "config.toml")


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
        self.assertTrue(prompt.rstrip().endswith('"This paper discusses".'))

    def test_author_matching(self):
        match = arxiver._author_matches
        self.assertTrue(match("C. Monroe", "Christopher Monroe"))
        self.assertTrue(match("Clemens M. Löschnauer", "C. M. Loschnauer"))
        self.assertFalse(match("C. Monroe", "Marilyn Monroe"))
        self.assertFalse(match("R. Islam", "Rajibul Islamov"))


class Settings(unittest.TestCase):
    def raw(self):
        path = Path(arxiver.__file__).parent / "config.toml"
        return tomllib.loads(path.read_text(encoding="utf-8"))

    def test_shipped_config_loads(self):
        cfg = shipped_config()
        self.assertEqual(cfg.arxiv_categories, ["quant-ph"])
        self.assertEqual(len(cfg.categories), 5)
        self.assertEqual(cfg.format, "html")
        self.assertEqual(cfg.max_catchup_days, 14)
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
        self.assertIn("provider", broken(
            lambda raw: raw["ai"].update(provider="claude")))
        self.assertIn("effort", broken(
            lambda raw: raw["anthropic"].update(effort="lots")))
        self.assertIn("[anthropic] model", broken(
            lambda raw: raw["anthropic"].update(model=" ")))

    def test_changing_the_rules_changes_the_cache_key(self):
        raw = self.raw()
        before = arxiver.Config(raw).prompt_hash
        raw["category"][0]["rule"] += " And neutral atoms."
        self.assertNotEqual(before, arxiver.Config(raw).prompt_hash)

    def test_bom_from_notepad_is_accepted(self):
        import tempfile
        text = (Path(arxiver.__file__).parent / "config.toml").read_text(
            encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text(text, encoding="utf-8-sig")
            self.assertEqual(arxiver.load_config(path).format, "html")


def config_for(provider, **anthropic):
    path = Path(arxiver.__file__).parent / "config.toml"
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
        self.assertIn("This paper discusses gates.", page)
        self.assertNotIn("TRAPPED-IONS\n", page)
        self.assertIn('<span class="badge">Chris Monroe</span>', page)
        # The two catch-all categories start folded shut.
        self.assertEqual(page.count('<details class="section"'), 6)
        self.assertEqual(page.count('" open>'), 4)
        page.encode("ascii")  # the page itself is plain ASCII here

    def test_sections_follow_the_settings(self):
        raw = tomllib.loads((Path(arxiver.__file__).parent /
                             "config.toml").read_text(encoding="utf-8"))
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
        self.assertEqual(headings, ["Groups I track",
                                    "Tweezers &amp; lattices", "REST"])
        self.assertIn("<h1>Atoms &amp; light</h1>", page)
        self.assertIn("* Groups I track (0)", arxiver.build_org(cfg, digest))

    def test_org(self):
        cfg = shipped_config()
        text = arxiver.build_org(cfg, self.digest(cfg))
        self.assertIn("** Trapped-ion papers (1)", text)
        self.assertIn(":ARXIV_ID: 2612.41438v1", text)
        self.assertIn("*** Chris Monroe: Gates <for> qudits & more", text)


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
