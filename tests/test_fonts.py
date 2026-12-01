"""fonts.py: the fontconfig questions, and the installer that answers them.

No fontconfig, no fonts and no network: the probe is a runner, the archive is a zip built in
memory, and its digest is the one the test computes -- so checksum, extraction, both
directories and the retry stamp are all exercised without leaving the machine.
"""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from dosh import fonts


def answered(stdout: str, *, returncode: int = 0):
    """A runner that always answers the same way, recording what it was asked."""

    class Runner:
        def __init__(self) -> None:
            self.calls = []

        def __call__(self, argv, timeout=None, **_kwargs):
            self.calls.append(list(argv))
            return subprocess.CompletedProcess(list(argv), returncode, stdout, "")

    return Runner()


def archive(members=None, *, extra=()) -> bytes:
    """A zip shaped like the Nerd Fonts release, built in memory."""
    wanted = list(fonts.FONTS) + [fonts.CONF_ASSET] if members is None else list(members)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name in wanted:
            bundle.writestr(name, b"pretend to be a font")
        for name in extra:
            bundle.writestr(name, b"and this is not one")
    return buffer.getvalue()


class NerdFontTests(unittest.TestCase):
    def test_a_patched_family_is_found_by_name(self) -> None:
        runner = answered("FiraCode Nerd Font,DejaVu Sans\n")
        self.assertTrue(fonts.has_nerd_font(run=runner))
        self.assertEqual(runner.calls, [["fc-list", ":family"]])

    def test_a_plain_machine_is_not(self) -> None:
        self.assertFalse(fonts.has_nerd_font(run=answered("Ubuntu,DejaVu Sans\n")))

    def test_it_is_case_insensitive(self) -> None:
        # fontconfig prints whatever the font's author typed.
        self.assertTrue(fonts.has_nerd_font(run=answered("JetBrainsMono NERD FONT\n")))

    def test_fontconfig_missing_is_not_a_crash(self) -> None:
        self.assertFalse(fonts.has_nerd_font(run=answered("", returncode=127)))


class GlyphTests(unittest.TestCase):
    def test_a_codepoint_is_asked_for_in_hex(self) -> None:
        runner = answered("DejaVu Sans\n")
        self.assertTrue(fonts.has_glyph(0x25AE, run=runner))
        self.assertEqual(runner.calls, [["fc-list", ":charset=25ae", "family"]])

    def test_no_font_has_it_is_false(self) -> None:
        self.assertFalse(fonts.has_glyph(0x25AE, run=answered("")))

    def test_a_query_that_fails_is_false(self) -> None:
        self.assertFalse(fonts.has_glyph(0x2588, run=answered("x", returncode=1)))


class PinnedReleaseTests(unittest.TestCase):
    """What dosh installs is a fact, not a moving target -- so the facts are pinned."""

    def test_the_url_names_the_pinned_version(self) -> None:
        self.assertTrue(fonts.URL.startswith("https://github.com/ryanoasis/nerd-fonts/"))
        self.assertIn("/v{0}/".format(fonts.RELEASE), fonts.URL)
        self.assertTrue(fonts.URL.endswith("/" + fonts.ASSET))

    def test_the_digest_is_a_whole_sha256(self) -> None:
        self.assertEqual(len(fonts.SHA256), 64)
        int(fonts.SHA256, 16)  # and it is hex, not a placeholder

    def test_the_symbols_asset_is_the_one_meant_to_be_a_fallback(self) -> None:
        # Not a patched family: the glyphs alone, which augment whatever text font is there
        # instead of replacing it.
        self.assertIn("SymbolsOnly", fonts.ASSET)
        self.assertTrue(any(name.startswith("SymbolsNerdFont") for name in fonts.FONTS))


