import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/pcb-routing-split/scripts"))
from kicad_compat import matches_class, set_via_width, via_width


class TestCompat(unittest.TestCase):
    def test_explicit_layer(self):
        class New:
            def TopLayer(self):
                return 4

            def GetWidth(self, *args):
                assert args in ((4,), (2,)), "wxASSERT: не передан слой"
                return 600000

            def SetWidth(self, *args):
                assert args == (4, 650000)

        self.assertEqual(via_width(New()), 600000)
        self.assertEqual(via_width(New(), 2), 600000)
        set_via_width(New(), 650000, 4)

    def test_old_swig(self):
        class Old:
            def TopLayer(self):
                return 0

            def SetWidth(self, value):
                self.diam = value

            def GetWidth(self):
                return self.diam

        v = Old()
        set_via_width(v, 600000, 0)
        self.assertEqual(via_width(v), 600000)

    def test_multi_class(self):
        self.assertTrue(matches_class("ADC_INPUT,Default", {"ADC_INPUT"}))
        self.assertFalse(matches_class("ADC_INPUT,Default", {"ADC"}))


if __name__ == "__main__":
    unittest.main()
