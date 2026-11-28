"""Install the prompt-review skill and its scoped hooks for the local Codex CLI."""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EVENTS = (
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "SubagentStart",
    "SubagentStop",
    "Stop",
)


def main():
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    # Install a snapshot: later workspace edits do not change the trusted hook in place.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--configure-langfuse",
        action="store_true",
        help="Save the current shell's Langfuse settings for native sessions.",
    )
    if parser.parse_args().configure_langfuse:
        keys = ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")
        settings = {key: os.getenv(key) for key in keys}
        if not all(settings.values()):
            parser.error("Export the three Langfuse settings in this shell first.")
        config_dir = Path.home() / ".config/prompt-review"
        config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=config_dir, delete=False) as tmp:
            json.dump(settings, tmp)
        os.replace(tmp.name, config_dir / "langfuse.json")
    files = (
        "native_hook.py",
        "telemetry.py",
        "skills/prompt-review/SKILL.md",
        "skills/prompt-review/agents/openai.yaml",
    )
    digest = hashlib.sha256(
        b"\x00".join((ROOT / f).read_bytes() for f in files)
    ).hexdigest()[:20]
    base = home / "prompt-review-hooks"
    release = base / digest
    for name in files:
        target = release / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(ROOT / name, target)
        elif target.read_bytes() != (ROOT / name).read_bytes():
            raise SystemExit(
                "Installed hook files differ. Inspect the existing release."
            )
    skill = home / "skills/prompt-review"
    skill.parent.mkdir(parents=True, exist_ok=True)
    if skill.is_symlink() and skill.resolve().is_relative_to(base.resolve()):
        skill.unlink()
    if skill.exists() or skill.is_symlink():
        raise SystemExit("An unrelated prompt-review skill already exists.")
    skill.symlink_to(release / "skills/prompt-review", target_is_directory=True)
    path = home / "hooks.json"
    config = json.loads(path.read_text()) if path.exists() else {}
    hooks = config.setdefault("hooks", {})
    python = sys.executable
    command = shlex.join([python, str(release / "native_hook.py"), str(ROOT)])
    for event in EVENTS:
        groups = hooks.setdefault(event, [])
        for group in groups[:]:
            # Replace only commands installed by this installer, including old versions.
            kept = []
            for handler in group["hooks"]:
                args = (
                    shlex.split(handler.get("command", ""))
                    if handler.get("type") == "command"
                    else []
                )
                owned = (
                    len(args) == 3
                    and Path(args[1]).parent.parent == base
                    and Path(args[1]).name == "native_hook.py"
                )
                if not owned:
                    kept.append(handler)
            group["hooks"] = kept
            if not kept:
                groups.remove(group)
        groups.append(
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": command,
                        "timeout": 15,
                        "statusMessage": "Prompt review",
                    }
                ]
            }
        )
    with tempfile.NamedTemporaryFile(mode="w", dir=home, delete=False) as tmp:
        tmp.write(json.dumps(config, indent=2) + "\n")
    os.replace(tmp.name, path)
    print("Installed prompt-review. In Codex, review its six entries in /hooks.")


if __name__ == "__main__":
    main()
