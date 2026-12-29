"""VPS deployment acceptance tests: RSS/disk budgets, R4 removal, hybrid RAG HTTP mocks, and launch scripts."""

from __future__ import annotations

from array import array
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import tomllib

from fastapi.testclient import TestClient
import httpx

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.schemas import KnowledgeCreate
from app.services.embeddings import GeminiEmbeddings, OpenAICompatibleEmbeddings
from app.services.knowledge_service import KnowledgeService
from app.services.rag_service import RAGService, VECTOR_INDEX_FILENAME, _SimpleVectorStore

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_vps_subprocess_rss_budget_idle_and_hybrid_rag_under_200mb(tmp_path: Path) -> None:
    """Isolated VPS subprocess must stay <= 200 MB RSS at idle warmup and after hybrid RAG + first /v1/chat."""
    runtime_dir = tmp_path / "vps_runtime"
    seed_data_dir = runtime_dir / "data"
    seed_data_dir.mkdir(parents=True, exist_ok=True)
    (seed_data_dir / "sample_catalog.txt").write_text(
        "DTNest - Yến tươi thố 800g giá bán lẻ 1200000 VND, bảo quản ngăn mát 0-4°C.\n"
        "Hạt điều rang muối Bình Phước hộp 500g giá 185000 VND.\n"
        "Chính sách giao hàng toàn quốc miễn phí cho đơn từ 500000 VND.\n",
        encoding="utf-8",
    )
    repo_data_dir = REPO_ROOT / "data"
    if repo_data_dir.is_dir():
        for src in repo_data_dir.iterdir():
            if src.is_file() and src.suffix.lower() in {".txt", ".md", ".csv"}:
                (seed_data_dir / src.name).write_bytes(src.read_bytes())

    script = textwrap.dedent(
        """
        import ctypes, ctypes.wintypes, hashlib, math, os, re, sys
        from pathlib import Path

        repo_root = Path(os.environ["_VPS_REPO_ROOT"])
        runtime_dir = Path(os.environ["_VPS_RUNTIME_DIR"])
        seed_data_dir = Path(os.environ["_VPS_DATA_DIR"])
        sys.path.insert(0, str(repo_root))

        os.environ["APP_ENV"] = "test"
        os.environ["GROQ_API_KEY"] = "dummy-groq-key"
        os.environ["APP_API_KEYS"] = '{"dtfood": "dummy-app-key"}'
        os.environ["DEFAULT_TEAM_ID"] = "dtfood"
        os.environ["REQUIRE_AUTH_FOR_CHAT"] = "false"
        os.environ["LLM_PROVIDER"] = "groq"
        os.environ["LLM_USE_TOOL_CALLING"] = "true"
        os.environ["LLM_FALLBACK_ENABLED"] = "false"
        os.environ["LLM_SINGLE_PASS_INFO_RAG"] = "false"
        os.environ["EMBEDDING_PROVIDER"] = "none"
        os.environ["STORAGE_DIR"] = str(runtime_dir / "storage")
        os.environ["DB_PATH"] = str(runtime_dir / "storage" / "chatbot.db")
        os.environ["FAISS_DIR"] = str(runtime_dir / "storage" / "faiss")
        os.environ["DATA_DIR"] = str(seed_data_dir)
        os.environ["SEED_ON_STARTUP"] = "true"
        os.environ["WARMUP_ON_STARTUP"] = "true"
        os.environ["ENABLE_MESSENGER"] = "false"
        os.environ["ENABLE_GOOGLE_SHEET"] = "false"
        os.environ["KEEPALIVE_ENABLED"] = "false"

        def get_rss_mb() -> float:
            if sys.platform.startswith("win"):
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                psapi = ctypes.WinDLL("psapi", use_last_error=True)
                kernel32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE

                class PMC(ctypes.Structure):
                    _fields_ = [
                        ("cb", ctypes.wintypes.DWORD),
                        ("PageFaultCount", ctypes.wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                    ]

                psapi.GetProcessMemoryInfo.argtypes = [
                    ctypes.wintypes.HANDLE,
                    ctypes.POINTER(PMC),
                    ctypes.wintypes.DWORD,
                ]
                psapi.GetProcessMemoryInfo.restype = ctypes.wintypes.BOOL
                pmc = PMC()
                pmc.cb = ctypes.sizeof(pmc)
                if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                    raise ctypes.WinError(ctypes.get_last_error())
                return pmc.WorkingSetSize / (1024 * 1024)

            status = Path("/proc/self/status").read_text(encoding="utf-8")
            for line in status.splitlines():
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return kb / 1024.0
            raise RuntimeError("VmRSS not found in /proc/self/status")

        import uvicorn  # noqa: F401
        from fastapi.testclient import TestClient
        from langchain_core.embeddings import Embeddings
        from langchain_core.language_models.chat_models import BaseChatModel
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
        from pydantic import Field

        from app.config import Settings
        from app.main import app as _default_app, create_app
        from app.services.validators import validate_address

        assert _default_app is not None
        eager_banned = ("langchain_groq", "langchain_openai", "langgraph", "langchain_text_splitters")
        loaded_eager = [m for m in eager_banned if m in sys.modules]
        assert not loaded_eager, f"Eager heavy imports found at idle: {loaded_eager}"

        class Fake3072Embeddings(Embeddings):
            def __init__(self, dim: int = 3072) -> None:
                self.dim = dim

            def _embed(self, text: str) -> list[float]:
                vec = [0.0] * self.dim
                tokens = re.findall(r"\\w+", (text or "").lower()) or ["empty"]
                for tok in tokens:
                    idx = int.from_bytes(hashlib.sha256(tok.encode("utf-8")).digest()[:4], "big") % self.dim
                    vec[idx] += 1.0
                norm = math.sqrt(sum(v * v for v in vec)) or 1.0
                return [v / norm for v in vec]

            def embed_documents(self, texts: list[str]) -> list[list[float]]:
                return [self._embed(t) for t in texts]

            def embed_query(self, text: str) -> list[float]:
                return self._embed(text)

        fake_llm_calls: list[int] = []

        class FakeToolChatModel(BaseChatModel):
            bound_tools: list[str] = Field(default_factory=list)

            @property
            def _llm_type(self) -> str:
                return "fake-groq-chat"

            def bind_tools(self, tools, **kwargs):
                self.bound_tools = [getattr(t, "name", str(t)) for t in tools]
                return self

            def _generate(self, messages, stop=None, run_manager=None, **kwargs):
                fake_llm_calls.append(len(messages))
                if "search_team_knowledge" in self.bound_tools and not isinstance(messages[-1], ToolMessage):
                    last_h = next((str(m.content) for m in reversed(messages) if isinstance(m, HumanMessage)), "")
                    return ChatResult(
                        generations=[
                            ChatGeneration(
                                message=AIMessage(
                                    content="",
                                    tool_calls=[
                                        {
                                            "name": "search_team_knowledge",
                                            "args": {"query": last_h},
                                            "id": "call_vps_1",
                                        }
                                    ],
                                )
                            )
                        ]
                    )
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(
                                content="Hạt điều rang muối Bình Phước hộp 500g có giá 185.000đ ạ."
                            )
                        )
                    ]
                )

        settings = Settings(
            _env_file=None,
            app_env="test",
            app_api_keys='{"dtfood": "dummy-app-key"}',
            default_team_id="dtfood",
            require_auth_for_chat=False,
            llm_provider="groq",
            groq_api_key="dummy-groq-key",
            llm_use_tool_calling=True,
            llm_fallback_enabled=False,
            llm_single_pass_info_rag=False,
            embedding_provider="none",
            storage_dir=str(runtime_dir / "storage"),
            db_path=str(runtime_dir / "storage" / "chatbot.db"),
            faiss_dir=str(runtime_dir / "storage" / "faiss"),
            data_dir=str(seed_data_dir),
            seed_on_startup=True,
            warmup_on_startup=True,
            enable_messenger=False,
            enable_google_sheet=False,
        )

        app = create_app(settings=settings, embeddings=Fake3072Embeddings(3072))
        with TestClient(app) as client:
            idle_rss = get_rss_mb()
            assert idle_rss <= 200.0, f"Idle RSS {idle_rss:.2f} MB exceeds 200 MB limit"

            h = client.get("/health")
            assert h.status_code == 200, h.text
            r = client.get("/health/ready")
            assert r.status_code == 200, r.text
            ready_checks = r.json()["checks"]
            assert "litestream" not in ready_checks
            assert "keepalive" not in ready_checks

            docs = app.state.rag_service.search("dtfood", "hạt điều rang muối giá bao nhiêu", k=4)
            assert len(docs) >= 1
            addr_res = validate_address("123 Nguyễn Huệ, Phường Bến Nghé, Quận 1, TP.HCM")
            assert addr_res.is_valid is True

            import langchain_groq
            langchain_groq.ChatGroq = lambda **kwargs: FakeToolChatModel()

            chat_res = client.post(
                "/v1/chat",
                json={
                    "team_id": "dtfood",
                    "user_id": "vps_user_1",
                    "conversation_id": "vps_conv_1",
                    "question": "Hạt điều rang muối giá bao nhiêu?",
                },
            )
            assert chat_res.status_code == 200, chat_res.text
            assert len(fake_llm_calls) >= 1, "Lazy ChatGroq / create_agent path was not exercised"
            assert "langgraph" in sys.modules

            post_query_rss = get_rss_mb()
            assert post_query_rss <= 200.0, f"Post-query RSS {post_query_rss:.2f} MB exceeds 200 MB limit"
            print(f"IDLE_RSS_MB={idle_rss:.2f} POST_QUERY_RSS_MB={post_query_rss:.2f}")
        """
    )

    env = os.environ.copy()
    env["_VPS_REPO_ROOT"] = str(REPO_ROOT)
    env["_VPS_RUNTIME_DIR"] = str(runtime_dir)
    env["_VPS_DATA_DIR"] = str(seed_data_dir)

    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "IDLE_RSS_MB=" in proc.stdout and "POST_QUERY_RSS_MB=" in proc.stdout


