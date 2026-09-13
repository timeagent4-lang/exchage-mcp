from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator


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


class SearchMailParams(RequesterParams):
    query: str = ''
    aqs: Optional[str] = None
    folder: Literal['inbox', 'drafts', 'sent'] = 'inbox'
    since: Optional[str] = None
    until: Optional[str] = None
    is_unread: Optional[bool] = None
    has_attachments: Optional[bool] = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=10, ge=1, le=50)
    include_body: bool = True

    @model_validator(mode='after')
    def validate_query_mode(self):
        if self.aqs is not None:
            if not self.aqs.strip():
                raise ValueError('aqs must not be empty')
            if self.query or any(value is not None for value in (self.since, self.until, self.is_unread, self.has_attachments)):
                raise ValueError('aqs cannot be combined with query or structured filters')
        return self


class CreateMailDraftParams(RequesterParams):
    subject: str = ''
    body: str
    to_emails: str = ""
    cc_emails: str = ''
    bcc_emails: str = ''
    mode: Literal['new', 'reply', 'reply_all', 'forward'] = 'new'
    reply_to: Optional[str] = None

    @model_validator(mode='after')
    def validate_reply(self):
        if self.mode != 'new' and not (self.reply_to and self.reply_to.strip()):
            raise ValueError('reply_to is required for reply/forward drafts')
        return self


class CreateMeetingParams(RequesterParams):
    subject: str
    body: str
    start_date: str
    to_emails: str = ""
    end_date: Optional[str] = None


class ListMeetingsParams(RequesterParams):
    num_days: int = 10


ItemId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ListFoldersParams(RequesterParams):
    pass


class GetMessageParams(RequesterParams):
    message_id: ItemId
    clean_body: bool = False
    max_body_chars: int = Field(default=10000, ge=1, le=100000)
    body_offset: int = Field(default=0, ge=0)


class GetThreadParams(RequesterParams):
    message_id: ItemId
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=50)


class GetAttachmentParams(RequesterParams):
    message_id: ItemId
    attachment_id: Optional[ItemId] = None
    mode: Literal['auto', 'info', 'text'] = 'auto'


class MailboxOverviewParams(RequesterParams):
    limit: int = Field(default=5, ge=1, le=50)


class ConfirmationParams(RequesterParams):
    confirm: bool = False
    confirmation_id: Optional[str] = None


class UpdateDraftParams(RequesterParams):
    draft_id: ItemId
    subject: Optional[str] = None
    body: Optional[str] = None
    to_emails: Optional[str] = None
    cc_emails: Optional[str] = None
    bcc_emails: Optional[str] = None


class SendDraftParams(ConfirmationParams):
    draft_id: ItemId


class DeleteDraftParams(ConfirmationParams):
    draft_id: ItemId


class UpdateMessagesParams(RequesterParams):
    ids: list[ItemId] = Field(min_length=1, max_length=50)
    set_read: Optional[bool] = None
    categories_add: Optional[list[str]] = Field(default=None, max_length=50)
    categories_remove: Optional[list[str]] = Field(default=None, max_length=50)


class MoveMessagesParams(RequesterParams):
    ids: list[ItemId] = Field(min_length=1, max_length=50)
    to_folder: Literal['inbox', 'sent']


class DeleteMessagesParams(ConfirmationParams):
    ids: list[ItemId] = Field(min_length=1, max_length=50)


class GetEventParams(RequesterParams):
    event_id: ItemId


class UpdateEventParams(ConfirmationParams):
    event_id: ItemId
    subject: Optional[str] = None
    body: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None
    location: Optional[str] = None
    notify_attendees: bool = False


class RespondToEventParams(ConfirmationParams):
    event_id: ItemId
    response: Literal['accept', 'tentative', 'decline']
    message: Optional[str] = None


class CancelEventParams(ConfirmationParams):
    event_id: ItemId
    message: Optional[str] = None
