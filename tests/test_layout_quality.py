from copy import deepcopy
from pathlib import Path
import tempfile
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "pcb-routing-split" / "scripts"))
import layout_quality as q


def sample(name="IO"):
    def tracks(points):
        return [dict(net=name, layer="F.Cu", width=0.15, locked=False, classes=["Default"], a=a, b=b)
                for a, b in zip(points, points[1:])]

    before = [[0, 0], [1, 0], [2, 1], [3, 1]]
    after = [[0, 0], [2, 0], [3, 1]]
    change = dict(net=name, layer="F.Cu", width=.15, before=before, after=after)
    a = dict(tracks=tracks(before), parts=[], vias=[], pads=[], layers=["F.Cu"], critical=[],
             ignored=[], drc=[], findings=[], bounds=[0, 0, 15, 20],
             summary=dict(errors=0, warnings=0, unconnected=0, segments=3),
             nets={name: dict(segments=3, bends=2, mm=3.414, vias=0, missing_mm=0, unchecked_mm=0)})
    b = deepcopy(a)
    b["tracks"] = tracks(after)
    b["summary"]["segments"] = b["nets"][name]["segments"] = 2
    b["nets"][name]["bends"] = 1
    return a, b, [change]


class Quality(unittest.TestCase):
    def test_allowed(self):
        a, b, _ = sample()
        self.assertEqual(q.allowed(a, [], {}), set())
        self.assertEqual(q.allowed(a, ["IO"], {}), {"IO"})
        for key in ("ground_nets", "power_nets"):
            self.assertFalse(q.allowed(a, ["IO"], {key:["IO"]}))
        a["critical"] = ["IO"]
        self.assertFalse(q.allowed(a, ["IO"], {}))
        b["tracks"][1]["classes"].append("ADC_INPUT")
        self.assertFalse(q.allowed(b, ["IO"], {}))
        b["tracks"][1].update(classes=["Default"], locked=True)
        self.assertFalse(q.allowed(b, ["IO"], {}))

    def test_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp, "plan.csv")
            f.write_text("net,router,class\nA,manual,RF\nB,claude,ADC\nC,auto,LOW\n", encoding="utf-8-sig")
            self.assertEqual(q.plan(f, "CLK"), (["A", "B"], ["ADC", "CLK", "RF"]))

    def test_constrained(self):
        a, b, changes = sample()
        self.assertFalse(q.reject(a, b, changes))
        for key in ("parts", "pads", "vias", "ignored", "findings", "layers"):
            test = deepcopy(b)
            test[key].append("extra")
            self.assertTrue(q.reject(a, test, changes), key)
        for key in ("errors", "unconnected"):
            test = deepcopy(b)
            test["summary"][key] += 1
            self.assertTrue(q.reject(a, test, changes), key)

    def test_same_number_different_warning(self):
        a, b, changes = sample()
        a["drc"] = [dict(type="clearance", severity="warning", items=["R1"])]
        b["drc"] = [dict(type="clearance", severity="warning", items=["R2"])]
        self.assertTrue(q.reject(a, b, changes))
        a["drc"] = b["drc"]
        self.assertFalse(q.reject(a, b, changes))
        a["drc"][0]["severity"] = "exclusion"
        self.assertTrue(q.reject(a, b, changes))

    def test_per_net(self):
        a, b, changes = sample()
        for key in a["nets"]["IO"]:
            test = deepcopy(b)
            test["nets"]["IO"][key] = a["nets"]["IO"][key] + .1
            self.assertTrue(q.reject(a, test, changes), key)

    def test_unauthorized_copper(self):
        a, b, changes = sample()
        b["tracks"].reverse()
        self.assertFalse(q.reject(a, b, changes))
        b["tracks"][0]["width"] = .2
        self.assertTrue(q.reject(a, b, changes))
        self.assertTrue(q.reject(a, a))

    def test_joint(self):
        a, b, changes = sample()
        aa, bb, other = sample("IO2")
        a["tracks"] += aa["tracks"]
        b["tracks"] += bb["tracks"]
        a["nets"].update(aa["nets"])
        b["nets"].update(bb["nets"])
        self.assertTrue(q.reject(a, b, changes))
        self.assertFalse(q.reject(a, b, changes + other))

    def test_silk_keeps_tracks(self):
        a, b, _ = sample()
        self.assertFalse(q.reject(a, deepcopy(a), silk=[{"ref": "R1"}]))
        self.assertTrue(q.reject(a, b, silk=[{"ref": "R1"}]))

    def test_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            board = folder / "test.kicad_pcb"
            board.write_text("original")
            for ext in (".kicad_pro", ".kicad_dru"):
                board.with_suffix(ext).write_text("settings")
            copy = q.duplicate(board, folder / "copy")
            self.assertEqual(q.hashes(board), q.hashes(copy))
            copy.write_text("trial")
            self.assertEqual(board.read_text(), "original")
            with self.assertRaises(FileExistsError):
                q.duplicate(board, folder / "copy")


if __name__ == "__main__":
    unittest.main()
