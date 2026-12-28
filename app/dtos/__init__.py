from typing import Annotated, Any

from pydantic import BaseModel, Field, JsonValue, StringConstraints

DEFAULT_LIMIT = 5
MAX_RESULTS = 10

Query = Annotated[
    str,
    Field(
        max_length=128,
        description="Keywords or an exact function name. Omit to browse alphabetically.",
    ),
]
Limit = Annotated[
    int, Field(ge=1, le=MAX_RESULTS, description="Maximum number of schemas to return.")
]
ToolName = Annotated[str, Field(max_length=64, pattern=r"^[a-z][a-z0-9_]*$")]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
]


class ToolSchema(BaseModel, frozen=True, extra="forbid"):
    """Describe a Python function available inside the sandbox."""

    name: ToolName
    description: Description
    is_async: bool
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]


class SearchResult(BaseModel):
    """Return matching functions in relevance order."""

    tools: list[ToolSchema] = Field(max_length=MAX_RESULTS)


class ExecutionResult(BaseModel, strict=True, allow_inf_nan=False):
    """Return the last expression as a finite JSON value."""

    result: JsonValue
