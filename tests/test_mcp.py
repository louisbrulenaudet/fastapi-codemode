import asyncio
from collections.abc import AsyncGenerator
from contextvars import copy_context
from inspect import iscoroutinefunction

import anyio
import httpx2
import pytest
from fastmcp.exceptions import ToolError
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic_monty import AsyncMonty

from app import sandbox
from app.callbacks import tool_scope
from app.catalog import Catalog
from app.main import app
from app.sandbox import run_code
from app.tools import line_total

URL = "http://127.0.0.1:8000/mcp"
pytestmark = pytest.mark.anyio


@pytest.fixture(scope="module")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module")
async def client() -> AsyncGenerator[Client]:
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http,
        Client(streamable_http_client(URL, http_client=http)) as session,
    ):
        yield session


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> Catalog:
    tools = Catalog()
    monkeypatch.setattr("app.sandbox.catalog", tools)
    return tools


async def test_worker_timeout_and_replacement() -> None:
    async with AsyncMonty(max_processes=1, request_timeout=0.05) as pool:
        with pytest.raises(ToolError, match="Sandbox worker failed"):
            await run_code(pool, "while True: pass")
        assert (await run_code(pool, "42")).result == 42


async def test_callback_respects_scope_lifetime(
    tools: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    @tools.tool
    async def echo(value: int) -> int:
        """Return the input value."""
        return value

    callback = tools.functions["echo"]
    assert iscoroutinefunction(callback)
    async with tool_scope():
        inherited = copy_context()
        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "current_task", lambda: None)
            assert await callback(1) == 1

    late_call = asyncio.create_task(callback(2), context=inherited)
    with pytest.raises(asyncio.CancelledError):
        await late_call
    assert await callback(3) == 3


async def test_concurrent_async_tools_with_sync_total(
    client: Client, tools: Catalog
) -> None:
    tools.tool(line_total)
    both_started = asyncio.Barrier(2)

    @tools.tool
    async def fetch_price(product: str) -> int:
        """Look up a price in cents."""
        await both_started.wait()
        return {"tea": 225, "coffee": 350}[product]

    code = """
import asyncio

tea, coffee = await asyncio.gather(fetch_price("tea"), fetch_price("coffee"))
line_total(tea, 3) + line_total(coffee, 2)
"""
    result = await client.call_tool("execute", {"code": code})
    assert result.structured_content == {"result": 1375}


async def test_cancellation_is_local_to_one_execution(tools: Catalog) -> None:
    started = [asyncio.Event(), asyncio.Event()]
    stopped = [asyncio.Event(), asyncio.Event()]
    release = asyncio.Event()

    @tools.tool
    async def pause(index: int) -> int:
        """Wait for the other request to finish."""
        started[index].set()
        try:
            await release.wait()
        finally:
            await asyncio.sleep(0)
            stopped[index].set()
        return index

    async with AsyncMonty(max_processes=2, stream_async_calls=True) as pool:
        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            other = group.create_task(run_code(pool, "x = 1\nawait pause(x)"))
            async with anyio.create_task_group() as first:
                first.start_soon(run_code, pool, "x = 0\nawait pause(x)")
                await started[0].wait()
                await started[1].wait()
                first.cancel_scope.cancel()

            assert stopped[0].is_set()
            assert not stopped[1].is_set()
            release.set()

        assert other.result().result == 1
        assert (await run_code(pool, "42")).result == 42