def test_vps_workspace_and_venv_disk_budget_under_1_2gb_and_packaging() -> None:
    """Workspace + active venv must stay <= 1.2 GB, pyproject.toml must package app*, and zero heavy ML deps may exist."""
    repo_bytes = sum(
        p.stat().st_size
        for p in REPO_ROOT.rglob("*")
        if p.is_file()
    )
    venv_root = Path(sys.prefix).resolve()
    repo_resolved = REPO_ROOT.resolve()
    if venv_root == repo_resolved or venv_root.is_relative_to(repo_resolved):
        total_bytes = repo_bytes
    else:
        venv_bytes = sum(p.stat().st_size for p in venv_root.rglob("*") if p.is_file())
        total_bytes = repo_bytes + venv_bytes

    total_mb = total_bytes / (1024 * 1024)
    assert total_bytes <= int(1.2 * 1024 * 1024 * 1024), (
        f"Workspace + venv size {total_mb:.2f} MB exceeds 1.2 GB limit"
    )

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    build_system = pyproject.get("build-system", {})
    assert build_system.get("build-backend") == "setuptools.build_meta"
    assert any(str(req).startswith("setuptools") for req in build_system.get("requires", []))

    pkg_find = pyproject.get("tool", {}).get("setuptools", {}).get("packages", {}).get("find", {})
    assert "app*" in pkg_find.get("include", [])

    opt_deps = pyproject.get("project", {}).get("optional-dependencies", {})
    assert "local" not in opt_deps

    declared_deps = " ".join(pyproject.get("project", {}).get("dependencies", [])).lower()
    banned_pkgs = ("torch", "faiss-cpu", "sentence-transformers", "langchain-community", "langchain-huggingface")
    for banned in banned_pkgs:
        assert banned not in declared_deps, f"Banned heavy package {banned!r} found in pyproject.toml"

    installed = {
        (dist.metadata.get("Name") or "").lower()
        for dist in importlib.metadata.distributions()
    }
    for banned in banned_pkgs:
        assert banned not in installed, f"Banned heavy package {banned!r} is installed in {sys.prefix}"


