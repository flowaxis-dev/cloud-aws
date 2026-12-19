"""Offline ECR readback for a single Linux OCI manifest. No registry client."""
from hashlib import sha256
import json
import re


def digest(data):
    return "sha256:" + sha256(data).hexdigest()


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate image metadata")
    return obj


def verify_image(*, account, region, repository, arch, approved, observed, config_id, manifest, blobs):
    """Supply target policy, approved manifest ref and build config ID independently."""
    if (not re.fullmatch(r"[0-9]{12}", account) or not re.fullmatch(r"[a-z]+-[a-z]+-[0-9]+", region)
            or not re.fullmatch(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", repository)
            or arch not in ("amd64", "arm64") or not 0 < len(manifest) <= 1024 * 1024):
        raise ValueError("unexpected destination or input")
    ref = f"{account}.dkr.ecr.{region}.amazonaws.com/{repository}@{digest(manifest)}"
    if ref != approved or ref != observed:
        raise ValueError("manifest substitution")
    image = json.loads(manifest, object_pairs_hook=unique)
    if (not isinstance(image, dict) or image.get("schemaVersion") != 2
            or image.get("mediaType") != "application/vnd.oci.image.manifest.v1+json"
            or not isinstance(image.get("layers"), list) or not image["layers"]):
        raise ValueError("expected a single image")

    def read(descriptor, media):
        if (not isinstance(descriptor, dict) or descriptor.get("mediaType") != media
                or not isinstance(descriptor.get("digest"), str) or "urls" in descriptor):
            raise ValueError("unsupported descriptor")
        data = blobs.get(descriptor["digest"])
        if (not data or type(descriptor.get("size")) is not int or len(data) != descriptor["size"]
                or digest(data) != descriptor["digest"]):
            raise ValueError("missing or changed blob")
        return data

    raw = read(image.get("config"), "application/vnd.oci.image.config.v1+json")
    config = json.loads(raw, object_pairs_hook=unique)
    if (digest(raw) != "sha256:" + config_id or not isinstance(config, dict)
            or config.get("os") != "linux" or config.get("architecture") != arch):
        raise ValueError("build identity mismatch")
    for layer in image["layers"]:
        read(layer, "application/vnd.oci.image.layer.v1.tar+gzip")
    return ref
