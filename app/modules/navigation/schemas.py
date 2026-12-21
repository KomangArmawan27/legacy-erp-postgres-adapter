
from pydantic import BaseModel


class TreeNode(BaseModel):
    id: int
    type: str # folder, screen, separator
    caption: str
    title: str | None = None
    iconKey: str | None = None
    shortcut: str | None = None
    children: list["TreeNode"] | None = None
    command: str | None = None
    hdrId: int | None = None
    screenType: str | None = None
    detailHdrId: int | None = None
    supported: bool | None = None
    reason: str | None = None

TreeNode.model_rebuild()

class MenuTreeResponse(BaseModel):
    source: str = "control.objects"
    count: int
    items: list[TreeNode]
