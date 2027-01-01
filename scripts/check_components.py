"""Run REIGN component tests from any directory with Python and Node 22."""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web-only", action="store_true", help="Skip backend tests")
    parser.add_argument("--speech", action="store_true", help="Focus on voice, playback and avatar modules")
    args = parser.parse_args()
    modules = sorted(p for p in (ROOT / "tests").glob("*.test.*") if p.suffix in {".js", ".mjs"})
    keywords = ("voice", "speech", "portrait", "avatar", "live_chat")
    if args.speech:
        modules = [p for p in modules if any(k in p.name for k in keywords)]
    if not modules:
        parser.error("No web tests found")
    checks = [("Voice syntax", ["node", "--check", "services/ax/voice.js"]),
              ("Web components", ["node", "--test", *(str(p.relative_to(ROOT)) for p in modules)])]
    if not args.web_only:
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"]
        if args.speech:
            for keyword in keywords:
                cmd.extend(["-k", keyword])
        checks.append(("Backend components", cmd))
    failed = []
    for label, command in checks:
        print(f"Running {label}", flush=True)
        if subprocess.run(command, cwd=ROOT).returncode:
            failed.append(label)
    print("Failed checks: " + ", ".join(failed) if failed else "Selected checks passed")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
