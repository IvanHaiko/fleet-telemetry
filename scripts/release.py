"""Build the release image of one clean commit, check it, and optionally push it.

The image tag is the first 12 hex digits of the commit (ADR-0062). The build
context is `git archive` of that commit, never the working tree, so private
run directories and credentials under .local-discovery cannot enter it.

    python scripts/release.py build
    python scripts/release.py push --registry <ecr-registry-host>

Run it locally with RECORDING_APP_IMAGE=fleet-telemetry/app:<tag> to test the
exact image the cloud version deploys.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "fleet-telemetry/app"
DOCKERFILE = "runtime/release/Dockerfile"
REGISTRY = re.compile(r"[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com")

# Imports every Python service of the profile needs, without connecting to
# anything; the release revision must equal the commit that was archived.
SMOKE = """
import json, os
import boto3, confluent_kafka
from pymavlink import mavutil
import runtime.continuous.recording_worker
import runtime.continuous.recording_initialize
import runtime.continuous.live_worker
import runtime.continuous.live_initialize
import runtime.continuous.replay_player
print(json.dumps({
    "release": os.environ["FLEET_RELEASE"],
    "confluent_kafka": confluent_kafka.__version__,
    "boto3": boto3.__version__,
}))
"""


class ReleaseError(RuntimeError):
    """A release step failed; the message names the step."""


def run(args: list[str], *, stdin: bytes | None = None, timeout: int = 1800) -> str:
    result = subprocess.run(
        args, cwd=ROOT, input=stdin, capture_output=True, timeout=timeout, check=False
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace")[-2000:]
        raise ReleaseError(f"{args[0]} {args[1]} failed:\n{detail}")
    return result.stdout.decode(errors="replace")


def clean_commit() -> str:
    """Return HEAD, refusing a working tree that differs from it."""
    if run(["git", "status", "--porcelain", "--untracked-files=no"]).strip():
        raise ReleaseError(
            "Commit or stash tracked changes first; a release is one commit."
        )
    revision = run(["git", "rev-parse", "HEAD"]).strip()
    if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        raise ReleaseError("git returned an unexpected revision.")
    return revision


def image_name(revision: str) -> str:
    return f"{REPOSITORY}:{revision[:12]}"


def build() -> dict[str, str]:
    revision = clean_commit()
    image = image_name(revision)
    context = subprocess.run(
        ["git", "archive", "--format=tar", revision],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout
    run(
        [
            "docker",
            "build",
            "--file",
            DOCKERFILE,
            "--build-arg",
            f"REVISION={revision}",
            "--tag",
            image,
            "-",
        ],
        stdin=context,
    )
    smoke = json.loads(
        run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--entrypoint",
                "python",
                image,
                "-P",
                "-c",
                SMOKE,
            ],
            timeout=120,
        )
    )
    if smoke["release"] != revision:
        raise ReleaseError("The image reports a different release revision.")
    image_id = run(["docker", "image", "inspect", "--format", "{{.Id}}", image]).strip()
    return {
        "image": image,
        "image_id": image_id,
        "revision": revision,
        "confluent_kafka": smoke["confluent_kafka"],
        "boto3": smoke["boto3"],
    }


def push(registry: str) -> dict[str, str]:
    """Push the HEAD image to ECR and return the digest to deploy."""
    if REGISTRY.fullmatch(registry) is None:
        raise ReleaseError("--registry must be an ECR registry host.")
    revision = clean_commit()
    local = image_name(revision)
    remote = f"{registry}/{local}"
    run(["docker", "image", "inspect", local], timeout=60)
    run(["docker", "tag", local, remote], timeout=60)
    run(["docker", "push", remote])
    digests = run(
        ["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", remote],
        timeout=60,
    )
    pinned = [
        d for d in json.loads(digests) if d.startswith(f"{registry}/{REPOSITORY}@")
    ]
    if len(pinned) != 1:
        raise ReleaseError("The registry digest of the pushed image is ambiguous.")
    return {"image": remote, "pinned": pinned[0], "revision": revision}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("build", help="build and check the image of HEAD")
    pusher = sub.add_parser("push", help="push the HEAD image to ECR")
    pusher.add_argument("--registry", required=True)
    args = parser.parse_args()
    try:
        result = build() if args.action == "build" else push(args.registry)
    except (ReleaseError, OSError, subprocess.SubprocessError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
