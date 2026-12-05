"""The causes and fixes an investigation can name. The agent chooses from these, and the
scorer compares its choice with each scenario's written answer."""

CATEGORIES = {
    "connection_pool_too_small": "a setting gives too few database connections, so requests queue",
    "query_timeout_too_short": "a setting gives up on database queries too early",
    "unbounded_cache": "a setting lets a cache grow without limit",
    "invalid_setting_value": "a setting holds a value or name the app cannot use",
    "slow_dependency": "a database or service the app relies on became slow, with no deploy",
    "failing_dependency": "a database or service the app relies on returns errors, with no deploy",
    "memory_leak_in_code": "memory keeps growing and no setting change explains it",
    "llm_provider_slow": "the language model provider became slow",
    "llm_provider_outage": "the language model provider returns errors",
    "llm_timeout_too_short": "a setting gives up on model calls too early",
    "oversized_llm_context": "far more text than usual is sent to the model, raising cost",
    "expensive_model": "a setting switched to a costlier model",
    "prompt_regression": "a prompt change makes answers wrong or made up",
    "wrong_search_index": "a setting points search at the wrong or outdated articles",
    "retrieval_quality_drop": "search results got worse, with no deploy",
    "unknown": "the evidence is not enough to say",
}

# What a fix may be. Nothing is ever carried out in Phase 1: these are suggestions.
FIX_ACTIONS = {
    "rollback": "go back to an earlier revision of one service (name the revision)",
    "scale_up": "give one service more instances or memory",
    "escalate": "change nothing; tell a human what to check",
    "none": "no action needed",
}
