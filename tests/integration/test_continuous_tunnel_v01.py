"""Integration tests for CIRCUIT Continuous Bidirectional Tunnel V0.1 on SurrealDB."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from ecb.config import Settings
from ecb.domain.enums import Role
from ecb.domain.exceptions import AuthorizationError, ConflictError, DomainError, NotFoundError
from ecb.domain.models import ProjectCreate, utc_now
from ecb.security.context import CallerContext
from ecb.services.container import build_container
from ecb.tunnel.models import (
    AcknowledgeInput,
    CreateSessionInput,
    DeliveryStatus,
    SendMessageInput,
    SessionStatus,
)

pytestmark = [pytest.mark.surrealdb]


def _make_agent(client_id: str, project_id: str) -> CallerContext:
    return CallerContext(
        client_id=client_id,
        origin="http" if "web" in client_id else "stdio",
        roles=frozenset({Role.AGENT}),
        allowed_project_ids=frozenset({project_id}),
        is_admin=False,
    )


def test_session_lifecycle_heartbeat_timeout_and_recovery(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    cfg = surreal_settings.model_copy(update={"tunnel_heartbeat_timeout_seconds": 5})
    svc = build_container(cfg)
    try:
        p = svc.projects.register(admin_caller, ProjectCreate(slug="tun-sess", name="Tunnel Sess"))
        ide = _make_agent("antigravity-local", p.id)

        sess = svc.tunnel.create_session(
            ide, CreateSessionInput(project_id=p.id, client_type="ide", transport="stdio")
        )
        assert sess.session_status == SessionStatus.ACTIVE
        assert svc.tunnel.get_session(ide, sess.session_id).session_id == sess.session_id
        assert len(svc.tunnel.list_sessions(ide, p.id)) == 1

        # Simulate missed heartbeat past timeout -> DISCONNECTED
        stale = sess.model_copy(update={"last_seen": utc_now() - timedelta(seconds=10)})
        svc.tunnel._save_session(stale)
        checked = svc.tunnel.get_session(ide, sess.session_id)
        assert checked.session_status == SessionStatus.DISCONNECTED

        # Heartbeat restores ACTIVE
        hb = svc.tunnel.heartbeat(ide, sess.session_id)
        assert hb.session_status == SessionStatus.ACTIVE

        # Explicit close blocks subsequent send/heartbeat/resume
        closed = svc.tunnel.close_session(ide, sess.session_id, reason="done")
        assert closed.session_status == SessionStatus.CLOSED
        with pytest.raises(ConflictError):
            svc.tunnel.heartbeat(ide, sess.session_id)
        with pytest.raises(ConflictError):
            svc.tunnel.resume_session(ide, sess.session_id)
    finally:
        svc.close()


def test_two_client_ten_alternating_messages_ordering_idempotency_and_offline_recovery(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    svc = build_container(surreal_settings)
    try:
        p = svc.projects.register(admin_caller, ProjectCreate(slug="tun-chat", name="Tunnel Chat"))
        web = _make_agent("chatgpt-web", p.id)
        ide = _make_agent("antigravity-local", p.id)
        s_web = svc.tunnel.create_session(
            web, CreateSessionInput(project_id=p.id, client_type="web", transport="streamable-http")
        )
        s_ide = svc.tunnel.create_session(
            ide, CreateSessionInput(project_id=p.id, client_type="ide", transport="stdio")
        )

        # 10 alternating messages (5 web->ide, 5 ide->web)
        seqs: list[int] = []
        sent_ids: list[str] = []
        for i in range(10):
            sender, s_obj, recipient, r_obj = (
                (web, s_web, ide, s_ide) if i % 2 == 0 else (ide, s_ide, web, s_web)
            )
            res = svc.tunnel.message_send(
                sender,
                SendMessageInput(
                    project_id=p.id,
                    session_id=s_obj.session_id,
                    recipient_id=recipient.client_id,
                    payload={"turn": i + 1, "text": f"hello-{i + 1}"},
                    idempotency_key=f"turn-{i + 1}",
                ),
            )
            assert res["duplicate"] is False
            msg = res["message"]
            seqs.append(msg["sequence_number"])
            sent_ids.append(msg["message_id"])

            # Producer duplicate detection via idempotency_key
            dup = svc.tunnel.message_send(
                sender,
                SendMessageInput(
                    project_id=p.id,
                    session_id=s_obj.session_id,
                    recipient_id=recipient.client_id,
                    payload={"turn": i + 1, "text": f"hello-{i + 1}"},
                    idempotency_key=f"turn-{i + 1}",
                ),
            )
            assert dup["duplicate"] is True
            assert dup["message"]["message_id"] == msg["message_id"]

            # Recipient receives and acknowledges
            batch = svc.tunnel.message_receive(recipient, project_id=p.id)
            assert batch["count"] == 1
            got = batch["messages"][0]
            assert got["message_id"] == msg["message_id"]
            assert got["delivery_status"] == DeliveryStatus.DELIVERED.value

            # Consumer-side duplicate suppression when already seen
            sup = svc.tunnel.message_receive(
                recipient,
                project_id=p.id,
                include_delivered=True,
                seen_message_ids=[msg["message_id"]],
            )
            assert sup["count"] == 0
            assert sup["suppressed_duplicates"] == 1

            # Idempotent ACK
            ack1 = svc.tunnel.message_acknowledge(
                recipient,
                AcknowledgeInput(message_id=got["message_id"], session_id=r_obj.session_id),
            )
            ack2 = svc.tunnel.message_acknowledge(
                recipient,
                AcknowledgeInput(message_id=got["message_id"], session_id=r_obj.session_id),
            )
            assert ack1["duplicate"] is False
            assert ack2["duplicate"] is True
            assert ack1["ack"]["ack_id"] == ack2["ack"]["ack_id"]

            st = svc.tunnel.message_status(sender, msg["message_id"])
            assert st["message"]["delivery_status"] == DeliveryStatus.ACKNOWLEDGED.value
            assert len(st["acknowledgements"]) == 1
            assert len(st["attempts"]) >= 1

        assert seqs == list(range(1, 11))

        # Offline buffering + disconnect + reconnect/resume
        stale_ide = svc.tunnel.get_session(ide, s_ide.session_id).model_copy(
            update={"last_seen": utc_now() - timedelta(minutes=10)}
        )
        svc.tunnel._save_session(stale_ide)
        offline_msg = svc.tunnel.message_send(
            web,
            SendMessageInput(
                project_id=p.id,
                session_id=s_web.session_id,
                recipient_id=ide.client_id,
                payload={"text": "while-offline"},
                idempotency_key="offline-1",
            ),
        )["message"]
        recovered = svc.tunnel.resume_session(ide, s_ide.session_id)
        assert recovered["session"]["session_status"] == SessionStatus.ACTIVE.value
        assert [m["message_id"] for m in recovered["messages"]] == [offline_msg["message_id"]]

        # After resume_session marks pending msg DELIVERED:
        # - message_receive(include_delivered=False) returns count=0
        # - message_receive(include_delivered=True) returns unacknowledged DELIVERED msg
        after_resume_default = svc.tunnel.message_receive(ide, project_id=p.id)
        assert after_resume_default["count"] == 0
        after_resume_incl = svc.tunnel.message_receive(
            ide, project_id=p.id, include_delivered=True
        )
        assert [m["message_id"] for m in after_resume_incl["messages"]] == [
            offline_msg["message_id"]
        ]

        # Server restart persistence: close container and open a fresh ServiceContainer
        svc.close()
        svc2 = build_container(surreal_settings)
        try:
            persisted = svc2.tunnel.message_status(ide, offline_msg["message_id"])
            assert persisted["message"]["sequence_number"] == 11
            assert persisted["message"]["payload"]["text"] == "while-offline"
            resumed_again = svc2.tunnel.message_resume(
                ide, project_id=p.id, session_id=s_ide.session_id
            )
            assert [m["message_id"] for m in resumed_again["messages"]] == [
                offline_msg["message_id"]
            ]
            # Once acknowledged, even include_delivered=True must NOT re-deliver it
            svc2.tunnel.message_acknowledge(
                ide,
                AcknowledgeInput(message_id=offline_msg["message_id"], session_id=s_ide.session_id),
            )
            after_ack = svc2.tunnel.message_receive(
                ide, project_id=p.id, include_delivered=True
            )
            assert after_ack["count"] == 0
        finally:
            svc2.close()
    finally:
        svc.close()


def test_concurrent_producers_retry_expiry_backpressure_and_isolation(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    cfg = surreal_settings.model_copy(
        update={
            "tunnel_max_retries": 2,
            "tunnel_max_payload_bytes": 512,
            "tunnel_max_queue_depth": 25,
        }
    )
    svc = build_container(cfg)
    try:
        p1 = svc.projects.register(admin_caller, ProjectCreate(slug="tun-p1", name="Tunnel P1"))
        p2 = svc.projects.register(admin_caller, ProjectCreate(slug="tun-p2", name="Tunnel P2"))
        a1 = _make_agent("agent-a", p1.id)
        b1 = _make_agent("agent-b", p1.id)
        other_proj = _make_agent("agent-c", p2.id)
        reader = CallerContext(
            client_id="readonly",
            origin="http",
            roles=frozenset({Role.READER}),
            allowed_project_ids=frozenset({p1.id}),
        )

        s1 = svc.tunnel.create_session(a1, CreateSessionInput(project_id=p1.id))

        # Project isolation & READER denial & ownership checks
        with pytest.raises(AuthorizationError):
            svc.tunnel.create_session(reader, CreateSessionInput(project_id=p1.id))
        with pytest.raises(AuthorizationError):
            svc.tunnel.get_session(other_proj, s1.session_id)
        with pytest.raises(AuthorizationError):
            svc.tunnel.close_session(b1, s1.session_id)

        # Payload size validation
        with pytest.raises(DomainError) as exc_info:
            svc.tunnel.message_send(
                a1,
                SendMessageInput(
                    project_id=p1.id,
                    session_id=s1.session_id,
                    recipient_id="agent-b",
                    payload={"big": "x" * 1024},
                ),
            )
        assert exc_info.value.code == "PAYLOAD_TOO_LARGE"

        # 12 concurrent producers -> unique strictly contiguous sequences
        def _send_one(idx: int) -> int:
            r = svc.tunnel.message_send(
                a1,
                SendMessageInput(
                    project_id=p1.id,
                    session_id=s1.session_id,
                    recipient_id="agent-b",
                    payload={"idx": idx},
                    idempotency_key=f"conc-{idx}",
                ),
            )
            return int(r["message"]["sequence_number"])

        with ThreadPoolExecutor(max_workers=6) as pool:
            conc_seqs = sorted(pool.map(_send_one, range(12)))
        assert conc_seqs == list(range(1, 13))

        # Wrong recipient cannot ACK
        first_msg = svc.tunnel.message_receive(b1, project_id=p1.id, limit=1)["messages"][0]
        with pytest.raises(AuthorizationError):
            svc.tunnel.message_acknowledge(a1, AcknowledgeInput(message_id=first_msg["message_id"]))

        # Retry lifecycle: RETRYING -> FAILED after max_retries=2
        m_retry = svc.tunnel.schedule_retry(b1, first_msg["message_id"], error="temp")
        assert m_retry.delivery_status == DeliveryStatus.RETRYING
        m_fail = svc.tunnel.schedule_retry(b1, first_msg["message_id"], error="permanent")
        assert m_fail.delivery_status == DeliveryStatus.FAILED

        # Expiry + cleanup
        exp_msg = svc.tunnel.message_send(
            a1,
            SendMessageInput(
                project_id=p1.id,
                session_id=s1.session_id,
                recipient_id="agent-b",
                payload={"temp": True},
                ttl_seconds=10,
            ),
        )["message"]
        svc.surreal_db.query_checked(
            "UPDATE type::thing('tunnel_messages', $mid) SET expires_at = $old;",
            {"mid": exp_msg["message_id"], "old": "2020-01-01T00:00:00.000000Z"},
        )
        met = svc.tunnel.metrics(a1, p1.id)
        assert met["messages_by_status"].get("EXPIRED", 0) >= 1
        purged = svc.tunnel.cleanup_expired(admin_caller, p1.id)
        assert purged["deleted_expired_messages"] >= 1
    finally:
        svc.close()


def test_message_wait_instant_wakeup_and_rest_sse_endpoints(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    svc = build_container(surreal_settings)
    try:
        p = svc.projects.register(admin_caller, ProjectCreate(slug="tun-wait", name="Tunnel Wait"))
        _, web_key = svc.auth.issue_credential(
            admin_caller, client_id="web-w", label="Web Wait", is_admin=False
        )
        _, ide_key = svc.auth.issue_credential(
            admin_caller, client_id="ide-w", label="IDE Wait", is_admin=False
        )
        svc.auth.grant_membership(admin_caller, project_id=p.id, client_id="web-w", role=Role.AGENT)
        svc.auth.grant_membership(admin_caller, project_id=p.id, client_id="ide-w", role=Role.AGENT)
        web = _make_agent("web-w", p.id)
        ide = _make_agent("ide-w", p.id)
        s_web = svc.tunnel.create_session(web, CreateSessionInput(project_id=p.id))

        # Bounded timeout returns timed_out=True promptly
        t0 = time.monotonic()
        empty = svc.tunnel.message_wait(ide, project_id=p.id, timeout_seconds=0.3)
        assert empty["timed_out"] is True
        assert time.monotonic() - t0 < 2.0

        # Wakeup fires immediately when another thread sends a message
        def _delayed_send() -> None:
            time.sleep(0.15)
            svc.tunnel.message_send(
                web,
                SendMessageInput(
                    project_id=p.id,
                    session_id=s_web.session_id,
                    recipient_id="ide-w",
                    payload={"ping": "pong"},
                ),
            )

        th = threading.Thread(target=_delayed_send)
        th.start()
        got = svc.tunnel.message_wait(ide, project_id=p.id, timeout_seconds=5.0)
        th.join(timeout=5.0)
        assert got["timed_out"] is False
        assert got["messages"][0]["payload"] == {"ping": "pong"}

        # REST + SSE streaming endpoint smoke test
        app = create_app(
            surreal_settings,
            container=svc,
            mount_mcp=True,
            allowed_hosts=["127.0.0.1", "testserver"],
        )
        with TestClient(app) as client:
            h_web = {"Authorization": f"Bearer {web_key}"}
            h_ide = {"Authorization": f"Bearer {ide_key}"}
            r_send = client.post(
                f"/api/v1/projects/{p.id}/tunnel/messages",
                headers=h_web,
                json={
                    "project_id": p.id,
                    "session_id": s_web.session_id,
                    "recipient_id": "ide-w",
                    "payload": {"via": "sse"},
                },
            )
            assert r_send.status_code == 201
            with client.stream(
                "GET",
                f"/api/v1/projects/{p.id}/tunnel/stream?max_events=1&heartbeat_seconds=1",
                headers=h_ide,
            ) as stream:
                assert stream.status_code == 200
                body = "".join(stream.iter_text())
            assert "event: message" in body
            data_line = next(ln for ln in body.splitlines() if ln.startswith("data: "))
            assert json.loads(data_line[6:])["payload"] == {"via": "sse"}

            # Regression: max_events=2 with 3 queued msgs caps cleanly & resumes via Last-Event-ID
            seqs_sse: list[int] = []
            for idx in range(3):
                r_s = client.post(
                    f"/api/v1/projects/{p.id}/tunnel/messages",
                    headers=h_web,
                    json={
                        "project_id": p.id,
                        "session_id": s_web.session_id,
                        "recipient_id": "ide-w",
                        "payload": {"batch": idx},
                    },
                )
                assert r_s.status_code == 201
            with client.stream(
                "GET",
                f"/api/v1/projects/{p.id}/tunnel/stream?max_events=2&heartbeat_seconds=1",
                headers=h_ide,
            ) as s1:
                for line in s1.iter_lines():
                    if line.startswith("data: ") and '"message_id"' in line:
                        seqs_sse.append(int(json.loads(line[6:])["sequence_number"]))
            assert len(seqs_sse) == 2
            with client.stream(
                "GET",
                f"/api/v1/projects/{p.id}/tunnel/stream?max_events=1&heartbeat_seconds=1",
                headers={**h_ide, "Last-Event-ID": str(seqs_sse[-1])},
            ) as s2:
                for line in s2.iter_lines():
                    if line.startswith("data: ") and '"message_id"' in line:
                        seqs_sse.append(int(json.loads(line[6:])["sequence_number"]))
            assert len(seqs_sse) == 3 and seqs_sse == sorted(seqs_sse)
    finally:
        svc.close()


def test_one_hash_pair_and_join_conversation(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    svc = build_container(surreal_settings)
    try:
        p = svc.projects.register(admin_caller, ProjectCreate(slug="pair-p", name="Pair Project"))
        p2 = svc.projects.register(admin_caller, ProjectCreate(slug="pair-p2", name="Other"))
        web = _make_agent("chatgpt-web", p.id)
        ide = _make_agent("antigravity-local", p.id)
        intruder = _make_agent("intruder-ide", p2.id)

        paired = svc.tunnel.pair_conversation(
            web, project_id=p.id, conversation_title="Build Circuit Feature"
        )
        pair_code = paired["pair_code"]
        assert pair_code.startswith("cir_")
        assert paired["paste_prompt"] == f"CIRCUIT join {pair_code}"
        assert paired["pair_ttl_seconds"] == 300

        # Raw pair_code must NOT be stored plaintext in SurrealDB
        raw_sess = svc.tunnel.get_session(web, paired["session_id"])
        assert raw_sess.pair_hash is not None and raw_sess.pair_hash != pair_code

        # Unauthorized project caller cannot join
        with pytest.raises(AuthorizationError):
            svc.tunnel.join_conversation(intruder, pair_code=pair_code)

        # Wrong hash rejected
        with pytest.raises(DomainError):
            svc.tunnel.join_conversation(ide, pair_code="cir_00000000000000000000")

        # Web sends a message before IDE joins
        first_msg = svc.tunnel.message_send(
            web,
            SendMessageInput(
                project_id=p.id,
                session_id=paired["session_id"],
                recipient_id="antigravity-local",
                payload={"text": "First message before join"},
            ),
        )["message"]

        # IDE joins using ONLY the single pair_code (no project_id, no session_id!)
        joined = svc.tunnel.join_conversation(ide, pair_code=f'  "{pair_code}"  ')
        assert joined["connected"] is True
        assert joined["project_id"] == p.id
        assert joined["peer_client_id"] == "chatgpt-web"
        assert joined["peer_session_id"] == paired["session_id"]
        assert joined["conversation_title"] == "Build Circuit Feature"
        assert [m["message_id"] for m in joined["pending_messages"]] == [first_msg["message_id"]]

        # Used pair_hash and pair_expires_at must be scrubbed on BOTH sessions upon join
        # while peer_session_id remains set to block duplicate pairing.
        peer_after_join = svc.tunnel.get_session(web, paired["session_id"])
        local_after_join = svc.tunnel.get_session(ide, joined["session_id"])
        assert peer_after_join.pair_hash is None
        assert peer_after_join.pair_expires_at is None
        assert local_after_join.pair_hash is None
        assert local_after_join.pair_expires_at is None
        assert peer_after_join.peer_session_id == joined["session_id"]
        assert local_after_join.peer_session_id == paired["session_id"]

        # Web automatically receives peer_joined system notification
        web_inbox = svc.tunnel.message_receive(web, project_id=p.id)
        assert web_inbox["count"] == 1
        assert web_inbox["messages"][0]["payload"]["event"] == "peer_joined"
        assert web_inbox["messages"][0]["payload"]["peer_client_id"] == "antigravity-local"

        # Already-connected peers MUST reject re-pairing or joining another hash
        with pytest.raises(ConflictError):
            svc.tunnel.pair_conversation(web, project_id=p.id, conversation_title="Dup")
        with pytest.raises(ConflictError):
            svc.tunnel.pair_conversation(ide, project_id=p.id, conversation_title="Dup IDE")
        with pytest.raises(NotFoundError):
            svc.tunnel.join_conversation(ide, pair_code=pair_code)
        other_web = _make_agent("claude-web", p.id)
        fresh_pair = svc.tunnel.pair_conversation(other_web, project_id=p.id)
        with pytest.raises(ConflictError):
            svc.tunnel.join_conversation(ide, pair_code=fresh_pair["pair_code"])

        # Even if heartbeat times out (DISCONNECTED), re-pairing MUST still be rejected!
        stale_web = svc.tunnel.get_session(web, paired["session_id"]).model_copy(
            update={"last_seen": utc_now() - timedelta(minutes=10)}
        )
        svc.tunnel._save_session(stale_web)
        assert svc.tunnel.get_session(web, paired["session_id"]).session_status == (
            SessionStatus.DISCONNECTED
        )
        with pytest.raises(ConflictError):
            svc.tunnel.pair_conversation(web, project_id=p.id, conversation_title="Dup Stale")

        # Disconnect closes BOTH linked sessions & permanently deletes pair_hash
        disc = svc.tunnel.disconnect_conversation(ide)
        assert disc["disconnected"] is True
        assert disc["hash_deleted"] is True
        assert set(disc["closed_sessions"]) == {paired["session_id"], joined["session_id"]}
        assert svc.tunnel.get_session(web, paired["session_id"]).pair_hash is None
        assert svc.tunnel.get_session(ide, joined["session_id"]).pair_hash is None
        with pytest.raises(DomainError):
            svc.tunnel.join_conversation(ide, pair_code=pair_code)
        disc_inbox = svc.tunnel.message_receive(web, project_id=p.id)
        assert any(
            m["payload"].get("event") == "peer_disconnected" for m in disc_inbox["messages"]
        )

        # Verify 5-minute TTL expiry scrubs hash from SurrealDB
        svc.tunnel.close_session(other_web, fresh_pair["session_id"])
        exp_pair = svc.tunnel.pair_conversation(web, project_id=p.id, conversation_title="Exp")
        exp_sess = svc.tunnel.get_session(web, exp_pair["session_id"])
        svc.tunnel._save_session(
            exp_sess.model_copy(update={"pair_expires_at": utc_now() - timedelta(seconds=1)})
        )
        with pytest.raises(ConflictError):
            svc.tunnel.join_conversation(ide, pair_code=exp_pair["pair_code"])
        assert svc.tunnel.get_session(web, exp_pair["session_id"]).pair_hash is None
        svc.tunnel.close_session(web, exp_pair["session_id"])

        # Reverse direction: IDE generates hash -> Web agent verifies & joins identically!
        ide_paired = svc.tunnel.pair_conversation(
            ide,
            project_id=p.id,
            conversation_title="IDE-Initiated Session",
            client_type="ide",
            transport="stdio",
        )
        assert "web agent" in ide_paired["next_step"]
        web_joined = svc.tunnel.join_conversation(
            web,
            pair_code=ide_paired["pair_code"],
            client_type="web",
            transport="streamable-http",
        )
        assert web_joined["connected"] is True
        assert web_joined["peer_client_id"] == "antigravity-local"
        assert web_joined["peer_session_id"] == ide_paired["session_id"]
        ide_inbox = svc.tunnel.message_receive(ide, project_id=p.id)
        assert any(
            m["payload"].get("event") == "peer_joined"
            and m["payload"].get("peer_client_id") == "chatgpt-web"
            for m in ide_inbox["messages"]
        )
    finally:
        svc.close()


def test_cross_project_route_mismatch_returns_404(
    surreal_settings: Settings, admin_caller: CallerContext
) -> None:
    """All 6 session/message handlers must reject mismatched URL project_id with 404."""
    svc = build_container(surreal_settings)
    try:
        p_a = svc.projects.register(admin_caller, ProjectCreate(slug="tun-iso-a", name="Iso A"))
        p_b = svc.projects.register(admin_caller, ProjectCreate(slug="tun-iso-b", name="Iso B"))
        _, multi_key = svc.auth.issue_credential(
            admin_caller, client_id="multi-agent", label="Multi Project", is_admin=False
        )
        svc.auth.grant_membership(
            admin_caller, project_id=p_a.id, client_id="multi-agent", role=Role.AGENT
        )
        svc.auth.grant_membership(
            admin_caller, project_id=p_b.id, client_id="multi-agent", role=Role.AGENT
        )
        multi = CallerContext(
            client_id="multi-agent",
            origin="http",
            roles=frozenset({Role.AGENT}),
            allowed_project_ids=frozenset({p_a.id, p_b.id}),
            is_admin=False,
        )
        sess_b = svc.tunnel.create_session(multi, CreateSessionInput(project_id=p_b.id))
        msg_b = svc.tunnel.message_send(
            multi,
            SendMessageInput(
                project_id=p_b.id,
                session_id=sess_b.session_id,
                recipient_id="multi-agent",
                payload={"secret_in": "project_b"},
            ),
        )["message"]

        app = create_app(
            surreal_settings,
            container=svc,
            mount_mcp=False,
            allowed_hosts=["127.0.0.1", "testserver"],
        )
        headers = {"Authorization": f"Bearer {multi_key}"}
        with TestClient(app) as client:
            for method, path, body in (
                ("GET", f"/api/v1/projects/{p_a.id}/tunnel/sessions/{sess_b.session_id}", None),
                (
                    "POST",
                    f"/api/v1/projects/{p_a.id}/tunnel/sessions/{sess_b.session_id}/heartbeat",
                    {},
                ),
                (
                    "POST",
                    f"/api/v1/projects/{p_a.id}/tunnel/sessions/{sess_b.session_id}/resume",
                    None,
                ),
                (
                    "POST",
                    f"/api/v1/projects/{p_a.id}/tunnel/sessions/{sess_b.session_id}/close",
                    {"reason": "cross_project_attack"},
                ),
                ("GET", f"/api/v1/projects/{p_a.id}/tunnel/messages/{msg_b['message_id']}", None),
                (
                    "POST",
                    f"/api/v1/projects/{p_a.id}/tunnel/messages/{msg_b['message_id']}/ack",
                    None,
                ),
            ):
                resp = (
                    client.get(path, headers=headers)
                    if method == "GET"
                    else client.post(path, headers=headers, json=body)
                )
                assert resp.status_code == 404, f"{method} {path} returned {resp.status_code}"
                assert "secret_in" not in resp.text
                assert p_b.id not in resp.text

        # Confirm Project B records were NOT mutated by mismatched path requests
        assert svc.tunnel.get_session(multi, sess_b.session_id).session_status == (
            SessionStatus.ACTIVE
        )
        assert svc.tunnel.message_status(multi, msg_b["message_id"])["message"][
            "delivery_status"
        ] == DeliveryStatus.QUEUED.value
    finally:
        svc.close()