class VerifyTests(unittest.TestCase):
    def test_the_pinned_digest_is_what_a_plain_call_checks_against(self) -> None:
        payload = b"hello"
        digest = hashlib.sha256(payload).hexdigest()
        with mock.patch.object(fonts, "SHA256", digest):
            self.assertTrue(fonts.verify(payload).ok)
            self.assertFalse(fonts.verify(b"something else").ok)

    def test_a_mismatch_says_so_and_does_not_pretend(self) -> None:
        result = fonts.verify(b"hello", digest="00" * 32)
        self.assertFalse(result.ok)
        self.assertIn("refusing to install", result.detail)

    def test_an_empty_digest_is_the_documented_way_to_skip_the_check(self) -> None:
        self.assertTrue(fonts.verify(b"anything", digest="").ok)


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.fonts_dir = root / "fonts"
        self.conf_dir = root / "conf.d"
        self.addCleanup(self._tmp.cleanup)
        self.payload = archive()
        self.digest = hashlib.sha256(self.payload).hexdigest()

    def install(self, **kwargs):
        kwargs.setdefault("fetch", lambda _url: self.payload)
        kwargs.setdefault("digest", self.digest)
        kwargs.setdefault("directory", self.fonts_dir)
        kwargs.setdefault("conf_directory", self.conf_dir)
        kwargs.setdefault("run", answered(""))
        return fonts.install(**kwargs)

    def install_bytes(self, payload: bytes, **kwargs):
        """Install an archive the test built, whose digest the test knows."""
        return self.install(
            fetch=lambda _url: payload,
            digest=hashlib.sha256(payload).hexdigest(),
            **kwargs,
        )

    def test_a_verified_archive_lands_in_both_places(self) -> None:
        result = self.install()
        self.assertTrue(result.ok, result.detail)
        for name in fonts.FONTS:
            self.assertTrue((self.fonts_dir / name).exists(), name)
        self.assertTrue((self.conf_dir / fonts.CONF_ASSET).exists())

    def test_it_tells_fontconfig_about_one_directory_only(self) -> None:
        # `fc-cache -f` on the whole system is slow on a phone and none of it changed.
        runner = answered("")
        self.install(run=runner)
        self.assertEqual(runner.calls, [["fc-cache", "-f", str(self.fonts_dir)]])

    def test_a_different_archive_is_refused_and_nothing_is_written(self) -> None:
        result = self.install(digest="00" * 32)
        self.assertFalse(result.ok)
        self.assertIn("refusing", result.detail)
        self.assertEqual(list(self.fonts_dir.glob("*")), [])

    def test_an_archive_that_changed_shape_is_refused(self) -> None:
        # A release that drops or renames a file must fail loudly, not install half of itself.
        result = self.install_bytes(archive([fonts.FONTS[0]]))
        self.assertFalse(result.ok)
        self.assertIn("missing", result.detail)

    def test_something_that_is_not_a_zip_is_refused(self) -> None:
        result = self.install_bytes(b"this is not a zip")
        self.assertFalse(result.ok)
        self.assertIn("could not unpack", result.detail)

    def test_no_network_is_a_result_and_not_a_crash(self) -> None:
        def offline(_url):
            raise OSError("no route to host")

        result = self.install(fetch=offline)
        self.assertFalse(result.ok)
        self.assertIn("could not download", result.detail)

    def test_fc_cache_failing_is_reported_but_not_fatal(self) -> None:
        # fontconfig notices new files on its own the next time it builds a cache, so a
        # failure here must not lose an otherwise good install.
        result = self.install(run=answered("", returncode=1))
        self.assertTrue(result.ok)
        self.assertTrue((self.fonts_dir / fonts.FONTS[0]).exists())