def test_r4_render_docker_litestream_artifacts_removed(tmp_path: Path) -> None:
    """Render, Docker, Litestream, Cloudflare Worker, and temporary audit artifacts must be absent."""
    removed_paths = [
        "render.yaml",
        "Dockerfile",
        "docker-compose.yml",
        ".dockerignore",
        "litestream.yml",
        "wrangler.toml",
        "workers",
        "scripts/docker-entrypoint.sh",
        "tmp_prompt_eval",
        "faiss_index",
        "app/services/keepalive_service.py",
    ]
    for rel in removed_paths:
        assert not (REPO_ROOT / rel).exists(), f"Removed R4 artifact still exists: {rel}"

    gitattributes = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "litestream.yml" not in gitattributes

    storage_dir = tmp_path / "storage"
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_dir=str(storage_dir),
        db_path=str(storage_dir / "chatbot.db"),
        faiss_dir=str(storage_dir / "faiss"),
        embedding_provider="none",
        seed_on_startup=False,
        warmup_on_startup=False,
        enable_messenger=False,
        enable_google_sheet=False,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        ready = client.get("/health/ready")
        assert ready.status_code == 200
        body = ready.json()
        assert body["status"] == "ready"
        checks = body["checks"]
        assert "litestream" not in checks
        assert "keepalive" not in checks
        assert "keepalive_running" not in checks.get("workers", {})
        assert {"database", "faiss_storage", "workers"}.issubset(checks.keys())


