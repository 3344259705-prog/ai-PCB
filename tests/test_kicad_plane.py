import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "pcbloop" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from kicad_plane import audit, parse


def polygon(points, layer='(layer "In1.Cu")', flags=""):
    vertices = " ".join(f"(xy {x} {y})" for x, y in points)
    return f"(filled_polygon {layer} {flags} (pts {vertices}))"


def box(x0, x1, y0=-1, y1=1, **kwargs):
    return polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1)), **kwargs)


def board_source(fill, track=None, extra=""):
    if track is None:
        track = '(segment (start 0 0) (end 10 0) (width 0.2) (layer "F.Cu") (net "SIG"))'
    return f'''(kicad_pcb
      (layers (0 "F.Cu" signal) (2 "In1.Cu" signal) (4 "In2.Cu" signal) (31 "B.Cu" signal))
      (zone (net "GND") (layer "In1.Cu")
        (polygon (pts (xy -10 -10) (xy 20 -10) (xy 20 10) (xy -10 10)))
        {fill})
      {track} {extra})'''


def run(source):
    return audit(parse(source), ["SIG"], "F.Cu", "In1.Cu", "GND")


class KiCadPlaneTests(unittest.TestCase):
    def test_overlapping_saved_fills_are_unioned(self):
        net = run(board_source(box(-1, 6) + box(4, 11)))["nets"][0]
        self.assertEqual((net["status"], net["covered_mm"], net["uncovered_mm"]), ("covered", 10, 0))
        self.assertEqual(net["findings"], [])

    def test_split_reports_exact_gap_and_its_endpoints(self):
        net = run(board_source(box(-1, 4) + box(6, 11)))["nets"][0]
        self.assertEqual((net["status"], net["covered_mm"], net["uncovered_mm"]), ("gaps", 8, 2))
        gap, = net["findings"]
        self.assertEqual((gap["start_xy_mm"], gap["end_xy_mm"]), ((4, 0), (6, 0)))
        self.assertEqual(gap["signal_via_endpoints_xy_mm"], [])

    def test_hole_encoded_by_doubled_bridge_remains_uncovered(self):
        shell_and_hole = [(-1, -2), (11, -2), (11, 2), (-1, 2), (-1, -2),
                          (4, -1), (4, 1), (6, 1), (6, -1), (4, -1), (-1, -2)]
        net = run(board_source(polygon(shell_and_hole)))["nets"][0]
        self.assertEqual((net["covered_mm"], net["uncovered_mm"]), (8, 2))

    def test_collinear_boundary_is_separate_from_copper_and_gap(self):
        net = run(board_source(box(2, 8, 0, 1)))["nets"][0]
        self.assertEqual((net["covered_mm"], net["uncovered_mm"], net["boundary_mm"]), (0, 4, 6))
        net = run(board_source(box(-1, 11, 0, 1) + box(-1, 11)))["nets"][0]
        self.assertEqual(net["status"], "covered")

    def test_zone_outline_and_other_layer_cannot_substitute_for_fill(self):
        for fill in ("", box(-1, 11, layer='(layer "In2.Cu")')):
            with self.subTest(fill=fill):
                report = run(board_source(fill))
                self.assertEqual(report["zones_without_saved_fill_for_layer"], 1)
                self.assertEqual(report["nets"][0]["status"], "saved_reference_fill_unavailable")
                self.assertIsNone(report["nets"][0]["covered_mm"])

    def test_marked_island_does_not_hide_a_gap(self):
        report = run(board_source(box(-1, 4) + box(6, 11) + box(3, 7, flags="(island)")))
        self.assertEqual(report["marked_islands_ignored"], 1)
        self.assertEqual(report["nets"][0]["uncovered_mm"], 2)

    def test_legacy_numbered_nets_and_implicit_single_fill_layer(self):
        source = board_source(box(-1, 11, layer=""), extra='(net 1 "SIG") (net 2 "GND")')
        source = source.replace('(net "SIG")', '(net 1)').replace('(net "GND")', '(net 2) (net_name "GND")')
        self.assertEqual(run(source)["nets"][0]["status"], "covered")

    def test_diagonal_projection_measures_mm_and_marks_same_net_via(self):
        track = '(segment (start 0 0) (end 4 4) (width 0.2) (layer "F.Cu") (net "SIG"))'
        via = '(via (at 4 4) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "SIG"))'
        net = run(board_source(box(-1, 3, -1, 5), track, via))["nets"][0]
        self.assertAlmostEqual(net["uncovered_mm"], 2**0.5, places=5)
        self.assertEqual(net["findings"][0]["signal_via_endpoints_xy_mm"], [(4, 4)])

    def test_requires_physically_adjacent_copper_layers(self):
        with self.assertRaisesRegex(ValueError, "adjacent"):
            audit(parse(board_source(box(-1, 11))), ["SIG"], "F.Cu", "In2.Cu", "GND")

    def test_cli_reports_unchecked_arc_without_touching_source(self):
        arc = '(arc (start 0 0) (mid 1 1) (end 2 0) (width 0.2) (layer "F.Cu") (net "SIG"))'
        with TemporaryDirectory() as directory:
            board = Path(directory) / "fixture.kicad_pcb"
            original = board_source(box(-1, 11), extra=arc).encode()
            board.write_bytes(original)
            result = subprocess.run([sys.executable, str(SCRIPTS / "kicad_plane.py"), str(board), "--net", "SIG",
                                     "--layer", "F.Cu", "--reference-layer", "In1.Cu", "--reference-net", "GND"],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 1, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["nets"][0]["unchecked_arcs"], 1)
            self.assertEqual(report["nets"][0]["status"], "covered")
            self.assertRegex(report["board_sha256"], r"^[a-f0-9]{64}$")
            self.assertEqual(board.read_bytes(), original)
