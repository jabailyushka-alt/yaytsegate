"""Download and verify updates published by the project's maintainers."""
from i18n import tr
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, ProxyHandler

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import product

LATEST = f"https://github.com/{product.REPOSITORY}/releases/latest"
TRUSTED_HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com",
                 "objects.githubusercontent.com"}
LIMIT = 150 * 1024 * 1024
INTERVAL = 30
TAG_PREFIX = "yaytsegate-v"
UPDATE_TASK = product.APP_ID + " Update"


@dataclass(frozen=True)
class Update:
    tag: str
    installer: Path
    digest: str
    modified: int


def version(value):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", value):
        raise ValueError("Invalid release version.")
    return tuple(map(int, value.split(".")))


def trusted_url(url):
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.hostname in TRUSTED_HOSTS and
            parts.username is None and parts.password is None and parts.port in (None, 443))


class GitHubRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        if not trusted_url(new_url):
            raise ValueError("Unexpected update download address.")
        return super().redirect_request(request, response, code, message, headers, new_url)


def open_asset(url):
    if not trusted_url(url):
        raise ValueError("Unexpected update download address.")
    request = Request(url, headers={"User-Agent": product.APP_ID + "/" + product.VERSION})
    port = vpn_port()
    handlers = [GitHubRedirects()]
    if port:  # GitHub sees the VPN's address, not the user's own
        handlers.append(ProxyHandler({"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"}))
    return build_opener(*handlers).open(request, timeout=35)


def vpn_port():
    """The VPN client's local proxy port when it is up, else None (the system's own settings apply)."""
    try:
        import clients
        import strict_gate
        port = strict_gate.upstream_hint()
        if not port:
            client = clients.active()
            port = client.proxy_port() if client.running else None
        return port if isinstance(port, int) and strict_gate.alive(port) else None
    except Exception:
        return None


def read_asset(url, limit):
    with closing(open_asset(url)) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Update metadata is too large.")
    return data


def release_base(tag):
    return f"https://github.com/{product.REPOSITORY}/releases/download/{tag}"


def latest_tag():
    with closing(open_asset(LATEST)) as response:
        address = urlsplit(response.geturl())
    prefix = f"/{product.REPOSITORY}/releases/tag/"
    if address.hostname != "github.com" or not address.path.startswith(prefix):
        return None
    tag = address.path[len(prefix):]
    if not tag.startswith(TAG_PREFIX):
        return None
    version(tag.removeprefix(TAG_PREFIX))
    return tag


def verify_manifest(data, signature, tag):
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(product.UPDATE_PUBLIC_KEY))
    public.verify(signature, data)
    payload = json.loads(data)
    if (not tag.startswith(TAG_PREFIX) or payload["version"] != tag.removeprefix(TAG_PREFIX) or payload["file"] != product.INSTALLER or
            type(payload["size"]) is not int or not 0 < payload["size"] <= LIMIT or
            not re.fullmatch(r"[a-f0-9]{64}", payload["sha256"])):
        raise ValueError("Invalid update metadata.")
    return payload


def download(destination, tag, manifest):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".partial")
    digest = hashlib.sha256()
    size = 0
    try:
        with closing(open_asset(release_base(tag) + "/" + product.INSTALLER)) as response:
            with temporary.open("wb") as output:
                while block := response.read(256 * 1024):
                    size += len(block)
                    if size > manifest["size"]:
                        raise ValueError("Unexpected update size.")
                    digest.update(block)
                    output.write(block)
        if size != manifest["size"] or digest.hexdigest() != manifest["sha256"]:
            raise ValueError("Update download failed verification.")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def get_update(cache, current=None):
    tag = latest_tag()
    if not tag or version(tag.removeprefix(TAG_PREFIX)) <= version(product.VERSION):
        return None
    if (current and current.tag == tag and current.installer.is_file() and
            current.installer.stat().st_mtime_ns == current.modified):
        return current
    base = release_base(tag)
    data = read_asset(base + "/release.json", 4096)
    signature = read_asset(base + "/release.sig", 64)
    manifest = verify_manifest(data, signature, tag)
    destination = cache / tag / product.INSTALLER
    if not matches(destination, manifest["sha256"], manifest["size"]):
        download(destination, tag, manifest)
    return Update(tag, destination, manifest["sha256"], destination.stat().st_mtime_ns)


def matches(installer, digest, size=None):
    if not installer.is_file() or (size is not None and installer.stat().st_size != size):
        return False
    with installer.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == digest


def schedule(update):
    import integration

    if not re.fullmatch(r"[a-f0-9]{64}", update.digest) or not matches(update.installer, update.digest):
        raise ValueError(tr("Файл обновления изменился. Gate загрузит его снова.",
                            "The update file changed. Gate will download it again."))
    integration.ps(
        f"$task={integration.literal(UPDATE_TASK)}; $exe={integration.literal(update.installer)}; "
        "$old=Get-ScheduledTask -TaskName $task -TaskPath '\\' -ErrorAction SilentlyContinue; "
        "$prefix=(Split-Path -Parent (Split-Path -Parent $exe))+[IO.Path]::DirectorySeparatorChar; "
        "if($old -and (@($old.Actions).Count -ne 1 -or !$old.Actions[0].Execute.StartsWith($prefix) "
        "-or $old.Actions[0].Arguments -notmatch '^--restart-update [a-f0-9]{64}$')) "
        "{throw 'Имя задачи обновлений уже используется.'}; "
        "if($old -and $old.State -eq 'Running'){return}; "
        "$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name; "
        f"$a=New-ScheduledTaskAction -Execute $exe -Argument '--restart-update {update.digest}'; "
        "$p=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited; "
        "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 8); "
        "Register-ScheduledTask -TaskPath '\\' -TaskName $task -Action $a "
        "-Principal $p -Settings $s -Force | Out-Null; "
        "Start-ScheduledTask -TaskPath '\\' -TaskName $task",
        tr("Планирование обновления", "Scheduling the update"),
    )


def watch(current_exe, available):
    import sys
    from gate import ENV
    import integration

    if not getattr(sys, "frozen", False):
        return
    cache = ENV / "updates"
    current = None
    failures = 0
    while True:
        try:
            record = integration.state()
            if not record or Path(record["exe"]) != current_exe:
                return
            if not record.get("ready"):
                time.sleep(1)
                continue
            update = get_update(cache, current)
            if update != current:
                available(update)
                current = update
            (cache / "update-error.txt").unlink(missing_ok=True)
            failures = 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidSignature) as error:
            failures = min(failures + 1, 4)
            try:
                cache.mkdir(parents=True, exist_ok=True)
                (cache / "update-error.txt").write_text(str(error), encoding="utf-8")
            except OSError:
                pass
        time.sleep(INTERVAL * 2 ** failures)
