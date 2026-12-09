from novelvideo.chat.store import ChatStore


def test_attach_ui_events_uses_first_assistant_or_inserts_after_user():
    messages = [
        {"id": 1, "turn_id": "with-assistant", "role": "user",
         "created_at": "2026-01-01T00:00:00+00:00"},
        {"id": 2, "turn_id": "with-assistant", "role": "assistant",
         "created_at": "2026-01-01T00:01:00+00:00"},
        {"id": 5, "turn_id": "with-assistant", "role": "assistant",
         "created_at": "2026-01-01T00:01:30+00:00"},
        {"id": 3, "turn_id": "user-only", "role": "user",
         "created_at": "2026-01-01T00:02:00+00:00"},
        {"id": 4, "turn_id": "later", "role": "assistant",
         "created_at": "2026-01-01T00:04:00+00:00"},
    ]
    events = {
        "with-assistant": [{"type": "notice", "turn_id": "with-assistant"}],
        "user-only": [{"type": "notice", "turn_id": "user-only", "created_at": "2026-01-01T00:01:00+00:00"}],
    }

    ChatStore._attach_ui_events_to_messages(messages, events)

    assert [message["id"] for message in messages] == [1, 2, 5, 3, "ui-events:user-only", 4]
    assert {message["id"]: message["ui_events"] for message in messages
            if message.get("ui_events")} == {
        2: events["with-assistant"], "ui-events:user-only": events["user-only"],
    }


def test_attach_ui_events_inserts_synthesized_message_by_created_at():
    messages = [
        {"id": 1, "turn_id": "earlier", "role": "user",
         "created_at": "2026-01-01T00:00:00+00:00"},
        {"id": 2, "turn_id": "later", "role": "assistant",
         "created_at": "2026-01-01T00:02:00+00:00"},
    ]
    event = {"type": "notice", "turn_id": "events-only", "created_at": "2026-01-01T00:01:00+00:00"}

    ChatStore._attach_ui_events_to_messages(messages, {"events-only": [event]})

    assert [message["id"] for message in messages] == [1, "ui-events:events-only", 2]
    assert messages[1]["turn_id"] == "events-only"
    assert messages[1]["created_at"] == event["created_at"]
    assert messages[1]["ui_events"] == [event]
