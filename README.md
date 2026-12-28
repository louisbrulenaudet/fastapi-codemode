# FastAPI Code Mode

[![FastAPI](https://img.shields.io/static/v1?label=framework&message=FastAPI&color=blue&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/tutorial/mcp/)
[![MCP](https://img.shields.io/static/v1?label=protocol&message=MCP&color=blue&logo=modelcontextprotocol&logoColor=white)](https://modelcontextprotocol.io/)
[![Pydantic](https://img.shields.io/static/v1?label=validation&message=Pydantic&color=blue&logo=pydantic&logoColor=white)](https://pydantic.dev/docs/validation/latest/)
[![Monty](https://img.shields.io/static/v1?label=sandbox&message=Monty&color=blue&logo=python&logoColor=white)](https://pydantic.dev/docs/monty/)
[![uv](https://img.shields.io/static/v1?label=package%20manager&message=uv&color=blue&logo=uv&logoColor=white)](https://docs.astral.sh/uv/)
[![Ruff](https://img.shields.io/static/v1?label=lint%2Fformat&message=Ruff&color=blue&logo=ruff&logoColor=white)](https://docs.astral.sh/ruff/)
[![GitHub Actions](https://img.shields.io/static/v1?label=ci&message=GitHub%20Actions&color=blue&logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
[![Coverage 100%](https://img.shields.io/static/v1?label=coverage&message=100%25&color=blue&logo=pytest&logoColor=white)](#checks)

Code Mode lets an AI agent write a short Python program that calls several tools. The agent sends the program to FastAPI in one MCP request. FastAPI runs it in a sandbox and returns only the final result.

When one tool needs another tool's output, the program passes it along directly. The agent can skip extra requests and the model doesn't have to read every intermediate result.

This project brings [Cloudflare’s Code Mode](https://blog.cloudflare.com/code-mode/) to Python with [Pydantic Monty](https://pydantic.dev/docs/monty/).

<details>
<summary><strong>Copy a prompt to add Code Mode to your FastAPI project</strong></summary>

Paste this into a coding agent with access to your project. Add the names of the functions you want to expose.

```text
Add Code Mode to this FastAPI project using https://github.com/louisbrulenaudet/fastapi-codemode
as a reference. Read app/main.py, app/catalog.py, app/sandbox.py, app/callbacks.py
and the tests. Follow this project's conventions and preserve its routes and lifespan.

Expose search and execute at /mcp over Streamable HTTP. Configure MCP authentication
explicitly and check permissions inside each tool. Keep the example local until
access controls are in place. Register only the functions I specify with @catalog.tool,
or use a read-only example if I haven't named any.

Validate inputs and outputs with Pydantic. Share a bounded AsyncMonty pool, give each
execution a fresh session and preserve resource limits and cancellation. Never run
submitted Python with host eval or exec.

Test discovery, execution, invalid inputs, session isolation and timeout cleanup
with an MCP client. Run the project's checks and show me one working call.
```

</details>

## Try it locally

From the repository root, use [uv](https://docs.astral.sh/uv/) with Python 3.12 or newer to start the server.

```sh
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a second terminal, run `uv run --locked python examples/client.py`. The [example client](examples/client.py) discovers two pricing functions and sends this program to `execute`. You can try it without a model or API key.

```python
order = {"tea": 3, "coffee": 2}
total = 0

for product, quantity in order.items():
    price = unit_price(product)
    total += line_total(price, quantity)

{"total_cents": total}
```

Monty returns the last expression, so the client receives `{"total_cents": 1375}`.

## How it works

The server exposes two MCP tools at `http://127.0.0.1:8000/mcp` over Streamable HTTP.

| Tool | When to use it |
|---|---|
| `search(query, limit=5)` | Find functions by keyword or exact name and inspect their input and output schemas. |
| `execute(code)` | Run Python that calls registered functions by name. Read the result from `structuredContent.result` after checking `isError`. |

```mermaid
flowchart LR
    Client["MCP client"] -->|search| Catalog["Tool catalog"]
    Client -->|execute| Python["Monty sandbox"]
    Python -->|call| Tools["Registered functions"]
    Tools -->|values| Python
    Python -->|last expression| Client
```

If you only need part of a schema, you can also search inside the program. For example, the client uses this code to return just the required arguments.

```python
import codemode

names = codemode.search("cents")
{name: codemode.describe(name)["input_schema"]["required"] for name in names}
```

## Add a function

Add a typed function to [app/tools.py](app/tools.py) and restart the server. The catalog uses the docstring for search and the annotations for validation. This example uses the existing `Cents` type.

```python
@catalog.tool
def free_shipping(subtotal: Cents) -> bool:
    """Check whether an order qualifies for free shipping."""
    return subtotal >= 2500
```

Now the order program can end with `{"total_cents": total, "free_shipping": free_shipping(total)}`. The same decorator works with `async def`. When a schema reports `is_async: true`, use `await` in the program. Independent calls can run together with `await asyncio.gather(...)`.

FastMCP handles the two public tools. The [catalog](app/catalog.py) uses Pydantic to build schemas for the functions behind them and defers building each validator until the first call. This saves startup work for functions the agent never uses. Pydantic checks arguments, defaults and return values from the first call.

## Execution limits

Each server process shares up to two Monty workers. Each program gets fresh variables, an 8 MiB allocation budget, 0.5 seconds of interpreter time and a 16 KiB JSON result limit. The three-second deadline includes waiting for a worker and awaiting tools.

**Registered functions run with the server's permissions.** Check authorization inside each function, set timeouts on external requests and allow cancellation to propagate. Cancelling a task cannot undo a completed write.

The example has no authentication. Keep it on loopback until you configure [MCP authentication](https://fastapi.tiangolo.com/tutorial/mcp/#dependencies-and-authentication), TLS and request limits. FastAPI's global dependencies do not automatically protect MCP requests.

## Benchmarks

The [order benchmark](examples/benchmark.py) ran 200 iterations after 20 warmups on a Raspberry Pi 4 (4 GB, Python 3.14.4) over loopback HTTP. Both rows use the same `execute` tool. The difference is how many times the client crosses the network.

| Order calculation | Median | P95 |
|---|---:|---:|
| Four sequential requests | 52.69 ms | 59.79 ms |
| One program | 14.86 ms | 19.66 ms |

See [full results and reproduction steps](BENCHMARKS.md) for startup time, memory use, concurrent calls and search across 100 to 10,000 functions.

## Checks

```sh
uv run --locked ruff format --check
uv run --locked ruff check
uv run --locked ty check
uv run --locked pytest --cov
```

[CI](.github/workflows/ci.yml) requires 100% statement and branch coverage of `app/` on Python 3.12 through 3.15. Ruff and ty use concise output by default. Append `--output-format full` for context or `--output-format sarif` for structured reports.

<details>
<summary>Optional mutation and fuzz tests</summary>

Mutmut requires `fork` support. Stop HypoFuzz with Ctrl+C.

```sh
uv run --locked --group mutation mutmut run --max-children 1
uv run --locked --group mutation mutmut results
uv run --locked --group fuzz hypothesis fuzz --no-dashboard -n 1 -- tests/test_catalog.py
```

</details>
