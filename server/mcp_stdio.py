"""Minimal MCP over stdio. A controller has schemas, tools, instructions and call."""
import base64
import json
import math
from pathlib import Path
import sys
import traceback

from errors import WatchError, reject

VERSION = "0.3.1"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def object_schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def string_schema(description="", choices=None):
    result = {"type": "string", "minLength": 1, "maxLength": 1000, "description": description}
    if choices:
        result["enum"] = list(choices)
    return result


def number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def validate(value, schema, path="arguments"):
    kind = schema["type"]
    valid = ((kind == "object" and isinstance(value, dict))
             or (kind == "array" and isinstance(value, list))
             or (kind == "string" and isinstance(value, str))
             or (kind == "boolean" and isinstance(value, bool))
             or (kind == "integer" and not isinstance(value, bool) and isinstance(value, int))
             or (kind == "number" and number(value)))
    if not valid:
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
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", 10000):
            reject("invalid_argument", "%s must hold %s to %s items." % (path, schema.get("minItems", 0), schema.get("maxItems", 10000)))
        if "items" in schema:
            for index, child in enumerate(value):
                validate(child, schema["items"], "%s[%d]" % (path, index))
    if kind == "string" and not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 10000):
        reject("invalid_argument", "%s must be %s to %s characters long." % (path, schema.get("minLength", 0), schema.get("maxLength", 10000)))
    if kind in ("number", "integer") and not schema.get("minimum", -float("inf")) <= value <= schema.get("maximum", float("inf")):
        reject("invalid_argument", "%s must be between %s and %s." % (path, schema.get("minimum", "-inf"), schema.get("maximum", "inf")))


def without_nulls(value):
    """Some clients send null for every optional argument they leave out."""
    if isinstance(value, dict):
        return {key: without_nulls(child) for key, child in value.items() if child is not None}
    return [without_nulls(child) for child in value] if isinstance(value, list) else value


def image_metadata(data):
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("image"), dict):
        return data["image"]
    for key in ("observation", "error"):
        found = image_metadata(data.get(key))
        if found:
            return found
    return None


def content_result(data):
    content = [{"type": "text", "text": json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))}]
    metadata = image_metadata(data)
    if metadata and Path(metadata.get("path", "")).is_file():
        content.append({"type": "image", "data": base64.b64encode(Path(metadata["path"]).read_bytes()).decode(), "mimeType": metadata.get("mimeType", "image/png")})
    return {"content": content, "isError": "error" in data}


def call_tool(controller, name, arguments):
    try:
        if not isinstance(name, str) or name not in controller.schemas:
            reject("unknown_tool", "Unknown watch tool.")
        arguments = without_nulls(arguments)
        validate(arguments, controller.schemas[name])
        return controller.call(name, arguments)
    except WatchError as error:
        return {"error": error.data}
    except Exception as error:
        traceback.print_exc()
        return {"error": {"code": "internal_error", "message": "iWatch-use itself failed: %s: %s. Observe before choosing another action." % (type(error).__name__, str(error)[:300]), "uncertain": True, "replay_action": False}}


def json_document(text):
    return json.loads(text, parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Non-finite JSON number")))


def serve(controller, input_stream=sys.stdin, output_stream=sys.stdout):
    for line in input_stream:
        request = None
        try:
            if len(line) > 1024 * 1024:
                raise ValueError("Request exceeds 1 MiB")
            request = json_document(line)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
                raise TypeError("Invalid request")
            if "id" not in request:
                continue
            identifier = request["id"]
            if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
                raise TypeError("Invalid request ID")
            parameters = request.get("params", {})
            if not isinstance(parameters, dict):
                raise TypeError("Invalid parameters")
            method = request["method"]
            if method == "initialize":
                offered = parameters.get("protocolVersion")
                result = {"protocolVersion": offered if offered in PROTOCOLS else PROTOCOLS[0],
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "iwatch-use", "version": VERSION}, "instructions": controller.instructions}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": controller.tools}
            elif method == "tools/call":
                result = content_result(call_tool(controller, parameters.get("name"), parameters.get("arguments") or {}))
            elif method == "resources/list":
                result = {"resources": []}
            else:
                response = {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32601, "message": "Method not found"}}
                print(json.dumps(response), file=output_stream, flush=True)
                continue
            response = {"jsonrpc": "2.0", "id": identifier, "result": result}
        except (ValueError, TypeError):
            identifier = request.get("id") if isinstance(request, dict) and isinstance(request.get("id"), (str, int)) and not isinstance(request.get("id"), bool) else None
            response = {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32700 if request is None else -32600, "message": "Parse error" if request is None else "Invalid request"}}
        print(json.dumps(response, ensure_ascii=False, allow_nan=False), file=output_stream, flush=True)
