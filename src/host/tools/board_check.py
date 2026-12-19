#!/usr/bin/env python3
"""Read aggregate results from the standalone Fuse Vault I/O check."""
import argparse
import json
from pathlib import Path
import re
import termios

from board_bench import SerialTransport
from security_probe import Probe


def source_passed(report):
    # "ok" acknowledges the serial command. Only the counters describe
    # success of the actual hardware tests.
    return (report['rng_groups'] == 256 and report['rng_blocks'] == 4096
            and not any(report[k] for k in ('rng_failures', 'rng_status_or', 'timeouts',
                                            'autocorrelation', 'continuous', 'von_neumann')))


def card_passed(report):
    return (report['sd_ok'] is True and report['initializations'] == 4
            and report['matched_pairs'] == 256 and report['sectors_per_read'] == 8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True, help='Linux physical USB port, e.g. 5-1')
    parser.add_argument('--bootsel', action='store_true', help='Return this diagnostic image to BOOTSEL')
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9]+-[0-9.]+', args.port):
        parser.error('Expected a physical USB port such as 5-1')
    root = Path('/sys/bus/usb/devices') / args.port
    identity = [(root / field).read_text().strip() for field in ('idVendor', 'idProduct', 'product')]
    if identity != ['cafe', '4027', 'Fuse Vault IO CHECK']:
        parser.error('Refusing any firmware except Fuse Vault IO CHECK')
    tty, = root.glob('*:1.0/tty/ttyACM*')
    link = SerialTransport('/dev/' + tty.name, product=0x4027)
    try:
        settings = termios.tcgetattr(link.fd)
        settings[6][termios.VMIN] = 1
        termios.tcsetattr(link.fd, termios.TCSANOW, settings)
        probe = Probe(link, timeout=8)
        report = probe.transact('CHECK', 'io_check')
        print(json.dumps(report, indent=2), flush=True)
        if args.bootsel:
            probe.transact('BOOTSEL', 'bootsel')
    finally:
        link.close()
    failed = []
    if not card_passed(report):
        failed.append('SD reads')
    if not source_passed(report):
        failed.append('hardware random source')
    if failed:
        raise SystemExit('Failed hardware check for ' + ' and '.join(failed))


if __name__ == '__main__':
    main()
