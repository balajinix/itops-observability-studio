"""No-op stand-in for agent_analytics.instrumentation.agent_analytics_sdk."""


def initialize_logging(*args, **kwargs):
    return None


def __getattr__(name):  # any other SDK function: accept the call and do nothing
    return lambda *args, **kwargs: None
