"""Compare captured PCB evidence. This program reads local files and emits JSON."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys


CAPTURE_FORMAT = "pcbloop-easyeda-capture-v1"
IDENTITY_FIELDS = ("project_uuid", "document_uuid", "document_type", "window_id", "bridge_port", "tab_id")
STRUCTURAL_PROPERTIES = {"Unique ID", "Device", "Footprint", "Symbol", "Convert to PCB", "Add into BOM", "Designator"}
RULE_FIELDS = ("designRule", "netClass", "differentialPair", "equalLengthNetGroup")
DESCRIPTIVE_ATTRIBUTES = {"Name", "Description", "FootprintDescription"}


def mapping(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def changes(before, after):
    return [key for key in sorted(before.keys() | after.keys())
            if key not in before or key not in after or canonical(before[key]) != canonical(after[key])]


def guard(baseline, current):
    reasons = []
    for name, capture in (("baseline", baseline), ("current", current)):
        if capture.get("format") != CAPTURE_FORMAT:
            raise ValueError(f"Invalid {name} capture format")
        identity = mapping(capture.get("identity"), name + " identity")
        if any(not nonempty(identity.get(key)) for key in IDENTITY_FIELDS if key != "bridge_port"):
            reasons.append(f"{name}_identity_incomplete")
        port = identity.get("bridge_port")
        if type(port) is not int or not 49620 <= port <= 49629:
            reasons.append(f"{name}_bridge_unverified")
        if not nonempty(capture.get("version")):
            reasons.append(f"{name}_version_unavailable")
        if not digest(capture.get("source_sha256")):
            reasons.append(f"{name}_source_unavailable")
        if not digest(capture.get("saved_sha256")):
            reasons.append(f"{name}_checkpoint_unavailable")
        capabilities = mapping(capture.get("capabilities"), name + " capabilities")
        if capabilities.get("source") is not True:
            reasons.append(f"{name}_source_capability_unavailable")

    changed = [key for key in IDENTITY_FIELDS
               if baseline["identity"].get(key) != current["identity"].get(key)]
    changed += [key for key in ("source_sha256", "saved_sha256", "version", "capabilities")
                if baseline.get(key) != current.get(key)]
    try:
        before = datetime.fromisoformat(baseline["captured_at"])
        after = datetime.fromisoformat(current["captured_at"])
        if before.utcoffset() is None or after.utcoffset() is None or after <= before:
            reasons.append("current_must_be_a_later_observation")
    except (KeyError, TypeError, ValueError):
        reasons.append("capture_timestamp_unavailable")
    return {"status": "blocked" if reasons or changed else "pass",
            "missing_evidence": reasons, "changed_fields": changed}


def netlist_components(netlist):
    components = {}
    for component in mapping(netlist.get("components"), "JLCEDA netlist components").values():
        props = mapping(component.get("props"), "component props")
        ref = props.get("Designator")
        if not nonempty(ref) or ref in components:
            raise ValueError("Missing or duplicate compiled designator; verify hierarchy before comparing")
        pins = {}
        for number, pin in mapping(component.get("pinInfoMap"), f"{ref} pinInfoMap").items():
            pin = mapping(pin, f"{ref}.{number}")
            if not isinstance(pin.get("net"), str):
                raise ValueError(f"Missing net value for {ref}.{number}; use an empty string for an unconnected pin")
            pins[number] = pin["net"]
        components[ref] = (props, pins)
    if not components:
        raise ValueError("No compiled components to compare")
    return components


def approved_aliases(entries):
    aliases, targets = {}, set()
    if not isinstance(entries, list):
        raise ValueError("Approved aliases must be an array")
    for entry in entries:
        entry = mapping(entry, "alias")
        source, target, evidence = (entry.get(key) for key in ("schematic", "pcb", "evidence"))
        if not all(map(nonempty, (source, target, evidence))) or source == target:
            raise ValueError("Each alias needs two distinct network names and a reference to review evidence")
        if source in aliases or target in targets:
            raise ValueError("Approved alias pairs must be one-to-one")
        aliases[source] = target
        targets.add(target)
    return aliases


def netlist_audit(schematic, pcb, aliases):
    sch_parts, pcb_parts = netlist_components(schematic), netlist_components(pcb)
    aliases = approved_aliases(aliases)
    missing = sorted(sch_parts.keys() - pcb_parts.keys())
    extra = sorted(pcb_parts.keys() - sch_parts.keys())
    structural, attributes, pins, alias_matches = [], [], [], []
    paired = 0
    forward, reverse = defaultdict(set), defaultdict(set)
    for ref in sorted(sch_parts.keys() & pcb_parts.keys()):
        sch_props, sch_pins = sch_parts[ref]
        pcb_props, pcb_pins = pcb_parts[ref]
        for key in changes(sch_props, pcb_props):
            row = {"ref": ref, "property": key, "schematic": sch_props.get(key), "pcb": pcb_props.get(key)}
            (structural if key in STRUCTURAL_PROPERTIES else attributes).append(row)
        for pin in sorted(sch_pins.keys() | pcb_pins.keys()):
            left, right = sch_pins.get(pin), pcb_pins.get(pin)
            row = {"ref": ref, "pin": pin, "schematic": left, "pcb": right}
            if left is None or right is None:
                pins.append({**row, "type": "unmatched_pin"})
                continue
            paired += 1
            if left and right:
                forward[left].add(right)
                reverse[right].add(left)
            if left == right:
                continue
            if left and aliases.get(left) == right:
                alias_matches.append(row)
                continue
            category = "case_only_unreviewed" if left.casefold() == right.casefold() else "net_difference"
            pins.append({**row, "type": category})
    splits = {key: sorted(nets) for key, nets in forward.items() if len(nets) > 1}
    merges = {key: sorted(nets) for key, nets in reverse.items() if len(nets) > 1}
    rule_fields = changes({key: schematic[key] for key in RULE_FIELDS if key in schematic},
                          {key: pcb[key] for key in RULE_FIELDS if key in pcb})
    status = "fail" if missing or extra or structural or pins or splits or merges else "pass"
    if status == "pass" and not paired:
        status = "incomplete"
    return {"status": status, "scope": "compiled_components_and_pin_assignments",
            "schematic_sha256": fingerprint(schematic), "pcb_sha256": fingerprint(pcb),
            "paired_pins": paired, "missing_pcb_components": missing, "extra_pcb_components": extra,
            "structural_differences": structural, "attribute_differences": attributes,
            "rule_sections_differ": rule_fields, "pin_differences": pins,
            "approved_alias_matches": alias_matches, "network_splits": splits, "network_merges": merges}


def pcb_records(capture):
    source = capture.get("source")
    if not nonempty(source):
        raise ValueError("Expected an EasyEDA PCB capture containing native source")
    identity = capture.get("identity")
    if identity is None:
        doc = mapping(capture.get("doc"), "historical capture doc")
        identity = {"project_uuid": doc.get("parentProjectUuid"), "document_uuid": doc.get("uuid"),
                    "document_type": "PCB" if doc.get("documentType") == 3 else None}
    identity = mapping(identity, "capture identity")
    project, document = (identity.get(key) for key in ("project_uuid", "document_uuid"))
    if not nonempty(project) or not nonempty(document) or identity.get("document_type") != "PCB":
        raise ValueError("Missing explicit project/PCB identity in native capture")
    sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
    if capture.get("format") == CAPTURE_FORMAT and capture.get("source_sha256") != sha:
        raise ValueError("Native capture source hash does not match")

    head = None
    records = {}
    lines = source.lstrip("\ufeff").rstrip().splitlines()
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        raw_header, separator, raw_body = line.strip().partition("||")
        if not separator or (not raw_body.endswith("|") and number != len(lines)):
            raise ValueError(f"Unsupported or truncated EasyEDA native record at line {number}")
        header = mapping(json.loads(raw_header, object_pairs_hook=reject_duplicate_keys), "native record header")
        body_text = raw_body.removesuffix("|").strip()
        body = json.loads(body_text, object_pairs_hook=reject_duplicate_keys) if body_text else None
        if body is not None:
            mapping(body, "native record body")
        kind = header.get("type")
        if kind == "DOCHEAD":
            if head is not None or records or body is None or body.get("docType") != "PCB" or body.get("uuid") != document:
                raise ValueError("Expected one PCB document header matching the capture identity")
            head = body
            continue
        uid, ticket = header.get("id"), header.get("ticket", 0)
        if head is None or not nonempty(kind) or not nonempty(uid) or type(ticket) is not int:
            raise ValueError("Invalid native record type, ID or ticket")
        key = (kind, uid)
        previous = records.get(key)
        if previous and ticket == previous[0] and canonical(body) != canonical(previous[1]):
            raise ValueError(f"Conflicting native revisions for {kind} {uid}")
        if previous is None or ticket >= previous[0]:
            records[key] = (ticket, body)
    effective = {key: body for key, (_, body) in records.items() if body is not None}
    if head is None or not effective:
        raise ValueError("PCB capture lacks a document header or effective records")
    return (project, document), sha, effective


def allowed_attribute_changes(entries):
    if not isinstance(entries, list):
        raise ValueError("Approved attribute changes must be an array")
    allowed = set()
    for entry in entries:
        entry = mapping(entry, "approved attribute change")
        kind, uid, name = (entry.get(key) for key in ("type", "id", "attribute"))
        if kind not in ("COMPONENT", "ATTR") or not nonempty(uid) or name not in DESCRIPTIVE_ATTRIBUTES:
            raise ValueError("Approve only named descriptive attributes on explicit native COMPONENT or ATTR IDs")
        allowed.add((kind, uid, name))
    return allowed


def descriptive_change(kind, uid, old, new, allowed):
    if kind == "COMPONENT" and old is not None and new is not None:
        if changes(old, new) == ["attrs"]:
            keys = changes(mapping(old.get("attrs"), "old component attrs"),
                           mapping(new.get("attrs"), "new component attrs"))
            return keys if all((kind, uid, key) in allowed for key in keys) else []
    if kind == "ATTR":
        record = old if old is not None else new
        name = record.get("key")
        if (kind, uid, name) in allowed and all(
            item is None or (item.get("keyVisible") is False and item.get("valueVisible") is False)
            for item in (old, new)
        ) and (old is None or new is None or changes(old, new) == ["value"]):
            return [name]
    return []


def expected_records(entries):
    if not isinstance(entries, list):
        raise ValueError("Expected changes must be an array")
    expected = {}
    for entry in entries:
        entry = mapping(entry, "expected native change")
        kind, uid = entry.get("type"), entry.get("id")
        old, new = (entry.get(key) for key in ("before_sha256", "after_sha256"))
        if (not nonempty(kind) or not nonempty(uid) or (kind, uid) in expected or old == new
                or not all(key in entry for key in ("before_sha256", "after_sha256"))
                or any(value is not None and not digest(value) for value in (old, new))):
            raise ValueError("Expected changes need unique native IDs and two distinct SHA-256 values or null for absence")
        expected[(kind, uid)] = (old, new)
    return expected


def protect(before, after, approvals, expected=None):
    old_id, old_sha, old_records = pcb_records(before)
    new_id, new_sha, new_records = pcb_records(after)
    if old_id != new_id:
        return {"status": "blocked", "reason": "different_project_or_pcb", "before_sha256": old_sha,
                "after_sha256": new_sha}
    allowed = allowed_attribute_changes(approvals)
    planned = expected_records([] if expected is None else expected)
    protected, approved, matched = [], [], []
    for kind, uid in changes(old_records, new_records):
        old, new = old_records.get((kind, uid)), new_records.get((kind, uid))
        row = {"type": kind, "id": uid,
               "change": "added" if old is None else "removed" if new is None else "modified",
               "before_sha256": fingerprint(old) if old is not None else None,
               "after_sha256": fingerprint(new) if new is not None else None}
        key = (kind, uid)
        if key in planned:
            if (row["before_sha256"], row["after_sha256"]) == planned[key]:
                matched.append(row)
                del planned[key]
            else:
                protected.append(row)
            continue
        attributes = descriptive_change(kind, uid, old, new, allowed)
        if attributes:
            approved.append({**row, "attributes": attributes})
        else:
            protected.append(row)
    return {"status": "fail" if protected or planned else "pass", "scope": "effective_native_pcb_records",
            "before_sha256": old_sha, "after_sha256": new_sha, "approved_attributes": approved,
            "matched_expected_records": matched,
            "unmatched_expected_records": [{"type": kind, "id": uid} for kind, uid in sorted(planned)],
            "changed_protected_records": protected,
            "protected_changes_by_type": dict(Counter(row["type"] for row in protected))}


def drc_result(report):
    run = report.get("run")
    if run not in ("complete", "truncated", "not_run", "incomplete"):
        raise ValueError("Invalid DRC run status")
    fields = ("cad", "checker_version", "document", "scope", "rules_sha256", "revision_sha256")
    result = {key: report.get(key) for key in fields}
    if run == "not_run":
        if report.get("counts") is not None:
            raise ValueError("An unrun DRC cannot supply counts")
        return {**result, "status": "not_run", "counts": None, "total": None}
    counts = mapping(report.get("counts"), "DRC counts")
    if any(not nonempty(kind) or type(count) is not int or count < 0 for kind, count in counts.items()):
        raise ValueError("DRC counts must be nonnegative integers keyed by category")
    total = sum(counts.values())
    limit = report.get("limit")
    if limit is not None and (type(limit) is not int or limit <= 0):
        raise ValueError("Invalid DRC report limit")
    if run == "truncated" or (limit is not None and total >= limit):
        status = "truncated"
    elif run == "incomplete" or not all(nonempty(value) for value in result.values()) or not all(
        digest(result[key]) for key in ("rules_sha256", "revision_sha256")
    ):
        status = "incomplete"
    else:
        status = "fail" if total else "pass"
    return {**result, "status": status, "counts": counts, "total": total, "limit": limit}


def drc_audit(report, against=None):
    current = drc_result(report)
    if against is None:
        return current
    baseline = drc_result(against)
    keys = ("cad", "checker_version", "document", "scope", "rules_sha256")
    comparable = (baseline["status"] in ("pass", "fail") and current["status"] in ("pass", "fail")
                  and all(baseline[key] == current[key] for key in keys))
    current["baseline"] = baseline
    current["comparable"] = comparable
    if comparable:
        old, new = baseline["counts"], current["counts"]
        current["category_delta"] = {key: new.get(key, 0) - old.get(key, 0) for key in sorted(old.keys() | new.keys())}
    return current


def reject_duplicate_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON object key")
    return result


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=reject_duplicate_keys)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("guard", help="Check immediate re-observation against the planned baseline")
    sub.add_argument("baseline", type=Path)
    sub.add_argument("current", type=Path)
    sub = commands.add_parser("netlist", help="Compare two compiled JLCEDA JSON netlists")
    sub.add_argument("schematic", type=Path)
    sub.add_argument("pcb", type=Path)
    sub.add_argument("--aliases", type=Path)
    sub = commands.add_parser("protect", help="Check effective records of two native EasyEDA PCB captures")
    sub.add_argument("before", type=Path)
    sub.add_argument("after", type=Path)
    sub.add_argument("--allow-attributes", type=Path)
    sub.add_argument("--expect-records", type=Path)
    sub = commands.add_parser("drc", help="Classify DRC evidence and compare only like-for-like reports")
    sub.add_argument("report", type=Path)
    sub.add_argument("--against", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "guard":
            result = guard(load(args.baseline), load(args.current))
        elif args.command == "netlist":
            result = netlist_audit(load(args.schematic), load(args.pcb), load(args.aliases) if args.aliases else [])
        elif args.command == "protect":
            result = protect(load(args.before), load(args.after),
                             load(args.allow_attributes) if args.allow_attributes else [],
                             load(args.expect_records) if args.expect_records else [])
        else:
            result = drc_audit(load(args.report), load(args.against) if args.against else None)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        print(f"Invalid evidence: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
