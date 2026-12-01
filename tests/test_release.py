"""The release image installs exactly the locked pymavlink dependencies."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_mavlink_requirements_equal_the_lock() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {
        package["name"]: (
            package["version"],
            {
                artifact["hash"].removeprefix("sha256:")
                for artifact in [package.get("sdist", {}), *package.get("wheels", [])]
                if "hash" in artifact
            },
        )
        for package in lock["package"]
    }
    text = (ROOT / "runtime/release/mavlink-requirements.txt").read_text(
        encoding="utf-8"
    )
    pinned: dict[str, tuple[str, set[str]]] = {}
    for block in re.split(r"\n(?=[a-z])", text.split("\n", 3)[3]):
        name, version = re.match(r"([a-z0-9-]+)==(\S+)", block).groups()  # type: ignore[union-attr]
        pinned[name] = (version, set(re.findall(r"sha256:([0-9a-f]{64})", block)))
    assert set(pinned) == {"fastcrc", "lxml", "pymavlink"}
    for name, entry in pinned.items():
        assert entry == locked[name], name
