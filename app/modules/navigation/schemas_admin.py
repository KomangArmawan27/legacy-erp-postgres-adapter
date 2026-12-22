from pydantic import BaseModel, Field

class ControlObjectCreate(BaseModel):
    object_parent: int = Field(0, description="Parent control object ID (0 for root)")
    object_caption: str = Field(..., description="Display caption")
    object_command: str = Field("", description="Command or screen route code")
    object_display: str | None = Field(None, description="Display style")
    object_visible: str = Field("None", description="Visibility level")
    object_strid: str = Field("", description="String ID identifier")
    object_icon: str | None = Field(None, description="Icon name/path")
    object_shortcut: str | None = Field(None, description="Keyboard shortcut")

class ControlObjectUpdate(BaseModel):
    object_parent: int | None = Field(None, description="Parent control object ID")
    object_caption: str | None = Field(None, description="Display caption")
    object_command: str | None = Field(None, description="Command or screen route code")
    object_display: str | None = Field(None, description="Display style")
    object_visible: str | None = Field(None, description="Visibility level")
    object_strid: str | None = Field(None, description="String ID identifier")
    object_icon: str | None = Field(None, description="Icon name/path")
    object_shortcut: str | None = Field(None, description="Keyboard shortcut")

class ControlObjectResponse(BaseModel):
    object_id: int
    object_parent: int
    object_caption: str
    object_command: str
    object_display: str | None
    object_visible: str
    object_strid: str
    object_icon: str | None
    object_shortcut: str | None
