"""Exercise production Compose security settings without secrets or networking.

Only reviewed runtime controls are projected into a unique disposable project.
Never copy env_file, application environment, ports, networks, or commands from
the live service model into this synthetic test.
"""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import uuid


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="family-budget-bot:ci")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    model = json.loads(subprocess.check_output([
        "docker", "compose", "-f", str(root / "docker-compose.prod.yml"),
        "config", "--no-env-resolution", "--format", "json",
    ], text=True))
    for name in ("bot", "worker"):
        service = model["services"][name]
        # YAML flow-list commas otherwise turn mount options into paths.
        assert service["tmpfs"] == ["/tmp:rw,nosuid,nodev,size=256m"], name
        assert service["read_only"] and service["init"], name
        assert "ALL" in service["cap_drop"], name
    controls = {key: model["services"]["bot"][key] for key in (
        "init", "read_only", "cap_drop", "security_opt", "tmpfs", "shm_size",
    )}
    controls["security_opt"] = [
        "seccomp=" + str((root / value.split("=", 1)[1]).resolve())
        if value.startswith("seccomp=") else value
        for value in controls["security_opt"]
    ]
    renderer = {
        **controls, "image": args.image, "network_mode": "none",
        "environment": {"PYTHONPATH": "/app"},
        "volumes": [{"type": "bind", "source": str(root / "tools"),
                     "target": "/smoke", "read_only": True}],
        "command": ["python", "/smoke/browser_smoke.py"],
    }
    project = "family-budget-compose-smoke-" + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix="family-budget-compose-") as directory:
        config = Path(directory) / "compose.json"
        config.write_text(json.dumps({"services": {"renderer": renderer}}))
        command = ["docker", "compose", "-p", project, "-f", str(config)]
        try:
            subprocess.run(command + ["run", "--rm", "--no-deps", "--pull", "never", "renderer"], check=True)
        finally:
            subprocess.run(command + ["down", "--remove-orphans"], check=True)


if __name__ == "__main__":
    main()
