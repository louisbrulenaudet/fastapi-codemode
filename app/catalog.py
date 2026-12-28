import builtins
import keyword
import re
from bisect import insort
from collections import defaultdict
from collections.abc import Callable
from heapq import nsmallest
from inspect import Parameter, getdoc, iscoroutinefunction, signature
from threading import RLock
from typing import Any, cast, get_type_hints

from fastmcp.utilities.docstring_parsing import parse_docstring
from fastmcp.utilities.types import ParameterJsonSchema
from pydantic import ConfigDict, TypeAdapter, validate_call

from app.callbacks import host_callback
from app.dtos import DEFAULT_LIMIT, MAX_RESULTS, Limit, Query, ToolName, ToolSchema

_WORDS = re.compile(r"[^\W_]+")
_STOP_WORDS = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "by",
    "for",
    "from",
    "in",
    "is",
    "of",
    "on",
    "or",
    "s",
    "the",
    "to",
    "up",
    "with",
}

_SCALAR_OUTPUTS = {
    scalar: TypeAdapter(scalar).json_schema(mode="serialization")
    for scalar in (str, int, float, bool, type(None))
}

validate_tool = validate_call(
    config=ConfigDict(
        strict=True,
        defer_build=True,
        validate_default=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
    ),
    validate_return=True,
)


def _tool_schema(name: str, fn: Callable[..., object]) -> ToolSchema:
    """Build discovery metadata without wrapping each callback as an MCP tool."""
    params = signature(fn).parameters
    hints = get_type_hints(fn, include_extras=True)
    if "return" not in hints or params.keys() - hints.keys():
        raise TypeError(f"{name} needs parameter and return annotations.")
    if any(
        p.kind not in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
        for p in params.values()
    ):
        raise ValueError(f"{name} needs named parameters.")

    description = getdoc(fn) or ""
    descriptions: dict[str, str] = {}
    if "\n" in description:
        doc = parse_docstring(fn)
        description = doc.description or ""
        descriptions = doc.parameters

    adapter = TypeAdapter(cast(Any, fn))
    inputs = adapter.json_schema(schema_generator=ParameterJsonSchema)
    for key, field in inputs.get("properties", {}).items():
        if field.get("title") == key.replace("_", " ").title():
            del field["title"]
        metadata = getattr(hints.get(key), "__metadata__", ())
        if len(metadata) == 1 and isinstance(metadata[0], str):
            descriptions[key] = metadata[0]
        if key in descriptions:
            field.setdefault("description", descriptions[key])

    result = hints["return"]
    output = _SCALAR_OUTPUTS.get(result) if isinstance(result, type) else None
    return ToolSchema(
        name=name,
        description=description,
        is_async=iscoroutinefunction(fn),
        input_schema=inputs,
        output_schema=output or TypeAdapter(result).json_schema(mode="serialization"),
    )


def _words(text: str) -> set[str]:
    return {match.group() for match in _WORDS.finditer(text.casefold())}


def _keywords(tool: ToolSchema) -> dict[str, int]:
    """Keep the strongest match for each word in a tool's schema."""
    fields = tool.input_schema.get("properties", {})
    parameters = list(fields)
    definitions = tool.input_schema.get("$defs", {})
    for field in (*fields.values(), *definitions.values()):
        for option in (field, *field.get("anyOf", ())):
            parameters.extend(str(v) for v in option.get("enum", ()))
            if "const" in option:
                parameters.append(str(option["const"]))

    weights = dict.fromkeys(_words(tool.description) - _STOP_WORDS, 1)
    weights.update(dict.fromkeys(_words(" ".join(parameters)), 2))
    weights.update(dict.fromkeys(_words(tool.name), 3))
    return weights


