# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The log forwarder from a terminal, on the same settings file as the backend (#24415).

Run it in the backend's directory, with the backend's environment::

    python -m services.log_forwarding.cli --list
    python -m services.log_forwarding.cli --add-syslog collector.example:514 --syslog-protocol tcp_tls
    python -m services.log_forwarding.cli --test-destinations
    python -m services.log_forwarding.cli --start
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from typing import List

from autobot_shared.http_client import close_http_client
from services.log_forwarding.destination_config import DestinationConfig, DestinationScope, DestinationType
from services.log_forwarding.factory import destination_refusal
from services.log_forwarding.service import LogForwarder

_HTTP_ADDERS = (
    ("add_seq", DestinationType.SEQ, "seq-default"),
    ("add_elasticsearch", DestinationType.ELASTICSEARCH, "elasticsearch-default"),
    ("add_loki", DestinationType.LOKI, "loki-default"),
)


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def build_forwarder_parser() -> argparse.ArgumentParser:
    """The command line's options."""
    parser = argparse.ArgumentParser(description="AutoBot Log Forwarding Service")
    parser.add_argument("--start", action="store_true", help="Forward until interrupted")
    parser.add_argument("--config", help="Path to the settings file (default: the backend's)")
    parser.add_argument("--list", action="store_true", help="List configured destinations")
    parser.add_argument("--test-destinations", action="store_true", help="Test all destinations")
    parser.add_argument("--add-seq", metavar="URL", help="Add Seq destination")
    parser.add_argument("--add-elasticsearch", metavar="URL", help="Add Elasticsearch destination")
    parser.add_argument("--add-loki", metavar="URL", help="Add Loki destination")
    parser.add_argument("--add-syslog", metavar="HOST:PORT", help="Add Syslog destination")
    parser.add_argument("--syslog-protocol", choices=["udp", "tcp", "tcp_tls"], default="udp")
    parser.add_argument("--syslog-name", default="syslog-default", help="Name for syslog destination")
    parser.add_argument("--ssl-verify", action=argparse.BooleanOptionalAction, default=True, help="For tcp_tls")
    parser.add_argument("--ssl-ca-cert", help="Path to CA certificate for SSL verification")
    parser.add_argument("--scope", choices=["global", "per_host"], default="global")
    parser.add_argument("--target-hosts", help="Comma-separated list of target hosts (for per_host scope)")
    return parser


def destinations_to_add(args: argparse.Namespace) -> List[DestinationConfig]:
    """The destinations the ``--add-*`` options name."""
    added = [
        DestinationConfig(name=name, type=kind, url=getattr(args, option))
        for option, kind, name in _HTTP_ADDERS
        if getattr(args, option)
    ]
    if args.add_syslog:
        hosts = [h.strip() for h in (args.target_hosts or "").split(",") if h.strip()]
        raw = {
            "name": args.syslog_name,
            "type": "syslog",
            "url": args.add_syslog,
            "syslog_protocol": args.syslog_protocol,
            "ssl_verify": args.ssl_verify,
            "ssl_ca_cert": args.ssl_ca_cert,
            "scope": DestinationScope(args.scope).value,
            "target_hosts": hosts,
        }
        added.append(DestinationConfig.from_dict(raw))
    return added


def _list(forwarder: LogForwarder) -> None:
    _say("Configured destinations:")
    for dest in forwarder.destinations.values():
        shown = dest.config.to_dict_sanitized()
        address = shown["url"] or shown["file_path"]
        state = "enabled" if shown["enabled"] else "disabled"
        line = f"  - {shown['name']} ({shown['type']}): {address} [{state}] [scope: {shown['scope'] or 'unknown'}]"
        if dest.config.type == DestinationType.SYSLOG:
            line += f" [protocol: {shown['syslog_protocol'] or 'unknown'}]"
        if shown["target_hosts"]:
            line += f" [hosts: {', '.join(shown['target_hosts'])}]"
        _say(line)


async def _forward_until_interrupted(forwarder: LogForwarder) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, stop.set)
    if await forwarder.is_forwarding():
        _say("Already forwarding in another process.")
        return 1
    if not await forwarder.request_start():
        _say("Not started: no enabled destination has an address.")
        return 1
    if not forwarder.running:
        _say("Started: the backend forwards.")
        return 0
    _say("Forwarding. Press Ctrl+C to stop.")
    forwarder.supervise()
    while forwarder.running and not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), 1.0)
        except TimeoutError:
            pass
    if stop.is_set():
        await forwarder.request_stop()
    await forwarder.close()
    return 0


async def run_forwarder_cli(args: argparse.Namespace) -> int:
    """Do what the options ask; the exit status."""
    forwarder = LogForwarder(config_path=args.config)
    await forwarder.refresh()
    try:
        for config in destinations_to_add(args):
            if refusal := await asyncio.to_thread(destination_refusal, config):
                _say(f"Not added: {refusal}")
                return 1
            if await forwarder.save_destination(config.name, lambda _existing, new=config: new):
                _say("Forwarding is switched off: no destination is left to send to.")
            _say(f"Added {config.type.value} destination: {config.name}")
        if args.list:
            _list(forwarder)
        if args.test_destinations:
            for name, healthy in (await forwarder.test_destinations()).items():
                _say(f"  {name}: {'OK' if healthy else 'FAILED'}")
        return await _forward_until_interrupted(forwarder) if args.start else 0
    finally:
        await close_http_client()


def main() -> None:
    """CLI entry point."""
    parser = build_forwarder_parser()
    args = parser.parse_args()
    if not any((args.start, args.list, args.test_destinations, destinations_to_add(args))):
        parser.print_help()
        return
    raise SystemExit(asyncio.run(run_forwarder_cli(args)))


if __name__ == "__main__":
    main()
