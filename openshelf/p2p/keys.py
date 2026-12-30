"""Ed25519 keys and signatures through the system's openssl."""

import base64
import binascii
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

from ..errors import OpenShelfError

# DER header of an Ed25519 public key; 32 key bytes follow.
PREFIX = bytes.fromhex("302a300506032b6570032100")


def _openssl(*arguments):
    try:
        return subprocess.run(["openssl", *arguments], capture_output=True, timeout=30)
    except FileNotFoundError as exc:
        raise OpenShelfError("openssl is required for peer sharing") from exc


def private_key(config):
    """Path of this node's private key, created on first use."""
    path = config.path("p2p", "dir") / "key.pem"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        made = _openssl("genpkey", "-algorithm", "ed25519")
        if made.returncode:
            raise OpenShelfError("could not create a key: " + made.stderr.decode(errors="replace"))
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(made.stdout)
    return path


def public_key(config):
    """This node's public key as one line of base64."""
    made = _openssl("pkey", "-in", str(private_key(config)), "-pubout", "-outform", "DER")
    if made.returncode:
        raise OpenShelfError("unreadable private key")
    return base64.b64encode(made.stdout).decode()


def decode(public):
    try:
        data = base64.b64decode(public, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise OpenShelfError("not a public key") from exc
    if len(data) != len(PREFIX) + 32 or not data.startswith(PREFIX):
        raise OpenShelfError("not an Ed25519 public key")
    return data


def fingerprint(public):
    return hashlib.sha256(decode(public)).hexdigest()[:32]


def sign(config, message):
    with tempfile.TemporaryDirectory() as directory:
        data, out = Path(directory, "m"), Path(directory, "s")
        data.write_bytes(message)
        made = _openssl("pkeyutl", "-sign", "-rawin", "-inkey", str(private_key(config)),
                        "-in", str(data), "-out", str(out))
        if made.returncode:
            raise OpenShelfError("signing failed: " + made.stderr.decode(errors="replace"))
        return out.read_bytes()


def verify(public, message, signature):
    with tempfile.TemporaryDirectory() as directory:
        key, data, sig = Path(directory, "k"), Path(directory, "m"), Path(directory, "s")
        key.write_bytes(decode(public))
        data.write_bytes(message)
        sig.write_bytes(signature)
        return _openssl("pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER", "-inkey", str(key),
                        "-in", str(data), "-sigfile", str(sig)).returncode == 0
