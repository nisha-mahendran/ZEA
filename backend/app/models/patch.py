from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=5, max_length=500)
]

FilePath = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]

MAX_EDIT_CHARS = 4000
MAX_PATCH_CHARS = 12_000


class FileEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: FilePath
    # No whitespace stripping here: the match must be exact, including indentation.
    old_text: str = Field(min_length=1, max_length=MAX_EDIT_CHARS)
    new_text: str = Field(max_length=MAX_EDIT_CHARS)
    reason: ShortText

    @model_validator(mode="after")
    def check_text(self):
        if not self.old_text.strip():
            raise ValueError("old_text must contain more than whitespace")
        if self.old_text == self.new_text:
            raise ValueError("new_text must differ from old_text")
        if "\x00" in self.old_text or "\x00" in self.new_text:
            raise ValueError("text must not contain null characters")
        return self


class Patch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: ShortText
    diagnosis_event_id: int = Field(ge=1)
    edits: list[FileEdit] = Field(min_length=1, max_length=5)
    risk_notes: list[ShortText] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def check_total_size(self):
        total = sum(len(edit.old_text) + len(edit.new_text) for edit in self.edits)
        if total > MAX_PATCH_CHARS:
            raise ValueError(f"the patch is too large ({total} characters)")
        return self


class PatchReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patch: Patch | None = None
    cannot_patch_reason: ShortText | None = None

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.patch is None) == (self.cannot_patch_reason is None):
            raise ValueError(
                "give either a patch or cannot_patch_reason, not both or neither"
            )
        return self