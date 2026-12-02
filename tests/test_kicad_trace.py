import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "pcbloop" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from kicad_trace import board_footprints, parse, trace_between


def board_source(tracks, middle="", right_net="SIG"):
    return f"""(kicad_pcb
      (version 20241229)
      (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
      (footprint "fixture" (layer "F.Cu") (at 0 0)
        (property "Reference" "J1")
        (pad "1" smd rect (at 0 0) (size 0.4 0.4) (layers "F.Cu") (net "SIG")))
      (footprint "fixture" (layer "F.Cu") (at 4 0)
        (property "Reference" "J2")
        (pad "1" smd rect (at 0 0) (size 0.4 0.4) (layers "F.Cu") (net "{right_net}")))
      {middle}
      {tracks})"""


def segment(x0, x1, layer="F.Cu", net="SIG"):
    return f'(segment (start {x0} 0) (end {x1} 0) (width 0.20) (layer "{layer}") (net "{net}"))'


def check(source):
    board = parse(source)
    return trace_between(board, board_footprints(board), "J1.1", "J2.1")


class KiCadTraceTests(unittest.TestCase):
    def test_exact_centerline_retains_route_length(self):
        result = check(board_source(segment(0, 2) + segment(2, 4)))
        self.assertEqual(result["status"], "centerline_path")
        self.assertEqual(result["track_centerline_mm"], 4.0)
        self.assertEqual(result["via_layer_transitions"], 0)

    def test_same_layer_track_ends_overlap_without_shared_coordinates(self):
        result = check(board_source(segment(0, 1.95) + segment(2.05, 4)))
        self.assertEqual(result["status"], "copper_contact_path")
        self.assertIsNone(result["track_centerline_mm"])
        contacts = [c for c in result["contacts"] if c["kind"] == "track_end_to_track_end"]
        self.assertEqual([c["overlap_margin_mm"] for c in contacts], [0.1])

    def test_same_net_with_gap_or_tangent_is_inconclusive(self):
        for right in (2.30, 2.2):
            with self.subTest(right=right):
                result = check(board_source(segment(0, 2) + segment(right, 4)))
                self.assertEqual(result["status"], "inconclusive")
                self.assertIsNone(result["track_centerline_mm"])

    def test_rotated_roundrect_can_join_tracks_at_two_off_center_points(self):
        middle = """(footprint "fixture" (layer "F.Cu") (at 2 0 90)
            (property "Reference" "P1")
            (pad "1" smd roundrect (at 0 0 90) (size 0.30 1.2) (roundrect_rratio 0.25)
                 (layers "F.Cu") (net "SIG")))"""
        tracks = segment(0, 1.56) + segment(2.44, 4)
        result = check(board_source(tracks, middle))
        self.assertEqual(result["status"], "copper_contact_path")
        self.assertEqual(sum("P1.1" in c["objects"] for c in result["contacts"]), 2)
        self.assertEqual(check(board_source(tracks, middle.replace("(at 0 0 90)", "(at 0 0)")))["status"],
                         "inconclusive")

    def test_explicit_via_connects_layers_that_have_no_geometric_overlap(self):
        tracks = segment(0, 1) + segment(1, 3, "B.Cu") + segment(3, 4)
        self.assertEqual(check(board_source(tracks))["status"], "inconclusive")
        for x in (1, 3):
            tracks += f'(via (at {x} 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "SIG"))'
        result = check(board_source(tracks))
        self.assertEqual(result["status"], "centerline_path")
        self.assertEqual(result["via_layer_transitions"], 2)

    def test_cross_net_contact_cannot_prove_selected_connection(self):
        result = check(board_source(segment(0, 2) + segment(2, 4, net="OTHER"), right_net="OTHER"))
        self.assertEqual(result["status"], "different_or_missing_net")

    def test_disjoint_pads_with_same_number_are_not_merged(self):
        middle = """(footprint "fixture" (layer "F.Cu") (at 0 0)
          (property "Reference" "P1")
          (pad "1" smd rect (at 1 0) (size 0.3 0.3) (layers "F.Cu") (net "SIG"))
          (pad "1" smd rect (at 3 0) (size 0.3 0.3) (layers "F.Cu") (net "SIG")))"""
        result = check(board_source(segment(0, 1) + segment(3, 4), middle))
        self.assertEqual(result["status"], "inconclusive")

    def test_cli_emits_fingerprint_and_leaves_input_untouched(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.kicad_pcb"
            path.write_text(board_source(segment(0, 1)), encoding="utf-8")
            original = path.read_bytes()
            run = subprocess.run([sys.executable, str(SCRIPTS / "kicad_trace.py"), str(path),
                                  "--pair", "J1.1", "J2.1"], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 1, run.stderr)
            result = json.loads(run.stdout)
            self.assertRegex(result["board_sha256"], r"^[a-f0-9]{64}$")
            self.assertEqual(result["measurements"][0]["status"], "inconclusive")
            self.assertEqual(path.read_bytes(), original)
