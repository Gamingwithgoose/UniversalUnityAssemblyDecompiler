"""Detect what kind of Unity game a folder (or file) contains.

Classification rules, in order:
  1. A native IL2CPP binary (GameAssembly.dll/.so/.dylib, libil2cpp.so,
     UnityFramework, *.wasm, NSO) together with global-metadata.dat
     means IL2CPP -- even if a Managed folder with stub assemblies exists.
  2. Managed/Assembly-CSharp.dll without an IL2CPP pair means Mono.
  3. Otherwise the layout is unknown/protected/custom; report what was found.

The scan is depth- and count-bounded so pointing it at a huge library
folder cannot run forever.
"""
from __future__ import annotations

import json
import pathlib
import struct
import sys

METADATA_MAGIC = 0xFAB11BAF  # bytes AF 1B B1 FA, little-endian

IL2CPP_BINARIES = {
    "gameassembly.dll",
    "gameassembly.so",
    "gameassembly.dylib",
    "libil2cpp.so",
    "unityframework",
    "il2cppuserassemblies.prx",
}
CONTAINER_SUFFIXES = {
    ".cpk", ".zip", ".apk", ".xapk", ".apks", ".aab", ".obb", ".ipa",
    ".7z", ".rar", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".pak",
}
BUNDLE_SUFFIXES = {".bundle", ".unity3d", ".assets", ".resS", ".resource"}
UNITY_MARKERS = {"unityplayer.dll", "libunity.so", "globalgamemanagers", "data.unity3d"}

MAX_DEPTH = 8
MAX_FILES = 200_000


def _metadata_version(path: pathlib.Path):
    try:
        with path.open("rb") as fh:
            head = fh.read(8)
        if len(head) == 8:
            magic, version = struct.unpack("<II", head)
            if magic == METADATA_MAGIC:
                return version
    except OSError:
        pass
    return None


def detect(root) -> dict:
    root = pathlib.Path(root)
    report = {
        "root": str(root),
        "backend": "unknown",  # mono | il2cpp | both | unknown
        "data_folders": [],
        "managed_assembly": None,
        "il2cpp_binary": None,
        "metadata": None,
        "metadata_version": None,
        "containers": [],
        "bundles": [],
        "unity_markers": [],
        "notes": [],
    }
    if root.is_file():
        suffix = root.suffix.lower()
        if suffix in CONTAINER_SUFFIXES:
            report["containers"].append(str(root))
            report["notes"].append("Single container file; unpack it first, then re-detect.")
        elif suffix in BUNDLE_SUFFIXES:
            report["bundles"].append(str(root))
        return report
    if not root.is_dir():
        report["notes"].append("Path does not exist.")
        return report

    seen = 0
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > MAX_FILES:
                report["notes"].append(f"Scan stopped after {MAX_FILES} entries.")
                stack.clear()
                break
            name = entry.name
            lower = name.lower()
            if entry.is_dir():
                if lower.endswith("_data") or lower == "data":
                    report["data_folders"].append(str(entry))
                if depth < MAX_DEPTH:
                    stack.append((entry, depth + 1))
                continue
            suffix = entry.suffix.lower()
            if lower == "assembly-csharp.dll" and entry.parent.name.lower() == "managed":
                report["managed_assembly"] = str(entry)
            elif lower == "global-metadata.dat":
                report["metadata"] = str(entry)
                report["metadata_version"] = _metadata_version(entry)
            elif lower in IL2CPP_BINARIES or suffix in (".wasm", ".nso"):
                if report["il2cpp_binary"] is None:
                    report["il2cpp_binary"] = str(entry)
            elif suffix in CONTAINER_SUFFIXES:
                report["containers"].append(str(entry))
            elif suffix in BUNDLE_SUFFIXES or lower in ("level0", "resources.assets"):
                report["bundles"].append(str(entry))
            if lower in UNITY_MARKERS and lower not in report["unity_markers"]:
                report["unity_markers"].append(lower)

    has_il2cpp = bool(report["il2cpp_binary"] and report["metadata"])
    has_mono = bool(report["managed_assembly"])
    if has_il2cpp and has_mono:
        # IL2CPP builds can ship a Managed folder with stubs; the native
        # binary + metadata pair is the real backend.
        report["backend"] = "il2cpp"
        report["notes"].append(
            "Managed/Assembly-CSharp.dll exists but GameAssembly + metadata "
            "means IL2CPP; the managed copy is likely a stub."
        )
    elif has_il2cpp:
        report["backend"] = "il2cpp"
    elif has_mono:
        report["backend"] = "mono"
    elif report["metadata"] or report["il2cpp_binary"]:
        report["notes"].append(
            "Only half of the IL2CPP pair was found (binary or metadata). "
            "The other half may be inside a container or another split."
        )
    if report["metadata"] and report["metadata_version"] is None:
        report["notes"].append(
            "global-metadata.dat does not start with the classic magic; "
            "it may be encrypted/protected or a newer header layout."
        )
    report["containers"].sort()
    report["bundles"].sort()
    report["data_folders"].sort()
    return report


if __name__ == "__main__":
    print(json.dumps(detect(sys.argv[1] if len(sys.argv) > 1 else "."), indent=2))
