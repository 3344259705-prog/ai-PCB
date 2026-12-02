"""Compare straight KiCad trace projections to saved copper on an adjacent layer."""
import argparse
import hashlib
import json
from math import dist
from pathlib import Path
import sys

from kicad_trace import copper_layers, entries, has_option, net_key, one, parse, point, trace_segments


EPS_MM = 1e-8


def zone_layers(zone, layers):
    selected = (one(zone, "layers") or one(zone, "layer"))[1:]
    return [layer for layer in layers if layer in selected or "*.Cu" in selected
            or ("F&B.Cu" in selected and layer in ("F.Cu", "B.Cu"))]


def reference_fill(board, layers, layer, net, names):
    polygons = []
    missing = 0
    islands = 0
    for zone in entries(board, "zone"):
        zone_net = one(zone, "net_name")[1:]
        zone_net = zone_net[0] if zone_net else names.get(net_key(zone), net_key(zone))
        selected = zone_layers(zone, layers)
        if zone_net != net or layer not in selected or one(zone, "keepout"):
            continue
        on_layer = []
        for fill in entries(zone, "filled_polygon"):
            explicit = one(fill, "layer")[1:]
            if explicit == [layer] or (not explicit and selected == [layer]):
                on_layer.append(fill)
        if not on_layer:
            missing += 1
        for fill in on_layer:
            if has_option(fill, "island"):
                islands += 1
                continue
            vertices = [point(row[1:]) for row in entries(one(fill, "pts"), "xy")]
            if len(set(vertices)) < 3:
                raise ValueError("Invalid saved copper polygon")
            polygons.append(vertices)
    return polygons, missing, islands


def segment_frame(segment):
    length = dist(segment.start, segment.end)
    ux, uy = ((b - a) / length for a, b in zip(segment.start, segment.end))
    return length, ux, uy


def clipped_ranges(length, pairs):
    for left, right in pairs:
        left, right = max(0.0, left), min(length, right)
        if right - left > EPS_MM:
            yield left, right


def scan_polygon(polygon, start, length, ux, uy):
    vertices = []
    for x, y in polygon:
        dx, dy = x - start[0], y - start[1]
        normal = ux * dy - uy * dx
        vertices.append((ux * dx + uy * dy, 0.0 if abs(normal) <= EPS_MM else normal))
    crossings = []
    boundary = []
    for (x1, y1), (x2, y2) in zip(vertices, vertices[1:] + vertices[:1]):
        if y1 == y2 == 0.0:
            boundary.append(tuple(sorted((x1, x2))))
        elif (y1 > 0) != (y2 > 0):
            crossings.append(x1 + (x2 - x1) * (-y1 / (y2 - y1)))
    # Half-open crossings preserve parity for holes and for doubled bridge edges.
    crossings.sort()
    copper = list(clipped_ranges(length, zip(crossings[::2], crossings[1::2])))
    return copper, list(clipped_ranges(length, boundary))


def classify_ranges(length, groups):
    cuts = sorted({0.0, length} | {p for _, ranges in groups for pair in ranges for p in pair})
    spans = []
    for start, end in zip(cuts, cuts[1:]):
        if end - start <= EPS_MM:
            continue
        midpoint = (start + end) / 2
        status = next((label for label, ranges in groups if any(a < midpoint < b for a, b in ranges)), "uncovered")
        if spans and spans[-1][0] == status and start - spans[-1][2] <= EPS_MM:
            spans[-1] = status, spans[-1][1], end
        else:
            spans.append((status, start, end))
    return spans


def project_segment(segment, polygons):
    length, ux, uy = segment_frame(segment)
    copper = []
    boundary = []
    for polygon in polygons:
        inside, edges = scan_polygon(polygon, segment.start, length, ux, uy)
        if edges:
            spans = classify_ranges(length, [("boundary", edges), ("covered", inside)])
            inside = [(a, b) for status, a, b in spans if status == "covered"]
        copper.extend(inside)
        boundary.extend(edges)
    # Copper from another polygon can cover a collinear edge of the first polygon.
    spans = classify_ranges(length, [("covered", copper), ("boundary", boundary)])
    return length, spans