@pytest.mark.parametrize("code", ["slow()\n1", "await slow()"])
async def test_unfinished_calls_are_cancelled(
    client: Client, tools: Catalog, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    deadline = asyncio.timeout(3)
    monkeypatch.setattr(sandbox, "timeout", lambda _: deadline)
    started = asyncio.Event()
    stopped = asyncio.Event()

    @tools.tool
    async def slow() -> None:
        """Wait until cancelled."""
        started.set()
        try:
            if code == "await slow()":
                deadline.reschedule(0)
            await asyncio.Event().wait()
        finally:
            stopped.set()

    result = await client.call_tool("execute", {"code": code})
    if code == "await slow()":
        assert deadline.expired()
        assert result.is_error
        assert "timed out" in str(result.content)
        assert started.is_set()
    else:
        assert result.structured_content == {"result": 1}
    assert started.is_set() == stopped.is_set()


async def test_sandbox_cannot_read_host_errors(client: Client, tools: Catalog) -> None:
    @tools.tool
    def broken() -> int:
        """Simulate a failing service."""
        raise RuntimeError("private host details")

    @tools.tool
    async def fetch(key: int) -> int:
        """Simulate a failing async service."""
        await asyncio.sleep(0)
        raise RuntimeError(f"private host details for {key}")

    code = """
messages = []
try:
    broken()
except Exception as exc:
    messages.append(str(exc))
for key in [1, "1"]:
    try:
        await fetch(key)
    except Exception as exc:
        messages.append(str(exc))
messages
"""
    result = await client.call_tool("execute", {"code": code})
    assert result.structured_content["result"] == [
        "broken failed.",
        "fetch failed.",
        "fetch validation error. Check its schema.",
    ]


async def test_public_tools(client: Client) -> None:
    listing = await client.list_tools()
    tools = {tool.name: tool for tool in listing.tools}
    assert tools.keys() == {"search", "execute"}
    for name, parameters in (("search", {"query", "limit"}), ("execute", {"code"})):
        tool = tools[name]
        assert tool.description is not None
        fields = tool.input_schema["properties"]
        assert fields.keys() == parameters
        assert all(field["description"] for field in fields.values())


async def test_progressive_discovery(client: Client) -> None:
    query = {"query": "price quantity", "limit": 1}
    match = await client.call_tool("search", query)
    (schema,) = match.structured_content["tools"]
    assert schema["name"] == "unit_price"
    assert schema["input_schema"]["properties"]["product"]["enum"] == ["coffee", "tea"]

    code = """
import codemode

names = codemode.search("price quantity", limit=1)
[codemode.describe(name) for name in names]
"""
    result = await client.call_tool("execute", {"code": code})
    assert result.structured_content == {"result": [schema]}


async def test_composition_and_isolation(client: Client) -> None:
    code = """
prices = [unit_price(p) for p in ["tea", "coffee"]]
{"total": sum(line_total(price, 2) for price in prices)}
"""
    result = await client.call_tool("execute", {"code": code})
    assert not result.is_error, result.content
    assert result.structured_content == {"result": {"total": 1150}}
    assert (await client.call_tool("execute", {"code": "prices"})).is_error


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("line_total(350, '2')", "validation error"),
        ("line_total(350, 0)", "validation error"),
        ("search('tea')", "NameError"),
        ("import codemode\ncodemode.describe('execute')", "Unknown function"),
        ("import codemode\ncodemode.search('tea', 0)", "validation error"),
        ("import codemode\ncodemode.search('x' * 129)", "validation error"),
        ("import codemode\ncodemode.execute('1')", "AttributeError"),
        ("open('/etc/hostname').read()", "PermissionError"),
        ("if :", "SyntaxError"),
        ("1 / 0", "ZeroDivisionError"),
        ("{1, 2}", "JSON"),
        ("float('nan')", "JSON"),
        ("10**5000", "JSON"),
        ("'x' * 20000", "exceeds"),
        ("'é' * 9000", "exceeds"),
        ("[unit_price('tea') for _ in range(50)]", "suspension limit"),
        ("[0] * 10000000", "MemoryError"),
    ],
)
async def test_tool_error(client: Client, code: str, reason: str) -> None:
    response = await client.call_tool("execute", {"code": code})
    assert response.is_error
    assert reason in str(response.content)


async def test_interpreter_timeout(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits = {**sandbox.LIMITS, "max_feed_duration_secs": 0.05}
    monkeypatch.setattr(sandbox, "LIMITS", limits)
    response = await client.call_tool("execute", {"code": "while True: pass"})
    assert response.is_error
    assert "TimeoutError" in str(response.content)


async def test_input_limits(client: Client) -> None:
    assert (await client.call_tool("execute", {"code": "1" * 8193})).is_error
    assert (await client.call_tool("execute", {"code": "   "})).is_error
    assert (await client.call_tool("search", {"limit": 11})).is_error


@pytest.mark.usefixtures("client")
async def test_origin_protection() -> None:
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as http:
        response = await http.post(URL, headers={"Origin": "https://example.org"})
    assert response.status_code == 403
