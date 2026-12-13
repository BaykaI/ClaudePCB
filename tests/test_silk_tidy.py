"""Проверки silk_tidy на небольшой плате в памяти KiCad 10."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "pcb-routing-split" / "scripts"))
try:
    import pcbnew as k
except ModuleNotFoundError:
    k = None

if k:
    import silk_tidy


def xy(x, y):
    return k.VECTOR2I(k.FromMM(x), k.FromMM(y))


def sample(edge=50):
    board = k.BOARD()
    points = [(0, 0), (edge, 0), (edge, edge), (0, edge), (0, 0)]
    for start, end in zip(points, points[1:]):
        item = k.PCB_SHAPE(board)
        item.SetShape(k.SHAPE_T_SEGMENT)
        item.SetLayer(k.Edge_Cuts)
        item.SetStart(xy(*start))
        item.SetEnd(xy(*end))
        item.SetWidth(k.FromMM(.1))
        board.Add(item)
    fp = k.FOOTPRINT(board)
    fp.SetPosition(xy(edge/2, edge/2))
    fp.SetReference("U1")
    fp.SetLayer(k.F_Cu)
    ref = fp.Reference()
    ref.SetVisible(True)
    ref.SetLayer(k.F_SilkS)
    ref.SetPosition(fp.GetPosition())
    fp.Value().SetVisible(False)
    pad = k.PAD(fp)
    pad.SetAttribute(k.PAD_ATTRIB_SMD)
    pad.SetLayerSet(k.PAD.SMDMask())
    pad.SetShape(k.PAD_SHAPE_RECT)
    pad.SetSize(xy(5, 5))
    pad.SetPosition(fp.GetPosition())
    fp.Add(pad)
    board.Add(fp)
    return board, fp, ref, pad


@unittest.skipUnless(k and k.GetBuildVersion().startswith("10."), "Запустите Python KiCad 10")
class SilkTidyTests(unittest.TestCase):
    def test_vertical_gaps(self):
        a = (10, 5, 15, 10)
        b = (10, 15, 15, 20)
        self.assertFalse(silk_tidy._overlap(a, b))
        self.assertFalse(silk_tidy._overlap(b, a))

    def test_move_then_keep_both_sides(self):
        for back in (False, True):
            with self.subTest(back=back):
                board, fp, ref, pad = sample()
                if back:
                    fp.Flip(fp.GetPosition(), k.FLIP_DIRECTION_LEFT_RIGHT)
                original = (tuple(ref.GetTextSize()), ref.GetTextAngleDegrees(), ref.GetLayer())
                changes = silk_tidy.propose(board)
                self.assertEqual(len(changes), 1)
                self.assertEqual(changes[0]["ref"], "U1")
                self.assertEqual(changes[0]["layer"], "B.SilkS" if back else "F.SilkS")
                self.assertEqual(changes[0]["before"], [25, 25])
                self.assertEqual(changes[0]["after"], list(k.ToMM(ref.GetPosition())))
                self.assertEqual(original, (tuple(ref.GetTextSize()), ref.GetTextAngleDegrees(), ref.GetLayer()))
                self.assertEqual(k.ToMM(pad.GetPosition()), (25, 25))
                self.assertEqual(k.ToMM(fp.GetPosition()), (25, 25))
                self.assertFalse(ref.GetBoundingBox().Intersects(pad.GetBoundingBox()))
                self.assertEqual(silk_tidy.propose(board), [])

    def test_skip(self):
        for condition in ("locked_ref", "locked_fp", "hidden", "fab", "clear", "no_room"):
            with self.subTest(condition=condition):
                board, fp, ref, _ = sample(6 if condition == "no_room" else 50)
                if condition == "locked_ref":
                    ref.SetLocked(True)
                if condition == "locked_fp":
                    fp.SetLocked(True)
                if condition == "hidden":
                    ref.SetVisible(False)
                if condition == "fab":
                    ref.SetLayer(k.F_Fab)
                if condition == "clear":
                    ref.SetPosition(xy(25, 19))
                old = tuple(ref.GetPosition())
                self.assertEqual(silk_tidy.propose(board), [])
                self.assertEqual(tuple(ref.GetPosition()), old)

    def test_overlap_with_text(self):
        board, _, ref, _ = sample()
        text = k.PCB_TEXT(board)
        text.SetLayer(k.F_SilkS)
        text.SetText("U1")
        text.SetPosition(xy(25, 18))
        ref.SetPosition(text.GetPosition())
        board.Add(text)
        self.assertEqual(len(silk_tidy.propose(board)), 1)
        self.assertEqual(k.ToMM(text.GetPosition()), (25, 18))
        self.assertFalse(ref.GetBoundingBox().Intersects(text.GetBoundingBox()))


if __name__ == "__main__":
    unittest.main()
