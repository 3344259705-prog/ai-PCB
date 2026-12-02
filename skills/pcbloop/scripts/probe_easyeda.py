"""Capture read-only evidence from one explicit EasyEDA bridge window."""
import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
from pathlib import Path
import sys


PROBE = """
const wanted = __TARGET__;
const documentType = { PCB: 3, SCHEMATIC_PAGE: 1 }[wanted.document_type];
const readIdentity = async () => {
    const first = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    const project = await eda.dmt_Project.getCurrentProjectInfo();
    const last = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    const isTarget = doc => doc?.uuid === wanted.document_uuid &&
        doc.parentProjectUuid === wanted.project_uuid && doc.documentType === documentType;
    if (project?.uuid !== wanted.project_uuid || !isTarget(first) || !isTarget(last) ||
        first.tabId !== last.tabId) throw new Error('Active project or document differs from target');
    return { tab_id: last.tabId ?? null, ...wanted };
};
const identity = await readIdentity();
const capabilities = {
    source: typeof eda.sys_FileManager?.getDocumentSource === 'function',
    pcb_netlist: typeof eda.pcb_Net?.getNetlist === 'function',
    sch_netlist: typeof eda.sch_Netlist?.getNetlist === 'function',
};
const version = eda.sys_Environment?.getEditorCurrentVersion?.() ?? null;
const source = capabilities.source ? await eda.sys_FileManager.getDocumentSource() : null;
if ((await readIdentity()).tab_id !== identity.tab_id) throw new Error('Active tab changed');
return { identity, capabilities, version, source };
""".strip()


def request(port, path, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=35 if payload else 3)
    try:
        body = None if payload is None else json.dumps(payload)
        headers = {} if body is None else {"Content-Type": "application/json"}
        connection.request("GET" if payload is None else "POST", path, body, headers)
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"Bridge {path} returned HTTP {response.status}")
            data = json.load(response)
    finally:
        connection.close()
    if not isinstance(data, dict):
        raise ValueError(f"Invalid bridge response for {path}")
    return data


def probe(port, window, target, checkpoint=None, include_source=False):
    if not 49620 <= port <= 49629:
        raise ValueError("Port must be in the EasyEDA bridge range 49620–49629")
    if request(port, "/health").get("service") != "easyeda-bridge":
        raise ValueError("EasyEDA bridge handshake failed")
    windows = request(port, "/eda-windows").get("windows")
    if not isinstance(windows, list) or not any(
        isinstance(item, dict) and item.get("windowId") == window and item.get("connected") is True
        for item in windows
    ):
        raise ValueError("Explicit target window is disconnected or missing")
    code = PROBE.replace("__TARGET__", json.dumps(target))
    reply = request(port, "/execute", {"windowId": window, "code": code})
    data = reply.get("result")
    if reply.get("success") is not True or reply.get("windowId") != window or not isinstance(data, dict):
        raise ValueError("Bridge did not confirm the explicit target window")
    identity = data.get("identity")
    if not isinstance(identity, dict) or any(identity.get(k) != v for k, v in target.items()):
        raise ValueError("Active project or document differs from target")
    source = data.get("source")
    capabilities = data.get("capabilities")
    if not isinstance(capabilities, dict):
        raise ValueError("Missing capability observation")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Document source unavailable; cannot establish a revision baseline")
    if target["document_type"] == "PCB":
        first_line = source.lstrip("\ufeff \r\n\t").split("\n", 1)[0].strip()
        raw_header, separator, raw_body = first_line.partition("||")
        if not separator:
            raise ValueError("Missing native PCB source header")
        header = json.loads(raw_header)
        body = json.loads(raw_body.removesuffix("|"))
        if (not isinstance(header, dict) or header.get("type") != "DOCHEAD" or not isinstance(body, dict)
                or body.get("docType") != "PCB" or body.get("uuid") != target["document_uuid"]):
            raise ValueError("Native PCB source does not match the target document")
    result = {
        "format": "pcbloop-easyeda-capture-v1",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "identity": {**identity, "window_id": window, "bridge_port": port},
        "version": data.get("version"),
        "capabilities": capabilities,
        "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "saved_sha256": None,
    }
    if checkpoint:
        with checkpoint.open("rb") as stream:
            result["saved_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    if include_source:
        result["source"] = source
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--window", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--document", required=True)
    parser.add_argument("--type", required=True, choices=("PCB", "SCHEMATIC_PAGE"))
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--include-source", action="store_true", help="Include private native source in stdout")
    args = parser.parse_args()
    target = {"project_uuid": args.project, "document_uuid": args.document, "document_type": args.type}
    try:
        result = probe(args.port, args.window, target, args.checkpoint, args.include_source)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        print(f"Probe blocked: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
