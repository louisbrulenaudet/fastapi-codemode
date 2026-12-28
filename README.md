# FastAPI Code Mode

[![FastAPI](https://img.shields.io/static/v1?label=framework&message=FastAPI&color=blue&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/tutorial/mcp/)
[![MCP](https://img.shields.io/static/v1?label=protocol&message=MCP&color=blue&logo=modelcontextprotocol&logoColor=white)](https://modelcontextprotocol.io/)
[![Pydantic](https://img.shields.io/static/v1?label=validation&message=Pydantic&color=blue&logo=pydantic&logoColor=white)](https://pydantic.dev/docs/validation/latest/)
[![Monty](https://img.shields.io/static/v1?label=sandbox&message=Monty&color=blue&logo=python&logoColor=white)](https://pydantic.dev/docs/monty/)
[![uv](https://img.shields.io/static/v1?label=package%20manager&message=uv&color=blue&logo=uv&logoColor=white)](https://docs.astral.sh/uv/)
[![Ruff](https://img.shields.io/static/v1?label=lint%2Fformat&message=Ruff&color=blue&logo=ruff&logoColor=white)](https://docs.astral.sh/ruff/)
[![GitHub Actions](https://img.shields.io/static/v1?label=ci&message=GitHub%20Actions&color=blue&logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
[![Coverage 100%](https://img.shields.io/static/v1?label=coverage&message=100%25&color=blue&logo=pytest&logoColor=white)](#checks)

This FastAPI server lets an MCP client write a short Python program that calls several functions and returns a single result. For example, to price an order of three teas and two coffees, the client can look up both prices, multiply them by the quantities and add the two amounts in one request. The individual prices stay inside the program.

## Integrate Code Mode with an AI agent

Paste this prompt into a coding agent with access to your FastAPI project. If you already know which functions to expose, add their names at the end.

```text
Add Code Mode to this FastAPI project using https://github.com/louisbrulenaudet/fastapi-codemode
as a reference. Use a local checkout if provided. Read app/main.py, app/catalog.py,
app/sandbox.py, app/callbacks.py and the tests before editing.

Use the project's dependency manager and preserve its routes, lifespan and
authentication. Expose search and execute over Streamable HTTP at /mcp.
Register only the functions I specify with @catalog.tool. If I haven't named
any, use a harmless read-only example. Keep authorization checks inside each
tool and validate arguments and results with Pydantic.

Share a bounded AsyncMonty pool across requests and give each execution a
fresh session. Preserve time, memory and output limits and async cancellation.
Never run submitted Python with host eval or exec. Keep the endpoint local
until authentication and access controls are in place.

Test discovery and execution with an MCP client like examples/client.py.
Cover invalid inputs, concurrent session isolation and timeout cleanup.
Run the project's checks, summarize the changes and show me one working call.
```

## Run the example

With Python 3.12 or later and [uv](https://docs.astral.sh/uv/) installed, start the server from the repository root.

```sh
uv sync --locked
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a second terminal, run `uv run --locked python examples/client.py`. The [client](examples/client.py) connects to `http://127.0.0.1:8000/mcp` over Streamable HTTP and uses the sample prices in [app/tools.py](app/tools.py). You can run it without an API key or a language model.

## How Code Mode works

The server exposes two MCP tools. Use `search` when you want the input and output schemas for a few functions, or send Python in the `code` argument of `execute` when you want to work with those functions directly.

```mermaid
flowchart LR
    Client["MCP client"] <-->|Streamable HTTP| API["FastAPI /mcp"]
    API -->|search| Catalog["Tool catalog"]
    API -->|execute| Session["Fresh Monty session"]
    Session -->|search and describe| Catalog
    Session -->|call| Functions["Registered functions"]
    Session -->|last expression| API
```

The example first asks which functions deal with cents. Inside Monty, `codemode.search` returns ranked names, so the program can pick the fields it needs from each schema before sending anything back to the client.

```python
import codemode

names = codemode.search("cents")
{name: codemode.describe(name)["input_schema"]["required"] for name in names}
```

This tells us that `unit_price` takes a product and `line_total` takes a price in cents and a quantity. Once you know the signatures, you can skip discovery and send the order directly to `execute`.

```python
order = {"tea": 3, "coffee": 2}
total = 0

for product, quantity in order.items():
    price = unit_price(product)
    total += line_total(price, quantity)

{"total_cents": total}
```

Monty returns the last expression, so the client receives `{"result":{"total_cents":1375}}` in `structuredContent`. Check `isError` before reading the result. Each call starts with fresh variables and discards printed output.

## Register a function

Add a function to [app/tools.py](app/tools.py) and restart the server. The same `@catalog.tool` decorator works with `def` and `async def`. It uses the docstring for search and the type annotations to validate arguments and return values. Choose a lowercase Python name of up to 64 characters and keep the description within 512 characters.

```python
@catalog.tool
def free_shipping(subtotal: Cents) -> bool:
    """Check whether an order qualifies for free shipping."""
    return subtotal >= 2500
```

Here, `Cents` is the integer type already defined in that file. Replace the last line of the order program with `{"total_cents": total, "free_shipping": free_shipping(total)}` to include the shipping decision in the result. The public MCP tools stay the same.

### Why the catalog uses Pydantic directly

FastMCP exposes `search` and `execute` to MCP clients. Functions such as `unit_price` are only called from Monty, so building a FastMCP `Tool` for each one added startup time and memory without exposing any additional MCP tools.

The [catalog](app/catalog.py) uses Pydantic's `TypeAdapter` to generate searchable schemas at registration and reuses schemas for common scalar return types. With `validate_call` and `defer_build=True`, Pydantic builds each function's validators on its first call. That call takes longer, but arguments, defaults and return values still undergo strict validation from the first call onward.

### Call an async function

If prices come from a service, you can await its client inside an async function. To try this locally, add `import asyncio` to [app/tools.py](app/tools.py) and register the following function. The short delay simulates waiting for the service.

```python
@catalog.tool
async def fetch_price(product: Literal["coffee", "tea"]) -> Cents:
    """Fetch a product's current price in cents."""
    await asyncio.sleep(0.01)
    return unit_price(product)
```

Both MCP `search` and `codemode.describe("fetch_price")` report `is_async: true`, so a program sent to `execute` can use `await fetch_price("tea")`. When the two lookups are independent, [Monty](https://pydantic.dev/docs/monty/concepts/host-functions/#async-host-functions) can run them concurrently and pass both prices to the existing synchronous calculation.

```python
import asyncio

tea, coffee = await asyncio.gather(fetch_price("tea"), fetch_price("coffee"))
{"total_cents": line_total(tea, 3) + line_total(coffee, 2)}
```

## Execution limits

[Monty](app/sandbox.py) runs a subset of Python in a pool of up to two subprocesses per server process. Each execution gets a fresh session with an 8 MiB worker allocation budget, 0.5 seconds of interpreter time and a 16 KiB limit on the compact JSON result. The three-second deadline covers pool checkout and execution, including time spent awaiting tools.

Always await the async calls you need. Monty can start a call before the program reaches its `await`, and the server cancels outstanding calls for that execution when the program exits. Cancellation cannot undo a write that a service has already accepted.

Registered functions run on the server's event loop with its permissions and share its memory. Keep request data local to each call, use nonblocking clients with timeouts and let `CancelledError` propagate after cleanup. If a tool needs to start its own tasks, use `asyncio.TaskGroup` inside the tool so they finish with it.

The example has no authentication. Keep it on loopback until you configure [MCP authentication](https://fastapi.tiangolo.com/tutorial/mcp/#dependencies-and-authentication), TLS and request limits.

## Checks

```sh
uv run --locked ruff format --check
uv run --locked ruff check
uv run --locked ty check
uv run --locked pytest --cov
```

Ruff and ty print one diagnostic per line by default. Append `--output-format full` to see the surrounding code or `--output-format sarif` for structured reports.

[CI](.github/workflows/ci.yml) requires 100% statement and branch coverage of `app/` on Python 3.12 through 3.15. On Python 3.14, Ruff and ty run alongside pytest and annotate the affected lines on GitHub. A separate job audits workflows with zizmor. Enable mutation testing in **Run workflow** or run the optional catalog checks locally.

```sh
uv run --locked --group mutation mutmut run --max-children 1
uv run --locked --group mutation mutmut results
uv run --locked --group fuzz hypothesis fuzz --no-dashboard -n 1 -- tests/test_catalog.py
```

Mutmut requires a system with `fork` support. HypoFuzz runs until interrupted with Ctrl+C.

## Benchmarks

On a Raspberry Pi 4 Model B (ARM64, 4 GB RAM) running Python 3.14.4, the [benchmark](examples/benchmark.py) measured 200 operations per row after 20 warmups per worker and verified every result. Monty rows measure local execution in a fresh session. MCP rows include the client and a separate FastAPI server communicating over loopback HTTP.

| Operation | In flight | Median (ms) | P95 (ms) | Ops/s |
|---|---:|---:|---:|---:|
| Monty expression | 1 | 1.23 | 1.34 | 797.9 |
| Monty order | 1 | 3.50 | 5.43 | 268.0 |
| Monty order | 2 | 5.56 | 5.73 | 358.2 |
| Monty sequential I/O | 1 | 61.41 | 66.26 | 16.1 |
| Monty concurrent I/O | 1 | 9.31 | 11.31 | 103.1 |
| MCP search | 1 | 12.33 | 13.92 | 79.5 |
| MCP expression | 1 | 12.62 | 15.97 | 76.4 |
| MCP order in four calls | 1 | 52.69 | 59.79 | 18.6 |
| MCP order in one call | 1 | 14.86 | 19.66 | 64.7 |
| MCP order in one call | 2 | 23.71 | 26.82 | 83.2 |

Each order prices three teas and two coffees, whether it takes one MCP call or four. The I/O rows each run ten async tools that simulate 5 ms of waiting per call. After the run, the server and its two Monty workers used 140.7 MiB of proportional set size (PSS) combined.

To repeat the timings, start the example server on port 8000 and run `uv run --locked python -m examples.benchmark` from the repository root.

### Catalog size

The [catalog benchmark](examples/benchmark_catalog.py) registers distinct typed functions in a fresh Linux process for each size. Each function has two parameters, an enum, a unique keyword and a group shared by 1% of the catalog. Search timings measure `Catalog.discover` with a five-result limit, excluding JSON serialization and HTTP. Each search median covers 500 checked searches after 20 warmups.

| Metric on the same Raspberry Pi 4 | 100 tools | 1,000 tools | 10,000 tools |
|---|---:|---:|---:|
| Registration time | 0.25 s | 2.30 s | 22.87 s |
| Search index preparation | 0.85 ms | 8.43 ms | 183.06 ms |
| Process RSS after preparation | 51.34 MiB | 58.71 MiB | 117.00 MiB |
| RSS increase from registration and preparation | 1.09 MiB | 8.58 MiB | 66.61 MiB |
| First call per tool | 848 µs | 754 µs | 736 µs |
| Second call per tool | 20.45 µs | 20.32 µs | 20.39 µs |
| Process RSS after all tools ran | 51.51 MiB | 62.25 MiB | 152.08 MiB |
| Exact name | 2.41 µs | 2.52 µs | 2.56 µs |
| One word matching every tool | 17.39 µs | 17.09 µs | 16.98 µs |
| Common word plus group | 32.33 µs | 38.24 µs | 37.54 µs |

The benchmark calls every host callback twice and reports the median for each pass. The RSS increase measures resident memory above the post-import baseline of the standalone catalog process.

### Multi-word search

An exact function name returns that function alone. Otherwise, each distinct query word earns up to three points per tool. A name match earns three, a parameter or choice earns two, and a description match earns one. Only the strongest match for each word counts. Ties resolve alphabetically.

The index keeps the ten highest-ranked tools for each common word. If enough tools earn the highest possible score for every word, search returns them immediately. When common words share few matches, the catalog uses bit masks to score groups of tools together.

The server prepares masks at startup. A new tool becomes searchable as soon as registration finishes, and the next query that needs masks rebuilds them automatically. After registering a batch, you can call `catalog.prepare_search()` to pay that cost before the next request.

The table compares median latency in **microseconds** before and after adding bit masks, using the same functions in both runs. Every tool matches `get record full`, about a third match both `active` and `public`, and exactly one matches both `public` and `north`. The `public` and `private` groups are disjoint.

| Query | 100 tools | 1,000 tools | 10,000 tools |
|---|---:|---:|---:|
| `get record` | 36 → 38 | 36 → 38 | 36 → 37 |
| `get record full` | 40 → 43 | 41 → 42 | 40 → 42 |
| `active public` | 40 → 42 | 40 → 42 | 41 → 42 |
| `public private` | 109 → 67 | 519 → 68 | 7,484 → 88 |
| `public north` | 109 → 68 | 530 → 67 | 7,402 → 86 |
| `record public private` | 154 → 76 | 981 → 79 | 14,096 → 98 |

Run the benchmark without starting the server.

```sh
for size in 100 1000 10000; do
    uv run --locked python -m examples.benchmark_catalog "$size"
done
```
