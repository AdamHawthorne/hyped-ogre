"""Read-only release discovery shared by Ogre and disposable GitHub runners."""
from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
import sys
import urllib.request

UPSTREAM = "wowsims/forever"
REPO = "AdamHawthorne/hyped-ogre"
WORKFLOW = "wowsims-review.yml"
LOCK = Path(__file__).with_name("wowsims.lock")
TAG = r"v[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}"
PIN = rf"({TAG}) ([a-f0-9]{{40}}) ({TAG})"


def parse(pin):
    match = re.fullmatch(PIN, pin.strip())
    if not match:
        raise ValueError("Invalid WoWSims pin")
    return match.groups()


# Version, immutable source revision, and the version that started this scoring period.
VERSION, COMMIT, SCORES = parse(LOCK.read_text(encoding="ascii"))


def version(tag):
    return tuple(map(int, tag[1:].split(".")))


def github(path):
    req = urllib.request.Request("https://api.github.com/repos/" + path,
        headers={"User-Agent":"Hyped-Ogre-WoWSims", "Accept":"application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=12) as response:
        return json.loads(response.read(4 * 1024 * 1024))


@dataclass(frozen=True)
class Release:
    tag: str
    sha: str
    scores: str
    notes: str

    @property
    def pin(self):
        return f"{self.tag} {self.sha} {self.scores}"


def latest():
    release = github(f"{UPSTREAM}/releases/latest")
    tag = release["tag_name"]
    if (release.get("draft") or release.get("prerelease") or not re.fullmatch(TAG,tag)
            or version(tag) <= version(VERSION)):
        return None
    sha = github(f"{UPSTREAM}/commits/{tag}")["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha) or sha == COMMIT:
        return None
    # Keep the old leaderboard only for unambiguously documentation-only
    # releases. Truncated or unknown diffs are separate scoring periods.
    scores = tag
    try:
        files = github(f"{UPSTREAM}/compare/{COMMIT}...{sha}").get("files", [])
        def doc(name):
            return name.endswith((".md", ".rst")) or name.startswith("docs/")
        if 0 < len(files) < 300 and all(doc(f["filename"]) and doc(f.get("previous_filename", f["filename"]))
                                       for f in files):
            scores = SCORES
    except (OSError, ValueError, KeyError):
        pass
    return Release(tag,sha,scores,release.get("body") or "No release notes were supplied.")


def checks(release):
    """Only accept our main-branch build for this precise source and score pin."""
    root = f"{REPO}/actions"
    runs = github(f"{root}/workflows/{WORKFLOW}/runs?branch=main&per_page=5")["workflow_runs"]
    for run in runs:
        if (run.get("event") not in ("schedule","workflow_dispatch") or run.get("head_branch") != "main"
                or run.get("head_repository",{}).get("full_name") != REPO):
            continue
        run_id = int(run["id"])
        if run.get("status") != "completed":
            return "pending", run_id
        jobs = github(f"{root}/runs/{run_id}/jobs")["jobs"]
        for job in jobs:
            if job["name"] == "Test WoWSims " + release.pin:
                ok = run["conclusion"] == job["conclusion"] == "success"
                return ("passed" if ok else "failed"), run_id
        # A newer completed discovery did not test this pin. Never use an older green job.
        return "pending", run_id
    return "pending", None


def main(mode):
    if mode == "discover":
        release = latest()
        if release:
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii") as stream:
                print("pin=" + release.pin, file=stream)
        else:
            print("No newer stable WoWSims release.")
    elif mode == "stage":
        if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("GITHUB_REPOSITORY") != REPO:
            raise ValueError("Staging is restricted to the compatibility runner")
        pin = os.environ["CANDIDATE_PIN"]
        tag, sha, rules = parse(pin)
        if version(tag) <= version(VERSION) or rules not in (tag, SCORES) or sha == COMMIT:
            raise ValueError("Unexpected candidate")
        LOCK.write_text(f"{tag} {sha} {rules}\n", encoding="ascii")
    else:
        raise ValueError("Unknown operation")


if __name__ == "__main__":
    main(sys.argv[1])