def test_hybrid_rag_with_mock_http_embeddings_and_array_f_roundtrip(
    tmp_path: Path, monkeypatch
) -> None:
    """Hybrid RAG must combine mocked HTTP embedding hits + BM25 keyword hits and persist array('f') index.json."""
    semantic_text = (
        "Chính sách bảo quản thực phẩm cao cấp: giữ lạnh 0-4 độ C trong suốt quá trình vận chuyển."
    )
    keyword_text = "Thông tin chi tiết về mã SKU-SPEC-999 dành cho đơn vị phân phối."

    def _vector_for_text(text: str) -> list[float]:
        lower = text.lower()
        if "bảo quản" in lower or "cold chain" in lower:
            return [1.0, 0.0, 0.0, 0.0]
        if "sku-spec-999" in lower:
            return [0.0, 1.0, 0.0, 0.0]
        return [0.0, 0.0, 1.0, 0.0]

    api_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        api_calls.append(str(request.url))
        payload = json.loads(request.content.decode("utf-8"))
        url_str = str(request.url)

        if ":batchEmbedContents" in url_str:
            reqs = payload["requests"]
            return httpx.Response(
                200,
                json={
                    "embeddings": [
                        {"values": _vector_for_text(r["content"]["parts"][0]["text"])}
                        for r in reqs
                    ]
                },
            )
        if ":embedContent" in url_str:
            q_text = payload["content"]["parts"][0]["text"]
            return httpx.Response(200, json={"embedding": {"values": _vector_for_text(q_text)}})
        if url_str.endswith("/embeddings"):
            inputs = payload["input"]
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": idx, "embedding": _vector_for_text(text)}
                        for idx, text in enumerate(inputs)
                    ]
                },
            )
        return httpx.Response(404, json={"error": "unexpected URL"})

    mock_transport = httpx.MockTransport(handler)
    real_client_cls = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client_cls(*args, transport=mock_transport, **kwargs),
    )

    # Verify both GeminiEmbeddings and OpenAICompatibleEmbeddings work against MockTransport
    oai_emb = OpenAICompatibleEmbeddings(api_key="test-oai", model="text-embedding-3-small")
    assert oai_emb.embed_query("cold chain")[0] == 1.0

    gemini_emb = GeminiEmbeddings(api_key="test-gem", model="gemini-embedding-001")
    db = Database(str(tmp_path / "rag.db"))
    try:
        rag = RAGService(
            db=db,
            faiss_dir=str(tmp_path / "faiss"),
            embedding_model="gemini-embedding-001",
            embeddings=gemini_emb,
        )
        ks = KnowledgeService(
            db=db,
            rag_service=rag,
            data_dir=str(tmp_path / "data"),
            default_team_id="dtfood",
        )
        ks.create_item(
            "dtfood",
            KnowledgeCreate(title="Bảo quản lạnh", content=semantic_text, item_type="document"),
        )
        ks.create_item(
            "dtfood",
            KnowledgeCreate(title="Mã SKU-SPEC-999", content=keyword_text, item_type="document"),
        )

        # Query shares zero keywords with semantic_text ("cold chain storage"),
        # while matching keyword_text via BM25 ("SKU-SPEC-999").
        results = rag.search("dtfood", "cold chain storage SKU-SPEC-999", k=2)
        contents = [doc.page_content for doc in results]
        assert len(results) == 2
        assert any("giữ lạnh" in c for c in contents), f"Missing semantic hit in {contents}"
        assert any("SKU-SPEC-999" in c for c in contents), f"Missing BM25 hit in {contents}"
        assert any(":batchEmbedContents" in u for u in api_calls)
        assert any(":embedContent" in u for u in api_calls)

        # Verify in-memory array('f') storage and index.json save/load round-trip
        vs = rag._indexes["dtfood"]
        assert all(isinstance(v, array) and v.typecode == "f" for v in vs.vectors)
        index_json_path = tmp_path / "faiss" / "dtfood" / VECTOR_INDEX_FILENAME
        assert index_json_path.is_file()

        reloaded = _SimpleVectorStore.load(index_json_path)
        assert len(reloaded.documents) == len(vs.documents)
        assert all(isinstance(v, array) and v.typecode == "f" for v in reloaded.vectors)
        top_doc, top_score = reloaded.similarity_search_with_score([1.0, 0.0, 0.0, 0.0], k=1)[0]
        assert "giữ lạnh" in top_doc.page_content
        assert top_score > 0.99
    finally:
        db.close()


