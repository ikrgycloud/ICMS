"""Select a physical database before FastAPI resolves any dependencies.

Only a verified token, a registered employee ID at login, or an explicit public
institute code can select an institute. Authenticated callers cannot override
their token using headers, query parameters, or request bodies.
"""
import json
import logging
from urllib.parse import parse_qs
from starlette.responses import JSONResponse
from sqlalchemy import func
from authority import decode_token
from institute_models import Institute, EmployeeDirectory
from institutes import ControlSession, institute_engine
from tenancy_context import database_id, database_engine, institute_name

logger = logging.getLogger("icms.institutes")


class InstituteDatabaseMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        path = scope.get("path", "")
        selected = None
        replay = receive
        try:
            if path == "/api/auth/login" and scope["method"] == "POST":
                chunks = []
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunks.append(message.get("body", b""))
                    if not message.get("more_body"):
                        break
                raw = b"".join(chunks)
                delivered = False

                async def replay():
                    nonlocal delivered
                    if not delivered:
                        delivered = True
                        return {"type": "http.request", "body": raw, "more_body": False}
                    return await receive()

                try:
                    body = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                username = str(body.get("username", "")).strip().lower()
                code = str(body.get("institute_code") or "").strip().upper()
                with ControlSession() as s:
                    entry = s.get(EmployeeDirectory, username)
                    if code:
                        selected = s.query(Institute).filter_by(code=code).first()
                        if not selected:
                            return await JSONResponse({"detail": "Invalid credentials"}, 401)(scope, replay, send)
                    elif entry:
                        selected = s.get(Institute, entry.institute_id)
                        if not selected:
                            return await JSONResponse({"detail": "Invalid credentials"}, 401)(scope, replay, send)
            elif headers.get(b"authorization", b"").lower().startswith(b"bearer "):
                try:
                    claims = decode_token(headers[b"authorization"].decode().split(" ", 1)[1])
                except Exception:
                    return await JSONResponse({"detail": "Invalid or expired token"}, 401)(scope, receive, send)
                selected_id = claims.get("database_id")
                if selected_id:
                    with ControlSession() as s:
                        selected = s.get(Institute, selected_id)
                    if not selected:
                        return await JSONResponse({"detail": "Institute is unavailable"}, 401)(scope, receive, send)
            elif path.startswith("/api/admissions/"):
                # Applicant flows are public before authentication. Their links
                # carry an institute code; the application token is still checked
                # by the admissions service inside the selected database.
                query = parse_qs(scope.get("query_string", b"").decode())
                code = query.get("institute", [""])[0].strip().upper()
                if code:
                    with ControlSession() as s:
                        selected = s.query(Institute).filter_by(code=code).first()
                    if not selected:
                        return await JSONResponse({"detail": "Institute not found"}, 404)(scope, receive, send)
            if selected and selected.status != "active":
                return await JSONResponse({"detail": "Institute setup is not complete"}, 503)(scope, replay, send)
            selected_engine = institute_engine(selected) if selected else None
        except Exception:
            logger.exception("Institute routing failed")
            return await JSONResponse({"detail": "Institute service is unavailable"}, 503)(scope, replay, send)
        tokens = (database_id.set(selected.id if selected else None), database_engine.set(selected_engine),
                  institute_name.set(selected.name if selected else None))
        try:
            await self.app(scope, replay, send)
        finally:
            institute_name.reset(tokens[2])
            database_engine.reset(tokens[1])
            database_id.reset(tokens[0])
