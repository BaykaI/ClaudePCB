"""Регрессии на синтетическом фрагменте. Нужна только стандартная библиотека."""
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/pcb-routing-split/scripts"))
import topology_library as lib


def board(x=0):
    return {"parts": [dict(ref="U1", value="ADC", footprint="QFP", at=[x, 0], angle=0, side="F")],
            "pads": [dict(net="N", ref="U1", num=1, at=[x+1, 0], size=[1, 1], angle=0, shape="rect",
                          layers=["F.Cu"])],
            "vias": [dict(net="N", at=[x+2, 0], diameter=.6), dict(net="N", at=[x+4, 0], diameter=.6)],
            "tracks": [dict(net="N", layer="F.Cu", a=[x-6, 0], b=[x+6, 0], width=.2),
                       dict(net="N", layer="B.Cu", a=[x+4, 0], b=[x+4, 5], width=.2)]}


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.recipe = lib.search("АЦП ads1299")[0]
        self.sample = lib.capture(board(), "U1", self.recipe, 3, "original")

    def test_search(self):
        for key in ["ADS1299", "dc-dc", "usb", "Ethernet", "СВЧ"]:
            self.assertTrue(lib.search(key))
        self.assertEqual(lib.search("xyzzy"), [])
        self.assertEqual(self.recipe["id"], "ads1299")

    def test_clip(self):
        geom = self.sample["geometry"]
        self.assertEqual(len(geom["tracks"]), 1)
        self.assertEqual(geom["tracks"][0]["a"], [-3, 0])
        self.assertEqual(geom["tracks"][0]["b"], [3, 0])
        self.assertEqual(len(geom["vias"]), 1)
        self.assertEqual(lib._clip([4, 4], [-4, -4], 2), [[-2, -2], [2, 2]])

    def test_translation_reversal(self):
        snapshot = board(15)
        tr = snapshot["tracks"][0]
        tr["a"], tr["b"] = tr["b"], tr["a"]
        delta = lib.compare(self.sample, snapshot, "next")
        self.assertTrue(all(not sum(v.values()) for v in delta["changes"].values()))

    def test_net_delta(self):
        snapshot = board()
        snapshot["tracks"][0]["b"] = [2, 0]
        snapshot["vias"].clear()
        delta = lib.compare(self.sample, snapshot, "next")
        self.assertEqual(delta["delta_by_net"]["N"], dict(vias=-1, pads=0, length_mm={"F.Cu": -1}))
        self.assertEqual(delta["changes"]["tracks"], {"added": 1, "removed": 1})

    def test_arc_is_not_a_straight_segment(self):
        snapshot = board()
        snapshot["tracks"].append(dict(net="N", layer="F.Cu", a=[-3, 0], mid=[0, 3], b=[3, 0], width=.2))
        delta = lib.compare(self.sample, snapshot, "next")
        self.assertEqual(delta["skipped_board_arcs"], {"before": 0, "after": 1})
        self.assertEqual(delta["delta_by_net"]["N"]["length_mm"]["F.Cu"], 0)
        self.assertEqual(delta["changes"]["tracks"], {"added": 0, "removed": 0})

    def test_invalid_ref_radius_and_side(self):
        for r, k in [("U2", 3), ("U1", 0), ("U1", float("nan"))]:
            with self.assertRaises(ValueError):
                lib.capture(board(), r, self.recipe, k, "a")
        snapshot = board()
        snapshot["parts"][0]["side"] = "B"
        with self.assertRaises(ValueError):
            lib.compare(self.sample, snapshot, "b")

    def test_cli_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, sample, delta = [Path(tmp) / s for s in ("board.json", "sample.json", "delta.json")]
            src.write_text(json.dumps(board()), encoding="utf-8")
            cmd = ["capture", str(src), "--ref", "U1", "--recipe", "ads1299", "--out", str(sample)]
            lib.main(cmd)
            with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                lib.main(cmd)
            lib.main(["compare", str(sample), str(src), "--out", str(delta)])
            r = json.loads(delta.read_text(encoding="utf-8"))
            self.assertEqual(r["before_sha256"], r["after_sha256"])
            self.assertEqual(r["recipe_id"], "ads1299")


if __name__ == "__main__":
    unittest.main()