def test_vps_scripts_and_gitignore_contracts() -> None:
    """VPS scripts must use LF line endings, strict bash flags, single-worker uvicorn, and clean .gitignore rules."""
    setup_path = REPO_ROOT / "scripts" / "setup_vps.sh"
    run_path = REPO_ROOT / "scripts" / "run_vps.sh"
    assert setup_path.is_file()
    assert run_path.is_file()

    setup_bytes = setup_path.read_bytes()
    run_bytes = run_path.read_bytes()
    assert b"\r" not in setup_bytes, "scripts/setup_vps.sh must use LF line endings"
    assert b"\r" not in run_bytes, "scripts/run_vps.sh must use LF line endings"

    setup_text = setup_bytes.decode("utf-8")
    run_text = run_bytes.decode("utf-8")

    for text in (setup_text, run_text):
        assert text.startswith("#!/usr/bin/env bash")
        assert "set -eu" in text

    assert "uv venv" in setup_text and "uv sync" in setup_text
    assert "-m venv" in setup_text and "pip install" in setup_text
    assert ".env" in setup_text

    assert ".venv/bin/activate" in run_text
    assert "uvicorn app.main:app" in run_text
    assert "--workers 1" in run_text
    assert "--host" in run_text and "--port" in run_text

    gitignore_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    required_patterns = (
        "*.log",
        "*.tmp",
        ".coverage",
        "htmlcov/",
        "coverage.xml",
        "pytest-results*.xml",
        "test-results/",
        "tmp_*/",
        "tests/**/tmp_*.py",
        "tests/**/test_*_tmp.py",
        "storage/backups/",
    )
    for pattern in required_patterns:
        assert pattern in gitignore_text, f"Missing .gitignore pattern: {pattern}"
