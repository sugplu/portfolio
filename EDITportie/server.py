"""Run the local Portfolio and résumé editor. No credentials are stored here."""
import argparse
import ast
import hashlib
import hmac
import html
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
import webbrowser

EDITOR = Path(__file__).resolve().parent
PORTFOLIO = EDITOR.parent
RESUME = PORTFOLIO.parent
WEBSITE = PORTFOLIO / "index.html"
BUILDER = RESUME / "build_resume.py"
PUBLIC_PDF = PORTFOLIO / "resume.pdf"
LIVE = "https://portfolio.dominares.org/"
GIT_EMAIL = "269311516+sugplu@users.noreply.github.com"
PUBLISH_MESSAGE = "Update portfolio and resume from EDITportie"
PUBLIC_FILES = ("index.html", "resume.pdf")
PHONE_NUMBER = re.compile(r"(?<!\d)(?:\(?\d{3}\)?[ .-]*\d{3}[ .-]*\d{4})(?!\d)")
FORMATTED_PHONE = re.compile(r"(?<!\d)\(?\d{3}\)?[ .-]+\d{3}[ .-]+\d{4}(?!\d)")
LOCK = threading.Lock()
TOKEN = secrets.token_urlsafe(32)
GROUPS = {
    "why": "Why hire me", "work": "Featured work", "dominares": "Dominares", "experience": "Reform and experience",
    "lab": "Side projects", "more": "Project index", "how": "How I work",
}


class EditorError(Exception):
    pass


class WebsiteFields(HTMLParser):
    leaf_tags = {"h2", "h3", "p", "dd", "li"}
    void_tags = {"area", "base", "br", "col", "embed", "hr", "img", "input",
                 "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.offsets = [0, *(m.end() for m in re.finditer("\n", source))]
        self.stack = []
        self.fields = []
        self.feed(source)

    def source_position(self):
        row, col = self.getpos()
        return self.offsets[row - 1] + col

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        group = self.stack[-1]["group"] if self.stack else None
        classes = attrs.get("class", "").split()
        if tag == "section":
            group = GROUPS.get(attrs.get("id"))
        if self.stack:
            self.stack[-1]["nested"] = True
        key = "name" if "hero-name" in classes else None
        if "lead" in classes and tag == "p":
            group = "Opening"
        if tag not in self.void_tags:
            self.stack.append(dict(tag=tag, group=group, start=self.source_position() + len(self.get_starttag_text()),
                                   nested=False, key=key))

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1]["tag"] != tag:
            return
        item = self.stack.pop()
        if item["nested"] or not (item["key"] or item["group"] and tag in self.leaf_tags):
            return
        start, end = item["start"], self.source_position()
        current = html.unescape(self.source[start:end]).strip()
        if not current:
            return
        self.fields.append(dict(
            key=item["key"] or f"web-{len(self.fields)}", group=item["group"] or "Profile",
            label={"h1":"Name", "h2":"Section title", "h3":"Heading", "dd":"Project detail",
                   "li":"List item", "p":"Paragraph"}[tag],
            value=current, start=start, end=end,
        ))


def read_resume(source):
    tree = ast.parse(source)
    blocks = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                  and any(isinstance(target, ast.Name) and target.id == "BLOCKS" for target in node.targets))
    fields = []
    group = "Profile"
    for position, block in enumerate(blocks.elts):
        kind, value = block.elts
        if kind.value == "section":
            group = value.value.title()
        if kind.value in {"contact", "name"} or not isinstance(value, ast.Constant):
            continue
        fields.append(dict(key=f"resume-{position}", group=group, value=value.value,
                           label=kind.value.replace("body", "Paragraph").title(), node=value))
    return fields, blocks.elts[0].elts[1]


def load_content():
    if not BUILDER.is_file():
        raise EditorError("Open EDITportie from the shared Resume/Portfolio folder so it can find build_resume.py.")
    website, builder = WEBSITE.read_text(), BUILDER.read_text()
    return website, builder, hashlib.sha256((website + "\0" + builder).encode()).hexdigest()


def form_state():
    website, builder, revision = load_content()
    web = WebsiteFields(website).fields
    resume, _ = read_resume(builder)
    return {"revision":revision, "website":web,
            "resume":[{k:v for k,v in field.items() if k != "node"} for field in resume]}


def change_text(value, default, limit=1400):
    if value is None:
        return default
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or "\x00" in value:
        raise EditorError(f"Text fields must contain 1–{limit} characters.")
    value = " ".join(value.split())
    if PHONE_NUMBER.search(value):
        raise EditorError("The portfolio and public résumé cannot include a phone number.")
    return value