class EnsureTests(unittest.TestCase):
    """What runs when dosh opens -- and the three cases where it deliberately does nothing."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.fonts_dir = root / "fonts"
        self.conf_dir = root / "conf.d"
        self.stamp = root / "fonts.stamp"
        self.addCleanup(self._tmp.cleanup)
        self.payload = archive()
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.fetched = []

    def fetch(self, url):
        self.fetched.append(url)
        return self.payload

    def ensure(self, **kwargs):
        kwargs.setdefault("fetch", self.fetch)
        kwargs.setdefault("digest", self.digest)
        kwargs.setdefault("directory", self.fonts_dir)
        kwargs.setdefault("conf_directory", self.conf_dir)
        kwargs.setdefault("stamp", self.stamp)
        kwargs.setdefault("run", answered(""))
        return fonts.ensure(**kwargs)

    def test_it_installs_when_there_is_no_font(self) -> None:
        with mock.patch.object(fonts, "has_nerd_font", return_value=False):
            result = self.ensure()
        self.assertTrue(result.ok, result.detail)
        self.assertEqual(len(self.fetched), 1)
        self.assertTrue(self.stamp.exists())

    def test_a_patched_font_already_installed_means_no_fetch_at_all(self) -> None:
        with mock.patch.object(fonts, "has_nerd_font", return_value=True):
            result = self.ensure()
        self.assertEqual(self.fetched, [])
        self.assertIn("already", result.detail)

    def test_the_symbols_font_already_in_the_directory_is_enough(self) -> None:
        self.fonts_dir.mkdir(parents=True)
        (self.fonts_dir / fonts.FONTS[0]).write_bytes(b"x")
        with mock.patch.object(fonts, "has_nerd_font", return_value=False):
            self.ensure()
        self.assertEqual(self.fetched, [])

    def test_the_owner_can_say_no(self) -> None:
        with mock.patch.object(fonts, "has_nerd_font", return_value=False):
            with mock.patch.dict("os.environ", {fonts.ENV: "0"}):
                result = self.ensure()
        self.assertEqual(self.fetched, [])
        self.assertIn("not installing", result.detail)

    def test_a_successful_install_is_not_repeated(self) -> None:
        with mock.patch.object(fonts, "has_nerd_font", return_value=False):
            self.ensure()
            self.fetched.clear()
            result = self.ensure()
        self.assertEqual(self.fetched, [])
        self.assertIn("already installed", result.detail)

    def test_it_does_not_refetch_within_the_retry_window(self) -> None:
        # The case the window is for: an attempt that *failed* (the phone was offline, or
        # GitHub was not answering) must not be repeated on every bar restart.
        def offline(_url):
            raise OSError("offline")

        with mock.patch.object(fonts, "has_nerd_font", return_value=False):
            self.ensure(fetch=offline)
            self.fetched.clear()
            result = self.ensure()
        self.assertEqual(self.fetched, [])
        self.assertIn("not retrying", result.detail)

    def test_it_tries_again_once_the_window_has_passed(self) -> None:
        self.stamp.parent.mkdir(parents=True, exist_ok=True)
        self.stamp.write_text(str(time.time() - fonts.RETRY_SECONDS - 1))
        with mock.patch.object(fonts, "has_nerd_font", return_value=False):
            self.ensure()
        self.assertEqual(len(self.fetched), 1)

    def test_a_failed_attempt_still_stamps(self) -> None:
        # A phone that booted offline must not fetch three megabytes every time the bar
        # restarts -- so the stamp records the *attempt*, not the success.
        def offline(_url):
            raise OSError("offline")

        with mock.patch.object(fonts, "has_nerd_font", return_value=False):
            result = self.ensure(fetch=offline)
        self.assertFalse(result.ok)
        self.assertTrue(self.stamp.exists())


class StampTests(unittest.TestCase):
    def test_no_stamp_is_not_too_soon(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            self.assertFalse(fonts.too_soon(Path(scratch) / "nope"))

    def test_a_fresh_stamp_is_too_soon_and_an_old_one_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "stamp"
            path.write_text("1000")
            self.assertTrue(fonts.too_soon(path, now=1000 + fonts.RETRY_SECONDS - 1))
            self.assertFalse(fonts.too_soon(path, now=1000 + fonts.RETRY_SECONDS + 1))

    def test_rubbish_in_the_stamp_is_not_too_soon(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "stamp"
            path.write_text("not a time")
            self.assertFalse(fonts.too_soon(path))


class InstalledTests(unittest.TestCase):
    def test_it_looks_for_the_fonts_it_installs_and_not_for_anything_else(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            self.assertFalse(fonts.installed(directory=directory))
            (directory / "LICENSE").write_bytes(b"x")  # a file, but not a font
            self.assertFalse(fonts.installed(directory=directory))
            (directory / fonts.FONTS[0]).write_bytes(b"x")
            self.assertTrue(fonts.installed(directory=directory))


class EnabledTests(unittest.TestCase):
    def test_on_unless_the_owner_says_no(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop(fonts.ENV, None)
            self.assertTrue(fonts.enabled())
        with mock.patch.dict("os.environ", {fonts.ENV: "0"}):
            self.assertFalse(fonts.enabled())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


