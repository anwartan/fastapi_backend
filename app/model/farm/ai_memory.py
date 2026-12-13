from datetime import datetime
from sqlalchemy import Column, Text
from sqlmodel import SQLModel, Field


class FarmAIConversation(SQLModel, table=True):
    __tablename__ = "farm_ai_conversation"
    ID: int | None = Field(default=None, primary_key=True)
    UserKey: str = Field(index=True, max_length=100)
    Title: str = Field(max_length=255)
    CreatedAt: datetime = Field(default_factory=datetime.now)
    UpdatedAt: datetime = Field(default_factory=datetime.now)
    IsArchived: bool = Field(default=False)


class FarmAIMessage(SQLModel, table=True):
    __tablename__ = "farm_ai_message"
    ID: int | None = Field(default=None, primary_key=True)
    ConversationID: int = Field(foreign_key="farm_ai_conversation.ID", index=True)
    UserKey: str = Field(index=True, max_length=100)
    Role: str = Field(max_length=20)
    Content: str = Field(sa_column=Column(Text, nullable=False))
    Model: str | None = Field(default=None, max_length=100)
    PromptTokens: int = Field(default=0)
    CompletionTokens: int = Field(default=0)
    CreatedAt: datetime = Field(default_factory=datetime.now)


class FarmAIFeedback(SQLModel, table=True):
    __tablename__ = "farm_ai_feedback"
    ID: int | None = Field(default=None, primary_key=True)
    MessageID: int = Field(foreign_key="farm_ai_message.ID", index=True)
    UserKey: str = Field(index=True, max_length=100)
    Rating: int = Field(ge=1, le=5)
    IsCorrect: bool = Field(default=True)
    Correction: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    Comment: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    Status: str = Field(default="pending", max_length=20)
    ReviewedBy: str | None = Field(default=None, max_length=100)
    CreatedAt: datetime = Field(default_factory=datetime.now)


class FarmAIKnowledge(SQLModel, table=True):
    __tablename__ = "farm_ai_knowledge"
    ID: int | None = Field(default=None, primary_key=True)
    SourceFeedbackID: int | None = Field(default=None, foreign_key="farm_ai_feedback.ID", unique=True, index=True)
    Title: str = Field(max_length=255)
    Content: str = Field(sa_column=Column(Text, nullable=False))
    Category: str | None = Field(default=None, max_length=100)
    Status: str = Field(default="active", max_length=20)
    CreatedBy: str | None = Field(default=None, max_length=100)
    CreatedAt: datetime = Field(default_factory=datetime.now)
    UpdatedAt: datetime = Field(default_factory=datetime.now)
