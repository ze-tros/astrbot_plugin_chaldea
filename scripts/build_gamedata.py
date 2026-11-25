"""Rebuild the bundled Atlas Academy snapshot under ``resources/gamedata``.

Usage:
    python scripts/build_gamedata.py [REGION]            # download from Atlas Academy
    python scripts/build_gamedata.py REGION --from-dir D # use pre-downloaded raw files

The script only needs the standard library plus the pure ``core.gamedata`` module.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.gamedata import DATASET_KEYS, build_snapshot  # noqa: E402

SOURCE_FILES = (
    "basic_servant.json",
    "basic_equip.json",
    "basic_command_code.json",
    "nice_item.json",
    "nice_gacha.json",
)
ATLAS_EXPORT_BASE = "https://api.atlasacademy.io/export"
USER_AGENT = "astrbot-plugin-chaldea-snapshot-builder/0.1"


def fetch(url: str, retries: int = 3) -> Any:
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=180) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            print(f"  第 {attempt} 次下载失败: {exc}", file=sys.stderr)
            time.sleep(3 * attempt)
    raise SystemExit(f"下载失败: {url} ({last_error})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("region", nargs="?", default="CN", help="Atlas Academy region, e.g. CN / JP")
    parser.add_argument("--from-dir", default="", help="read raw export files from this directory")
    args = parser.parse_args()
    region = args.region.upper()

    payloads: dict[str, Any] = {}
    for filename in SOURCE_FILES:
        if args.from_dir:
            path = Path(args.from_dir) / filename
            print(f"读取 {path}")
            payloads[filename] = json.loads(path.read_text(encoding="utf-8"))
        else:
            url = f"{ATLAS_EXPORT_BASE}/{region}/{filename}"
            print(f"下载 {url}")
            payloads[filename] = fetch(url)

    snapshot = build_snapshot(
        payloads["basic_servant.json"],
        payloads["basic_equip.json"],
        payloads["basic_command_code.json"],
        payloads["nice_gacha.json"],
        items_raw=payloads["nice_item.json"],
        region=region,
    )
    target = ROOT / "resources" / "gamedata" / f"gamedata_{region}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    for key in DATASET_KEYS:
        print(f"  {key}: {len(snapshot[key])}")
    print(f"已写入 {target} ({target.stat().st_size} 字节)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
