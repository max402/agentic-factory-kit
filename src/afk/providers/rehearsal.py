"""Makes the real Claude Code run one command with its real settings, without a model.

A server on this machine plays the model: its first answer is the command, its second the end. The
result of the command comes back in between, as it would to a model.
"""

import json
import subprocess
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any


def rehearse(
    command: Sequence[str], shell: str, env: Mapping[str, str], folder: Path, seconds: float = 90
) -> str:
    """What the shell command printed inside the tool, empty when it did not run."""
    printed: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            results = list(_results(asked))
            printed.extend(results)
            runs = any(t.get("name") == "Bash" for t in asked.get("tools") or ())
            blocks = [{"type": "tool_use", "id": "toolu_1", "name": "Bash"}]
            answer = _events(blocks[0], shell) if runs and not results else _events(None, "done")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in answer:
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    here = {
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
        "ANTHROPIC_AUTH_TOKEN": "none",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "NO_PROXY": "*",
    }
    try:
        subprocess.run(
            command,
            check=False,
            input=b"Go",
            capture_output=True,
            env={**env, **here},
            cwd=folder,
            timeout=seconds,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    finally:
        server.shutdown()
        server.server_close()
    return printed[0] if printed else ""


def _results(asked: Mapping[str, Any]) -> Sequence[str]:
    found = []
    for message in asked.get("messages") or ():
        content = message.get("content")
        for part in content if isinstance(content, list) else ():
            if part.get("type") == "tool_result":
                said = part.get("content")
                texts = said if isinstance(said, list) else [{"text": said or ""}]
                found.append("".join(str(t.get("text") or "") for t in texts))
    return found


def _events(tool: dict[str, Any] | None, words: str) -> list[dict[str, Any]]:
    usage = {"input_tokens": 1, "output_tokens": 1}
    message: dict[str, Any] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "none",
    }
    message |= {"content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}
    block: dict[str, Any]
    if tool:
        block, stop = {**tool, "input": {}}, "tool_use"
        words = json.dumps({"command": words, "description": "Tries the box"})
        delta = {"type": "input_json_delta", "partial_json": words}
    else:
        block, stop = {"type": "text", "text": ""}, "end_turn"
        delta = {"type": "text_delta", "text": words}
    return [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": usage,
        },
        {"type": "message_stop"},
    ]
