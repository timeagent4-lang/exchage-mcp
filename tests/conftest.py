import importlib
import sys
import types
from types import SimpleNamespace

import pytest


class FakeToolResult:
    def __init__(self, content=None, structured_content=None):
        self.content = content
        self.structured_content = structured_content


class FakeFastMCP:
    runs = []

    def __init__(self, name):
        self.name = name
        self.registered_tools = {}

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

        dependencies = types.ModuleType("fastmcp.server.dependencies")
        dependencies.get_http_request = lambda: None
        tool_module = types.ModuleType("fastmcp.tools.tool")
        tool_module.ToolResult = FakeToolResult
        prompt_module = types.ModuleType("fastmcp.prompts.prompt")
        prompt_module.TextContent = SimpleNamespace

        dateutil = package("dateutil")
        dateutil_parser = types.ModuleType("dateutil.parser")
        dateutil_parser.parse = lambda value: value

        bs4 = types.ModuleType("bs4")
        bs4.BeautifulSoup = lambda value, *args, **kwargs: value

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

        lanid_email.IdentityResolutionError = IdentityResolutionError
        lanid_email.resolve_email_by_lanid = lambda landid: "user@example.com"
        lanid_email.resolve_email_by_identity = (
            lambda landid, user_name: "user@example.com"
        )

        modules = {
            "fastmcp": fastmcp,
            "fastmcp.server": package("fastmcp.server"),
            "fastmcp.server.dependencies": dependencies,
            "fastmcp.tools": package("fastmcp.tools"),
            "fastmcp.tools.tool": tool_module,
            "fastmcp.prompts": package("fastmcp.prompts"),
            "fastmcp.prompts.prompt": prompt_module,
            "dateutil": dateutil,
            "dateutil.parser": dateutil_parser,
            "bs4": bs4,
            "llm": package("llm"),
            "llm.utils": llm_utils,
            "llm.prompts": llm_prompts,
            "utils": package("utils"),
            "utils.mysql": mysql,
            "utils.lanid_email": lanid_email,
        }
        for name, value in modules.items():
            monkeypatch.setitem(sys.modules, name, value)

        sys.modules.pop("mcp_server", None)
        FakeFastMCP.runs.clear()
        return importlib.import_module("mcp_server")

    return load
