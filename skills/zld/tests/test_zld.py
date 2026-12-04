"""Offline unit tests for the zld helper.

Nothing here runs zlib, brew, or the network.  The helper is loaded by file
path so the skill does not need to be installed as a package.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


HELPER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "zld.py"
SPEC = importlib.util.spec_from_file_location("_zld_under_test", HELPER_PATH)
if SPEC is None or SPEC.loader is None:  # pragma: no cover - import machinery guard
    raise ImportError(f"Cannot load helper from {HELPER_PATH}")
zld = importlib.util.module_from_spec(SPEC)
sys.modules["_zld_under_test"] = zld

# Importing the helper must itself be inert.  Patching subprocess here turns an
# accidental import-time command into a deterministic test collection failure.
with mock.patch(
    "subprocess.run",
    side_effect=AssertionError("helper executed a command while being imported"),
):
    SPEC.loader.exec_module(zld)


def candidate(
    *,
    book_id: str,
    name: str = "Pride and Prejudice",
    authors: tuple[str, ...] = ("Jane Austen",),
    extension: str = "epub",
    size: str = "1 MB",
    confidence: float = 0.95,
) -> object:
    return zld.Candidate(
        book_id=book_id,
        name=name,
        authors=authors,
        extension=extension,
        size=size,
        size_bytes=zld.parse_size(size),
        confidence=confidence,
    )


def fake_runner(*results: object) -> SimpleNamespace:
    """A runner whose run() returns the given CommandResults in order."""

    return SimpleNamespace(run=mock.Mock(side_effect=list(results)))


def saving_runner(*saves: tuple[Path, str]) -> SimpleNamespace:
    """A runner that writes each file, then reports it the way the CLI does.

    The real `Saved to:` line is a display line: it abbreviates the home folder
    and can name the work rather than the file, so each save is given as the
    path actually written plus the string the CLI prints for it.
    """

    queue = list(saves)

    def run(*_args: object, **_kwargs: object) -> object:
        written, reported = queue.pop(0)
        written.write_bytes(b"downloaded")
        return zld.CommandResult(0, f"Saved to: {reported} (1 bytes)", "")

    return SimpleNamespace(run=mock.Mock(side_effect=run))


def session(runner: object, secrets: tuple[str, ...] = ()) -> object:
    return zld.Session(runner, {"ZLIB_DOMAIN": "https://z-lib.gd"}, secrets)


class ParseSizeTests(unittest.TestCase):
    def test_binary_units_and_decimal_values(self) -> None:
        self.assertEqual(zld.parse_size("398 KB"), 398 * 1024)
        self.assertLessEqual(abs(zld.parse_size("2.28 MB") - int(2.28 * 1024**2)), 1)
        self.assertEqual(zld.parse_size("1.5 GiB"), int(1.5 * 1024**3))
        self.assertEqual(zld.parse_size("1,024 bytes"), 1024)
        self.assertEqual(zld.parse_size(4096), 4096)

    def test_unknown_or_malformed_sizes_sort_as_missing(self) -> None:
        for value in (None, "", "unknown", "12 elephants", "-4 MB"):
            with self.subTest(value=value):
                self.assertIsNone(zld.parse_size(value))


class InputParsingTests(unittest.TestCase):
    def test_title_and_optional_author(self) -> None:
        parsed = zld.parse_entry("  Pride and Prejudice :: Jane Austen  ")
        self.assertEqual(parsed.title, "Pride and Prejudice")
        self.assertEqual(parsed.author, "Jane Austen")
        self.assertEqual(str(parsed), "Pride and Prejudice :: Jane Austen")

        title_only = zld.parse_entry("The Odyssey: A New Translation, Revised")
        self.assertEqual(title_only.title, "The Odyssey: A New Translation, Revised")
        self.assertEqual(title_only.author, "")
        self.assertEqual(str(title_only), "The Odyssey: A New Translation, Revised")

    def test_only_first_double_colon_is_the_delimiter(self) -> None:
        parsed = zld.parse_entry("A Title :: An Author :: An Editor")
        self.assertEqual(parsed.title, "A Title")
        self.assertEqual(parsed.author, "An Author :: An Editor")

    def test_empty_or_missing_title_is_rejected(self) -> None:
        for value in ("", "   ", " :: Jane Austen"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    zld.parse_entry(value)

    def test_parse_requests_skips_blank_lines_and_a_leading_bom(self) -> None:
        requests = zld.parse_requests(
            "﻿Emma :: Jane Austen\n\n   \nPersuasion :: Jane Austen\nMansfield Park\n"
        )
        self.assertEqual(
            [request.title for request in requests],
            ["Emma", "Persuasion", "Mansfield Park"],
        )

    def test_parse_requests_fails_loudly_on_empty_or_bad_input(self) -> None:
        with self.assertRaises(zld.ZldError):
            zld.parse_requests("\n\n")
        with self.assertRaises(zld.ZldError):
            zld.parse_requests("Emma :: Jane Austen\n :: Nobody\n")


class NormalizationAndScoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = zld.parse_entry("Pride and Prejudice :: Jane Austen")

    def test_normalization_is_case_and_punctuation_insensitive(self) -> None:
        self.assertEqual(
            zld.normalize_text("  PRIDE—AND PREJUDICE!!! "),
            zld.normalize_text("Pride & Prejudice"),
        )
        self.assertEqual(zld.normalize_text("百年孤独"), "百年孤独")

    def test_exact_candidate_passes_and_normalizes_author_shapes(self) -> None:
        scored = zld.score_candidate(
            self.request,
            {
                "id": "123:abc",
                "name": "Pride & Prejudice",
                "authors": "Jane Austen; J. Doe",
                "extension": ".EPUB",
                "size": "398 KB",
            },
        )
        self.assertIsNotNone(scored)
        assert scored is not None
        self.assertEqual(scored.book_id, "123:abc")
        self.assertEqual(scored.authors, ("Jane Austen", "J. Doe"))
        self.assertEqual(scored.extension, "epub")
        self.assertGreaterEqual(scored.confidence, 0.95)

    def test_wrong_author_and_unrelated_title_are_rejected(self) -> None:
        wrong_author = zld.score_candidate(
            self.request,
            {"id": "1:a", "name": "Pride and Prejudice", "authors": ["Completely Different"],
             "extension": "epub", "size": "1 MB"},
        )
        unrelated = zld.score_candidate(
            self.request,
            {"id": "2:b", "name": "Gardening for Beginners", "authors": ["Jane Austen"],
             "extension": "epub", "size": "1 MB"},
        )
        self.assertIsNone(wrong_author)
        self.assertIsNone(unrelated)

    def test_unrequested_derivative_is_rejected(self) -> None:
        for title in (
            "Pride and Prejudice Study Guide",
            "Pride and Prejudice: Summary and Analysis",
            "Pride and Prejudice Workbook",
        ):
            with self.subTest(title=title):
                self.assertIsNone(
                    zld.score_candidate(
                        self.request,
                        {"id": "9:z", "name": title, "authors": ["Jane Austen"],
                         "extension": "epub", "size": "200 KB"},
                    )
                )

    def test_requested_derivative_marker_is_not_automatically_rejected(self) -> None:
        request = zld.parse_entry("Pride and Prejudice Study Guide :: Jane Austen")
        scored = zld.score_candidate(
            request,
            {"id": "10:y", "name": "Pride and Prejudice Study Guide", "authors": ["Jane Austen"],
             "extension": "pdf", "size": "2 MB"},
        )
        self.assertIsNotNone(scored)


class CandidateChoiceAndFallbackTests(unittest.TestCase):
    def test_no_candidates_means_no_match(self) -> None:
        self.assertEqual(zld.choose_candidate([]), ("no-match", None, ""))

    def test_same_work_uses_size_as_tiebreaker(self) -> None:
        larger = candidate(book_id="1:a", size="2 MB", confidence=0.96)
        smaller = candidate(book_id="2:b", size="400 KB", confidence=0.94)
        state, selected, detail = zld.choose_candidate([larger, smaller])
        self.assertEqual(state, "matched")
        self.assertEqual(selected, smaller)
        self.assertEqual(detail, "")

    def test_close_materially_different_hits_are_ambiguous(self) -> None:
        first = candidate(book_id="1:a", confidence=0.95)
        second = candidate(
            book_id="2:b", name="Pride and Prejudice Illustrated Edition", confidence=0.93
        )
        state, selected, detail = zld.choose_candidate([first, second])
        self.assertEqual(state, "ambiguous")
        self.assertIsNone(selected)
        self.assertIn("Pride and Prejudice", detail)

    def test_candidate_outside_ambiguity_band_does_not_block_best_match(self) -> None:
        best = candidate(book_id="1:a", confidence=0.96)
        distant = candidate(
            book_id="2:b", name="Pride and Prejudice Illustrated Edition", confidence=0.80
        )
        state, selected, _ = zld.choose_candidate([distant, best])
        self.assertEqual(state, "matched")
        self.assertEqual(selected, best)

    def test_typo_variants_of_one_title_are_the_same_work(self) -> None:
        clean = candidate(
            book_id="1:a", name="Behave: The Biology of Humans at Our Best and Worst",
            authors=("Robert M. Sapolsky",), size="4 MB", confidence=0.99,
        )
        typo = candidate(
            book_id="2:b", name="Behave: The biology of Humans at our Best and Worse",
            authors=("Robert M. Sapolsky",), size="9 MB", confidence=0.975,
        )
        state, selected, detail = zld.choose_candidate([clean, typo])
        self.assertEqual(state, "matched")
        self.assertEqual(selected, clean)
        self.assertEqual(detail, "")

    def test_reordered_author_names_are_the_same_work(self) -> None:
        first = candidate(book_id="1:a", authors=("Austen, Jane",), confidence=0.95)
        second = candidate(book_id="2:b", authors=("Jane Austen",), confidence=0.94)
        state, _, _ = zld.choose_candidate([first, second])
        self.assertEqual(state, "matched")

    def test_differing_volume_numbers_stay_ambiguous(self) -> None:
        first = candidate(book_id="1:a", name="The Art of War Volume 1", confidence=0.95)
        second = candidate(book_id="2:b", name="The Art of War Volume 2", confidence=0.94)
        state, selected, detail = zld.choose_candidate([first, second])
        self.assertEqual(state, "ambiguous")
        self.assertIsNone(selected)
        self.assertIn("Volume 2", detail)

    def test_missing_author_metadata_does_not_merge_into_a_named_work(self) -> None:
        named = candidate(book_id="1:a", authors=("Jane Austen",), confidence=0.95)
        anonymous = candidate(book_id="2:b", authors=(), confidence=0.94)
        state, selected, _ = zld.choose_candidate([named, anonymous])
        self.assertEqual(state, "ambiguous")
        self.assertIsNone(selected)

    def test_format_fallback_stops_at_first_gated_tier(self) -> None:
        request = zld.parse_entry("Pride and Prejudice :: Jane Austen")
        mobi = candidate(book_id="7:m", extension="mobi")

        def fake_search(_session: object, actual: object, extension: str) -> list[object]:
            self.assertIs(actual, request)
            return [mobi] if extension == "mobi" else []

        with mock.patch.object(zld, "search", side_effect=fake_search) as search:
            outcome = zld.resolve_one(object(), request)

        self.assertEqual(outcome.status, "resolved")
        self.assertEqual(outcome.candidate, mobi)
        self.assertEqual([call.args[2] for call in search.call_args_list], ["epub", "mobi"])

    def test_ambiguous_earlier_tier_does_not_fall_through(self) -> None:
        request = zld.parse_entry("Pride and Prejudice :: Jane Austen")
        epub_hits = [
            candidate(book_id="1:a", confidence=0.95),
            candidate(book_id="2:b", name="Pride and Prejudice Illustrated Edition", confidence=0.94),
        ]
        with mock.patch.object(zld, "search", return_value=epub_hits) as search:
            outcome = zld.resolve_one(object(), request)

        self.assertEqual(outcome.status, "skipped-ambiguous")
        self.assertEqual(search.call_count, 1)

    def test_search_failure_is_a_failed_row_not_a_crash(self) -> None:
        request = zld.parse_entry("Pride and Prejudice :: Jane Austen")
        with mock.patch.object(zld, "search", side_effect=zld.ZldError("boom")):
            outcome = zld.resolve_one(object(), request)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.detail, "boom")


class SessionTests(unittest.TestCase):
    def test_run_prepends_zlib_and_forwards_env_and_timeout(self) -> None:
        runner = fake_runner(zld.CommandResult(0, "ok", ""))
        result = session(runner).run("profile", "--json", timeout=7)
        self.assertEqual(result.stdout, "ok")
        runner.run.assert_called_once_with(
            ["zlib", "profile", "--json"], env={"ZLIB_DOMAIN": "https://z-lib.gd"}, timeout=7
        )

    def test_json_failure_is_redacted(self) -> None:
        password = "never-show-this"
        runner = fake_runner(zld.CommandResult(1, "", f"denied for {password}"))
        with self.assertRaises(zld.ZldError) as caught:
            session(runner, (password,)).json("search", "x", label="Search", timeout=1)
        self.assertIn("Search failed", str(caught.exception))
        self.assertNotIn(password, str(caught.exception))

    def test_json_rejects_invalid_json(self) -> None:
        runner = fake_runner(zld.CommandResult(0, "not json", ""))
        with self.assertRaises(zld.ZldError) as caught:
            session(runner).json("search", "x", label="Search", timeout=1)
        self.assertIn("invalid JSON", str(caught.exception))

    def test_rows_pins_the_shape_and_fails_loudly_otherwise(self) -> None:
        self.assertEqual(
            zld._rows({"books": [{"id": "1"}, "junk", 3]}, "books", "zlib search"),
            [{"id": "1"}],
        )
        for payload in ([{"id": "1"}], {"results": []}, {"books": "nope"}, None):
            with self.subTest(payload=payload):
                with self.assertRaises(zld.ZldError):
                    zld._rows(payload, "books", "zlib search")

    def test_search_uses_pinned_cli_arguments_and_filters_by_extension(self) -> None:
        payload = {
            "books": [
                {"id": "1:a", "name": "Pride and Prejudice", "authors": ["Jane Austen"],
                 "extension": "epub", "size": "1 MB"},
                {"id": "2:b", "name": "Pride and Prejudice", "authors": ["Jane Austen"],
                 "extension": "pdf", "size": "5 MB"},
                {"id": "1:a", "name": "Pride and Prejudice", "authors": ["Jane Austen"],
                 "extension": "epub", "size": "1 MB"},
            ],
            "page": 1,
            "total_pages": 1,
        }
        runner = fake_runner(zld.CommandResult(0, json.dumps(payload), ""))
        request = zld.parse_entry("Pride and Prejudice :: Jane Austen")
        found = zld.search(session(runner), request, "epub")
        self.assertEqual([item.book_id for item in found], ["1:a"])
        self.assertEqual(
            runner.run.call_args.args[0],
            ["zlib", "search", "Pride and Prejudice Jane Austen", "--ext", "epub",
             "--json", "-n", zld.SEARCH_RESULTS],
        )


class DomainValidationAndCacheTests(unittest.TestCase):
    def test_bare_https_origins_are_normalized(self) -> None:
        self.assertEqual(zld.validate_domain(" https://Z-LIB.GD/ "), "https://z-lib.gd")
        self.assertEqual(zld.validate_domain("https://api.z-library.ec."), "https://api.z-library.ec")

    def test_non_origin_values_are_rejected(self) -> None:
        for value in (
            "",
            "z-lib.gd",
            "http://z-lib.gd",
            "https://user:pass@z-lib.gd",
            "https://z-lib.gd:443",
            "https://z-lib.gd/eapi/info/domains",
            "https://z-lib.gd?next=evil",
            "https://z-lib.gd#fragment",
            "https://[not-an-ip",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    zld.validate_domain(value)

    def test_cache_is_ttl_bound_proxy_bound_and_does_not_store_proxy_secret(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "domain.json"
            cache = zld.DomainCache(path, ttl_seconds=1800)
            proxy = "http://proxy-user:proxy-password@127.0.0.1:6152"
            cache.save("https://z-lib.gd", proxy, now=1000.0)

            self.assertEqual(cache.load(proxy, now=1500.0), "https://z-lib.gd")
            self.assertIsNone(cache.load("http://different:6152", now=1500.0))
            self.assertIsNone(cache.load(proxy, now=3000.1))
            self.assertIsNone(cache.load(proxy, now=999.0))
            self.assertNotIn(proxy, path.read_text(encoding="utf-8"))
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_malformed_cache_entry_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "domain.json"
            cache = zld.DomainCache(path, ttl_seconds=1800)
            for payload in ("{not json", json.dumps({"timestamp": 1000.0}),
                            json.dumps({"timestamp": 1000.0, "domain": "http://plain",
                                        "proxy_key": zld._proxy_key("")})):
                with self.subTest(payload=payload):
                    path.write_text(payload, encoding="utf-8")
                    self.assertIsNone(cache.load("", now=1001.0))

    def test_cache_write_failure_is_a_sanitized_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            blocker = Path(temporary) / "not-a-directory"
            blocker.write_text("occupied", encoding="utf-8")
            cache = zld.DomainCache(blocker / "domain.json")
            with self.assertRaises(zld.ZldError) as caught:
                cache.save("https://z-lib.gd", "")
        self.assertIn("Cannot write state file", str(caught.exception))
        self.assertNotIsInstance(caught.exception, OSError)


class EnvironmentAndRedactionTests(unittest.TestCase):
    def test_env_parser_accepts_only_known_literal_keys(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker = root / "must-not-exist"
            env_path = root / ".env"
            literal = f"$(touch {marker})"
            env_path.write_text(
                "# comment\n"
                "EMAIL=reader@example.com\n"
                f"PASSWORD='{literal}'\n"
                "export ZLIB_PROXY=\"http://127.0.0.1:6152\"\n"
                "ZLIB_DOMAIN=https://z-lib.gd\n"
                "UNRELATED=ignored\n"
                "MALFORMED\n",
                encoding="utf-8",
            )
            parsed = zld.parse_env_file(env_path)

            self.assertEqual(parsed["EMAIL"], "reader@example.com")
            self.assertEqual(parsed["PASSWORD"], literal)
            self.assertEqual(parsed["ZLIB_PROXY"], "http://127.0.0.1:6152")
            self.assertNotIn("UNRELATED", parsed)
            self.assertNotIn("ZLIB_DOMAIN", parsed, "the helper picks the domain itself")
            self.assertFalse(marker.exists(), "dotenv contents must never execute")

    def test_missing_env_file_is_empty_and_real_environment_wins(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / ".env"
            self.assertEqual(zld.parse_env_file(path), {})
            path.write_text("EMAIL=file@example.com\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"EMAIL": "process@example.com"}, clear=False):
                loaded = zld.load_config(path)
            self.assertEqual(loaded["EMAIL"], "process@example.com")

    def test_subprocess_environment_drops_credentials_and_unrelated_tokens(self) -> None:
        parent = {
            "HOME": "/Users/example",
            "PATH": "/usr/bin:/bin",
            "LC_CTYPE": "UTF-8",
            "EMAIL": "reader@example.com",
            "PASSWORD": "never-forward-this",
            "AWS_SECRET_ACCESS_KEY": "also-never-forward-this",
            "ZLIB_PROXY": "http://parent-proxy.invalid:8080",
        }
        with mock.patch.dict(os.environ, parent, clear=True):
            safe = zld.safe_runtime_environment()
            child = zld.child_environment(
                {"EMAIL": parent["EMAIL"], "PASSWORD": parent["PASSWORD"],
                 "ZLIB_PROXY": "http://127.0.0.1:6152", "ZLIB_DOWNLOAD_RETRIES": "4"},
                "https://z-lib.gd",
            )

        self.assertEqual(safe["HOME"], "/Users/example")
        self.assertEqual(safe["PATH"], "/usr/bin:/bin")
        self.assertEqual(safe["LC_CTYPE"], "UTF-8")
        for key in ("EMAIL", "PASSWORD", "AWS_SECRET_ACCESS_KEY", "ZLIB_PROXY"):
            with self.subTest(key=key):
                self.assertNotIn(key, safe)
        self.assertNotIn("EMAIL", child)
        self.assertNotIn("PASSWORD", child)
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", child)
        self.assertEqual(child["ZLIB_DOMAIN"], "https://z-lib.gd")
        self.assertEqual(child["ZLIB_PROXY"], "http://127.0.0.1:6152")
        self.assertEqual(child["ZLIB_DOWNLOAD_RETRIES"], "4")

    def test_redaction_removes_credentials_proxy_userinfo_and_ansi(self) -> None:
        password = "correct-horse-battery-staple"
        email = "reader@example.com"
        raw = (
            "\x1b[31mfailed\x1b[0m "
            f"--email {email} --password={password} "
            "via http://proxy-user:proxy-pass@127.0.0.1:6152"
        )
        cleaned = zld.redact(raw, (email, password))
        for secret in (email, password, "proxy-user", "proxy-pass", "\x1b[31m"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, cleaned)
        self.assertIn("[REDACTED]", cleaned)


class CommandRunnerTests(unittest.TestCase):
    def test_runner_passes_an_argv_list_with_shell_disabled(self) -> None:
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="ok", stderr="")
        raw_argument = "$(touch /tmp/zld-test-must-not-exist)"
        argv = ["zlib", "search", raw_argument, "--json"]
        with mock.patch.object(zld.subprocess, "run", return_value=completed) as run:
            result = zld.CommandRunner().run(argv, env={"ZLIB_DOMAIN": "https://z-lib.gd"}, timeout=7)

        self.assertEqual(result, zld.CommandResult(0, "ok", ""))
        positional, keyword = run.call_args
        self.assertEqual(positional, (argv,))
        self.assertIsInstance(positional[0], list)
        self.assertIs(keyword["shell"], False)
        self.assertIs(keyword["check"], False)
        self.assertIs(keyword["text"], True)
        self.assertEqual(keyword["stdout"], subprocess.PIPE)
        self.assertEqual(keyword["stderr"], subprocess.PIPE)
        self.assertEqual(keyword["timeout"], 7)
        self.assertEqual(keyword["env"], {"ZLIB_DOMAIN": "https://z-lib.gd"})

    def test_runner_errors_do_not_render_sensitive_trailing_arguments(self) -> None:
        password = "never-print-this-password"
        with mock.patch.object(zld.subprocess, "run", side_effect=FileNotFoundError("missing")):
            with self.assertRaises(zld.ZldError) as caught:
                zld.CommandRunner().run(["missing-zlib", "--password", password])
        message = str(caught.exception)
        self.assertIn("missing-zlib", message)
        self.assertNotIn(password, message)


class DomainSelectionTests(unittest.TestCase):
    DOCTOR = json.dumps(
        [
            {"domain": "https://z-library.ec", "status": "diamwall_blocked", "detail": "403"},
            {"domain": "https://1lib.sk/", "status": "healthy", "detail": ""},
            {"domain": "https://z-lib.gd", "status": "healthy", "detail": ""},
        ]
    )

    def test_first_healthy_doctor_row_wins_and_is_cached_without_the_proxy_secret(self) -> None:
        runner = fake_runner(zld.CommandResult(0, self.DOCTOR, ""))
        with tempfile.TemporaryDirectory() as temporary:
            cache = zld.DomainCache(Path(temporary) / "domain.json")
            winner = zld.pick_domain(
                runner, {"ZLIB_PROXY": "http://user:secret@127.0.0.1:6152"}, cache
            )
            cached = cache.path.read_text(encoding="utf-8")

        self.assertEqual(winner, "https://1lib.sk")
        self.assertNotIn("secret", cached)
        self.assertEqual(runner.run.call_count, 1)
        argv = runner.run.call_args.args[0]
        self.assertEqual(argv[:4], ["zlib", "doctor", "--eapi", "--json"])
        self.assertIn("--proxy", argv)

    def test_cached_domain_skips_the_probe(self) -> None:
        runner = SimpleNamespace(run=mock.Mock(side_effect=AssertionError("must not probe")))
        with tempfile.TemporaryDirectory() as temporary:
            cache = zld.DomainCache(Path(temporary) / "domain.json")
            cache.save("https://z-lib.gd", "")
            self.assertEqual(zld.pick_domain(runner, {}, cache), "https://z-lib.gd")
        runner.run.assert_not_called()

    def test_no_healthy_domain_and_unexpected_shapes_are_errors(self) -> None:
        for stdout in (
            '[{"domain":"https://z-lib.gd","status":"network_error"}]',
            '[{"domain":"http://z-lib.gd","status":"healthy"}]',
            '{"domains":[{"domain":"https://z-lib.gd","status":"healthy"}]}',
            "[]",
        ):
            with self.subTest(stdout=stdout):
                runner = fake_runner(zld.CommandResult(0, stdout, ""))
                with tempfile.TemporaryDirectory() as temporary:
                    cache = zld.DomainCache(Path(temporary) / "domain.json")
                    with self.assertRaises(zld.ZldError):
                        zld.pick_domain(runner, {}, cache)

    def test_probe_receives_only_the_sanitized_environment(self) -> None:
        runner = fake_runner(zld.CommandResult(0, self.DOCTOR, ""))
        parent = {
            "HOME": "/Users/example",
            "PATH": "/usr/bin:/bin",
            "EMAIL": "reader@example.com",
            "PASSWORD": "never-forward-this",
            "SERVICE_TOKEN": "never-forward-this-either",
        }
        with tempfile.TemporaryDirectory() as temporary:
            cache = zld.DomainCache(Path(temporary) / "domain.json")
            with mock.patch.dict(os.environ, parent, clear=True):
                zld.pick_domain(runner, {"EMAIL": parent["EMAIL"], "PASSWORD": parent["PASSWORD"]}, cache)

        environment = runner.run.call_args.kwargs["env"]
        self.assertEqual(environment["HOME"], "/Users/example")
        self.assertEqual(environment["PATH"], "/usr/bin:/bin")
        for key in ("EMAIL", "PASSWORD", "SERVICE_TOKEN"):
            self.assertNotIn(key, environment)


class LoginTests(unittest.TestCase):
    CONFIG = {"EMAIL": "reader@example.com", "PASSWORD": "secret"}

    def test_authenticated_profile_skips_login(self) -> None:
        runner = fake_runner(zld.CommandResult(0, '{"daily_remaining": 8, "daily_allowed": 10}', ""))
        account = zld.ensure_login(session(runner), self.CONFIG, "https://z-lib.gd")
        self.assertEqual(account["daily_remaining"], 8)
        self.assertEqual(runner.run.call_count, 1)
        self.assertEqual(runner.run.call_args.args[0], ["zlib", "profile", "--json"])

    def test_login_is_attempted_once_and_failure_is_redacted(self) -> None:
        email, password = self.CONFIG["EMAIL"], "never-show-this"
        runner = fake_runner(
            zld.CommandResult(1, "", "Not logged in"),
            zld.CommandResult(1, "", f"login failed for {email} using {password}"),
        )
        with self.assertRaises(zld.ZldError) as caught:
            zld.ensure_login(
                session(runner, (email, password)),
                {"EMAIL": email, "PASSWORD": password},
                "https://z-lib.gd",
            )
        self.assertEqual(runner.run.call_count, 2)
        self.assertNotIn(email, str(caught.exception))
        self.assertNotIn(password, str(caught.exception))

    def test_successful_login_is_verified_without_retry(self) -> None:
        runner = fake_runner(
            zld.CommandResult(1, "", "Not logged in"),
            zld.CommandResult(0, "Logged in", ""),
            zld.CommandResult(0, '{"daily_remaining": 8}', ""),
        )
        zld.ensure_login(session(runner), self.CONFIG, "https://z-lib.gd")
        commands = [call.args[0][1] for call in runner.run.call_args_list]
        self.assertEqual(commands, ["profile", "login", "profile"])
        login_argv = runner.run.call_args_list[1].args[0]
        self.assertEqual(login_argv[:5], ["zlib", "login", "--eapi", "--domain", "https://z-lib.gd"])

    def test_missing_credentials_without_a_session_is_an_error(self) -> None:
        runner = fake_runner(zld.CommandResult(1, "", "Not logged in"))
        with self.assertRaises(zld.ZldError) as caught:
            zld.ensure_login(session(runner), {}, "https://z-lib.gd")
        self.assertIn("EMAIL/PASSWORD", str(caught.exception))
        self.assertEqual(runner.run.call_count, 1)


class DownloadTests(unittest.TestCase):
    def test_existing_file_matches_cli_naming_but_not_derivatives(self) -> None:
        exact = candidate(book_id="1:a", name="Pride and Prejudice", authors=("Jane Austen", "J. Doe"))
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary)
            for name in (
                "Pride and Prejudice Study Guide (Jane Austen).epub",
                "Pride and Prejudice (Jane Austen).pdf",
            ):
                (destination / name).write_bytes(b"not the requested epub")
            self.assertIsNone(zld.existing_file(exact, destination))

            for name in (
                "Pride & Prejudice.epub",
                "Pride and Prejudice (Jane Austen).epub",
                "Pride and Prejudice (Jane Austen, J. Doe).EPUB",
            ):
                with self.subTest(name=name):
                    saved = destination / name
                    saved.write_bytes(b"the requested work")
                    self.assertEqual(zld.existing_file(exact, destination), saved)
                    saved.unlink()

    def test_downloads_are_sequential_skip_existing_and_pause_between_attempts(self) -> None:
        outcomes = [
            zld.Outcome(zld.parse_entry("Pride and Prejudice :: Jane Austen"), "resolved",
                        candidate(book_id="1:a")),
            zld.Outcome(zld.parse_entry("Emma :: Jane Austen"), "resolved",
                        candidate(book_id="2:b", name="Emma", size="500 KB")),
            zld.Outcome(zld.parse_entry("Persuasion :: Jane Austen"), "skipped-no-match"),
            zld.Outcome(zld.parse_entry("Emma again :: Jane Austen"), "resolved",
                        candidate(book_id="2:b", name="Emma", size="500 KB")),
            zld.Outcome(zld.parse_entry("Northanger Abbey :: Jane Austen"), "resolved",
                        candidate(book_id="4:d", name="Northanger Abbey", size="600 KB")),
        ]
        sleep = mock.Mock()
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "books"
            destination.mkdir()
            (destination / "Pride and Prejudice (Jane Austen).epub").write_bytes(b"already here")
            abbey = destination / "Northanger Abbey (Jane Austen).epub"
            runner = saving_runner(
                # the CLI writes a clean name but reports the work under `~`
                (destination / "Emma.epub", "~/zld-books/Emma (Jane Austen).epub"),
                # an older CLI writes the parenthesised name it reports
                (abbey, str(abbey)),
            )
            zld.download_all(
                session(runner), outcomes, destination,
                sleep_fn=sleep, random_fn=lambda low, high: (low + high) / 2,
            )
            on_disk = sorted(item.name for item in destination.iterdir())

        self.assertEqual(
            [item.status for item in outcomes],
            ["skipped-existing", "downloaded", "skipped-no-match", "skipped-existing", "downloaded"],
        )
        self.assertEqual(
            on_disk,
            ["Emma.epub", "Northanger Abbey.epub", "Pride and Prejudice (Jane Austen).epub"],
        )
        self.assertIn("existing file", outcomes[0].detail)
        self.assertEqual(outcomes[1].detail, str(destination / "Emma.epub"))
        self.assertEqual(outcomes[4].detail, str(destination / "Northanger Abbey.epub"))
        self.assertEqual(outcomes[3].detail, "duplicate request in this batch")
        self.assertEqual(runner.run.call_count, 2)
        self.assertEqual(runner.run.call_args_list[0].args[0][:3], ["zlib", "download", "2:b"])
        self.assertEqual(runner.run.call_args_list[0].args[0][3], "-d")
        sleep.assert_called_once_with(sum(zld.DOWNLOAD_PAUSE) / 2)

    def test_download_failure_is_redacted_and_does_not_stop_the_batch(self) -> None:
        password = "never-show-this"
        outcomes = [
            zld.Outcome(zld.parse_entry("Emma"), "resolved", candidate(book_id="2:b", name="Emma")),
            zld.Outcome(zld.parse_entry("Persuasion"), "resolved",
                        candidate(book_id="3:c", name="Persuasion")),
        ]
        runner = fake_runner(
            zld.CommandResult(1, "", f"quota exceeded for --password {password}"),
            zld.CommandResult(0, "Saved to: /tmp/Persuasion.epub", ""),
        )
        with tempfile.TemporaryDirectory() as temporary:
            zld.download_all(
                session(runner, (password,)), outcomes, Path(temporary) / "books",
                sleep_fn=mock.Mock(), random_fn=lambda *_: 0.0,
            )
        self.assertEqual([item.status for item in outcomes], ["failed", "downloaded"])
        self.assertIn("download failed", outcomes[0].detail)
        self.assertNotIn(password, outcomes[0].detail)

    def test_uncreatable_destination_is_a_sanitized_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            blocker = Path(temporary) / "file"
            blocker.write_text("occupied", encoding="utf-8")
            with self.assertRaises(zld.ZldError) as caught:
                zld.download_all(session(fake_runner()), [], blocker / "books")
        self.assertIn("Cannot create destination", str(caught.exception))


class SavedFileTests(unittest.TestCase):
    WORK = None  # set per test; the helper needs a candidate to look the work up

    def test_a_reported_path_that_resolves_is_trusted(self) -> None:
        work = candidate(book_id="1:a", name="Emma")
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary)
            written = destination / "Emma (Jane Austen).epub"
            written.write_bytes(b"the work")
            found = zld.saved_file(f"Saved to: {written} (1 bytes)", work, destination)
            self.assertEqual(found, written)

    def test_a_reported_path_is_expanded_before_it_is_trusted(self) -> None:
        work = candidate(book_id="1:a", name="Emma")
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "books"
            destination.mkdir()
            written = destination / "Emma (Jane Austen).epub"
            written.write_bytes(b"the work")
            with mock.patch.dict(os.environ, {"HOME": temporary, "USERPROFILE": temporary}):
                found = zld.saved_file(
                    "Saved to: ~/books/Emma (Jane Austen).epub (1 bytes)", work, destination
                )
            self.assertEqual(found, written)

    def test_a_display_only_report_falls_back_to_the_work_on_disk(self) -> None:
        work = candidate(book_id="1:a", name="Emma", authors=("Jane Austen",))
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary)
            written = destination / "Emma.epub"
            written.write_bytes(b"the work")
            found = zld.saved_file(
                "Saved to: ~/zld-books/Emma (Jane Austen).epub (1 bytes)", work, destination
            )
            self.assertEqual(found, written)

    def test_no_report_and_no_file_is_no_path(self) -> None:
        work = candidate(book_id="1:a", name="Emma")
        with tempfile.TemporaryDirectory() as temporary:
            self.assertIsNone(zld.saved_file("nothing to parse", work, Path(temporary)))


class TidyNameTests(unittest.TestCase):
    STEMS = {
        "Learning How to Learn (Barbara Oakley)": "Learning How to Learn",
        "Emma (Penguin Classics) (Jane Austen)": "Emma",
        "Deep (Work (2nd))": "Deep",
        "Book - (Author)": "Book",
        "思考，快与慢（丹尼尔）": "思考，快与慢",
        "No parentheses here": "No parentheses here",
        "Unbalanced (author": "Unbalanced (author",
        "(Jane Austen)": "",
    }

    def test_parenthesised_groups_are_stripped_and_the_seam_closed(self) -> None:
        for stem, expected in self.STEMS.items():
            with self.subTest(stem=stem):
                self.assertEqual(zld.tidy_stem(stem), expected)

    def test_a_saved_file_is_renamed_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            saved = Path(temporary) / "Emma (Jane Austen).epub"
            saved.write_bytes(b"the work")
            path, note = zld.tidy_download(saved)
            self.assertEqual(path, Path(temporary) / "Emma.epub")
            self.assertEqual(note, "")
            self.assertEqual(path.read_bytes(), b"the work")
            self.assertFalse(saved.exists())

    def test_nothing_to_strip_leaves_the_file_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            for name in ("Emma.epub", "(Jane Austen).epub"):
                with self.subTest(name=name):
                    saved = Path(temporary) / name
                    saved.write_bytes(b"the work")
                    self.assertEqual(zld.tidy_download(saved), (saved, ""))
                    self.assertTrue(saved.is_file())

    def test_a_taken_name_is_declined_rather_than_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            occupied = Path(temporary) / "Emma.epub"
            occupied.write_bytes(b"someone else")
            saved = Path(temporary) / "Emma (Jane Austen).epub"
            saved.write_bytes(b"the work")
            path, note = zld.tidy_download(saved)
            self.assertEqual(path, saved)
            self.assertIn("already taken", note)
            self.assertEqual(occupied.read_bytes(), b"someone else")

    def test_an_impossible_rename_is_reported_not_raised(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "Ghost (Author).epub"
            path, note = zld.tidy_download(missing)
            self.assertEqual(path, missing)
            self.assertIn("rename failed", note)

    def test_a_tidied_file_is_recognized_on_the_next_run(self) -> None:
        work = candidate(book_id="1:a", name="Emma (Penguin Classics)", authors=("Jane Austen",))
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary)
            saved = destination / "Emma (Penguin Classics) (Jane Austen).epub"
            saved.write_bytes(b"the work")
            tidied, note = zld.tidy_download(saved)
            self.assertEqual((tidied.name, note), ("Emma.epub", ""))
            self.assertEqual(zld.existing_file(work, destination), tidied)


class ReportAndWorkflowTests(unittest.TestCase):
    def test_report_contains_every_request_and_escapes_pipes(self) -> None:
        first = zld.Outcome(zld.parse_entry("Title | One :: Author"), "skipped-no-match")
        second = zld.Outcome(zld.parse_entry("Title Two"), "failed", detail="network error")
        third = zld.Outcome(zld.parse_entry("Emma :: Jane Austen"), "resolved",
                            candidate(book_id="1:a", name="Emma", size="500 KB"))
        report = zld.render_report([first, second, third])
        self.assertIn("Title \\| One :: Author", report)
        self.assertIn("skipped-no-match", report)
        self.assertIn("failed — network error", report)
        self.assertIn("| Emma — Jane Austen | 500 KB | epub | 0.950 | resolved |", report)
        self.assertEqual(len(report.splitlines()), 5)

    def test_preflight_failure_becomes_a_complete_failed_report(self) -> None:
        requests = zld.parse_requests("Pride and Prejudice\nEmma :: Jane Austen\n")
        with mock.patch.object(zld, "preflight", side_effect=zld.ZldError("no healthy domain")):
            outcomes = zld.fetch(requests, None, runner=SimpleNamespace())
        self.assertEqual(len(outcomes), 2)
        self.assertTrue(all(item.status == "failed" for item in outcomes))
        self.assertTrue(all("no healthy domain" in item.detail for item in outcomes))

    def test_resolve_never_downloads_and_download_does(self) -> None:
        requests = zld.parse_requests("Emma :: Jane Austen\n")
        fake_session = object()
        resolved = zld.Outcome(requests[0], "resolved", candidate(book_id="1:a", name="Emma"))
        with mock.patch.object(zld, "preflight", return_value=fake_session), mock.patch.object(
            zld, "resolve_one", return_value=resolved
        ), mock.patch.object(zld, "download_all") as download_all:
            zld.fetch(requests, None, runner=SimpleNamespace())
            download_all.assert_not_called()
            zld.fetch(requests, Path("/tmp/books"), runner=SimpleNamespace())
            download_all.assert_called_once_with(fake_session, [resolved], Path("/tmp/books"))

    def test_destination_failure_marks_only_resolved_rows(self) -> None:
        requests = zld.parse_requests("Emma :: Jane Austen\nNothing\n")
        outcomes = [
            zld.Outcome(requests[0], "resolved", candidate(book_id="1:a", name="Emma")),
            zld.Outcome(requests[1], "skipped-no-match"),
        ]
        with mock.patch.object(zld, "preflight", return_value=object()), mock.patch.object(
            zld, "resolve_one", side_effect=outcomes
        ), mock.patch.object(zld, "download_all", side_effect=zld.ZldError("Cannot create destination")):
            result = zld.fetch(requests, Path("/nope"), runner=SimpleNamespace())
        self.assertEqual([item.status for item in result], ["failed", "skipped-no-match"])


class DoctorTests(unittest.TestCase):
    def test_ensure_cli_returns_existing_path_without_running_brew(self) -> None:
        with mock.patch.object(zld.shutil, "which", return_value="/opt/homebrew/bin/zlib"), \
                mock.patch.object(zld.subprocess, "run", side_effect=AssertionError("must not run")):
            self.assertEqual(zld.ensure_cli(), "/opt/homebrew/bin/zlib")

    def test_ensure_cli_installs_with_brew_when_missing(self) -> None:
        lookups = {"zlib": iter([None, "/opt/homebrew/bin/zlib"]), "brew": iter(["/opt/homebrew/bin/brew"])}
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        with mock.patch.object(zld.shutil, "which", side_effect=lambda name: next(lookups[name])), \
                mock.patch.object(zld.subprocess, "run", return_value=completed) as run, \
                mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(zld.ensure_cli(), "/opt/homebrew/bin/zlib")
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            [["brew", "tap", "heartleo/tap"], ["brew", "install", "heartleo/tap/zlib"]],
        )
        for call in run.call_args_list:
            self.assertIs(call.kwargs["shell"], False)

    def test_ensure_cli_fails_loudly_without_homebrew_or_on_install_failure(self) -> None:
        with mock.patch.object(zld.shutil, "which", return_value=None), \
                mock.patch.object(zld.subprocess, "run", side_effect=AssertionError("must not run")):
            with self.assertRaises(zld.ZldError) as caught:
                zld.ensure_cli()
        self.assertIn("Homebrew", str(caught.exception))

        lookups = {"zlib": iter([None]), "brew": iter(["/opt/homebrew/bin/brew"])}
        failed = subprocess.CompletedProcess(args=[], returncode=1)
        with mock.patch.object(zld.shutil, "which", side_effect=lambda name: next(lookups[name])), \
                mock.patch.object(zld.subprocess, "run", return_value=failed), \
                mock.patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(zld.ZldError) as caught:
                zld.ensure_cli()
        self.assertIn("brew tap heartleo/tap failed", str(caught.exception))

    def test_doctor_reports_every_check_and_exit_status(self) -> None:
        runner = fake_runner(zld.CommandResult(0, "zlib version 0.0.7\n", ""))
        stdout = io.StringIO()
        with mock.patch.object(zld, "ensure_cli", return_value="/opt/homebrew/bin/zlib"), \
                mock.patch.object(zld, "load_config", return_value={"EMAIL": "e", "PASSWORD": "p"}), \
                mock.patch.object(zld, "pick_domain", return_value="https://z-lib.gd"), \
                mock.patch.object(zld, "ensure_login",
                                  return_value={"daily_remaining": 8, "daily_allowed": 10}), \
                mock.patch("sys.stdout", new=stdout):
            self.assertEqual(zld.doctor(runner), 0)
        report = stdout.getvalue()
        for fragment in ("| zlib CLI | ok |", "zlib version 0.0.7", "| credentials | ok |",
                         "| domain | ok | https://z-lib.gd |", "| session | ok |", "8/10"):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, report)

        runner = fake_runner(zld.CommandResult(0, "zlib version 0.0.7\n", ""))
        stdout = io.StringIO()
        with mock.patch.object(zld, "ensure_cli", return_value="/opt/homebrew/bin/zlib"), \
                mock.patch.object(zld, "load_config", return_value={}), \
                mock.patch.object(zld, "pick_domain", return_value="https://z-lib.gd"), \
                mock.patch.object(zld, "ensure_login", side_effect=zld.ZldError("no session")), \
                mock.patch("sys.stdout", new=stdout):
            self.assertEqual(zld.doctor(runner), 1)
        report = stdout.getvalue()
        self.assertIn("| credentials | warn |", report)
        self.assertIn("| session | FAIL | no session |", report)

    def test_doctor_warns_when_the_daily_quota_is_spent(self) -> None:
        runner = fake_runner(zld.CommandResult(0, "zlib version 0.0.7\n", ""))
        stdout = io.StringIO()
        with mock.patch.object(zld, "ensure_cli", return_value="/opt/homebrew/bin/zlib"), \
                mock.patch.object(zld, "load_config", return_value={"EMAIL": "e", "PASSWORD": "p"}), \
                mock.patch.object(zld, "pick_domain", return_value="https://z-lib.gd"), \
                mock.patch.object(zld, "ensure_login",
                                  return_value={"daily_remaining": 0, "daily_allowed": 10}), \
                mock.patch("sys.stdout", new=stdout):
            self.assertEqual(zld.doctor(runner), 0, "a spent quota is a warning, not a failure")
        self.assertIn("| session | warn | authenticated; 0/10 downloads left today |", stdout.getvalue())

    def test_doctor_stops_at_a_missing_cli(self) -> None:
        runner = SimpleNamespace(run=mock.Mock(side_effect=AssertionError("must not run")))
        stdout = io.StringIO()
        with mock.patch.object(zld, "ensure_cli", side_effect=zld.ZldError("no brew")), \
                mock.patch("sys.stdout", new=stdout):
            self.assertEqual(zld.doctor(runner), 1)
        self.assertIn("| zlib CLI | FAIL | no brew |", stdout.getvalue())
        runner.run.assert_not_called()


class CliTests(unittest.TestCase):
    def test_parser_exposes_exactly_three_commands(self) -> None:
        parser = zld.build_parser()
        self.assertEqual(parser.parse_args(["doctor"]).command, "doctor")
        self.assertEqual(parser.parse_args(["resolve"]).command, "resolve")
        parsed = parser.parse_args(["download", "--dir", "~/Shelf"])
        self.assertEqual((parsed.command, parsed.dir), ("download", "~/Shelf"))
        self.assertEqual(parser.parse_args(["download"]).dir, zld.DEFAULT_DIR)
        with mock.patch("sys.stderr", new=io.StringIO()):
            for argv in ([], ["fetch"], ["resolve", "--dir", "x"], ["resolve", "Some Title"],
                         ["resolve", "--execute"], ["resolve", "--rights-basis", "open-license"]):
                with self.subTest(argv=argv):
                    with self.assertRaises(SystemExit):
                        parser.parse_args(argv)

    def test_main_refuses_an_interactive_stdin(self) -> None:
        stderr = io.StringIO()
        with mock.patch.object(zld.sys, "stdin", new=SimpleNamespace(isatty=lambda: True)), \
                mock.patch("sys.stderr", new=stderr), \
                mock.patch.object(zld, "fetch", side_effect=AssertionError("must not run")):
            self.assertEqual(zld.main(["resolve"]), 2)
        self.assertIn("stdin", stderr.getvalue())

    def test_main_reads_stdin_and_exit_status_reflects_failures(self) -> None:
        good = zld.Outcome(zld.parse_entry("Emma"), "resolved", candidate(book_id="1:a", name="Emma"))
        bad = zld.Outcome(zld.parse_entry("Persuasion"), "failed", detail="boom")
        for outcomes, expected in (([good], 0), ([good, bad], 1)):
            with self.subTest(expected=expected):
                stdout = io.StringIO()
                with mock.patch.object(zld.sys, "stdin", new=io.StringIO("Emma\nPersuasion\n")), \
                        mock.patch.object(zld, "fetch", return_value=outcomes) as fetch, \
                        mock.patch("sys.stdout", new=stdout):
                    self.assertEqual(zld.main(["download", "--dir", "~/Shelf"]), expected)
                requests, destination = fetch.call_args.args
                self.assertEqual([request.title for request in requests], ["Emma", "Persuasion"])
                self.assertEqual(destination, Path("~/Shelf").expanduser())
                self.assertIn("| Emma |", stdout.getvalue())

    def test_main_resolve_passes_no_destination(self) -> None:
        with mock.patch.object(zld.sys, "stdin", new=io.StringIO("Emma\n")), \
                mock.patch.object(zld, "fetch", return_value=[]) as fetch, \
                mock.patch("sys.stdout", new=io.StringIO()):
            zld.main(["resolve"])
        self.assertIsNone(fetch.call_args.args[1])


class SkillDocTests(unittest.TestCase):
    """Every SKILL.md that fronts the helper must describe the helper that exists."""

    SKILL_DOCS = {
        "claude": HELPER_PATH.parents[1] / "SKILL.md",
        "codex": Path.home() / ".codex" / "skills" / "zld" / "SKILL.md",
    }
    RETIRED_FLAGS = ("--rights-basis", "--execute", "--stdin", "--min-confidence",
                     "--ambiguity-delta", "--file", "zlibfetch")

    def _docs(self) -> list[tuple[str, str]]:
        docs = [(tool, path.read_text(encoding="utf-8"))
                for tool, path in self.SKILL_DOCS.items() if path.exists()]
        self.assertTrue(docs, "no SKILL.md found next to the helper")
        return docs

    def test_docs_name_every_subcommand_outcome_and_the_default_dir(self) -> None:
        outcomes = ("resolved", "downloaded", "skipped-existing", "skipped-no-match",
                    "skipped-ambiguous", "failed")
        for tool, doc in self._docs():
            with self.subTest(tool=tool):
                for subcommand in ("doctor", "resolve", "download"):
                    self.assertIn(f"`{subcommand}", doc)
                for outcome in outcomes:
                    self.assertIn(f"`{outcome}", doc, f"{tool} SKILL.md does not document {outcome}")
                self.assertIn(f"`{zld.DEFAULT_DIR}`", doc)
                for status in ("`ok`", "`warn`", "`FAIL`"):
                    self.assertIn(status, doc)

    def test_docs_mention_no_retired_flags(self) -> None:
        for tool, doc in self._docs():
            for flag in self.RETIRED_FLAGS:
                with self.subTest(tool=tool, flag=flag):
                    self.assertNotIn(flag, doc)

    def test_codex_skill_is_a_symlink_showing_these_files(self) -> None:
        """Codex must load the skill through a symlink and see exactly these files.

        Identity with this tree is not required: the suite may run from a zip
        unpacked anywhere while the installed copy lives elsewhere.  Drift is
        what must fail.
        """

        codex_dir = self.SKILL_DOCS["codex"].parent
        if not codex_dir.exists() and not codex_dir.is_symlink():
            self.skipTest("Codex skill not installed on this machine")
        here = HELPER_PATH.parents[1]
        self.assertTrue(
            codex_dir.is_symlink(),
            f"Codex must see the skill through a symlink, not a copy (copies drift); "
            f"re-link with: ln -sfn {here} {codex_dir}",
        )
        installed = codex_dir.resolve()
        for relative in ("SKILL.md", "scripts/zld.py", "agents/openai.yaml"):
            with self.subTest(file=relative):
                self.assertTrue((installed / relative).is_file(), f"{relative} missing under {installed}")
                self.assertEqual(
                    (installed / relative).read_bytes(), (here / relative).read_bytes(),
                    f"{relative} under {installed} differs from this tree; "
                    f"if this tree is the newer version, install it there",
                )


if __name__ == "__main__":
    unittest.main()
