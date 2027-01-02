"""`GET /v1/me`: the identity of the key, so that a client can learn its role at no cost."""

from fastapi import APIRouter, Request

from rag_system.api.middleware import ServiceRoute, request_context
from rag_system.api.openapi import ANY_ROLE_PROBLEMS, problem_responses
from rag_system.api.schemas import IdentityResponse

router = APIRouter(prefix="/v1", route_class=ServiceRoute)


@router.get("/me", responses=problem_responses(*ANY_ROLE_PROBLEMS))
async def read_identity(request: Request) -> IdentityResponse:
    """Return the ID, the client name, and the role of the key."""
    context = request_context(request)
    # The guard authenticated the request.
    assert context.key_id is not None and context.client is not None and context.role is not None
    return IdentityResponse(key_id=context.key_id, client=context.client, role=context.role)
