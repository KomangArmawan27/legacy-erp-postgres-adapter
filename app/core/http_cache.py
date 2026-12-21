import hashlib

from fastapi import Request, Response


def compute_roles_hash(user_roles: list[str]) -> str:
    sorted_roles = sorted(r.strip().lower() for r in user_roles if r and r.strip())
    raw = ",".join(sorted_roles).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:8]


def make_etag(version: str, user_roles: list[str]) -> str:
    return f'W/"{version}-{compute_roles_hash(user_roles)}"'


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    target = etag.strip()
    target_bare = target.removeprefix("W/")
    for raw_part in if_none_match.split(","):
        part = raw_part.strip()
        if part == "*" or part == target:
            return True
        part_bare = part.removeprefix("W/")
        if part_bare == target_bare:
            return True
    return False


def apply_http_cache(request: Request, response: Response, etag: str) -> Response | None:
    """
    Sets ETag, Cache-Control, and Vary headers on `response`.
    If request carries a matching If-None-Match header, returns a 304 Not Modified Response.
    """
    headers = {
        "Cache-Control": "private, max-age=0, must-revalidate",
        "Vary": "Authorization",
        "ETag": etag,
    }
    for k, v in headers.items():
        response.headers[k] = v

    if _etag_matches(request.headers.get("If-None-Match"), etag):
        request_id = getattr(request.state, "request_id", None)
        if request_id:
            headers["X-Request-Id"] = request_id
        return Response(status_code=304, headers=headers)

    return None
