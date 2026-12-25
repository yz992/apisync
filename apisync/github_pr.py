"""Open one draft pull request with apisync's safe fixes, using a GitHub App."""

import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import jwt

from apisync.fixer import fix_records_repo
from apisync.matcher import scan_repo
from apisync.pr_description import build_pr_description
from apisync.records.loader import load_records

API = "https://api.github.com"
BRANCH = "apisync/fixes"
TITLE = "apisync: update code for upcoming API changes"
MAX_ARCHIVE = 50_000_000
MAX_UNPACKED = 200_000_000
MAX_FILES = 20_000
REPO_NAME = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")

# request(method, path, token, body=None, raw=False) -> (status, data)
Request = Callable[..., tuple]


class GitHubError(RuntimeError):
    """A problem that is safe to show to the user (never contains a token or key)."""


class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            if not newurl.startswith("https://"):
                raise GitHubError("GitHub redirected to a non-HTTPS address.")
            new.remove_header("Authorization")
        return new


def _request(method: str, path: str, token: str, body=None, raw: bool = False) -> tuple:
    request = urllib.request.Request(
        API + path,
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "apisync",
        },
    )
    opener = urllib.request.build_opener(_DropAuthOnRedirect)
    try:
        with opener.open(request, timeout=30) as response:
            data = response.read(MAX_ARCHIVE + 1)
            if len(data) > MAX_ARCHIVE:
                raise GitHubError("The repository download is too large.")
            status = response.status
    except urllib.error.HTTPError as error:
        status, data, raw = error.code, error.read(10_000), False
    except urllib.error.URLError as error:
        raise GitHubError(f"Could not reach GitHub: {error.reason}") from None
    if raw:
        return status, data
    try:
        return status, json.loads(data) if data else {}
    except ValueError:
        return status, {}


def _expect(result: tuple, wanted: int, action: str):
    status, data = result
    if status != wanted:
        message = data.get("message", "") if isinstance(data, dict) else ""
        raise GitHubError(f"Could not {action} (GitHub returned {status}). {message}".strip())
    return data


def app_jwt(app_id: str, key_path: str) -> str:
    """Sign a short-lived token identifying the app."""
    try:
        key = Path(key_path).expanduser().read_bytes()
    except OSError:
        raise GitHubError("Could not read the private key file. Check the path.") from None
    now = int(time.time())
    try:
        return jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": app_id}, key, algorithm="RS256"
        )
    except (ValueError, TypeError, jwt.PyJWTError):
        raise GitHubError("The private key file is not a valid .pem key.") from None


def _unpack(archive: bytes, destination: Path) -> None:
    """Extract regular files only, dropping GitHub's top-level folder."""
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for count, member in enumerate(tar):
                if count > MAX_FILES:
                    raise GitHubError("The repository has too many files.")
                parts = PurePosixPath(member.name).parts[1:]
                if not member.isfile() or not parts or ".." in parts or ".git" in parts:
                    continue
                total += member.size
                if total > MAX_UNPACKED:
                    raise GitHubError("The repository is too large to unpack.")
                target = destination.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tar.extractfile(member).read())
    except (tarfile.TarError, OSError):
        raise GitHubError("Could not unpack the repository download.") from None


def _apply(root: Path, diff: str) -> None:
    """Apply one of our own diffs inside the temporary folder."""
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(root.parent)}
    for name in ("GIT_DIR", "GIT_WORK_TREE"):
        env.pop(name, None)
    done = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "-"],
        input=diff.encode(), cwd=root, env=env, capture_output=True, timeout=60,
    )
    if done.returncode:
        raise GitHubError("Could not apply a proposed fix, so nothing was changed.")


