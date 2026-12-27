#!/usr/bin/env python3
"""Real stdio MCP smoke of the mirroring server. --phone adds read-only current-phone diagnosis and READY.

No tap, swipe, navigation, service start or recovery is requested.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phone", action="store_true")
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="iwatch-smoke-") as temporary:
        process = subprocess.Popen([sys.executable, str(root / "server/iwatch_mirroring.py"), "--state-dir", temporary],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        identifier = 0

        def request(method, parameters=None):
            nonlocal identifier
            identifier += 1
            process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": identifier, "method": method, "params": parameters or {}}) + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
            assert line, "MCP closed before responding"
            response = json.loads(line)
            assert response["id"] == identifier and "error" not in response, response
            return response["result"]

        def tool(name, tool_arguments=None):
            result = request("tools/call", {"name": name, "arguments": tool_arguments or {}})
            data = json.loads(result["content"][0]["text"])
            return result, data

        try:
            initialized = request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "iwatch-use-smoke", "version": "1"}})
            process.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            process.stdin.flush()
            assert initialized["serverInfo"]["name"] == "iwatch-use"
            tools = request("tools/list")["tools"]
            assert len(tools) == 8
            assert request("ping") == {}
            invalid, data = tool("wua_tap", {})
            assert invalid["isError"] and data["error"]["code"] == "invalid_argument"
            print("PASS: real MCP subprocess initialize, 8 tools, ping, invalid arguments.")
            if arguments.phone:
                result, doctor = tool("wua_doctor")
                assert not result["isError"], doctor
                print(json.dumps({"doctor": "passed", "calibrated": doctor["calibrated"], "device_fingerprint": doctor["device_fingerprint"]}))
                result, ready = tool("wua_ready", {"recover": False})
                if result["isError"]:
                    print(json.dumps({"phone_probe": "failed", "error": ready["error"]}, ensure_ascii=False))
                    return 1
                assert ready.get("phone_ready") is True, ready
                assert ready["ready"] is False and ready["state"] == "calibration_required", ready
                assert any(block["type"] == "image" for block in result["content"]), "Calibration must include a real full-phone screenshot"
                print(json.dumps({"phone_ready": True, "watch_ready": False, "state": ready["state"],
                                  "screenshot_readable": True, "device_actions_sent": 0}))
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)
            diagnostic = process.stderr.read()
            if diagnostic:
                print(diagnostic, file=sys.stderr)
        assert process.returncode == 0, process.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
