import json
from asyncio import timeout

from fastmcp.exceptions import ToolError
from pydantic_monty import (
    AsyncMonty,
    ExternalModule,
    MontyConversionError,
    MontyError,
    MontyRuntimeError,
    MontySyntaxError,
    ResourceLimits,
)

from app.callbacks import tool_scope
from app.catalog import validate_tool
from app.dtos import ExecutionResult
from app.tools import catalog

MAX_OUTPUT_BYTES = 16 * 1024
_JSON = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
LIMITS: ResourceLimits = {
    "max_memory": 8 * 1024 * 1024,
    "max_feed_duration_secs": 0.5,
    "max_recursion_depth": 64,
    "max_suspensions": 32,
    "max_total_sleep_secs": 0,
}

CODEMODE = ExternalModule(
    {
        "search": validate_tool(catalog.search),
        "describe": validate_tool(catalog.describe),
    }
)


def _result(value: object) -> ExecutionResult:
    """Reject obviously oversized values before validating the full JSON response."""
    too_large = f"Result exceeds {MAX_OUTPUT_BYTES} bytes."
    if isinstance(value, (str, list, dict)) and len(value) > MAX_OUTPUT_BYTES:
        raise ToolError(too_large)

    output = ExecutionResult.model_validate({"result": value})
    encoded = _JSON.encode({"result": output.result})
    if len(encoded) > MAX_OUTPUT_BYTES or (
        not encoded.isascii() and len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES
    ):
        raise ToolError(too_large)

    return output


async def run_code(pool: AsyncMonty, code: str) -> ExecutionResult:
    """Run one program in a fresh session and report failures as MCP tool errors."""
    try:
        checkout = pool.checkout(
            limits=LIMITS,
            external_modules={"codemode": CODEMODE},
        )

        async with timeout(3), checkout as session, tool_scope():
            value = await session.feed_run(
                code,
                external_lookup=catalog.functions,
                print_callback=lambda _stream, _text: None,
            )

        result = _result(value)
    except (MontySyntaxError, MontyRuntimeError) as exc:
        raise ToolError(exc.display("type-msg")[:512]) from None
    except (ValueError, MontyConversionError):
        raise ToolError("Return a finite JSON value as the last expression.") from None
    except TimeoutError:
        raise ToolError("Sandbox unavailable or execution timed out.") from None
    except MontyError:
        raise ToolError("Sandbox worker failed. Try a smaller program.") from None

    return result
