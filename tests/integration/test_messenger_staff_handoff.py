"""Integration tests for Method 1 (Google Sheet) + Method 2 (Messenger staff alert, Auto-Takeover echo, slash commands)."""
from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.main import create_app
from conftest import FakeToolCallingChatModel


class _FakeGraphResp:
    def __init__(self, message_id: str = "mid.bot.1") -> None:
        self.status_code = 200
        self.text = "ok"
        self._message_id = message_id

    def json(self) -> dict[str, Any]:
        return {"message_id": self._message_id}


def test_messenger_staff_alert_commands_and_page_inbox_auto_takeover(
    make_settings,
    fake_embeddings,
    monkeypatch,
) -> None:
    sent_payloads: list[dict[str, Any]] = []
    sheet_calls: list[dict[str, Any]] = []
    mid_counter = [0]

    def _fake_post(url, params=None, json=None, headers=None, timeout=15):
        mid_counter[0] += 1
        sent_payloads.append(json or {})
        return _FakeGraphResp(message_id=f"mid.bot.{mid_counter[0]}")

    def _fake_sheet_append(settings, **kwargs):
        sheet_calls.append(kwargs)
        return True, ""

    monkeypatch.setattr("app.services.integrations.messenger.requests.post", _fake_post)
    monkeypatch.setattr("app.services.escalation_service.append_support_request_to_sheet", _fake_sheet_append)

    settings = make_settings(
        enable_messenger=True,
        page_access_token="page-tok",
        messenger_app_secret="",
        messenger_app_id="bot_app_999",
        staff_messenger_psids="staff_psid_1",
        enable_google_sheet=True,
        messenger_sync_drain_in_test=True,
    )
    app = create_app(settings=settings, embeddings=fake_embeddings, llm=FakeToolCallingChatModel())

    with TestClient(app) as client:
        # 1. /id utility returns caller's PSID directly without hitting LLM
        r_id = client.post(
            "/webhook/messenger",
            json={
                "object": "page",
                "entry": [
                    {
                        "id": "page_1",
                        "messaging": [
                            {"sender": {"id": "staff_psid_1"}, "timestamp": 1000, "message": {"mid": "m_id", "text": "/id"}}
                        ],
                    }
                ],
            },
        )
        assert r_id.status_code == 200
        assert any(
            p.get("recipient", {}).get("id") == "staff_psid_1" and "staff_psid_1" in p.get("message", {}).get("text", "")
            for p in sent_payloads
        )
        sent_payloads.clear()

        # 2. Customer requests human -> Method 1 (Google Sheet) + Method 2 (Messenger staff alert) BOTH fire,
        # while customer reply hides internal HO-... ID.
        r_cust = client.post(
            "/webhook/messenger",
            json={
                "object": "page",
                "entry": [
                    {
                        "id": "page_1",
                        "messaging": [
                            {
                                "sender": {"id": "cust_psid_77"},
                                "timestamp": 2000,
                                "message": {"mid": "m_cust_1", "text": "Cho tôi gặp nhân viên hỗ trợ"},
                            }
                        ],
                    }
                ],
            },
        )
        assert r_cust.status_code == 200
        assert len(sheet_calls) == 1
        assert "HO-" in sheet_calls[0]["content_and_summary"]

        staff_alerts = [
            p for p in sent_payloads
            if p.get("recipient", {}).get("id") == "staff_psid_1"
            and "[CẦN HỖ TRỢ]" in p.get("message", {}).get("text", "")
        ]
        assert len(staff_alerts) == 1
        cust_replies = [
            p for p in sent_payloads
            if p.get("recipient", {}).get("id") == "cust_psid_77"
            and "message" in p
        ]
        assert cust_replies and all("HO-" not in p["message"]["text"] for p in cust_replies)

        pending = app.state.handoff_service.list_handoffs("dtfood", status="pending_agent")
        assert len(pending) == 1
        ho_id = pending[0]["id"]
        sent_payloads.clear()

        # 3. Staff uses /ds, /tl (auto-accepts & sends to customer), and /dong from personal Messenger
        for idx, cmd_text in enumerate([
            "/ds",
            f"/tl {ho_id} Chào anh, em là Hải chủ shop trực tiếp hỗ trợ mình ạ.",
        ], start=1):
            res = client.post(
                "/webhook/messenger",
                json={
                    "object": "page",
                    "entry": [
                        {
                            "id": "page_1",
                            "messaging": [
                                {"sender": {"id": "staff_psid_1"}, "timestamp": 3000 + idx, "message": {"mid": f"m_st_{idx}", "text": cmd_text}}
                            ],
                        }
                    ],
                },
            )
            assert res.status_code == 200

        # /ds listed HO-... and /tl forwarded message to cust_psid_77 and switched handoff to accepted
        assert any(p.get("recipient", {}).get("id") == "staff_psid_1" and ho_id in p.get("message", {}).get("text", "") for p in sent_payloads)
        assert any(p.get("recipient", {}).get("id") == "cust_psid_77" and "Chào anh, em là Hải" in p.get("message", {}).get("text", "") for p in sent_payloads)
        ho_now = app.state.handoff_service.get_handoff("dtfood", ho_id)
        assert ho_now is not None and ho_now["status"] == "accepted"

        # Customer messages while accepted -> AI stays silent
        sent_payloads.clear()
        client.post(
            "/webhook/messenger",
            json={
                "object": "page",
                "entry": [
                    {
                        "id": "page_1",
                        "messaging": [
                            {"sender": {"id": "cust_psid_77"}, "timestamp": 4000, "message": {"mid": "m_cust_2", "text": "Giá yến bao nhiêu?"}}
                        ],
                    }
                ],
            },
        )
        assert not [p for p in sent_payloads if p.get("recipient", {}).get("id") == "cust_psid_77" and "message" in p]

        # 4. Staff closes via /dong -> AI re-enabled
        client.post(
            "/webhook/messenger",
            json={
                "object": "page",
                "entry": [
                    {
                        "id": "page_1",
                        "messaging": [
                            {"sender": {"id": "staff_psid_1"}, "timestamp": 4100, "message": {"mid": "m_st_close", "text": f"/dong {ho_id}"}}
                        ],
                    }
                ],
            },
        )
        assert app.state.handoff_service.get_handoff("dtfood", ho_id)["status"] == "closed"

        # 5. Page Inbox human echo (is_echo=True, non-bot app_id) triggers Auto-Takeover, and '/bot' echo closes it
        client.post(
            "/webhook/messenger",
            json={
                "object": "page",
                "entry": [
                    {
                        "id": "page_1",
                        "messaging": [
                            {
                                "sender": {"id": "page_1"},
                                "recipient": {"id": "cust_psid_88"},
                                "timestamp": 5000,
                                "message": {"mid": "m_human_echo_1", "is_echo": True, "text": "Chào bạn, shop hỗ trợ trực tiếp nhé"},
                            }
                        ],
                    }
                ],
            },
        )
        ho_88 = app.state.handoff_service.get_active_handoff("dtfood", "cust_psid_88", "fb:cust_psid_88")
        assert ho_88 is not None and ho_88["status"] == "accepted"

        # Bot's own echo (matching messenger_app_id) MUST NOT create handoff for cust_psid_99
        client.post(
            "/webhook/messenger",
            json={
                "object": "page",
                "entry": [
                    {
                        "id": "page_1",
                        "messaging": [
                            {
                                "sender": {"id": "page_1"},
                                "recipient": {"id": "cust_psid_99"},
                                "timestamp": 5100,
                                "message": {"mid": "m_bot_echo_1", "is_echo": True, "app_id": "bot_app_999", "text": "Bot reply"},
                            }
                        ],
                    }
                ],
            },
        )
        assert app.state.handoff_service.get_active_handoff("dtfood", "cust_psid_99", "fb:cust_psid_99") is None

        # Human staff types '/bot' in Page Inbox -> closes accepted handoff and re-enables AI
        client.post(
            "/webhook/messenger",
            json={
                "object": "page",
                "entry": [
                    {
                        "id": "page_1",
                        "messaging": [
                            {
                                "sender": {"id": "page_1"},
                                "recipient": {"id": "cust_psid_88"},
                                "timestamp": 5200,
                                "message": {"mid": "m_human_echo_2", "is_echo": True, "text": "/bot"},
                            }
                        ],
                    }
                ],
            },
        )
        assert app.state.handoff_service.get_active_handoff("dtfood", "cust_psid_88", "fb:cust_psid_88") is None
