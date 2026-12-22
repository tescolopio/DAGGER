"""Bounded worker context sent along milestone dependency edges."""

from typing import TypedDict


class Handoff(TypedDict):
    milestone_id: str
    container_id: str
    output: str
