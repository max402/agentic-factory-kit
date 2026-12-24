"""Coding tools that cost nothing: small programs with the names of the real ones."""

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

# Prints what it was started with, then plays the part that a file next to it describes.
_PROGRAM = """#!{python}
import json, os, pathlib, sys, time
here = pathlib.Path({folder!r})
name, args = {name!r}, sys.argv[1:]
play = json.loads((here / (name + ".json")).read_text())
if args[:1] == ["app-server"]:
    for line in sys.stdin:
        ask = json.loads(line)
        if "id" in ask:
            got = play["server"].get(ask["method"], {{}})
            print(json.dumps({{"id": ask["id"], "result": got}}), flush=True)
    sys.exit()
if args[:1] == ["sandbox"]:
    command = args[args.index("--") + 1:]
    os.execvp(command[0], command)
for key, answer in play.get("asks", {{}}).items():
    if key in args:
        print(answer)
        sys.exit(play.get("ask_code", 0))
seen = {{"args": args, "env": dict(os.environ), "prompt": sys.stdin.read(), "cwd": os.getcwd()}}
print(json.dumps({{"type": "seen", "seen": seen}}), flush=True)
for event in play.get("first", []):
    print(json.dumps(event), flush=True)
time.sleep(play.get("sleep", 0))
for event in play.get("events", []):
    print(json.dumps(event))
print(play.get("stderr", ""), file=sys.stderr)
sys.exit(play.get("code", 0))
"""


def install(folder: Path, name: str, play: dict[str, object]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(play), encoding="utf-8")
    program = folder / name
    text = _PROGRAM.format(python=sys.executable, folder=str(folder), name=name)
    program.write_text(text, encoding="utf-8")
    program.chmod(0o755)


@contextmanager
def model_server(models: list[dict[str, object]], key: str = "") -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            good = not key or self.headers["Authorization"] == f"Bearer {key}"
            self.send_response(200 if good else 401)
            self.end_headers()
            self.wfile.write(json.dumps({"data": models}).encode())

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
