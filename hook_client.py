#!/usr/bin/env python3
"""Mi Rear AI Pet — Lightweight Cross-Platform Agent Hook Client.

Invoked by Claude Code / Codex / Antigravity / Cursor / Gemini CLI lifecycle hooks.
Never reads, logs, or transmits prompt text, code, or model replies — only opaque
hashed session IDs and high-level lifecycle states (running / waiting_user /
completed_unread / failed / idle).

Always exits 0 immediately: the actual HTTP post is handed to a detached child
process, because some agents (CodeBuddy) kill a hook that runs longer than 2s and
a TLS handshake to a public hub can easily exceed that on a slow link.
"""

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_PORT = int(os.environ.get("MI_REAR_PET_PORT", "8765"))
CONFIG_PATH = Path.home() / ".mi-rear-pet" / "config.json"


def _load_hub_config() -> dict:
    """Resolve the hub endpoint: environment variables win, then a config file.

    Drop this file plus ~/.mi-rear-pet/config.json on any machine and its agents
    will report to the shared hub, no environment plumbing required.
    """
    env_url = os.environ.get("MI_REAR_PET_URL", "").strip()
    env_token = os.environ.get("MI_REAR_PET_TOKEN", "").strip()
    env_device = os.environ.get("MI_REAR_PET_DEVICE", "").strip()
    if env_url:
        return {"url": env_url, "token": env_token, "device": env_device}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "url": str(data.get("url") or "").strip(),
                "token": str(data.get("token") or "").strip(),
                "device": env_device or str(data.get("device") or "").strip(),
            }
    except Exception:
        pass
    return {"url": "", "token": "", "device": env_device}


_HUB = _load_hub_config()
BASE_URL = _HUB["url"].rstrip("/")
ENDPOINT = f"{BASE_URL}/api/event" if BASE_URL else f"http://127.0.0.1:{DEFAULT_PORT}/api/event"
TOKEN = _HUB["token"]
DEVICE = (_HUB["device"] or socket.gethostname().split(".")[0])[:32]
_REMOTE = bool(BASE_URL) and not BASE_URL.startswith(("http://127.0.0.1", "http://localhost"))
# The child that actually posts is detached, so nothing waits on it and it can
# afford to be patient: a round trip through a public CDN measured 1.2-2.6s from
# mainland China, which is exactly what used to blow the agent's 2s hook budget.
TIMEOUT_SEC = 10.0 if _REMOTE else 1.0
_SYNC = os.environ.get("MI_REAR_PET_SYNC", "").strip() not in ("", "0", "false")


def _short_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:24]


