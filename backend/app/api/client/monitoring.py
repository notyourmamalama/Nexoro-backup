"""Monitoring and evaluation routes under ``/api/v1/client/tenants/{tenant_id}``: task history
(trace and diagnostics), agent performance, and evaluation results. Owners and members only. They
return ids, statuses, fixed codes, counts and timings: never payloads, message bodies or secrets.
Nothing here depends on an OpenTelemetry exporter or any monitoring vendor."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.api.client.connectors import get_connector_repository, get_tool_registry
from app.api.client.tasks import get_task_repository
from app.api.deps import no_store, parse_tenant_id, require
from app.connectors.provider import ToolRegistry
from app.connectors.repository import ConnectorRepository
from app.core.security.contracts import Permission, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.evaluation.models import EvaluationOut, EvaluationRequest, Verdict
from app.evaluation.repository import EvaluationRepository
from app.evaluation.service import EvaluationService, evaluation_out
from app.monitoring.models import Diagnostics, Summary, TaskTrace
from app.monitoring.service import MAX_WINDOW, MonitoringService
from app.tasks.repository import TaskRepository

router = APIRouter(
    prefix="/api/v1/client/tenants/{tenant_id}",
    tags=["monitoring"],
    dependencies=[Depends(no_store)],
)

Principal = Annotated[TenantPrincipal, Depends(require(Permission.TENANT_READ))]
Limit = Annotated[int, Query(ge=1, le=200)]


def get_evaluation_repository(request: Request) -> EvaluationRepository:
    """The repository ``create_app(evaluations=...)`` installed; with none, 503 (no fallback)."""
    installed: EvaluationRepository | None = getattr(
        request.app.state, "evaluation_repository", None
    )
    if installed is None:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)
    return installed


def get_evaluation_service(
    evaluations: Annotated[EvaluationRepository, Depends(get_evaluation_repository)],
    tasks: Annotated[TaskRepository, Depends(get_task_repository)],
    connectors: Annotated[ConnectorRepository, Depends(get_connector_repository)],
    registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
    request: Request,
) -> EvaluationService:
    providers = getattr(request.app.state, "evaluation_providers", ())
    return EvaluationService(evaluations, tasks, connectors, registry, providers)


def get_monitoring_service(
    evaluations: Annotated[EvaluationRepository, Depends(get_evaluation_repository)],
    tasks: Annotated[TaskRepository, Depends(get_task_repository)],
    connectors: Annotated[ConnectorRepository, Depends(get_connector_repository)],
) -> MonitoringService:
    return MonitoringService(tasks, connectors, evaluations)


Evaluations = Annotated[EvaluationService, Depends(get_evaluation_service)]
Monitoring = Annotated[MonitoringService, Depends(get_monitoring_service)]


def _uuid(raw: str) -> UUID:
    return parse_tenant_id(raw)


@router.get("/tasks/{task_id}/trace", response_model=TaskTrace)
def task_trace(task_id: str, principal: Principal, service: Monitoring) -> TaskTrace:
    return service.trace(principal, _uuid(task_id))


@router.get("/tasks/{task_id}/diagnostics", response_model=Diagnostics)
def task_diagnostics(task_id: str, principal: Principal, service: Monitoring) -> Diagnostics:
    return service.diagnostics(principal, _uuid(task_id))


@router.get("/monitoring/summary", response_model=Summary)
def monitoring_summary(
    principal: Principal,
    service: Monitoring,
    window: Annotated[int, Query(ge=1, le=MAX_WINDOW)] = 100,
) -> Summary:
    return service.summary(principal, window)


@router.post("/tasks/{task_id}/evaluate", response_model=EvaluationOut)
def evaluate_task(
    task_id: str,
    principal: Principal,
    service: Evaluations,
    response: Response,
    body: EvaluationRequest | None = None,
) -> EvaluationOut:
    evaluation, created = service.evaluate(principal, _uuid(task_id), body or EvaluationRequest())
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return evaluation_out(evaluation)


@router.get("/evaluations", response_model=list[EvaluationOut])
def list_evaluations(
    principal: Principal,
    service: Evaluations,
    task_id: UUID | None = None,
    agent_id: UUID | None = None,
    verdict: Verdict | None = None,
    limit: Limit = 50,
) -> list[EvaluationOut]:
    rows = service.list(principal, task_id=task_id, agent_id=agent_id, verdict=verdict, limit=limit)
    return [evaluation_out(e) for e in rows]


@router.get("/evaluations/{evaluation_id}", response_model=EvaluationOut)
def read_evaluation(
    evaluation_id: str, principal: Principal, service: Evaluations
) -> EvaluationOut:
    return evaluation_out(service.get(principal, _uuid(evaluation_id)))
