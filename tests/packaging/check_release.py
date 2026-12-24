"""Check distribution contents and would-be Git files. Pass local-only terms on stdin if needed."""

import hashlib
import re
import subprocess
import sys
import tarfile
import tomllib
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
DOCS = {
    f"docs/{name}.md"
    for name in (
        "A1",
        "RD",
        "contract",
        "acceptance",
        "roadmap",
        "technology",
        "extraction",
        "runtime",
        "access",
        "recovery",
        "release",
        "isolation",
        "evaluation",
    )
}
# Scan the separate service project but keep it out of SDK distributions.
API_FILES = {
    "api/README.md",
    "api/RD.md",
    "api/app.py",
    "api/probe.py",
    "api/client.ts",
    "api/openapi.json",
    "api/pyproject.toml",
    "api/uv.lock",
    "api/tests/test_api.py",
}
READMES = {"README.md", "README.zh-CN.md"}
FILES = READMES | {"LICENSE", "pyproject.toml", "uv.lock", ".gitignore", ".gitattributes"} | DOCS
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
PATTERN = re.compile(
    rb"(?i)(?:[a-z]:[\\/](?:users|home|projects)[\\/]|/(?:home|users)/[^/\s]+/|file:/{3}"
    rb"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|https?://[^\s/]+:[^\s/]+@"
    rb"|gh[pors]_[a-z0-9]{30,}|sk-[a-z0-9_-]{25,}|AKIA[A-Z0-9]{16})"
)


def scan(name, data, markers):
    combined = name.encode() + b"\n" + data
    assert not PATTERN.search(combined), f"review path or credential pattern in {name}"
    assert not any(m.lower() in combined.lower() for m in markers), (
        f"review local-only term in {name}"
    )
    if name.endswith((".docx", ".xlsx")):
        with ZipFile(BytesIO(data)) as z:
            for part in z.namelist():
                scan(part, z.read(part), markers)


def same_content(name, archived, local):
    # Allow CRLF conversion only for source text. Fixtures and the lock are byte-exact.
    if name.endswith((".md", ".py", ".toml")) or name in {
        ".gitattributes",
        ".gitignore",
        "LICENSE",
    }:
        return archived.replace(b"\r\n", b"\n") == local.replace(b"\r\n", b"\n")
    return archived == local


def check_metadata(data):
    message = BytesParser(policy=policy.default).parsebytes(data)
    assert message["Name"] == PROJECT["name"] and message["Version"] == PROJECT["version"]
    assert message["Summary"] == PROJECT["description"]
    assert message["License-Expression"] == PROJECT["license"] == "LicenseRef-MITNC-1.0"
    assert message.get_all("License-File") == PROJECT["license-files"] == ["LICENSE"]
    assert message["Description-Content-Type"].startswith("text/markdown")
    assert set(message.get_all("Project-URL")) == {
        f"{key}, {url}" for key, url in PROJECT["urls"].items()
    }
    assert set(message.get_all("Classifier")) == set(PROJECT["classifiers"])
    assert {word.strip() for word in message["Keywords"].split(",")} == set(PROJECT["keywords"])
    body = message.get_payload(decode=True)
    assert same_content("README.md", body, (ROOT / "README.md").read_bytes())


def check(wheel, source, markers):
    files = (
        subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
        )
        .decode()
        .strip("\0")
        .split("\0")
    )
    assert DOCS | READMES | {"LICENSE"} <= set(files)
    for name in files:
        assert name in FILES | API_FILES or name.startswith(
            ("packages/anchora/", "tests/", "examples/")
        ), name
        assert not (ROOT / name).is_symlink() and (ROOT / name).resolve().is_relative_to(ROOT)
        scan(name, (ROOT / name).read_bytes(), markers)
        if name.endswith(".md"):
            prose = re.sub(
                r"```.*?```", "", (ROOT / name).read_text(encoding="utf-8"), flags=re.DOTALL
            )
            for link in re.findall(r"\]\(([^)]+)\)", prose):
                if "://" not in link:
                    target = ((ROOT / name).parent / link.split("#")[0]).resolve()
                    assert target.relative_to(ROOT).as_posix() in files, (name, link)
    with tarfile.open(source) as t:
        assert all(m.isfile() or m.isdir() for m in t.getmembers())
        members = [m for m in t.getmembers() if m.isfile()]
        names = set()
        for m in members:
            prefix, name = m.name.split("/", 1)
            assert prefix == f"anchora-{PROJECT['version']}" and name not in names
            names.add(name)
            data = t.extractfile(m).read()
            if name == "PKG-INFO":
                check_metadata(data)
            else:
                assert name in files and same_content(name, data, (ROOT / name).read_bytes()), name
            scan(name, data, markers)
        assert "PKG-INFO" in names
        assert names - {"PKG-INFO", ".gitignore", ".gitattributes"} == set(files) - API_FILES - {
            ".gitignore",
            ".gitattributes",
        }
    with ZipFile(wheel) as z:
        assert len(z.namelist()) == len(set(z.namelist()))
        info = f"anchora-{PROJECT['version']}.dist-info/"
        check_metadata(z.read(info + "METADATA"))
        assert same_content(
            "LICENSE", z.read(info + "licenses/LICENSE"), (ROOT / "LICENSE").read_bytes()
        )
        for name in z.namelist():
            data = z.read(name)
            if name.startswith(info):
                assert name[len(info) :] in {"METADATA", "WHEEL", "RECORD", "licenses/LICENSE"}, (
                    name
                )
            else:
                assert (
                    name.startswith("anchora/")
                    and "packages/" + name in files
                    and same_content(name, data, (ROOT / "packages" / name).read_bytes())
                )
            scan(name, data, markers)
        assert {"packages/" + n for n in z.namelist() if n.startswith("anchora/")} == {
            f for f in files if f.startswith("packages/")
        }
        print(
            len(files),
            "repository files,",
            len(names),
            "sdist files,",
            len(z.namelist()),
            "wheel files",
        )
    for path in (wheel, source, ROOT / "uv.lock"):
        print(hashlib.sha256(path.read_bytes()).hexdigest(), path.name)


if __name__ == "__main__":
    terms = sys.stdin.read().splitlines() if "--stdin" in sys.argv else []
    check(
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        [t.encode(enc) for t in terms if t for enc in ("utf-8", "utf-16le")],
    )
