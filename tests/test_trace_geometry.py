"""Регрессии по замечаниям к трассировке, без KiCad и внешних зависимостей."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "pcb-routing-split" / "scripts"))
from trace_geometry import analyze


def track(a, b, net="A", layer="F.Cu"):
    return dict(a=a, b=b, width=0.15, net=net, layer=layer)


def board(*lines):
    return {"tracks": [track(p, q) for pts in lines for p, q in zip(pts, pts[1:])]}


class TraceTest(unittest.TestCase):
    def assert_kinds(self, b, expected, critical=()):
        self.assertEqual([f["kind"] for f in analyze(b, critical)], expected)

    def test_acute(self):
        b = board([(8, 0), (0, 0), (4, 4)])
        self.assert_kinds(b, ["acute_angle"])
        f = analyze(b)[0]
        self.assertEqual((f["at"], f["severity"]), ([0, 0], "error"))

    def test_acute_branch_and_middle(self):
        split = board([(-8, 0), (0, 0), (8, 0)], [(0, 0), (4, 4)])
        through = board([(-8, 0), (8, 0)], [(4, 4), (0, 0)])
        self.assert_kinds(split, ["acute_angle"])
        self.assertEqual(analyze(split), analyze(through))

    def test_interior_crossing(self):
        b = board([(2, 0), (-2, 0)], [(1, 1), (-1, -1)])
        self.assert_kinds(b, ["acute_angle"])
        x = board([(1, 2), (-1, 2)], [(0, -4), (0, 4)])
        self.assert_kinds(x, ["intersection"], ["A"])
        f = analyze(x)[0]
        self.assertEqual((f["at"], f["severity"]), ([0, 2], "review"))

    def test_tee_and_bend(self):
        self.assert_kinds(board([(-3, 0), (3, 0)], [(0, 0), (0, 4)]), [], ["A"])
        self.assert_kinds(board([(-3, 0), (0, 0), (3, 0)], [(0, 0), (0, 4)]), [], ["A"])
        b = board([(-3, 0), (0, 0), (0, 4)])
        self.assert_kinds(b, [])
        self.assert_kinds(b, ["critical_bend"], ["A"])
        self.assert_kinds(board([(0, 0), (2, 0), (2.1, 0.1), (2.1, 4)]), [], ["A"])

    def test_overlaps(self):
        self.assert_kinds(board([(0, 0), (4, 4), (2, 2)]), ["backtrack"])
        self.assert_kinds(board([(0, 0), (0, 5)], [(0, 3), (0, -3)]), ["overlap"])
        self.assert_kinds(board([(0, 2), (2, 0)], [(2, 0), (0, 2)]), ["overlap"])
        self.assert_kinds(board([(0, 0), (1, 1), (3, 3)]), [])

    def test_middle_pad_does_not_hide_long_overlap(self):
        b = board([(0, 0), (4, 0)], [(4, 0), (0, 0)])
        b["vias"] = [dict(net="A", at=(2, 0), diameter=.6)]
        self.assert_kinds(b, ["overlap"])
        b["vias"][0]["diameter"] = 5
        self.assert_kinds(b, [])

    def test_staircase(self):
        pts = [(0, 0), (2, 0), (2.3, .3), (2.6, .3), (2.9, 0), (7, 0)]
        b = board(pts)
        self.assert_kinds(b, ["staircase"])
        self.assertEqual(analyze(b)[0]["severity"], "review")
        self.assertEqual(analyze(b), analyze(board(pts[::-1])))
        self.assert_kinds(board([(0, 0), (2, 0), (3, 1), (4, 1), (5, 0), (7, 0)]), [])

    def test_different_nets_layers_arcs_and_near_miss(self):
        t = track((-3, 0), (4, 0))
        for b in (track((0, 0), (4, 4), net="B"), track((0, 0), (4, 4), layer="B.Cu"),
                  track((0, 0.000001), (4, 4)), dict(track((0, 0), (4, 4)), mid=[2, 1])):
            self.assert_kinds(dict(tracks=[t, b]), [])

    def test_masks(self):
        b = board([(4, 0), (0, 0), (3, 3)])
        b["vias"] = [dict(net="A", at=(0, 0), diameter=.6)]
        self.assert_kinds(b, [])
        b["vias"][0]["net"] = "B"
        self.assert_kinds(b, ["acute_angle"])
        pad = dict(net="A", at=(.3, -.3), layers=["F.Cu"], angle=45, size=(2, .4), shape="oval")
        b["pads"] = [pad]
        self.assert_kinds(b, [])
        pad["layers"] = ["B.Cu"]
        self.assert_kinds(b, ["acute_angle"])
        pad.update(layers=["*.Cu"], shape="rect", angle=0)
        self.assert_kinds(b, ["acute_angle"])
        pad.update(shape="circle", size=(1, 1))
        self.assert_kinds(b, [])
        pad.update(shape="roundrect", size=(.65, .65), radius=.2)
        self.assert_kinds(b, ["acute_angle"])


if __name__ == "__main__":
    unittest.main()