def replace_strings(source, updates):
    """Change Python string literals by byte offset, preserving other source."""
    lines = source.encode().splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    encoded = source.encode()
    replacements = []
    for node, value in updates:
        start = offsets[node.lineno - 1] + node.col_offset
        end = offsets[node.end_lineno - 1] + node.end_col_offset
        replacements.append((start, end, json.dumps(value, ensure_ascii=False).encode()))
    for start, end, replacement in sorted(replacements, reverse=True):
        encoded = encoded[:start] + replacement + encoded[end:]
    return encoded.decode()


def checked_run(args, cwd, failure, timeout=90):
    try:
        completed = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise EditorError(failure) from None
    if completed.returncode:
        raise EditorError(failure)
    return completed.stdout.strip()


def staged_resume(builder, folder):
    (folder / "Portfolio").mkdir()
    (folder / "build_resume.py").write_text(builder)
    shutil.copytree(RESUME / "fonts", folder / "fonts")  # the résumé PDF embeds these
    checked_run(
        ["uv", "run", "--python", "3.12", "--with", "python-docx", "--with", "reportlab",
         "--with", "pymupdf", "python", "build_resume.py"], folder,
        "The résumé could not be built. Check that uv is available and the résumé still fits on one page.",
    )
    base = "Joseph Linares - Resume"
    return {
        PUBLIC_PDF: (folder / "Portfolio" / "resume.pdf").read_bytes(),
        **{RESUME / (base + ext): (folder / (base + ext)).read_bytes() for ext in (".pdf", ".docx", ".md")},
        RESUME / "resume-preview.png": (folder / "resume-preview.png").read_bytes(),
    }


def install_files(updates):
    # Stage each replacement on the same volume as its destination.
    previous = {path: path.read_bytes() for path in updates}
    try:
        for path, value in updates.items():
            atomic_write(path, value)
    except OSError:
        for path, value in previous.items():
            atomic_write(path, value)
        raise EditorError("The shared folder could not be updated. Reopen it and try again.") from None


def atomic_write(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        name = Path(temp.name)
        try:
            temp.write(value)
            temp.close()
            name.chmod(path.stat().st_mode & 0o777)
            os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)


def save_content(payload):
    website, builder, revision = load_content()
    if payload.get("revision") != revision:
        raise EditorError("The files changed since you opened the editor. Reload before saving.")
    values = payload.get("values")
    if not isinstance(values, dict):
        raise EditorError("No edits were received.")
    fields = WebsiteFields(website).fields
    resume, name_node = read_resume(builder)
    name = next(field for field in fields if field["key"] == "name")
    new_name = change_text(values.get("name"), name["value"], 70)
    for field in sorted(fields, key=lambda field:field["start"], reverse=True):
        if field["key"] not in values or field["key"] == "name":
            continue
        updated = html.escape(change_text(values[field["key"]], field["value"]))
        website = website[:field["start"]] + updated + website[field["end"]:]
    if new_name != name["value"]:
        website = website.replace(html.escape(name["value"]), html.escape(new_name))
    if FORMATTED_PHONE.search(html.unescape(website)):
        raise EditorError("The public portfolio cannot include a phone number.")
    updates = [(field["node"], change_text(values[field["key"]], field["value"]))
               for field in resume if field["key"] in values]
    if new_name != name_node.value:
        updates.append((name_node, new_name))
    builder = replace_strings(builder, updates)
    with tempfile.TemporaryDirectory(prefix="editportie-") as directory:
        files = staged_resume(builder, Path(directory))
        if load_content()[2] != revision:
            raise EditorError("The files changed during the build. Reload before saving.")
        install_files({WEBSITE:website.encode(), BUILDER:builder.encode(), **files})
    return form_state()


def git(*args):
    return checked_run(["git", *args], PORTFOLIO, "Git could not finish. Check the connection and GitHub sign-in.")


