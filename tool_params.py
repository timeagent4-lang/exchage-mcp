from typing import Optional

from pydantic import BaseModel, ConfigDict, field_validator


class RequesterParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lanid: str
    name: str

    @field_validator("lanid", "name")
    @classmethod
    def normalize_requester_field(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("requester field must not be empty")
        return normalized


class ListEmailsParams(RequesterParams):
    pass


class TodoEmailsParams(RequesterParams):
    pass


class SummaryYesterdayParams(RequesterParams):
    unread_only: bool = False


class SearchMailParams(RequesterParams):
    query: str
    limit: int = 10


class CreateMailDraftParams(RequesterParams):
    subject: str
    body: str
    to_emails: str = ""


class CreateMeetingParams(RequesterParams):
    subject: str
    body: str
    start_date: str
    to_emails: str = ""
    end_date: Optional[str] = None


class ListMeetingsParams(RequesterParams):
    num_days: int = 10
