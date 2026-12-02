"""Privacy context: keeping personal data away from the model and the output."""

from retail_agent.domain.privacy.policy import (
    DEFAULT_MIN_GROUP_SIZE,
    PrivacyPolicy,
    Sensitivity,
)

__all__ = ["DEFAULT_MIN_GROUP_SIZE", "PrivacyPolicy", "Sensitivity"]
