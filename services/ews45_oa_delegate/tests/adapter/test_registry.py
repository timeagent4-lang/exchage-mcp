import copy

import jsonschema
import pytest

from ews_oa.registry import public_tools, specs


def test_exact_28_tools_all_require_oa():
    expected = set(
        "list_folders search_messages get_message get_thread get_attachment get_mailbox_overview "
        "list_events get_event check_availability find_people get_contact get_oof_settings get_server_status "
        "list_tasks update_task waiting_on create_draft update_draft delete_draft update_messages "
        "move_messages send_draft delete_messages create_event update_event respond_to_event cancel_event set_oof".split()
    )
    tools = public_tools()
    assert len(tools) == 28 and {t["name"] for t in tools} == expected
    for tool in tools:
        schema = tool["inputSchema"]
        assert schema["required"] == ["params"] and schema["additionalProperties"] is False
        params = schema["properties"]["params"]
        assert {"lanid", "name"} <= set(params["required"])
        assert not {"mailbox", "password", "server", "access_type"} & set(params["properties"])
        jsonschema.Draft202012Validator.check_schema(schema)


def test_schema_copies_never_mutate_source():
    before = copy.deepcopy(specs()["get_message"].input_schema)
    tools = public_tools()
    tools[0]["inputSchema"]["properties"]["params"]["properties"].clear()
    assert specs()["get_message"].input_schema == before
    assert "lanid" in public_tools()[0]["inputSchema"]["properties"]["params"]["properties"]


def test_hard_delete_rejected_and_receipt_can_be_queried():
    schema = next(t for t in public_tools() if t["name"] == "delete_messages")["inputSchema"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"params": {"lanid": "U1", "name": "甲", "ids": ["a"], "disposition": "permanent"}},
            schema,
        )
    jsonschema.validate(
        {"params": {"lanid": "U1", "name": "甲", "operation_id": "receipt"}}, schema
    )


def test_every_tool_uses_adapter_handler_and_truthful_descriptions():
    from ews_oa.dispatch import handler_for

    tools = {t["name"]: t for t in public_tools()}
    for name in tools:
        assert handler_for(None, name).__module__.startswith("ews_oa.")
        assert tools[name]["inputSchema"]["properties"]["params"]["additionalProperties"] is False
    assert "SAME id" not in tools["move_messages"]["description"]
    assert "defaults to internal_reply" not in tools["set_oof"]["description"]
    assert "no confirm needed" not in tools["create_event"]["description"]
    assert tools["search_messages"]["inputSchema"]["properties"]["params"]["properties"]["mode"][
        "enum"
    ] == ["keyword"]


def test_request_work_is_bounded():
    schema = next(t for t in public_tools() if t["name"] == "search_messages")["inputSchema"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"params": {"lanid": "U1", "name": "Test", "offset": 10001}}, schema)
