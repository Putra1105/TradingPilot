import uuid
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class IncomingSignalMessage(BaseModel):
    """A raw chat message as placed on the signal queue by a listener. Text is untrusted."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tenant_id: uuid.UUID
    source_kind: Literal["telegram"] = "telegram"
    external_chat_id: str = Field(min_length=1, max_length=64)
    external_message_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=20000)
    received_at: AwareDatetime
