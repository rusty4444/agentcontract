"""Regression tests for the hard-limit, path and GUI host fixes."""

from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from agentcontract.core import ActionContext, Contract, GateDecision, gate
from agentcontract.gui import AgentContractGUIHandler, _host_is_local


def _approval_contract() -> Contract:
    return Contract(
        agent_id="t",
        require_approval=["shell"],
        deny_paths=["/etc/"],
        allow_network=False,
        max_cost_per_action_cents=10,
    )


@pytest.mark.parametrize(
    "ctx",
    [
        ActionContext(tool_name="shell", paths_touched=["/etc/shadow"]),
        ActionContext(tool_name="shell", requires_network=True),
        ActionContext(tool_name="shell", estimated_cost_cents=999),
    ],
)
def test_approval_listing_does_not_override_hard_limits(ctx: ActionContext) -> None:
    result = gate(_approval_contract(), ctx)
    assert result.decision == GateDecision.BLOCK
    assert result.violations


def test_approval_still_required_when_nothing_else_is_wrong() -> None:
    result = gate(_approval_contract(), ActionContext(tool_name="shell"))
    assert result.decision == GateDecision.REQUIRE_APPROVAL


@pytest.mark.parametrize(
    "path",
    ["/tmp/../etc/shadow", "/tmp/./../etc/shadow", "//etc/shadow", "/tmp/a/../../etc/passwd"],
)
def test_dot_segments_cannot_escape_path_rules(path: str) -> None:
    contract = Contract(agent_id="t", allow_paths=["/tmp/"], deny_paths=["/etc/"])
    result = gate(contract, ActionContext(tool_name="read", paths_touched=[path]))
    assert result.decision == GateDecision.BLOCK
    assert {v.field for v in result.violations} == {"deny_paths", "allow_paths"}


def test_plain_allowed_paths_still_pass() -> None:
    contract = Contract(agent_id="t", allow_paths=["/tmp/", "/data/*.csv"], deny_paths=["/etc/"])
    for path in ["/tmp/x", "/tmp/sub/../y", "/data/a.csv"]:
        assert (
            gate(contract, ActionContext(tool_name="r", paths_touched=[path])).decision
            == GateDecision.ALLOW
        )


def test_block_and_allow_results_name_the_tool() -> None:
    contract = Contract(agent_id="t", deny_tools=["rm"])
    assert gate(contract, ActionContext(tool_name="rm")).metadata["tool"] == "rm"
    assert gate(contract, ActionContext(tool_name="ls")).metadata["tool"] == "ls"


@pytest.mark.parametrize(
    ("host", "bound", "expected"),
    [
        ("127.0.0.1:8765", "127.0.0.1", True),
        ("localhost:8765", "127.0.0.1", True),
        ("[::1]:8765", "::1", True),
        ("192.168.1.5:8765", "192.168.1.5", True),
        ("evil.example:8765", "127.0.0.1", False),
        ("evil.example:8765", "0.0.0.0", False),
        ("", "127.0.0.1", False),
    ],
)
def test_host_is_local(host: str, bound: str, expected: bool) -> None:
    assert _host_is_local(host, bound) is expected


def test_gui_rejects_dns_rebinding_post() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), AgentContractGUIHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_port
        body = json.dumps({"contract": {"agent_id": "x"}})

        def post(host: str) -> int:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/api/validate",
                body=body,
                headers={
                    "Host": host,
                    "Origin": f"http://{host}",
                    "Content-Type": "application/json",
                },
            )
            status = conn.getresponse().status
            conn.close()
            return status

        assert post(f"evil.example:{port}") == 403
        assert post(f"127.0.0.1:{port}") == 200
    finally:
        server.shutdown()
        server.server_close()
