#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["requests>=2.31"]
# ///
"""
Map WebVTT files named `<event slug>.<language>.vtt` to voctoweb events and
upload them through the publishing gateway.

Without --upload this is a dry run: it only reads and prints the plan.

    scripts/upload_vtt.py eth0_2025 https://example.org/subs/
    scripts/upload_vtt.py eth0_2025 ./subs --upload
    PUBLISHING_GW_AUTH='Token token=…' scripts/upload_vtt.py eth0_2025 ./subs --upload

--upload asks you to log in via SSO in a browser, unless PUBLISHING_GW_AUTH is set.
It holds the complete Authorization header value, see README.md.
The login is stored in ~/.cache/publishing-gw/token.json for up to one hour.

GATEWAY_URL selects another gateway, default: https://publishing.c3voc.de
"""

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import time
import webbrowser
from dataclasses import dataclass, field
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit

import requests

GATEWAY_URL = os.environ.get("GATEWAY_URL", "https://publishing.c3voc.de").rstrip("/")
SSO_CONFIG_URL = "https://sso.c3voc.de/application/o/publishing-gw/.well-known/openid-configuration"
SSO_CLIENT_ID = "publishing-gw"
TIMEOUT = 60
LOGIN_TIMEOUT = 300
TOKEN_CACHE = (
    Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "publishing-gw/token.json"
)
TOKEN_CACHE_MAX_AGE = 3600

FILENAME = re.compile(r"(?P<slug>.+)\.(?P<language>[a-z]{3})\.vtt")
CUE_TIMING = re.compile(
    r"^((?:\d+:)?\d{2}:\d{2}\.\d{3})[ \t]+-->[ \t]+((?:\d+:)?\d{2}:\d{2}\.\d{3})", re.MULTILINE
)


@dataclass
class SubtitleFile:
    name: str
    content: bytes
    language: str = ""
    event: dict | None = None
    cues: int = 0
    end: float = 0
    exists: bool = False
    skip: bool = False
    errors: list[str] = field(default_factory=list)


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if tag == "a" and href:
            self.hrefs.append(href)


def fetch(url: str) -> requests.Response:
    response = requests.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    return response


def fetch_current_event(event: dict) -> dict:
    """Read an event directly from voctoweb, as the gateway may return an outdated copy."""
    # the edge cache in front of voctoweb ignores no-cache headers, but caches per query
    return fetch(f"{event["url"]}?_={time.time_ns()}").json()


def error_message(response: requests.Response) -> str:
    """Status code and the readable part of an error response from the gateway or SSO server."""
    try:
        body = response.json()
    except requests.JSONDecodeError:
        body = None
    message = None
    if isinstance(body, dict):
        message = (
            body.get("detail")
            or body.get("errors")
            or body.get("error_description")
            or body.get("error")
        )
    if message and not isinstance(message, str):
        message = json.dumps(message, ensure_ascii=False)
    return f"{response.status_code} {response.reason}: {message or response.text[:1000]}"


class LoginServer(HTTPServer):
    timeout = 1

    def __init__(self):
        super().__init__(("localhost", 0), LoginHandler)
        self.state = secrets.token_urlsafe()
        self.result: dict[str, str] | None = None


class LoginHandler(BaseHTTPRequestHandler):
    """Receives the redirect from the SSO server and stores its query in server.result."""

    server: LoginServer  # pyright: ignore[reportIncompatibleVariableOverride]
    timeout = 5  # browsers may open idle connections, do not wait for those

    def do_GET(self):
        url = urlsplit(self.path)
        query = dict(parse_qsl(url.query))
        if url.path != "/callback" or query.get("state") != self.server.state:
            self.send_error(404)
            return
        self.server.result = query
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        if "code" in query:
            text = "Login received, you can close this tab and return to the terminal."
        else:
            text = f"Login failed: {query.get("error_description") or query.get("error")}"
        self.wfile.write(text.encode())

    def log_message(self, format, *args):
        pass  # the request line contains the authorization code


