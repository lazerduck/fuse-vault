"""Check the linked descriptors of a full Fuse Vault MSC/FIDO firmware build."""

import argparse
from pathlib import Path
import subprocess


def check(condition, message):
    if not condition:
        raise ValueError(message)


def check_profile(elf, debug_cdc, debug_screen=False, accounts=False, account_bench=False):
    # Pico SDK .bin files start at __flash_binary_start. Look up the actual
    # descriptor addresses so unrelated byte patterns cannot satisfy the test.
    binary = elf.with_suffix(".bin").read_bytes()
    output = subprocess.check_output(["arm-none-eabi-nm", "-S", str(elf)], text=True)
    symbols = {}
    for line in output.splitlines():
        fields = line.split()
        symbols[fields[-1]] = fields
    base = int(symbols["__flash_binary_start"][0], 16)

    def descriptor(name):
        address, size, _, _ = symbols[name]
        start = int(address, 16) - base
        end = start + int(size, 16)
        check(0 <= start < end <= len(binary), f"{name} outside flash binary")
        return binary[start:end]

    device = descriptor("device")
    check(len(device) == 18 and device[:2] == bytes([18, 1]), "invalid device descriptor")
    check(not (accounts and (debug_cdc or account_bench)), "keyboard cannot be enabled with debug CDC")
    if account_bench:
        debug_cdc = debug_screen = True
    expected_pid = 0x4026 if account_bench else 0x4022 if debug_cdc else 0x4025 if accounts else 0x4023
    check(int.from_bytes(device[10:12], "little") == expected_pid, "wrong USB product ID")
    expected_class = bytes([0xEF, 2, 1]) if debug_cdc else bytes(3)
    check(device[4:7] == expected_class, "wrong USB device class")
    config = descriptor("configuration")
    check(config[:2] == bytes([9, 2]), "invalid configuration header")
    check(int.from_bytes(config[2:4], "little") == len(config), "wrong total length")
    interfaces = []
    endpoints = set()
    offset = 0
    while offset < len(config):
        length = config[offset]
        check(2 <= length <= len(config) - offset, "invalid descriptor length")
        item = config[offset:offset + length]
        if item[1] == 4:  # USB interface
            check(length == 9 and item[3] == 0, "invalid interface or alternate setting")
            interfaces.append((item[2], item[5]))
        elif item[1] == 5:  # USB endpoint
            check(length >= 7 and item[2] not in endpoints, "invalid or duplicate endpoint")
            endpoints.add(item[2])
        offset += length

    classes = [2, 10, 8, 3] if debug_cdc else [8, 3]  # CDC control/data, MSC, HID
    if accounts or account_bench:
        classes.append(3)
    if account_bench:
        check(descriptor("keyboard_report") == bytes.fromhex("0631ff0901a1010902150026ff00750895088102c0"),
              "RAM test must expose only vendor-defined key reports")
        link_map = elf.with_suffix(".elf.map").read_text()
        for path in ("sd_native.c.o", "authority.c.o", "vault_filesystem.c.o", "otp_inspect.c.o"):
            check(path not in link_map, f"persistent hardware adapter {path} in RAM test")
        for name in ("fv_rp2354_authority_init", "flash_range_erase", "flash_range_program",
                     "fv_vault_format_fat32", "fv_require_secure_boot"):
            check(name not in symbols, f"unexpected hardware operation {name}")
    elif accounts:
        check(descriptor("keyboard_report").startswith(bytes([5, 1, 9, 6])), "missing keyboard usage")
    check(("fv_account_keyboard_poll" in symbols) == (accounts or account_bench), "unexpected keyboard linkage")
    for name in ("fv_bench_attach", "fv_bench_command"):
        check((name in symbols) == account_bench, f"unexpected linkage for {name}")
    for token in (b"Fuse Vault RAM TEST\0", b"BENCH BOOTSEL\0", b"FIXTURE NEW\0",
                  b"FIXTURE HEALTH\0", b"FAIL NEXT ENTROPY\0", b"FAIL NEXT SYNC\0"):
        check((token in binary) == account_bench, "unexpected RAM test command or identity")
    check(interfaces == list(enumerate(classes)), f"unexpected interfaces {interfaces}")
    check(config[4] == len(classes), "wrong interface count in configuration header")
    expected_endpoints = {0x03, 0x83, 0x04, 0x84}
    if accounts or account_bench:
        expected_endpoints.add(0x85)
    if debug_cdc:
        expected_endpoints.update([0x81, 0x02, 0x82])
    check(endpoints == expected_endpoints, f"unexpected endpoints {endpoints}")
    check((b"Fuse Vault SECURITY DEBUG\0" in binary) == (debug_cdc and not account_bench),
          "wrong product identity")
    for name in ("security_usb_poll", "cdcd_init"):
        check((name in symbols) == debug_cdc, f"unexpected linkage for {name}")
    # security_execute can be inlined in Release. Its MSC command-rejection
    # string remains reachable whenever the ASCII dispatcher is included.
    check((b"command unavailable in USB storage build" in binary) == (debug_cdc and not account_bench),
          "unexpected serial command dispatcher")
    if debug_screen or not debug_cdc:
        check((b"UISTATE\0" in binary) == debug_screen, "unexpected headless debug UI commands")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path, help="firmware ELF with its matching .bin alongside")
    parser.add_argument("--debug-cdc", action="store_true", help="expect a diagnostic serial port")
    parser.add_argument("--debug-screen", action="store_true", help="require headless debug UI support")
    parser.add_argument("--accounts", action="store_true", help="expect the local accounts keyboard")
    parser.add_argument("--account-bench", action="store_true", help="verify isolated RAM test image")
    args = parser.parse_args()
    check_profile(args.elf, args.debug_cdc, args.debug_screen, args.accounts, args.account_bench)
    print("PASS: MSC and FIDO" + (" with isolated RAM test CDC and vendor HID" if args.account_bench
          else " with debug CDC" if args.debug_cdc else " with keyboard" if args.accounts else " only"))
