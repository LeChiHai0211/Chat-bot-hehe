"""Team-authenticated operational endpoints: queue status, metrics, orders, outbox replay, and API keys."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from app.auth import TeamContext, require_team_auth
from app.core.security import TeamAPIKeyService

router = APIRouter(prefix="/v1", tags=["Operations"])


class CreateKeyRequest(BaseModel):
    label: str = ""


@router.get("/queue/status")
def get_queue_status(
    request: Request,
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    queue_store = getattr(request.app.state, "messenger_queue_store", None)
    if queue_store is None:
        raise HTTPException(status_code=503, detail="Queue store not initialized")
    return {
        "team_id": team.team_id,
        **queue_store.get_status_summary(team_id=team.team_id),
    }


@router.get("/metrics")
def get_team_metrics(
    request: Request,
    window_hours: float = Query(default=24.0, ge=0.1, le=720.0),
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    metrics_service = getattr(request.app.state, "metrics_service", None)
    if metrics_service is None:
        raise HTTPException(status_code=503, detail="Metrics service not initialized")
    return metrics_service.get_team_metrics(team.team_id, window_hours=window_hours)


@router.get("/orders")
def list_team_orders(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    order_service = getattr(request.app.state, "order_service", None)
    if order_service is None:
        raise HTTPException(status_code=503, detail="Order service not initialized")
    items = order_service.list_orders_with_outbox(team.team_id, limit=limit)
    return {"team_id": team.team_id, "orders": items}


@router.get("/orders/{order_id}")
def get_team_order(
    order_id: str,
    request: Request,
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    order_service = getattr(request.app.state, "order_service", None)
    if order_service is None:
        raise HTTPException(status_code=503, detail="Order service not initialized")
    item = order_service.get_order_with_outbox(team.team_id, order_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return item


@router.post("/orders/outbox/{outbox_id}/replay")
def replay_order_outbox(
    outbox_id: int,
    request: Request,
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    outbox_worker = getattr(request.app.state, "outbox_worker", None)
    if outbox_worker is None:
        raise HTTPException(status_code=503, detail="Outbox worker not initialized")
    replayed = outbox_worker.replay_dead_letter(team.team_id, outbox_id)
    if not replayed:
        raise HTTPException(
            status_code=404,
            detail="Dead-letter outbox event not found for this team",
        )
    return {"replayed": True, "outbox_id": outbox_id, "team_id": team.team_id}


@router.get("/auth/keys")
def list_api_keys(
    request: Request,
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    db = request.app.state.db
    return {"team_id": team.team_id, "keys": TeamAPIKeyService(db).list_keys(team.team_id)}


@router.post("/auth/keys", status_code=status.HTTP_201_CREATED)
def create_api_key(
    payload: CreateKeyRequest,
    request: Request,
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    db = request.app.state.db
    return TeamAPIKeyService(db).create_key(team.team_id, label=payload.label)


@router.delete("/auth/keys/{key_id}")
def revoke_api_key(
    key_id: str,
    request: Request,
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    db = request.app.state.db
    revoked = TeamAPIKeyService(db).revoke_key(team.team_id, key_id)
    if not revoked:
        raise HTTPException(status_code=404, detail="Active API key not found for this team")
    return {"revoked": True, "id": key_id, "team_id": team.team_id}


@router.post("/auth/keys/{key_id}/rotate")
def rotate_api_key(
    key_id: str,
    request: Request,
    payload: CreateKeyRequest | None = None,
    team: TeamContext = Depends(require_team_auth),
) -> dict[str, Any]:
    db = request.app.state.db
    rotated = TeamAPIKeyService(db).rotate_key(
        team.team_id,
        key_id,
        label=payload.label if payload else "",
    )
    if rotated is None:
        raise HTTPException(status_code=404, detail="Active API key not found for this team")
    return rotated
