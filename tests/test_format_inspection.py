import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from depbisect import lockfiles
from depbisect.__main__ import main

ROOT = Path(__file__).resolve().parent.parent
UV_LOCK = Path(__file__).parent / "fixtures" / "good.uv.lock"
FLAT = "example==1.0.0\n"
KEEP_STDIN = object()


class InspectFormat(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for target in ("depbisect.__main__.Runner", "subprocess.run", "subprocess.Popen",
                       "socket.socket", "venv.EnvBuilder"):
            patcher = patch(target, side_effect=AssertionError(f"inspect-format used {target}"))
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, name, content):
        path = self.root / name
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path

    def inspect(self, *args, stdin=KEEP_STDIN):
        output = io.StringIO()
        stream = contextlib.nullcontext() if stdin is KEEP_STDIN else patch("sys.stdin", stdin)
        with contextlib.redirect_stdout(output), stream:
            code = main(["inspect-format", *map(str, args)])
        return code, output.getvalue()

    def rejected(self, *args, stdin=KEEP_STDIN):
        output, errors = io.StringIO(), io.StringIO()
        stream = contextlib.nullcontext() if stdin is KEEP_STDIN else patch("sys.stdin", stdin)
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors), stream:
            with self.assertRaises(SystemExit) as caught:
                main(["inspect-format", *map(str, args)])
        self.assertEqual(caught.exception.code, 2)
        return output.getvalue(), errors.getvalue()

    def report(self, *args, **kwargs):
        code, text = self.inspect(*args, "--json", **kwargs)
        return code, json.loads(text)

    def test_flat_snapshot_is_recognized(self):
        path = self.write("pins.txt", "# comment\nFoo==1.0\n")
        code, text = self.inspect(path)
        self.assertEqual(code, 0)
        self.assertEqual(text, (
            "Status: RECOGNIZED | auto: flat | content: flat\n"
            "Detail: the filename and the content both select flat\n"
        ))
        self.assertEqual(self.report(path), (0, {
            "status": "RECOGNIZED",
            "source": str(path),
            "suffix": ".txt",
            "auto_format": "flat",
            "content_format": "flat",
            "candidate_formats": ["flat"],
            "detail": "the filename and the content both select flat",
            "rejections": {"uv": "pins.txt: invalid uv TOML"},
        }))

    def test_empty_flat_snapshot_is_recognized(self):
        code, report = self.report(self.write("empty.txt", ""))
        self.assertEqual((code, report["status"], report["content_format"]), (0, "RECOGNIZED", "flat"))

    @unittest.skipIf(lockfiles.tomllib is None, "uv.lock parsing requires Python 3.11+")
    def test_uv_lock_is_recognized(self):
        path = self.write("good.uv.lock", UV_LOCK.read_bytes())
        code, report = self.report(path)
        self.assertEqual((code, report["status"], report["auto_format"], report["content_format"]),
                         (0, "RECOGNIZED", "uv", "uv"))
        # Suffix matching stays case-insensitive, as in the existing defaults.
        upper = self.write("good.LOCK", UV_LOCK.read_bytes())
        self.assertEqual(self.report(upper)[1]["auto_format"], "uv")

    def test_flat_pins_with_lock_suffix_is_ambiguous(self):
        path = self.write("pins.lock", FLAT)
        code, text = self.inspect(path)
        self.assertEqual(code, 1)
        self.assertIn("Status: AMBIGUOUS | auto: uv | content: flat", text)
        self.assertIn("pass --input-format flat", text)
        self.assertIn("Rejected uv: pins.lock: invalid uv TOML", text)
        # The parser still uses the filename until the user selects a format.
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            main(["validate", str(path)])

    @unittest.skipIf(lockfiles.tomllib is None, "uv.lock parsing requires Python 3.11+")
    def test_uv_lock_with_other_suffix_is_ambiguous(self):
        path = self.write("good.txt", UV_LOCK.read_bytes())
        code, report = self.report(path)
        self.assertEqual((code, report["status"], report["content_format"]), (1, "AMBIGUOUS", "uv"))
        self.assertEqual(report["auto_format"], "flat")
        self.assertIn("pass --input-format uv", report["detail"])
        self.assertEqual(report["candidate_formats"], ["uv"])

    @unittest.skipIf(lockfiles.tomllib is None, "uv.lock parsing requires Python 3.11+")
    def test_malformed_toml_is_unsupported_and_not_quoted(self):
        path = self.write("bad.lock", 'secret = "s3cret-value"\nversion = [\n')
        code, text = self.inspect(path)
        self.assertEqual(code, 1)
        self.assertIn("Status: UNSUPPORTED | auto: uv | content: none", text)
        self.assertIn("Rejected uv: bad.lock: invalid uv TOML", text)
        self.assertNotIn("s3cret", text)
        self.assertEqual(self.report(path)[1]["status"], "UNSUPPORTED")

    def test_unsupported_content_is_named(self):
        for name, content in (("ranges.txt", "example>=1.0\n"),
                              ("data.json", '{"example": "1.0"}\n'),
                              ("binary.txt", b"\xff\xfe\x00")):
            with self.subTest(name=name):
                code, report = self.report(self.write(name, content))
                self.assertEqual((code, report["status"], report["content_format"], report["candidate_formats"]),
                                 (1, "UNSUPPORTED", None, []))
                self.assertEqual(sorted(report["rejections"]), ["flat", "uv"])

    def test_stdin_needs_an_explicit_format(self):
        stream = io.TextIOWrapper(io.BytesIO(b"\xef\xbb\xbfExample==1.0\r\n"))
        code, report = self.report("-", stdin=stream)
        self.assertEqual((code, report["status"], report["source"]), (1, "AMBIGUOUS", "-"))
        self.assertEqual((report["suffix"], report["auto_format"], report["content_format"]),
                         (None, None, "flat"))
        self.assertIn("pass --input-format flat", report["detail"])
        code, text = self.inspect("-", stdin=io.TextIOWrapper(io.BytesIO(b"example==1.0\n")))
        self.assertEqual((code, "auto: unavailable" in text), (1, True))

    def test_missing_stdin_is_a_path_error(self):
        output, errors = self.rejected("-", stdin=None)
        self.assertEqual(output, "")
        self.assertIn("standard input is unavailable", errors)

    def test_errors_use_the_existing_contract(self):
        missing = self.root / "missing.txt"
        _, errors = self.rejected(missing)
        self.assertIn("missing.txt", errors)
        output, _ = self.rejected(missing, "--json-errors")
        self.assertEqual(json.loads(output)["error"]["category"], "path")
        path = self.write("pins.txt", FLAT)
        _, errors = self.rejected(path, "--", "-q")
        self.assertIn("unexpected test arguments", errors)


class InspectFormatStreams(unittest.TestCase):
    def command(self, *args, data=b""):
        return subprocess.run([sys.executable, "-B", "-m", "depbisect", "inspect-format", *map(str, args)],
                              cwd=ROOT, input=data, capture_output=True, check=False)

    def test_piped_stdin_reports_the_content_format(self):
        result = self.command("-", "--json", data=b"\xef\xbb\xbfExample==1.0\r\n")
        self.assertEqual(result.returncode, 1, result.stderr.decode())
        report = json.loads(result.stdout)
        self.assertEqual((report["status"], report["source"], report["suffix"]),
                         ("AMBIGUOUS", "-", None))
        self.assertEqual((report["auto_format"], report["content_format"]), (None, "flat"))

    def test_recognized_file_exits_zero(self):
        result = self.command(ROOT / "demo" / "good.txt")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"Status: RECOGNIZED | auto: flat | content: flat", result.stdout)


if __name__ == "__main__":
    unittest.main()
