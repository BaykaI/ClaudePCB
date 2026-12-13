"""Проверки автономного отчёта, только стандартная библиотека."""
import base64
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "pcb-routing-split" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import pcb_gallery as gallery


class Scripts(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.parts = []
        self.inside = False
        self.external = []
        self.feed(content)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.inside = True
            self.parts.append("")
        self.external.extend(v for k, v in attrs if k in {"href", "src"})

    def handle_data(self, data):
        if self.inside:
            self.parts[-1] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.inside = False


class GalleryTests(unittest.TestCase):
    def setUp(self):
        self.board = {
            "tracks": [dict(a=[7, 5], b=[10, 5], layer="F.Cu", net="A", width=.2)],
            "vias": [dict(at=[7, 5], net="A", diameter=.6, drill=.3)],
            "pads": [dict(net="A", ref="R1", num=1, at=[10, 5], size=[1, 1],
                          layers=["F.Cu"], angle=45, shape="roundrect")],
            "findings": [dict(at=[10, 5], kind="angle", net="A", layer="F.Cu",
                              message="Проверить изгиб", severity="review")],
        }

    def test_self_contained(self):
        tricky = '</script><img src="bad"><script>alert(1)</script>&\n"α'
        self.board["findings"][0]["message"] = tricky
        page = gallery.render(dict(self.board, metadata="secret"), {})
        self.assertNotIn("secret", page)
        self.assertNotIn(tricky, page)
        parsed = Scripts(page)
        self.assertFalse(parsed.external)
        data, js = parsed.parts
        before, after = json.loads(data)
        self.assertEqual(before, self.board)
        self.assertEqual(after["findings"], [])
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("fetch(", js)
        checksum = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
        self.assertIn("script-src 'sha256-" + checksum + "'", page)
        self.assertIn("default-src 'none'", page)

    def test_net_inspection(self):
        self.board["nets"] = {"A": {"mm": 12.35, "vias": 3, "private": "secret"}}
        data, js = Scripts(gallery.render(self.board)).parts
        self.assertEqual(json.loads(data)[0]["nets"], {"A": {"mm": 12.35, "vias": 3}})
        self.assertIn("itemsFor(", js)
        self.assertNotIn("innerHTML", js)

    def test_many_findings_one_geometry(self):
        self.board["findings"] *= 2000
        data = json.loads(Scripts(gallery.render(self.board)).parts[0])
        self.assertEqual(len(data), 1)
        self.assertEqual(len(data[0]["findings"]), 2000)
        self.assertEqual(len(data[0]["tracks"]), 1)

    def test_bad_point(self):
        for at in ([1], [1, float("inf")], ["one", 0], [1, None]):
            with self.assertRaises(ValueError):
                gallery.render({"findings": [{"at": at}]})

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "плата.json"
            dst = Path(tmp) / "отчёт" / "индекс.html"
            src.write_text(json.dumps(self.board), encoding="utf-8-sig")
            command = [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "pcb_gallery.py"),
                       str(src), "--after", str(src), "--out"]
            subprocess.run(command + [str(dst)], check=True)
            self.assertEqual(dst.read_text(encoding="utf-8"), gallery.render(self.board, self.board))
            proc = subprocess.run(command + [str(src)], capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(json.loads(src.read_text(encoding="utf-8-sig")), self.board)


if __name__ == "__main__":
    unittest.main()
