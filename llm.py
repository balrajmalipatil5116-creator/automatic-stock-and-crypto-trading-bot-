"""One function, chat(), that talks to whichever AI provider has a key in .env.
Order for CHAT_PROVIDER=auto: Gemini -> OpenAI -> Anthropic (Claude)."""
import os

import config

MAX_HISTORY = 20
MAX_CHARS = 4000


class LLMUnavailable(Exception):
    pass


def available_provider():
    p = config.CHAT_PROVIDER
    has = {
        "gemini": bool(config.GEMINI_API_KEY),
        "openai": bool(config.OPENAI_API_KEY),
        "anthropic": bool(config.ANTHROPIC_API_KEY),
    }
    if p in has:
        return p if has[p] else None
    for name in ("gemini", "openai", "anthropic"):
        if has[name]:
            return name
    return None


def clean_history(history):
    """Keep only valid user/assistant text turns, merge same-role neighbours, start and end on 'user'."""
    out = []
    for h in (history or [])[-MAX_HISTORY:]:
        role = h.get("role")
        text = h.get("content")
        if role not in ("user", "assistant") or not isinstance(text, str) or not text.strip():
            continue
        text = text.strip()[:MAX_CHARS]
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n" + text
        else:
            out.append({"role": role, "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    while out and out[-1]["role"] != "user":
        out.pop()
    return out


def _configured_providers():
    """Preferred provider first, then every other provider that has a key (used as automatic fallback)."""
    first = available_provider()
    if not first:
        return []
    keys = {"gemini": config.GEMINI_API_KEY, "openai": config.OPENAI_API_KEY, "anthropic": config.ANTHROPIC_API_KEY}
    return [first] + [n for n in ("gemini", "openai", "anthropic") if n != first and keys[n]]


def chat(history, system, temperature=0.5, max_tokens=1500):
    """history: [{"role": "user"|"assistant", "content": str}, ...] ending with the new user message.
    Returns (reply_text, provider_name). Tries every configured provider (and, for Gemini, every fallback
    model) before giving up. Raises LLMUnavailable if no key / all calls fail."""
    msgs = clean_history(history)
    if not msgs:
        raise LLMUnavailable("Empty conversation.")
    providers = _configured_providers()
    if not providers:
        raise LLMUnavailable("No AI key configured.")
    fns = {"gemini": _gemini, "openai": _openai, "anthropic": _anthropic}
    errors = []
    for provider in providers:
        try:
            return fns[provider](msgs, system, temperature, max_tokens), provider
        except Exception as e:
            errors.append(f"{provider}: {str(e)[:200]}")
    raise LLMUnavailable("; ".join(errors))


_good_gemini_model = None   # remember the model that worked so we don't retry dead ones every message


def _gemini(msgs, system, temperature, max_tokens):
    global _good_gemini_model
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=config.GEMINI_API_KEY)
    contents = [types.Content(role="user" if m["role"] == "user" else "model",
                              parts=[types.Part(text=m["content"])]) for m in msgs]
    cfg = types.GenerateContentConfig(system_instruction=system, temperature=temperature,
                                      max_output_tokens=max_tokens)
    candidates = []
    for m in [_good_gemini_model, config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS:
        if m and m not in candidates:
            candidates.append(m)
    last = None
    for model in candidates:
        try:
            r = client.models.generate_content(model=model, contents=contents, config=cfg)
        except Exception as e:
            last = e
            text = str(e)
            # model retired / not found / overloaded -> try the next model; anything else (bad key...) -> stop
            if any(t in text for t in ("404", "NOT_FOUND", "no longer available", "503", "UNAVAILABLE", "429")):
                continue
            raise
        if not r.text:
            raise LLMUnavailable("Gemini returned an empty answer (it may have been blocked by a safety filter).")
        _good_gemini_model = model
        return r.text
    raise LLMUnavailable(f"no Gemini model available ({last})")


def _openai(msgs, system, temperature, max_tokens):
    from openai import OpenAI

    client = OpenAI(api_key=config.OPENAI_API_KEY)
    r = client.chat.completions.create(
        model=config.OPENAI_MODEL, temperature=temperature, max_tokens=max_tokens,
        messages=[{"role": "system", "content": system}] + msgs)
    return r.choices[0].message.content or ""


def _anthropic(msgs, system, temperature, max_tokens):
    import anthropic

    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    r = client.messages.create(model=config.CLAUDE_MODEL, max_tokens=max_tokens, temperature=temperature,
                               system=system, messages=msgs)
    return "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
