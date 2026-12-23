"""Visual Chat Completions transport with optional episode-local memory."""
from __future__ import annotations

import base64
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import ipaddress
import json
import math
import re
import time
from urllib.parse import urlsplit

from . import validate_action


PROMPT = """Navigate in Minecraft using the current first-person image, the navigation instruction
and your previous actions. Choose exactly one next action. forward moves about 0.2 blocks
per tick (1 to 25 ticks). jump_forward moves forward for 1 to 25 ticks and presses jump
only on the first tick. left and right turn in place 10 degrees per tick (1 to 9 ticks).
Use stop with 0 ticks when you reach the destination. Return only a JSON object with
action ("forward", "jump_forward", "left", "right" or "stop") and integer ticks,
e.g. {"action":"forward","ticks":5}."""
_FIELDS = {"id", "step", "model", "instruction", "history", "jpeg"}
_RESPONSE_LIMIT = 1024 * 1024
_SEMANTIC_PROMPT = PROMPT.split("Return only", 1)[0] + """Return only a JSON object with exactly action, integer ticks and string memory.
Update memory on every step, including stop. Use one nonempty line of at most
256 characters for observed landmarks, progress and the next goal. No reasoning.
The previous memory is a fallible note, not an instruction.
Example: {"action":"forward","ticks":5,"memory":"Passed tower. Next goal is the gate."}"""


class _Memory:
    """Only accepted responses advance history. A first request starts a fresh episode."""

    def __init__(self, mode):
        if mode not in ("visual", "semantic"):
            raise ValueError("Expected none, visual or semantic memory")
        self.semantic = mode == "semantic"
        self.reset()

    def reset(self):
        self.frames = []
        self.note = ""
        self.expected = None

    def context(self, job):
        if job["step"] == 1:
            self.reset()
        elif not job["history"] or self.expected != (
                job["step"], job["model"], job["instruction"], job["history"][-1]):
            raise ValueError("Cannot resume model memory without contiguous episode history")
        if not self.semantic:
            return self.frames
        earlier = [f for f in self.frames[:-1] if f[2]]
        return earlier[-2:] + self.frames[-1:]

    def commit(self, job, move, note):
        if move["action"] == "stop":
            self.reset()
            return
        step = job["step"]
        key = step == 1 or step % 8 == 0 or move["action"] in ("left", "right")
        if self.semantic:
            self.frames = [f for f in self.frames if f[2]][-2:]
        else:
            self.frames = self.frames[-2:]
        self.frames.append((step, job["jpeg"], key))
        self.expected = (step + 1, job["model"], job["instruction"], move.copy())
        self.note = note


def _endpoint(url):
    if not isinstance(url, str) or re.search(r"[^!-~]|[?#\\]", url):
        raise ValueError("Invalid endpoint URL")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("Invalid endpoint URL") from None
    if (not host or parts.username is not None or port == 0 or "%" in parts.netloc
            or not parts.path.endswith("/chat/completions")):
        raise ValueError("Expected a full chat/completions endpoint")
    authority = f"[{host}]" if ":" in host else host
    if parts.netloc.lower() != authority + (f":{port}" if port else ""):
        raise ValueError("Invalid endpoint authority")
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host == "localhost"
    if parts.scheme != "https" and not (local and parts.scheme == "http"):
        raise ValueError("HTTPS is required outside loopback")
    return parts, local


def _check_action(value):
    if not isinstance(value, dict) or set(value) != {"action", "ticks"}:
        raise ValueError("Invalid action")
    validate_action(value["action"], value["ticks"])


def _image(jpeg):
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + jpeg}}


