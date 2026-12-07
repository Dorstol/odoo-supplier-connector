from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.orm import mapped_column

UuidPK = Annotated[UUID, mapped_column(primary_key=True, default=uuid4)]
ClientFK = Annotated[UUID, mapped_column(ForeignKey("clients.id"), index=True)]
# clock_timestamp() is the moment of the change; now() would be the start of the transaction.
CreatedAt = Annotated[
    datetime, mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
]
UpdatedAt = Annotated[
    datetime,
    mapped_column(
        DateTime(timezone=True),
        server_default=func.clock_timestamp(),
        onupdate=func.clock_timestamp(),
        index=True,
    ),
]
