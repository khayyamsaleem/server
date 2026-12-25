#!/usr/bin/env python3
"""Build the watercooler's code sandbox: the unkernel backend plugin and an offline Python.

Runs as the one-shot `watercooler-sandbox` service; the bot starts only after it exits 0
(depends_on: service_completed_successfully). Its outputs are named volumes the bot mounts
read-only, so a checkout in the deploy tree can never swap or empty them:

  /out/plugins/unkernel   the plugin's runtime files    -> bot: /opt/data/plugins/unkernel
  /out/sandbox/tools      python3 + locked wheels       -> bot: /srv/watercooler-sandbox/tools
  /out/sandbox/unkernel   unkernel's package + image    -> bot: /srv/watercooler-sandbox/unkernel

Everything fetched is pinned (environment, set in docker-compose.watercooler.yml) and verified
before it is used: the plugin by a hash over its installed files, the Python build by sha256, the
wheels by pip --require-hashes, unkernel's npm package and guest image by the hashes the plugin
records for UNKERNEL_VERSION. Each output records its pins in .stamp, so a deploy that changes
nothing is a no-op, and a new output replaces the old one only once it is complete.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

PLUGINS_OUT = "/out/plugins"
SANDBOX_OUT = "/out/sandbox"
REQUIREMENTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")

#: The plugin files the backend needs at runtime. Its tests, benchmarks and docs stay out, and so
#: does its bundled skill: written for an operator (terminal, apk), it would mislead this bot.
PLUGIN_FILES = ("plugin.yaml", "__init__.py", "unkernel_backend", "LICENSE", "THIRD_PARTY.md")

#: The guest image's Python: aarch64 CPython 3.13 linked against glibc.
WHEEL_PLATFORM = ("--platform", "manylinux_2_28_aarch64", "--platform", "manylinux2014_aarch64",
                  "--python-version", "3.13", "--implementation", "cp")


def log(message: str) -> None:
    print(f"watercooler-sandbox: {message}", flush=True)


def pin(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"watercooler-sandbox: {name} is not set")
    return value


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tree_sha256(root: str) -> str:
    """A hash of a directory's files: sorted relative paths, each with its content's sha256."""
    lines = []
    for here, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name.endswith(".pyc"):
                continue
            path = os.path.join(here, name)
            with open(path, "rb") as fh:
                lines.append(f"{os.path.relpath(path, root)}\0{sha256(fh.read())}\n")
    return sha256("".join(sorted(lines)).encode())


def is_current(dest: str, stamp: dict) -> bool:
    try:
        with open(os.path.join(dest, ".stamp")) as fh:
            return json.load(fh) == stamp
    except (OSError, ValueError):
        return False


def put_in_place(staging: str, dest: str, stamp: dict) -> None:
    """Finish *staging* (same filesystem as *dest*) and swap it in; the old copy goes last."""
    with open(os.path.join(staging, ".stamp"), "w") as fh:
        json.dump(stamp, fh, sort_keys=True)
    old = dest + ".old"
    shutil.rmtree(old, ignore_errors=True)
    if os.path.exists(dest):
        os.rename(dest, old)
    os.rename(staging, dest)
    shutil.rmtree(old, ignore_errors=True)


def build_plugin() -> None:
    url, expected = pin("PLUGIN_URL"), pin("PLUGIN_TREE_SHA256")
    stamp = {"url": url, "tree_sha256": expected}
    dest = os.path.join(PLUGINS_OUT, "unkernel")
    if is_current(dest, stamp):
        log("plugin is current")
        return
    log(f"fetching the plugin: {url}")
    staging = tempfile.mkdtemp(prefix=".unkernel.", dir=PLUGINS_OUT)
    try:
        with tempfile.TemporaryDirectory() as unpacked:
            with tarfile.open(fileobj=io.BytesIO(fetch(url)), mode="r:gz") as tar:
                tar.extractall(unpacked, filter="data")
            # A GitHub archive holds one <repo>-<sha>/ directory (plus, at most, metadata).
            tops = [d for d in os.listdir(unpacked) if os.path.isdir(os.path.join(unpacked, d))]
            if len(tops) != 1:
                sys.exit(f"watercooler-sandbox: expected one directory in the plugin archive, got {tops}")
            source = os.path.join(unpacked, tops[0])
            for name in PLUGIN_FILES:
                src = os.path.join(source, name)
                if os.path.isdir(src):
                    shutil.copytree(src, os.path.join(staging, name))
                else:
                    shutil.copy2(src, os.path.join(staging, name))
        actual = tree_sha256(staging)
        if actual != expected:
            sys.exit(f"watercooler-sandbox: plugin tree hash {actual} != pinned {expected}; "
                     "not installing it")
        os.chmod(staging, 0o755)
        put_in_place(staging, dest, stamp)
        log("plugin installed")
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def build_tools() -> None:
    url, expected = pin("PYTHON_URL"), pin("PYTHON_SHA256")
    with open(REQUIREMENTS, "rb") as fh:
        requirements = fh.read()
    if sha256(requirements) != pin("REQUIREMENTS_SHA256"):
        sys.exit("watercooler-sandbox: requirements.txt does not match REQUIREMENTS_SHA256; "
                 "update the pin in docker-compose.watercooler.yml")
    stamp = {"python_url": url, "python_sha256": expected, "requirements_sha256": sha256(requirements)}
    dest = os.path.join(SANDBOX_OUT, "tools")
    if is_current(dest, stamp):
        log("tools are current")
        return
    log(f"fetching Python: {url}")
    data = fetch(url)
    if sha256(data) != expected:
        sys.exit(f"watercooler-sandbox: Python build sha256 {sha256(data)} != pinned {expected}")
    staging = tempfile.mkdtemp(prefix=".tools.", dir=SANDBOX_OUT)
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            tar.extractall(staging, filter="data")   # relative symlinks (bin/python3 -> ...) stay
        site = os.path.join(staging, "python", "lib", "python3.13", "site-packages")
        log("installing the locked wheels")
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                        "--no-input", "--no-deps", "--require-hashes", "--only-binary=:all:",
                        *WHEEL_PLATFORM, "--target", site, "-r", REQUIREMENTS], check=True)
        # The guest mounts this directory at /opt/tools; bin/ is linked onto its PATH at boot.
        os.makedirs(os.path.join(staging, "bin"))
        wrapper = os.path.join(staging, "bin", "python3")
        with open(wrapper, "w") as fh:
            fh.write('#!/bin/sh\nexec /opt/tools/python/bin/python3 "$@"\n')
        os.chmod(wrapper, 0o755)
        os.chmod(staging, 0o755)
        put_in_place(staging, dest, stamp)
        log("tools installed")
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def build_unkernel_assets() -> None:
    """unkernel's package and the guest image, fetched by the verified plugin's own assets.py.

    The plugin records their hashes per unkernel version and refuses anything that does not match;
    with them prepared here, the bot boots guests without downloading anything.
    """
    version = pin("UNKERNEL_VERSION")
    script = os.path.join(PLUGINS_OUT, "unkernel", "unkernel_backend", "assets.py")
    log(f"checking unkernel {version} and the debian image")
    subprocess.run([sys.executable, "-I", script, "fetch", "--dest", os.path.join(SANDBOX_OUT, "unkernel"),
                    "--version", version, "--distro", "debian"], check=True)


if __name__ == "__main__":
    os.umask(0o022)                                  # the bot reads these as another uid
    for out in (PLUGINS_OUT, SANDBOX_OUT):
        os.makedirs(out, exist_ok=True)
        os.chmod(out, 0o755)
    build_plugin()
    build_tools()
    build_unkernel_assets()
