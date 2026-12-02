from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "pcbloop" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import probe_easyeda
import verify


TARGET = {"project_uuid": "fictional-project", "document_uuid": "fictional-board", "document_type": "PCB"}


def capture(second=0):
    return {"format": verify.CAPTURE_FORMAT, "captured_at": f"2026-01-01T00:00:{second:02d}+00:00",
            "identity": {**TARGET, "window_id": "mock-window", "tab_id": "mock-tab", "bridge_port": 49620},
            "version": "mock-4.0", "capabilities": {"source": True},
            "source_sha256": "a" * 64, "saved_sha256": "b" * 64}


def native(records, document=None):
    document = document or TARGET["document_uuid"]
    head = '{"type":"DOCHEAD"}||' + json.dumps({"docType": "PCB", "uuid": document}) + "|"
    lines = [head]
    for kind, uid, ticket, body in records:
        header = json.dumps({"type": kind, "id": uid, "ticket": ticket})
        lines.append(header + "||" + (json.dumps(body) if body is not None else "") + "|")
    source = "\n".join(lines).removesuffix("|")
    evidence = capture()
    evidence["source"] = source
    evidence["source_sha256"] = hashlib.sha256(source.encode()).hexdigest()
    evidence["identity"]["document_uuid"] = document
    return evidence


def netlist(net="PWR", description="old"):
    return {"components": {"u1": {"props": {"Designator": "/control/U1", "Device": "mock-mcu",
                                            "Footprint": "QFN-32", "Description": description},
                                  "pinInfoMap": {"1": {"net": net}, "2": {"net": "GND"}}}},
            "designRule": {"clearance": 0.2}}


def report(counts=None, **fields):
    return {"cad": "EasyEDA", "checker_version": "mock-4.0", "document": "fictional-board",
            "scope": "all enabled rules, errors", "rules_sha256": "c" * 64,
            "revision_sha256": "d" * 64, "run": "complete", "counts": counts, **fields}


