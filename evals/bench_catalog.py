"""Compare the two MCP catalogs without editing config or touching the desktop."""
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "antigravity-skydive" / "scripts"))
from connect_hosts import launch
from verify_hosts import Client

CORE = {
    "pc-brain": {"gate_status", "jarvis", "jarvis_batch", "inspect_screen_map", "smart_action"},
    "skydive-overlay": {"skydive_status", "pause_skydive", "confirm_action"},
}


def measure(host, service, profile, env):
    entry = launch(host, service)
    cmd = [entry["command"], *entry["args"]]
    with contextlib.closing(Client(cmd, dict(env, JARVIS_MCP_PROFILE=profile))) as client:
        client.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "catalog-check", "version": "1"}})
        client.call("notifications/initialized", notify=True)
        tools = client.call("tools/list")["tools"]
        names = {tool["name"] for tool in tools}
        if not CORE[service] <= names or (profile == "compact") != (names == CORE[service]):
            raise RuntimeError(f"Unexpected catalog for {host}/{service}/{profile}")
        if service == "pc-brain":
            res = client.tool("jarvis_batch", steps=["youtube new songs in Brave", "list fields"],
                              request_id="catalog-check", dry_run=True)
            if res.get("host") != host or res.get("code") != "DRY_RUN":
                raise RuntimeError("Unexpected host or plan")
        return len(tools), len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode())


def main():
    with tempfile.TemporaryDirectory(prefix="jarvis_catalog_") as tmp:
        env = dict(os.environ, SKYDIVE_DATA_DIR=str(Path(tmp) / "hud"), PC_BRAIN_DATA_DIR=str(Path(tmp) / "pc"),
                   SKYDIVE_PIPE_NAME="JarvisCatalog_" + uuid.uuid4().hex,
                   PC_BRAIN_MUTEX_NAME="Local\\JarvisCatalog_" + uuid.uuid4().hex)
        for host in ("codex", "antigravity"):
            for profile in ("full", "compact"):
                rows = [measure(host, service, profile, env) for service in CORE]
                print(json.dumps({"host": host, "profile": profile, "tools": sum(n for n, _ in rows),
                                  "utf8_bytes": sum(size for _, size in rows)}))


if __name__ == "__main__":
    main()
