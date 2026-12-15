"""Collect licenses from the clean Windows CPU build environment."""

import sys
from importlib.metadata import distributions
from pathlib import Path


def main():
    notices = [
        "SPFinder — Third-party notices",
        (
            "Includes license texts from the Windows CPU build environment. Some "
            "packages are build tools only. The visual model is not bundled."
        ),
        (
            "Microsoft runtime components are subject to their respective Microsoft "
            "license terms. See also the notices in this directory."
        ),
        f"Python {sys.version.split()[0]}",
        (Path(sys.base_prefix) / "LICENSE.txt").read_text(encoding="utf-8-sig"),
    ]
    for dist in sorted(distributions(), key=lambda d: d.name.lower()):
        if dist.name.lower() == "pip":
            continue
        files = [
            f
            for f in dist.files or []
            if f.parts[0].endswith(".dist-info")
            and (
                "licenses" in f.parts
                or f.name.lower().startswith(("license", "copying", "notice"))
            )
        ]
        if dist.name.lower() == "onnxruntime":
            files.extend(["onnxruntime/LICENSE", "onnxruntime/ThirdPartyNotices.txt"])
        if not files:
            raise SystemExit(f"Missing license files: {dist.name} {dist.version}")
        notices.append(f"{'=' * 72}\n{dist.name} {dist.version}")
        for file in files:
            text = dist.locate_file(file).read_text(encoding="utf-8-sig").strip()
            if not text:
                raise SystemExit(f"Empty license: {file}")
            notices.append(f"--- {file} ---\n{text}")
    Path("dist/SPFinder/_internal/THIRD_PARTY_NOTICES.txt").write_text(
        "\n\n".join(notices) + "\n", encoding="utf-8-sig"
    )


if __name__ == "__main__":
    main()
