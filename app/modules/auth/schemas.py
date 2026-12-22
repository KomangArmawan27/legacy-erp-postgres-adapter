
from pydantic import BaseModel


class LoginRequest(BaseModel):
    login: str
    password: str

class ChangePasswordRequest(BaseModel):
    currentPassword: str
    newPassword: str

class ResetPasswordRequest(BaseModel):
    userId: int

class RefreshRequest(BaseModel):
    refreshToken: str

class UserInfo(BaseModel):
    id: int
    login: str
    name: str
    roles: list[str]
    ccId: int | None = None
    divId: int | None = None
    wareId: int | None = None

class TokenResponse(BaseModel):
    accessToken: str
    refreshToken: str
    expiresIn: int
    user: UserInfo
