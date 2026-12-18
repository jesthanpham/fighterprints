from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_ci_builds_the_deployed_docker_image_without_pushing():
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]
    builds = [j for j in jobs.values() if any("docker build" in str(s.get("run", "")) for s in j["steps"])]
    assert len(builds) == 1
    job = builds[0]
    assert job.get("timeout-minutes")
    commands = " ".join(str(s.get("run", "")) for s in job["steps"])
    assert "push" not in commands
    assert "-f Dockerfile" in commands or commands.rstrip().endswith(" .")
