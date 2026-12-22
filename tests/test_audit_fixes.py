import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "photo-date-fixer", "scripts")
sys.path.insert(0, SCRIPTS)


def run(script, *args, env=None):
    p = subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *args], capture_output=True, text=True,
                       encoding="utf-8", env=dict(os.environ, **(env or {})))
    return p.returncode, p.stdout, p.stderr


import datetime as dt  # noqa: E402
import photokit as pk  # noqa: E402


class Dates(unittest.TestCase):
    def test_takeout_date_before_1970(self):
        taken, _ = pk.takeout_times({"photoTakenTime": {"timestamp": "-248313600"}})
        self.assertEqual(dt.datetime(1962, 2, 18), taken.replace(tzinfo=None))
        self.assertIsNone(pk.takeout_times({"photoTakenTime": {"timestamp": "0"}})[0])

    def test_mac_screenshot_names(self):
        for name, hour in (("Screenshot 2024-05-06 at 7.08.09\u202fPM.png", 19), ("Screenshot 2024-05-06 at 12.08.09 AM.png", 0),
                           ("Screen Shot 2024-05-06 at 19.08.09.png", 19)):
            self.assertEqual((dt.datetime(2024, 5, 6, hour, 8, 9), True), pk.date_from_filename(name), name)


class Undo(unittest.TestCase):
    def test_file_that_is_not_a_journal(self):
        with tempfile.TemporaryDirectory() as d:
            for data in (b"[1]\n", b'{"a": 1}\n', b'{"op": "patch"}\n', b"\xff\xfe\x00bad\n", b'"x"\n'):
                p = os.path.join(d, "undo-x.jsonl")
                with open(p, "wb") as f:
                    f.write(data)
                for extra in ([], ["--apply"]):
                    code, out, err = run("undo.py", p, *extra)
                    self.assertEqual(1, code, data)
                    self.assertNotIn("Traceback", err)
                    self.assertTrue(os.path.exists(p))


if __name__ == "__main__":
    unittest.main()
