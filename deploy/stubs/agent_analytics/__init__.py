"""A no-op stand-in for the agent-analytics SDK, which is not public.

The agents call agent_analytics_sdk.initialize_logging() at import time. Put deploy/stubs on
PYTHONPATH (the container does) so they start without the real package. With the real SDK
installed in an agent's environment, that one takes precedence only if it comes first on the path.
"""
