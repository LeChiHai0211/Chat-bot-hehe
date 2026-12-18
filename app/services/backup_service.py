"""Consistent SQLite Online Backup + FAISS versioned backup & verified restore."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
from typing import Any

from app.db import Database
from app.services.rag_service import RAGService, VECTOR_INDEX_FILENAME

logger = logging.getLogger(__name__)


class BackupService:
    """Creates and restores version-consistent SQLite + FAISS backups with manifest & integrity checks."""

    def __init__(
        self,
        db: Database,
        rag_service: RAGService,
        backups_dir: str,
        *,
        keep_last: int = 5,
    ) -> None:
        self.db = db
        self.rag_service = rag_service
        self.backups_dir = Path(backups_dir)
        self.keep_last = max(1, int(keep_last))

    def create_backup(self, *, backup_id: str | None = None) -> dict[str, Any]:
        """Back up active SQLite DB (Online Backup API) + active FAISS versions + manifest."""
        ts = datetime.now(timezone.utc)
        b_id = backup_id or ts.strftime("backup_%Y%m%d_%H%M%S_%f")
        target_dir = self.backups_dir / b_id
        target_dir.mkdir(parents=True, exist_ok=True)
        db_dest = target_dir / "chatbot.db"

        team_states: dict[str, dict[str, Any]] = {}
        schema_version = "000"

        with self.db._lock:
            src_conn = self.db._connect()
            try:
                dst_conn = sqlite3.connect(str(db_dest))
                try:
                    src_conn.backup(dst_conn)
                    dst_conn.commit()
                finally:
                    dst_conn.close()

                mig_row = src_conn.execute(
                    "SELECT MAX(version) AS v FROM schema_migrations"
                ).fetchone()
                if mig_row and mig_row["v"]:
                    schema_version = str(mig_row["v"])

                state_rows = src_conn.execute(
                    "SELECT team_id, knowledge_version, active_index_version FROM team_state"
                ).fetchall()
                for r in state_rows:
                    team_states[str(r["team_id"])] = {
                        "knowledge_version": int(r["knowledge_version"]),
                        "active_index_version": int(r["active_index_version"]),
                        "faiss_copied": False,
                    }

                # Also include teams present in knowledge_items without team_state row yet
                k_rows = src_conn.execute("SELECT DISTINCT team_id FROM knowledge_items").fetchall()
                for kr in k_rows:
                    tid = str(kr["team_id"])
                    team_states.setdefault(
                        tid,
                        {"knowledge_version": 1, "active_index_version": 0, "faiss_copied": False},
                    )
            finally:
                self.db._close_conn(src_conn)

        faiss_backup_root = target_dir / "faiss"
        for tid, info in team_states.items():
            src_team_dir = self.rag_service._team_index_dir(tid)
            if not src_team_dir.exists():
                continue
            dst_team_dir = faiss_backup_root / src_team_dir.name
            current_ptr = self.rag_service._read_json(src_team_dir / "current.json")
            if current_ptr and isinstance(current_ptr.get("active_version"), int):
                active_ver = current_ptr["active_version"]
                ver_dir = src_team_dir / f"index_v{active_ver}"
                if (ver_dir / VECTOR_INDEX_FILENAME).exists() or (ver_dir / "index.faiss").exists():
                    dst_ver_dir = dst_team_dir / f"index_v{active_ver}"
                    dst_ver_dir.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(ver_dir, dst_ver_dir)
                    shutil.copy2(src_team_dir / "current.json", dst_team_dir / "current.json")
                    info["active_index_version"] = active_ver
                    info["faiss_copied"] = True
            elif (src_team_dir / VECTOR_INDEX_FILENAME).exists() or (src_team_dir / "index.faiss").exists():
                dst_team_dir.mkdir(parents=True, exist_ok=True)
                for fname in (VECTOR_INDEX_FILENAME, "index.faiss", "index.pkl"):
                    f = src_team_dir / fname
                    if f.exists():
                        shutil.copy2(f, dst_team_dir / fname)
                info["faiss_copied"] = True

        manifest = {
            "backup_id": b_id,
            "created_at": ts.isoformat(),
            "schema_version": schema_version,
            "db_filename": "chatbot.db",
            "teams": team_states,
        }
        manifest_path = target_dir / "manifest.json"
        tmp_manifest = target_dir / "manifest.json.tmp"
        tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp_manifest), str(manifest_path))

        self._enforce_retention()
        return manifest

    def _enforce_retention(self) -> None:
        if not self.backups_dir.exists():
            return
        dirs = sorted(
            [d for d in self.backups_dir.iterdir() if d.is_dir() and (d / "manifest.json").exists()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old_dir in dirs[self.keep_last :]:
            shutil.rmtree(old_dir, ignore_errors=True)

    @staticmethod
    def restore_backup(
        backup_dir: Path,
        *,
        target_db_path: Path,
        target_faiss_dir: Path,
        embedding_model: str = "",
        embeddings: Any = None,
    ) -> dict[str, Any]:
        """Restore DB + FAISS into target paths, verify PRAGMA integrity_check, and rebuild mismatched FAISS."""
        manifest_path = backup_dir / "manifest.json"
        if not manifest_path.exists():
            raise FileNotFoundError(f"Missing manifest.json in {backup_dir}")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        db_src = backup_dir / manifest.get("db_filename", "chatbot.db")
        if not db_src.exists():
            raise FileNotFoundError(f"Missing backup database file: {db_src}")

        target_db_path.parent.mkdir(parents=True, exist_ok=True)
        # Restore via SQLite Online Backup API to a staging file, check integrity, then replace target
        staging_db = target_db_path.with_suffix(".restore.tmp")
        src_conn = sqlite3.connect(str(db_src))
        try:
            dst_conn = sqlite3.connect(str(staging_db))
            try:
                src_conn.backup(dst_conn)
                dst_conn.commit()
                integrity = dst_conn.execute("PRAGMA integrity_check;").fetchone()[0]
                if str(integrity).lower() != "ok":
                    raise RuntimeError(f"Restored DB failed PRAGMA integrity_check: {integrity}")
            finally:
                dst_conn.close()
        finally:
            src_conn.close()

        os.replace(str(staging_db), str(target_db_path))

        if target_faiss_dir.exists():
            shutil.rmtree(target_faiss_dir, ignore_errors=True)
        target_faiss_dir.mkdir(parents=True, exist_ok=True)

        faiss_src_root = backup_dir / "faiss"
        if faiss_src_root.exists():
            for team_dir in faiss_src_root.iterdir():
                if team_dir.is_dir():
                    shutil.copytree(team_dir, target_faiss_dir / team_dir.name)

        # Verify knowledge_version consistency between restored DB and restored FAISS; rebuild if missing/mismatched
        restored_db = Database(str(target_db_path))
        rebuilt_teams: list[str] = []
        try:
            rag = RAGService(
                db=restored_db,
                faiss_dir=str(target_faiss_dir),
                embedding_model=embedding_model,
                embeddings=embeddings,
            )
            teams = manifest.get("teams", {})
            for tid, info in teams.items():
                expected_kv = int(info.get("knowledge_version", 1))
                team_dir = rag._team_index_dir(tid)
                ptr = rag._read_json(team_dir / "current.json")
                active_ver = ptr.get("active_version") if ptr else None
                meta = (
                    rag._read_json(team_dir / f"index_v{active_ver}" / "meta.json")
                    if isinstance(active_ver, int)
                    else None
                )
                meta_kv = int(meta.get("knowledge_version", -1)) if meta else -1

                has_indexable = bool(restored_db.get_active_indexable_items(tid))
                if has_indexable and meta_kv != expected_kv:
                    rag.rebuild_team_index(tid)
                    rebuilt_teams.append(tid)
        finally:
            restored_db.close()

        return {
            "backup_id": manifest.get("backup_id"),
            "integrity_check": "ok",
            "rebuilt_teams": rebuilt_teams,
        }
