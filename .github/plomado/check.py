"""Offline Plomado regression checks. No PR, credentials or network needed."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EDITION = "3a02f86ccecefb6555cc16a72b543d96d88ad4d3"
DIGEST = "a07df466a0ad11572b99127396856864633e99262f689a32eef36af39c88a430"
RULES = ROOT / ".github/plomado/what-people-hate-about-software.md"
IDS = [f"H{i:03d}" for i in range(1, 101)]


def load_rules():
    # Normalize working-tree line endings for Windows checkouts.
    text = RULES.read_text(encoding="utf8")
    if hashlib.sha256(text.encode()).hexdigest() != DIGEST:
        raise ValueError("Rules changed. Compare with the reviewed edition " + EDITION)
    pairs = re.findall(r"(?ms)^#{3,4} (H\d{3}) · (.*?)(?=^##|\Z)", text)
    if [k for k, _ in pairs] != IDS or any(s.count("**Prove it.**") != 1 for _, s in pairs):
        raise ValueError("Missing, duplicate or incomplete rule")
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf8")
    for marker in (EDITION, RULES.relative_to(ROOT).as_posix(), "H081", "H100",
                   "H072", ".github/plomado/check.py", "Prove it"):
        if marker not in agents:
            raise ValueError("Restore the improvement instructions in AGENTS.md: " + marker)
    return dict(pairs)


def review(message):
    """Validate a short work record. Never execute its contents."""
    fields = {}
    for key in ("Pain", "Risk", "Before", "After", "Check", "Docs"):
        rows = re.findall(r"(?m)^" + key + r":[ \t]*(.+)$", message)
        if len(rows) != 1 or len(rows[0].strip()) < 8:
            raise ValueError("Supply one concrete line for " + key)
        fields[key] = rows[0].strip()
    for key in ("Pain", "Risk"):
        if fields[key].split()[0] not in IDS:
            raise ValueError("Begin " + key + " with a valid H001–H100 ID and a reason")
    if fields["Pain"].split()[0] == fields["Risk"].split()[0]:
        raise ValueError("Check a distinct risk")
    if fields["Before"] == fields["After"]:
        raise ValueError("Distinguish the two observations")
    if not re.search(r"\bH(?:08[1-9]|09[0-9]|100)\b", fields["Docs"]):
        raise ValueError("Cite H081–H100 and the docs checked or why unaffected")
    print("Record structure checked. Verify the observations in the linked work.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="*", help="Print selected rules and proof steps")
    parser.add_argument("--review", action="store_true", help="Read six evidence lines from stdin")
    parser.add_argument("--push", action="store_true", help="Check annotated HEAD if present")
    args = parser.parse_args()
    rules = load_rules()
    for key in args.ids:
        if key not in rules:
            raise ValueError("Unknown rule " + key)
        print(key, rules[key].strip())
    if args.ids and not (args.review or args.push):
        return
    if args.review:
        review(sys.stdin.read())
    if args.push:
        message = subprocess.check_output(["git", "log", "-1", "--format=%B"], cwd=ROOT,
                                          encoding="utf8")
        if re.search(r"(?m)^(Pain|Risk):", message):
            review(message)
        else:
            print("No inline evidence on HEAD. Check the work record before claiming closure.")
    probes = sorted((HERE / "cases").glob("*.py"))
    if HERE / "cases/test_H072_review.py" not in probes:
        raise ValueError("Missing regression control test_H072_review.py")
    for probe in probes:
        if (probe.is_symlink() or not re.fullmatch(r"test_H[0-9]{3}_[a-z0-9_]+\.py", probe.name)
                or probe.name[5:9] not in rules):
            raise ValueError("Invalid regression filename: " + probe.name)
        # Only reviewed repository tests. Never interpret issue text as a command.
        print("Replay", probe.name, flush=True)
        subprocess.run([sys.executable, "-I", "-B", str(probe)], cwd=ROOT,
                       timeout=90, check=True)
    print(f"Verified {len(rules)} rule definitions and replayed {len(probes)} local probes.")
    print("Run the relevant native and human checks separately. This is not product sign-off.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
