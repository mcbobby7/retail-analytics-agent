"""Personalization context: per-user preferences and the editable persona."""

from retail_agent.domain.personalization.persona import Persona
from retail_agent.domain.personalization.preferences import (
    AnalysisDepth,
    AnswerFormat,
    UserPreferences,
    VisualStyle,
)

__all__ = ["AnalysisDepth", "AnswerFormat", "Persona", "UserPreferences", "VisualStyle"]
