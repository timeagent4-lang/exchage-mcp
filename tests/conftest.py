import importlib
import socket
import sys
import types
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def forbid_live_network(monkeypatch):
    """All tests are offline; live OA/Exchange verification belongs to deployment."""
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex
    def guard(original):
        def blocked(sock, address):
            # Windows asyncio creates its self-pipe via a loopback socketpair.
            if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
                return original(sock, address)
            raise AssertionError("Live network calls are forbidden in the offline test suite")
        return blocked
    monkeypatch.setattr(socket.socket, "connect", guard(connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(connect_ex))


class FakeToolResult:
    def __init__(self, content=None, structured_content=None):
        self.content = content
        self.structured_content = structured_content


class FakeFastMCP:
    runs = []

    def __init__(self, name):
        self.name = name
        self.registered_tools = {}
        self.middlewares = []

    def add_middleware(self, middleware):
        self.middlewares.append(middleware)

    def tool(self, *args, **options):
        def decorate(function):
            function.__tool_options__ = options
            tool_name = options.get("name", function.__name__)
            self.registered_tools[tool_name] = function
            return function

        if args and callable(args[0]):
            return decorate(args[0])
        return decorate

    def run(self, **kwargs):
        self.runs.append(kwargs)


def package(name):
    value = types.ModuleType(name)
    value.__path__ = []
    return value


@pytest.fixture
def load_mcp_server(monkeypatch):
    def load():
        fastmcp = package("fastmcp")
        fastmcp.FastMCP = FakeFastMCP
        fastmcp.Context = object

        middleware = types.ModuleType("fastmcp.server.middleware")

        class Middleware:
            pass

        middleware.Middleware = Middleware
        tool_module = types.ModuleType("fastmcp.tools.tool")
        tool_module.ToolResult = FakeToolResult
        prompt_module = types.ModuleType("fastmcp.prompts.prompt")
        prompt_module.TextContent = SimpleNamespace

        llm_utils = types.ModuleType("llm.utils")
        llm_utils.call_llm = lambda value, prompt: value
        llm_utils.remove_blank_lines = lambda value: value
        llm_prompts = types.ModuleType("llm.prompts")
        llm_prompts.EMAIL_SUMMARY = "summary"
        llm_prompts.EMAIL_TODO = "todo"
        llm_prompts.EMAIL_YESTERDAY = "yesterday"

        class FakeMySQL:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def select_by_id(self, landid):
                return []

        mysql = types.ModuleType("utils.mysql")
        mysql.MySQLOperations = FakeMySQL
        lanid_email = types.ModuleType("utils.lanid_email")

        class IdentityResolutionError(PermissionError):
            pass

        class IdentityNameMismatchError(IdentityResolutionError):
            pass

        class ResolvedIdentity:
            def __init__(self, lanid, requested_name, oa_name, email):
                self.lanid = lanid
                self.requested_name = requested_name
                self.oa_name = oa_name
                self.email = email

        lanid_email.IdentityResolutionError = IdentityResolutionError
        lanid_email.IdentityNameMismatchError = IdentityNameMismatchError
        lanid_email.ResolvedIdentity = ResolvedIdentity
        lanid_email.resolve_identity_by_lanid = (
            lambda landid, expected_name: ResolvedIdentity(
                lanid=landid,
                requested_name=expected_name,
                oa_name=expected_name,
                email="user@example.com",
            )
        )

        audit = types.ModuleType("utils.audit")
        audit.AUDIT_IDENTITY_STATE_KEY = "mail_mcp.identity_assurance"

        class ToolAuditMiddleware:
            def __init__(self):
                self.logger = object()

        audit.ToolAuditMiddleware = ToolAuditMiddleware
        audit.install_tool_audit_fallback = (
            lambda fastmcp, middleware: setattr(
                fastmcp,
                "audit_fallback",
                middleware,
            )
        )

        modules = {
            "fastmcp": fastmcp,
            "fastmcp.server": package("fastmcp.server"),
            "fastmcp.server.middleware": middleware,
            "fastmcp.tools": package("fastmcp.tools"),
            "fastmcp.tools.tool": tool_module,
            "fastmcp.prompts": package("fastmcp.prompts"),
            "fastmcp.prompts.prompt": prompt_module,
            "llm": package("llm"),
            "llm.utils": llm_utils,
            "llm.prompts": llm_prompts,
            "utils": package("utils"),
            "utils.mysql": mysql,
            "utils.audit": audit,
            "utils.lanid_email": lanid_email,
        }
        for name, value in modules.items():
            monkeypatch.setitem(sys.modules, name, value)

        sys.modules.pop("mcp_server", None)
        FakeFastMCP.runs.clear()
        return importlib.import_module("mcp_server")

    yield load
    sys.modules.pop("mcp_server", None)
