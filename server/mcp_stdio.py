"""Minimal MCP over stdio. A controller has schemas, tools, instructions and call."""
import base64
import json
from pathlib import Path
import sys
import traceback

from errors import WatchError, reject

VERSION = "0.4.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def object_schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def string_schema(description="", choices=None):
    result = {"type": "string", "minLength": 1, "maxLength": 1000, "description": description}
    if choices:
        result["enum"] = list(choices)
    return result


KINDS = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float)}


def validate(value, schema, path="arguments"):
    kind = schema["type"]
    if not isinstance(value, KINDS[kind]) or isinstance(value, bool) != (kind == "boolean"):
        reject("invalid_argument", path + " must be " + kind + ".")
    if "enum" in schema and value not in schema["enum"]:
        reject("invalid_argument", "%s must be one of: %s." % (path, ", ".join(schema["enum"])))
    if kind == "object" and "properties" in schema:
        unknown, missing = sorted(set(value) - set(schema["properties"])), sorted(set(schema.get("required", ())) - set(value))
        if unknown:
            reject("invalid_argument", "%s has unknown fields: %s. Allowed: %s." % (path, ", ".join(unknown), ", ".join(schema["properties"]) or "none"))
        if missing:
            reject("invalid_argument", "%s needs: %s." % (path, ", ".join(missing)))
        for key, child in value.items():
            validate(child, schema["properties"][key], path + "." + key)
    if kind == "array":
        for index, child in enumerate(value):
            validate(child, schema["items"], "%s[%d]" % (path, index))
    if kind == "string" and not value.isascii() and value.encode(errors="replace").decode() != value:
        reject("invalid_argument", path + " holds half of a character, which cannot be typed or searched for.")
    for size, low, high, unit in ((kind == "array" and len(value), "minItems", "maxItems", " items"), (kind == "string" and len(value), "minLength", "maxLength", " characters"),
                                  (kind in ("integer", "number") and value, "minimum", "maximum", "")):
        if size is not False and not schema.get(low, size) <= size <= schema.get(high, size):
            reject("invalid_argument", "%s must be %s to %s%s." % (path, schema.get(low, "any"), schema.get(high, "any"), unit))


def without_nulls(value):
    """Some clients send null for every optional argument they leave out."""
    if isinstance(value, dict):
        return {key: without_nulls(child) for key, child in value.items() if child is not None}
    return [without_nulls(child) for child in value] if isinstance(value, list) else value


def content_result(data):
    content = [{"type": "text", "text": json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))}]
    for screen in (data, data.get("observation"), data.get("error", {}).get("observation")):
        if screen and "image" in screen:
            content.append({"type": "image", "data": base64.b64encode(Path(screen["image"]["path"]).read_bytes()).decode(), "mimeType": screen["image"]["mimeType"]})
    return {"content": content, "isError": "error" in data}


def call_tool(controller, name, arguments):
    try:
        if not isinstance(name, str) or name not in controller.schemas:
            reject("unknown_tool", "Unknown watch tool.")
        try:
            arguments = without_nulls(arguments)
            validate(arguments, controller.schemas[name])
        except RecursionError:
            reject("invalid_argument", "arguments are nested too deeply.")
        return controller.call(name, arguments)
    except WatchError as error:
        return {"error": error.data}
    except Exception as error:
        traceback.print_exc()
        return {"error": {"code": "internal_error", "message": "iWatch-use itself failed: %s: %s. Observe before choosing another action." % (type(error).__name__, str(error)[:300]), "uncertain": True, "replay_action": False}}


def json_document(text):
    """Python's own reader also takes NaN and Infinity, which are not JSON, and gives up on deep nesting in its own way."""
    def refuse(value):
        raise ValueError("Non-finite JSON number")
    try:
        return json.loads(text, parse_constant=refuse)
    except RecursionError:
        raise ValueError("Nested too deeply")


def answer(controller, request):
    """The response to one request, or None for a notification."""
    identifier = request.get("id") if isinstance(request, dict) else None
    identifier = identifier if isinstance(identifier, (str, int)) and not isinstance(identifier, bool) else None
    method, parameters = (request.get("method"), request.get("params", {})) if isinstance(request, dict) else (None, None)
    if not isinstance(method, str) or request.get("jsonrpc") != "2.0" or not isinstance(parameters, dict) or "id" in request and identifier is None:
        return {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in request:
        return None
    if method == "initialize":
        offered = parameters.get("protocolVersion")
        result = {"protocolVersion": offered if offered in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": {"name": "iwatch-use", "version": VERSION}, "instructions": controller.instructions}
    elif method == "tools/call":
        result = content_result(call_tool(controller, parameters.get("name"), parameters.get("arguments") or {}))
    elif method in ("ping", "tools/list", "resources/list"):
        result = {"ping": {}, "tools/list": {"tools": controller.tools}, "resources/list": {"resources": []}}[method]
    else:
        return {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32601, "message": "Method not found"}}
    return {"jsonrpc": "2.0", "id": identifier, "result": result}


def serve(controller, input_stream=None, output_stream=sys.stdout):
    for line in input_stream or sys.stdin.buffer:  # Bytes: one line that is not UTF-8 must not end the server.
        try:
            response = answer(controller, json_document(line))
        except ValueError:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if response:
            print(json.dumps(response, allow_nan=False), file=output_stream, flush=True)