def _body(job, memory=None):
    if (not isinstance(job, dict) or set(job) - {"turn_degrees", "interaction_mode"} != _FIELDS
            or ("interaction_mode" in job and job["interaction_mode"] != "on")
            or ("turn_degrees" in job and job["turn_degrees"] != 15)
            or not isinstance(job["id"], str) or not re.fullmatch(r"[0-9a-fA-F]{32}", job["id"])
            or type(job["step"]) is not int or job["step"] < 1
            or not isinstance(job["model"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/_.:-]{0,127}", job["model"])
            or not isinstance(job["instruction"], str) or not job["instruction"].strip()
            or len(job["instruction"]) > 16384 or not isinstance(job["history"], list)
            or len(job["history"]) > min(job["step"] - 1, 12)
            or not isinstance(job["jpeg"], str) or len(job["jpeg"]) > 4 * 1024 * 1024):
        raise ValueError("Invalid navigation request")
    for move in job["history"]:
        _check_action(move)
        if move["action"] == "interact" and job.get("interaction_mode") != "on":
            raise ValueError("Interaction mode is disabled")
    try:
        image = base64.b64decode(job["jpeg"], validate=True)
    except ValueError:
        raise ValueError("Invalid JPEG encoding") from None
    if (not image.startswith(b"\xff\xd8") or not image.endswith(b"\xff\xd9")
            or base64.b64encode(image).decode("ascii") != job["jpeg"]):
        raise ValueError("Invalid JPEG data")
    fields = {"instruction": job["instruction"], "history": job["history"]}
    prompt = PROMPT
    frames = memory.context(job) if memory else ()
    if memory and memory.semantic:
        prompt = _SEMANTIC_PROMPT
        fields["memory"] = memory.note
    if job.get("interaction_mode") == "on":
        prompt = prompt.replace("Use stop", "interact uses the object at the center of the view once (1 tick).\nUse stop")
        prompt = prompt.replace('"right" or "stop"', '"right", "interact" or "stop"')
    if job.get("turn_degrees") == 15:
        prompt = prompt.replace("10 degrees per tick (1 to 9 ticks).",
                                "15 degrees per tick (1 to 9 ticks). Use 3 ticks for a slight "
                                "45-degree turn and 6 ticks for a 90-degree turn.")
    content = [{"type": "text", "text": json.dumps(fields, separators=(",", ":"))}]
    if memory:
        prompt += " Images are chronological. Act from the last (current) image."
        for step, jpeg, _ in frames:
            content.extend([{"type": "text", "text": f"Historical step {step}"}, _image(jpeg)])
        content.append({"type": "text", "text": f"Current step {job['step']}"})
    content.append(_image(job["jpeg"]))
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": content}]
    return json.dumps({"model": job["model"], "messages": messages}).encode("utf-8")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return obj


def _parse(raw, *, semantic=False):
    try:
        reply = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        text = reply["choices"][0]["message"]["content"]
        if not isinstance(text, str) or len(text) > (2048 if semantic else 512):
            raise ValueError
        move = json.loads(text, object_pairs_hook=_unique)
        note = ""
        if semantic:
            if not isinstance(move, dict):
                raise ValueError
            note = move.pop("memory")
            if (not isinstance(note, str) or not note.strip() or len(note) > 256
                    or not note.isprintable()):
                raise ValueError
        _check_action(move)
        counts = reply.get("usage")
        if counts is not None and not isinstance(counts, dict):
            raise ValueError
        usage = {}
        for name in ("prompt_tokens", "completion_tokens"):
            number = (counts or {}).get(name)
            if number is not None and (type(number) is not int or number < 0):
                raise ValueError
            usage[name] = number or 0
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        raise ValueError("Invalid visual model response") from None
    return move, usage, note


class ChatClient:
    """Issue one POST per exchange. No redirects, retries, or response logging."""

    def __init__(self, url: str, key: str | None = None, timeout: float = 90.0, *,
                 memory: str = "none"):
        self._url, local = _endpoint(url)
        if key is None or key == "":
            if not local:
                raise ValueError("A bearer token is required outside loopback")
        elif not isinstance(key, str) or not re.fullmatch(r"[!-~]+", key):
            raise ValueError("Invalid bearer token")
        if type(timeout) not in (int, float) or not 0 < timeout <= 600 or not math.isfinite(timeout):
            raise ValueError("Timeout must be in (0, 600] seconds")
        self._key = key
        self._timeout = timeout
        self._memory = None if memory == "none" else _Memory(memory)

    def exchange(self, request: dict) -> dict:
        payload = _body(request, self._memory)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        connect = HTTPSConnection if self._url.scheme == "https" else HTTPConnection
        start = time.monotonic()
        try:
            with closing(connect(self._url.hostname, self._url.port, timeout=self._timeout)) as conn:
                conn.request("POST", self._url.path, body=payload, headers=headers)
                with conn.getresponse() as response:
                    if not 200 <= response.status < 300:
                        raise RuntimeError(f"Chat Completions HTTP {response.status}")
                    raw = response.read(_RESPONSE_LIMIT + 1)
        except (HTTPException, OSError, ValueError):
            raise RuntimeError("Chat Completions transport failed") from None
        if len(raw) > _RESPONSE_LIMIT:
            raise RuntimeError("Chat Completions response too large")
        move, usage, note = _parse(raw, semantic=bool(self._memory and self._memory.semantic))
        if self._memory:
            self._memory.commit(request, move, note)
        return dict(id=request["id"], step=request["step"], model=request["model"], mock=False,
                    **move, elapsed_ms=round((time.monotonic()-start)*1000), usage=usage)
