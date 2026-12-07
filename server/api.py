"""
api.py -- Small JSON REST API used by the web client for everything that is
NOT chat messaging: accounts, user list, groups and server metrics.

Owner: Member 3 (HTTP & Protocol B)

(The project asks for two application-layer protocols for *messages*: those
are Protocol A and Protocol B. This API is a third, supporting use of HTTP,
which the spec explicitly allows "for other purposes".)

    POST /api/register   {"username","password"}      -> {"token","username"}
    POST /api/login      {"username","password"}      -> {"token","username"}
    POST /api/logout     header Authorization: Bearer <token>
    GET  /api/users      -> [{"username","online"}]
    GET  /api/groups     (auth) -> [{"id","name","members"}]
    POST /api/groups     (auth) {"name","members":[..]} -> group
    GET  /api/metrics    -> live statistics (metrics.py)

Status codes follow HTTP meaning: 200 OK, 201 Created, 400 Bad Request,
401 Unauthorized, 409 Conflict (username taken).
"""

from .auth import AuthError
from .chat_service import ChatError
from .http_server import Response


class Api:
    def __init__(self, chat, auth, metrics):
        self.chat = chat
        self.auth = auth
        self.metrics = metrics

    def routes(self):
        return {
            ("POST", "/api/register"): self.register,
            ("POST", "/api/login"): self.login,
            ("POST", "/api/logout"): self.logout,
            ("GET", "/api/users"): self.users,
            ("GET", "/api/groups"): self.groups,
            ("POST", "/api/groups"): self.create_group,
            ("GET", "/api/metrics"): self.get_metrics,
        }

    # ------------------------------------------------------------- helpers
    def _user(self, request):
        header = request.headers.get("authorization", "")
        token = header[7:] if header.startswith("Bearer ") else None
        return self.auth.user_for_token(token)

    @staticmethod
    def _error(status, text):
        return Response.json({"error": text}, status)

    @staticmethod
    def _body(request):
        """The JSON object in the request body, or None if it is not one."""
        data = request.json()
        return data if isinstance(data, dict) else None

    # ------------------------------------------------------------ accounts
    async def register(self, request):
        data = self._body(request)
        if data is None:
            return self._error(400, "Body must be a JSON object")
        try:
            token, name = self.auth.register(data.get("username"), data.get("password"))
        except AuthError as e:
            return self._error(409 if "taken" in str(e) else 400, str(e))
        self.chat.users_changed()                           # new user in lists
        return Response.json({"token": token, "username": name}, 201)

    async def login(self, request):
        data = self._body(request)
        if data is None:
            return self._error(400, "Body must be a JSON object")
        try:
            token, name = self.auth.login(data.get("username"), data.get("password"))
        except AuthError as e:
            return self._error(401, str(e))
        return Response.json({"token": token, "username": name})

    async def logout(self, request):
        header = request.headers.get("authorization", "")
        if header.startswith("Bearer "):
            self.auth.logout(header[7:])
        return Response.json({"ok": True})

    # ------------------------------------------------------- users, groups
    async def users(self, request):
        return Response.json(self.chat.list_users())

    async def groups(self, request):
        user = self._user(request)
        if user is None:
            return self._error(401, "Login required")
        return Response.json(self.chat.list_groups(user["id"]))

    async def create_group(self, request):
        user = self._user(request)
        if user is None:
            return self._error(401, "Login required")
        data = self._body(request)
        if data is None:
            return self._error(400, "Body must be a JSON object")
        try:
            group = self.chat.create_group(user, data.get("name"), data.get("members"))
        except ChatError as e:
            return self._error(400, str(e))
        return Response.json(group, 201)

    # -------------------------------------------------------------- metrics
    async def get_metrics(self, request):
        return Response.json(self.metrics.snapshot(self.chat))
