"""Negative controls for the end-to-end harness itself."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts import e2e_mcp_smoke as smoke


@pytest.mark.parametrize("error,text", [(True, "failure"), (False, "Error: missing index")])
def test_nonempty_tool_error_fails(error, text):
    session = AsyncMock()
    session.call_tool.return_value = SimpleNamespace(isError=error, content=[text])
    with pytest.raises(AssertionError):
        asyncio.run(smoke.expect_tool(session, "zurvan_search", {}))


def test_successful_write_mentioning_readonly_is_not_a_refusal():
    session = AsyncMock()
    session.call_tool.return_value = SimpleNamespace(content=["Saved note with tag readonly"])
    with pytest.raises(AssertionError):
        asyncio.run(smoke.expect_blocked_write(session))


def test_disclosed_resource_and_transport_errors_are_not_refusals():
    session = AsyncMock()
    session.read_resource.return_value = SimpleNamespace(contents=["unexpected contents"])
    with pytest.raises(AssertionError):
        asyncio.run(smoke.expect_resource_blocked(session, "zurvan://file/raw/example.md"))
    session.read_resource.side_effect = ConnectionError("disconnected")
    with pytest.raises(AssertionError):
        asyncio.run(smoke.expect_resource_blocked(session, "zurvan://file/raw/example.md"))


def test_missing_resource_fails():
    session = AsyncMock()
    session.read_resource.return_value = SimpleNamespace(contents=["Error: Resource missing"])
    with pytest.raises(AssertionError):
        asyncio.run(smoke.expect_resource(session, "zurvan://wiki/index"))
