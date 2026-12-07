from __future__ import annotations

from sqlalchemy.orm import Mapped, mapped_column

from src.core.annotations import CreatedAt, UpdatedAt, UuidPK
from src.core.database import Base


class Client(Base):
    """A company that buys from the supplier through the API."""

    __tablename__ = "clients"

    id: Mapped[UuidPK]
    name: Mapped[str] = mapped_column(unique=True)
    api_key_hash: Mapped[str] = mapped_column(unique=True)
    # Empty when the client takes updates by polling only.
    webhook_url: Mapped[str]
    webhook_secret: Mapped[str]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]
