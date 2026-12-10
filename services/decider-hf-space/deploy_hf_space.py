# pyright: strict
"""Deploy the Strands Decider System-1 Docker Space to Hugging Face Spaces.

Usage:
    HF_TOKEN=hf_... .venv/bin/python services/decider-hf-space/deploy_hf_space.py [space_name]

Creates `<username>/<space_name>` on Hugging Face Spaces (`sdk="docker"`, `cpu-basic` 16GB free tier),
uploads `Dockerfile` and `README.md`, removes the old gateway files (`server.py`, `entrypoint.sh`)
from the Space, and prints the live `.hf.space` URL (`STRANDS_DECIDER_URL`).
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import cast

from dotenv import load_dotenv
from huggingface_hub import HfApi, SpaceHardware


def main() -> int:
    repo_root = Path(__file__).resolve().parents[2]
    env_file = repo_root / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)

    token = (
        os.environ.get("HF_TOKEN")
        or os.environ.get("HUGGINGFACE_TOKEN")
        or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    )
    if not token:
        print(
            "Error: HF_TOKEN is not set in environment or .env.\n"
            "Add HF_TOKEN=hf_... to .env (from https://huggingface.co/settings/tokens with Write permission) "
            "and re-run this script.",
            file=sys.stderr,
        )
        return 1

    space_slug = sys.argv[1] if len(sys.argv) > 1 else "strands-decider"
    api = HfApi(token=token)
    whoami_fn = getattr(api, "whoami")
    user_info = cast(dict[str, object], whoami_fn(token=token))
    username = str(user_info.get("name", ""))
    if not username:
        print("Error: Could not resolve Hugging Face username from token.", file=sys.stderr)
        return 1

    repo_id = space_slug if "/" in space_slug else f"{username}/{space_slug}"
    space_dir = Path(__file__).resolve().parent

    try:
        api.space_info(repo_id=repo_id, token=token)
        print(f"[deploy_hf_space] Found existing Hugging Face Space: {repo_id}")
    except Exception:
        print(f"[deploy_hf_space] Creating Hugging Face Docker Space: {repo_id}...")
        api.create_repo(
            repo_id=repo_id,
            token=token,
            repo_type="space",
            space_sdk="docker",
            space_hardware=SpaceHardware.CPU_BASIC,
            exist_ok=True,
        )

    print(f"[deploy_hf_space] Uploading {space_dir} to {repo_id}...")
    api.upload_folder(
        repo_id=repo_id,
        folder_path=space_dir,
        repo_type="space",
        token=token,
        ignore_patterns=["deploy_hf_space.py", "__pycache__", "*.pyc"],
        delete_patterns=["server.py", "entrypoint.sh"],
        commit_message="Run the upstream strands-decider server as documented",
    )

    owner, name = repo_id.split("/", 1)
    live_url = f"https://{owner.lower()}-{name.lower().replace('_', '-')}.hf.space"
    print(f"[deploy_hf_space] Space deployed! Live URL: {live_url}")
    print(f"[deploy_hf_space] Space dashboard: https://huggingface.co/spaces/{repo_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
