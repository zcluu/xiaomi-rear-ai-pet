#!/usr/bin/env python3
"""Point this machine's AI coding agents at a Mi Rear AI Pet hub.

Writes ~/.mi-rear-pet/config.json (read by hook_client.py at runtime) and can
optionally install the lifecycle hooks for every agent detected on this machine.

Examples:
  python connect_hub.py --url http://192.0.2.10:8765 --token <your-token> --install
  python connect_hub.py --url http://127.0.0.1:8765 --install   # back to local server
  python connect_hub.py                                          # just show agent status
"""

import argparse
import json
import sys
import urllib.request
from pathlib import Path

import hook_manager

CONFIG_PATH = Path.home() / ".mi-rear-pet" / "config.json"


def _save(url: str, token: str, device: str) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {"url": url.rstrip("/"), "token": token, "device": device}
    CONFIG_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _probe(url: str, token: str, device: str) -> bool:
    base = url.rstrip("/")
    endpoint = f"{base}/api/event"
    headers = {"Content-Type": "application/json", "User-Agent": "MiRearPet/2.2"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(
        {"provider": "custom", "state": "idle", "device": device, "event": "ConnectProbe"},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=4.0) as resp:
            return resp.status == 200
    except Exception as exc:
        print(f"[!] 上报失败: {exc}")
        return False


def main() -> None:
    ap = argparse.ArgumentParser(description="Connect local AI agents to a Mi Rear AI Pet hub")
    ap.add_argument("--url", help="Hub base URL, e.g. http://192.0.2.10:8765")
    ap.add_argument("--token", default="", help="Hub access token")
    ap.add_argument("--device", default="", help="Device label shown on the hub")
    ap.add_argument("--install", action="store_true", help="Install hooks for every detected agent")
    args = ap.parse_args()

    if args.url:
        _save(args.url, args.token, args.device)
        print(f"[ok] 已写入 {CONFIG_PATH}")
        if _probe(args.url, args.token, args.device):
            print("[ok] 中枢已收到探针事件，链路通畅")
        else:
            print("[!] 探针未成功，请检查 URL / 令牌 / Tailscale 是否在线")

    agents = hook_manager.get_agents_status()
    print("\n本机 Agent 状态：")
    for a in agents:
        mark = "已接入" if a.get("installed") else ("已检测到" if a.get("detected") else "未安装")
        where = a.get("config_path") or ""
        print(f"  - {a.get('name') or a.get('id'):<16} {mark}" + (f"  ({where})" if where else ""))

    if args.install:
        # Always re-run the install for every detected agent: it is idempotent and it
        # repairs a previous run that landed in the wrong home (e.g. ~/.codex while
        # Codex actually reads $CODEX_HOME/environments/<name>).
        targets = [a for a in agents if a.get("detected") and a.get("auto")]
        if not targets:
            print("\n没有检测到可自动接入的 Agent。")
        for a in targets:
            res = hook_manager.install_agent(a["id"])
            flag = "ok " if res.get("ok") else "err"
            extra = res.get("paths") or res.get("path") or res.get("error") or ""
            print(f"  [{flag}] {a.get('name') or a['id']}: {extra}")
            if res.get("next_step"):
                print(f"        {res['next_step']}")
        if targets:
            print("\n请重启对应 AI 软件，新钩子才会生效。")
        cleaned = hook_manager.cleanup_shadowed_hooks()
        for path in cleaned:
            print(f"  [清理] 已移除 {path} 中残留的桌宠钩子（本机未安装 WorkBuddy）")


if __name__ == "__main__":
    sys.exit(main())
