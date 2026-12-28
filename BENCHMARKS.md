# FastAPI Code Mode benchmarks

## Startup

FastMCP can read descriptions from docstrings or accept them directly. The two public tools now provide descriptions through their decorators and Pydantic fields. This keeps the Griffe docstring parser and its dependencies out of the example server's startup path. Registering a function with a multiline docstring still loads the parser.

| Python | Import and startup, before → after | Server RSS, before → after | Modules loaded, before → after |
|---|---:|---:|---:|
| 3.12.15 | 5.069 → 4.835 s | 113.7 → 111.0 MiB | 1,432 → 1,388 |
| 3.14.4 | 4.733 → 4.531 s | 124.0 → 121.1 MiB | 1,445 → 1,401 |

Each value is the median of three fresh processes on the same Raspberry Pi 4, alternating the original revision (`6fa48ff`) and the updated code. Timing started immediately before importing `app.main` and stopped when FastAPI entered its lifespan. Memory is the parent process's `VmRSS` from `/proc/self/status` before the first request. These measurements exclude interpreter launch, HTTP server startup and worker memory.

On Python 3.12, application imports took 4.10 s and the lifespan took 0.74 s after the change. The in-process MCP client handshake and first tool listing took 13 ms and 19 ms respectively in both versions. The client received identical tool definitions. Timings are local measurements and vary with the machine and filesystem cache.

## Execution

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

## Catalog size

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

## Multi-word search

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
