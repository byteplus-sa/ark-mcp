"""Submit one potentially billable OmniHuman task directly, outside MCP budget controls.

Configure BYTEPLUS_CV_API_KEY or explicitly enable OmniHuman with dedicated
BYTEPLUS_CV_ACCESS_KEY and BYTEPLUS_CV_SECRET_KEY in a private settings file.
Temporary keys also need BYTEPLUS_CV_SESSION_TOKEN. Use authorized test media.
Use "-" for private URLs on stdin, one per line, image before audio.
Poll the submitted task or request cancellation with --cancel.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time

from pydantic import ValidationError

from ark_mcp.config.env import get_settings
from ark_mcp.domain.errors import ProviderError
from ark_mcp.providers.vision_cv.omnihuman import OmniHumanService
from ark_mcp.providers.vision_cv.schemas import OmniHumanSubmitRequest
from ark_mcp.security.url_policy import validate_url_syntax

TERMINAL_STATUSES = {"succeeded", "failed", "canceled", "expired", "not_found"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Public HTTPS portrait image URL.")
    parser.add_argument("--audio", required=True, help="Public HTTPS wav/mp3 URL (4-300 s).")
    parser.add_argument("--prompt", default=None, help="Optional scene prompt.")
    parser.add_argument("--cancel", action="store_true", help="Cancel right after submitting.")
    parser.add_argument("--timeout", type=int, default=900, help="Polling timeout in seconds.")
    parser.add_argument("--interval", type=int, default=10, help="Polling interval in seconds.")
    return parser.parse_args()


async def run(args: argparse.Namespace) -> int:
    service = OmniHumanService()
    try:
        submission = await service.create(
            OmniHumanSubmitRequest.model_validate(
                {"image_url": args.image, "audio_url": args.audio, "prompt": args.prompt}
            )
        )
        task_id = submission.task_id
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,256}", task_id):
            task_id = "[redacted]"
        print(f"submitted task_id={task_id} request_id={submission.request_id}", flush=True)

        if args.cancel:
            cancel = await service.cancel(submission.task_id)
            print(f"canceled={cancel.canceled} message={cancel.message}")
            return 0 if cancel.canceled else 1

        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            result = await service.get(submission.task_id)
            print(f"status={result.status}")
            if result.status in TERMINAL_STATUSES:
                print(f"video_url_present={bool(result.video_url)}")
                if result.error_code and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", result.error_code):
                    print(f"error_code={result.error_code}")
                return 0 if result.status == "succeeded" else 1
            await asyncio.sleep(args.interval)
        print("timed out waiting for a terminal status", file=sys.stderr)
        return 2
    except ProviderError as exc:
        print(
            f"provider error: HTTP {exc.http_status} code={exc.code} request_id={exc.request_id} "
            f"ambiguous_completion={exc.ambiguous_completion}",
            file=sys.stderr,
        )
        return 1
    finally:
        await service.close()


def main() -> int:
    args = parse_args()
    if args.timeout <= 0 or args.interval <= 0:
        print("Polling timeout and interval must be positive.", file=sys.stderr)
        return 2
    try:
        settings = get_settings()
    except ValueError:
        print("Invalid settings. Use one complete Vision AI credential set.", file=sys.stderr)
        return 2
    # Direct bearer checks predate the MCP registration flag. Signing is opt-in.
    if not (settings.cv_api_key or settings.has_omnihuman):
        print(
            "Set BYTEPLUS_CV_API_KEY or enable BYTEPLUS_OMNIHUMAN_ENABLED=true with "
            "BYTEPLUS_CV_ACCESS_KEY and BYTEPLUS_CV_SECRET_KEY.",
            file=sys.stderr,
        )
        return 2
    try:
        for name in ("image", "audio"):
            value = getattr(args, name)
            if value == "-":
                value = sys.stdin.readline().strip()
                setattr(args, name, value)
            validate_url_syntax(value)
    except (OSError, ValueError):
        print("Provide two valid HTTPS media URLs.", file=sys.stderr)
        return 2
    try:
        return asyncio.run(run(args))
    except ValidationError:
        print(
            "Invalid OmniHuman request or response. Check media URLs and prompt.", file=sys.stderr
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
