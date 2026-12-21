import hashlib
import json

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.http_cache import apply_http_cache, make_etag
from app.modules.menu.schemas import MenuResponse
from app.modules.menu.service import get_menu_items

router = APIRouter(prefix="/menu", tags=["menu"])


@router.get("", response_model=MenuResponse)
def get_menu(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    data = get_menu_items(db, user_roles)
    body_hash = hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:8]
    etag = make_etag(f"menu-{body_hash}", user_roles)
    not_modified = apply_http_cache(request, response, etag)
    if not_modified is not None:
        return not_modified
    return data
