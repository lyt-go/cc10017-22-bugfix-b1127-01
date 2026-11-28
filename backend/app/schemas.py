"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    # 封孔类动作同时返回交接回执，便于接班班组判断在途/办结与可执行动作
    receipt: dict[str, Any] | None = None
    available_actions: list[str] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    # 动作附带参数，如申请封孔指定的末轮日志 id、末轮更正的更正资料
    values: dict[str, Any] = Field(default_factory=dict)
