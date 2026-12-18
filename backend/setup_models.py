"""Pull the models this machine's tier needs:  python -m backend.setup_models"""

import shutil
import subprocess
import sys

from backend import model_config


def main() -> int:
    info = model_config.summary()
    print(f"GPU tier: {info['tier']} ({info['tier_note']})")
    ollama = shutil.which("ollama")
    if not ollama:
        print("Ollama is not installed. Get it from https://ollama.com and run this again.")
        return 1
    for role, model in info["models"].items():
        print(f"\n[{role}] ollama pull {model}")
        if subprocess.run([ollama, "pull", model], check=False).returncode != 0:
            print(f"Failed to pull {model}")
            return 1
    print("\nAll models ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
