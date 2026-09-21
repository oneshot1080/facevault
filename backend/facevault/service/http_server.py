"""Authenticated loopback HTTP server for the desktop backend."""

from __future__ import annotations

from datetime import datetime, timezone
import ctypes
import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from facevault.service.backend_api import BackendApi, InternalApiError, NotFoundError, ValidationError


logger = logging.getLogger(__name__)
_MAX_BODY_BYTES = 1_048_576


def _pid_exists(pid: int) -> bool:
    """Return whether a process exists without raising for expected races."""
    if pid <= 0:
        return False
    if os.name == "nt":
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class _HttpHandler(BaseHTTPRequestHandler):
    server: ThreadingHTTPServer

    def log_message(self, _format: str, *_args: object) -> None:
        """Keep request paths and headers out of logs."""

    def handle_one_request(self) -> None:
        self.raw_requestline = self.rfile.readline(65537)
        if len(self.raw_requestline) > 65536:
            self._error(414, "validation_error", "Request line is too long")
            return
        if not self.raw_requestline:
            self.close_connection = True
            return
        if not self.parse_request() or not self._authenticated():
            return
        logger.info("HTTP request starting: %s %s", self.command, self.path)
        handler = getattr(self, f"do_{self.command}", None)
        if handler is None:
            self._error(404, "not_found", "Not found")
            return
        handler()
        self.wfile.flush()
        logger.info("HTTP request finished: %s %s", self.command, self.path)

    def do_GET(self) -> None:
        self._dispatch(self._do_get)

    def do_POST(self) -> None:
        self._dispatch(self._do_post)

    def do_PATCH(self) -> None:
        self._dispatch(self._do_patch)

    def do_DELETE(self) -> None:
        self._dispatch(self._do_delete)

    def _do_get(self) -> None:
        path, query = self._target()
        if path == "/health":
            self._validate_query(query, set())
            self._send_json(200, {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()})
            return
        if path == "/dashboard":
            self._validate_query(query, set())
            self._invoke(self.server.controller.backend_api.get_dashboard)
            return
        if path == "/config":
            self._validate_query(query, set())
            self._invoke(self.server.controller.backend_api.get_config)
            return
        if path == "/folders":
            self._validate_query(query, set())
            self._invoke(self.server.controller.backend_api.get_folders)
            return
        if path == "/persons":
            self._validate_query(query, set())
            self._invoke(self.server.controller.backend_api.get_persons)
            return
        if path == "/staging":
            self._validate_query(query, {"filterType", "tag", "tagMode", "sourceState", "limit", "offset"})
            tag_mode = self._query_value(query, "tagMode", "all").lower()
            if tag_mode not in {"all", "any"}:
                raise ValidationError("tagMode must be all or any")
            self._invoke(
                self.server.controller.backend_api.get_staging_items,
                self._query_value(query, "filterType", "all"),
                query.get("tag", []),
                tag_mode,
                self._query_value(query, "sourceState", ""),
                self._query_int(query, "limit", 50, positive=True),
                self._query_int(query, "offset", 0),
            )
            return
        if path == "/events":
            self._validate_query(query, {"filterActor", "limit", "offset"})
            actor = self._query_value(query, "filterActor", "all")
            if actor not in {"all", "system", "user"}:
                raise ValidationError("filterActor must be all, system, or user")
            self._invoke(
                self.server.controller.backend_api.get_events,
                actor,
                self._query_int(query, "limit", 50, positive=True),
                self._query_int(query, "offset", 0),
            )
            return
        parts = path.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "operations":
            self._validate_query(query, set())
            self._invoke(self.server.controller.backend_api.get_operation, parts[1])
            return
        self._error(404, "not_found", "Not found")

    def _do_post(self) -> None:
        path, query = self._target()
        self._validate_query(query, set())
        api = self.server.controller.backend_api
        if path == "/backend/shutdown":
            self._send_json(200, {"success": True, "message": "Shutdown scheduled"})
            threading.Thread(
                target=self.server.controller.shutdown,
                name="facevault-http-shutdown",
                daemon=True,
            ).start()
            return
        if path == "/operations/gpu-benchmark":
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            if content_length > 0:
                self.rfile.read(content_length)
            self._invoke(api.run_gpu_benchmark)
            return
        if path == "/staging/auto-classify":
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            if content_length > 0:
                self.rfile.read(content_length)
            self._invoke(api.auto_classify_staging)
            return
        if path == "/staging/approve-all":
            content_length = int(self.headers.get("Content-Length", 0) or 0)
            if content_length > 0:
                self.rfile.read(content_length)
            self._invoke(api.approve_all_merge_suggestions)
            return
        if path.startswith("/staging/") and path.endswith("/approve"):
            parts = path.strip("/").split("/")
            if len(parts) == 3:
                content_length = int(self.headers.get("Content-Length", 0) or 0)
                if content_length > 0:
                    self.rfile.read(content_length)
                self._invoke(api.approve_merge_suggestion, self._route_id(parts[1], "staging id"))
                return
        if path.startswith("/staging/") and path.endswith("/dismiss"):
            parts = path.strip("/").split("/")
            if len(parts) == 3:
                content_length = int(self.headers.get("Content-Length", 0) or 0)
                if content_length > 0:
                    self.rfile.read(content_length)
                self._invoke(api.dismiss_merge_suggestion, self._route_id(parts[1], "staging id"))
                return
        if path.startswith("/events/") and path.endswith("/undo"):
            parts = path.strip("/").split("/")
            if len(parts) == 3:
                self._invoke(api.undo, self._route_id(parts[1], "event id"))
                return
        if path.startswith("/operations/") and path.endswith("/cancel"):
            parts = path.strip("/").split("/")
            if len(parts) == 3:
                content_length = int(self.headers.get("Content-Length", 0) or 0)
                if content_length > 0:
                    self.rfile.read(content_length)
                op_id = parts[1]
                if not op_id:
                    raise NotFoundError("Operation not found")
                self._invoke(api.cancel_operation, op_id)
                return
        body = self._read_json()
        if body is None:
            return
        if path == "/operations/scan":
            self._fields(body, {"paths"}, {"forceReprocess"})
            paths = self._string_list(body, "paths")
            force_reprocess = self._boolean(body, "forceReprocess") if "forceReprocess" in body else False
            self._send_json(202, api.start_scan(paths, force_reprocess))
            return
        if path == "/operations/refinement":
            self._fields(body, set(), {"maxCandidates", "requestId", "sinceUnix"})
            max_candidates = (
                self._integer(body, "maxCandidates", positive=True)
                if "maxCandidates" in body
                else None
            )
            request_id = (
                self._string(body, "requestId")
                if "requestId" in body
                else None
            )
            since_unix = (
                self._number(body, "sinceUnix")
                if "sinceUnix" in body
                else None
            )
            if since_unix is not None and since_unix < 0:
                raise ValidationError("sinceUnix must be non-negative")
            self._send_json(202, api.start_refinement(max_candidates, request_id, since_unix))
            return
        if path == "/persons/enroll":
            self._fields(body, {"name"}, {"samplePaths", "faceIds"})
            name = self._string(body, "name", nonempty=True)
            sample_paths = self._string_list(body, "samplePaths") if "samplePaths" in body else []
            face_ids = self._integer_list(body, "faceIds", positive=True) if "faceIds" in body else []
            if not sample_paths and not face_ids:
                raise ValidationError("At least one sample path or face ID is required for enrollment")
            res = api.enroll_person(name=name, sample_paths=sample_paths, face_ids=face_ids)
            self._send_json(201, res)
            return
        if path == "/persons":
            self._fields(body, {"name", "samplePath"})
            self._invoke(api.create_person, self._string(body, "name"), self._string(body, "samplePath"))
            return
        if path == "/persons/merge":
            self._fields(body, {"sourcePersonId", "targetPersonId", "batchId"})
            self._invoke(
                api.merge_persons,
                self._integer(body, "sourcePersonId", positive=True),
                self._integer(body, "targetPersonId", positive=True),
                self._string(body, "batchId"),
            )
            return
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "persons" and parts[2] == "samples":
            self._fields(body, {"samplePath"})
            self._invoke(
                api.add_sample,
                self._route_id(parts[1], "person id"),
                self._string(body, "samplePath"),
            )
            return
        if len(parts) == 3 and parts[0] == "persons" and parts[2] == "enroll":
            self._fields(body, set(), {"samplePaths", "faceIds", "name"})
            sample_paths = self._string_list(body, "samplePaths") if "samplePaths" in body else []
            face_ids = self._integer_list(body, "faceIds", positive=True) if "faceIds" in body else []
            if not sample_paths and not face_ids:
                raise ValidationError("At least one sample path or face ID is required for enrollment")
            name = self._string(body, "name") if "name" in body else None
            res = api.enroll_person(
                name=name,
                sample_paths=sample_paths,
                face_ids=face_ids,
                person_id=self._route_id(parts[1], "person id"),
            )
            self._send_json(200, res)
            return
        if path == "/staging/resolve":
            self._fields(body, {"stagingIds", "resolution"})
            staging_ids = self._integer_list(body, "stagingIds", positive=True)
            if not staging_ids:
                raise ValidationError("stagingIds must not be empty")
            self._invoke(api.resolve_staging_items, staging_ids, self._string(body, "resolution", nonempty=True))
            return
        if len(parts) == 4 and parts[0] == "staging" and parts[2:] == ["replacement", "check"]:
            self._fields(body, {"replacementPath"})
            self._invoke(
                api.check_staging_replacement,
                self._route_id(parts[1], "staging id"),
                self._string(body, "replacementPath", nonempty=True),
            )
            return
        if len(parts) == 3 and parts[0] == "staging" and parts[2] == "replacement":
            self._fields(body, {"replacementPath", "confirmed"})
            self._invoke(
                api.attach_staging_replacement,
                self._route_id(parts[1], "staging id"),
                self._string(body, "replacementPath", nonempty=True),
                self._boolean(body, "confirmed"),
            )
            return
        if path == "/events/undo-batch":
            self._fields(body, {"batchId"})
            self._invoke(api.undo_batch, self._string(body, "batchId", nonempty=True))
            return
        if path == "/operations/faces/assign":
            self._fields(body, {"faceIds", "personId", "subclusterId", "requestId"})
            self._invoke(
                api.assign_faces,
                self._integer_list(body, "faceIds", positive=True),
                self._integer(body, "personId"),
                self._integer(body, "subclusterId"),
                self._string(body, "requestId"),
            )
            return
        if path in {"/operations/composite/preview", "/operations/composite/apply"}:
            self._fields(
                body,
                {"actionType", "sourcePersonId", "targetPersonId", "targetIds", "requestId"},
            )
            method = api.preview_composite_action if path.endswith("/preview") else api.apply_composite_action
            self._invoke(
                method,
                self._string(body, "actionType", nonempty=True),
                self._integer(body, "sourcePersonId"),
                self._integer(body, "targetPersonId"),
                self._integer_list(body, "targetIds"),
                self._string(body, "requestId"),
            )
            return
        self._error(404, "not_found", "Not found")

    def _do_patch(self) -> None:
        path, query = self._target()
        self._validate_query(query, set())
        body = self._read_json()
        if body is None:
            return
        api = self.server.controller.backend_api
        if path == "/config":
            self._fields(body, {"settings"})
            settings = body["settings"]
            if not isinstance(settings, dict) or any(
                not isinstance(key, str) or not isinstance(value, str) for key, value in settings.items()
            ):
                raise ValidationError("settings must be an object")
            self._invoke(api.update_config, settings)
            return
        if path == "/folders":
            self._fields(body, {"watchedFolders", "excludeFolders"})
            self._invoke(
                api.update_folders,
                self._string_list(body, "watchedFolders"),
                self._string_list(body, "excludeFolders"),
            )
            return
        parts = path.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "persons":
            self._fields(body, set(), {"name", "customThreshold"})
            if not body:
                raise ValidationError("At least one person field is required")
            kwargs = {}
            if "name" in body:
                kwargs["name"] = self._string(body, "name")
            if "customThreshold" in body:
                kwargs["custom_threshold"] = self._number(body, "customThreshold")
            self._invoke(api.update_person, self._route_id(parts[1], "person id"), **kwargs)
            return
        self._error(404, "not_found", "Not found")

    def _do_delete(self) -> None:
        path, query = self._target()
        self._validate_query(query, set())
        parts = path.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "persons":
            self._invoke(
                self.server.controller.backend_api.delete_person,
                self._route_id(parts[1], "person id"),
            )
            return
        self._error(404, "not_found", "Not found")

    def _dispatch(self, route) -> None:
        try:
            route()
        except ValidationError as exc:
            self._error(400, "validation_error", str(exc))
        except NotFoundError as exc:
            self._error(404, "not_found", str(exc))
        except InternalApiError:
            self._error(500, "internal_error", "Internal server error")
        except Exception as exc:
            logger.exception("HTTP API request failed: %s", exc)
            self._error(500, "internal_error", "Internal server error")

    def _invoke(self, method, *args, **kwargs) -> None:
        self._send_json(200, method(*args, **kwargs))

    def _target(self) -> tuple[str, dict[str, list[str]]]:
        parsed = urlsplit(self.path)
        return parsed.path, parse_qs(parsed.query, keep_blank_values=True)

    @staticmethod
    def _validate_query(query: dict[str, list[str]], allowed: set[str]) -> None:
        unknown = set(query) - allowed
        if unknown:
            raise ValidationError(f"Unsupported query field: {sorted(unknown)[0]}")

    @staticmethod
    def _route_id(raw: str, name: str) -> int:
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValidationError(f"{name} must be an integer") from exc
        if value <= 0:
            raise ValidationError(f"{name} must be positive")
        return value

    @staticmethod
    def _query_value(query: dict[str, list[str]], name: str, default: str) -> str:
        values = query.get(name)
        if values is None:
            return default
        if len(values) != 1:
            raise ValidationError(f"{name} must be supplied once")
        return values[0]

    def _query_int(
        self,
        query: dict[str, list[str]],
        name: str,
        default: int,
        *,
        positive: bool = False,
    ) -> int:
        raw = self._query_value(query, name, str(default))
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValidationError(f"{name} must be an integer") from exc
        if positive and value <= 0:
            raise ValidationError(f"{name} must be positive")
        if value < 0:
            raise ValidationError(f"{name} must be non-negative")
        return value

    @staticmethod
    def _fields(body: dict, required: set[str], optional: set[str] | None = None) -> None:
        optional = optional or set()
        missing = required - set(body)
        if missing:
            raise ValidationError(f"Missing field: {sorted(missing)[0]}")
        unknown = set(body) - required - optional
        if unknown:
            raise ValidationError(f"Unsupported field: {sorted(unknown)[0]}")

    @staticmethod
    def _string(body: dict, name: str, *, nonempty: bool = False) -> str:
        value = body[name]
        if not isinstance(value, str):
            raise ValidationError(f"{name} must be a string")
        if nonempty and not value.strip():
            raise ValidationError(f"{name} must not be empty")
        return value

    @staticmethod
    def _boolean(body: dict, name: str) -> bool:
        value = body[name]
        if not isinstance(value, bool):
            raise ValidationError(f"{name} must be a boolean")
        return value

    @staticmethod
    def _number(body: dict, name: str) -> float:
        value = body[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError(f"{name} must be a number")
        return float(value)

    @staticmethod
    def _integer(body: dict, name: str, *, positive: bool = False) -> int:
        value = body[name]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(f"{name} must be an integer")
        if positive and value <= 0:
            raise ValidationError(f"{name} must be positive")
        if value < 0:
            raise ValidationError(f"{name} must be non-negative")
        return value

    @classmethod
    def _integer_list(cls, body: dict, name: str, *, positive: bool = False) -> list[int]:
        values = body[name]
        if not isinstance(values, list):
            raise ValidationError(f"{name} must be an array")
        for value in values:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValidationError(f"{name} must contain integers")
            if positive and value <= 0:
                raise ValidationError(f"{name} must contain positive integers")
            if value < 0:
                raise ValidationError(f"{name} must contain non-negative integers")
        return values

    @staticmethod
    def _string_list(body: dict, name: str) -> list[str]:
        values = body[name]
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise ValidationError(f"{name} must be an array of strings")
        return values

    def _authenticated(self) -> bool:
        controller = self.server.controller
        supplied = self.headers.get("X-FaceVault-Token", "")
        if not hmac.compare_digest(
            supplied.encode("utf-8", "surrogatepass"),
            controller.launch_token.encode("utf-8", "surrogatepass"),
        ):
            self._error(401, "unauthorized", "Unauthorized")
            return False
        return True

    def _read_json(self) -> object | None:
        content_type = self.headers.get("Content-Type", "")
        if content_type.split(";", 1)[0].strip().lower() != "application/json":
            self._error(400, "validation_error", "Content-Type must be application/json")
            return None
        try:
            content_length = int(self.headers["Content-Length"])
        except (KeyError, ValueError):
            self._error(400, "validation_error", "Content-Length is required")
            return None
        if not 0 <= content_length <= _MAX_BODY_BYTES:
            self._error(400, "validation_error", "Request body is too large")
            return None

        def reject_nonstandard_number(value: str) -> None:
            raise ValueError(value)

        try:
            payload = json.loads(
                self.rfile.read(content_length),
                parse_constant=reject_nonstandard_number,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            self._error(400, "validation_error", "Invalid JSON body")
            return None
        if not isinstance(payload, dict):
            self._error(400, "validation_error", "JSON body must be an object")
            return None
        return payload

    def _error(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"code": code, "message": message})

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class HttpServerController:
    """Own the loopback server and stop it when its desktop parent exits."""

    def __init__(self, backend_api: object, launch_token: str, parent_pid: int, host: str, port: int):
        if host != "127.0.0.1" or port != 0:
            raise ValueError("HTTP transport must bind to 127.0.0.1:0")
        self.backend_api = backend_api
        self.launch_token = launch_token
        self._server = ThreadingHTTPServer((host, port), _HttpHandler)
        self._server.daemon_threads = True
        self._server.controller = self
        self.host, self.port = self._server.server_address[:2]
        self._stopping = threading.Event()
        self._closed = threading.Event()
        self._server_thread = threading.Thread(target=self._serve, name="facevault-http", daemon=True)
        self._parent_thread = threading.Thread(
            target=self._watch_parent,
            args=(parent_pid,),
            name="facevault-parent-watch",
            daemon=True,
        )

    def start(self) -> "HttpServerController":
        self._server.timeout = 0.1
        self._server_thread.start()
        self._parent_thread.start()
        return self

    def shutdown(self) -> None:
        if hasattr(self.backend_api, "shutdown"):
            try:
                self.backend_api.shutdown()
            except Exception:
                logger.exception("Failed to shut down backend api")
        self._stopping.set()

    def wait_closed(self, timeout: float | None = None) -> bool:
        return self._closed.wait(timeout)

    def _serve(self) -> None:
        try:
            while not self._stopping.is_set():
                try:
                    self._server.handle_request()
                except Exception:
                    logger.exception("Exception in _server.handle_request")
        except Exception:
            logger.exception("Fatal error in HTTP server loop")
        finally:
            logger.info("HTTP server loop exited; closing server")
            self._server.server_close()
            self._closed.set()

    def _watch_parent(self, parent_pid: int) -> None:
        while not self._stopping.wait(0.1):
            if not _pid_exists(parent_pid):
                logger.info("Desktop parent process exited; stopping HTTP server")
                self.shutdown()
                return


def serve_http(
    backend_api: object,
    launch_token: str,
    parent_pid: int,
    host: str = "127.0.0.1",
    port: int = 0,
) -> HttpServerController:
    """Start the authenticated HTTP server on an OS-selected loopback port."""
    if not launch_token:
        raise ValueError("launch_token must be nonempty")
    if backend_api is None:
        backend_api = BackendApi()
    return HttpServerController(backend_api, launch_token, parent_pid, host, port).start()