def via_points(board, net, signal_layer):
    layers = copper_layers(board)
    index = layers.index(signal_layer)
    points = set()
    for via in entries(board, "via"):
        if net_key(via) != net:
            continue
        span = [layers.index(layer) for layer in one(via, "layers")[1:]]
        if len(span) == 2 and min(span) <= index <= max(span):
            points.add(point(one(via, "at")[1:]))
    return points


def project_net(board, names, net, signal_layer, polygons):
    keys = {key for key, value in names.items() if value == net} | {net}
    if len(keys - {net}) > 1:
        raise ValueError(f"Ambiguous KiCad net name {net}")
    key = next(iter(keys - {net}), net)
    straight = [seg for seg in trace_segments(board, key) if seg.layer == signal_layer and seg.start != seg.end]
    arcs = sum(net_key(item) == key and one(item, "layer")[1:] == [signal_layer] for item in entries(board, "arc"))
    total = sum(dist(seg.start, seg.end) for seg in straight)
    result = {"net": net, "straight_segments": len(straight), "unchecked_arcs": arcs,
              "straight_mm": round(total, 6), "covered_mm": None, "uncovered_mm": None, "boundary_mm": None}
    if not straight:
        return {**result, "status": "no_straight_segments"}
    if not polygons:
        return {**result, "status": "saved_reference_fill_unavailable"}

    vias = via_points(board, key, signal_layer)
    lengths = dict.fromkeys(("covered", "uncovered", "boundary"), 0.0)
    findings = []
    for seg in straight:
        length, spans = project_segment(seg, polygons)
        for status, a, b in spans:
            lengths[status] += b - a
            if status == "covered":
                continue
            coords = [point([x + (y - x) * offset / length for x, y in zip(seg.start, seg.end)])
                      for offset in (a, b)]
            findings.append({"segment": seg.label, "status": status, "length_mm": round(b - a, 6),
                             "start_xy_mm": coords[0], "end_xy_mm": coords[1],
                             "signal_via_endpoints_xy_mm": [xy for xy in coords if xy in vias]})
    status = "covered"
    if lengths["uncovered"] > EPS_MM:
        status = "gaps"
    elif lengths["boundary"] > EPS_MM:
        status = "boundary"
    return {**result, "status": status, "findings": findings,
            **{f"{name}_mm": round(value, 6) for name, value in lengths.items()}}


def audit(board, nets, signal_layer, ref_layer, ref_net):
    layers = copper_layers(board)
    if (signal_layer not in layers or ref_layer not in layers
            or abs(layers.index(signal_layer) - layers.index(ref_layer)) != 1):
        raise ValueError("Select two adjacent copper layers in the actual stackup")
    if ref_net in nets:
        raise ValueError("Signal and reference net must be distinct")
    names = {row[1]: row[2] for row in entries(board, "net") if len(row) >= 3}
    polygons, missing, islands = reference_fill(board, layers, ref_layer, ref_net, names)
    return {"signal_layer": signal_layer, "reference_layer": ref_layer, "reference_net": ref_net,
            "scope": "straight_trace_centerline_vs_saved_zone_fill",
            "saved_polygons_used": len(polygons), "zones_without_saved_fill_for_layer": missing,
            "marked_islands_ignored": islands,
            "nets": [project_net(board, names, net, signal_layer, polygons) for net in dict.fromkeys(nets)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", type=Path)
    parser.add_argument("--net", required=True, action="append")
    parser.add_argument("--layer", required=True)
    parser.add_argument("--reference-layer", required=True)
    parser.add_argument("--reference-net", required=True)
    args = parser.parse_args()
    try:
        raw = args.board.read_bytes()
        board = parse(raw.decode("utf-8-sig"))
        if not board or board[0] != "kicad_pcb":
            raise ValueError("Expected a KiCad PCB file")
        result = audit(board, args.net, args.layer, args.reference_layer, args.reference_net)
    except (OSError, ValueError, IndexError) as exc:
        print(f"Invalid board or projection scope: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"board_sha256": hashlib.sha256(raw).hexdigest(), **result}, indent=2))
    complete = not result["zones_without_saved_fill_for_layer"] and all(
        net["status"] == "covered" and not net["unchecked_arcs"] for net in result["nets"])
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