def load_token() -> str | None:
    """Return the access token of an earlier login, if it is still valid."""
    try:
        cached = json.loads(TOKEN_CACHE.read_text())
        return cached["access_token"] if cached["expires_at"] > time.time() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_token(token: dict) -> None:
    # leave a minute for the uploads themselves
    lifetime = min(token.get("expires_in", 0) - 60, TOKEN_CACHE_MAX_AGE)
    if lifetime <= 0:
        return
    data = {"access_token": token["access_token"], "expires_at": time.time() + lifetime}
    try:
        TOKEN_CACHE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        TOKEN_CACHE.unlink(missing_ok=True)
        # readable by the current user only, from the start
        with open(os.open(TOKEN_CACHE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(data, f)
        print(f"Login stored for {lifetime // 60} minutes in {TOKEN_CACHE}")
    except OSError as e:
        print(f"Could not store login: {e}")


def sso_login() -> str:
    """Log in via browser (authorization code flow with PKCE), return an Authorization value."""
    if cached := load_token():
        return f"Bearer {cached}"

    sso = fetch(SSO_CONFIG_URL).json()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())

    with LoginServer() as server:
        redirect_uri = f"http://localhost:{server.server_port}/callback"
        params = {
            "client_id": SSO_CLIENT_ID,
            "response_type": "code",
            # the publishing scope adds the groups claim, which the gateway checks
            "scope": "openid publishing",
            "redirect_uri": redirect_uri,
            "state": server.state,
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
        }
        url = f"{sso["authorization_endpoint"]}?{urlencode(params)}"
        print(f"Log in via your browser. If it does not open, visit:\n{url}\n\n", flush=True)
        webbrowser.open(url)

        deadline = time.monotonic() + LOGIN_TIMEOUT
        while server.result is None:
            if time.monotonic() > deadline:
                raise RuntimeError("SSO login timed out")
            server.handle_request()
        result = server.result

    if "code" not in result:
        raise RuntimeError(f"SSO returned {result.get("error_description") or result.get("error")}")
    response = requests.post(
        sso["token_endpoint"],
        data={
            "grant_type": "authorization_code",
            "client_id": SSO_CLIENT_ID,
            "code": result["code"],
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        timeout=TIMEOUT,
    )
    if not response.ok:
        raise RuntimeError(f"SSO returned {error_message(response)}")
    token = response.json()
    save_token(token)
    return f"Bearer {token["access_token"]}"


def load_files(source: str) -> list[SubtitleFile]:
    """Read all .vtt files from a local directory or an HTTP directory index."""
    if not source.startswith(("http://", "https://")):
        return [SubtitleFile(p.name, p.read_bytes()) for p in sorted(Path(source).glob("*.vtt"))]

    base = source.rstrip("/") + "/"
    parser = LinkParser()
    parser.feed(fetch(base).text)
    # only plain names: never follow links that leave the directory
    hrefs = sorted({h for h in parser.hrefs if h.endswith(".vtt") and "/" not in unquote(h)})
    return [SubtitleFile(unquote(h), fetch(urljoin(base, h)).content) for h in hrefs]


def seconds(timestamp: str) -> float:
    total = 0.0
    for part in timestamp.split(":"):
        total = total * 60 + float(part)
    return total


def check_vtt(file: SubtitleFile) -> None:
    try:
        text = file.content.decode("utf-8-sig")
    except UnicodeDecodeError:
        file.errors.append("not valid UTF-8")
        return
    if not re.match(r"WEBVTT(\s|$)", text):
        file.errors.append("missing WEBVTT header")
    cues = [(seconds(a), seconds(b)) for a, b in CUE_TIMING.findall(text)]
    file.cues = len(cues)
    if not cues:
        file.errors.append("no cues found")
        return
    file.end = max(end for _, end in cues)
    if any(end <= start for start, end in cues):
        file.errors.append("cue with zero or negative duration")


def has_subtitle(event: dict, language: str) -> bool:
    return any(
        r["mime_type"] == "text/vtt" and r["language"] == language for r in event["recordings"]
    )


def build_plan(conference: str, source_uri: str, overwrite: bool) -> list[SubtitleFile]:
    files = load_files(source_uri)
    listing = fetch(f"{GATEWAY_URL}/api/{conference}").json()
    guids = {e["slug"]: e["guid"] for e in listing["events"]}
    events: dict[str, dict] = {}

    for file in files:
        check_vtt(file)
        match = FILENAME.fullmatch(file.name)
        if not match:
            file.errors.append("name is not <slug>.<language>.vtt")
            continue
        file.language = match["language"]
        slug = match["slug"]
        if slug not in guids:
            file.errors.append(f"no event with slug {slug}")
            continue
        if slug not in events:
            try:
                event = fetch(f"{GATEWAY_URL}/api/{conference}/events/{guids[slug]}").json()
                events[slug] = fetch_current_event(event)
            except requests.RequestException as e:
                file.errors.append(f"could not read event: {e}")
                continue
        file.event = events[slug]

        if not file.event.get("thumbnails_url"):
            # the gateway derives the target path from it
            file.errors.append("event has no thumbnails_url")
        if file.end > file.event["duration"] + 1:
            file.errors.append("subtitles run longer than the recording")
        file.exists = has_subtitle(file.event, file.language)
        file.skip = file.exists and not overwrite
    return files


def print_plan(files: list[SubtitleFile]) -> None:
    for file in files:
        print()
        if file.errors:
            status = "ERROR"
        elif file.skip:
            status = "SKIP"
        else:
            status = "REPLACE" if file.exists else "NEW"
        print(f"{status:8}{file.name}")
        if file.event:
            print(f"        {file.event["title"]}")
            print(f"        guid {file.event["guid"]}")
            print(
                f"        {file.language} (original: {file.event["original_language"]}), "
                f"{file.cues} cues, ends {file.end:.0f}s of {file.event["duration"]}s"
            )
        if file.skip:
            print("        already published, use --overwrite to replace it")
        for error in file.errors:
            print(f"        ! {error}")


def upload(file: SubtitleFile, conference: str, auth: str) -> None:
    if file.event is None:
        raise RuntimeError("no matching event")
    event_url = f"{GATEWAY_URL}/api/{conference}/events/{file.event["guid"]}"
    meta = {"recording": {"language": file.language, "mime_type": "text/vtt"}}
    response = requests.put(
        f"{event_url}/file",
        headers={"Authorization": auth},
        files={
            "meta": (None, json.dumps(meta), "application/json"),
            "file": (file.name, file.content, "text/vtt"),
        },
        timeout=TIMEOUT,
        allow_redirects=False,
    )
    if response.status_code in (401, 403):
        # log in again next time, the groups in the stored token may be outdated
        TOKEN_CACHE.unlink(missing_ok=True)
    if response.status_code != 200:
        raise RuntimeError(f"gateway returned {error_message(response)}")
    # Older gateway versions answer 200 even if voctoweb rejected the recording, so look for it.
    if not has_subtitle(fetch_current_event(file.event), file.language):
        raise RuntimeError("gateway reported success, but voctoweb does not list the subtitle")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("conference", help="voctoweb conference acronym, e.g. eth0_2025")
    parser.add_argument("source", help="local directory or URL of a directory index")
    parser.add_argument("--upload", action="store_true", help="really upload (default: dry run)")
    parser.add_argument(
        "--overwrite", action="store_true", help="replace published subtitles (default: skip)"
    )
    args = parser.parse_args()

    try:
        files = build_plan(args.conference, args.source, args.overwrite)
    except requests.RequestException as e:
        print(f"Could not read conference or subtitles, nothing uploaded.\n  {e}")
        return 1
    print_plan(files)
    failed = [f for f in files if f.errors]
    ready = [f for f in files if not f.errors and not f.skip]
    skipped = len(files) - len(failed) - len(ready)
    print(
        f"\n{len(files)} files: {len(ready)} ready, {skipped} already published, "
        f"{len(failed)} with errors"
    )
    if not files:
        print("No .vtt files found, nothing uploaded.")
        return 1
    if failed:
        print("Nothing uploaded. Fix or remove the files with errors first.")
        return 1
    if not ready:
        print("Nothing to upload.")
        return 0
    if not args.upload:
        print("Dry run, nothing uploaded. Use --upload to upload the files.")
        return 0

    print()

    auth = os.environ.get("PUBLISHING_GW_AUTH", "")
    if not auth:
        try:
            auth = sso_login()
        except (requests.RequestException, RuntimeError) as e:
            print(f"Login failed, nothing uploaded.\n  {e}")
            return 1

    for file in ready:
        print(f"uploading {file.name} … ", end="", flush=True)
        try:
            upload(file, args.conference, auth)
        except (requests.RequestException, RuntimeError) as e:
            # stop at the first problem instead of repeating it for every file
            print(f"FAILED\n  {e}")
            return 1
        print("ok")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(130)  # 128 + SIGINT
