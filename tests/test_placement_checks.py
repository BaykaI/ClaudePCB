from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/pcb-routing-split/scripts"))
from placement_checks import measure, review


def part(ref, x=3, side="F.Cu"):
    return dict(ref=ref, at=[x, 2], side=side, bbox=[x-1, 1, x+1, 3])


def pin(ref, net, x, num="1"):
    return dict(ref=ref, at=[x, 2], num=num, net=net)


def kinds(board, rules=None):
    return [s["kind"] for s in review(board, rules)]


class PlacementTest(unittest.TestCase):
    def setUp(self):
        self.board = {"bounds": [0, 0, 30, 20], "parts": [part("U1"), part("C1"), part("C2", 7), part("C3")],
                      "pads": [pin("U1", "AVDD", 3), pin("C1", "AVDD", 3.2), pin("C1", "FB", 4, "2"),
                               pin("C2", "AVDD", 7), pin("C2", "GND", 8, "2"),
                               pin("C3", "VDD", 3.1), pin("C3", "GND", 4, "2")]}

    def test_decoupling_targets_ground_and_correct_rail(self):
        p = measure(self.board)[0]
        self.assertEqual(p["target"], "C2")
        self.assertEqual(p["distance_mm"], 4)
        self.assertEqual(kinds(self.board), ["decap_far"])
        self.assertEqual(kinds(self.board, {"decap_mm": 4}), [])
        self.board["parts"][2]["side"] = "B.Cu"
        self.assertEqual(kinds(self.board, {"decap_mm": 4}), ["decap_side"])

    def test_missing_and_explicit_names(self):
        self.board["pads"].append(pin("U1", "VCORE_ANALOG", 0, "2"))
        self.assertEqual(kinds(self.board, {"power_nets": ["VCORE_ANALOG"]}), ["decap_missing"])
        self.assertEqual(kinds(self.board, {"power_nets": []}), [])
        with self.assertRaises(ValueError):
            review(self.board, {"decap_mm": -2})

    def test_crystal_not_nearest_unrelated_ic(self):
        board = dict(parts=[part("Y1"), part("U2"), part("U1", 11)],
                     pads=[pin("Y1", "OSC", 3), pin("U1", "OSC", 11), pin("U2", "XTAL", 3.2)])
        self.assertEqual(measure(board)[0]["target"], "U1")
        self.assertEqual(kinds(board), [])
        rule = {"crystals": {"Y1": {"controller": "U1", "max_mm": 6}}}
        self.assertEqual(kinds(board, rule), ["crystal_far"])
        rule["crystals"]["Y1"]["controller"] = "U2"
        self.assertEqual(kinds(board, rule), ["crystal_link"])
        board["parts"][0]["footprint"] = "Oscillator_SMD"
        self.assertEqual(measure(board), [])

    def test_fixed_and_height(self):
        board = dict(parts=[part("H1")], pads=[])
        rules = {"fixed": {"H1": {"at": [3.1, 2], "tol_mm": .1, "side": "B.Cu", "max_height_mm": 6}}}
        self.assertEqual(kinds(board, rules), ["mech_side", "mech_unknown"])
        rules["heights_mm"] = {"H1": 8}
        rules["fixed"]["H1"]["at"] = [5, 5]
        self.assertEqual(kinds(board, rules), ["mech_position", "mech_side", "mech_height"])
        self.assertTrue(all(x["severity"] == "error" for x in review(board, rules)))
        board["parts"].clear()
        self.assertEqual(kinds(board, rules), ["mech_missing"])

    def test_keepout_and_edge(self):
        board = dict(parts=[part("J1"), part("H1"), part("U1", side="B.Cu"), part("R1", 5)],
                     pads=[], bounds=[0, 0, 20, 10])
        self.assertEqual(kinds(board), [])
        rules = {"keepouts": [{"rect": [1, 1, 4, 5], "side": "F.Cu", "except": ["H1"]}],
                 "edge_connectors": {"J1": {"edge": "left", "max_mm": 1}}}
        self.assertEqual(kinds(board, rules), ["mech_edge", "mech_keepout"])
        self.assertTrue(all(p["severity"] == "review" for p in review(board, rules)))
        rules["edge_connectors"]["J1"]["max_mm"] = 2
        board["parts"][0]["bbox"] = [-1, 1, 1, 4]
        self.assertEqual(kinds(board, rules), [])
        del board["bounds"]
        self.assertEqual(kinds(board, rules), ["mech_unknown"])


if __name__ == "__main__":
    unittest.main()
