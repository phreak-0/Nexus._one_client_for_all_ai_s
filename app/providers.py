import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple
from app.cli_auth import cli_ready_for, find_binary_path, inspect_cli_status, run_cli_prompt
from app.models import ModelSpec


_AGY_STREAM_BROKEN = [False]


class QuotaExceededError(Exception):
    pass


def _post_json(
    url: str,
    headers: Dict[str, str],
    payload: object,
    timeout: float = 60.0,
) -> Tuple[int, Dict[str, object]]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        if exc.code == 429:
            raise QuotaExceededError(f"Quota or rate limit exhausted (429): {err_body}") from exc
        raise RuntimeError(f"HTTP {exc.code}: {err_body}") from exc


def _gemini_fast_config(model_name: str, fast: bool) -> Dict[str, object]:
    """Cuts hidden 'thinking' tokens for easy prompts (the main source of multi-second 'hello' replies)."""
    if not fast:
        return {}
    if "2.5" in model_name:
        if "pro" in model_name:
            return {}  # 2.5 Pro cannot disable thinking
        return {"thinkingConfig": {"thinkingBudget": 0}}
    if "gemini-3" in model_name or "gemini-4" in model_name:
        return {"thinkingConfig": {"thinkingLevel": "LOW"}}
    return {}


def _gemini_stream(
    model_name: str,
    api_key: str,
    payload: Dict[str, object],
    timeout: float,
    on_delta: Optional[Callable[[str], None]],
) -> Tuple[str, int]:
    """Server-sent-events streaming: first words arrive as soon as the model emits them.
    The key travels in a header (not the URL) so it never lands in logs."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:streamGenerateContent?alt=sse"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    parts: List[str] = []
    tokens = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw in resp:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    data = json.loads(line[5:].strip())
                except Exception:
                    continue
                for cand in data.get("candidates", []) or []:
                    for part in (cand.get("content", {}) or {}).get("parts", []) or []:
                        if part.get("thought"):
                            continue
                        t = part.get("text", "")
                        if t:
                            parts.append(t)
                            if on_delta:
                                on_delta("".join(parts))
                usage = data.get("usageMetadata") or {}
                if usage.get("totalTokenCount"):
                    tokens = int(usage["totalTokenCount"])
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        if exc.code == 429:
            raise QuotaExceededError(f"Quota or rate limit exhausted (429): {err_body}") from exc
        raise RuntimeError(f"HTTP {exc.code}: {err_body}") from exc
    text = "".join(parts)
    if not text:
        raise RuntimeError("Gemini returned an empty response.")
    return text, tokens or max(1, len(text) // 4)


def _image_b64(path: str) -> Optional[Tuple[str, str]]:
    import base64
    import mimetypes
    try:
        if os.path.getsize(path) > 12_000_000:
            return None
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as fh:
            return mime, base64.b64encode(fh.read()).decode("ascii")
    except OSError:
        return None


def call_gemini_image(
    api_key: str,
    prompt: str,
    timeout: float = 90.0,
) -> Tuple[str, str, int]:
    """Generates an image exclusively via Gemini image generation models. Returns (image_b64, caption, tokens)."""
    cleaned_key = api_key.strip()
    if not cleaned_key:
        raise ValueError("Missing Gemini API key for exclusive Gemini image generation.")

    last_err: Exception = RuntimeError("Gemini image generation failed.")
    for model_name in ("gemini-2.5-flash-image", "gemini-3.1-flash-lite-image"):
        try:
            query = urllib.parse.urlencode({"key": cleaned_key})
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?{query}"
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
            }
            _, data = _post_json(url, {"Content-Type": "application/json"}, payload, timeout)
            candidates = data.get("candidates", [])
            parts = candidates[0]["content"]["parts"]  # type: ignore[index]
            img_b64 = ""
            captions: List[str] = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    img_b64 = str(inline["data"])
                elif part.get("text"):
                    captions.append(str(part["text"]))

            if not img_b64:
                raise RuntimeError("No image payload returned by Gemini.")
            usage = data.get("usageMetadata", {})
            tokens = int(usage.get("totalTokenCount", 1290))  # type: ignore[union-attr]
            caption = "\n".join(captions).strip() or f"Generated image with {model_name}."
            return img_b64, caption, tokens
        except Exception as exc:
            last_err = exc
            continue
    raise last_err


def call_provider(
    model: ModelSpec,
    api_key: str,
    messages: List[Dict[str, str]],
    system_instruction: str,
    timeout: float = 60.0,
    prefer_cli: bool = False,
    images: Optional[List[str]] = None,
    on_delta: Optional[Callable[[str], None]] = None,
    fast: bool = False,
    on_activity: Optional[Callable[[str], None]] = None,
) -> Tuple[str, int]:
    """Executes an HTTPS/HTTP request to cloud AI providers, local Ollama/LM Studio, or authenticated official CLI."""
    if model.id.startswith("puter:"):
        from app.puter_bridge import get_bridge, PuterError

        bridge = get_bridge()
        if bridge is None:
            raise PuterError("Puter needs QtWebEngine (pip install PySide6 includes it). Open Settings > Puter.")
        img_url = ""
        if images:
            enc = _image_b64(images[0])
            if enc:
                img_url = f"data:{enc[0]};base64,{enc[1]}"
        msgs = [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] in ("user", "assistant")]
        text = bridge.chat(model.id.split(":", 1)[1], msgs, img_url, on_delta, timeout=timeout if timeout > 60 else 120.0)
        return text, max(1, len(text) // 4)
    if model.id.startswith("cli:"):
        id_parts = model.id.split(":", 2)
        cli_key = id_parts[1]
        cli_model = id_parts[2] if len(id_parts) > 2 else ""
        recent = messages[-6:]
        transcript = "\n\n".join(
            f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content'][:2500]}" for m in recent
        )
        if len(recent) == 1:
            transcript = recent[0]["content"]  # single prompt: send it plainly, like typing it in the terminal
        full = f"{system_instruction[:1500]}\n\n{transcript}" if system_instruction.strip() and len(recent) > 1 else transcript
        if cli_key == "claude" and find_binary_path("claude"):
            try:
                from app.cli_session import CancelledError, get_session

                return get_session(cli_model).ask(system_instruction, messages, images or [], model.id, on_delta, on_activity=on_activity)
            except CancelledError:
                raise
            except Exception:
                pass  # fall back to the one-shot call below
        if cli_key == "antigravity" and not images and not _AGY_STREAM_BROKEN[0] and find_binary_path("agy"):
            try:
                from app.cli_session import CancelledError, get_session

                return get_session(cli_model, "antigravity").ask(system_instruction, messages, [], model.id, on_delta, timeout=120.0, on_activity=on_activity)
            except CancelledError:
                raise
            except Exception as exc:
                if "not signed in" in str(exc).lower() or "authentication" in str(exc).lower():
                    raise
                try:
                    from app import perf
                    perf.mark("agy stream FAILED", str(exc)[:300])
                except Exception:
                    pass
                _AGY_STREAM_BROKEN[0] = True  # this agy build rejects the stream mode: use one-shot calls from now on
        if cli_key == "chatgpt" and find_binary_path("codex"):
            try:
                from app.cli_auth import run_codex_stream

                return run_codex_stream(full, cli_model, images or [], 180.0, on_activity, on_delta)
            except Exception as exc:
                if "Cancelled" in str(exc) or "not signed in" in str(exc).lower():
                    raise
                # older Codex without --json/--sandbox flags: fall through to the plain call
        return run_cli_prompt(cli_key, full, timeout=120.0, model=cli_model, exact=True, images=images or [])  # type: ignore[arg-type]

    if model.provider == "local":
        endpoint = model.local_endpoint or "http://127.0.0.1:11434/api/chat"
        actual_model = model.id.split(":", 2)[-1]
        chat_msgs = [{"role": "system", "content": system_instruction}] + [
            {"role": m["role"], "content": m["content"]}
            for m in messages
            if m["role"] in ("user", "assistant")
        ]
        if model.local_backend == "ollama" or ":11434" in endpoint:
            if images and chat_msgs:
                encoded = [e[1] for e in (_image_b64(p) for p in images) if e]
                if encoded:
                    chat_msgs[-1]["images"] = encoded  # type: ignore[assignment]
            payload = {"model": actual_model, "messages": chat_msgs, "stream": False}
            _, data = _post_json(endpoint, {"Content-Type": "application/json"}, payload, timeout=120.0)
            msg_obj = data.get("message", {})
            text = str(msg_obj.get("content", "")) if isinstance(msg_obj, dict) else ""
            tokens = int(data.get("eval_count", 0) or 0) + int(data.get("prompt_eval_count", 0) or 0)  # type: ignore[arg-type]
            return text, max(tokens, max(1, len(text) // 4))

        payload = {"model": actual_model, "messages": chat_msgs}
        _, data = _post_json(endpoint, {"Content-Type": "application/json"}, payload, timeout=120.0)
        choices = data.get("choices", [])
        text = choices[0]["message"]["content"]  # type: ignore[index]
        usage = data.get("usage", {})
        tokens = int(usage.get("total_tokens", max(1, len(text) // 4)))  # type: ignore[union-attr]
        return text, tokens

    from app.router import API_ENABLED

    if not API_ENABLED:
        raise ValueError("Paid API mode is turned off. Nexus uses the official CLIs (Claude, Antigravity, Codex) and local models.")
    cleaned_key = api_key.strip()
    if (not cleaned_key) or prefer_cli:
        try:
            cli_status = inspect_cli_status(model.provider)
            if cli_ready_for(model.provider):
                cli_status = {"installed": True, "authenticated": True}
            elif model.provider in ("gemini", "ai_studio") and inspect_cli_status("antigravity").get("installed"):
                cli_status = {"installed": True, "authenticated": False}
        except Exception:
            cli_status = {"installed": False, "authenticated": False}
        if cli_status.get("installed") and (cli_status.get("authenticated") or not cleaned_key):
            transcript = "\n\n".join(
                f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}"
                for m in messages[-8:]
            )
            full_cli_prompt = (
                f"{system_instruction}\n\n{transcript}" if system_instruction.strip() else transcript
            )
            if model.provider == "claude" and find_binary_path("claude"):
                try:
                    from app.cli_session import CancelledError, get_session

                    return get_session("").ask(system_instruction, messages, images or [], model.id, on_delta)
                except CancelledError:
                    raise
                except Exception:
                    pass
            return run_cli_prompt(model.provider, full_cli_prompt, timeout=90.0, images=images or [])

    if not cleaned_key:
        raise ValueError(
            f"Missing API key or authenticated CLI session for {model.provider}. "
            "Add an API key or install the official CLI in Settings."
        )

    if model.provider in ("gemini", "ai_studio"):
        model_name = model.id.replace("-studio", "")
        contents = [
            {
                "role": "model" if m["role"] == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
            if m["role"] != "system"
        ]
        if images and contents:
            for e in (_image_b64(p) for p in images):
                if e:
                    contents[-1]["parts"].append({"inlineData": {"mimeType": e[0], "data": e[1]}})  # type: ignore[union-attr]
        payload: Dict[str, object] = {
            "contents": contents,
            "systemInstruction": {"parts": [{"text": system_instruction}]},
        }
        gen_cfg = _gemini_fast_config(model_name, fast)
        if gen_cfg:
            payload["generationConfig"] = gen_cfg
        try:
            return _gemini_stream(model_name, cleaned_key, payload, timeout, on_delta)
        except RuntimeError as exc:
            # Some models reject the reduced-thinking knob: retry once without it.
            if "HTTP 400" in str(exc) and "generationConfig" in payload:
                payload.pop("generationConfig", None)
                return _gemini_stream(model_name, cleaned_key, payload, timeout, on_delta)
            raise

    if model.provider == "claude":
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": cleaned_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model.id,
            "max_tokens": 2048,
            "system": system_instruction,
            "messages": [
                {"role": m["role"], "content": m["content"]}
                for m in messages
                if m["role"] in ("user", "assistant")
            ],
        }
        if images and payload["messages"]:
            blocks_in: List[Dict[str, object]] = []
            for e in (_image_b64(p) for p in images):
                if e:
                    blocks_in.append({"type": "image", "source": {"type": "base64", "media_type": e[0], "data": e[1]}})
            if blocks_in:
                last = payload["messages"][-1]  # type: ignore[index]
                last["content"] = blocks_in + [{"type": "text", "text": last["content"]}]
        _, data = _post_json(url, headers, payload, timeout)
        blocks = data.get("content", [])
        text = "".join(b.get("text", "") for b in blocks)  # type: ignore[union-attr]
        usage = data.get("usage", {})
        tokens = int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))  # type: ignore[union-attr]
        return text, tokens

    endpoint_map = {
        "deepseek": "https://api.deepseek.com/chat/completions",
        "chatgpt": "https://api.openai.com/v1/chat/completions",
        "grok": "https://api.x.ai/v1/chat/completions",
    }
    url = endpoint_map[model.provider]
    headers = {"Authorization": f"Bearer {cleaned_key}", "Content-Type": "application/json"}
    oai_messages = [{"role": "system", "content": system_instruction}] + [
        {"role": m["role"], "content": m["content"]}
        for m in messages
        if m["role"] in ("user", "assistant")
    ]
    if images and oai_messages:
        parts_in: List[Dict[str, object]] = [{"type": "text", "text": oai_messages[-1]["content"]}]
        for e in (_image_b64(p) for p in images):
            if e:
                parts_in.append({"type": "image_url", "image_url": {"url": f"data:{e[0]};base64,{e[1]}"}})
        if len(parts_in) > 1:
            oai_messages[-1]["content"] = parts_in  # type: ignore[assignment]
    payload = {"model": model.id, "messages": oai_messages}
    _, data = _post_json(url, headers, payload, timeout)
    choices = data.get("choices", [])
    text = choices[0]["message"]["content"]  # type: ignore[index]
    usage = data.get("usage", {})
    tokens = int(usage.get("total_tokens", max(1, len(text) // 4)))  # type: ignore[union-attr]
    return text, tokens
