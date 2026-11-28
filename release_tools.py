"""Sign and publish a Windows release from a maintainer checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.hazmat.primitives.serialization import load_pem_private_key

import product
import updates


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def sign(installer, key_file):
    if installer.name != product.INSTALLER:
        raise ValueError("Unexpected installer filename.")
    key = load_pem_private_key(key_file.read_bytes(), password=None)
    if key.public_key().public_bytes_raw().hex() != product.UPDATE_PUBLIC_KEY:
        raise ValueError("The signing key does not match the public key in product.py.")
    with installer.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    manifest = {"version": product.VERSION, "file": installer.name, "size": installer.stat().st_size,
                "sha256": digest}
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = key.sign(payload)
    updates.verify_manifest(payload, signature, "v" + product.VERSION)
    installer.with_name("release.json").write_bytes(payload)
    installer.with_name("release.sig").write_bytes(signature)


def github_token(owner):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never"}
    result = subprocess.run(
        ["git", "credential", "fill"], input=f"protocol=https\nhost=github.com\nusername={owner}\n\n",
        capture_output=True, check=True, text=True, timeout=25, env=env,
    )
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    return fields["password"]


def publish(installer):
    tag = "v" + product.VERSION
    manifest_file, signature_file = (installer.with_name(name) for name in ("release.json", "release.sig"))
    payload = updates.verify_manifest(manifest_file.read_bytes(), signature_file.read_bytes(), tag)
    with installer.open("rb") as source:
        if (installer.stat().st_size != payload["size"] or
                hashlib.file_digest(source, "sha256").hexdigest() != payload["sha256"]):
            raise ValueError("Installer has changed since signing.")
    owner = product.REPOSITORY.split("/")[0]
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ShtefanovGate-Release",
               "Authorization": "Bearer " + github_token(owner)}
    host = "https://api.github.com"
    releases = f"{host}/repos/{product.REPOSITORY}/releases"
    opener = build_opener(NoRedirects())

    def api(url, method="GET", body=None, content_type="application/json"):
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        request = Request(url, method=method, data=data, headers={**headers, "Content-Type": content_type})
        with opener.open(request, timeout=180) as response:
            return json.load(response)

    if api(host + "/user")["login"] != owner:
        raise ValueError("Authenticated GitHub account does not own the release repository.")
    drafts = [release for release in api(releases + "?per_page=100")
              if release["tag_name"] == tag and release["draft"]]
    if drafts:
        draft = drafts[0]
        if draft["assets"]:
            raise ValueError("A draft with uploaded assets already exists. Inspect it before publishing.")
    else:
        draft = api(releases, "POST", {"tag_name": tag, "target_commitish": "main",
                    "name": f"{product.NAME} {product.VERSION}", "draft": True,
                    "body": "Правила для сайтов и приложений, новый установщик и подписанные автообновления."})
    upload_url = f"https://uploads.github.com/repos/{product.REPOSITORY}/releases/{draft['id']}/assets"
    for file in (manifest_file, signature_file, installer):
        print(f"Uploading {file.name}", flush=True)
        api(f"{upload_url}?name={quote(file.name)}", "POST", file.read_bytes(), "application/octet-stream")
    release = api(f"{releases}/{draft['id']}", "PATCH", {"draft": False, "make_latest": "true"})
    print(release["html_url"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sign", "publish"))
    parser.add_argument("installer", type=Path)
    parser.add_argument("--key", type=Path, default=Path(os.environ["LOCALAPPDATA"]) /
                        "ShtefanovGate/release-ed25519.pem")
    args = parser.parse_args()
    try:
        if args.action == "sign":
            sign(args.installer, args.key)
        else:
            publish(args.installer)
    except HTTPError as error:
        raise SystemExit(f"GitHub API returned HTTP {error.code}.") from None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
