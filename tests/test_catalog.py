from concurrent.futures import ThreadPoolExecutor
from enum import StrEnum
from threading import Barrier
from typing import Annotated, Literal

import pytest
from hypothesis import given, strategies as st
from pydantic import Field, ValidationError

from app.catalog import Catalog
from app.tools import catalog, line_total, unit_price


def test_registration() -> None:
    tools = Catalog()

    @tools.tool
    def to_minutes(
        value: int, unit: Literal["hours", "days"]
    ) -> Annotated[int, Field(gt=0)]:
        """Convert a positive duration to minutes."""
        return value * (60 if unit == "hours" else 1440)

    (schema,) = tools.discover("positive")
    assert schema.name == "to_minutes"
    assert not schema.is_async
    assert schema.input_schema["required"] == ["value", "unit"]
    assert tools.search() == ["to_minutes"]
    assert tools.search("hours") == ["to_minutes"]
    assert tools.describe("to_minutes")["output_schema"]["exclusiveMinimum"] == 0
    assert tools.functions["to_minutes"](3, "hours") == 180

    with pytest.raises(ValidationError):
        to_minutes(0, "days")
    with pytest.raises(ValueError, match="to_minutes validation error"):
        tools.functions["to_minutes"]("3", "hours")
    with pytest.raises(ValueError, match=r"^Unknown function"):
        tools.describe("missing")
    with pytest.raises(ValueError, match="Duplicate"):
        tools.tool(to_minutes)


def test_parameter_metadata_and_first_call_validation() -> None:
    tools = Catalog()

    @tools.tool
    def convert(
        amount: Annotated[int, Field(title="Order amount", gt=0)],
        scale: Annotated[int, "Multiplier"] = 1,
    ) -> int:
        """Convert units.

        Args:
            amount: Number of units.
            scale: Overridden by the annotation.
        """
        return amount * scale

    (schema,) = tools.discover("convert")
    assert schema.description == "Convert units."
    assert schema.input_schema["properties"] == {
        "amount": {
            "type": "integer",
            "title": "Order amount",
            "exclusiveMinimum": 0,
            "description": "Number of units.",
        },
        "scale": {"type": "integer", "default": 1, "description": "Multiplier"},
    }
    with pytest.raises(ValidationError):
        convert(0)
    assert convert(3) == 3


def test_positional_only_parameter_is_rejected() -> None:
    def example(value: int, /) -> int:
        """Return the input value."""
        return value

    with pytest.raises(ValueError, match="named parameters"):
        Catalog().tool(example)


@pytest.mark.parametrize("name", ["codemode", "len", "class"])
def test_reserved_name(name: str) -> None:
    tools = Catalog()

    def example() -> int:
        """Return one."""
        return 1

    example.__name__ = name
    with pytest.raises(ValueError, match="reserved"):
        tools.tool(example)
    assert not tools.functions


@pytest.mark.anyio
async def test_async_registration() -> None:
    tools = Catalog()

    @tools.tool
    async def lookup(key: int) -> Annotated[int, Field(gt=0)]:
        """Look up a positive value."""
        return key

    (schema,) = tools.discover("positive")
    assert schema.is_async
    assert schema.output_schema["exclusiveMinimum"] == 0
    assert await lookup(key=3) == 3
    with pytest.raises(ValidationError):
        await lookup(0)


def test_invalid_default_and_nonfinite_arguments() -> None:
    tools = Catalog()

    @tools.tool
    def positive(value: Annotated[float, Field(gt=0)] = 0.0) -> bool:
        """Check a measurement."""
        return value > 0

    with pytest.raises(ValidationError):
        positive()
    with pytest.raises(ValidationError):
        positive(float("inf"))


def test_missing_return_annotation() -> None:
    def example(value: int):  # noqa: ANN202 - Exercise registration without a return type.
        """Return the input value."""
        return value

    with pytest.raises(TypeError, match="return annotations"):
        Catalog().tool(example)


@pytest.mark.parametrize(
    ("name", "description"),
    [("bad-name", "Tool"), ("a" * 65, "Tool"), ("ok", "  "), ("ok", "a" * 513)],
)
def test_invalid_metadata(name: str, description: str) -> None:
    def example() -> int:
        return 1

    example.__name__ = name
    example.__doc__ = description
    with pytest.raises(ValidationError):
        Catalog().tool(example)


