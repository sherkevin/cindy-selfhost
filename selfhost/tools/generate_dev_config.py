"""Build isolated endpoint files for the Cindy development client."""

import argparse
import ipaddress
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit


REGION_FILES = {"cn": "endpoint.json", "global": "endpoint.global.json"}
MIRRORS_FILE = "endpoint-manifest-mirrors.json"


def service_base(value):
    """Accept HTTPS, or HTTP to a literal loopback address for local development."""
    if not re.fullmatch(r"[A-Za-z0-9.:/\[\]_-]+", value):
        raise argparse.ArgumentTypeError("expected a base URL without credentials, query or fragment")
    try:
        url = urlsplit(value)
        host = url.hostname
        port = url.port
        if not host or port == 0 or url.netloc.endswith(":"):
            raise ValueError("expected a valid host and optional port")
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            if not re.fullmatch(r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", host):
                raise ValueError("invalid DNS hostname")
            loopback = host == "localhost"
        if url.scheme != "https" and not (loopback and url.scheme == "http"):
            raise ValueError("use HTTPS, or HTTP with localhost or a literal loopback IP")
        if any(part in {".", ".."} for part in url.path.split("/")):
            raise ValueError("relative path segments are not accepted")
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    return value.rstrip("/")


def build_config(source, chat_base, auth_bases, manifest_base, mirror_base):
    files = {}
    mirrors = json.loads((source / MIRRORS_FILE).read_text(encoding="utf-8-sig"))
    if not isinstance(mirrors, dict) or set(mirrors) != set(REGION_FILES):
        raise ValueError("unexpected upstream mirror regions")
    for region, filename in REGION_FILES.items():
        upstream = json.loads((source / filename).read_text(encoding="utf-8-sig"))
        if not isinstance(upstream, dict) or upstream.get("schemaVersion") != 1:
            raise ValueError(f"{filename}: unsupported endpoint schema")
        if not {"chatApiBaseUrl", "authApiBaseUrl", "cdnBaseUrl"} <= upstream.keys():
            raise ValueError(f"{filename}: missing expected endpoint fields")
        manifest = {"schemaVersion": 1, "region": region}
        for key in upstream:
            if key.lower().endswith("url"):
                manifest[key] = ""
        manifest["chatApiBaseUrl"] = chat_base
        manifest["authApiBaseUrl"] = auth_bases[region] or ""
        manifest["cdnBaseUrl"] = f"{manifest_base}/{region}" if manifest_base else ""
        mirrors[region] = [f"{mirror_base}/{region}/endpoint.json"] if mirror_base else []
        files[filename] = manifest
        if manifest_base:
            files[f"{region}/endpoint.json"] = manifest
    files[MIRRORS_FILE] = mirrors
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config_dir", type=Path, help="the read-only upstream config directory")
    parser.add_argument("output_dir", type=Path, help="new directory outside the upstream config")
    parser.add_argument("--chat-base", type=service_base, required=True)
    parser.add_argument("--cn-auth-base", type=service_base)
    parser.add_argument("--global-auth-base", type=service_base)
    parser.add_argument("--manifest-base", type=service_base, help="base serving cn/ and global/ manifests")
    parser.add_argument("--mirror-base", type=service_base, help="optional independent manifest mirror")
    args = parser.parse_args()
    if args.mirror_base and not args.manifest_base:
        parser.error("--mirror-base requires --manifest-base")
    source = args.config_dir.resolve()
    target = args.output_dir.resolve()
    if target == source or source in target.parents or target.exists() or args.output_dir.is_symlink():
        parser.error("choose a new output directory outside the upstream config")
    try:
        auth_bases = {"cn": args.cn_auth_base, "global": args.global_auth_base}
        files = build_config(source, args.chat_base, auth_bases, args.manifest_base, args.mirror_base)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            staged = Path(temp) / "config"
            for filename, content in files.items():
                output = staged / filename
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
            staged.rename(target)
    except (ValueError, OSError) as error:
        parser.exit(2, f"Cannot generate configs: {error}\n")
    print(f"Wrote {len(files)} files to {target}")


if __name__ == "__main__":
    main()
