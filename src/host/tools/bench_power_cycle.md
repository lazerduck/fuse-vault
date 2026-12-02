# Framework bench power control

The runner uses the right-hand bay previously verified on the Framework Laptop 13 AMD Ryzen AI 300. Linux placed the directly connected vault on the USB 2 bus of PCI controller `0000:c3:00.3`, downstream port 1. Use that bay for this fixture. The USB bus and disk names may change after a cycle. Framework's controller 0 switches **both right-hand bays**. Keep the other right-hand bay free of peripherals and the charger on the left. [Framework PD control](https://github.com/FrameworkComputer/framework-system/blob/main/EXAMPLES_ADVANCED.md#pd)

Install the helper once on the bench host and reinstall it after helper changes. From the project root, review `src/host/tools/bench_power_cycle.py`, then run the following in a terminal. The helper and tool live in a root-owned directory under `/usr/local/libexec` on an executable filesystem. The SHA-256 comes from Framework's published Linux x86-64 release asset. [Framework v0.6.7](https://github.com/FrameworkComputer/framework-system/releases/tag/v0.6.7)

```sh
(
    set -eu
    staging=$(mktemp -d)
    curl --fail --location --proto '=https' --proto-redir '=https' \
        --output "$staging/framework_tool" \
        https://github.com/FrameworkComputer/framework-system/releases/download/v0.6.7/framework_tool
    echo "a58872c6a2c54e79cd3e95bc4a05c8a752437620a79cd19829d138f44c1f482d  $staging/framework_tool" | sha256sum --check
    sudo install -d -o root -g root -m 0755 /usr/local/libexec/fuse-vault-bench
    sudo install -o root -g root -m 0755 "$staging/framework_tool" /usr/local/libexec/fuse-vault-bench/framework_tool
    sudo install -o root -g root -m 0755 src/host/tools/bench_power_cycle.py /usr/local/libexec/fuse-vault-bench/bench_power_cycle
)
```

Run `sudo -v` in the same terminal before each cycle scenario, then launch the coordinator as the desktop user. It invokes `sudo -n -- /usr/local/libexec/fuse-vault-bench/bench_power_cycle SERIAL` when the selected scenario needs a cycle. An expired privilege ticket makes that run fail immediately.

An ordinary cycle requires the selected vault to be unmounted. Only the disposable file-write trial passes `--test-mount /absolute/mountpoint`. This permits one FAT mount on that vault, owned by the calling desktop user. It may suffer filesystem damage. The helper checks the board serial, model, placement and both right-hand enable bits before it acts. It requests a five-second interruption, checks that the vault disappeared from USB and verifies both bays are enabled after restoration. Measure the board and card supply separately to qualify electrical power loss.

If restoration cannot be confirmed, run `sudo /usr/local/libexec/fuse-vault-bench/framework_tool --driver cros-ec --pd-enable 0` and check `--pd-info` before further trials.
