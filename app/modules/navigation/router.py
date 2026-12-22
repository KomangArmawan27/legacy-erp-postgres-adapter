import hashlib
import json

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.errors import AppError
from app.core.http_cache import apply_http_cache
from app.modules.navigation.schemas import MenuTreeResponse
from app.modules.navigation.schemas_admin import ControlObjectCreate, ControlObjectResponse, ControlObjectUpdate
from app.shared.roles import allowed

from app.modules.navigation.service import NavigationService, compute_roles_hash

router = APIRouter(prefix="/menu", tags=["navigation"])
navigation_service = NavigationService()


@router.get("/tree", response_model=MenuTreeResponse)
def get_menu_tree(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    data = navigation_service.get_menu_tree(db, user_roles)

    roles_hash = compute_roles_hash(user_roles)
    body_json = json.dumps(data, sort_keys=True)
    body_hash = hashlib.sha1(body_json.encode("utf-8")).hexdigest()[:8]
    etag = f'W/"tree-{body_hash}-{roles_hash}"'

    not_modified = apply_http_cache(request, response, etag)
    if not_modified is not None:
        return not_modified

    return data

@router.post("", response_model=ControlObjectResponse, status_code=201)
def create_menu_item(
    payload: ControlObjectCreate,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    if not allowed("Admin,General", user_roles):
        raise AppError(status_code=403, code="forbidden", message="Insufficient permissions to manage menu configuration")
    return navigation_service.repo.create_control_object(db, payload.model_dump())


@router.put("/{object_id}", response_model=ControlObjectResponse)
def update_menu_item(
    object_id: int,
    payload: ControlObjectUpdate,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    if not allowed("Admin,General", user_roles):
        raise AppError(status_code=403, code="forbidden", message="Insufficient permissions to manage menu configuration")
    return navigation_service.repo.update_control_object(db, object_id, payload.model_dump(exclude_unset=True))


@router.delete("/{object_id}")
def delete_menu_item(
    object_id: int,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    if not allowed("Admin,General", user_roles):
        raise AppError(status_code=403, code="forbidden", message="Insufficient permissions to manage menu configuration")
    navigation_service.repo.delete_control_object(db, object_id)
    return {"success": True, "object_id": object_id}

