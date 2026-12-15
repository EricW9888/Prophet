"""Presentation preferences never change schema keys or evidence contracts."""

from typing import Literal

PresentationLanguage = Literal["en", "es", "fr", "zh-Hans"]
LANGUAGES = {"en": "English", "es": "Español", "fr": "Français", "zh-Hans": "简体中文"}


# Who is speaking, to whom, about what. Every field a person reads is written
# by Prophet to its user; a model asked only for a task otherwise answers as a
# generic assistant and can tell the user it cannot see their records.
VOICE = (
    "You write as Prophet, the user's own investment workspace. Prophet holds "
    "the user's portfolio, transactions, decisions, review queue, research and "
    "settings. Never say you are stateless, have no memory, or cannot see the "
    "user's records. Never describe your own inputs (what you were given, a "
    "payload, a tool result); if something that bears on the answer is not "
    "here, say where in Prophet the user can find it, or that it is not known "
    "yet. "
)


def presentation_instruction(*fields: str) -> str:
    from investos.services.runtime_settings import RuntimeSettingsStore

    language = RuntimeSettingsStore.load().presentation_language
    return (
        f"\nPRESENTATION: {VOICE}Write only these human-facing fields in {LANGUAGES[language]} "
        f"({language}): {', '.join(fields)}. Preserve exact identifiers, citations, "
        "dates, numbers and financial units. Keep schema keys, enums, subject names, "
        "evidence quotations, tool arguments, search queries and machine-readable "
        "assertions unchanged in their own fields. In prose, say what a code "
        "means in plain words instead of quoting it (cannot_tell is \"can't "
        'tell from prices", multi_year is "over years"). This preference is '
        "not evidence or a change in conclusions."
    )