def open_pull_request(
    repo: str, app_id: str, key_path: str, *, dry_run: bool = False,
    request: Request = _request,
) -> str:
    """Scan owner/repo and open a draft PR. Returns a message for the user."""
    if not REPO_NAME.fullmatch(repo) or repo.split("/")[1] in {".", ".."}:
        raise GitHubError("Give the repository as owner/name.")
    owner, name = repo.split("/")
    app_token = app_jwt(app_id, key_path)
    installation = _expect(
        request("GET", f"/repos/{repo}/installation", app_token), 200,
        "find the app on that repository (is it installed there?)",
    )
    write = "read" if dry_run else "write"
    token = _expect(
        request(
            "POST", f"/app/installations/{installation['id']}/access_tokens", app_token,
            {"repositories": [name], "permissions": {"contents": write, "pull_requests": write}},
        ),
        201, "get access to the repository",
    )["token"]
    try:
        return _run(repo, owner, token, dry_run, request)
    finally:
        try:
            request("DELETE", "/installation/token", token)
        except GitHubError:
            pass  # It expires within an hour anyway.


def _run(repo: str, owner: str, token: str, dry_run: bool, request: Request) -> str:
    def call(method, path, wanted, action, body=None, raw=False):
        return _expect(request(method, f"/repos/{repo}{path}", token, body, raw), wanted, action)

    default = call("GET", "", 200, "read the repository")["default_branch"]
    head = quote(f"{owner}:{BRANCH}", safe="")
    existing = call("GET", f"/pulls?state=open&head={head}", 200, "check for open pull requests")
    if existing:
        return f"A pull request is already open: {existing[0]['html_url']}"
    base = call(
        "GET", f"/git/ref/heads/{quote(default)}", 200, "read the default branch"
    )["object"]["sha"]
    archive = call("GET", f"/tarball/{base}", 200, "download the repository", raw=True)

    with tempfile.TemporaryDirectory(prefix="apisync-") as folder:
        root = Path(folder).resolve() / "repo"
        root.mkdir()
        _unpack(archive, root)
        records = [record for record in load_records() if record.id in {"S2", "O1"}]
        matches = scan_repo(root, records)
        fixes = fix_records_repo(root, matches, records)
        safe = [fix for fix in fixes if fix.status == "fixed" and fix.diff]
        if not safe:
            return f"No safe fixes found, so nothing was changed. Findings: {len(matches)}."
        description = build_pr_description(matches, fixes, records)
        if dry_run:
            diffs = "".join(fix.diff for fix in safe)
            return f"DRY RUN: nothing was written to GitHub.\n\n{description}\n{diffs}"
        changed = {}
        for fix in safe:
            _apply(root, fix.diff)
            changed[fix.file] = (root / fix.file).read_bytes().decode("utf-8")

    status, _ = request("GET", f"/repos/{repo}/git/ref/heads/{BRANCH}", token)
    if status != 404:
        raise GitHubError(
            f"The branch {BRANCH} already exists (or could not be checked). "
            "Delete it on GitHub if you no longer need it, then try again."
        )
    base_tree = call("GET", f"/git/commits/{base}", 200, "read the latest commit")["tree"]["sha"]
    listing = call("GET", f"/git/trees/{base_tree}?recursive=1", 200, "list files")
    modes = {item["path"]: item["mode"] for item in listing["tree"]}
    tree = call(
        "POST", "/git/trees", 201, "prepare the changes",
        {
            "base_tree": base_tree,
            "tree": [
                {"path": path, "mode": modes.get(path, "100644"), "type": "blob", "content": text}
                for path, text in changed.items()
            ],
        },
    )["sha"]
    commit = call(
        "POST", "/git/commits", 201, "create the commit",
        {"message": TITLE, "tree": tree, "parents": [base]},
    )["sha"]
    call("POST", "/git/refs", 201, "create the branch",
         {"ref": f"refs/heads/{BRANCH}", "sha": commit})
    pull = call(
        "POST", "/pulls", 201, "open the pull request",
        {"title": TITLE, "head": BRANCH, "base": default, "body": description, "draft": True},
    )
    return f"Draft pull request opened: {pull['html_url']}"