class Catalog:
    """Register trusted functions and index their schemas for discovery."""

    def __init__(self) -> None:
        self._lock = RLock()
        self.functions: dict[str, Callable[..., object]] = {}
        self._schemas: dict[str, ToolSchema] = {}
        self._index: dict[str, dict[str, int]] = defaultdict(dict)
        self._best: dict[str, list[tuple[int, str]]] = {}
        self._names: list[str] = []
        self._positions: dict[str, int] = {}
        self._masks: dict[str, dict[int, int]] = {}

    def tool[**P, R](self, fn: Callable[P, R]) -> Callable[P, R]:
        """Register a typed sync or async function using its docstring for search."""
        name = getattr(fn, "__name__", "")
        if name == "codemode" or keyword.iskeyword(name) or hasattr(builtins, name):
            raise ValueError(f"Cannot register reserved tool name: {name}")

        schema = _tool_schema(name, fn)
        checked = validate_tool(fn)
        callback = host_callback(name, checked)
        keywords = _keywords(schema)

        with self._lock:
            if name in self._schemas:
                raise ValueError(f"Duplicate tool name: {name}")
            self._add_keywords(name, keywords)
            insort(self._names, name)
            self._positions.clear()
            self._masks.clear()
            self.functions[name] = callback
            self._schemas[name] = schema
        return checked

    def _add_keywords(self, name: str, keywords: dict[str, int]) -> None:
        for word, weight in keywords.items():
            matches = self._index[word]
            matches[name] = weight
            if len(matches) == MAX_RESULTS:
                self._best[word] = sorted((-w, n) for n, w in matches.items())
            elif len(matches) > MAX_RESULTS:
                insort(self._best[word], (-weight, name))
                self._best[word].pop()

    def _shared_leaders(self, words: set[str], limit: int) -> list[str]:
        """Find the first alphabetical matches with the maximum possible score."""
        narrowest = min(words, key=lambda word: len(self._index[word]))
        maxima = [(self._index[word], -self._best[word][0][0]) for word in words]
        leaders = []
        for _, name in self._best[narrowest]:
            if all(matches.get(name) == weight for matches, weight in maxima):
                leaders.append(name)
                if len(leaders) == limit:
                    break
        return leaders if len(leaders) == limit else []

    def prepare_search(self) -> None:
        """Build masks for frequent words once after registering the catalog."""
        with self._lock:
            self._positions = {name: i for i, name in enumerate(self._names)}
            # Retain masks only when each match costs at most 64 bits per mask.
            self._masks = {
                word: self._weight_masks(word)
                for word in self._best
                if len(self._index[word]) * 64 >= len(self._names)
            }

    def _weight_masks(self, word: str) -> dict[int, int]:
        """Group tools by weight, with one bit per alphabetical position."""
        masks: dict[int, int] = defaultdict(int)
        for name, weight in self._index[word].items():
            masks[weight] |= 1 << self._positions[name]
        return masks

    def _rank_groups(self, words: set[str], limit: int) -> list[str]:
        """Move matching tools between score groups without scoring each name."""
        if not self._positions:
            self.prepare_search()

        groups = {0: (1 << len(self._names)) - 1}
        for word in words:
            masks = self._masks.get(word) or self._weight_masks(word)
            for weight, mask in masks.items():
                # Descending order prevents scoring the same match twice.
                for score in sorted(groups, reverse=True):
                    if hits := groups[score] & mask:
                        groups[score] ^= hits
                        groups[score + weight] = groups.get(score + weight, 0) | hits

        del groups[0]
        ranked: list[str] = []
        for score in sorted(groups, reverse=True):
            bits = groups[score]
            while bits and len(ranked) < limit:
                first = bits & -bits
                ranked.append(self._names[first.bit_length() - 1])
                bits ^= first
        return ranked

    def search(self, query: Query = "", limit: Limit = DEFAULT_LIMIT) -> list[str]:
        """Return ranked names with alphabetical tie breaking."""
        query = query.strip().casefold()
        with self._lock:
            if not query:
                return self._names[:limit]
            if query in self._schemas:
                return [query]

            words = _words(query) & self._index.keys()
            if not words:
                return []
            if len(words) == 1:
                return self._rank_one(words.pop(), limit)

            common = words & self._best.keys()
            if len(common) > 1:
                shared = self._shared_leaders(words, limit) if common == words else []
                return shared or self._rank_groups(words, limit)
            return self._rank_sparse(words - common, next(iter(common), None), limit)

    def _rank_one(self, word: str, limit: int) -> list[str]:
        """Only short lists need sorting at query time."""
        if word in self._best:
            return [name for _, name in self._best[word][:limit]]
        matches = self._index[word]
        return sorted(matches, key=lambda name: (-matches[name], name))[:limit]

    def _rank_sparse(self, rare: set[str], common: str | None, limit: int) -> list[str]:
        """Only tools matching a rare word can overtake a common word's leaders."""
        scores: dict[str, int] = defaultdict(int)
        for word in rare:
            for name, weight in self._index[word].items():
                scores[name] += weight

        if common is not None:
            for name in scores:
                scores[name] += self._index[common].get(name, 0)
            for score, name in self._best[common][:limit]:
                scores.setdefault(name, -score)

        return nsmallest(limit, scores, key=lambda name: (-scores[name], name))

    def discover(self, query: Query, limit: Limit = DEFAULT_LIMIT) -> list[ToolSchema]:
        """Resolve ranked names to their MCP schemas."""
        return [self._schemas[name] for name in self.search(query, limit)]

    def describe(self, name: ToolName) -> dict[str, Any]:
        """Look up one exact function name inside Monty."""
        if name not in self._schemas:
            raise ValueError("Unknown function. Use codemode.search() to find a name.")
        return self._schemas[name].model_dump(mode="json")
