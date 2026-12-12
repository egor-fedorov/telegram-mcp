"""Public data contracts, independent of Telegram's generated classes."""

from datetime import datetime
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from telegram_mcp.domain.auth_notifications import authentication_notice

ChatType = Literal["private", "group", "channel", "bot", "saved"]
ContentType = Literal["text", "photo", "video", "voice", "audio", "document", "other"]

# Keep the bounded ASCII spelling used by attachment IDs, including marked peers.
CHAT_ID_PATTERN = r"^-?[1-9][0-9]{0,19}$"
MAX_MESSAGE_ID = 2**31 - 1


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Chat(Model):
    id: str
    title: str
    type: ChatType
    username: str | None = None
    is_contact: bool = False
    is_muted: bool = False
    is_archived: bool = False
    is_supergroup: bool = False
    is_forum: bool = False
    is_community: bool = False
    unread_count: int = 0
    unread_mentions_count: int = 0
    marked_unread: bool = False
    matched_folder_ids: list[int] = Field(default_factory=list)
    pinned_in_folder_ids: list[int] = Field(default_factory=list)
    membership: Literal["joined", "not_joined", "unknown"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class PublicChannel(Model):
    id: str
    title: str
    username: str
    url: str
    participants_count: int | None = Field(default=None, ge=0)
    membership: Literal["joined", "not_joined", "unknown"] = "unknown"


class DiscoveryResult(Model):
    channels: list[PublicChannel]
    returned_count: int = Field(ge=0)
    telegram_total_count: int | None = Field(default=None, ge=0)
    locally_truncated: bool = False
    exhaustive: Literal[False] = False


class Folder(Model):
    id: int
    title: str
    position: int
    included_chat_ids: list[str] = Field(default_factory=list)
    pinned_chat_ids: list[str] = Field(default_factory=list)
    excluded_chat_ids: list[str] = Field(default_factory=list)
    include_contacts: bool = False
    include_non_contacts: bool = False
    include_bots: bool = False
    include_groups: bool = False
    include_channels: bool = False
    exclude_muted: bool = False
    exclude_read: bool = False
    exclude_archived: bool = False


class MessageRef(Model):
    chat_id: str = Field(pattern=CHAT_ID_PATTERN)
    message_id: int = Field(gt=0, le=MAX_MESSAGE_ID, strict=True)

    @property
    def key(self) -> str:
        return f"{self.chat_id}:{self.message_id}"


class ForumTopic(Model):
    id: int = Field(gt=0)
    chat_id: str
    title: str | None = None
    created_at: AwareDatetime | None = None
    is_general: bool = False
    is_closed: bool | None = None
    is_hidden: bool | None = None
    is_pinned: bool | None = None
    is_deleted: bool = False
    is_short: bool = False
    unread_count: int | None = Field(default=None, ge=0)
    icon_color: int | None = None
    icon_emoji_id: str | None = None
    root_message_ref: MessageRef | None = None
    top_message_ref: MessageRef | None = None
    url: str | None = None


class Sender(Model):
    id: str | None = None
    name: str | None = None
    type: Literal["user", "chat", "unknown"] = "unknown"


class Entity(Model):
    type: str
    offset: int
    length: int
    url: str | None = None
    language: str | None = None
    user_id: str | None = None
    document_id: str | None = None
    collapsed: bool | None = None
    date: AwareDatetime | None = None
    relative: bool | None = None
    short_time: bool | None = None
    long_time: bool | None = None
    short_date: bool | None = None
    long_date: bool | None = None
    day_of_week: bool | None = None
    old_text: str | None = None


class FormattedText(Model):
    text: str
    entities: list[Entity] = Field(default_factory=list)


class ReactionCount(Model):
    type: Literal["emoji", "custom_emoji", "paid", "empty", "unknown"]
    emoji: str | None = None
    document_id: str | None = None
    count: int = Field(ge=0)
    is_chosen: bool | None = None
    chosen_order: int | None = Field(default=None, ge=0)


class ReactionSummary(Model):
    is_min: bool = False
    reactions_as_tags: bool = False
    results: list[ReactionCount] = Field(default_factory=list)


class PollOption(Model):
    option_id: str
    text: FormattedText


class PollAnswerResult(Model):
    option_id: str
    voter_count: int | None = Field(default=None, ge=0)
    is_chosen: bool | None = None
    is_correct: bool | None = None


class PollResults(Model):
    is_min: bool = False
    total_voters: int | None = Field(default=None, ge=0)
    answers: list[PollAnswerResult] | None = None
    solution: FormattedText | None = None


class PollData(Model):
    id: str
    question: FormattedText
    answers: list[PollOption]
    is_closed: bool = False
    is_quiz: bool = False
    public_voters: bool = False
    multiple_choice: bool = False
    allows_new_answers: bool = False
    revoting_disabled: bool = False
    shuffle_answers: bool = False
    hide_results_until_close: bool = False
    close_period_seconds: int | None = Field(default=None, ge=0)
    closes_at: AwareDatetime | None = None
    results: PollResults | None = None


class Attachment(Model):
    id: str
    type: ContentType
    name: str | None = None
    mime_type: str | None = None
    size: int | None = None


class SavedFile(Model):
    local_path: str
    metadata_path: str
    size: int = Field(ge=0)
    sha256: str
    saved_at: AwareDatetime


class DownloadResult(Model):
    attachment_id: str
    message_ref: MessageRef
    name: str
    mime_type: str
    size: int = Field(ge=0)
    sha256: str
    local_path: str
    resource_uri: str
    expires_at: AwareDatetime
    saved_file: SavedFile | None = None


class ForwardOrigin(Model):
    sender_id: str | None = None
    name: str | None = None
    message_ref: MessageRef | None = None
    sent_at: datetime | None = None
    post_author: str | None = None
    saved_from_ref: MessageRef | None = None
    saved_from_sender_id: str | None = None
    saved_from_name: str | None = None
    saved_at: datetime | None = None


class WebPage(Model):
    status: Literal["available", "pending", "empty", "not_modified"]
    id: str | None = None
    url: str | None = None
    display_url: str | None = None
    type: str | None = None
    site_name: str | None = None
    title: str | None = None
    description: str | None = None
    author: str | None = None
    pending_until: AwareDatetime | None = None


class MessageButton(Model):
    button_id: str
    text: str
    type: str
    url: str | None = None


class ReplyMarkup(Model):
    type: Literal["inline", "keyboard", "hide", "force_reply"]
    rows: list[list[MessageButton]] = Field(default_factory=list)


def _entity_fragments(entities: list[Entity] | None) -> list[str]:
    parts: list[str] = []
    for entity in entities or ():
        if entity.url:
            parts.append(entity.url)
        if entity.old_text:
            parts.append(entity.old_text)
    return parts


def _webpage_fragments(web_page: WebPage | None) -> list[str]:
    if web_page is None:
        return []
    values = (
        web_page.url,
        web_page.display_url,
        web_page.site_name,
        web_page.title,
        web_page.description,
        web_page.author,
    )
    return [value for value in values if value]


def _markup_fragments(reply_markup: ReplyMarkup | None) -> list[str]:
    if reply_markup is None:
        return []
    parts: list[str] = []
    for row in reply_markup.rows:
        for button in row:
            parts.append(button.text)
            if button.url:
                parts.append(button.url)
    return parts


def _poll_fragments(poll: PollData | None) -> list[str]:
    if poll is None:
        return []
    parts = [poll.question.text, *_entity_fragments(poll.question.entities)]
    for answer in poll.answers:
        parts.append(answer.text.text)
        parts.extend(_entity_fragments(answer.text.entities))
    if poll.results is not None and poll.results.solution is not None:
        parts.append(poll.results.solution.text)
        parts.extend(_entity_fragments(poll.results.solution.entities))
    return parts


def message_auth_fragments(
    *,
    text: str = "",
    entities: list[Entity] | None = None,
    web_page: WebPage | None = None,
    reply_markup: ReplyMarkup | None = None,
    poll: PollData | None = None,
) -> list[str]:
    """Extract only user-visible text and URLs for authentication-notice filtering."""
    parts = [
        text,
        *_entity_fragments(entities),
        *_webpage_fragments(web_page),
        *_markup_fragments(reply_markup),
        *_poll_fragments(poll),
    ]
    return [part for part in parts if part]


class Message(Model):
    message_ref: MessageRef
    chat: Chat
    sender: Sender = Field(default_factory=Sender)
    sent_at: AwareDatetime
    edited_at: AwareDatetime | None = None
    text: str = ""
    content_type: ContentType = "text"
    has_link: bool = False
    web_page: WebPage | None = None
    entities: list[Entity] = Field(default_factory=list)
    reply_to: MessageRef | None = None
    thread_ref: MessageRef | None = None
    topic_id: int | None = Field(default=None, gt=0, le=2**31 - 1)
    forward_origin: ForwardOrigin | None = None
    attachments: list[Attachment] = Field(default_factory=list)
    album_id: str | None = None
    view_count: int | None = Field(default=None, ge=0)
    forward_count: int | None = Field(default=None, ge=0)
    reply_count: int | None = Field(default=None, ge=0)
    reactions: ReactionSummary | None = None
    poll: PollData | None = None
    url: str | None = None
    text_offset: int = 0
    text_total_length: int = 0
    next_text_offset: int | None = None
    outgoing: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    reply_markup: ReplyMarkup | None = Field(default=None, exclude_if=lambda value: value is None)
    revision: str | None = Field(default=None, exclude_if=lambda value: value is None)
    omission_reason: Literal["AUTH_NOTIFICATION_FILTERED"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def filter_authentication_notice(self) -> Self:
        # Also runs when reopening persisted batches. No credential-derived hash survives.
        fragments = message_auth_fragments(
            text=self.text,
            entities=self.entities,
            web_page=self.web_page,
            reply_markup=self.reply_markup,
            poll=self.poll,
        )
        if self.omission_reason or (
            bool(fragments) and authentication_notice("\n".join(fragments))
        ):
            safe = {"message_ref", "chat", "sent_at", "outgoing", "omission_reason"}
            for name, field in type(self).model_fields.items():
                if name not in safe:
                    setattr(self, name, field.get_default(call_default_factory=True))
            self.content_type = "other"
            self.omission_reason = "AUTH_NOTIFICATION_FILTERED"
        return self


class Issue(Model):
    code: str
    message: str
    chat_id: str | None = None
    message_ref: MessageRef | None = None
    retry_after_seconds: int | None = None
    input_index: int | None = Field(default=None, ge=0)


class Scope(Model):
    folder_ids: list[int] = Field(default_factory=list)
    chat_ids: list[str] = Field(default_factory=list)
    resolved_at: AwareDatetime
    pending_chat_ids: list[str] = Field(default_factory=list)
    complete: bool = True


class SearchProgress(Model):
    sources_total: int = Field(ge=0)
    sources_started: int = Field(default=0, ge=0)
    sources_ready: int = Field(ge=0)
    sources_exhausted: int = Field(ge=0)
    rpc_pages_this_call: int = Field(ge=0)


class TraversalBudget(Model):
    """Cumulative limits of one bounded traversal, carried by its cursor."""

    max_sources: int = Field(ge=1, le=1000)
    max_messages: int = Field(ge=1, le=1000)
    emitted_messages: int = Field(default=0, ge=0)
    exhausted: bool = False


class Page(Model):
    messages: list[Message] = Field(default_factory=list)
    next_cursor: str | None = None
    scope: Scope
    issues: list[Issue] = Field(default_factory=list)
    order: Literal["newest_first", "oldest_first"] = "newest_first"
    ordering: Literal["page", "global"] = "global"
    thread_root: MessageRef | None = None
    topic_id: int | None = Field(default=None, gt=0, le=2**31 - 1)
    progress: SearchProgress | None = None
    budget: TraversalBudget | None = None


class TopicPage(Model):
    topics: list[ForumTopic]
    next_cursor: str | None = None
    scope: Scope
    issues: list[Issue] = Field(default_factory=list)
    telegram_total_count: int | None = None
    order: Literal["creation_date", "last_message_date"] | None = None


class ChatPage(Model):
    chats: list[Chat]
    next_cursor: str | None = None
    scope: Scope


class MessageResult(Model):
    messages: list[Message]
    issues: list[Issue] = Field(default_factory=list)


class AlbumResult(Model):
    anchor_ref: MessageRef
    album_id: str
    messages: list[Message] = Field(default_factory=list, max_length=201)
    order: Literal["oldest_first"] = "oldest_first"
    completeness: Literal["unknown"] = "unknown"
    scan_limit: int = Field(ge=1, le=100)
    scanned_before: int = Field(default=0, ge=0, le=100)
    scanned_after: int = Field(default=0, ge=0, le=100)
    before_exhausted: bool | None = None
    after_exhausted: bool | None = None
    issues: list[Issue] = Field(default_factory=list)


class ContextResult(Model):
    anchor: Message | None = None
    before: list[Message] = Field(default_factory=list)
    after: list[Message] = Field(default_factory=list)
    reply_chain: list[Message] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)


def is_retryable(code: str) -> bool:
    return code in {"RATE_LIMITED", "CONNECTION_ERROR", "TELEGRAM_UNAVAILABLE", "CATALOG_LOADING"}


class ToolError(Exception):
    def __init__(
        self, code: str, message: str, retry_after: int | None = None, *, scope: str | None = None
    ):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.detail = message
        self.retry_after = retry_after
        self.scope = scope

    @property
    def retryable(self) -> bool:
        return is_retryable(self.code)

    def issue(
        self,
        chat_id: str | None = None,
        ref: MessageRef | None = None,
        input_index: int | None = None,
    ) -> Issue:
        return Issue(
            code=self.code,
            message=self.detail,
            chat_id=chat_id,
            message_ref=ref,
            retry_after_seconds=self.retry_after,
            input_index=input_index,
        )
