from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI
from fastmcp import Context, FastMCP
from pydantic import Field
from pydantic_monty import AsyncMonty

from app.dtos import DEFAULT_LIMIT, ExecutionResult, Limit, Query, SearchResult
from app.sandbox import run_code
from app.tools import catalog

__all__ = ["app", "lifespan", "mcp"]

SourceCode = Annotated[
    str,
    Field(
        min_length=1,
        max_length=8192,
        pattern=r"\S",
        description="Python source ending in a JSON value. Printed output is discarded.",
    ),
]


@asynccontextmanager
async def lifespan(_server: FastMCP) -> AsyncGenerator[dict[str, AsyncMonty]]:
    """Share a bounded pool while FastAPI serves MCP requests."""
    catalog.prepare_search()
    async with AsyncMonty(
        max_processes=2,
        checkout_timeout=1,
        request_timeout=2,
        stream_async_calls=True,
    ) as pool:
        yield {"pool": pool}


app = FastAPI(title="FastAPI Code Mode")
mcp = app.mcp(lifespan=lifespan, strict_input_validation=True)


@mcp.tool(
    description="Find sandbox functions by name, argument, choice or description."
)
async def search(query: Query = "", limit: Limit = DEFAULT_LIMIT) -> SearchResult:
    return SearchResult(tools=catalog.discover(query, limit))


@mcp.tool(
    description=(
        "Run Monty Python in a fresh session. Call discovered functions by name.\n\n"
        "For compact discovery, import codemode and use codemode.search(query, limit=5)\n"
        "for ranked names and codemode.describe(name) for one schema. Use await for\n"
        "functions with is_async set to true. Use await asyncio.gather(...) to run\n"
        "independent async calls together. Return only the final value."
    )
)
async def execute(code: SourceCode, ctx: Context) -> ExecutionResult:
    return await run_code(ctx.lifespan_context["pool"], code)
