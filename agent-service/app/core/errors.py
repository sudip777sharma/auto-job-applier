"""Structured errors shared across the agent service.

Every error carries a machine-readable ``code`` so the workflow can decide
between retrying, handing off to the user, or failing the task.
"""

from __future__ import annotations


class AgentError(Exception):
    """Base class for all expected, classified failures."""

    code: str = "agent_error"
    retryable: bool = False

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message)
        self.detail = detail or {}


class SnapshotParseError(AgentError):
    code = "snapshot_parse_error"


class PolicyViolation(AgentError):
    """A requested action is outside the allowed policy. Never retried."""

    code = "policy_violation"


class ToolUnavailable(AgentError):
    """A required MCP tool is missing or its schema changed."""

    code = "tool_unavailable"


class ToolCallFailed(AgentError):
    code = "tool_call_failed"
    retryable = True


class ApprovalRequired(AgentError):
    """An irreversible action was attempted without a matching approval."""

    code = "approval_required"


class PageChangedSinceReview(ApprovalRequired):
    """The job, a field value or the submit control differs from what the user approved."""

    code = "page_changed_since_review"


class SubmitAlreadyAttempted(ApprovalRequired):
    """A submit click for this approval was already attempted, possibly before a crash."""

    code = "submit_already_attempted"


class PausedByUser(AgentError):
    """The user took control of the agent's browser; raised at the next browser call, between two actions."""

    code = "paused_by_user"


class PageDidNotLoad(AgentError):
    """The browser shows its own error page (chrome-error://) instead of the site's page."""

    code = "page_did_not_load"


class DomainNotApproved(PolicyViolation):
    """Navigation to a host the user has not approved. The UI asks the user."""

    code = "domain_not_approved"