def _read_stdin_json() -> dict:
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        data = sys.stdin.buffer.read(2 * 1024 * 1024)
        if not data:
            return {}
        parsed = json.loads(data.decode("utf-8", errors="ignore"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_session_id(provider: str, payload: dict) -> str:
    for key in (
        "session_id",
        "sessionId",
        "thread_id",
        "threadId",
        "conversation_id",
        "conversationId",
        "chat_id",
        "generation_id",
        "cwd",
    ):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return _short_hash(f"{provider}:{val.strip()}")
    return _short_hash(f"{provider}:default")


def _extract_working_dir(payload: dict) -> str:
    """Best-effort project directory for this event, used only for display."""
    for key in (
        "cwd",
        "working_directory",
        "workingDirectory",
        "workspace",
        "workspace_dir",
        "workspaceDir",
        "project_dir",
        "projectPath",
        "root",
    ):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().replace("\\", "/").rstrip("/")
    for key in ("PWD", "OLDPWD"):
        val = os.environ.get(key, "").strip()
        if val:
            return val.replace("\\", "/").rstrip("/")
    try:
        return os.getcwd().replace("\\", "/").rstrip("/")
    except OSError:
        return ""


def _extract_turn_id(payload: dict) -> str:
    for key in ("turn_id", "turnId", "execution_id", "executionId", "invocation_id", "generation_id"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return _short_hash(val.strip())
    return _short_hash(f"t:{int(time.time() * 10)}")


def map_event(provider: str, event: str, payload: dict):
    """Map (provider, event) -> (state, is_completion) or None to ignore."""
    p = provider.lower()

    if p == "claude":
        if event == "PreToolUse":
            if str(payload.get("tool_name") or "") == "AskUserQuestion":
                return ("waiting_user", False)
            return ("running", False)
        if event in ("UserPromptSubmit", "PostToolUse"):
            return ("running", False)
        if event == "PermissionRequest":
            return ("waiting_user", False)
        if event == "Notification":
            ntype = str(payload.get("notification_type", "")).lower()
            if ntype in ("permission_prompt", "elicitation_dialog"):
                return ("waiting_user", False)
            return None
        if event == "Stop":
            return ("completed_unread", True)
        if event == "StopFailure":
            return ("failed", False)
        if event in ("SessionEnd", "Interrupt"):
            return ("idle", False)
        return None

    if p == "codex":
        if event == "UserPromptSubmit":
            return ("running", False)
        if event in ("PreToolUse", "PostToolUse"):
            tool = str(payload.get("tool_name") or "").replace("__", ".").rsplit(".", 1)[-1]
            if tool in ("request_user_input", "request_user_input_async"):
                if event == "PreToolUse":
                    return ("waiting_user", False)
                if tool == "request_user_input_async":
                    resp = payload.get("tool_response")
                    if isinstance(resp, str):
                        try:
                            resp = json.loads(resp)
                        except ValueError:
                            resp = None
                    rejected = isinstance(resp, dict) and (resp.get("accepted") is False or resp.get("isError") is True)
                    return ("running" if rejected else "waiting_user", False)
            return ("running", False)
        if event == "PermissionRequest":
            return ("waiting_user", False)
        if event == "Stop":
            return ("completed_unread", True)
        if event in ("Interrupt", "SessionEnd"):
            return ("idle", False)
        return None

    if p == "antigravity":
        if event in ("PreInvocation", "PostToolUse"):
            return ("running", False)
        if event == "AskQuestion":
            return ("waiting_user", False)
        if event == "PreToolUse":
            tool_name = str(
                payload.get("tool_name")
                or payload.get("toolName")
                or payload.get("tool")
                or payload.get("name")
                or ""
            ).lower()
            if tool_name in ("ask_question", "ask_user_question") or "question" in tool_name:
                return ("waiting_user", False)
            return ("running", False)
        if event == "Stop":
            return ("idle", True)
        return None

    if p == "codebuddy":
        if event == "UserPromptSubmit":
            return ("running", False)
        if event == "PreToolUse":
            tool = str(payload.get("tool_name") or "")
            if tool in ("AskUserQuestion", "ask_user_question"):
                return ("waiting_user", False)
            return ("running", False)
        if event == "PostToolUse":
            return ("running", False)
        if event == "Notification":
            ntype = str(payload.get("notification_type", "")).lower()
            # Only a real permission prompt means "needs you". idle_prompt fires
            # ~60s after a task finishes and must NOT override completed_unread.
            if ntype in ("permission_prompt", "elicitation_dialog"):
                return ("waiting_user", False)
            return None
        if event == "Stop":
            return ("completed_unread", True)
        if event in ("SessionStart", "SessionEnd"):
            return ("idle", False)
        return None

    if p == "workbuddy":
        if event in ("UserPromptSubmit", "PreToolUse", "PostToolUse"):
            return ("running", False)
        if event == "PermissionRequest":
            return ("waiting_user", False)
        if event == "PostToolUseFailure":
            return ("failed", False)
        if event == "Stop":
            return ("completed_unread", True)
        if event in ("SessionEnd", "Interrupt"):
            return ("idle", False)
        return None

    if p == "cursor":
        if event in ("beforeSubmitPrompt", "preToolUse", "postToolUse"):
            return ("running", False)
        if event == "postToolUseFailure":
            return ("failed", False)
        if event == "stop":
            return ("completed_unread", True)
        return None

    if p == "gemini":
        if event in ("BeforeAgent", "BeforeTool", "AfterTool"):
            return ("running", False)
        if event == "AfterAgent":
            return ("idle", True)
        if event == "SessionEnd":
            return ("idle", False)
        return None

    # Generic fallback for custom integrations
    valid = {"idle", "running", "waiting_user", "completed_unread", "failed"}
    if event in valid:
        return (event, event == "completed_unread")
    return None


def _post_event(body: dict) -> None:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    # A custom UA matters: Cloudflare/WAF in front of a public hub rejects the
    # default "Python-urllib/x.y" agent with 403.
    headers = {"Content-Type": "application/json", "User-Agent": "MiRearPet/2.2"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(
        ENDPOINT,
        data=raw,
        headers=headers,
        method="POST",
    )
    # Two attempts: a dropped lifecycle event leaves the rear screen showing a
    # stale state until the next one arrives, so it is worth one retry.
    for attempt in (0, 1):
        try:
            # Bypass any HTTP(S) proxy for localhost!
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=TIMEOUT_SEC):
                return
        except Exception:
            if attempt == 0:
                time.sleep(0.3)


def _dispatch(body: dict) -> None:
    """Report an event without ever blocking the agent.

    The hook process the agent launched only spawns a detached child and exits;
    the child owns the network call. If spawning fails for any reason we fall
    back to a short synchronous post so events are still delivered.
    """
    if _SYNC:
        _post_event(body)
        return
    try:
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = 0x00000008  # DETACHED_PROCESS
        else:
            kwargs["start_new_session"] = True
        child = subprocess.Popen(
            [sys.executable or "python3", os.path.abspath(__file__), "--emit"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            **kwargs,
        )
        child.stdin.write(json.dumps(body).encode("utf-8"))
        child.stdin.close()
        return
    except Exception:
        pass
    _post_event(body)


def _emit_required_stdout(provider: str, event: str) -> None:
    p = provider.lower()
    if p == "antigravity":
        if event in ("PreInvocation", "PostToolUse"):
            sys.stdout.write("{}\n")
        else:
            sys.stdout.write('{"decision":"allow"}\n')
        sys.stdout.flush()
    elif p == "gemini":
        sys.stdout.write('{"decision":"allow"}\n')
        sys.stdout.flush()
    elif p == "cursor":
        sys.stdout.write("{}\n")
        sys.stdout.flush()


def main() -> None:
    # Detached worker mode: the event body arrives on stdin, we only post it.
    if len(sys.argv) >= 2 and sys.argv[1] == "--emit":
        body = _read_stdin_json()
        if body:
            _post_event(body)
        return

    if len(sys.argv) < 3:
        sys.exit(0)
    provider = sys.argv[1].strip().lower()
    event = sys.argv[2].strip()
    payload = _read_stdin_json()

    try:
        mapped = map_event(provider, event, payload)
        if mapped is not None:
            state, is_completion = mapped
            _dispatch(
                {
                    "provider": provider,
                    "state": state,
                    "event": event,
                    "session": _extract_session_id(provider, payload),
                    "turn": _extract_turn_id(payload),
                    "device": DEVICE,
                    "dir": _extract_working_dir(payload)[:200],
                    "completion": is_completion,
                    "at": time.time(),
                }
            )
    except Exception:
        pass

    _emit_required_stdout(provider, event)


if __name__ == "__main__":
    main()
