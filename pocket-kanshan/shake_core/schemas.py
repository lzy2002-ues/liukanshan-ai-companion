from datetime import timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)


def valid_zhihu_url(value: str) -> str:
    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 2048:
            raise ValueError("invalid URL length")
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {"zhihu.com", "www.zhihu.com", "zhuanlan.zhihu.com"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443}
            or any(ord(c) < 33 for c in value)
        ):
            raise ValueError("invalid URL")
    except (ValueError, AttributeError) as exc:
        raise ValueError("必须是有效的知乎 HTTPS 链接") from exc
    return value


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ShakeRequest(RequestModel):
    request_id: UUID
    session_id: None = None
    trigger_source: Literal["imu", "mock"]
    client_triggered_at: AwareDatetime
    question_text: str = Field(default="", max_length=500)
    use_zhida: StrictBool = False

    @field_validator("client_triggered_at")
    @classmethod
    def require_utc(cls, value):
        if value.utcoffset() != timedelta(0):
            raise ValueError("时间必须使用 UTC")
        return value

    @model_validator(mode="after")
    def require_public_question(self):
        if self.use_zhida and not self.question_text:
            raise ValueError("使用直答检索需要确认问题")
        return self


class HistoryRequest(RequestModel):
    client_request_id: UUID
    question_text: str = Field(min_length=1, max_length=500)
    zhihu_url: str = Field(min_length=1, max_length=2048)
    answer_summary: str = Field(min_length=1, max_length=1000)

    @field_validator("zhihu_url")
    @classmethod
    def validate_url(cls, value):
        return valid_zhihu_url(value)


class ZhihuMeta(BaseModel):
    url: str
    thumbnail_url: str | None
    author_name: str | None
    author_avatar: str | None
    vote_up_count: int | None
    comment_count: int | None
    search_hash_id: str | None


class MatchedEncounter(BaseModel):
    status: Literal["matched"]
    encounter_id: str
    match_mode: Literal["contextual", "random"]
    content_type: Literal["zhihu_question", "zhihu_answer", "zhihu_article"]
    source: Literal["zhihu_search", "zhihu_hot"]
    content_id: str
    title: str
    summary: str
    match_reason: str
    can_support: Literal[False]
    support_options: list[None] = Field(max_length=0)
    peer_author: None
    zhihu_content: ZhihuMeta
    created_at: str


class EmptyEncounter(BaseModel):
    status: Literal["empty"]
    encounter_id: None
    empty_reason: Literal["no_eligible_content"]
    retry_after_seconds: int


class ShakeEnvelope(BaseModel):
    data: MatchedEncounter | EmptyEncounter