class BehaviorCases(unittest.TestCase):
    def test_01_authorized_single_segment_and_out_of_scope_rule(self):
        rule = ("RULE", "clearance", 1, {"gap": 8})
        body = {"netName": "SENSE", "layerId": 1, "startX": 10, "endX": 11, "width": 8}
        line = ("LINE", "new-segment", 2, body)
        expected = [{"type": "LINE", "id": "new-segment", "before_sha256": None,
                     "after_sha256": verify.fingerprint(body)}]
        good = verify.protect(native([rule]), native([rule, line]), [], expected)
        self.assertEqual(good["status"], "pass")
        self.assertEqual(len(good["matched_expected_records"]), 1)
        unsafe = verify.protect(native([rule]), native([("RULE", "clearance", 2, {"gap": 6}), line]), [], expected)
        self.assertEqual(unsafe["protected_changes_by_type"], {"RULE": 1})
        missing = verify.protect(native([rule]), native([rule]), [], expected)
        self.assertEqual(missing["status"], "fail")

    def test_02_user_changes_board_during_planning(self):
        self.assertEqual(verify.guard(capture(), capture(1))["status"], "pass")
        fresh = capture(1)
        fresh["source_sha256"] = "e" * 64
        result = verify.guard(capture(), fresh)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["changed_fields"], ["source_sha256"])

    def test_03_attribute_only_netlist_notice(self):
        schematic, pcb = netlist(), netlist(description="updated")
        pcb["designRule"]["clearance"] = 0.3
        result = verify.netlist_audit(schematic, pcb, [])
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["paired_pins"], 2)
        self.assertEqual([item["property"] for item in result["attribute_differences"]], ["Description"])
        self.assertEqual(result["rule_sections_differ"], ["designRule"])
        self.assertEqual(result["pin_differences"], [])

    def test_04_source_drc_cannot_pass_target(self):
        src = report({})
        dst = report(None, cad="Altium Designer", run="not_run")
        result = verify.drc_audit(dst, src)
        self.assertEqual(result["status"], "not_run")
        self.assertIsNone(result["total"])
        self.assertFalse(result["comparable"])
        self.assertNotIn("category_delta", result)

    def test_05_same_net_counts_can_hide_real_pin_change(self):
        schematic = netlist()
        pcb = netlist("GND")
        pcb["components"]["u1"]["pinInfoMap"]["2"]["net"] = "PWR"
        result = verify.netlist_audit(schematic, pcb, [])
        self.assertEqual(result["status"], "fail")
        self.assertEqual([row["pin"] for row in result["pin_differences"]], ["1", "2"])

    def test_06_inner_plane_nettie_and_fill_are_protected(self):
        records = [("FILL", "bridge", 1, {"layerId": 15, "isBridgingCopper": True, "networkList": ["GND", "PGND"]}),
                   ("POURED", "plane", 1, {"pourFill": [[0, 0, 10, 10]]})]
        modified = [("FILL", "bridge", 2, {"layerId": 15, "isBridgingCopper": False, "networkList": []}),
                    ("POURED", "plane", 2, {"pourFill": [[0, 0, 9, 10]]})]
        result = verify.protect(native(records), native(modified), [])
        self.assertEqual(result["protected_changes_by_type"], {"FILL": 1, "POURED": 1})

    def test_07_disconnected_explicit_window_never_executes(self):
        with patch.object(probe_easyeda, "request", side_effect=[{"service": "easyeda-bridge"}, {"windows": []}]) as api:
            with self.assertRaisesRegex(ValueError, "window is disconnected"):
                probe_easyeda.probe(49620, "mock-window", TARGET)
            self.assertEqual([call.args[1] for call in api.call_args_list], ["/health", "/eda-windows"])

    def test_08_guard_rejects_wrong_document_and_old_observation(self):
        fresh = capture(1)
        fresh["identity"]["document_uuid"] = "other-board"
        self.assertEqual(verify.guard(capture(), fresh)["changed_fields"], ["document_uuid"])
        self.assertIn("current_must_be_a_later_observation", verify.guard(capture(), capture())["missing_evidence"])

    def test_09_drc_report_limit_and_changed_rule_scope(self):
        capped = verify.drc_audit(report({"clearance": 490, "short": 10}, limit=500), report({}))
        self.assertEqual(capped["status"], "truncated")
        self.assertEqual(capped["total"], 500)
        self.assertFalse(capped["comparable"])
        changed = verify.drc_audit(report({}, rules_sha256="f" * 64), report({"clearance": 1}))
        self.assertFalse(changed["comparable"])
        self.assertNotIn("category_delta", changed)

    def test_10_case_alias_does_not_mask_real_split(self):
        left, right = netlist("Pwr"), netlist("PWR")
        result = verify.netlist_audit(left, right, [])
        self.assertEqual(result["pin_differences"][0]["type"], "case_only_unreviewed")
        approved = [{"schematic": "Pwr", "pcb": "PWR", "evidence": "reviewed-pads.json"}]
        self.assertEqual(verify.netlist_audit(left, right, approved)["status"], "pass")
        left["components"]["u1"]["pinInfoMap"]["3"] = {"net": "Pwr"}
        right["components"]["u1"]["pinInfoMap"]["3"] = {"net": "SENSE"}
        split = verify.netlist_audit(left, right, approved)
        self.assertEqual(split["network_splits"], {"Pwr": ["PWR", "SENSE"]})
        self.assertEqual(split["status"], "fail")

    def test_11_native_attribute_approval_preserves_position_and_nets(self):
        attrs = {"Description": "old", "Footprint": "mock"}
        before = [("COMPONENT", "u1", 1, {"x": 10, "attrs": attrs}),
                  ("PAD_NET", "pad", 1, {"padNet": "PWR"})]
        after = [("COMPONENT", "u1", 2, {"x": 10, "attrs": {**attrs, "Description": "new"}}), before[1]]
        approvals = [{"type": "COMPONENT", "id": "u1", "attribute": "Description"}]
        self.assertEqual(verify.protect(native(before), native(after), approvals)["status"], "pass")
        after[0][3]["x"] = 11
        result = verify.protect(native(before), native(after), approvals)
        self.assertEqual(result["protected_changes_by_type"], {"COMPONENT": 1})
        self.assertEqual(result["approved_attributes"], [])

    def test_12_effective_native_records_keep_unknown_types_and_tombstones(self):
        original = ("CUSTOM_RULE", "custom", 1, {"threshold": 2})
        retained = ("BOARD", "outline", 3, {"shape": "sample"})
        baseline = native([original, retained])
        after = native([("CUSTOM_RULE", "custom", 2, None), original, retained])
        result = verify.protect(baseline, after, [])
        self.assertEqual(result["changed_protected_records"][0]["change"], "removed")
        self.assertEqual(result["protected_changes_by_type"], {"CUSTOM_RULE": 1})


