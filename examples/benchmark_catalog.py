import gc
from argparse import ArgumentParser
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter, perf_counter_ns
from typing import Literal

from app.catalog import Catalog

PUBLIC_NORTH_INDEX = 98


def memory_mib() -> float:
    """Read resident memory in MiB on Linux."""
    status = Path("/proc/self/status").read_text()
    return int(status.split("VmRSS:")[1].split()[0]) / 1024


def name(index: int) -> str:
    """Return a sortable tool name."""
    return f"get_record_{index:05d}"


def register(catalog: Catalog, index: int) -> None:
    """Register a distinct typed callable with shared and unique keywords."""

    def lookup(key: int, mode: Literal["full", "summary"] = "full") -> str:
        return f"{index}/{key}/{mode}"

    lookup.__name__ = name(index)
    status = "active" if index % 3 != 1 else "archived"
    access = "public" if index % 2 == 0 else "private"
    region = "north" if index % 2 or index == PUBLIC_NORTH_INDEX else "south"
    lookup.__doc__ = (
        f"Fetch {access} {status} {region} item{index} from group{index % 100}."
    )
    catalog.tool(lookup)


def benchmark(size: int) -> None:
    """Measure registration, idle memory and ranked discovery in one process."""
    gc.collect()
    baseline = memory_mib()
    start = perf_counter()
    catalog = Catalog()
    for i in range(size):
        register(catalog, i * 7919 % size)
    elapsed = perf_counter() - start
    start = perf_counter()
    catalog.prepare_search()
    preparation = perf_counter() - start
    gc.collect()
    rss = memory_mib()
    print(f"{size} tools in {elapsed:.2f} s, RSS {rss:.2f} MiB (+{rss - baseline:.2f})")
    print(f"Search index preparation: {preparation * 1000:.2f} ms")

    first = [name(i) for i in range(5)]
    group = [name(i) for i in range(0, min(size, 500), 100)]
    cases = {
        name(size - 1): [name(size - 1)],
        f"item{size - 1}": [name(size - 1)],
        "group0": group,
        "record": first,
        "record group0": (group + first[1:])[:5],
        "get record": first,
        "get record full": first,
        "active public": [name(i) for i in (0, 2, 6, 8, 12)],
        "public private": first,
        "public north": [name(PUBLIC_NORTH_INDEX), *first[:4]],
        "record public private": first,
        "": first,
        "missing": [],
    }
    for query, expected in cases.items():
        timings = []
        for _ in range(520):
            before = perf_counter_ns()
            results = catalog.discover(query)
            timings.append((perf_counter_ns() - before) / 1000)
            if [tool.name for tool in results] != expected:
                raise ValueError(f"Incorrect ranking for {query!r}")
        samples = timings[20:]
        p95 = quantiles(samples, n=20, method="inclusive")[-1]
        print(
            f"{query or 'browse'}: {median(samples):.2f} / {p95:.2f} us "
            f"(first {timings[0]:.2f} us)"
        )

    for label in ("First", "Repeat"):
        timings = []
        for i in range(size):
            callback = catalog.functions[name(i)]
            before = perf_counter_ns()
            value = callback(1)
            timings.append((perf_counter_ns() - before) / 1000)
            if value != f"{i}/1/full":
                raise ValueError(f"Incorrect result for {name(i)}")
        print(f"{label} call median {median(timings):.2f} us")
    gc.collect()
    print(f"RSS after all tools ran: {memory_mib():.2f} MiB")


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("size", type=int, choices=(100, 1000, 10000))
    benchmark(parser.parse_args().size)
