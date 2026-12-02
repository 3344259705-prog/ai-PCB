"""Read selected KiCad pad-to-pad trace geometry without writing to CAD files."""
import argparse
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
import hashlib
import heapq
from itertools import combinations, product
import json
from math import cos, dist, isfinite, radians, sin
from pathlib import Path
import re
import sys


TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|;[^\r\n]*|[()]|[^\s()";]+')
MIN_OVERLAP_MM = 0.000001


def parse(source):
    stack = [[]]
    for match in TOKEN.finditer(source):
        token = match[0]
        if token == "(":
            stack.append([])
        elif token == ")":
            if len(stack) == 1:
                raise ValueError("Unbalanced KiCad document")
            node = stack.pop()
            stack[-1].append(node)
        elif not token.startswith(";"):
            stack[-1].append(token[1:-1] if token.startswith('"') else token)
    if len(stack) != 1 or len(stack[0]) != 1 or not isinstance(stack[0][0], list):
        raise ValueError("Expected one complete KiCad document")
    return stack[0][0]


def entries(node, *names):
    return [child for child in node if isinstance(child, list) and child and child[0] in names]


def one(node, kind):
    return next(iter(entries(node, kind)), [])


def properties(node):
    values = {child[1]: child[2] for child in entries(node, "property") if len(child) >= 3}
    for child in entries(node, "fp_text"):
        if child[1] in ("reference", "value"):
            values.setdefault(child[1].capitalize(), child[2])
    return values


def point(coords):
    return tuple(round(float(x), 6) for x in coords[:2])


def pad_point(footprint, pad):
    x, y, *angle = map(float, one(footprint, "at")[1:])
    u, v, *_ = map(float, one(pad, "at")[1:])
    a = radians(angle[0] if angle else 0)
    return point((x + cos(a) * u + sin(a) * v, y - sin(a) * u + cos(a) * v))


def copper_layers(board):
    return [layer[1] for layer in one(board, "layers")[1:] if layer[1].endswith(".Cu")]


def board_footprints(board):
    footprints = {}
    for part in entries(board, "module", "footprint"):
        ref = properties(part).get("Reference")
        if ref is not None:
            footprints.setdefault(ref, []).append(part)
    return footprints


def locate(footprints, label):
    ref, sep, number = label.rpartition(".")
    if not sep or len(footprints.get(ref, ())) != 1:
        raise ValueError(f"Expected a unique footprint reference in {label}")
    part, = footprints[ref]
    pads = [pad for pad in entries(part, "pad") if pad[1] == number]
    if len(pads) != 1 or pads[0][2] == "np_thru_hole":
        raise ValueError(f"Expected one electrical pad named {label}")
    return part, pads[0]


def net_key(node):
    return next(iter(one(node, "net")[1:]), "")


def has_option(node, *names):
    return bool(entries(node, *names)) or any(name in node for name in names)


def pad_layers(pad, layers):
    declared = one(pad, "layers")[1:]
    if has_option(pad, "remove_unused_layer", "remove_unused_layers", "padstack"):
        return []
    return [layer for layer in layers if layer in declared or "*.Cu" in declared]


@dataclass(frozen=True)
class Segment:
    label: str
    start: tuple
    end: tuple
    layer: str
    width: float


def trace_segments(board, net):
    segments = []
    for index, item in enumerate(entries(board, "segment"), start=1):
        if net_key(item) != net:
            continue
        a, b = (point(one(item, key)[1:]) for key in ("start", "end"))
        width = float(one(item, "width")[1])
        if not isfinite(width) or width <= 0:
            raise ValueError("Track width must be positive")
        segments.append(Segment(f"segment#{index}", a, b, one(item, "layer")[1], width))
    return segments


def centerline_path(board, segments, net, layers, starts, goals):
    graph = defaultdict(list)

    def edge(left, right, length, transitions):
        graph[left].append((right, length, transitions))
        graph[right].append((left, length, transitions))

    for seg in segments:
        edge((seg.start, seg.layer), (seg.end, seg.layer), dist(seg.start, seg.end), 0)
    for via in entries(board, "via"):
        if net_key(via) != net or has_option(via, "remove_unused_layers", "padstack", "backdrill"):
            continue
        at = point(one(via, "at")[1:])
        outer = sorted(layers.index(layer) for layer in one(via, "layers")[1:])
        span = layers[outer[0]:outer[-1] + 1]
        for left, right in combinations(span, 2):
            edge((at, left), (at, right), 0, 1)

    queue = [(0.0, 0, node, (node[1],)) for node in starts if node in graph]
    heapq.heapify(queue)
    seen = set()
    while queue:
        length, transitions, node, path_layers = heapq.heappop(queue)
        if node in seen:
            continue
        if node in goals:
            return {"track_centerline_mm": round(length, 3), "via_layer_transitions": transitions,
                    "route_layers": sorted(set(path_layers))}
        seen.add(node)
        for neighbor, extra, changes in graph[node]:
            if neighbor not in seen:
                heapq.heappush(queue, (length + extra, transitions + changes, neighbor, (*path_layers, neighbor[1])))
    return None


@dataclass(frozen=True)
class SurfacePad:
    label: str
    center: tuple
    angle: float
    half_width: float
    half_height: float
    radius: float

    def overlap(self, endpoint, track_radius):
        x, y = (a - b for a, b in zip(endpoint, self.center))
        u = cos(self.angle) * x - sin(self.angle) * y
        v = sin(self.angle) * x + cos(self.angle) * y
        # A rounded rectangle is its inner box expanded by the corner radius.
        dx = max(0.0, abs(u) - (self.half_width - self.radius))
        dy = max(0.0, abs(v) - (self.half_height - self.radius))
        return self.radius + track_radius - dist((0.0, 0.0), (dx, dy))


def surface_pads(footprints, net):
    for ref, parts in footprints.items():
        if len(parts) != 1:
            continue
        part, = parts
        if one(part, "layer")[1] != "F.Cu":
            continue
        pads = entries(part, "pad")
        numbers = Counter(pad[1] for pad in pads)
        for pad in pads:
            if (numbers[pad[1]] != 1 or net_key(pad) != net or pad[2] != "smd" or "F.Cu" not in one(pad, "layers")[1:]
                    or pad[3] not in ("rect", "roundrect") or entries(pad, "chamfer", "padstack")):
                continue
            width, height = map(float, one(pad, "size")[1:3])
            if not all(isfinite(value) and value > 0 for value in (width, height)):
                raise ValueError("Pad dimensions must be positive")
            ratio = one(pad, "roundrect_rratio")
            if pad[3] == "roundrect" and not ratio:
                continue
            radius = min(width, height) * float(ratio[1]) if pad[3] == "roundrect" else 0.0
            if not 0 <= radius <= min(width, height) / 2:
                continue
            angle = one(pad, "at")[3:]
            yield SurfacePad(f"{ref}.{pad[1]}", pad_point(part, pad), radians(float(angle[0])) if angle else 0.0,
                             width / 2, height / 2, radius)


def surface_path(segments, pads, first, second):
    if not {first, second} <= {pad.label for pad in pads}:
        return None
    graph = defaultdict(list)

    def connect(left, right, kind, margin, xy):
        if margin > MIN_OVERLAP_MM:
            witness = {"objects": [left, right], "kind": kind, "overlap_margin_mm": round(margin, 6),
                       "endpoints_xy_mm": xy}
            graph[left].append((right, witness))
            graph[right].append((left, witness))

    for seg in segments:
        for pad in pads:
            margin, endpoint = max((pad.overlap(p, seg.width / 2), p) for p in (seg.start, seg.end))
            connect(seg.label, pad.label, "track_end_to_pad", margin, [endpoint, pad.center])
    for a, b in combinations(segments, 2):
        p, q = min(product((a.start, a.end), (b.start, b.end)), key=lambda xy: dist(*xy))
        connect(a.label, b.label, "track_end_to_track_end", (a.width + b.width) / 2 - dist(p, q), [p, q])

    previous = {first: (None, None)}
    pending = deque([first])
    while pending and second not in previous:
        current = pending.popleft()
        for neighbor, witness in graph[current]:
            if neighbor not in previous:
                previous[neighbor] = (current, witness)
                pending.append(neighbor)
    if second not in previous:
        return None
    evidence = []
    current = second
    while current != first:
        current, witness = previous[current]
        evidence.append(witness)
    return list(reversed(evidence))


def trace_between(board, footprints, first, second):
    if first == second:
        raise ValueError("Select two different pads")
    left, a = locate(footprints, first)
    right, b = locate(footprints, second)
    start, end = pad_point(left, a), pad_point(right, b)
    net = net_key(a)
    result = {"from": first, "to": second, "from_xy_mm": start, "to_xy_mm": end,
              "pad_distance_mm": round(dist(start, end), 3), "track_centerline_mm": None}
    if not net or net == "0" or net != net_key(b):
        return {**result, "status": "different_or_missing_net"}
    names = {item[1]: item[2] for item in entries(board, "net")}
    result["net"] = names.get(net, net)
    layers = copper_layers(board)
    segments = trace_segments(board, net)
    exact = centerline_path(board, segments, net, layers, [(start, layer) for layer in pad_layers(a, layers)],
                            {(end, layer) for layer in pad_layers(b, layers)})
    if exact is not None:
        return {**result, **exact, "status": "centerline_path"}
    contacts = surface_path([seg for seg in segments if seg.layer == "F.Cu"],
                            list(surface_pads(footprints, net)), first, second)
    if contacts is not None:
        return {**result, "status": "copper_contact_path", "route_layers": ["F.Cu"],
                "via_layer_transitions": 0, "contacts": contacts}
    return {**result, "status": "inconclusive"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", type=Path)
    parser.add_argument("--pair", action="append", nargs=2, required=True, metavar=("FROM", "TO"))
    args = parser.parse_args()
    try:
        raw = args.board.read_bytes()
        board = parse(raw.decode("utf-8-sig"))
        if not board or board[0] != "kicad_pcb":
            raise ValueError("Expected a KiCad PCB file")
        footprints = board_footprints(board)
        results = [trace_between(board, footprints, *pair) for pair in args.pair]
    except (OSError, ValueError, IndexError) as exc:
        print(f"Invalid board or endpoints: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"board_sha256": hashlib.sha256(raw).hexdigest(), "measurements": results}, indent=2))
    return 0 if all(item["status"] in ("centerline_path", "copper_contact_path") for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