class EvidenceIntegrityTests(unittest.TestCase):
    def test_probe_hashes_explicit_window_source_and_checkpoint(self):
        evidence = native([("LINE", "a", 1, {"width": 8})])
        result = {"identity": {**TARGET, "tab_id": "mock-tab"}, "source": evidence["source"],
                  "version": "mock-4.0", "capabilities": {"source": True}}
        responses = [{"service": "easyeda-bridge"}, {"windows": [{"windowId": "mock-window", "connected": True}]},
                     {"success": True, "windowId": "mock-window", "result": result}]
        with tempfile.TemporaryDirectory() as directory, patch.object(probe_easyeda, "request", side_effect=responses) as api:
            checkpoint = Path(directory) / "checkpoint.epro2"
            checkpoint.write_bytes(b"example-checkpoint")
            captured = probe_easyeda.probe(49620, "mock-window", TARGET, checkpoint, True)
            self.assertEqual(captured["source_sha256"], evidence["source_sha256"])
            self.assertEqual(captured["saved_sha256"], hashlib.sha256(b"example-checkpoint").hexdigest())
            self.assertEqual(api.call_args.args[2]["windowId"], "mock-window")
        result["source"] = native([("LINE", "a", 1, {"width": 8})], "other-board")["source"]
        with patch.object(probe_easyeda, "request", side_effect=responses):
            with self.assertRaisesRegex(ValueError, "source does not match"):
                probe_easyeda.probe(49620, "mock-window", TARGET)

    def test_guard_requires_a_saved_checkpoint(self):
        current = capture(1)
        current["saved_sha256"] = None
        self.assertIn("current_checkpoint_unavailable", verify.guard(capture(), current)["missing_evidence"])

    def test_native_capture_rejects_wrong_document_and_truncated_json(self):
        board = native([("LINE", "a", 1, {"width": 8})])
        other = native([("LINE", "a", 1, {"width": 8})], document="other-board")
        self.assertEqual(verify.protect(board, other, [])["status"], "blocked")
        broken = deepcopy(board)
        broken["source"] = broken["source"][:-1]
        with self.assertRaisesRegex(ValueError, "source hash does not match"):
            verify.protect(board, broken, [])
        broken["source_sha256"] = hashlib.sha256(broken["source"].encode()).hexdigest()
        with self.assertRaises(ValueError):
            verify.protect(board, broken, [])

    def test_hidden_attribute_approval_does_not_allow_visible_silk(self):
        attr = {"key": "Name", "value": "old", "keyVisible": False, "valueVisible": True}
        before = native([("ATTR", "tag", 1, attr)])
        after = native([("ATTR", "tag", 2, {**attr, "value": "new"})])
        approval = [{"type": "ATTR", "id": "tag", "attribute": "Name"}]
        self.assertEqual(verify.protect(before, after, approval)["status"], "fail")

    def test_drc_comparable_by_rule_and_version_only_when_complete(self):
        result = verify.drc_audit(report({}, revision_sha256="e" * 64), report({"netlist": 1}))
        self.assertTrue(result["comparable"])
        self.assertEqual(result["category_delta"], {"netlist": -1})
        self.assertEqual(verify.drc_audit(report({}, rules_sha256=None))["status"], "incomplete")

    def test_duplicate_hierarchical_designator_is_invalid(self):
        duplicate = netlist()
        duplicate["components"]["u2"] = deepcopy(duplicate["components"]["u1"])
        with self.assertRaisesRegex(ValueError, "duplicate compiled designator"):
            verify.netlist_audit(duplicate, netlist(), [])

    def test_cli_outputs_status_and_nonzero_for_unrun_drc(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "not-run.json"
            evidence.write_text(json.dumps(report(None, run="not_run")), encoding="utf-8")
            result = subprocess.run([sys.executable, str(SCRIPTS / "verify.py"), "drc", str(evidence)],
                                    capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "not_run")

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable for the embedded probe test")
    def test_read_only_probe_uses_numeric_document_type_and_detects_switch(self):
        code = probe_easyeda.PROBE.replace("__TARGET__", json.dumps(TARGET))
        harness = """
const doc = {uuid: 'fictional-board', parentProjectUuid: 'fictional-project', documentType: 3, tabId: 'mock-tab'};
const eda = {
  dmt_SelectControl: {getCurrentDocumentInfo: async () => ({...doc})},
  dmt_Project: {getCurrentProjectInfo: async () => ({uuid: 'fictional-project'})},
  sys_FileManager: {getDocumentSource: async () => {
    if (process.argv[1] === 'switch') doc.uuid = 'other-board';
    return 'example source';
  }},
  sys_Environment: {getEditorCurrentVersion: () => 'mock-4.0'},
};
"""
        script = harness + "(async () => {" + code + "})().then(r => console.log(JSON.stringify(r)), e => { console.error(e.message); process.exitCode = 1; });"
        ready = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(ready.returncode, 0, ready.stderr)
        self.assertEqual(json.loads(ready.stdout)["identity"]["document_uuid"], TARGET["document_uuid"])
        switched = subprocess.run(["node", "-e", script, "switch"], capture_output=True, text=True, check=False)
        self.assertEqual(switched.returncode, 1)
        self.assertIn("differs from target", switched.stderr)
