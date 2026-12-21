import hashlib
import json
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.http_cache import apply_http_cache, make_etag
from app.modules.meta.service import MetaService

router = APIRouter(prefix="/meta", tags=["meta"])
service = MetaService()


def _meta_etag(data: dict[str, Any], user_roles: list[str]) -> str:
    version = data.get("schemaVersion")
    if not version:
        raw = json.dumps(data, sort_keys=True, default=str).encode("utf-8")
        version = hashlib.sha1(raw).hexdigest()[:8]
    return make_etag(str(version), user_roles)


@router.get("/browser/{hdrId}")
def get_browser_meta(
    hdrId: int,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    data = service.get_browser_meta(db, hdrId, user_roles, user=user)
    not_modified = apply_http_cache(request, response, _meta_etag(data, user_roles))
    if not_modified is not None:
        return not_modified
    return data


@router.get("/form/{hdrId}")
def get_form_meta(
    hdrId: int,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    data = service.get_form_meta(db, hdrId, user_roles, user=user)
    not_modified = apply_http_cache(request, response, _meta_etag(data, user_roles))
    if not_modified is not None:
        return not_modified
    return data


@router.get("/grid/{hdrId}")
def get_grid_meta(
    hdrId: int,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    data = service.get_grid_meta(db, hdrId, user_roles)
    not_modified = apply_http_cache(request, response, _meta_etag(data, user_roles))
    if not_modified is not None:
        return not_modified
    return data


@router.get("/picker/{hdrId}")
def get_picker_meta(
    hdrId: int,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    data = service.get_picker_meta(db, hdrId, user_roles)
    not_modified = apply_http_cache(request, response, _meta_etag(data, user_roles))
    if not_modified is not None:
        return not_modified
    return data
