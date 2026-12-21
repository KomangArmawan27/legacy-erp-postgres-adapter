import html
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


def parse_flow_state(html_str: str | None) -> tuple[str, str | None]:
    if not html_str:
        return "", None

    raw = str(html_str)
    color = None

    # Extract color from style attribute
    style_match = re.search(r"style\s*=\s*['\"]([^'\"]+)['\"]", raw, re.IGNORECASE)
    if not style_match:
        style_match = re.search(r"style\s*=\s*([^\s>]+)", raw, re.IGNORECASE)

    if style_match:
        style_content = style_match.group(1)
        color_match = re.search(r"color\s*:\s*([^;'\"]+)", style_content, re.IGNORECASE)
        if color_match:
            c_val = color_match.group(1).strip().lower()
            # Validate color: safe CSS color name or hex (#rgb, #rrggbb)
            if re.match(r"^(#[0-9a-f]{3,6}|[a-z]+)$", c_val) and "url" not in c_val and "expression" not in c_val:
                color = c_val

    # Strip HTML tags
    text_only = re.sub(r"<[^<]+?>", "", raw)
    # Decode entities
    decoded = html.unescape(text_only)
    # Collapse whitespace
    label = " ".join(decoded.split())

    return label, color


def clean_update_user(update_user_str: str | None) -> str:
    if not update_user_str:
        return ""
    parts = str(update_user_str).split("::")
    return parts[0].strip()


class CurrentState(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    seq: int
    label: str
    color: str | None = None
    can_edit: bool = Field(..., alias="canEdit")
    state_allows_edit: bool = Field(..., alias="stateAllowsEdit")


class StateItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    seq: int
    label: str
    color: str | None = None
    idx: int


class TransitionOption(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    to: int
    label: str
    color: str | None = None
    confirm: str | None = None
    locks_document: bool = Field(False, alias="locksDocument")


class HistoryItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    flow_id: int = Field(..., alias="flowId")
    from_seq: int = Field(..., alias="from")
    to_seq: int = Field(..., alias="to")
    at: str
    user: str
    ok: bool
    message: str | None = None
    doc_no: str = Field(..., alias="docNo")


class FlowResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    doctype_id: int = Field(..., alias="doctypeId")
    doc_id: int = Field(..., alias="docId")
    current: CurrentState
    states: list[StateItem]
    transitions_known: bool = Field(..., alias="transitionsKnown")
    transitions: list[TransitionOption]
    history: list[HistoryItem]


class TransitionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_seq: int = Field(..., alias="from")
    to_seq: int = Field(..., alias="to")


class TransitionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    flow_id: int = Field(..., alias="flowId")
    from_seq: int = Field(..., alias="from")
    to_seq: int = Field(..., alias="to")
    doc_no: str = Field(..., alias="docNo")
    flow: FlowResponse
    record: dict[str, Any]


class PendingTransitionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    flow_id: int = Field(..., alias="flowId")
    status: str = "pending"