def publish(payload):
    if payload.get("revision") != load_content()[2]:
        raise EditorError("The files changed since you opened the editor. Reload before publishing.")
    if git("branch", "--show-current") != "main":
        raise EditorError("Switch the portfolio checkout to main before publishing.")
    if git("diff", "--cached", "--name-only"):
        raise EditorError("Finish the staged Git changes before publishing from EDITportie.")
    remote = git("ls-remote", "--exit-code", "origin", "refs/heads/main").split()[0]
    head = git("rev-parse", "HEAD")
    changes = git("diff", "--name-only", "HEAD", "--", *PUBLIC_FILES)
    if head != remote:
        retry = (git("rev-parse", "HEAD^") == remote
                 and git("log", "-1", "--format=%s") == PUBLISH_MESSAGE and not changes)
        if not retry:
            raise EditorError("GitHub and this checkout differ. Sync main before publishing.")
    if changes:
        if FORMATTED_PHONE.search(html.unescape(WEBSITE.read_text())):
            raise EditorError("The public portfolio cannot include a phone number.")
        checked_run(
            ["uv", "run", "--python", "3.12", "--with", "pymupdf", "python", "-c",
             "import re, pymupdf; doc=pymupdf.open('resume.pdf'); "
             "assert len(doc)==1; "
             f"assert not re.search({PHONE_NUMBER.pattern!r}, doc[0].get_text()); "
             f"assert any(link.get('uri')=={LIVE!r} for link in doc[0].get_links())"],
            PORTFOLIO, "The public PDF must be one page, link to the portfolio, and have no phone number.",
        )
        git("-c", "user.name=Dominares", "-c", f"user.email={GIT_EMAIL}",
            "commit", "--only", "-m", PUBLISH_MESSAGE, "--", *PUBLIC_FILES)
    if changes or head != remote:
        git("push", "origin", "HEAD:refs/heads/main")
    wanted = {LIVE: WEBSITE.read_bytes(), LIVE + "resume.pdf": PUBLIC_PDF.read_bytes()}
    until = time.monotonic() + 65
    while time.monotonic() < until:
        try:
            for url, data in wanted.items():
                response = subprocess.run(
                    ["curl", "--fail", "--silent", "--location", "--max-time", "7",
                     "-H", "Cache-Control: no-cache", url],
                    capture_output=True, timeout=9,
                )
                if response.returncode or response.stdout != data:
                    break
            else:
                return {"verified":True, "url":LIVE}
        except (OSError, subprocess.TimeoutExpired):
            pass
        time.sleep(4)
    return {"verified":False, "url":LIVE}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def reply(self, status, body, mime="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def api(self, data, status=200):
        self.reply(status, json.dumps(data).encode())

    def valid_host(self):
        return self.headers.get("Host") == urlsplit(self.origin).netloc

    def do_GET(self):
        if not self.valid_host():
            self.api({"error":"Open the editor on 127.0.0.1."}, 403)
            return
        path = urlsplit(self.path).path
        if path == "/health":
            self.api({"ok":True})
        elif path == "/":
            page = (EDITOR / "app.html").read_text().replace("__EDITPORTIE_TOKEN__", TOKEN)
            self.reply(200, page.encode(), "text/html; charset=utf-8")
        elif path == "/api/content":
            try:
                with LOCK:
                    self.api(form_state())
            except EditorError as exc:
                self.api({"error":str(exc)}, 400)
        else:
            name = path.removeprefix("/preview/")
            candidate = PORTFOLIO / ("index.html" if not name else name)
            valid_preview = path.startswith("/preview/") and (
                name in ("", *PUBLIC_FILES) or re.fullmatch(r"shots/[a-zA-Z0-9._-]+", name))
            if valid_preview and candidate.is_file() and candidate.resolve().is_relative_to(PORTFOLIO):
                mime = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
                self.reply(200, candidate.read_bytes(), mime)
            else:
                self.api({"error":"Page not found."}, 404)

    def do_POST(self):
        if not (self.valid_host() and self.headers.get("Origin") == self.origin
                and hmac.compare_digest(self.headers.get("X-Editportie", ""), TOKEN)):
            self.api({"error":"Reload EDITportie to reconnect."}, 403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 200_000:
                raise EditorError("The request size is invalid.")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise EditorError("The request is invalid.")
            with LOCK:
                if self.path == "/api/save":
                    response = save_content(payload)
                elif self.path == "/api/publish":
                    response = publish(payload)
                else:
                    self.api({"error":"Page not found."}, 404)
                    return
            self.api(response)
        except (EditorError, json.JSONDecodeError, ValueError) as exc:
            self.api({"error":str(exc)}, 400)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8613)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        address = f"http://127.0.0.1:{server.server_port}/"
        print(f"EDITportie is running at {address}", flush=True)
        if args.open:
            webbrowser.open(address)
        server.serve_forever()


if __name__ == "__main__":
    main()
