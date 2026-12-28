import asyncio

from mcp import Client

DISCOVER = """
import codemode

names = codemode.search("cents")
{name: codemode.describe(name)["input_schema"]["required"] for name in names}
"""

ORDER = """
order = {"tea": 3, "coffee": 2}
total = 0

for product, quantity in order.items():
    price = unit_price(product)
    total += line_total(price, quantity)

{"total_cents": total}
"""


async def execute(client: Client, code: str) -> object:
    """Return the program's last expression or report the MCP error."""
    response = await client.call_tool("execute", {"code": code})
    if response.is_error:
        raise RuntimeError(response.content)

    return response.structured_content["result"]


async def main() -> None:
    """Inspect the pricing functions and calculate an order in a second session."""
    async with Client("http://127.0.0.1:8000/mcp") as client:
        print("Required arguments", await execute(client, DISCOVER))
        print("Order", await execute(client, ORDER))


if __name__ == "__main__":
    asyncio.run(main())