def test_concurrent_registration_has_one_winner() -> None:
    tools = Catalog()
    start = Barrier(4)

    def register(index: int) -> bool:
        def lookup() -> int:
            """Read the selected index."""
            return index

        start.wait(timeout=5)
        try:
            tools.tool(lookup)
        except ValueError as exc:
            if "Duplicate" not in str(exc):
                raise
            return False
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        winners = list(pool.map(register, range(4)))
    assert sum(winners) == 1
    assert tools.search() == ["lookup"]
    assert tools.functions["lookup"]() == winners.index(True)


def test_choice_weights_after_startup() -> None:
    tools = Catalog()

    class Speed(StrEnum):
        STANDARD = "standard"
        EXPRESS = "express"

    @tools.tool
    def estimate() -> None:
        """Estimate express delivery to London."""

    tools.prepare_search()

    @tools.tool
    def ship(speed: Speed, city: Literal["london"] | None = None) -> str:
        """Ship an order."""
        return f"{speed} to {city}"

    assert tools.search("express") == ["ship", "estimate"]
    assert tools.search("london") == ["ship", "estimate"]


def test_common_word_ranking_includes_new_and_lower_ranked_tools() -> None:
    tools = Catalog()
    names = [f"record_{i:02d}" for i in range(12)]
    for name in reversed(names):

        def lookup() -> int:
            """Read an entry."""
            return 1

        lookup.__name__ = name
        if name == names[-1]:
            lookup.__doc__ = "Read a priority entry."
        tools.tool(lookup)

    assert tools.search(limit=10) == names[:10]
    assert tools.search("record", 10) == names[:10]
    assert tools.search("record priority", 2) == [names[-1], names[0]]
    assert tools.search("record read entry", 5) == names[:5]


def test_common_words_fall_back_when_top_scores_do_not_overlap() -> None:
    tools = Catalog()
    for prefix in ("read", "write"):
        for i in range(10):

            def operation() -> None:
                """Read or write a record."""

            operation.__name__ = f"{prefix}_{i}"
            tools.tool(operation)

    assert tools.search("read write", 2) == ["read_0", "read_1"]
    assert tools.search("write read", 1) == ["read_0"]

    @tools.tool
    def read_write() -> None:
        """Perform both operations."""

    assert tools.search("read write", 2) == ["read_write", "read_0"]


def test_ranking_matches_full_scan_after_registration() -> None:
    tools = Catalog()
    weights = {}
    for i in reversed(range(70)):

        def action(mode: Literal["fast", "slow"]) -> str:
            """Run a task."""
            return mode

        verb = "start" if i % 2 else "stop"
        tag = "fast" if i % 3 else "batch"
        name = f"{verb}_{i:02d}"
        action.__name__ = name
        action.__doc__ = tag
        tools.tool(action)
        weights[name] = {tag: 1, "fast": 2, "slow": 2, verb: 3, f"{i:02d}": 3}
        if i == 60:
            tools.prepare_search()

        for query in ("start stop 69", "stop fast batch", "fast slow", "batch 69"):
            ranked = sorted(
                (-sum(row.get(word, 0) for word in query.split()), key)
                for key, row in weights.items()
            )
            expected = [key for score, key in ranked if score]
            for limit in (1, 5, 10):
                assert tools.search(query, limit) == expected[:limit]


@pytest.mark.parametrize(
    ("query", "names"),
    [
        ("  UNIT_PRICE  ", ["unit_price"]),
        ("how much does tea cost?", ["unit_price"]),
        ("quantity price quantity", ["unit_price", "line_total"]),
        ("price order quantity", ["line_total", "unit_price"]),
        ("order product", ["unit_price", "line_total"]),
        ("the weather in Paris", []),
        ("ice", []),
    ],
)
def test_ranking(query: str, names: list[str]) -> None:
    pricing = Catalog()
    pricing.tool(unit_price)
    pricing.tool(line_total)
    assert pricing.search(query) == names


@given(
    words=st.lists(
        st.sampled_from(["tea", "total", "quantity", "price", "cents"]), max_size=10
    ),
    limit=st.integers(min_value=1, max_value=10),
)
def test_search_limit_preserves_order(words: list[str], limit: int) -> None:
    query = " ".join(words)
    names = [tool.name for tool in catalog.discover(query, limit)]
    assert names == catalog.search(query, 10)[:limit]
    assert len(set(names)) == len(names)
    assert all(name in catalog.functions for name in names)


@given(quantity=st.integers(min_value=1, max_value=100))
def test_pricing(quantity: int) -> None:
    assert line_total(unit_price("tea"), quantity) == 225 * quantity
    assert line_total(unit_price("coffee"), quantity) == 350 * quantity
