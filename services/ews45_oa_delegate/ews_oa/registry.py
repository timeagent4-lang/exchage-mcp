"""The upstream 28-tool vocabulary, wrapped in one strict OA input contract."""

from copy import deepcopy

from ewsmcp.tools import calendar_people, mail_read, tasks, writes

DESCRIPTIONS = {
    "list_folders": "List accessible well-known folders independently, plus bounded descendants. Missing folders are reported in coverage; they do not block Inbox.",
    "search_messages": "Live search in one authorized folder. Use Exchange AQS query OR structured filters, not both. Keyword only; sender filtering is page-local.",
    "get_message": "Read one scoped message with compact/full format, cleaned text and attachment inventory. Stale IDs require a new search.",
    "get_thread": "Aggregate a scoped message/conversation across authorized Inbox and Sent. Return coverage and pagination; an inaccessible folder makes results partial.",
    "get_attachment": "Read attachment metadata or bounded text; save exports only under this mailbox data directory with unique names. Maximum 5 MiB and 20000 text characters. Saved paths are server-local, not public downloads.",
    "get_mailbox_overview": "Read Inbox counts/recent unread mail and calendar independently. Inaccessible calendar is unavailable, not an empty calendar.",
    "list_events": "List calendar occurrences in a bounded time window with pagination.",
    "get_event": "Read one scoped calendar event, organizer, attendees, response and recurrence metadata.",
    "check_availability": "Query directory free/busy and suggest shared slots. Any unavailable or NoData attendee prevents claiming a mutually free slot.",
    "find_people": "Search the organization directory (GAL) and/or the OA mailbox Contacts folder independently. They are different sources with separate permissions and coverage.",
    "get_contact": "Read a scoped Contacts item, or resolve an exact unique email in the organization directory.",
    "get_oof_settings": "Read this OA mailbox out-of-office settings; folder delegation may not authorize this mailbox-level operation.",
    "get_server_status": "Return only this mailbox adapter counters, effective safety settings and mirror coverage; no credentials or other mailbox statistics.",
    "list_tasks": "Read scoped Exchange tasks live, incomplete by default; use returned IDs for update_task.",
    "update_task": "Update a scoped task completion/due date using checked change key. No fields means no write.",
    "waiting_on": "Opt-in local mirror follow-up heuristic, not proof of no reply. Requires current online Inbox/Sent permissions and complete recent bounded mirror coverage.",
    "create_draft": "Create a new draft or native EWS reply/reply_all/forward draft without sending. Reply-To takes precedence over From; explicit reply recipients are honored. Use an original message ID, not a consumed draft ID.",
    "update_draft": "Update only supplied draft fields; empty values clear supported fields. Checked change key protects against concurrent editing.",
    "delete_draft": "Move one draft to DeletedItems. Requires DeletedItems access. Never permanently deletes or falls back to HardDelete.",
    "update_messages": "Update read status/categories of ordinary mail only; meeting request/cancellation objects are rejected per item.",
    "move_messages": "Move ordinary mail within this OA mailbox. Use the returned NEW ID after moving; the old ID is not automatically rebound.",
    "create_event": "Create an event, returning its real ID. Invitations are off by default; send_invitations=true emails attendees and requires the send switch.",
    "update_event": "Update an organizer-owned single event or explicit occurrence; recurring masters rejected. notify_attendees=false is silent. Empty location clears it.",
    "send_draft": "Send one existing employee draft and save a copy in the employee Sent folder. The source draft ID is consumed, not a sent/received ID. No automatic resend; idempotency_key persists across restarts.",
    "respond_to_event": "Accept, decline or tentatively respond as an attendee. Sends a response; organizer-owned and recurring-master objects are rejected.",
    "cancel_event": "Cancel an organizer-owned event with native EWS cancellation, sending notices to attendees. No generic item delete. Recurring masters are rejected.",
    "delete_messages": "Move ordinary mail to DeletedItems only. Soft/permanent deletion is prohibited. Batch outcomes identify failed or uncertain items; no automatic retries.",
    "set_oof": "Set employee out-of-office settings. Omitting external_reply disables external replies; supplying nonempty external_reply enables audience All, shown in preview. Internal text is never copied outward by default.",
}


def specs():
    return {
        s.name: s for s in [*mail_read.TOOLS, *calendar_people.TOOLS, *tasks.TOOLS, *writes.TOOLS]
    }


def public_tools():
    result = []
    for spec in specs().values():
        params = deepcopy(spec.input_schema)
        params["additionalProperties"] = False
        for key, field in params["properties"].items():
            if field.get("type") == "string":
                field["maxLength"] = min(
                    field.get("maxLength", 65536),
                    65536
                    if key in ("body", "message", "internal_reply", "external_reply")
                    else 4096,
                )
            if field.get("type") == "array":
                field["maxItems"] = min(field.get("maxItems", 100), 100)
                if field.get("items", {}).get("type") == "string":
                    field["items"]["maxLength"] = 4096
            if key == "offset":
                field["maximum"] = 10000
            if key in (
                "id",
                "ids",
                "message_id",
                "event_id",
                "draft_id",
                "reply_to",
                "folder",
                "to_folder",
                "parent",
            ):
                field["description"] = (
                    "Use the exact mailbox-scoped ID returned by this service, a raw EWS ID, or a supported well-known folder alias. Cross-mailbox/unscoped short aliases are rejected."
                )
            if key == "fresh":
                field["description"] = (
                    "Accepted for compatibility; this adapter performs live scoped reads for this tool."
                )
        business_required = params.get("required", [])
        params["required"] = ["lanid", "name"]
        params["properties"].update(
            {
                "lanid": {"type": "string", "minLength": 1, "maxLength": 128},
                "name": {"type": "string", "minLength": 1, "maxLength": 128},
            }
        )
        description = (
            DESCRIPTIONS[spec.name]
            + " OA verification is required on every call; mailbox comes only from OA."
        )
        if spec.side_effect_class != "read":
            params["properties"].update(
                {
                    "confirm_token": {
                        "type": "string",
                        "maxLength": 2048,
                        "description": "Return the preview token unchanged to execute the identical operation.",
                    },
                    "operation_id": {
                        "type": "string",
                        "maxLength": 128,
                        "description": "With identity only: query a receipt without repeating any write.",
                    },
                }
            )
            params["anyOf"] = [{"required": business_required}, {"required": ["operation_id"]}]
            description += " ALL writes require preview then identical arguments with operation_id and confirm_token. Query operation_id after an uncertain response; never blindly retry."
        else:
            params["required"] += business_required
        if spec.name == "delete_messages":
            params["properties"]["disposition"]["enum"] = ["trash"]
        if spec.name == "search_messages":
            params["properties"]["mode"].update(
                enum=["keyword"],
                description="Only live keyword/AQS search is supported; no semantic index.",
            )
        result.append(
            {
                "name": spec.name,
                "description": description,
                "inputSchema": {
                    "type": "object",
                    "properties": {"params": params},
                    "required": ["params"],
                    "additionalProperties": False,
                },
            }
        )
    return result
