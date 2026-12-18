from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.rag_service import VECTOR_INDEX_FILENAME


TEAM_A_BEARER = {"Authorization": "Bearer key-dtfood"}
TEAM_A_XKEY = {"X-API-Key": "key-dtfood"}
TEAM_B_BEARER = {"Authorization": "Bearer key-team-b"}


def test_knowledge_auth_checks(client: TestClient) -> None:
    assert client.get("/v1/knowledge").status_code == 401
    assert client.post("/v1/knowledge", json={"title": "t", "content": "c"}).status_code == 401

    assert client.get("/v1/knowledge", headers={"Authorization": "Bearer wrong-key"}).status_code == 403
    assert client.get("/v1/knowledge", headers={"X-API-Key": "wrong-key"}).status_code == 403

    res_bearer = client.get("/v1/knowledge", headers=TEAM_A_BEARER)
    assert res_bearer.status_code == 200
    assert res_bearer.json()["team_id"] == "dtfood"

    res_xkey = client.get("/v1/knowledge", headers=TEAM_A_XKEY)
    assert res_xkey.status_code == 200
    assert res_xkey.json()["team_id"] == "dtfood"


def test_knowledge_full_crud_and_filtering(client: TestClient) -> None:
    create_resp = client.post(
        "/v1/knowledge",
        headers=TEAM_B_BEARER,
        json={
            "title": "Chính sách đổi trả Team B",
            "content": "Đổi trả miễn phí trong vòng 7 ngày nếu lỗi nhà sản xuất.",
            "item_type": "policy",
            "category": "returns",
            "tags": ["return", "warranty"],
            "is_active": True,
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    item_id = created["id"]
    assert created["team_id"] == "team_b"
    assert created["title"] == "Chính sách đổi trả Team B"
    assert created["item_type"] == "policy"
    assert created["tags"] == ["return", "warranty"]
    assert created["is_active"] is True

    # Create a second item for filtering & pagination
    faq_resp = client.post(
        "/v1/knowledge",
        headers=TEAM_B_BEARER,
        json={
            "title": "FAQ vận chuyển",
            "content": "Giao hàng nội thành trong 24h.",
            "item_type": "faq",
            "category": "shipping",
            "is_active": True,
        },
    )
    assert faq_resp.status_code == 201

    # Get by ID
    get_resp = client.get(f"/v1/knowledge/{item_id}", headers=TEAM_B_BEARER)
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == item_id

    # Filter by item_type
    list_policy = client.get("/v1/knowledge?item_type=policy", headers=TEAM_B_BEARER)
    assert list_policy.status_code == 200
    assert list_policy.json()["total"] == 1
    assert list_policy.json()["items"][0]["id"] == item_id

    # Filter by search
    list_search = client.get("/v1/knowledge?search=nội thành", headers=TEAM_B_BEARER)
    assert list_search.status_code == 200
    assert list_search.json()["total"] == 1
    assert list_search.json()["items"][0]["item_type"] == "faq"

    # Pagination limit/offset
    page1 = client.get("/v1/knowledge?limit=1&offset=0", headers=TEAM_B_BEARER)
    page2 = client.get("/v1/knowledge?limit=1&offset=1", headers=TEAM_B_BEARER)
    assert page1.status_code == 200 and page2.status_code == 200
    assert page1.json()["total"] == 2
    assert len(page1.json()["items"]) == 1
    assert len(page2.json()["items"]) == 1
    assert page1.json()["items"][0]["id"] != page2.json()["items"][0]["id"]

    # Update
    put_resp = client.put(
        f"/v1/knowledge/{item_id}",
        headers=TEAM_B_BEARER,
        json={
            "title": "Chính sách đổi trả cập nhật",
            "content": "Đổi trả miễn phí trong 14 ngày.",
        },
    )
    assert put_resp.status_code == 200
    updated = put_resp.json()
    assert updated["title"] == "Chính sách đổi trả cập nhật"
    assert updated["content"] == "Đổi trả miễn phí trong 14 ngày."
    assert updated["item_type"] == "policy"

    # Empty title/content validation
    bad_create = client.post(
        "/v1/knowledge",
        headers=TEAM_B_BEARER,
        json={"title": "   ", "content": "valid"},
    )
    assert bad_create.status_code == 422

    # Delete
    del_resp = client.delete(f"/v1/knowledge/{item_id}", headers=TEAM_B_BEARER)
    assert del_resp.status_code == 200
    assert del_resp.json() == {"deleted": True, "id": item_id}

    assert client.get(f"/v1/knowledge/{item_id}", headers=TEAM_B_BEARER).status_code == 404


def test_team_isolation(client: TestClient) -> None:
    create_b = client.post(
        "/v1/knowledge",
        headers=TEAM_B_BEARER,
        json={
            "title": "Secret Team B Doc",
            "content": "Exclusive confidential price list for Team B.",
            "item_type": "document",
        },
    )
    assert create_b.status_code == 201
    b_id = create_b.json()["id"]

    # Team A list must not contain Team B item
    list_a = client.get("/v1/knowledge?limit=200", headers=TEAM_A_BEARER)
    assert list_a.status_code == 200
    assert all(item["id"] != b_id and item["team_id"] == "dtfood" for item in list_a.json()["items"])

    # Team A cannot get, update, or delete Team B item
    assert client.get(f"/v1/knowledge/{b_id}", headers=TEAM_A_BEARER).status_code == 404
    assert (
        client.put(
            f"/v1/knowledge/{b_id}",
            headers=TEAM_A_BEARER,
            json={"title": "Hijacked"},
        ).status_code
        == 404
    )
    assert client.delete(f"/v1/knowledge/{b_id}", headers=TEAM_A_BEARER).status_code == 404

    # Team B still has it intact
    still_there = client.get(f"/v1/knowledge/{b_id}", headers=TEAM_B_BEARER)
    assert still_there.status_code == 200
    assert still_there.json()["title"] == "Secret Team B Doc"


def test_startup_seeding_idempotent_across_restarts(
    make_settings, fake_embeddings, fake_llm
) -> None:
    settings = make_settings()

    app1 = create_app(settings=settings, embeddings=fake_embeddings, llm=fake_llm)
    with TestClient(app1) as c1:
        res1 = c1.get("/v1/knowledge?limit=200", headers=TEAM_A_BEARER)
        assert res1.status_code == 200
        data1 = res1.json()
        total1 = data1["total"]
        assert total1 >= 2
        types = {item["item_type"] for item in data1["items"]}
        assert "prompt" in types
        assert any(t != "prompt" for t in types)

    # Restart app pointing to the exact same SQLite DB & FAISS dir
    app2 = create_app(settings=settings, embeddings=fake_embeddings, llm=fake_llm)
    with TestClient(app2) as c2:
        res2 = c2.get("/v1/knowledge?limit=200", headers=TEAM_A_BEARER)
        assert res2.status_code == 200
        assert res2.json()["total"] == total1


def test_rag_sync_on_create_update_delete(client: TestClient) -> None:
    # Create a document for Team B with a unique keyword
    create_resp = client.post(
        "/v1/knowledge",
        headers=TEAM_B_BEARER,
        json={
            "title": "Mật ong rừng Tây Nguyên",
            "content": "Mật ong hoa cà phê nguyên chất chai 500ml mã keyword_alpha_one giá 250000đ.",
            "item_type": "document",
        },
    )
    assert create_resp.status_code == 201
    doc_id = create_resp.json()["id"]

    # Chat as Team B should retrieve this doc in sources
    chat1 = client.post(
        "/v1/chat",
        headers=TEAM_B_BEARER,
        json={"user_id": "u1", "conversation_id": "c_rag", "question": "keyword_alpha_one giá bao nhiêu"},
    )
    assert chat1.status_code == 200
    assert any(s["id"] == doc_id for s in chat1.json()["sources"])
    assert "keyword_alpha_one" in chat1.json()["answer"]

    # Update document content to replace keyword_alpha_one with keyword_beta_two
    put_resp = client.put(
        f"/v1/knowledge/{doc_id}",
        headers=TEAM_B_BEARER,
        json={
            "content": "Mật ong hoa nhãn đặc sản chai 1 lít mã keyword_beta_two giá 420000đ.",
        },
    )
    assert put_resp.status_code == 200

    docs_after_update = client.app.state.rag_service.search("team_b", "keyword_beta_two", k=5)
    assert any("keyword_beta_two" in d.page_content for d in docs_after_update)
    docs_old_keyword = client.app.state.rag_service.search("team_b", "keyword_alpha_one", k=5)
    assert all("keyword_alpha_one" not in d.page_content for d in docs_old_keyword)

    # Delete document -> RAG index for team_b becomes empty cleanly
    del_resp = client.delete(f"/v1/knowledge/{doc_id}", headers=TEAM_B_BEARER)
    assert del_resp.status_code == 200
    assert client.app.state.rag_service.search("team_b", "keyword_beta_two", k=5) == []


def test_openapi_exposes_swagger_auth_schemes(client: TestClient) -> None:
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    spec = resp.json()

    schemes = spec["components"]["securitySchemes"]
    assert schemes["BearerAuth"]["type"] == "http"
    assert schemes["BearerAuth"]["scheme"] == "bearer"
    assert schemes["ApiKeyAuth"]["type"] == "apiKey"
    assert schemes["ApiKeyAuth"]["in"] == "header"
    assert schemes["ApiKeyAuth"]["name"] == "X-API-Key"

    post_security = spec["paths"]["/v1/knowledge"]["post"]["security"]
    assert {"BearerAuth": []} in post_security
    assert {"ApiKeyAuth": []} in post_security


def test_rag_search_lazily_rebuilds_missing_vector_index(client: TestClient) -> None:
    db = client.app.state.db
    rag = client.app.state.rag_service

    team_id = "team_lazy_rebuild"
    team_dir = rag._team_index_dir(team_id)
    current_file = team_dir / "current.json"
    index_file = team_dir / VECTOR_INDEX_FILENAME
    assert not current_file.exists()
    assert not index_file.exists()

    created = db.create_knowledge_item(
        team_id=team_id,
        title="Trà thảo mộc DT Food",
        content="Trà hoa cúc mật ong hộp 20 túi lọc mã lazy_rebuild_token giá 95000đ.",
        item_type="document",
        is_active=True,
    )

    docs = rag.search(team_id, "lazy_rebuild_token giá bao nhiêu", k=3)
    assert len(docs) == 1
    assert docs[0].metadata["id"] == created["id"]
    assert "lazy_rebuild_token" in docs[0].page_content
    assert current_file.exists()
    assert index_file.exists()
    assert (team_dir / "index_v1" / VECTOR_INDEX_FILENAME).exists()
