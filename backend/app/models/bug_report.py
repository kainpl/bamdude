from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class BugReport(Base):
    __tablename__ = "bug_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    description: Mapped[str] = mapped_column(Text)
    reporter_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    github_issue_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    github_issue_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="submitted")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # The support pack uploaded after the report (services/bug_report_pack.py, m284).
    # ``pack_status``: none · pending · uploading · uploaded · failed · unsupported;
    # ``pack_error`` names why a failed one failed. The key and its URL are the
    # relay's one-time upload grant, kept only until the pack is received or the
    # key expires — never a contact, which is not kept here at all.
    pack_status: Mapped[str] = mapped_column(String(20), default="none", server_default="none")
    pack_error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pack_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    pack_upload_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pack_token: Mapped[str | None] = mapped_column(String(100), nullable=True)
    pack_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
