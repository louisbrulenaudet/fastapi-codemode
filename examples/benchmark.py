import asyncio
from collections.abc import Awaitable, Callable
from statistics import median, quantiles
from time import perf_counter

from mcp import Client

from app.main import lifespan, mcp
from app.sandbox import run_code
from app.tools import catalog
from examples.client import ORDER, execute

SAMPLES = 200
WARMUP = 20
TOTAL = {"total_cents": 1375}


async def measure(
    name: str,
    operation: Callable[[], Awaitable[object]],
    expected: object,
    concurrency: int = 1,
) -> None:
    """Measure completed operations at a fixed concurrency."""
    times: list[float] = []

    async def worker(count: int) -> None:
        for _ in range(count):
            start = perf_counter()
            result = await operation()
            times.append((perf_counter() - start) * 1000)
            if result != expected:
                raise ValueError(f"{name} returned {result!r}")

    await asyncio.gather(*(worker(WARMUP) for _ in range(concurrency)))
    times.clear()
    start = perf_counter()
    await asyncio.gather(*(worker(SAMPLES // concurrency) for _ in range(concurrency)))
    rate = len(times) / (perf_counter() - start)
    p95 = quantiles(times, n=20, method="inclusive")[-1]
    print(f"| {name} | {concurrency} | {median(times):.2f} | {p95:.2f} | {rate:.1f} |")


async def main() -> None:
    """Benchmark a local pool and a separately running example server."""

    @catalog.tool
    async def delayed(value: int) -> int:
        """Simulate five milliseconds of host I/O."""
        await asyncio.sleep(0.005)
        return value

    print("| Operation | In flight | Median ms | p95 ms | Ops/s |")
    print("|---|---:|---:|---:|---:|")
    async with lifespan(mcp) as state:

        async def local(code: str) -> object:
            return (await run_code(state["pool"], code)).result

        sequential = "sum([await delayed(i) for i in range(10)])"
        parallel = """
import asyncio
sum(await asyncio.gather(*[delayed(i) for i in range(10)]))
"""
        await measure("Monty expression", lambda: local("42"), 42)
        await measure("Monty order", lambda: local(ORDER), TOTAL)
        await measure("Monty order", lambda: local(ORDER), TOTAL, 2)
        await measure("Monty sequential I/O", lambda: local(sequential), 45)
        await measure("Monty concurrent I/O", lambda: local(parallel), 45)

    async with Client("http://127.0.0.1:8000/mcp") as client:

        async def search() -> list[str]:
            response = await client.call_tool("search", {"query": "price quantity"})
            if response.is_error:
                raise RuntimeError(response.content)
            return [tool["name"] for tool in response.structured_content["tools"]]

        async def cents(code: str) -> int:
            amount = await execute(client, code)
            if not isinstance(amount, int):
                raise TypeError("Expected an amount in cents")
            return amount

        async def split_order() -> dict[str, int]:
            total = 0
            for product, quantity in {"tea": 3, "coffee": 2}.items():
                price = await cents(f"unit_price({product!r})")
                total += await cents(f"line_total({price}, {quantity})")
            return {"total_cents": total}

        await measure("MCP search", search, ["unit_price", "line_total"])
        await measure("MCP expression", lambda: execute(client, "42"), 42)
        await measure("MCP order in four calls", split_order, TOTAL)
        await measure("MCP order in one call", lambda: execute(client, ORDER), TOTAL)
        await measure("MCP order in one call", lambda: execute(client, ORDER), TOTAL, 2)


if __name__ == "__main__":
    asyncio.run(main())
