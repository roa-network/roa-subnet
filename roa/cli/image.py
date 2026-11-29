"""The private chain's image for local mode (docs/14, rule S10 and test A19).

Rule S10: the chain image is pinned by digest. A tag can be moved to other bytes; a
digest cannot. The values below repeat scripts/localnet.lock (a test keeps the two
equal), because the scripts folder does not travel inside the package.

STATE OF THIS BUILD: the digest is EMPTY. The build could not read the registry
from the build host, and no machine with Docker has run the image yet. While the
digest is empty, local mode refuses to start: "roa up" offers the simulation and says
why. To pin the image, a person with Docker runs

    docker pull ghcr.io/raofoundation/subtensor-localnet:<tag>
    docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/raofoundation/subtensor-localnet:<tag>

and writes the sha256 value into IMAGE_DIGEST here and into scripts/localnet.lock.
"""

from __future__ import annotations

import re

IMAGE_NAME = "ghcr.io/raofoundation/subtensor-localnet"
IMAGE_TAG = "v490"
IMAGE_DIGEST = ""
"""'sha256:' followed by 64 hex characters once it has been read; empty until then."""

CONTAINER_NAME = "roa-demo-chain"
CHAIN_PORTS = (9944, 9945)
CHAIN_ENDPOINT = "ws://127.0.0.1:9944"

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def pinned(digest: str = "") -> bool:
    """True when the image is named by a well-formed digest."""
    return bool(_DIGEST.match(digest or IMAGE_DIGEST))


def reference(digest: str = "") -> str:
    """The image as Docker is asked for it: by digest when pinned, else by tag."""
    value = digest or IMAGE_DIGEST
    if pinned(value):
        return f"{IMAGE_NAME}@{value}"
    return f"{IMAGE_NAME}:{IMAGE_TAG}"


def describe() -> dict[str, str]:
    return {
        "name": IMAGE_NAME,
        "tag": IMAGE_TAG,
        "digest": IMAGE_DIGEST or "not pinned (open item: rule S10, test A19)",
    }
