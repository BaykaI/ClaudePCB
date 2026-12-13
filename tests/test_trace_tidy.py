"""Регрессии на синтетических цепях и платах в памяти. Файлы проекта не требуются."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "pcb-routing-split" / "scripts"))
from trace_tidy import proposals, apply

try:
    import pcbnew as k
except ModuleNotFoundError:
    k = None


def chain(*points):
    return [dict(a=a, b=b, width=.15, layer="F.Cu", net="A", locked=False)
            for a, b in zip(points, points[1:])]


def straight():
    return dict(tracks=chain((0, 0), (1, 0), (2, 0)), pads=[], vias=[])


class ProposalTests(unittest.TestCase):
    def test_collinear(self):
        data = straight()
        self.assertEqual(proposals(data, []), [])
        ideas = proposals(data, {"A"}, max_shift=0)
        self.assertEqual(len(ideas), 1)
        self.assertEqual(ideas[0]["after"], [[0., 0.], [2., 0.]])
        self.assertEqual(ideas[0]["displacement_mm"], 0)
        self.assertEqual(proposals(data, {"A"}, span=1), [])

    def test_staircase(self):
        data = dict(tracks=chain((0, 0), (2, 0), (2.3, .3), (2.6, .3), (2.9, 0), (7, 0)))
        result = proposals(data, ["A"])[0]
        self.assertEqual(result["after"], [[0, 0], [7, 0]])
        self.assertEqual(result["removed"], 4)
        self.assertGreater(result["saved_mm"], 0)
        self.assertEqual(result["displacement_mm"], .3)
        self.assertNotIn(result, proposals(data, ["A"], max_shift=.29))

    def test_corner_outside_limit(self):
        # Старые вершины удалены от новой трассы не более чем на 0,5 мм,
        # но новый угол отстоит от старой оси на 0,658 мм.
        data = dict(tracks=chain((0, 0), (.5, .5), (1, .5), (1.2, 1.2), (3, 1.5), (4, 2)))
        path = [[0, 0], [2, 2], [4, 2]]
        self.assertFalse(any(c["after"] == path for c in proposals(data, ["A"], max_shift=.6)))
        result = proposals(data, ["A"], max_shift=.9)
        self.assertEqual(result[0]["after"], path)
        self.assertAlmostEqual(result[0]["displacement_mm"], .657596)
        with self.assertRaises(ValueError):
            proposals(data, ["A"], max_shift=float("nan"))

    def test_locked_arc_width_and_layer(self):
        for attrs in [dict(locked=True), dict(mid=[1.5, 0]), dict(width=.175), dict(layer="B.Cu")]:
            data = straight()
            data["tracks"][1].update(attrs)
            self.assertEqual(proposals(data, ["A"]), [])
        data = straight()
        data["tracks"].append(dict(data["tracks"][0], layer="B.Cu", locked=True))
        self.assertEqual(proposals(data, ["A"]), [])

    def test_anchors_and_junctions(self):
        for anchor in (dict(vias=[dict(net="A", at=(1, 0), diameter=.6)]),
                       dict(pads=[dict(net="A", at=(1, 0), size=(.3, .3), layers=["*.Cu"])])):
            self.assertEqual(proposals(dict(straight(), **anchor), ["A"]), [])
        for x in (1, 1.5):
            data = straight()
            data["tracks"].extend(chain((x, 0), (x, 1)))
            self.assertEqual(proposals(data, ["A"]), [])
        data = straight()
        data["vias"].append(dict(net="A", at=(0, 0), diameter=.6, layers=["F.Cu"]))
        self.assertEqual(len(proposals(data, ["A"])), 1)

    def test_new_contact(self):
        data = dict(tracks=chain((0, 0), (1, 1), (3, 1), (4, 0)))
        self.assertTrue(proposals(data, ["A"]))
        data["vias"] = [dict(net="A", at=(2, 0), diameter=.6, layers=["F.Cu"])]
        self.assertFalse(any(c["after"] == [[0, 0], [4, 0]] for c in proposals(data, ["A"])))

    def test_shared_endpoint(self):
        for end in ((1, 0), (1, -.5)):
            data = dict(tracks=chain((0, 0), (1, 1), (3, 1), (4, 0)) + chain((0, 0), end))
            self.assertFalse(any(c["after"] == [[0, 0], [4, 0]] for c in proposals(data, ["A"])))


@unittest.skipUnless(k, "Запускать в Python KiCad")
class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.board = k.BOARD()
        n = k.NETINFO_ITEM(self.board, "A")
        self.board.Add(n)
        self.data = straight()
        self.change = proposals(self.data, ["A"])[0]
        for r in reversed(self.data["tracks"]):
            t = k.PCB_TRACK(self.board)
            t.SetStart(k.VECTOR2I(*map(k.FromMM, r["b"])))
            t.SetEnd(k.VECTOR2I(*map(k.FromMM, r["a"])))
            t.SetLayer(k.F_Cu)
            t.SetNet(n)
            t.SetWidth(k.FromMM(r["width"]))
            self.board.Add(t)

    def test_apply_and_stale(self):
        apply(self.board, self.change)
        tracks = list(self.board.GetTracks())
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tuple(tracks[0].GetEnd()), (k.FromMM(2), 0))
        self.assertEqual(tracks[0].GetNetname(), "A")
        self.assertEqual(tracks[0].GetWidth(), k.FromMM(.15))
        with self.assertRaises(ValueError):
            apply(self.board, self.change)

    def test_refuse_without_mutation(self):
        for path in ([], [[0, 0]], [[0, 0], [5, 0]], [[0, 0], [1, 0], [2, 0]]):
            with self.assertRaises(ValueError):
                apply(self.board, dict(self.change, after=path))
        list(self.board.GetTracks())[0].SetLocked(True)
        with self.assertRaises(ValueError):
            apply(self.board, self.change)
        self.assertEqual(len(list(self.board.GetTracks())), 2)


if __name__ == "__main__":
    unittest.main()
