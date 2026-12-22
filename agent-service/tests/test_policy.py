import os
from pathlib import Path

import pytest

from app.browser import policy
from app.core.errors import PolicyViolation

HOSTS = frozenset({"127.0.0.1", "naukri.com"})


@pytest.mark.parametrize("url", ["http://127.0.0.1:8765/x", "https://www.naukri.com/job/1", "https://naukri.com"])
def test_allowed_urls(url):
    assert policy.check_url(url, HOSTS) == url


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "javascript:alert(1)", "https://naukri.com.evil.example/", "https://evilnaukri.com/",
    "https://user:pw@naukri.com/", "https://example.com/",
])
def test_blocked_urls(url):
    with pytest.raises(PolicyViolation):
        policy.check_url(url, HOSTS)


def test_model_cannot_get_action_tools():
    policy.check_tool("browser_snapshot", for_model=True)
    for name in ["browser_click", "browser_fill_form", "browser_navigate"]:
        with pytest.raises(PolicyViolation):
            policy.check_tool(name, for_model=True)


def test_evaluate_is_forbidden_everywhere():
    for for_model in (True, False):
        with pytest.raises(PolicyViolation):
            policy.check_tool("browser_evaluate", for_model=for_model)


def check(path, root):
    return policy.check_upload(path, root, frozenset({".pdf"}), 1024)


def test_upload_inside_root(upload_root):
    assert check("resume.pdf", upload_root) == (upload_root / "resume.pdf").resolve()


def test_upload_traversal_blocked(upload_root, tmp_path):
    (tmp_path / "secret.pdf").write_bytes(b"x")
    with pytest.raises(PolicyViolation):
        check("../secret.pdf", upload_root)
    with pytest.raises(PolicyViolation):
        check(tmp_path / "secret.pdf", upload_root)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need admin rights on Windows")
def test_upload_symlink_escape_blocked(upload_root, tmp_path):
    (tmp_path / "outside.pdf").write_bytes(b"x")
    (upload_root / "link.pdf").symlink_to(tmp_path / "outside.pdf")
    with pytest.raises(PolicyViolation):
        check("link.pdf", upload_root)


def test_upload_type_and_size(upload_root):
    (upload_root / "notes.txt").write_text("x")
    (upload_root / "big.pdf").write_bytes(b"x" * 2048)
    (upload_root / "empty.pdf").write_bytes(b"")
    for name in ["notes.txt", "big.pdf", "empty.pdf", "missing.pdf"]:
        with pytest.raises(PolicyViolation):
            check(name, upload_root)


@pytest.mark.parametrize("label,expected", [
    ("Submit Application", True), ("Apply now", True), ("Send", True), ("I agree", True),
    ("Next", False), ("Save draft", False), ("Upload Resume", False),
])
def test_submit_detection(label, expected):
    assert policy.looks_like_submit(label) is expected
