#!/usr/bin/env python3
"""Build the Managed Flink application package of one release (ADR-0062).

The package is `recording-job.zip`: the job's Python sources at their repository
paths and one dependency jar, `lib/pyflink-dependencies.jar`. That jar is the
ADR-0023 connector backport, byte-identical to the local image's, plus
aws-msk-iam-auth, kafka-clients and the MSK IAM callback handler for the
relocated Kafka client. Every input is hash-pinned; nothing is resolved or
downloaded here. An offline probe checks the jar before the package is written.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import TypedDict, cast

HERE = Path(__file__).resolve().parent
# Fixed entry time so that equal inputs give an equal package.
ENTRY_TIME = (2026, 1, 1, 0, 0, 0)
SIGNATURE_SUFFIXES = (".SF", ".RSA", ".DSA", ".EC")


class InputPin(TypedDict):
    url: str
    sha256: str


class Pins(TypedDict):
    connector_pin: str
    inputs: dict[str, InputPin]
    javac: str
    java: str
    java_release: int
    handler_source: str
    probe_source: str
    jar_path: str
    worker_zip_path: str
    worker_root_modules: list[str]
    python_files: list[str]
    python_packages: list[str]


class Arguments(argparse.Namespace):
    runtime: Path
    connector: Path
    inputs: Path
    source: Path
    output: Path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_hash(path: Path, expected: str) -> None:
    if digest(path) != expected:
        raise ValueError(f"input hash mismatch: {path.name}")


def entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, ENTRY_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    return info


def merge_jars(jars: list[Path], classes: Path, target: Path) -> dict[str, int]:
    """Merge jars in order into one; any conflicting class is an error.

    Service registrations are concatenated, signatures and manifests dropped,
    and other differing metadata (licences, notices) kept under the name of
    the jar it came from.
    """
    contents: dict[str, bytes] = {}
    services: dict[str, list[str]] = {}
    multi_release = False
    counts: dict[str, int] = {}
    sources = [(jar.name, zipfile.ZipFile(jar)) for jar in jars]
    try:
        for label, archive in sources:
            counts[label] = 0
            for info in archive.infolist():
                name = info.filename
                if info.is_dir() or name.endswith("module-info.class"):
                    continue
                data = archive.read(info)
                if name == "META-INF/MANIFEST.MF":
                    multi_release |= b"Multi-Release: true" in data
                    continue
                if name.startswith("META-INF/") and name.endswith(SIGNATURE_SUFFIXES):
                    continue
                if name.startswith("META-INF/services/"):
                    lines = services.setdefault(name, [])
                    for line in data.decode("utf-8").splitlines():
                        line = line.split("#", 1)[0].strip()
                        if line and line not in lines:
                            lines.append(line)
                    continue
                if name in contents and contents[name] != data:
                    if name.endswith(".class"):
                        raise ValueError("conflicting class: " + name)
                    stem = PurePosixPath(label).stem
                    name = f"META-INF/{stem}/{PurePosixPath(name).name}"
                contents.setdefault(name, data)
                counts[label] += 1
    finally:
        for _, archive in sources:
            archive.close()
    for path in sorted(classes.rglob("*.class")):
        name = path.relative_to(classes).as_posix()
        if name in contents:
            raise ValueError("conflicting class: " + name)
        contents[name] = path.read_bytes()
    manifest = "Manifest-Version: 1.0\r\n"
    if multi_release:
        manifest += "Multi-Release: true\r\n"
    with zipfile.ZipFile(target, "x") as out:
        out.writestr(entry("META-INF/MANIFEST.MF"), manifest + "\r\n")
        for name, lines in sorted(services.items()):
            out.writestr(entry(name), "\n".join(lines) + "\n")
        for name, data in contents.items():
            out.writestr(entry(name), data)
    return counts


def python_sources(source: Path, pins: Pins) -> list[str]:
    names = list(pins["python_files"])
    for package in pins["python_packages"]:
        names += [
            path.relative_to(source).as_posix()
            for path in sorted((source / package).rglob("*.py"))
        ]
    for name in names:
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("missing python source: " + name)
    return sorted(set(names))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runtime",
        type=Path,
        required=True,
        help="the pinned m3-compatibility-002 PyFlink runtime",
    )
    parser.add_argument(
        "--connector",
        type=Path,
        required=True,
        help="connector-local-backport.jar from prepare_connector_backport.py",
    )
    parser.add_argument(
        "--inputs",
        type=Path,
        required=True,
        help="directory holding the jars pinned in managed-package.json",
    )
    parser.add_argument(
        "--source",
        type=Path,
        required=True,
        help="the release's source tree (git archive of one commit)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="new directory for the package and its record",
    )
    args = parser.parse_args(namespace=Arguments())
    pins = cast(Pins, json.loads((HERE / "managed-package.json").read_text()))
    connector_pin = json.loads((HERE / pins["connector_pin"]).read_text())
    runtime = args.runtime.resolve(strict=True)
    source = args.source.resolve(strict=True)
    output = args.output.resolve()
    if output.exists() or output.is_symlink():
        raise ValueError("output exists")
    require_hash(args.connector, connector_pin["patched_sha256"])
    jars = [args.connector.resolve(strict=True)]
    for name, pin in pins["inputs"].items():
        path = (args.inputs / name).resolve(strict=True)
        require_hash(path, pin["sha256"])
        jars.append(path)
    names = python_sources(source, pins)

    output.mkdir()
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        classes, probe_classes = work / "classes", work / "probe"
        javac = str(runtime / pins["javac"])
        compile_path = os.pathsep.join(str(jar) for jar in jars)
        release = str(pins["java_release"])
        subprocess.run(
            [
                javac,
                "--release",
                release,
                "-cp",
                compile_path,
                "-d",
                str(classes),
                str(HERE / pins["handler_source"]),
            ],
            check=True,
        )
        jar = output / "pyflink-dependencies.jar"
        counts = merge_jars(jars, classes, jar)
        subprocess.run(
            [
                javac,
                "--release",
                release,
                "-cp",
                str(jar),
                "-d",
                str(probe_classes),
                str(HERE / pins["probe_source"]),
            ],
            check=True,
        )
        # Flink's own lib supplies what the service's runtime does (SLF4J, log4j).
        # Placeholder credentials only; the probe signs locally and its producer
        # only ever dials the loopback discard port.
        flink_lib = runtime / "venv/lib/python3.12/site-packages/pyflink/lib"
        probe = subprocess.run(
            [
                str(runtime / pins["java"]),
                "-cp",
                os.pathsep.join([str(jar), str(probe_classes), str(flink_lib / "*")]),
                "telemetry.flink.MskIamProbe",
            ],
            env={
                "PATH": "/usr/bin:/bin",
                "AWS_ACCESS_KEY_ID": "AKIAPROBEPROBEPROBE00",
                "AWS_SECRET_ACCESS_KEY": "probe",
                "AWS_REGION": "eu-central-1",
                "AWS_EC2_METADATA_DISABLED": "true",
            },
            capture_output=True,
            text=True,
            timeout=120,
        )
        if probe.returncode != 0:
            raise ValueError("probe failed:\n" + probe.stderr[-4000:])
    results = [line for line in probe.stdout.splitlines() if "=" in line]
    if results != ["relocated_producer=constructed", "sasl_first_message=signed"]:
        raise ValueError("probe did not pass")

    # UDF workers import from one zip on their path (the `pyFiles` run option):
    # every module at its repository path, and the operators at the top level,
    # where the pickled process functions name them.
    workers = io.BytesIO()
    with zipfile.ZipFile(workers, "w") as out:
        for name in names:
            out.writestr(entry(name), (source / name).read_bytes())
        for name in pins["worker_root_modules"]:
            out.writestr(entry(PurePosixPath(name).name), (source / name).read_bytes())
        # zipimport does not find namespace packages such as `runtime/`.
        packages = {
            parent.as_posix()
            for name in names
            for parent in PurePosixPath(name).parents
            if parent.as_posix() != "."
        }
        for package_dir in sorted(packages):
            if f"{package_dir}/__init__.py" not in names:
                out.writestr(entry(f"{package_dir}/__init__.py"), b"")
    package = output / "recording-job.zip"
    with zipfile.ZipFile(package, "x") as out:
        for name in names:
            out.writestr(entry(name), (source / name).read_bytes())
        out.writestr(entry(pins["jar_path"]), jar.read_bytes())
        out.writestr(entry(pins["worker_zip_path"]), workers.getvalue())
    # The entry must import from the package alone, as on the service: an
    # isolated interpreter with only the extracted zip and PyFlink.
    with tempfile.TemporaryDirectory() as scratch:
        with zipfile.ZipFile(package) as archive:
            archive.extractall(scratch)
        imported = subprocess.run(
            [
                str(runtime / "venv/bin/python"),
                "-I",
                "-c",
                "import sys; sys.path[:0] = sys.argv[1:]; import managed_recording_job",
                str(Path(scratch) / "runtime/pyflink"),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if imported.returncode != 0:
            raise ValueError("package entry import failed:\n" + imported.stderr[-2000:])
        # A worker sees only the worker zip.
        imported = subprocess.run(
            [
                str(runtime / "venv/bin/python"),
                "-I",
                "-c",
                "import sys; sys.path[:0] = sys.argv[1:]; "
                "import recording_operator, live_operator",
                str(Path(scratch) / pins["worker_zip_path"]),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if imported.returncode != 0:
            raise ValueError("worker import failed:\n" + imported.stderr[-2000:])
    record = {
        "package_sha256": digest(package),
        "dependency_jar_sha256": digest(jar),
        "connector_sha256": connector_pin["patched_sha256"],
        "inputs": {name: pin["sha256"] for name, pin in pins["inputs"].items()},
        "entries_from": counts,
        "python_files": len(names),
        "probe": results,
    }
    (output / "package-record.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, indent=2))


if __name__ == "__main__":
    main()
