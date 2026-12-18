"""
Start the workbench so your phone can reach it:

    python -m backend.serve            # LAN: phone on the same Wi-Fi
    python -m backend.serve --local    # this computer only

It serves the built web app and the API on one port, prints the address to
open on the phone, and reminds you to pair with the QR code.
"""

import argparse
import os
from pathlib import Path

import uvicorn

from backend import model_config
from backend.pairing import lan_ip

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Sovereign AI Workbench")
    parser.add_argument("--port", type=int, default=int(os.getenv("SOVEREIGN_PORT", "8000")))
    parser.add_argument("--local", action="store_true", help="only accept connections from this computer")
    args = parser.parse_args()

    host = "127.0.0.1" if args.local else "0.0.0.0"
    if not (ROOT / "frontend-react" / "dist" / "index.html").exists():
        print("! The web app is not built yet. Run:  cd frontend-react && npm install && npm run build\n")

    info = model_config.summary()
    print("Sovereign AI Workbench")
    print(f"  GPU tier : {info['tier']} ({info['tier_note']})")
    print(f"  Models   : " + ", ".join(f"{role}={model}" for role, model in info["models"].items()))
    print(f"  This PC  : http://localhost:{args.port}")
    if not args.local:
        ip = lan_ip()
        public = os.getenv("SOVEREIGN_PUBLIC_URL")
        if public:
            print(f"  Phone    : {public}")
        elif ip:
            print(f"  Phone    : http://{ip}:{args.port}  (same Wi-Fi)")
        print("  Pair     : open 'Phone & devices' on this PC and scan the QR code with your phone")
    print()
    uvicorn.run("backend.api:app", host=host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
