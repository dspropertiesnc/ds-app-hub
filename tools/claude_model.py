"""Which Claude model the hub's tools use, kept current automatically.

By default every tool runs on the newest Claude Sonnet model on the account. The hub asks
Anthropic's Models API for it and caches the answer for a few hours, so when Anthropic ships
a new Sonnet the tools move to it on their own, and a retired model never breaks a tool.

Pinning a model is still possible: set ANTHROPIC_MODEL (all tools) or a tool's own variable
(LISTING_MODEL, PUNCHLIST_MODEL, ...). If a pinned model is later retired, the call falls
back to the newest Sonnet instead of failing, and the Render log says so.
"""
import os
import threading
import time

# Used only when the Models API can't be reached. Update it when convenient; nothing breaks if it ages.
FALLBACK_MODEL = "claude-sonnet-5-5"
FAMILY = os.getenv("CLAUDE_MODEL_FAMILY", "claude-sonnet")   # e.g. "claude-opus" to track Opus instead
CACHE_SECONDS = 6 * 3600

_lock = threading.Lock()
_cache = {"model": None, "at": 0.0}


def configured(*env_names):
    """The pinned model for a tool, or None to use the newest Sonnet.
    Checks the tool's own variables first, then ANTHROPIC_MODEL."""
    for name in list(env_names) + ["ANTHROPIC_MODEL"]:
        val = (os.getenv(name) or "").strip()
        if val:
            return val
    return None


def latest(client=None, refresh=False):
    """Newest model in FAMILY that the account can use (cached)."""
    with _lock:
        if not refresh and _cache["model"] and time.time() - _cache["at"] < CACHE_SECONDS:
            return _cache["model"]
    found = None
    try:
        if client is None:
            from anthropic import Anthropic
            client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        best = None
        try:
            models = client.models.list(limit=100, lifecycle=["active"])   # skip deprecated/retired
        except TypeError:   # older SDK without the lifecycle filter
            models = client.models.list(limit=100)
        for m in models:
            mid = getattr(m, "id", "") or ""
            if not mid.startswith(FAMILY):
                continue
            created = getattr(m, "created_at", None)
            key = created.timestamp() if hasattr(created, "timestamp") else 0
            if best is None or key > best[0]:
                best = (key, mid)
        found = best[1] if best else None
    except Exception as e:  # no network, old SDK, test double: use the fallback
        print("[claude_model] couldn't list models, using fallback:", e)
    model = found or FALLBACK_MODEL
    with _lock:
        _cache.update(model=model, at=time.time())
    return model


def _is_missing_model(err):
    text = str(err).lower()
    return "not_found" in text and "model" in text or getattr(err, "status_code", None) == 404


def _forced_tool_refused(err, kwargs):
    tc = kwargs.get("tool_choice") or {}
    return tc.get("type") in ("tool", "any") and "tool_choice" in str(err)


def _auto_tool(kwargs):
    """Some models refuse a forced tool_choice ("type tool/any not supported for this model"). Ask for the
    same tool with tool_choice auto and an instruction instead; callers already read the tool_use block."""
    tc = kwargs.get("tool_choice") or {}
    name = tc.get("name") or ((kwargs.get("tools") or [{}])[0]).get("name", "")
    rule = "Answer only by calling the %s tool, once." % name if name else "Answer only by calling one of the tools."
    sysp = kwargs.get("system")
    if isinstance(sysp, list):
        sysp = sysp + [{"type": "text", "text": rule}]
    else:
        sysp = ((sysp + "\n\n") if sysp else "") + rule
    return dict(kwargs, tool_choice={"type": "auto"}, system=sysp)


def create(client, model=None, **kwargs):
    """client.messages.create with the right model, recovering from a retired one, and from a model that
    won't take a forced tool_choice."""
    use = model or latest(client)
    try:
        return client.messages.create(model=use, **kwargs)
    except Exception as e:
        if _forced_tool_refused(e, kwargs):
            print("[claude_model] %s won't force a tool; asking with tool_choice auto" % use)
            return create(client, use, **_auto_tool(kwargs))
        if not _is_missing_model(e):
            raise
        newest = latest(client, refresh=True)
        if newest == use:
            raise
        print("[claude_model] model %r isn't available (%s); retrying with %r" % (use, e, newest))
        return client.messages.create(model=newest, **kwargs)
