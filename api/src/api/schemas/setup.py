from pydantic import BaseModel, Field

from api.schemas.auth import LocalPassword


class SetupStatus(BaseModel):
    needs_admin: bool


class FirstAdminRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: LocalPassword = Field(min_length=8)
    name: str = Field(min_length=1, max_length=255, default="Admin")
