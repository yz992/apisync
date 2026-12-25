import io
import tarfile

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from apisync.cli import main
from apisync.github_pr import GitHubError, open_pull_request

OLD = (
    "from openai import OpenAI\r\nclient = OpenAI()\r\n"
    'client.responses.create(model="gpt-4o-mini", input="hi")\r\n'
)


@pytest.fixture
def key(tmp_path):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path / "test.pem"
    path.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(path)


def archive(files, link=False):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(f"top/{name}")
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
        if link:
            info = tarfile.TarInfo("top/link.py")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(info)
    return data.getvalue()


class FakeGitHub:
    def __init__(self, files, open_pulls=(), branch_exists=False):
        self.files, self.open_pulls = files, list(open_pulls)
        self.branch_exists, self.calls = branch_exists, []

    def __call__(self, method, path, token, body=None, raw=False):
        self.calls.append((method, path, body))
        if path.endswith("/installation"):
            jwt.decode(token, options={"verify_signature": False})
            return 200, {"id": 7}
        if path.endswith("/access_tokens"):
            return 201, {"token": "secret-token"}
        if path == "/installation/token":
            return 204, {}
        if "/pulls?" in path:
            return 200, self.open_pulls
        if path.endswith("/git/ref/heads/main"):
            return 200, {"object": {"sha": "base"}}
        if path.endswith("/git/ref/heads/apisync/fixes"):
            return (200 if self.branch_exists else 404), {}
        if "/tarball/" in path:
            return 200, archive(self.files, link=True)
        if path.endswith("/git/commits/base"):
            return 200, {"tree": {"sha": "tree0"}}
        if "/git/trees/tree0" in path:
            return 200, {"tree": [{"path": "app.py", "mode": "100755"}]}
        if method == "POST" and path.endswith("/pulls"):
            return 201, {"html_url": "https://example.test/pr/1"}
        if method == "POST":
            return 201, {"sha": "new"}
        return 200, {"default_branch": "main"}

    def writes(self):
        return [
            (path, body) for method, path, body in self.calls
            if method != "GET" and "/repos/" in path
        ]


def test_opens_one_draft_pr_and_revokes_token(key, capsys):
    fake = FakeGitHub({"app.py": OLD})
    message = open_pull_request("me/test", "1", key, request=fake)
    assert message.endswith("https://example.test/pr/1")
    writes = dict(fake.writes())
    entry = writes["/repos/me/test/git/trees"]["tree"]
    assert entry == [{
        "path": "app.py", "mode": "100755", "type": "blob",
        "content": OLD.replace("gpt-4o-mini", "gpt-6-luna"),
    }]
    assert writes["/repos/me/test/git/refs"]["ref"] == "refs/heads/apisync/fixes"
    assert writes["/repos/me/test/pulls"]["draft"] is True
    assert writes["/repos/me/test/pulls"]["base"] == "main"
    assert fake.calls[-1][:2] == ("DELETE", "/installation/token")
    assert "secret-token" not in message + capsys.readouterr().out


def test_dry_run_writes_nothing_and_asks_for_read_only(key):
    fake = FakeGitHub({"app.py": OLD})
    message = open_pull_request("me/test", "1", key, dry_run=True, request=fake)
    assert "DRY RUN" in message and "gpt-6-luna" in message
    assert fake.writes() == []
    asked = next(body for _, path, body in fake.calls if path.endswith("/access_tokens"))
    assert asked["permissions"] == {"contents": "read", "pull_requests": "read"}
    assert asked["repositories"] == ["test"]


@pytest.mark.parametrize(
    "fake",
    [FakeGitHub({"app.py": "print(1)\n"}), FakeGitHub({}, open_pulls=[{"html_url": "x"}])],
)
def test_nothing_to_do(key, fake):
    open_pull_request("me/test", "1", key, request=fake)
    assert fake.writes() == []


def test_existing_branch_is_never_overwritten(key):
    fake = FakeGitHub({"app.py": OLD}, branch_exists=True)
    with pytest.raises(GitHubError, match="already exists"):
        open_pull_request("me/test", "1", key, request=fake)
    assert fake.writes() == []


@pytest.mark.parametrize("repo", ["me", "me/..", "me/a?b", "../x/y"])
def test_bad_repo_names(key, repo):
    with pytest.raises(GitHubError):
        open_pull_request(repo, "1", key, request=FakeGitHub({}))


def test_bad_key_message_does_not_show_contents(tmp_path):
    bad = tmp_path / "bad.pem"
    bad.write_text("super-secret-not-a-key")
    with pytest.raises(GitHubError) as error:
        open_pull_request("me/test", "1", str(bad), request=FakeGitHub({}))
    assert "super-secret" not in str(error.value)


def test_cli_needs_settings(monkeypatch):
    monkeypatch.delenv("APISYNC_APP_ID", raising=False)
    with pytest.raises(SystemExit):
        main(["pr", "me/test"])
